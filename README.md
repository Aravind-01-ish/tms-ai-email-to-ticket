# TMS AI Email-to-Ticket

This Django application helps a support team decide what to do with an incoming email.
It classifies the message, checks customer and product records, and looks for related
open tickets. A Streamlit dashboard lets reviewers inspect flagged messages.

## How a message moves through the system

1. A separate email workflow submits the message to the authenticated Django API.
2. The service reserves the message ID to prevent repeated delivery from creating extra tickets.
3. A TF-IDF vectorizer and trained classifier predict the email category. The analyzer also
   extracts product, model and site information when available.
4. For ticket-eligible messages, Django checks the customer and product assignment.
   It checks ticket references, matching threads and text similarity. Optional MiniLM
   matching can suggest related tickets for review.
5. The service records the outcome and writes ticket or review records when appropriate.

## Main outcomes

| Action | Meaning |
| --- | --- |
| `AUTO_CREATED` | The service created a ticket for an eligible new complaint. |
| `UPDATED_EXISTING_TICKET` | The service added a follow-up comment to a matched ticket. |
| `HUMAN_REVIEW` | A reviewer needs to verify the message or match. |
| `NO_TICKET` | The classifier placed the message outside the technical complaint category. |
| `NO_AUTO_CREATE` | Confidence fell below the configured review threshold. |
| `ALREADY_PROCESSED` | The same message ID has already completed processing. |
| `PROCESSING` | Another worker has reserved this message. |

## Scope and limitations

This snapshot is for code review. The original workflow can miss a service follow-up when
the classifier labels it a general query. The separate staging changes for follow-up review
are outside this snapshot. Validate routing, reviewer access and data protection in a test
environment before any company rollout.

See [Source guide](SOURCE_REVIEW.md) for the main modules, dependencies and the
test data and model artifacts needed to run the application.
