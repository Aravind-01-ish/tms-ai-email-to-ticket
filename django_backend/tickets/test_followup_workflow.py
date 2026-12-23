"""Isolated routing tests for the token-based email workflow."""
from contextlib import ExitStack
from unittest.mock import patch
from django.test import SimpleTestCase
from app.models import AIAnalysis, EmailInput
from tickets import workflow
from tickets.processing_service import Reservation


class FollowupRoutingTests(SimpleTestCase):
    """Use the observed model result. No real inference, tickets or queue."""
    def setUp(self):
        # No database in these decision-only tests. Integration tests use real transactions.
        for stub in (patch("tickets.workflow.transaction"),
                     patch("tickets.workflow.assert_processing_ownership"),
                     patch("tickets.workflow.SEMANTIC_DUPLICATE_REVIEW_ENABLED", False)):
            stub.start()
            self.addCleanup(stub.stop)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.mocks = {}
        for name in ("reserve_message", "complete_message", "fail_message",
                     "analyze_email", "match_customer", "match_product",
                     "check_duplicate", "create_ticket", "update_ticket", "_queue_review"):
            self.mocks[name] = stack.enter_context(patch.object(workflow, name))
        for name in ("_audit", "_semantic_duplicate_fallback"):
            self.mocks[name] = stack.enter_context(patch.object(workflow, name))
        self.mocks["reserve_message"].return_value = Reservation("RESERVED", "worker1")
        self.mocks["match_customer"].return_value = {"matched": True, "customer_id": "C005"}
        self.mocks["match_product"].return_value = {"matched": True, "product_id": "P001"}
        self.mocks["check_duplicate"].return_value = {"status": "NEW", "similarity": 0.0}
        self.email = EmailInput(
            message_id="followup-routing-test", thread_id="new-thread",
            sender_email="test@example.com", subject="Follow-up on TMS-A1B2C3D4",
            body="I'm writing to follow up on ticket TMS-A1B2C3D4 regarding our DX100. "
                 "The equipment is still losing its saved settings whenever it is restarted. "
                 "Could you please share an update on the repair schedule and add this "
                 "information to our existing service request?")
        self.ai = AIAnalysis(
            category="GENERAL_QUERY", is_ticket=False, customer_email=self.email.sender_email,
            product_name="Device X", model="DX100", site="Gurgaon",
            issue_summary=None, issue_description=None, issue_category=None,
            priority=None, confidence_score=0.4055060576350909)
        self.mocks["analyze_email"].return_value = self.ai

    def assert_routing(self, action):
        result = workflow.process_email(self.email)
        self.assertEqual(result.action, action)
        self.mocks["create_ticket"].assert_not_called()
        self.mocks["update_ticket"].assert_not_called()
        if action == "HUMAN_REVIEW":
            self.mocks["_queue_review"].assert_called_once()
        else:
            self.mocks["_queue_review"].assert_not_called()

    def test_demo_general_query_followup(self):
        self.assert_routing("HUMAN_REVIEW")

    def test_unverified_customer_cannot_update(self):
        self.mocks["match_customer"].return_value = {"matched": False}
        self.assert_routing("HUMAN_REVIEW")

    def test_followup_without_id(self):
        self.email = self.email.model_copy(update={
            "subject": "Still losing settings", "body": "Any update on the repair schedule?"})
        self.assert_routing("HUMAN_REVIEW")

    def test_sales_stays_no_ticket(self):
        self.email = self.email.model_copy(update={
            "subject": "Quotation", "body": "Please send a quotation for three units."})
        self.mocks["analyze_email"].return_value = self.ai.model_copy(update={
            "category": "SALES_QUERY", "confidence_score": 0.95})
        self.assert_routing("NO_TICKET")

    def test_completed_delivery_is_not_requeued(self):
        self.mocks["reserve_message"].return_value = Reservation("COMPLETED")
        self.assert_routing("ALREADY_PROCESSED")
