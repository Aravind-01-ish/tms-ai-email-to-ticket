"""Synthetic HTTP and ORM exercises. Run through verify.py only."""
import json
import unittest
from unittest.mock import patch
from django.db import connections, transaction
from django.test import Client
from tickets.models import (
    AuditLog, Customer, CustomerProduct, Product, Ticket, TicketComment,
    ProcessedMessage, ReviewQueue,
)
from tickets import review_service, workflow
from tickets.test_followup_policy import DEMO_BODY
from app.models import AIAnalysis

ID = "TMS-1234ABCD"
MAIL = "demo@example.test"
DB = "tms"


class IntegrationChecks(unittest.TestCase):
    def setUp(self):
        self.assertEqual(connections[DB].settings_dict["NAME"], ":memory:")
        # Roll back each test, including synthetic fixtures.
        tx = transaction.atomic(using=DB)
        tx.__enter__()
        self.addCleanup(tx.__exit__, None, None, None)
        self.addCleanup(transaction.set_rollback, True, using=DB)
        self.client = Client()
        Customer.objects.using(DB).create(customer_id="C1", email=MAIL, name="Test")
        Product.objects.using(DB).create(product_id="P1", product_name="Device X", model="DX100")
        CustomerProduct.objects.using(DB).create(customer_id="C1", product_id="P1")
        self.ticket = Ticket.objects.using(DB).create(
            ticket_id=ID, customer_id="C1", product_id="P1", status="OPEN",
            subject="Memory failure", description="Settings disappear on restart.",
            message_id="original", thread_id="original-thread")
        self.email = dict(
            message_id="demo-delivery", sender_email=MAIL, thread_id="fresh-thread",
            subject="DX100 losing settings", body=DEMO_BODY.replace("TICKET_ID", ID),
        )
        self.ai = AIAnalysis(
            category="GENERAL_QUERY", is_ticket=False, confidence_score=0.4055060576350909,
            customer_email=MAIL, product_name="Device X", model="DX100", site="Gurgaon")
        self.comments = TicketComment.objects.using(DB)
        self.reviews = ReviewQueue.objects.using(DB)
        self.tickets = Ticket.objects.using(DB)

    def send(self, **fields):
        with patch.object(workflow, "analyze_email", return_value=self.ai):
            res = self.client.post("/process-email", {**self.email, **fields},
                                   content_type="application/json",
                                   HTTP_AUTHORIZATION="Bearer synthetic-mail")
        self.assertEqual(res.status_code, 200)
        return res.json()

    def queue(self, **fields):
        data = self.send(**fields)
        self.assertEqual(data["action"], "HUMAN_REVIEW")
        self.assertIsNone(data["ticket"])
        self.assertEqual(data["duplicate_check"]["method"], "FOLLOWUP_REVIEW")
        self.assertEqual(self.reviews.count(), 1)
        self.assertEqual(self.tickets.count(), 1)
        self.assertEqual(self.comments.count(), 0)
        self.assertEqual(self.reviews.get().status, "PENDING")
        return self.reviews.get().id

    def approve(self, key, **changes):
        data = {"duplicate_resolution": "UPDATE_EXISTING", "existing_ticket_id": ID}
        return self.client.post("/review-approve", {
            "review_id": key, "corrections": {**data, **changes}},
            content_type="application/json", HTTP_AUTHORIZATION="Bearer synthetic-review")

    def assert_blocked(self, key, **changes):
        self.assertEqual(self.approve(key, **changes).status_code, 400)
        self.assertEqual(self.reviews.get().status, "PENDING")
        self.assertEqual(self.tickets.count(), 1)
        self.assertFalse(self.comments.exists())

    def technical(self):
        self.ai = self.ai.model_copy(update={
            "category": "TECHNICAL_ISSUE", "is_ticket": True, "confidence_score": .93,
            "issue_category": "PRODUCT_MALFUNCTION", "priority": "MEDIUM",
            "issue_description": self.email["body"],
        })

    def test_demo_verified_once(self):
        key = self.queue()
        row = self.reviews.get()
        raw = json.loads(row.payload)
        self.assertEqual(raw["ai"], self.ai.model_dump())
        self.assertEqual(raw["email"]["body"], self.email["body"])
        self.assertTrue(AuditLog.objects.using(DB).filter(stage="HUMAN_REVIEW").exists())
        self.assertEqual(self.send()["action"], "ALREADY_PROCESSED")
        self.assertEqual(self.reviews.count(), 1)
        self.assertEqual(self.approve(key).status_code, 200)
        self.assertEqual(self.reviews.get().status, "APPROVED")
        self.assertEqual(self.approve(key).status_code, 409)
        self.assertEqual(self.send()["action"], "ALREADY_PROCESSED")
        self.assertEqual(self.tickets.count(), 1)
        self.assertEqual(self.comments.get().ticket_id, ID)
        self.assertIn("losing its saved settings", self.comments.get().comment)

    def test_missing_or_literal_id_preserves_followup(self):
        key = self.queue(body=DEMO_BODY)
        self.assert_blocked(key, duplicate_resolution="CREATE_NEW")
        self.assert_blocked(key, duplicate_resolution=None)
        self.assertEqual(self.approve(key).status_code, 200)
        self.assertEqual(self.comments.get().ticket_id, ID)

    def test_wrong_product_owner_status(self):
        key = self.queue()
        for attr, value in [("product_id", "P2"), ("customer_id", "C2"), ("status", "CLOSED")]:
            with self.subTest(field=attr):
                old = getattr(self.ticket, attr)
                self.tickets.update(**{attr: value})
                self.assert_blocked(key)
                self.tickets.update(**{attr: old})

    def test_overrides_and_conflicting_id(self):
        key = self.queue()
        for field, value in [("customer_email", "other@example.test"), ("product_name", "X"),
                             ("model", "other"), ("existing_ticket_id", "TMS-11111111"),
                             ("description", "replaced"), ("subject", "new")]:
            with self.subTest(field=field):
                self.assert_blocked(key, **{field: value})

    def test_no_unique_mapping(self):
        key = self.queue()
        Product.objects.using(DB).create(product_id="P3", product_name="Device X", model="DX100")
        CustomerProduct.objects.using(DB).create(customer_id="C1", product_id="P3")
        self.assert_blocked(key)
        CustomerProduct.objects.using(DB).all().delete()
        self.assert_blocked(key)

    def test_unknown_sender(self):
        Customer.objects.using(DB).all().delete()
        key = self.queue()
        self.assert_blocked(key)

    def test_reject_without_ticket(self):
        key = self.queue()
        result = self.client.post("/review-reject", {"review_id": key, "reason": "Unrelated"},
                                  content_type="application/json",
                                  HTTP_AUTHORIZATION="Bearer synthetic-review")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.reviews.get().status, "REJECTED")
        self.assertFalse(self.comments.exists())
        self.assertEqual(self.tickets.count(), 1)

    def test_missing_auth(self):
        key = self.queue()
        result = self.client.post("/review-approve", {"review_id": key},
                                  content_type="application/json")
        self.assertEqual(result.status_code, 401)
        self.assertEqual(self.reviews.get().status, "PENDING")
        self.assertFalse(self.comments.exists())

    def test_failed_review_write_rolls_back(self):
        key = self.queue()
        with patch.object(review_service, "_audit", side_effect=RuntimeError("Test failure")):
            self.assert_blocked(key)
        self.assertEqual(self.approve(key).status_code, 200)
        self.assertEqual(self.comments.count(), 1)

    def test_failed_enqueue_is_retriable(self):
        from app.models import EmailInput
        with patch.object(workflow, "analyze_email", return_value=self.ai), patch.object(
                ReviewQueue, "save", side_effect=RuntimeError("Synthetic failure")):
            with self.assertRaises(RuntimeError):
                workflow.process_email(EmailInput(**self.email))
        self.assertEqual(ProcessedMessage.objects.using(DB).get().status, "FAILED")
        self.assertFalse(self.reviews.exists())
        self.queue()
        self.assertEqual(ProcessedMessage.objects.using(DB).get().status, "COMPLETED")

    def test_sales_still_exits(self):
        self.ai = self.ai.model_copy(update={"category": "SALES_QUERY"})
        self.assertEqual(self.send(subject="Quote", body="Price for two units?")["action"], "NO_TICKET")
        self.assertFalse(self.reviews.exists())
        self.assertFalse(self.comments.exists())

    def test_technical_exact_id_still_updates(self):
        self.technical()
        self.assertEqual(self.send()["action"], "UPDATED_EXISTING_TICKET")
        self.assertEqual(self.comments.get().ticket_id, ID)
        self.assertFalse(self.reviews.exists())

    def test_technical_multiple_ids(self):
        self.technical()
        self.queue(subject=f"{ID} and TMS-22222222")

    def test_technical_stale_reference_cannot_fall_back_to_thread(self):
        self.email["body"] = DEMO_BODY.replace("TICKET_ID", "TMS-11111111")
        self.technical()
        key = self.queue(thread_id="original-thread")
        self.assert_blocked(key)

    def test_genuine_new_complaint(self):
        self.email.update(subject="New leak", body="Fluid leaking from the housing")
        self.technical()
        self.assertEqual(self.send()["action"], "AUTO_CREATED")
        self.assertEqual(self.tickets.count(), 2)
        self.assertFalse(self.comments.exists())

    def test_semantic_fallback_is_review_only(self):
        self.email.update(subject="Startup", body="DX100 won't power on")
        self.technical()
        evidence = {"method": "MINILM_SEMANTIC", "status": "REVIEW", "ticket_id": ID,
                    "candidates": [{"ticket_id": ID, "similarity": .84}]}
        with patch.object(workflow, "SEMANTIC_DUPLICATE_REVIEW_ENABLED", True), patch(
                "app.semantic_duplicate_detector.check_semantic_duplicate", return_value=evidence):
            self.assertEqual(self.send()["action"], "HUMAN_REVIEW")
        self.assertEqual(json.loads(self.reviews.get().payload)["duplicate_check"], evidence)
        self.assertFalse(self.comments.exists())

    def test_technical_quoted_id_is_not_auto_updated(self):
        self.email["body"] = "Another issue.\nOn Tuesday, Support wrote:\n> Case " + ID
        self.technical()
        self.queue()

    def test_technical_unmatched_followup_without_id(self):
        self.email.update(subject="Follow-up", body="Any update on my repair request?")
        self.technical()
        self.queue()

    def test_existing_comment_on_different_target_blocks_approval(self):
        key = self.queue()
        self.comments.create(message_id=self.email["message_id"], ticket_id="TMS-AAAABBBB",
                             comment="other", created_at="2026-12-22")
        self.assertEqual(self.approve(key).status_code, 400)
        self.assertEqual(self.reviews.get().status, "PENDING")
        self.assertEqual(self.comments.count(), 1)

    def test_email_extraction_with_pinned_classifier_prediction(self):
        # Use the real extractor with deterministic model output, no pickle required.
        from app import ai_analyzer
        with patch.object(ai_analyzer, "model") as model, patch.object(
                ai_analyzer, "vectorizer") as vectorizer:
            model.predict.return_value = ["GENERAL_QUERY"]
            score = self.ai.confidence_score
            model.predict_proba.return_value = [[score, 0.30, 0.70 - score]]
            response = self.client.post("/process-email", self.email,
                                        content_type="application/json",
                                        HTTP_AUTHORIZATION="Bearer synthetic-mail")
            vectorizer.transform.assert_called_once()
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["ai"]["model"], "DX100")
        self.assertEqual(result["ai"]["site"], "Gurgaon")
        self.assertFalse(result["ai"]["is_ticket"])
        self.assertEqual(result["action"], "HUMAN_REVIEW")
        self.assertFalse(self.comments.exists())
        self.assertEqual(self.approve(self.reviews.get().id).status_code, 200)
        self.assertEqual(self.comments.get().ticket_id, ID)

    def test_identical_text_needs_a_reviewer(self):
        self.email.update(subject=self.ticket.subject, body=self.ticket.description)
        self.technical()
        data = self.send()
        self.assertEqual(data["action"], "HUMAN_REVIEW")
        self.assertAlmostEqual(data["duplicate_check"]["similarity"], 1)
        self.assertEqual(data["duplicate_check"]["ticket_id"], ID)
        self.assertFalse(self.comments.exists())
        key = self.reviews.get().id
        self.assert_blocked(key, customer_email="other@example.test")
        self.assertEqual(self.approve(key).status_code, 200)
        self.assertEqual(self.comments.get().ticket_id, ID)

    def test_same_thread_alone_needs_review(self):
        self.email.update(body="The screen flickers now.", subject="Another issue")
        self.technical()
        data = self.send(thread_id=self.ticket.thread_id)
        self.assertEqual(data["action"], "HUMAN_REVIEW")
        self.assertEqual(data["duplicate_check"]["method"], "EMAIL_THREAD")
        self.assertEqual(data["duplicate_check"]["ticket_id"], ID)
        self.assertFalse(self.comments.exists())
        self.assertEqual(self.tickets.count(), 1)

    def test_short_general_reply_to_open_thread(self):
        self.queue(thread_id=self.ticket.thread_id, subject="Re: DX100", body="Any news?")

    def test_general_query_different_customer_thread(self):
        self.tickets.update(customer_id="C2")
        data = self.send(thread_id=self.ticket.thread_id, subject="Hours", body="When are you open?")
        self.assertEqual(data["action"], "NO_TICKET")
        self.assertFalse(self.reviews.exists())

    def test_conflicting_thread_and_valid_ticket_id(self):
        self.technical()
        self.tickets.create(ticket_id="TMS-A1234567", customer_id="C1", product_id="P1",
                            thread_id="other-thread", status="IN_PROGRESS")
        data = self.send(thread_id="other-thread")
        self.assertEqual(data["action"], "HUMAN_REVIEW")
        self.assertEqual(data["duplicate_check"]["method"], "FOLLOWUP_REVIEW")
        self.assertFalse(self.comments.exists())
        self.assertEqual(self.tickets.count(), 2)

    def test_no_arbitrary_first_thread_match(self):
        self.technical()
        self.tickets.create(ticket_id="TMS-ABBCCDDD", customer_id="C1", product_id="P1",
                            thread_id="original-thread", status="OPEN")
        data = self.send(thread_id="original-thread", body="Issue with the screen")
        self.assertEqual(data["action"], "HUMAN_REVIEW")
        self.assertIsNone(data["duplicate_check"]["ticket_id"])
        self.assertFalse(self.comments.exists())

    def test_auto_update_rechecks_ticket_at_write(self):
        self.technical()
        real = workflow.check_duplicate
        def close_after_search(*args):
            result = real(*args)
            self.assertEqual(result["status"], "DUPLICATE")
            self.tickets.update(status="CLOSED")
            return result
        with patch.object(workflow, "check_duplicate", side_effect=close_after_search):
            self.queue()

    def test_auto_update_rechecks_assignment_at_write(self):
        self.technical()
        real = workflow.check_duplicate
        def remove_mapping(*args):
            result = real(*args)
            CustomerProduct.objects.using(DB).all().delete()
            return result
        with patch.object(workflow, "check_duplicate", side_effect=remove_mapping):
            self.queue()

    def test_case_ambiguous_sender_blocks_auto_update(self):
        self.technical()
        Customer.objects.using(DB).create(customer_id="C2", email=MAIL.upper(), name="Second")
        self.assert_blocked(self.queue())

    def test_ambiguous_product_blocks_auto_update(self):
        self.technical()
        Product.objects.using(DB).create(product_id="P3", product_name="Device X", model="DX100")
        CustomerProduct.objects.using(DB).create(customer_id="C1", product_id="P3")
        self.assert_blocked(self.queue())

    def _completion_failure(self):
        from app.models import EmailInput
        with patch.object(workflow, "analyze_email", return_value=self.ai), patch.object(
                workflow, "complete_message", side_effect=RuntimeError("simulated lost write")):
            with self.assertRaisesRegex(RuntimeError, "simulated lost write"):
                workflow.process_email(EmailInput(**self.email))
        self.assertEqual(ProcessedMessage.objects.using(DB).get().status, "FAILED")
        self.assertFalse(AuditLog.objects.using(DB).filter(stage="EMAIL_DECISION").exists())
        self.assertFalse(self.reviews.exists())
        self.assertFalse(self.comments.exists())
        self.assertEqual(self.tickets.count(), 1)

    def test_completion_failure_rolls_back_create_and_retry_once(self):
        self.email.update(subject="New leak", body="Fluid leaking from housing")
        self.technical()
        self._completion_failure()
        self.assertEqual(self.send()["action"], "AUTO_CREATED")
        self.assertEqual(self.send()["action"], "ALREADY_PROCESSED")
        self.assertEqual(self.tickets.count(), 2)
        self.assertFalse(self.comments.exists())

    def test_completion_failure_rolls_back_comment_and_retry_once(self):
        self.technical()
        self._completion_failure()
        self.assertEqual(self.send()["action"], "UPDATED_EXISTING_TICKET")
        self.assertEqual(self.send()["action"], "ALREADY_PROCESSED")
        self.assertEqual(self.comments.get().ticket_id, ID)

    def test_completion_failure_rolls_back_queue_and_retry_once(self):
        self._completion_failure()
        self.queue()
        self.assertEqual(self.send()["action"], "ALREADY_PROCESSED")
        self.assertEqual(self.reviews.count(), 1)

    def test_audit_minimizes_content(self):
        self.technical()
        self.send()
        details = list(AuditLog.objects.using(DB).values_list("detail", flat=True))
        self.assertIn("UPDATED_EXISTING_TICKET", details)
        for marker in (MAIL, "Gurgaon", "losing its saved settings", self.email["subject"]):
            self.assertNotIn(marker, str(details))

    def test_history_omits_payload_after_approval(self):
        key = self.queue()
        def read():
            response = self.client.get("/review-queue", HTTP_AUTHORIZATION="Bearer synthetic-review")
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            return response.json()[0]
        self.assertTrue(read()["payload"])
        self.assertEqual(self.approve(key).status_code, 200)
        self.assertIsNone(read()["payload"])
        self.assertEqual(read()["status"], "APPROVED")

    def test_malformed_optional_fields_do_not_start_processing(self):
        res = self.client.post("/process-email", {**self.email, "attachment_metadata": "invalid"},
                               content_type="application/json", HTTP_AUTHORIZATION="Bearer synthetic-mail")
        self.assertEqual(res.status_code, 400)
        self.assertFalse(ProcessedMessage.objects.using(DB).exists())

    def test_malformed_bearer_is_unauthorized(self):
        response = self.client.get("/review-queue", HTTP_AUTHORIZATION="Bearer café")
        self.assertEqual(response.status_code, 401)

    def test_dashboard_rejects_anon_before_queries(self):
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connections[DB]) as queries:
            response = self.client.get("/dashboard/")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(len(queries), 0)
        self.assertNotIn(MAIL, response.content.decode())

    def test_dashboard_requires_each_view_permission_and_active_account(self):
        from types import SimpleNamespace
        from django.test import RequestFactory
        from django.http import HttpResponse
        from tickets.views import management_dashboard
        request = RequestFactory().get("/dashboard/")
        all_permissions = {"tickets.view_ticket", "tickets.view_product", "tickets.view_customer"}
        with patch("tickets.views.render", return_value=HttpResponse("test")) as render:
            for excluded in all_permissions | {"inactive"}:
                request.user = SimpleNamespace(is_authenticated=True, is_active=excluded != "inactive",
                                               has_perm=(all_permissions - {excluded}).__contains__)
                self.assertEqual(management_dashboard(request).status_code, 403)
            render.assert_not_called()
            request.user = SimpleNamespace(is_authenticated=True, is_active=True,
                                           has_perm=all_permissions.__contains__)
            response = management_dashboard(request)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            render.assert_called_once()

    def test_simulated_model_outage_routes_to_review(self):
        self.email.update(subject="New leak", body="Fluid leaking from housing")
        self.technical()
        with patch.object(workflow, "SEMANTIC_DUPLICATE_REVIEW_ENABLED", True), patch(
                "app.semantic_duplicate_detector.check_semantic_duplicate",
                side_effect=RuntimeError("synthetic offline model failure")):
            data = self.send()
        self.assertEqual(data["action"], "HUMAN_REVIEW")
        self.assertEqual(data["duplicate_check"]["reason"], "Semantic duplicate check unavailable")
        self.assertEqual(self.reviews.get().status, "PENDING")
        self.assertEqual(self.tickets.count(), 1)
        self.assertFalse(self.comments.exists())

    def test_declared_ticket_matches_thread(self):
        self.technical()
        data = self.send(thread_id=self.ticket.thread_id)
        self.assertEqual(data["action"], "UPDATED_EXISTING_TICKET")
        self.assertEqual(self.comments.get().ticket_id, ID)
        self.assertFalse(self.reviews.exists())

    def test_same_text_can_be_separate_only_by_explicit_decision(self):
        self.email.update(subject=self.ticket.subject, body=self.ticket.description)
        self.technical()
        self.assertEqual(self.send()["action"], "HUMAN_REVIEW")
        key = self.reviews.get().id
        self.assert_blocked(key, duplicate_resolution=None)
        response = self.approve(key, duplicate_resolution="CREATE_NEW", existing_ticket_id=None)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.tickets.count(), 2)
        self.assertFalse(self.comments.exists())
        self.assertEqual(self.send()["action"], "ALREADY_PROCESSED")

    def test_closed_ticket_reference_does_not_create_a_ticket(self):
        self.technical()
        self.tickets.update(status="CLOSED")
        self.assert_blocked(self.queue())

    def test_unknown_sales_inquiry_stays_no_ticket(self):
        Customer.objects.using(DB).all().delete()
        self.ai = self.ai.model_copy(update={"category": "SALES_QUERY"})
        response = self.send(subject="New purchase", body="Can we order two units?")
        self.assertEqual(response["action"], "NO_TICKET")
        self.assertEqual(self.tickets.count(), 1)
        self.assertFalse(self.comments.exists())
