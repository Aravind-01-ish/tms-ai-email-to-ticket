"""Exercise the Streamlit UI with synthetic HTTP responses. No server required."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

PATH = Path(__file__).resolve().parent / "source" / "review_dashboard.py"


class DashboardChecks(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {"REVIEW_API_TOKEN": "synthetic",
                                                   "REVIEW_DASHBOARD_WRITE_ENABLED": "true"}))
        stack.enter_context(patch("dotenv.load_dotenv", return_value=False))
        self.get = stack.enter_context(patch("requests.get"))
        self.post = stack.enter_context(patch("requests.post"))
        self.get.return_value.json.return_value = [{
            "id": 7, "message_id": "demo", "status": "PENDING",
            "reason": "Potential service follow-up requires verification",
            "payload": json.dumps({
                "email": {"subject": "DX100", "body": "Any update on our ticket?"},
                "ai": {"category": "GENERAL_QUERY", "is_ticket": False},
                "duplicate_check": {"method": "FOLLOWUP_REVIEW", "status": "REVIEW"},
            }),
        }]
        self.post.return_value.ok = True
        self.post.return_value.json.return_value = {"status": "success"}
        self.app = AppTest.from_file(str(PATH), default_timeout=15)

    def tearDown(self):
        self.assertFalse(self.app.exception)

    def test_read_only(self):
        os.environ["REVIEW_DASHBOARD_WRITE_ENABLED"] = "false"
        self.app.run()
        self.assertFalse(self.app.radio)
        self.assertFalse(self.app.button)
        self.post.assert_not_called()

    def test_approval_requires_choice_target_and_confirmation(self):
        app = self.app.run()
        self.assertIsNone(app.radio[0].value)
        self.assertFalse(app.button)
        app.radio[0].set_value("Add to verified ticket").run()
        self.assertFalse(app.button)
        app.text_input[0].set_value("tms-1234abcd").run()
        self.assertTrue(app.button[0].disabled)
        app.checkbox[0].check().run()
        self.assertFalse(app.button[0].disabled)
        app.text_input[0].set_value("TMS-11112222").run()
        self.assertTrue(app.button[0].disabled)
        self.post.assert_not_called()
        app.checkbox[0].check().run()
        app.button[0].click().run()
        self.post.assert_called_once()
        self.assertTrue(self.post.call_args.args[0].endswith("/review-approve"))
        self.assertEqual(self.post.call_args.kwargs["json"], {
            "review_id": 7, "corrections": {"duplicate_resolution": "UPDATE_EXISTING",
                                             "existing_ticket_id": "TMS-11112222"}})
        self.assertTrue(app.success)

    def test_rejection_requires_reason(self):
        app = self.app.run()
        app.radio[0].set_value("Reject as unrelated").run()
        self.assertFalse(app.button)
        app.text_input[0].set_value("Sales quote").run()
        self.assertTrue(app.button[0].disabled)
        app.checkbox[0].check().run()
        app.button[0].click().run()
        self.post.assert_called_once()
        self.assertTrue(self.post.call_args.args[0].endswith("/review-reject"))
        self.assertEqual(self.post.call_args.kwargs["json"], {"review_id": 7, "reason": "Sales quote"})

    def test_failed_approval_shows_no_success(self):
        self.post.return_value.ok = False
        self.post.return_value.status_code = 400
        self.post.return_value.json.return_value = {"status": "error", "message": "Check ticket"}
        app = self.app.run()
        app.radio[0].set_value("Add to verified ticket").run()
        app.text_input[0].set_value("TMS-1234ABCD").run()
        app.checkbox[0].check().run()
        app.button[0].click().run()
        self.assertTrue(app.error)
        self.assertFalse(app.success)


    def test_changing_duplicate_target_requires_new_confirmation(self):
        self.get.return_value.json.return_value = [{
            "id": 8, "message_id": "duplicate-check", "status": "PENDING",
            "reason": "Possible duplicate ticket",
            "payload": json.dumps({"email": {"body": "New report"}, "ai": {},
                "duplicate_check": {"status": "REVIEW", "candidates": [
                    {"ticket_id": "TMS-AAAAAAAA"}, {"ticket_id": "TMS-BBBBBBBB"}]}}),
        }]
        app = self.app.run()
        app.radio[0].set_value("Confirm existing ticket").run()
        app.selectbox[0].select("TMS-AAAAAAAA").run()
        app.checkbox[0].check().run()
        self.assertFalse(app.button[0].disabled)
        app.selectbox[0].select("TMS-BBBBBBBB").run()
        self.assertTrue(app.button[0].disabled)
        app.checkbox[0].check().run()
        app.radio[0].set_value("Confirm separate complaint").run()
        self.assertTrue(app.button[0].disabled)
        self.post.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
