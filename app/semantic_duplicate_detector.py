import re
from functools import lru_cache
from threading import Lock

from tickets.models import Ticket


MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
SEMANTIC_REVIEW_THRESHOLD = 0.70

_model_lock = Lock()


@lru_cache(maxsize=1)
def get_semantic_model():

    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(
        MODEL_NAME,
        device="cpu",
        local_files_only=True
    )


def extract_error_codes(text):

    pattern = (
        r"\b(?:error|fault|alarm)\s*"
        r"(?:code\s*)?[:#-]?\s*"
        r"([A-Z]{1,3}[- ]?\d{2,5}|\d{2,5})\b"
    )

    matches = re.findall(
        pattern,
        text or "",
        re.IGNORECASE
    )

    return {
        re.sub(r"[\s-]", "", code.upper())
        for code in matches
    }


def check_semantic_duplicate(
    customer_id,
    product_id,
    subject,
    issue_text,
    threshold=SEMANTIC_REVIEW_THRESHOLD,
):

    if not customer_id or not product_id:
        return {
            "status": "NEW",
            "reason": "Customer or product unavailable",
            "similarity": 0.0,
            "candidates": [],
        }

    rows = list(
        Ticket.objects.using("tms")
        .filter(
            customer_id=customer_id,
            product_id=product_id,
            status__in=["OPEN", "IN_PROGRESS"]
        )
        .order_by("ticket_id")
        .values(
            "ticket_id",
            "subject",
            "description",
        )
    )

    if not rows:
        return {
            "status": "NEW",
            "reason": "No open matching tickets",
            "similarity": 0.0,
            "candidates": [],
        }

    incoming_text = (
        f"{subject or ''}. {issue_text or ''}"
    ).strip()

    incoming_codes = extract_error_codes(incoming_text)

    texts = [incoming_text] + [
        f"{row['subject'] or ''}. {row['description'] or ''}"
        for row in rows
    ]

    with _model_lock:

        model = get_semantic_model()

        embeddings = model.encode(
            texts,
            normalize_embeddings=True,
            show_progress_bar=False
        )

    candidates = []

    for index, row in enumerate(rows):

        score = float(
            embeddings[0] @ embeddings[index + 1]
        )

        existing_codes = extract_error_codes(
            texts[index + 1]
        )

        shared_codes = incoming_codes & existing_codes

        # Conflicting known error codes.
        if (
            incoming_codes
            and existing_codes
            and not shared_codes
        ):
            continue

        if shared_codes:
            reason = "Matching error code"

        elif score >= threshold:
            reason = "Semantic complaint similarity"

        else:
            continue

        candidates.append({
            "ticket_id": row["ticket_id"],
            "subject": row["subject"],
            "similarity": round(score, 4),
            "reason": reason,
            "matching_error_codes": sorted(shared_codes),
        })

    candidates.sort(
        key=lambda row: (
            bool(row["matching_error_codes"]),
            row["similarity"]
        ),
        reverse=True
    )

    if not candidates:
        return {
            "status": "NEW",
            "reason": "No semantic candidate found",
            "similarity": 0.0,
            "candidates": [],
        }

    best = candidates[0]

    # Semantic similarity must never automatically merge tickets.
    return {
        "status": "REVIEW",
        "reason": best["reason"],
        "ticket_id": best["ticket_id"],
        "similarity": best["similarity"],
        "method": "MINILM_SEMANTIC",
        "candidate_count": len(candidates),
        "candidates": candidates[:3],
    }
