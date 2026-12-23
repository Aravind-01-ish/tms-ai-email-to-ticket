
import csv
import json
import logging
from pathlib import Path

from django.http import JsonResponse
from django.db.models import Case, F, TextField, Value, When
from django.views.decorators.cache import never_cache
from pydantic import ValidationError
from django.views.decorators.csrf import csrf_exempt

from app.models import EmailInput
from .authentication import require_api_token
from .models import ReviewQueue
from .review_service import approve_review, reject_review, ignore_review
from .workflow import process_email
from django.shortcuts import render
from .models import Customer, Product, Ticket


logger = logging.getLogger(__name__)


def health_check(request):
    if request.method != "GET":
        return JsonResponse(
            {"status": "error", "message": "Only GET method is allowed"},
            status=405
        )

    try:
        ReviewQueue.objects.using("tms").count()
        return JsonResponse({
            "status": "healthy",
            "service": "Django TMS Email-to-Ticket API",
            "database": "connected"
        })
    except Exception:
        logger.exception("Health check failed")
        return JsonResponse({
            "status": "unhealthy",
            "database": "unavailable"
        }, status=503)


@require_api_token("N8N_API_TOKEN")
@csrf_exempt
def process_email_view(request):
    if request.method != "POST":
        return JsonResponse(
            {"status": "error", "message": "Only POST method is allowed"},
            status=405
        )

    try:
        email_data = json.loads(request.body)

        if not isinstance(email_data, dict):
            return JsonResponse(
                {"status": "error", "message": "Request body must be a JSON object"},
                status=400
            )

        required_fields = ["message_id", "sender_email", "subject", "body"]

        missing_fields = [
            field for field in required_fields
            if not isinstance(email_data.get(field), str)
            or not email_data.get(field).strip()
        ]

        if missing_fields:
            return JsonResponse({
                "status": "error",
                "message": "Required fields are missing or empty",
                "missing_fields": missing_fields
            }, status=400)

        try:
            email = EmailInput(
                message_id=email_data.get("message_id", ""),
                thread_id=email_data.get("thread_id", ""),
                sender_email=email_data.get("sender_email", ""),
                sender_name=email_data.get("sender_name", ""),
                subject=email_data.get("subject", ""),
                body=email_data.get("body", ""),
                received_at=email_data.get("received_at", ""),
                attachment_metadata=email_data.get("attachment_metadata", [])
            )

        except ValidationError:
            return JsonResponse({"status": "error", "message": "Invalid email fields"}, status=400)

        result = process_email(email)
        return JsonResponse(result.model_dump())

    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse(
            {"status": "error", "message": "Invalid JSON data"},
            status=400
        )
    except Exception:
        logger.error("Email processing failed")
        return JsonResponse(
            {"status": "error", "message": "An internal server error occurred"},
            status=500
        )




@require_api_token("REVIEW_API_TOKEN")
@csrf_exempt
def save_csv_row(request):
    if request.method != "POST":
        return JsonResponse(
            {"status": "error", "message": "Only POST method is allowed"},
            status=405
        )

    try:
        data = json.loads(request.body)

        if not isinstance(data, dict):
            return JsonResponse(
                {"status": "error", "message": "Request body must be a JSON object"},
                status=400
            )

        fieldnames = [
            "message_id",
            "action",
            "customer_matched",
            "customer_id",
            "customer_name",
            "product_matched",
            "product_id",
            "product_name",
            "issue_category",
            "priority",
            "confidence_score",
            "duplicate_status",
            "ticket_id",
            "ticket_status",
            "review_reason",
        ]

        message_id = str(data.get("message_id", "")).strip()
        action = str(data.get("action", "")).strip()

        if not message_id:
            return JsonResponse(
                {"status": "error", "message": "message_id is required"},
                status=400
            )

        csv_file = (
            Path(__file__).resolve().parents[2]
            / "data"
            / "email_results.csv"
        )

        csv_file.parent.mkdir(parents=True, exist_ok=True)

        if action == "ALREADY_PROCESSED":
            return JsonResponse({
                "status": "skipped",
                "message": "Already processed email was not added to CSV"
            })

        # Check existing records using the message_id column.
        if csv_file.exists() and csv_file.stat().st_size > 0:
            with csv_file.open(
                "r", newline="", encoding="utf-8-sig"
            ) as file:
                reader = csv.DictReader(file)
                if reader.fieldnames and "message_id" in reader.fieldnames:
                    for row in reader:
                        if row.get("message_id", "").strip() == message_id:
                            return JsonResponse({
                                "status": "skipped",
                                "message": "This email already exists in CSV"
                            })

        row_data = {key: data.get(key, "") for key in fieldnames}

        with csv_file.open(
            "a", newline="", encoding="utf-8"
        ) as file:
            writer = csv.DictWriter(file, fieldnames=fieldnames)

            if csv_file.stat().st_size == 0:
                writer.writeheader()

            writer.writerow(row_data)

        return JsonResponse({
            "status": "success",
            "message": "Data saved to CSV successfully"
        })

    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse(
            {"status": "error", "message": "Invalid JSON data"},
            status=400
        )

    except Exception:
        logger.exception("Error while saving CSV row")
        return JsonResponse(
            {"status": "error", "message": "An internal server error occurred"},
            status=500
        )


@require_api_token("REVIEW_API_TOKEN")
@never_cache
def review_queue(request):
    if request.method != "GET":
        return JsonResponse(
            {"status": "error", "message": "Only GET method is allowed"},
            status=405
        )

    try:
        rows = (
            ReviewQueue.objects.using("tms")
            .order_by("-id")
            .values(
                "id",
                "message_id",
                "reason",
                "status",
                "created_at",
                visible_payload=Case(
                    When(status="PENDING", then=F("payload")),
                    default=Value(None), output_field=TextField(),
                ),
            )
        )

        result = list(rows)
        for row in result:
            row["payload"] = row.pop("visible_payload")
        return JsonResponse(result, safe=False)

    except Exception:
        logger.exception("Error while retrieving review queue")
        return JsonResponse(
            {"status": "error", "message": "Unable to retrieve review queue"},
            status=500
        )


def _review_action(request, action_function, action_name):
    if request.method != "POST":
        return JsonResponse(
            {"status": "error", "message": "Only POST method is allowed"},
            status=405
        )

    try:
        data = json.loads(request.body)

        if not isinstance(data, dict):
            return JsonResponse(
                {"status": "error", "message": "Request body must be a JSON object"},
                status=400
            )

        review_id = data.get("review_id")

        if (
            isinstance(review_id, bool)
            or not isinstance(review_id, int)
            or review_id <= 0
        ):
            return JsonResponse(
                {"status": "error", "message": "A valid positive review_id is required"},
                status=400
            )

        reason = data.get("reason")
        corrections = data.get("corrections", {})

        if reason is not None and not isinstance(reason, str):
            return JsonResponse(
                {"status": "error", "message": "Reason must be text"},
                status=400
            )

        if not isinstance(corrections, dict):
            return JsonResponse(
                {"status": "error", "message": "Corrections must be a JSON object"},
                status=400
            )

        if action_name == "approve":
            result = action_function(review_id, corrections)
        else:
            result = action_function(review_id, reason)

        if result.get("status") == "success":
            return JsonResponse(result, status=200)

        message = result.get("message", "")

        if "not found" in message.lower():
            status_code = 404
        elif (
            "not pending" in message.lower()
            or "already being processed" in message.lower()
        ):
            status_code = 409
        else:
            status_code = 400

        return JsonResponse(result, status=status_code)

    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse(
            {"status": "error", "message": "Invalid JSON data"},
            status=400
        )
    except Exception:
        logger.exception("Error during review %s", action_name)
        return JsonResponse(
            {"status": "error", "message": "An internal server error occurred"},
            status=500
        )


@require_api_token("REVIEW_API_TOKEN")
@csrf_exempt
def review_approve(request):
    return _review_action(request, approve_review, "approve")


@require_api_token("REVIEW_API_TOKEN")
@csrf_exempt
def review_reject(request):
    return _review_action(request, reject_review, "reject")


@require_api_token("REVIEW_API_TOKEN")
@csrf_exempt
def review_ignore(request):
    return _review_action(request, ignore_review, "ignore")


@never_cache
def management_dashboard(request):
    """
    Read-only TMS management dashboard.
    All queries explicitly use the existing TMS database.
    """

    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and user.is_active and all(
            user.has_perm("tickets.view_" + kind) for kind in ("ticket", "customer", "product"))):
        return JsonResponse({"status": "error", "message": "Dashboard access denied"}, status=403)
    try:
        total_tickets = Ticket.objects.using("tms").count()
        open_tickets = Ticket.objects.using("tms").filter(
            status__iexact="OPEN"
        ).count()

        total_customers = Customer.objects.using("tms").count()
        total_products = Product.objects.using("tms").count()

        recent_tickets = list(
            Ticket.objects.using("tms")
            .order_by("-created_at")[:50]
            .values(
                "ticket_id",
                "subject",
                "customer_id",
                "product_id",
                "priority",
                "status",
            )
        )

        customers = list(
            Customer.objects.using("tms")
            .order_by("name")
            .values(
                "customer_id",
                "name",
                "email",
                "company_name",
            )
        )

        products = list(
            Product.objects.using("tms")
            .order_by("product_name")
            .values(
                "product_id",
                "product_name",
                "model",
                "site",
            )
        )

        context = {
            "total_tickets": total_tickets,
            "open_tickets": open_tickets,
            "total_customers": total_customers,
            "total_products": total_products,
            "recent_tickets": recent_tickets,
            "customers": customers,
            "products": products,
        }

        return render(
            request,
            "tickets/dashboard.html",
            context
        )

    except Exception:
        logger.exception("Management dashboard failed")
        return JsonResponse(
            {"status": "error", "message": "Unable to load dashboard"},
            status=500
        )
