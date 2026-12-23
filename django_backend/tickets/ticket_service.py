
from uuid import uuid4
from datetime import datetime, timezone

from django.db import IntegrityError, transaction

from .models import CustomerProduct, Ticket, TicketComment
from .processing_service import assert_processing_ownership


class TargetChanged(ValueError):
    """The proposed ticket is no longer an eligible target."""


def create_ticket(
    payload: dict,
    processing_token: str = None,
) -> dict:
    """
    Create a ticket in the existing TMS SQLite database.

    Prevent duplicate tickets using the unique message_id constraint.
    When processing_token is provided, verify worker ownership before
    creating the ticket.
    """

    message_id = payload.get("message_id")

    # Check whether this email has already created a ticket.
    if message_id:
        existing_ticket = (
            Ticket.objects.using("tms")
            .filter(message_id=message_id)
            .first()
        )

        if existing_ticket:
            return {
                "ticket_id": existing_ticket.ticket_id,
                "status": existing_ticket.status,
                "message": "Ticket already exists for this email",
            }

    ticket_id = f"TMS-{uuid4().hex[:8].upper()}"

    try:
        with transaction.atomic(using="tms"):

            # Verify that this worker still owns the email.
            if processing_token is not None:
                assert_processing_ownership(
                    message_id,
                    processing_token,
                )

            ticket = Ticket.objects.using("tms").create(
                ticket_id=ticket_id,
                customer_id=payload["customer_id"],
                product_id=payload["product_id"],
                site=payload.get("site"),
                subject=payload.get("subject"),
                description=payload.get("description"),
                category=payload.get("category"),
                priority=payload.get("priority"),
                status="OPEN",
                source=payload.get("source", "EMAIL"),
                message_id=message_id,
                thread_id=payload.get("thread_id"),
                created_at=datetime.now(timezone.utc).isoformat(),
            )

        return {
            "ticket_id": ticket.ticket_id,
            "status": ticket.status,
            "message": "Ticket created successfully",
        }

    except IntegrityError:
        # Another request may have created the same message concurrently.
        if message_id:
            existing_ticket = (
                Ticket.objects.using("tms")
                .filter(message_id=message_id)
                .first()
            )

            if existing_ticket:
                return {
                    "ticket_id": existing_ticket.ticket_id,
                    "status": existing_ticket.status,
                    "message": "Ticket already exists for this email",
                }

        raise


def update_ticket(
    ticket_id: str,
    comment: str,
    message_id: str = None,
    thread_id: str = None,
    processing_token: str = None,
    *, customer_id: str, product_id: str,
) -> dict:
    """
    Add a follow-up comment without duplicating the same email.

    When processing_token is provided, verify worker ownership before
    inserting the comment.
    """

    with transaction.atomic(using="tms"):

        ticket = Ticket.objects.using("tms").select_for_update().filter(
            ticket_id=ticket_id, customer_id=customer_id, product_id=product_id,
            status__in=["OPEN", "IN_PROGRESS"],
        ).first()
        if ticket is None or not CustomerProduct.objects.using("tms").select_for_update().filter(
                customer_id=customer_id, product_id=product_id).exists():
            raise TargetChanged("Ticket requires verification")

        # Check whether this email already has a comment.
        if message_id:
            existing_comment = (
                TicketComment.objects.using("tms")
                .filter(message_id=message_id)
                .first()
            )

            if existing_comment:
                if existing_comment.ticket_id != ticket_id:
                    raise ValueError("Email already belongs to a different ticket")
                return {
                    "ticket_id": ticket.ticket_id,
                    "status": ticket.status,
                    "comment_id": existing_comment.id,
                    "message": "Follow-up comment already exists",
                }

        # Verify worker ownership before inserting a new comment.
        if processing_token is not None:
            assert_processing_ownership(
                message_id,
                processing_token,
            )

        try:
            # Nested transaction creates a savepoint.
            with transaction.atomic(using="tms"):
                ticket_comment = TicketComment.objects.using("tms").create(
                    ticket=ticket,
                    comment=comment,
                    message_id=message_id,
                    thread_id=thread_id,
                    created_at=datetime.now(timezone.utc).isoformat(),
                )

        except IntegrityError:
            # Another request may have inserted the same comment.
            if message_id:
                existing_comment = (
                    TicketComment.objects.using("tms")
                    .filter(message_id=message_id)
                    .first()
                )

                if existing_comment:
                    if existing_comment.ticket_id != ticket_id:
                        raise ValueError("Email already belongs to a different ticket")
                    return {
                        "ticket_id": ticket.ticket_id,
                        "status": ticket.status,
                        "comment_id": existing_comment.id,
                        "message": "Follow-up comment already exists",
                    }

            raise

    return {
        "ticket_id": ticket.ticket_id,
        "status": ticket.status,
        "comment_id": ticket_comment.id,
        "message": "Follow-up comment added successfully",
    }
