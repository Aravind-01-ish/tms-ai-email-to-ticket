
import os
import json
from pathlib import Path

import requests
import streamlit as st
from dotenv import load_dotenv

# Load project environment variables
PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env")

API = "http://127.0.0.1:8002"
TOKEN = os.getenv("REVIEW_API_TOKEN")

WRITE_ENABLED = (
    os.getenv(
        "REVIEW_DASHBOARD_WRITE_ENABLED",
        "false"
    ).strip().lower() in {"1", "true", "yes", "on"}
)


st.set_page_config(
    page_title="TMS Human Review Dashboard",
    page_icon="🎫",
    layout="wide"
)

st.title("🎫 TMS AI Email-to-Ticket — Human Review")
st.caption("Review emails flagged by the AI automation system.")

if WRITE_ENABLED:
    st.caption("Reviewer actions enabled.")
else:
    st.caption("Read-only mode.")

notice = st.session_state.pop("review_notice", None)

if notice:
    st.success(notice)


if not TOKEN:
    st.error("REVIEW_API_TOKEN is missing from the project .env file.")
    st.stop()

headers = {
    "Authorization": f"Bearer {TOKEN}"
}

# Fetch review queue
try:
    response = requests.get(
        f"{API}/review-queue",
        headers=headers,
        timeout=15
    )
    response.raise_for_status()
    rows = response.json()

except requests.RequestException as error:
    st.error(f"Could not connect to Django: {error}")
    st.stop()

if not isinstance(rows, list):
    st.error("Unexpected response received from Django.")
    st.stop()

pending = [
    row for row in rows
    if row.get("status") == "PENDING"
]

approved = [
    row for row in rows
    if row.get("status") == "APPROVED"
]

rejected = [
    row for row in rows
    if row.get("status") == "REJECTED"
]

# Dashboard metrics
col1, col2, col3, col4 = st.columns(4)

col1.metric("Total Reviews", len(rows))
col2.metric("Pending Review", len(pending))
col3.metric("Approved", len(approved))
col4.metric("Rejected", len(rejected))

st.divider()

st.subheader("📋 Pending Human Reviews")

if not pending:
    st.success("No pending emails require human review.")

for row in pending:

    with st.expander(
        f'#{row.get("id")} — {row.get("reason", "Review required")}'
    ):

        try:
            payload = json.loads(row.get("payload", "{}"))

            if isinstance(payload, str):
                payload = json.loads(payload)

            email = payload.get("email", {})
            ai = payload.get("ai", {})

        except (json.JSONDecodeError, TypeError, AttributeError):
            st.error("Could not read this review record.")
            continue

        st.markdown("### 📧 Email Details")

        st.text(f"Message ID: {row.get('message_id', 'Unknown')}")
        st.text(f"Sender: {email.get('sender_email', 'Unknown')}")
        st.text(f"Subject: {email.get('subject', 'No subject')}")
        st.text_area(
            "Email Body",
            value=email.get("body", "No email body"),
            height=150,
            disabled=True,
            key=f'email_{row.get("id")}'
        )

        st.markdown("### 🤖 AI Analysis")
        st.json(ai)

        duplicate = payload.get("duplicate_check", {})

        if not isinstance(duplicate, dict):
            duplicate = {}

        if (duplicate.get("method") == "FOLLOWUP_REVIEW"
                or row.get("reason") == "Potential service follow-up requires verification"):
            st.markdown("### Verify service follow-up")
            st.info(
                "Check the sender, product and open ticket in TMS. "
                "Leave this pending if the correct ticket is unclear. "
                "Approval adds the email as a comment."
            )
            if not WRITE_ENABLED:
                st.info("Reviewer actions are disabled in read-only mode.")
                continue
            review_id = row.get("id")
            if type(review_id) is not int or review_id <= 0:
                st.error("Invalid review ID.")
                continue
            choice = st.radio(
                "Resolve follow-up",
                ["Add to verified ticket", "Reject as unrelated"],
                index=None, key=f"followup_action_{review_id}",
            )
            if not choice:
                continue
            approving = choice == "Add to verified ticket"
            if approving:
                value = st.text_input(
                    "Verified existing ticket ID", key=f"followup_ticket_{review_id}"
                ).strip().upper()
                endpoint = "review-approve"
                submission = {"review_id": review_id, "corrections": {
                    "duplicate_resolution": "UPDATE_EXISTING",
                    "existing_ticket_id": value,
                }}
            else:
                value = st.text_input(
                    "Reason for rejection", key=f"followup_reason_{review_id}"
                ).strip()
                endpoint = "review-reject"
                submission = {"review_id": review_id, "reason": value}
            if not value:
                continue
            # Changing the decision or target resets the confirmation.
            confirmed = st.checkbox(
                "I verified the sender, product and ticket in TMS."
                if approving else "I verified this is unrelated to a service request.",
                key=f"followup_verified_{review_id}_{endpoint}_{value}",
            )
            if st.button("Submit follow-up decision", disabled=not confirmed,
                         key=f"followup_submit_{review_id}") and confirmed:
                try:
                    response = requests.post(
                        f"{API}/{endpoint}", headers=headers, json=submission, timeout=30
                    )
                    result = response.json()
                    if response.ok and isinstance(result, dict) and result.get("status") == "success":
                        st.session_state["review_notice"] = (
                            f"Review #{review_id} approved for {value}."
                            if approving else f"Review #{review_id} rejected."
                        )
                        st.rerun()
                    else:
                        st.error("Decision could not be confirmed. Check the ticket and refresh the queue.")
                        if isinstance(result, dict) and response.status_code == 400:
                            st.text(result.get("message", "Check the customer and product mapping."))
                except (requests.RequestException, ValueError):
                    st.error("Result unknown. Refresh the queue before retrying.")
            continue

        is_duplicate_review = (
            duplicate.get("status") == "REVIEW"
            or row.get("reason") == "Possible duplicate ticket"
        )

        if not is_duplicate_review:
            st.info(
                "Standard human review required. "
                "Duplicate resolution is not applicable."
            )
            continue

        st.markdown("### Possible Duplicate")

        st.write(
            "**Reason:**",
            duplicate.get("reason", "Possible duplicate ticket")
        )

        st.write(
            "**Detection method:**",
            duplicate.get("method", "Existing duplicate detector")
        )

        candidates = duplicate.get("candidates", [])

        if not isinstance(candidates, list):
            candidates = []

        candidates = [
            candidate for candidate in candidates
            if isinstance(candidate, dict)
            and isinstance(candidate.get("ticket_id"), str)
            and candidate["ticket_id"]
        ]

        if not candidates and duplicate.get("ticket_id"):

            candidates = [{
                "ticket_id": duplicate["ticket_id"],
                "subject": "Existing ticket",
                "similarity": duplicate.get("similarity", 0),
                "reason": duplicate.get("reason", ""),
                "matching_error_codes": [],
            }]

        if candidates:

            display_rows = []

            for candidate in candidates:

                similarity = candidate.get("similarity")

                display_rows.append({
                    "Ticket ID": candidate["ticket_id"],
                    "Subject": candidate.get("subject", ""),
                    "Similarity": (
                        f"{similarity * 100:.2f}%"
                        if isinstance(similarity, (int, float))
                        else "Unavailable"
                    ),
                    "Reason": candidate.get("reason", ""),
                    "Error Codes": ", ".join(
                        candidate.get("matching_error_codes") or []
                    ),
                })

            st.dataframe(
                display_rows,
                hide_index=True,
                width="stretch"
            )

            st.caption(
                "Similarity is supporting evidence, "
                "not proof that two complaints are duplicates."
            )

        else:
            st.info("No stored candidate ticket details are available.")

        if not WRITE_ENABLED:
            st.info(
                "Reviewer actions are disabled in read-only mode."
            )
            continue

        review_id = row.get("id")

        if (
            isinstance(review_id, bool)
            or not isinstance(review_id, int)
        ):
            st.error("Invalid review ID.")
            continue

        st.markdown("### Reviewer Decision")

        decision = st.radio(
            "Choose how to resolve this complaint",
            [
                "Confirm existing ticket",
                "Confirm separate complaint",
            ],
            index=None,
            key=f"resolution_{review_id}"
        )

        selected_ticket = None

        if decision == "Confirm existing ticket":

            ticket_ids = list(dict.fromkeys(
                candidate["ticket_id"]
                for candidate in candidates
            ))

            selection = st.selectbox(
                "Select the existing ticket",
                ticket_ids + ["Enter another ticket ID"],
                index=None,
                key=f"candidate_{review_id}"
            )

            if selection == "Enter another ticket ID":

                selected_ticket = st.text_input(
                    "Existing ticket ID",
                    key=f"manual_ticket_{review_id}"
                ).strip().upper()

            elif selection:

                selected_ticket = selection

        confirmed = st.checkbox(
            "I have verified the complaint and confirmed this decision.",
            key=f"confirm_{review_id}_{decision}_{selected_ticket}"
        )

        ready = (
            confirmed
            and decision is not None
            and (
                decision != "Confirm existing ticket"
                or bool(selected_ticket)
            )
        )

        if st.button(
            "Apply Reviewer Decision",
            key=f"apply_{review_id}",
            disabled=not ready,
            type="primary"
        ):

            if decision == "Confirm existing ticket":

                corrections = {
                    "duplicate_resolution": "UPDATE_EXISTING",
                    "existing_ticket_id": selected_ticket,
                }

            else:

                corrections = {
                    "duplicate_resolution": "CREATE_NEW",
                }

            try:

                with st.spinner("Applying reviewer decision..."):

                    response = requests.post(
                        f"{API}/review-approve",
                        headers=headers,
                        json={
                            "review_id": review_id,
                            "corrections": corrections,
                        },
                        timeout=30
                    )

                result = response.json()

                if (
                    response.ok
                    and isinstance(result, dict)
                    and result.get("status") == "success"
                ):

                    ticket_id = result.get(
                        "ticket", {}
                    ).get("ticket_id", "Unknown")

                    st.session_state["review_notice"] = (
                        f"Review #{review_id} approved. "
                        f"Ticket: {ticket_id}"
                    )

                    st.rerun()

                else:

                    message = (
                        result.get("message", "Approval failed")
                        if isinstance(result, dict)
                        else "Unexpected API response"
                    )

                    st.error(message)

            except requests.Timeout:

                st.error(
                    "Request timed out. Refresh the review queue "
                    "to check the result before retrying."
                )

            except (requests.RequestException, ValueError):

                st.error("Unable to complete the review request.")


st.divider()

st.caption("TMS AI Email-to-Ticket Automation | Human Review Module")
