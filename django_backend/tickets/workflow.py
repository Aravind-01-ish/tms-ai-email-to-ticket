
import json
import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from app.models import EmailInput, ProcessingResult
from app.ai_analyzer import analyze_email
from app.validators import match_customer, match_product
from app.duplicate_detector import check_duplicate
from app.config import (
    CONFIDENCE_AUTO_THRESHOLD,
    CONFIDENCE_REVIEW_THRESHOLD,
    SEMANTIC_DUPLICATE_REVIEW_ENABLED,
)

from .followup_policy import (
    FOLLOWUP_METHOD, FOLLOWUP_REASON, needs_followup_review, needs_manual_resolution,
)
from .models import AuditLog, ReviewQueue, Ticket
from .ticket_service import TargetChanged, create_ticket, update_ticket
from .processing_service import (
    reserve_message,
    assert_processing_ownership,
    complete_message,
    fail_message,
)




def _semantic_duplicate_fallback(
    duplicate,
    customer_id,
    product_id,
    subject,
    issue_text,
):

    if not SEMANTIC_DUPLICATE_REVIEW_ENABLED:
        return duplicate

    if duplicate.get("status") != "NEW":
        return duplicate

    try:

        from app.semantic_duplicate_detector import (
            check_semantic_duplicate,
        )

        semantic = check_semantic_duplicate(
            customer_id=customer_id,
            product_id=product_id,
            subject=subject,
            issue_text=issue_text,
        )

        if semantic.get("status") == "REVIEW":
            return semantic

        if semantic.get("status") == "NEW":
            return duplicate

        raise ValueError(
            "Unexpected semantic duplicate decision"
        )

    except Exception:

        logging.getLogger(__name__).error(
            "Semantic duplicate detection failed"
        )

        # Fail safely to manual review.
        return {
            "status": "REVIEW",
            "reason": "Semantic duplicate check unavailable",
            "method": "MINILM_SEMANTIC",
            "ticket_id": None,
            "similarity": 0.0,
            "candidate_count": 0,
            "candidates": [],
        }


def _audit(message_id, stage, detail, token=None):
    """Save an audit event, checking worker ownership when provided."""

    with transaction.atomic(using="tms"):
        if token is not None:
            assert_processing_ownership(message_id, token)

        AuditLog.objects.using("tms").create(
            message_id=message_id,
            stage=stage,
            detail=str(detail),
            created_at=timezone.now().isoformat(),
        )


def process_email(email: EmailInput) -> ProcessingResult:
    reservation = reserve_message(
        email.message_id,
        email.thread_id,
    )

    if reservation.status == "COMPLETED":
        return ProcessingResult(
            message_id=email.message_id,
            action="ALREADY_PROCESSED",
            ai=analyze_email(email),
            customer_match={},
            product_match={},
            duplicate_check={},
        )

    if reservation.status == "IN_PROGRESS":
        return ProcessingResult(
            message_id=email.message_id,
            action="PROCESSING",
            ai=analyze_email(email),
            customer_match={},
            product_match={},
            duplicate_check={},
            review_reason="This email is already being processed",
        )

    token = reservation.token

    if not token:
        raise RuntimeError(
            f"No processing ownership token received for {email.message_id}"
        )

    try:
        result = _process_email_reserved(email, token)

        # Inference and candidate search finish before we hold the write lock.
        with transaction.atomic(using="tms"):
            assert_processing_ownership(email.message_id, token)
            result = _persist_decision(email, result, token)
            complete_message(email.message_id, token)
        return result

    except Exception:
        # Preserve the original exception if ownership has already
        # been lost or recovery has changed the processing status.
        try:
            fail_message(email.message_id, token)
        except RuntimeError:
            pass

        raise


def _review_followup(email, ai, customer, product=None):
    # Keep the original AI decision. A reviewer must verify the reference in TMS.
    evidence = {
        "status": "REVIEW",
        "method": FOLLOWUP_METHOD,
        "reason": FOLLOWUP_REASON,
        "ticket_id": None,
        "candidates": [],
        "candidate_count": 0,
    }
    return ProcessingResult(
        message_id=email.message_id, action="HUMAN_REVIEW", ai=ai,
        customer_match=customer, product_match=product or {},
        duplicate_check=evidence, review_reason=FOLLOWUP_REASON,
    )


def _process_email_reserved(
    email: EmailInput,
    token: str,
) -> ProcessingResult:

    _audit(
        email.message_id,
        "EMAIL_RECEIVED",
        "Message received",
        token,
    )

    ai = analyze_email(email)

    _audit(
        email.message_id,
        "AI_CLASSIFIED",
        {"category": ai.category, "is_ticket": ai.is_ticket, "confidence": ai.confidence_score},
        token,
    )

    customer = match_customer(
        ai.customer_email or email.sender_email
    )

    _audit(
        email.message_id,
        "CUSTOMER_MATCHED",
        {"matched": customer.get("matched")},
        token,
    )

    followup = needs_followup_review(email.subject, email.body)
    if not ai.is_ticket:
        # Even a short reply ("Any news?") can belong to a current incident.
        if followup or (
            ai.category == "GENERAL_QUERY" and email.thread_id and customer.get("matched")
            and Ticket.objects.using("tms").filter(
                customer_id=customer["customer_id"], thread_id=email.thread_id,
                status__in=["OPEN", "IN_PROGRESS"],
            ).exists()
        ):
            return _review_followup(email, ai, customer)

        return ProcessingResult(
            message_id=email.message_id,
            action="NO_TICKET",
            ai=ai,
            customer_match=customer,
            product_match={},
            duplicate_check={},
            review_reason="Non-ticket email category",
        )

    if not customer.get("matched"):
        if followup:
            return _review_followup(email, ai, customer)
        return ProcessingResult(
            message_id=email.message_id,
            action="HUMAN_REVIEW",
            ai=ai,
            customer_match=customer,
            product_match={},
            duplicate_check={},
            review_reason="Customer not identified",
        )

    product = match_product(
        customer["customer_id"],
        ai.product_name,
        ai.model,
    )

    _audit(
        email.message_id,
        "PRODUCT_MATCHED",
        {"matched": product.get("matched")},
        token,
    )

    if not product.get("matched"):
        if followup:
            return _review_followup(email, ai, customer, product)
        return ProcessingResult(
            message_id=email.message_id,
            action="HUMAN_REVIEW",
            ai=ai,
            customer_match=customer,
            product_match=product,
            duplicate_check={},
            review_reason=(
                "Product not identified or not assigned to customer"
            ),
        )

    duplicate = check_duplicate(
        email.message_id,
        email.thread_id,
        customer["customer_id"],
        product["product_id"],
        email.subject,
        email.body,
    )

    duplicate = _semantic_duplicate_fallback(
        duplicate,
        customer["customer_id"],
        product["product_id"],
        email.subject,
        email.body,
    )

    _audit(
        email.message_id,
        "DUPLICATE_CHECK",
        {key: duplicate.get(key) for key in ("status", "method", "similarity")},
        token,
    )

    if needs_manual_resolution(email.subject, email.body, duplicate):
        return _review_followup(email, ai, customer, product)

    if duplicate["status"] == "DUPLICATE":
        return ProcessingResult(
            message_id=email.message_id,
            action="UPDATED_EXISTING_TICKET",
            ai=ai,
            customer_match=customer,
            product_match=product,
            duplicate_check=duplicate,
        )

    if duplicate["status"] == "REVIEW":
        return ProcessingResult(
            message_id=email.message_id,
            action="HUMAN_REVIEW",
            ai=ai,
            customer_match=customer,
            product_match=product,
            duplicate_check=duplicate,
            review_reason="Possible duplicate ticket",
        )

    _audit(
        email.message_id,
        "CONFIDENCE_DECISION",
        ai.confidence_score,
        token,
    )

    if duplicate.get("status") != "NEW":
        raise ValueError("Unexpected duplicate check result")

    if ai.confidence_score >= CONFIDENCE_AUTO_THRESHOLD:
        return ProcessingResult(
            message_id=email.message_id,
            action="AUTO_CREATED",
            ai=ai,
            customer_match=customer,
            product_match=product,
            duplicate_check=duplicate,
        )

    if ai.confidence_score >= CONFIDENCE_REVIEW_THRESHOLD:
        return ProcessingResult(
            message_id=email.message_id,
            action="HUMAN_REVIEW",
            ai=ai,
            customer_match=customer,
            product_match=product,
            duplicate_check=duplicate,
            review_reason="Confidence in Human Review range",
        )

    return ProcessingResult(
        message_id=email.message_id,
        action="NO_AUTO_CREATE",
        ai=ai,
        customer_match=customer,
        product_match=product,
        duplicate_check=duplicate,
        review_reason=(
            "Confidence below auto-create and review thresholds"
        ),
    )


def _persist_decision(email, result, token):
    """Apply the planned action in the same transaction as message completion."""
    ai = result.ai
    customer = result.customer_match
    product = result.product_match
    if result.action == "UPDATED_EXISTING_TICKET":
        try:
            result.ticket = update_ticket(
                result.duplicate_check["ticket_id"],
                f"Follow-up email {email.message_id}: {email.body or ''}",
                message_id=email.message_id,
                thread_id=email.thread_id,
                processing_token=token,
                customer_id=customer["customer_id"],
                product_id=product["product_id"],
            )
        except TargetChanged:
            result = _review_followup(email, ai, customer, product)
    if result.action == "HUMAN_REVIEW":
        evidence = result.duplicate_check
        _queue_review(email, result.review_reason, ai, token,
                      duplicate=evidence if evidence.get("status") == "REVIEW" else None)
    elif result.action == "AUTO_CREATED":
        payload = {
            "source": "EMAIL",
            "customer_id": customer["customer_id"],
            "product_id": product["product_id"],
            "site": ai.site,
            "subject": email.subject,
            "description": ai.issue_description,
            "category": ai.issue_category or ai.category,
            "priority": ai.priority,
            "message_id": email.message_id,
            "thread_id": email.thread_id,
            "original_email_reference": email.message_id,
            "ai_confidence_score": ai.confidence_score,
        }

        result.ticket = create_ticket(
            payload,
            processing_token=token,
        )

        _audit(
            email.message_id,
            "TICKET_CREATED",
            result.ticket,
            token,
        )

    _audit(email.message_id, "EMAIL_DECISION", result.action, token)
    return result


def _queue_review(email, reason, ai, token, duplicate=None):
    """Add an email to the human review queue safely."""

    existing = (
        ReviewQueue.objects.using("tms")
        .filter(message_id=email.message_id)
        .first()
    )

    if existing:
        return

    payload_data = {
        "email": email.model_dump(),
        "ai": ai.model_dump(),
    }

    if duplicate is not None:
        payload_data["duplicate_check"] = duplicate

    payload = json.dumps(payload_data)

    inserted = False

    try:
        with transaction.atomic(using="tms"):
            assert_processing_ownership(
                email.message_id,
                token,
            )

            ReviewQueue.objects.using("tms").create(
                message_id=email.message_id,
                reason=reason,
                payload=payload,
                status="PENDING",
                created_at=timezone.now().isoformat(),
            )

        inserted = True

    except IntegrityError:
        # The unique constraint protects against duplicate entries.
        existing = (
            ReviewQueue.objects.using("tms")
            .filter(message_id=email.message_id)
            .first()
        )

        if not existing:
            raise

    if inserted:
        _audit(
            email.message_id,
            "HUMAN_REVIEW",
            reason,
            token,
        )
