import re

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from tickets.models import Ticket


DUPLICATE_THRESHOLD = 0.85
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

    # 1. Check for an explicitly mentioned ticket ID.
    ticket_match = re.search(
        r"\bTMS-[A-Z0-9]+\b",
        reference_text,
        re.IGNORECASE
    )

    if ticket_match and customer_id and product_id:
        referenced_ticket_id = ticket_match.group(0).upper()

        row = (
            Ticket.objects.using("tms")
            .filter(
                ticket_id=referenced_ticket_id,
                customer_id=customer_id,
                product_id=product_id,
                status__in=["OPEN", "IN_PROGRESS"],
            )
            .values("ticket_id", "subject", "status")
            .first()
        )

        if row:
            return {
                "status": "DUPLICATE",
                "reason": "Explicit ticket ID reference",
                "ticket_id": row["ticket_id"],
                "similarity": 1.0,
            }

    # 2. Check the same Gmail thread.
    if thread_id and customer_id and product_id:
        row = (
            Ticket.objects.using("tms")
            .filter(
                thread_id=thread_id,
                customer_id=customer_id,
                product_id=product_id,
                status__in=["OPEN", "IN_PROGRESS"],
            )
            .values("ticket_id", "subject", "status")
            .first()
        )

        if row:
            return {
                "status": "DUPLICATE",
                "reason": "Same Gmail thread, customer and product",
                "ticket_id": row["ticket_id"],
                "similarity": 1.0,
            }

    # 3. Find existing tickets for the same customer and product.
    rows = []

    if customer_id and product_id:
        rows = list(
            Ticket.objects.using("tms")
            .filter(
                customer_id=customer_id,
                product_id=product_id,
                status__in=["OPEN", "IN_PROGRESS"],
            )
            .values("ticket_id", "subject", "description", "status")
        )

    if not rows:
        return {
            "status": "NEW",
            "reason": "No open matching ticket",
            "similarity": 0.0,
        }

    # 4. Compare complaint text using TF-IDF.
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

    if best_score >= DUPLICATE_THRESHOLD:
        status = "DUPLICATE"
    elif best_score >= REVIEW_THRESHOLD:
        status = "REVIEW"
    else:
        status = "NEW"

    return {
        "status": status,
        "reason": "Issue similarity",
        "ticket_id": best["ticket_id"] if status != "NEW" else None,
        "similarity": round(best_score, 4),
    }
