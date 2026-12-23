import re

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from tickets.models import Ticket


REVIEW_THRESHOLD = 0.70


def check_duplicate(
    message_id: str,
    thread_id: str | None,
    customer_id: str | None,
    product_id: str | None,
    subject: str,
    issue_text: str,
):
    reference_text = f"{subject or ''} {issue_text or ''}"

    # Only a verified, unambiguous ticket reference can trigger an automatic comment.
    ticket_ids = set(re.findall(r"\bTMS-[A-Z0-9]{8}\b", reference_text.upper()))
    active = Ticket.objects.using("tms").filter(
        customer_id=customer_id, product_id=product_id,
        status__in=["OPEN", "IN_PROGRESS"],
    )
    if customer_id and product_id:
        thread_ids = []
        if thread_id and thread_id.strip():
            thread_ids = list(active.filter(thread_id=thread_id).order_by("ticket_id")
                              .values_list("ticket_id", flat=True)[:2])
        if ticket_ids:
            if len(ticket_ids) == 1:
                target = next(iter(ticket_ids))
                if (not thread_ids or thread_ids == [target]) and active.filter(ticket_id=target).exists():
                    return {"status": "DUPLICATE", "reason": "Explicit ticket ID reference",
                            "ticket_id": target, "similarity": 1.0}
            return {"status": "REVIEW", "reason": "Conflicting or unavailable ticket reference",
                    "ticket_id": None, "similarity": 0.0}
        if thread_ids:
            return {"status": "REVIEW", "method": "EMAIL_THREAD",
                    "reason": "Verify the incident in this email thread",
                    "ticket_id": thread_ids[0] if len(thread_ids) == 1 else None,
                    "similarity": None}

    rows = []
    if customer_id and product_id:
        rows = list(active.order_by("ticket_id").values("ticket_id", "subject", "description", "status"))

    if not rows:
        return {
            "status": "NEW",
            "reason": "No open matching ticket",
            "similarity": 0.0,
        }

    # Compare complaint text using TF-IDF.
    new_text = f"{subject or ''} {issue_text or ''}".strip()

    existing_texts = [
        f"{row['subject'] or ''} {row['description'] or ''}".strip()
        for row in rows
    ]

    texts = [new_text] + existing_texts

    if not new_text or not any(existing_texts):
        return {
            "status": "REVIEW",
            "reason": "Insufficient text for duplicate detection",
            "similarity": 0.0,
        }

    try:
        vectorizer = TfidfVectorizer(stop_words="english")
        matrix = vectorizer.fit_transform(texts)

        scores = cosine_similarity(
            matrix[0:1],
            matrix[1:]
        ).flatten()

    except ValueError:
        return {
            "status": "REVIEW",
            "reason": "Unable to compare complaint text",
            "similarity": 0.0,
        }

    best_idx = int(scores.argmax())
    best_score = float(scores[best_idx])
    best = rows[best_idx]

    # Even identical text may describe separate incidents.
    if best_score >= REVIEW_THRESHOLD:
        status = "REVIEW"
    else:
        status = "NEW"

    return {
        "status": status,
        "reason": "Issue similarity",
        "ticket_id": best["ticket_id"] if status != "NEW" else None,
        "similarity": round(best_score, 4),
    }
