
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone as dt_timezone
from uuid import uuid4

from django.db import IntegrityError, transaction
from django.utils import timezone

from tickets.models import (
    ProcessedMessage,
    Ticket,
    TicketComment,
    AuditLog,
)


@dataclass(frozen=True)
class Reservation:
    status: str
    token: str | None = None


def reserve_message(
    message_id: str,
    thread_id: str | None = None,
) -> Reservation:
    """Reserve an email with a unique worker ownership token."""

    if not message_id or not message_id.strip():
        raise ValueError("Email message_id cannot be empty")

    now = timezone.now()
    token = uuid4().hex

    with transaction.atomic(using="tms"):
        row = (
            ProcessedMessage.objects.using("tms")
            .filter(message_id=message_id)
            .first()
        )

        if row:
            if row.status == "COMPLETED":
                return Reservation("COMPLETED")

            if row.status == "PROCESSING":
                return Reservation("IN_PROGRESS")

            if row.status == "FAILED":
                updated = (
                    ProcessedMessage.objects.using("tms")
                    .filter(
                        message_id=message_id,
                        status="FAILED",
                    )
                    .update(
                        status="PROCESSING",
                        thread_id=thread_id,
                        processed_at=now,
                        processing_started_at=now,
                        processing_token=token,
                    )
                )

                if updated == 1:
                    return Reservation("RESERVED", token)

                latest = (
                    ProcessedMessage.objects.using("tms")
                    .get(message_id=message_id)
                )

                if latest.status == "COMPLETED":
                    return Reservation("COMPLETED")

                if latest.status == "PROCESSING":
                    return Reservation("IN_PROGRESS")

                raise RuntimeError(
                    f"Unexpected processing status: {latest.status}"
                )

            raise RuntimeError(
                f"Unexpected processing status: {row.status}"
            )

        try:
            with transaction.atomic(using="tms"):
                ProcessedMessage.objects.using("tms").create(
                    message_id=message_id,
                    thread_id=thread_id,
                    processed_at=now,
                    status="PROCESSING",
                    processing_started_at=now,
                    processing_token=token,
                )

            return Reservation("RESERVED", token)

        except IntegrityError:
            latest = (
                ProcessedMessage.objects.using("tms")
                .filter(message_id=message_id)
                .first()
            )

            if latest:
                if latest.status == "COMPLETED":
                    return Reservation("COMPLETED")

                if latest.status == "PROCESSING":
                    return Reservation("IN_PROGRESS")

            raise


def assert_processing_ownership(
    message_id: str,
    token: str,
) -> None:
    """
    Verify ownership and refresh the processing lease.

    Must be called inside the same TMS transaction as a protected
    database write whenever possible.
    """

    if not token:
        raise RuntimeError("Processing ownership token is required")

    updated = (
        ProcessedMessage.objects.using("tms")
        .filter(
            message_id=message_id,
            status="PROCESSING",
            processing_token=token,
        )
        .update(processing_started_at=timezone.now())
    )

    if updated != 1:
        raise RuntimeError(
            f"Processing ownership lost for email {message_id}"
        )


def heartbeat_message(
    message_id: str,
    token: str,
) -> None:
    """Refresh the lease for the current processing worker."""

    assert_processing_ownership(message_id, token)


def complete_message(
    message_id: str,
    token: str,
) -> None:
    """Complete an email only when the worker still owns its token."""

    updated = (
        ProcessedMessage.objects.using("tms")
        .filter(
            message_id=message_id,
            status="PROCESSING",
            processing_token=token,
        )
        .update(
            status="COMPLETED",
            processed_at=timezone.now(),
            processing_started_at=None,
            processing_token=None,
        )
    )

    if updated != 1:
        raise RuntimeError(
            f"Could not complete processing for {message_id}: "
            "ownership lost or status changed"
        )


def fail_message(
    message_id: str,
    token: str,
) -> None:
    """Mark an email failed only when the worker still owns its token."""

    updated = (
        ProcessedMessage.objects.using("tms")
        .filter(
            message_id=message_id,
            status="PROCESSING",
            processing_token=token,
        )
        .update(
            status="FAILED",
            processing_started_at=None,
            processing_token=None,
        )
    )

    if updated != 1:
        raise RuntimeError(
            f"Could not mark processing failed for {message_id}: "
            "ownership lost or status changed"
        )


def recover_stale_processing_messages(
    stale_after_minutes: int = 30,
    dry_run: bool = True,
):
    """
    Recover abandoned processing attempts.

    Existing tickets or comments become COMPLETED.
    Attempts without completed work become FAILED.
    Recovery invalidates the previous worker token.

    Records without a valid token require manual attention.
    Dry-run is enabled by default.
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

    now = datetime.now(dt_timezone.utc)
    cutoff = now - timedelta(minutes=stale_after_minutes)

    actions = []
    active_messages = []
    manual_attention = []

    with transaction.atomic(using="tms"):
        rows = list(
            ProcessedMessage.objects.using("tms")
            .filter(status="PROCESSING")
            .order_by("message_id")
            .values(
                "message_id",
                "processing_started_at",
                "processing_token",
            )
        )

        for row in rows:
            message_id = row["message_id"]
            timestamp = row["processing_started_at"]
            token = row["processing_token"]

            if not message_id or not timestamp:
                manual_attention.append({
                    "message_id": message_id,
                    "reason": "Missing message ID or processing timestamp",
                })
                continue

            if not token:
                manual_attention.append({
                    "message_id": message_id,
                    "reason": "Missing processing ownership token",
                })
                continue

            try:
                started_at = datetime.fromisoformat(timestamp)

                if started_at.tzinfo is None:
                    raise ValueError("Timestamp has no timezone")

                started_at = started_at.astimezone(dt_timezone.utc)

            except (ValueError, TypeError):
                manual_attention.append({
                    "message_id": message_id,
                    "reason": "Invalid processing timestamp",
                })
                continue

            if started_at > cutoff:
                active_messages.append(message_id)
                continue

            ticket = (
                Ticket.objects.using("tms")
                .filter(message_id=message_id)
                .values("ticket_id")
                .first()
            )

            comment = None

            if not ticket:
                comment = (
                    TicketComment.objects.using("tms")
                    .filter(message_id=message_id)
                    .values("id")
                    .first()
                )

            if ticket:
                new_status = "COMPLETED"
                action_name = "MARK_COMPLETED_TICKET"

            elif comment:
                new_status = "COMPLETED"
                action_name = "MARK_COMPLETED_COMMENT"

            else:
                new_status = "FAILED"
                action_name = "MARK_FAILED_FOR_RETRY"

            action = {
                "message_id": message_id,
                "action": action_name,
                "new_status": new_status,
                "ticket_id": ticket["ticket_id"] if ticket else None,
                "applied": False,
            }

            if not dry_run:
                updated = (
                    ProcessedMessage.objects.using("tms")
                    .filter(
                        message_id=message_id,
                        status="PROCESSING",
                        processing_started_at=timestamp,
                        processing_token=token,
                    )
                    .update(
                        status=new_status,
                        processed_at=timezone.now(),
                        processing_started_at=None,
                        processing_token=None,
                    )
                )

                if updated == 1:
                    AuditLog.objects.using("tms").create(
                        message_id=message_id,
                        stage="EMAIL_RECOVERY",
                        detail=(
                            f"Stale email recovered. "
                            f"New status: {new_status}"
                        ),
                        created_at=timezone.now().isoformat(),
                    )

                    action["applied"] = True

            actions.append(action)

    return {
        "status": "success",
        "dry_run": dry_run,
        "stale_after_minutes": stale_after_minutes,
        "actions": actions,
        "active_messages": active_messages,
        "manual_attention": manual_attention,
    }
