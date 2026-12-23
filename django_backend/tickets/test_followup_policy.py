"""Run with python -m unittest -v test_followup_policy in this folder."""
import unittest

if __package__:
    from .followup_policy import needs_followup_review
else:
    from followup_policy import needs_followup_review


DEMO_BODY = """Hi Support Team,

I'm writing to follow up on ticket TICKET_ID regarding the issue with our Device X DX100 at the Gurgaon facility.

The equipment is still losing its saved settings whenever it is restarted. Our operators are spending additional time entering the configuration manually before each shift.

Could you please share an update on the repair schedule and add this information to our existing service request?

Regards,
Test User"""


class FollowupPolicyTests(unittest.TestCase):
    def test_demo_with_realistic_reference(self):
        self.assertTrue(needs_followup_review(
            "Follow-up on TMS-A1B2C3D4", DEMO_BODY.replace("TICKET_ID", "TMS-A1B2C3D4")))

    def test_demo_with_unreplaced_placeholder(self):
        self.assertTrue(needs_followup_review("DX100 settings", DEMO_BODY))

    def test_reference_without_description(self):
        self.assertTrue(needs_followup_review("Re: TMS-1234ABCD", None))

    def test_case_and_unicode_dash(self):
        self.assertTrue(needs_followup_review(None, "Any news on tms–a8a8b9b9?"))

    def test_context_without_reference(self):
        self.assertTrue(needs_followup_review("DX100", "Following up on our repair request."))

    def test_wrapped_followup(self):
        self.assertTrue(needs_followup_review("Device", "Any update on the repair\nschedule?"))

    def test_multiple_references(self):
        self.assertTrue(needs_followup_review("TMS-ABCD0001 and TMS-ABCD0002", ""))

    def test_indirect_reference(self):
        self.assertTrue(needs_followup_review("Request", "Please reopen our support ticket."))

    def test_no_support_context(self):
        self.assertFalse(needs_followup_review("Following up", "Any update on my quotation?"))

    def test_billing(self):
        self.assertFalse(needs_followup_review("December invoice", "Please send a duplicate invoice for DX200."))

    def test_sales(self):
        self.assertFalse(needs_followup_review("New purchase", "Price for a DX100 and service plan?"))

    def test_general(self):
        self.assertFalse(needs_followup_review("Office hours", "Is your repair centre open on Sundays?"))

    def test_no_text(self):
        self.assertFalse(needs_followup_review(None, None))

    def test_subject_fragment(self):
        self.assertFalse(needs_followup_review("TMS-2026", "Meeting schedule"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
