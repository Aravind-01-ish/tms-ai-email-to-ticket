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

## Follow-up protection

When a message looks like an existing service request, a nontechnical classification
can still lead to human review. A short general reply on a known open customer thread
also goes to review. Reviewers verify the sender, product and active ticket before
adding a comment. A protected follow-up cannot be approved as a new complaint.

Technical messages with one matching active ticket reference may add a comment
automatically. Matches based only on thread or text need a reviewer. The final ticket,
comment or queue write and message completion share one database transaction.

## Run isolated checks

Use a dedicated environment with the dependencies in checks/test-requirements.txt.
Those versions reproduce the isolated test environment. From the repository root, run

```bash
python -I -B checks/run.py
```

This uses temporary sources, in-memory SQLite, synthetic messages and simulated
dashboard calls. It omits inference with the actual model files by default.
To include the six offline model checks, use an environment with compatible
scikit-learn, sentence-transformers and the approved MiniLM cache. Supply the absolute
path to a trusted external ml_model folder containing both trained joblib artifacts.

```bash
python -I -B checks/run.py --trusted-model-dir "/path/to/trusted/ml_model"
```

Only use trusted artifacts because pickle deserialization can execute code.
Keep runtime data and model files outside the repository.

## Scope and limitations

This branch is a staging candidate. The follow-up policy recognizes selected English
phrases and local ticket IDs. It does not retrain the classifier. Synthetic tests do
not establish accuracy on company email or concurrency under production load.

The Django management dashboard requires an active account with tickets.view_ticket,
tickets.view_customer and tickets.view_product. The separate Streamlit service still
uses a shared token. Keep it isolated pending authentication, reviewer attribution
and tenant access controls. Confirm the database constraints, email sender verification,
external TMS contract, data retention and rollback plan before any rollout.

See [Source guide](SOURCE_REVIEW.md) for modules and setup boundaries.
