import json
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings
from tickets.processing_service import Reservation


@override_settings(
    N8N_API_TOKEN="test-n8n-token",
    REVIEW_API_TOKEN="test-review-token",
)
class EmailAPI_Tests(SimpleTestCase):

    def setUp(self):
        self.url = "/process-email"
        self.headers = {
            "HTTP_AUTHORIZATION": "Bearer test-n8n-token"
        }
        self.payload = {
            "message_id": "automated-test-001",
            "sender_email": "test@example.com",
            "subject": "Device technical issue",
            "body": "Testing email processing."
        }

    def test_missing_token_returns_401(self):
        response = self.client.post(
            self.url,
            data=json.dumps(self.payload),
            content_type="application/json"
        )
        self.assertEqual(response.status_code, 401)

    def test_invalid_token_returns_401(self):
        response = self.client.post(
            self.url,
            data=json.dumps(self.payload),
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer wrong-token"
        )
        self.assertEqual(response.status_code, 401)

    def test_missing_required_fields_returns_400(self):
        response = self.client.post(
            self.url,
            data=json.dumps({
                "message_id": "automated-test-002",
                "sender_email": "test@example.com"
            }),
            content_type="application/json",
            **self.headers
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("subject", response.json()["missing_fields"])
        self.assertIn("body", response.json()["missing_fields"])

    def test_invalid_json_returns_400(self):
        response = self.client.post(
            self.url,
            data='{"message_id":',
            content_type="application/json",
            **self.headers
        )
        self.assertEqual(response.status_code, 400)

    @patch("tickets.views.process_email")
    def test_valid_email_calls_workflow(self, mock_process):
        result = Mock()
        result.model_dump.return_value = {
            "message_id": "automated-test-001",
            "action": "AUTO_CREATED"
        }
        mock_process.return_value = result

        response = self.client.post(
            self.url,
            data=json.dumps(self.payload),
            content_type="application/json",
            **self.headers
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["action"], "AUTO_CREATED")
        mock_process.assert_called_once()

    def test_get_method_returns_405(self):
        response = self.client.get(
            self.url,
            **self.headers
        )
        self.assertEqual(response.status_code, 405)


@override_settings(REVIEW_API_TOKEN="test-review-token")
class ReviewAPI_Tests(SimpleTestCase):

    def setUp(self):
        self.headers = {
            "HTTP_AUTHORIZATION": "Bearer test-review-token"
        }

    def test_review_queue_without_token_returns_401(self):
        response = self.client.get("/review-queue")
        self.assertEqual(response.status_code, 401)

    def test_invalid_review_id_returns_400(self):
        response = self.client.post(
            "/review-approve",
            data=json.dumps({"review_id": -10}),
            content_type="application/json",
            **self.headers
        )
        self.assertEqual(response.status_code, 400)

    def test_boolean_review_id_returns_400(self):
        response = self.client.post(
            "/review-approve",
            data=json.dumps({"review_id": True}),
            content_type="application/json",
            **self.headers
        )
        self.assertEqual(response.status_code, 400)

    @patch("tickets.views.approve_review")
    def test_already_approved_review_returns_409(self, mock_approve):
        mock_approve.return_value = {
            "status": "error",
            "message": "Review record is not pending",
            "current_status": "APPROVED"
        }

        response = self.client.post(
            "/review-approve",
            data=json.dumps({"review_id": 66}),
            content_type="application/json",
            **self.headers
        )

        self.assertEqual(response.status_code, 409)
        mock_approve.assert_called_once()

    def test_get_review_approve_returns_405(self):
        response = self.client.get(
            "/review-approve",
            **self.headers
        )
        self.assertEqual(response.status_code, 405)


from app.models import EmailInput, AIAnalysis
from unittest.mock import patch


class WorkflowDecisionTests(SimpleTestCase):

    def setUp(self):
        # No database in these decision-only tests. Integration tests use real transactions.
        for stub in (patch("tickets.workflow.transaction"),
                     patch("tickets.workflow.assert_processing_ownership"),
                     patch("tickets.workflow.SEMANTIC_DUPLICATE_REVIEW_ENABLED", False)):
            stub.start()
            self.addCleanup(stub.stop)
        self.email = EmailInput(
            message_id="workflow-automated-test-001",
            thread_id="workflow-thread-001",
            sender_email="test@example.com",
            subject="Device technical issue",
            body="The device is malfunctioning."
        )

        self.ai = AIAnalysis(
            category="TECHNICAL_ISSUE",
            is_ticket=True,
            customer_email="test@example.com",
            product_name="Device X Pro",
            model="DX200",
            site="Hyderabad",
            issue_summary="Device malfunction",
            issue_description="Device is not working.",
            issue_category="PRODUCT_MALFUNCTION",
            priority="HIGH",
            confidence_score=0.95
        )

        self.customer = {
            "matched": True,
            "customer_id": "C001",
            "name": "Test Customer"
        }

        self.product = {
            "matched": True,
            "product_id": "P002",
            "product_name": "Device X Pro"
        }

        self.new_duplicate = {
            "status": "NEW",
            "reason": "No open matching ticket",
            "similarity": 0.0
        }
    
    def test_in_progress_email_is_not_processed_again(self):
        with patch(
            "tickets.workflow.reserve_message",
            return_value=Reservation("IN_PROGRESS")
        ), patch(
            "tickets.workflow.analyze_email",
            return_value=self.ai
        ) as analyze, patch(
            "tickets.workflow.complete_message"
        ) as complete:

            from tickets.workflow import process_email
            result = process_email(self.email)

            self.assertEqual(result.action, "PROCESSING")
            self.assertEqual(
                result.review_reason,
                "This email is already being processed"
            )

            analyze.assert_called_once_with(self.email)
            complete.assert_not_called()

    def test_failed_email_can_be_retried(self):
        with patch(
            "tickets.workflow.reserve_message",
            return_value=Reservation("RESERVED", "test-token")
        ), patch(
            "tickets.workflow.complete_message"
        ) as complete, patch(
            "tickets.workflow._audit"
        ), patch(
            "tickets.workflow.analyze_email",
            return_value=self.ai
        ), patch(
            "tickets.workflow.match_customer",
            return_value=self.customer
        ), patch(
            "tickets.workflow.match_product",
            return_value=self.product
        ), patch(
            "tickets.workflow.check_duplicate",
            return_value=self.new_duplicate
        ), patch(
            "tickets.workflow.create_ticket",
            return_value={
                "ticket_id": "TMS-RETRY001",
                "status": "OPEN"
            }
        ):

            from tickets.workflow import process_email
            result = process_email(self.email)

            self.assertEqual(result.action, "AUTO_CREATED")
            complete.assert_called_once_with(
                self.email.message_id, "test-token"
            )

    def common_patches(self):
        patches = [
            patch("tickets.workflow.reserve_message", return_value=Reservation("RESERVED", "test-token")),
            patch("tickets.workflow.complete_message"),
            patch("tickets.workflow.fail_message"),
            patch("tickets.workflow._audit"),
            patch("tickets.workflow.analyze_email", return_value=self.ai),
            patch("tickets.workflow.match_customer", return_value=self.customer),
            patch("tickets.workflow.match_product", return_value=self.product),
            patch("tickets.workflow.check_duplicate", return_value=self.new_duplicate),
            patch("tickets.workflow._queue_review"),
        ]
        return patches

    def test_auto_created(self):
        with patch("tickets.workflow.create_ticket", return_value={
            "ticket_id": "TMS-TEST001",
            "status": "OPEN"
        }) as create:
            with patch("tickets.workflow.reserve_message", return_value=Reservation("RESERVED", "test-token")), \
                 patch("tickets.workflow.complete_message"), \
                 patch("tickets.workflow._audit"), \
                 patch("tickets.workflow.analyze_email", return_value=self.ai), \
                 patch("tickets.workflow.match_customer", return_value=self.customer), \
                 patch("tickets.workflow.match_product", return_value=self.product), \
                 patch("tickets.workflow.check_duplicate", return_value=self.new_duplicate), \
                 patch("tickets.workflow._queue_review"):

                from tickets.workflow import process_email
                result = process_email(self.email)

                self.assertEqual(result.action, "AUTO_CREATED")
                create.assert_called_once()

    def test_no_ticket_for_sales_email(self):
        sales_ai = self.ai.model_copy(update={
            "category": "SALES_QUERY",
            "is_ticket": False
        })

        with patch("tickets.workflow.reserve_message", return_value=Reservation("RESERVED", "test-token")), \
             patch("tickets.workflow.complete_message"), \
             patch("tickets.workflow._audit"), \
             patch("tickets.workflow.analyze_email", return_value=sales_ai), \
             patch("tickets.workflow.match_customer", return_value=self.customer), \
             patch("tickets.workflow.create_ticket") as create:

            from tickets.workflow import process_email
            result = process_email(self.email)

            self.assertEqual(result.action, "NO_TICKET")
            create.assert_not_called()

    def test_human_review_for_unknown_product(self):
        with patch("tickets.workflow.reserve_message", return_value=Reservation("RESERVED", "test-token")), \
             patch("tickets.workflow.complete_message"), \
             patch("tickets.workflow._audit"), \
             patch("tickets.workflow.analyze_email", return_value=self.ai), \
             patch("tickets.workflow.match_customer", return_value=self.customer), \
             patch("tickets.workflow.match_product", return_value={
                 "matched": False,
                 "reason": "Product not identified"
             }), \
             patch("tickets.workflow._queue_review") as queue:

            from tickets.workflow import process_email
            result = process_email(self.email)

            self.assertEqual(result.action, "HUMAN_REVIEW")
            queue.assert_called_once()

    def test_updated_existing_ticket(self):
        self.email.subject = "Service update TMS-1234ABCD"
        duplicate = {
            "status": "DUPLICATE",
            "reason": "Explicit ticket ID reference",
            "ticket_id": "TMS-1234ABCD",
            "similarity": 1.0
        }

        with patch("tickets.workflow.reserve_message", return_value=Reservation("RESERVED", "test-token")), \
             patch("tickets.workflow.complete_message"), \
             patch("tickets.workflow._audit"), \
             patch("tickets.workflow.analyze_email", return_value=self.ai), \
             patch("tickets.workflow.match_customer", return_value=self.customer), \
             patch("tickets.workflow.match_product", return_value=self.product), \
             patch("tickets.workflow.check_duplicate", return_value=duplicate), \
             patch("tickets.workflow.update_ticket", return_value={
                 "ticket_id": "TMS-1234ABCD",
                 "status": "OPEN"
             }) as update, \
             patch("tickets.workflow.create_ticket") as create:

            from tickets.workflow import process_email
            result = process_email(self.email)

            self.assertEqual(result.action, "UPDATED_EXISTING_TICKET")
            update.assert_called_once()
            create.assert_not_called()

    def test_already_processed(self):
        with patch("tickets.workflow.reserve_message", return_value=Reservation("COMPLETED")), \
             patch("tickets.workflow.analyze_email", return_value=self.ai), \
             patch("tickets.workflow.complete_message") as complete:

            from tickets.workflow import process_email
            result = process_email(self.email)

            self.assertEqual(result.action, "ALREADY_PROCESSED")
            complete.assert_not_called()

    def test_low_confidence_no_auto_create(self):
        low_ai = self.ai.model_copy(update={
            "confidence_score": 0.40
        })

        with patch("tickets.workflow.reserve_message", return_value=Reservation("RESERVED", "test-token")), \
             patch("tickets.workflow.complete_message"), \
             patch("tickets.workflow._audit"), \
             patch("tickets.workflow.analyze_email", return_value=low_ai), \
             patch("tickets.workflow.match_customer", return_value=self.customer), \
             patch("tickets.workflow.match_product", return_value=self.product), \
             patch("tickets.workflow.check_duplicate", return_value=self.new_duplicate), \
             patch("tickets.workflow.create_ticket") as create, \
             patch("tickets.workflow._queue_review") as queue:

            from tickets.workflow import process_email
            result = process_email(self.email)

            self.assertEqual(result.action, "NO_AUTO_CREATE")
            create.assert_not_called()
            queue.assert_not_called()

    def test_processing_failure_marks_message_failed(self):
        with patch("tickets.workflow.reserve_message", return_value=Reservation("RESERVED", "test-token")), \
             patch("tickets.workflow.fail_message") as fail, \
             patch("tickets.workflow._process_email_reserved", side_effect=ValueError("Test failure")):

            from tickets.workflow import process_email

            with self.assertRaises(ValueError):
                process_email(self.email)

            fail.assert_called_once_with(
                self.email.message_id, "test-token"
            )


class ProcessingReservationTests(SimpleTestCase):

    def test_failed_message_is_reserved_again(self):
        from contextlib import nullcontext
        from tickets.models import ProcessedMessage
        from tickets.processing_service import reserve_message

        failed_row = Mock(status="FAILED")
        queryset = Mock()
        queryset.first.return_value = failed_row
        queryset.update.return_value = 1
        queryset.filter.return_value = queryset

        with patch.object(
            ProcessedMessage.objects,
            "using",
            return_value=queryset
        ), patch(
            "tickets.processing_service.transaction.atomic",
            return_value=nullcontext()
        ):
            result = reserve_message("retry-test-001", "thread-001")

        self.assertEqual(result.status, "RESERVED")
        self.assertTrue(result.token)
        queryset.update.assert_called_once()

        update_fields = queryset.update.call_args.kwargs
        self.assertEqual(update_fields["status"], "PROCESSING")
        self.assertEqual(update_fields["thread_id"], "thread-001")
        self.assertIsNotNone(update_fields["processing_started_at"])

    def test_retry_race_returns_in_progress(self):
        from contextlib import nullcontext
        from tickets.models import ProcessedMessage
        from tickets.processing_service import reserve_message

        failed_row = Mock(status="FAILED")
        processing_row = Mock(status="PROCESSING")

        queryset = Mock()
        queryset.first.return_value = failed_row
        queryset.update.return_value = 0
        queryset.get.return_value = processing_row
        queryset.filter.return_value = queryset

        with patch.object(
            ProcessedMessage.objects,
            "using",
            return_value=queryset
        ), patch(
            "tickets.processing_service.transaction.atomic",
            return_value=nullcontext()
        ):
            result = reserve_message("retry-test-002", "thread-002")

        self.assertEqual(result.status, "IN_PROGRESS")
        queryset.update.assert_called_once()

class StaleEmailRecoveryTests(SimpleTestCase):

    def test_dry_run_does_not_modify_database(self):
        from datetime import datetime, timedelta, timezone
        from tickets.models import ProcessedMessage, Ticket, TicketComment
        from tickets.processing_service import recover_stale_processing_messages

        old_timestamp = (
            datetime.now(timezone.utc) - timedelta(minutes=45)
        ).isoformat()

        processed_qs = Mock()
        processed_qs.filter.return_value = processed_qs
        processed_qs.order_by.return_value = processed_qs
        processed_qs.values.return_value = [{
            "message_id": "stale-test-001",
            "processing_started_at": old_timestamp,
            "processing_token": "test-token",
        }]

        ticket_qs = Mock()
        ticket_qs.filter.return_value = ticket_qs
        ticket_qs.values.return_value = ticket_qs
        ticket_qs.first.return_value = None

        comment_qs = Mock()
        comment_qs.filter.return_value = comment_qs
        comment_qs.values.return_value = comment_qs
        comment_qs.first.return_value = None

        with patch.object(
            ProcessedMessage.objects,
            "using",
            return_value=processed_qs
        ), patch.object(
            Ticket.objects,
            "using",
            return_value=ticket_qs
        ), patch.object(
            TicketComment.objects,
            "using",
            return_value=comment_qs
        ), patch(
            "tickets.processing_service.transaction.atomic"
        ) as atomic:

            atomic.return_value.__enter__ = Mock(return_value=None)
            atomic.return_value.__exit__ = Mock(return_value=False)

            result = recover_stale_processing_messages(dry_run=True)

        self.assertEqual(result["status"], "success")
        self.assertTrue(result["dry_run"])
        self.assertEqual(len(result["actions"]), 1)
        self.assertEqual(
            result["actions"][0]["action"],
            "MARK_FAILED_FOR_RETRY"
        )
        self.assertFalse(result["actions"][0]["applied"])

        processed_qs.update.assert_not_called()


    def _run_recovery_with_existing_record(self, ticket=None, comment=None):
        from datetime import datetime, timedelta, timezone
        from tickets.models import ProcessedMessage, Ticket, TicketComment
        from tickets.processing_service import recover_stale_processing_messages

        old_timestamp = (
            datetime.now(timezone.utc) - timedelta(minutes=45)
        ).isoformat()

        processed_qs = Mock()
        processed_qs.filter.return_value = processed_qs
        processed_qs.order_by.return_value = processed_qs
        processed_qs.values.return_value = [{
            "message_id": "stale-test-existing",
            "processing_started_at": old_timestamp,
            "processing_token": "test-token",
        }]

        ticket_qs = Mock()
        ticket_qs.filter.return_value = ticket_qs
        ticket_qs.values.return_value = ticket_qs
        ticket_qs.first.return_value = ticket

        comment_qs = Mock()
        comment_qs.filter.return_value = comment_qs
        comment_qs.values.return_value = comment_qs
        comment_qs.first.return_value = comment

        with patch.object(
            ProcessedMessage.objects, "using", return_value=processed_qs
        ), patch.object(
            Ticket.objects, "using", return_value=ticket_qs
        ), patch.object(
            TicketComment.objects, "using", return_value=comment_qs
        ), patch(
            "tickets.processing_service.transaction.atomic"
        ) as atomic:

            atomic.return_value.__enter__ = Mock(return_value=None)
            atomic.return_value.__exit__ = Mock(return_value=False)

            result = recover_stale_processing_messages(dry_run=True)

        return result, ticket_qs, comment_qs

    def test_existing_ticket_is_detected(self):
        result, ticket_qs, comment_qs = self._run_recovery_with_existing_record(
            ticket={"ticket_id": "TMS-1234ABCD"}
        )

        self.assertEqual(
            result["actions"][0]["action"],
            "MARK_COMPLETED_TICKET"
        )
        self.assertEqual(
            result["actions"][0]["new_status"],
            "COMPLETED"
        )
        self.assertFalse(result["actions"][0]["applied"])
        comment_qs.filter.assert_not_called()

    def test_existing_comment_is_detected(self):
        result, ticket_qs, comment_qs = self._run_recovery_with_existing_record(
            comment={"id": 25}
        )

        self.assertEqual(
            result["actions"][0]["action"],
            "MARK_COMPLETED_COMMENT"
        )
        self.assertEqual(
            result["actions"][0]["new_status"],
            "COMPLETED"
        )
        self.assertFalse(result["actions"][0]["applied"])
        ticket_qs.first.assert_called_once()


    def _run_recovery_with_timestamp(self, timestamp):
        from tickets.models import ProcessedMessage
        from tickets.processing_service import recover_stale_processing_messages

        processed_qs = Mock()
        processed_qs.filter.return_value = processed_qs
        processed_qs.order_by.return_value = processed_qs
        processed_qs.values.return_value = [{
            "message_id": "stale-test-timestamp",
            "processing_started_at": timestamp,
            "processing_token": "test-token",
        }]

        with patch.object(
            ProcessedMessage.objects,
            "using",
            return_value=processed_qs
        ), patch(
            "tickets.processing_service.transaction.atomic"
        ) as atomic:

            atomic.return_value.__enter__ = Mock(return_value=None)
            atomic.return_value.__exit__ = Mock(return_value=False)

            result = recover_stale_processing_messages(dry_run=True)

        return result, processed_qs

    def test_recent_processing_message_is_left_untouched(self):
        from datetime import datetime, timezone

        timestamp = datetime.now(timezone.utc).isoformat()

        result, processed_qs = self._run_recovery_with_timestamp(timestamp)

        self.assertEqual(
            result["active_messages"],
            ["stale-test-timestamp"]
        )
        self.assertEqual(result["actions"], [])
        processed_qs.update.assert_not_called()

    def test_missing_timestamp_requires_manual_attention(self):
        result, processed_qs = self._run_recovery_with_timestamp(None)

        self.assertEqual(len(result["manual_attention"]), 1)
        self.assertIn(
            "Missing",
            result["manual_attention"][0]["reason"]
        )
        processed_qs.update.assert_not_called()

    def test_invalid_timestamp_requires_manual_attention(self):
        result, processed_qs = self._run_recovery_with_timestamp(
            "not-a-valid-timestamp"
        )

        self.assertEqual(len(result["manual_attention"]), 1)
        self.assertIn(
            "Invalid",
            result["manual_attention"][0]["reason"]
        )
        processed_qs.update.assert_not_called()
