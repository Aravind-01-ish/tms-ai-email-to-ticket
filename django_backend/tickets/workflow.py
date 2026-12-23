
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

from .models import AuditLog, ReviewQueue
from .ticket_service import create_ticket, update_ticket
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

        logging.getLogger(__name__).exception(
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

        # Complete only if this worker still owns the email.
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


def _process_email_reserved(
    email: EmailInput,
    token: str,
) -> ProcessingResult:

    _audit(
        email.message_id,
        "EMAIL_RECEIVED",
        f"subject={email.subject}",
        token,
    )

    ai = analyze_email(email)

    _audit(
        email.message_id,
        "AI_CLASSIFIED",
        ai.model_dump_json(),
        token,
    )

    customer = match_customer(
        ai.customer_email or email.sender_email
    )

    _audit(
        email.message_id,
        "CUSTOMER_MATCHED",
        customer,
        token,
    )

    if not ai.is_ticket:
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
        _queue_review(
            email,
            "Customer not identified",
            ai,
            token,
        )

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
        product,
        token,
    )

    if not product.get("matched"):
        _queue_review(
            email,
            "Product not identified or not assigned to customer",
            ai,
            token,
        )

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
        f"{email.body or ''} {ai.issue_description or ''}",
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
        duplicate,
        token,
    )

    if duplicate["status"] == "DUPLICATE":
        result = update_ticket(
            duplicate["ticket_id"],
            f"Follow-up email {email.message_id}: {email.body or ''}",
            message_id=email.message_id,
            thread_id=email.thread_id,
            processing_token=token,
        )

        return ProcessingResult(
            message_id=email.message_id,
            action="UPDATED_EXISTING_TICKET",
            ai=ai,
            customer_match=customer,
            product_match=product,
            duplicate_check=duplicate,
            ticket=result,
        )

    if duplicate["status"] == "REVIEW":
        _queue_review(
            email,
            "Possible duplicate ticket",
            ai,
            token,
            duplicate=duplicate,
        )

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

    if ai.confidence_score >= CONFIDENCE_AUTO_THRESHOLD:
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

        ticket = create_ticket(
            payload,
            processing_token=token,
        )

        _audit(
            email.message_id,
            "TICKET_CREATED",
            ticket,
            token,
        )

        return ProcessingResult(
            message_id=email.message_id,
            action="AUTO_CREATED",
            ai=ai,
            customer_match=customer,
            product_match=product,
            duplicate_check=duplicate,
            ticket=ticket,
        )

    if ai.confidence_score >= CONFIDENCE_REVIEW_THRESHOLD:
        _queue_review(
            email,
            "Confidence in Human Review range",
            ai,
            token,
        )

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
