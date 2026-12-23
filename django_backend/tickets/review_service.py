import json

from datetime import datetime, timezone, timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone as django_timezone

from app.validators import match_customer, match_product
from app.duplicate_detector import check_duplicate

from .models import Customer, CustomerProduct, Product, Ticket, TicketComment, ReviewQueue, AuditLog
from .followup_policy import FOLLOWUP_METHOD, FOLLOWUP_REASON, references
from .ticket_service import create_ticket, update_ticket


def _audit(message_id, stage, detail):
    """Save an audit event using Django ORM."""

    AuditLog.objects.using("tms").create(
        message_id=message_id,
        stage=stage,
        detail=str(detail),
        created_at=django_timezone.now().isoformat(),
    )


def _set_review_status(review_id, status):
    """Update review status and clear its processing timestamp."""

    return (
        ReviewQueue.objects.using("tms")
        .filter(id=review_id)
        .update(
            status=status,
            processing_started_at=None,
        )
    )


def _validate_followup(row, payload, email, ai, corrections, selected_ticket_id):
    """Bind follow-up approval to the original sender and extracted product."""
    if corrections.get("duplicate_resolution") != "UPDATE_EXISTING":
        raise ValueError("Verify an existing ticket before approving a follow-up")
    if set(corrections) != {"duplicate_resolution", "existing_ticket_id"}:
        raise ValueError("Follow-up identity and message details cannot be overridden")
    if (email.get("message_id") != row.message_id
            or payload.get("duplicate_check", {}).get("method") != FOLLOWUP_METHOD):
        raise ValueError("Inconsistent follow-up payload")
    sender = email.get("sender_email")
    if not sender or sender != ai.get("customer_email"):
        raise ValueError("The original sender requires manual verification")
    customers = Customer.objects.using("tms").filter(email__iexact=sender)
    customer_ids = list(customers.values_list("customer_id", flat=True)[:2])
    if len(customer_ids) != 1:
        raise ValueError("A unique customer must be verified in TMS")
    assigned = CustomerProduct.objects.using("tms").filter(
        customer_id=customer_ids[0]
    ).values_list("product_id", flat=True)
    products = Product.objects.using("tms").filter(product_id__in=assigned)
    name = (ai.get("product_name") or "").strip()
    model = (ai.get("model") or "").strip()
    if name:
        products = products.filter(product_name__iexact=name)
    if model:
        products = products.filter(model__iexact=model)
    product_ids = list(products.values_list("product_id", flat=True)[:2])
    if not (name or model) or len(product_ids) != 1:
        raise ValueError("A unique assigned product must be verified in TMS")
    ids = references(email.get("subject"), email.get("body"))
    if ids and selected_ticket_id not in ids:
        raise ValueError("The chosen ticket conflicts with the email reference")
    return customer_ids[0], product_ids[0]


def approve_review(review_id, corrections=None):
    """
    Resolve a pending review and verify its ticket or follow-up comment.
    """

    corrections = corrections or {}

    if not isinstance(corrections, dict):
        return {
            "status": "error",
            "message": "Corrections must be a JSON object",
        }

    resolution = corrections.get("duplicate_resolution")
    selected_ticket_id = corrections.get("existing_ticket_id")

    if resolution not in (
        None, "CREATE_NEW", "UPDATE_EXISTING"
    ):
        return {
            "status": "error",
            "message": "Invalid duplicate resolution",
        }

    if resolution == "UPDATE_EXISTING":

        if (
            not isinstance(selected_ticket_id, str)
            or not selected_ticket_id.strip()
        ):
            return {
                "status": "error",
                "message": "An existing ticket ID is required",
            }

        selected_ticket_id = selected_ticket_id.strip()

    # Reserve the review using a conditional update.
    with transaction.atomic(using="tms"):
        row = (
            ReviewQueue.objects.using("tms")
            .filter(id=review_id)
            .first()
        )

        if row is None:
            return {
                "status": "error",
                "message": "Review record not found",
            }

        if row.status != "PENDING":
            return {
                "status": "error",
                "message": "Review record is not pending",
                "current_status": row.status,
            }

        processing_started_at = django_timezone.now().isoformat()

        updated = (
            ReviewQueue.objects.using("tms")
            .filter(id=review_id, status="PENDING")
            .update(
                status="PROCESSING",
                processing_started_at=processing_started_at,
            )
        )

        if updated != 1:
            latest = (
                ReviewQueue.objects.using("tms")
                .filter(id=review_id)
                .first()
            )

            return {
                "status": "error",
                "message": "Review record is already being processed",
                "current_status": latest.status if latest else None,
            }

        payload_text = row.payload
        message_id = row.message_id

    try:
        with transaction.atomic(using="tms"):
            owned = (
                ReviewQueue.objects.using("tms")
                .filter(
                    id=review_id,
                    status="PROCESSING",
                    processing_started_at=processing_started_at,
                )
                .update(status="PROCESSING")
            )

            if owned != 1:
                raise ValueError("Review processing ownership was lost")

            # Handle old double-encoded JSON records.
            payload = json.loads(payload_text)

            if isinstance(payload, str):
                payload = json.loads(payload)

            if not isinstance(payload, dict):
                raise ValueError("Invalid review payload")

            email = payload.get("email")
            ai = payload.get("ai")

            if not isinstance(email, dict) or not isinstance(ai, dict):
                raise ValueError("Email or AI data is missing")

            if not message_id:
                raise ValueError("Review message ID is missing")

            evidence = payload.get("duplicate_check")
            followup = row.reason == FOLLOWUP_REASON or (
                isinstance(evidence, dict) and evidence.get("method") == FOLLOWUP_METHOD
            )
            if followup:
                verified_ids = _validate_followup(
                    row, payload, email, ai, corrections, selected_ticket_id
                )

            # Recover safely if this email already created a ticket.
            existing_ticket = (
                Ticket.objects.using("tms")
                .filter(message_id=message_id)
                .first()
            )

            existing_comment = (
                TicketComment.objects.using("tms")
                .filter(message_id=message_id)
                .first()
            )

            if followup and existing_ticket:
                raise ValueError("A ticket was already created for this follow-up")
            if followup and existing_comment:
                if existing_comment.ticket_id != selected_ticket_id:
                    raise ValueError("Existing comment belongs to another ticket")
                if not Ticket.objects.using("tms").select_for_update().filter(
                    ticket_id=selected_ticket_id, customer_id=verified_ids[0],
                    product_id=verified_ids[1], status__in=["OPEN", "IN_PROGRESS"],
                ).exists():
                    raise ValueError("Existing ticket requires manual verification")

            if existing_ticket and existing_comment:
                raise ValueError(
                    "Email already has a ticket and a comment. "
                    "Manual investigation required."
                )

            if existing_comment:

                recovered_ticket = Ticket.objects.using("tms").get(
                    ticket_id=existing_comment.ticket_id
                )

                ticket_result = {
                    "ticket_id": recovered_ticket.ticket_id,
                    "status": recovered_ticket.status,
                    "comment_id": existing_comment.id,
                    "message": "Existing follow-up recovered successfully",
                }

                _set_review_status(review_id, "APPROVED")

                _audit(message_id, "REVIEW_APPROVED", ticket_result)

                return {
                    "status": "success",
                    "action": "APPROVED",
                    "resolution": "UPDATE_EXISTING",
                    "review_id": review_id,
                    "ticket": ticket_result,
                }

            if existing_ticket:
                _set_review_status(review_id, "APPROVED")

                ticket_result = {
                    "ticket_id": existing_ticket.ticket_id,
                    "status": existing_ticket.status,
                    "message": "Existing ticket recovered successfully",
                }

                _audit(
                    message_id,
                    "REVIEW_APPROVED",
                    ticket_result,
                )

                return {
                    "status": "success",
                    "action": "APPROVED",
                    "review_id": review_id,
                    "ticket": ticket_result,
                }

            suggested_duplicate = payload.get("duplicate_check")

            requires_resolution = (
                row.reason == "Possible duplicate ticket"
                or (
                    isinstance(suggested_duplicate, dict)
                    and suggested_duplicate.get("status") == "REVIEW"
                )
            )

            if requires_resolution and resolution is None:
                raise ValueError(
                    "Choose CREATE_NEW or UPDATE_EXISTING before approval"
                )

            if requires_resolution and set(corrections) - {"duplicate_resolution", "existing_ticket_id"}:
                raise ValueError("Duplicate decisions cannot override the original message or identity")

            # Resolve customer.
            customer_email = corrections.get(
                "customer_email",
                ai.get("customer_email") or email.get("sender_email"),
            )

            customer = match_customer(customer_email)

            if not customer.get("matched"):
                raise ValueError(
                    "Customer could not be matched: "
                    + str(customer.get("reason"))
                )

            # Resolve product.
            product_name = corrections.get(
                "product_name",
                ai.get("product_name"),
            )

            model = corrections.get(
                "model",
                ai.get("model"),
            )

            product = match_product(
                customer["customer_id"],
                product_name,
                model,
            )

            if not product.get("matched"):
                raise ValueError(
                    "Product could not be matched: "
                    + str(product.get("reason"))
                )

            if followup and (customer["customer_id"], product["product_id"]) != verified_ids:
                raise ValueError("Customer or product mapping changed during review")

            # Prepare ticket details.
            subject = corrections.get(
                "subject",
                email.get("subject", ""),
            )

            description = corrections.get(
                "description",
                ai.get("issue_description") or email.get("body", ""),
            )

            site = corrections.get("site", ai.get("site"))

            category = corrections.get(
                "category",
                ai.get("issue_category") or ai.get("category"),
            )

            priority = corrections.get(
                "priority",
                ai.get("priority"),
            )

            if not subject or not description:
                raise ValueError("Ticket subject and description are required")

            if resolution == "UPDATE_EXISTING":

                target = (
                    Ticket.objects.using("tms")
                    .select_for_update()
                    .filter(
                        ticket_id=selected_ticket_id,
                        customer_id=customer["customer_id"],
                        product_id=product["product_id"],
                        status__in=["OPEN", "IN_PROGRESS"],
                    )
                    .first()
                )

                if target is None:
                    raise ValueError(
                        "Selected ticket is unavailable or does not "
                        "belong to the matched customer and product"
                    )

                ticket = update_ticket(
                    ticket_id=target.ticket_id,
                    customer_id=customer["customer_id"], product_id=product["product_id"],
                    comment=f"{subject}\n\n{description}",
                    message_id=message_id,
                    thread_id=email.get("thread_id"),
                )

                saved_comment = (
                    TicketComment.objects.using("tms")
                    .filter(
                        message_id=message_id,
                        ticket_id=target.ticket_id,
                    )
                    .first()
                )

                if saved_comment is None:
                    raise ValueError(
                        "Unable to verify the follow-up comment"
                    )

                _set_review_status(review_id, "APPROVED")

                _audit(message_id, "REVIEW_APPROVED", ticket)

                return {
                    "status": "success",
                    "action": "APPROVED",
                    "resolution": "UPDATE_EXISTING",
                    "review_id": review_id,
                    "ticket": ticket,
                }

            # Check for similar existing tickets.
            duplicate = check_duplicate(
                message_id,
                email.get("thread_id"),
                customer["customer_id"],
                product["product_id"],
                subject,
                description,
            )

            if duplicate["status"] == "DUPLICATE":
                raise ValueError(
                    "Existing ticket found: "
                    + str(duplicate.get("ticket_id"))
                )

            if (
                duplicate["status"] == "REVIEW"
                and resolution != "CREATE_NEW"
            ):
                raise ValueError(
                    "Possible duplicate detected. Further review is required."
                )

            # Create the ticket using the existing Django service.
            ticket = create_ticket({
                "source": "EMAIL",
                "customer_id": customer["customer_id"],
                "product_id": product["product_id"],
                "site": site,
                "subject": subject,
                "description": description,
                "category": category,
                "priority": priority,
                "message_id": message_id,
                "thread_id": email.get("thread_id"),
                "ai_confidence_score": ai.get("confidence_score"),
            })

            # Mark review approved after ticket creation.
            _set_review_status(review_id, "APPROVED")

            _audit(
                message_id,
                "REVIEW_APPROVED",
                ticket,
            )

            return {
                "status": "success",
                "action": "APPROVED",
                "review_id": review_id,
                "ticket": ticket,
            }

    except Exception as exc:
        # Return the review to pending if processing failed.
        # A subsequent attempt can recover an already-created ticket
        # using its unique message_id.
        try:
            ReviewQueue.objects.using("tms").filter(
                id=review_id,
                status="PROCESSING",
                processing_started_at=processing_started_at,
            ).update(
                status="PENDING",
                processing_started_at=None,
            )
        except Exception:
            pass

        return {
            "status": "error",
            "message": str(exc) if type(exc) is ValueError else "Review failed. Check processing status.",
        }


def recover_stale_processing_reviews(
    stale_after_minutes=30,
    dry_run=True,
):
    """
    Find abandoned PROCESSING reviews.

    Existing tickets are recovered as APPROVED.
    Reviews without tickets are returned to PENDING.

    Dry run is enabled by default.
    """

    if (
        isinstance(stale_after_minutes, bool)
        or not isinstance(stale_after_minutes, int)
        or stale_after_minutes <= 0
    ):
        raise ValueError(
            "stale_after_minutes must be a positive integer"
        )

    if not isinstance(dry_run, bool):
        raise ValueError("dry_run must be True or False")

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=stale_after_minutes)

    actions = []
    active_reviews = []
    manual_attention = []

    with transaction.atomic(using="tms"):
        rows = list(
            ReviewQueue.objects.using("tms")
            .filter(status="PROCESSING")
            .order_by("id")
            .values(
                "id",
                "message_id",
                "processing_started_at",
            )
        )

        for row in rows:
            review_id = row["id"]
            message_id = row["message_id"]
            timestamp = row["processing_started_at"]

            if not timestamp or not message_id:
                manual_attention.append({
                    "review_id": review_id,
                    "reason": "Missing processing timestamp or message ID",
                })
                continue

            try:
                started_at = datetime.fromisoformat(timestamp)

                if started_at.tzinfo is None:
                    raise ValueError("Timestamp has no timezone")

                started_at = started_at.astimezone(timezone.utc)

            except (ValueError, TypeError):
                manual_attention.append({
                    "review_id": review_id,
                    "reason": "Invalid processing timestamp",
                })
                continue

            if started_at > cutoff:
                active_reviews.append(review_id)
                continue

            ticket = (
                Ticket.objects.using("tms")
                .filter(message_id=message_id)
                .values("ticket_id", "status")
                .first()
            )

            new_status = "APPROVED" if ticket else "PENDING"

            action_name = (
                "MARK_APPROVED"
                if ticket
                else "RETURN_TO_PENDING"
            )

            action = {
                "review_id": review_id,
                "message_id": message_id,
                "action": action_name,
                "ticket_id": ticket["ticket_id"] if ticket else None,
                "applied": False,
            }

            if not dry_run:
                updated = (
                    ReviewQueue.objects.using("tms")
                    .filter(
                        id=review_id,
                        status="PROCESSING",
                        processing_started_at=timestamp,
                    )
                    .update(
                        status=new_status,
                        processing_started_at=None,
                    )
                )

                if updated == 1:
                    stage = (
                        "REVIEW_RECOVERY_APPROVED"
                        if ticket
                        else "REVIEW_RECOVERY_RESET"
                    )

                    _audit(
                        message_id,
                        stage,
                        f"Stale review recovered. New status: {new_status}",
                    )

                    action["applied"] = True

            actions.append(action)

    return {
        "status": "success",
        "dry_run": dry_run,
        "stale_after_minutes": stale_after_minutes,
        "actions": actions,
        "active_reviews": active_reviews,
        "manual_attention": manual_attention,
    }


def _finish_pending_review(review_id, new_status, stage, reason, action):
    """Safely reject or ignore a pending review."""

    with transaction.atomic(using="tms"):
        row = (
            ReviewQueue.objects.using("tms")
            .filter(id=review_id)
            .first()
        )

        if row is None:
            return {
                "status": "error",
                "message": "Review record not found",
            }

        if row.status != "PENDING":
            return {
                "status": "error",
                "message": "Review record is not pending",
                "current_status": row.status,
            }

        updated = (
            ReviewQueue.objects.using("tms")
            .filter(id=review_id, status="PENDING")
            .update(status=new_status)
        )

        if updated != 1:
            return {
                "status": "error",
                "message": "Review record is already being processed",
            }

        _audit(
            row.message_id,
            stage,
            reason,
        )

    return {
        "status": "success",
        "action": action,
        "review_id": review_id,
        "message": (
            "Review rejected successfully"
            if action == "REJECTED"
            else "Review ignored successfully"
        ),
    }


def reject_review(review_id, reason=None):
    """
    Reject a pending review without creating a ticket.
    """

    if reason is not None and not isinstance(reason, str):
        return {
            "status": "error",
            "message": "Rejection reason must be text",
        }

    return _finish_pending_review(
        review_id,
        "REJECTED",
        "REVIEW_REJECTED",
        reason or "Review rejected by employee",
        "REJECTED",
    )


def ignore_review(review_id, reason=None):
    """
    Ignore a pending review without creating a ticket.
    """

    if reason is not None and not isinstance(reason, str):
        return {
            "status": "error",
            "message": "Ignore reason must be text",
        }

    return _finish_pending_review(
        review_id,
        "IGNORED",
        "REVIEW_IGNORED",
        reason or "Review ignored by employee",
        "IGNORED",
    )
