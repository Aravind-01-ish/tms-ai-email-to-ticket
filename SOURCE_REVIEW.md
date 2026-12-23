# TMS AI Email-to-Ticket • source snapshot

The active project uses Django for processing and review APIs, a TF-IDF email classifier,
customer and product validation, existing-ticket checks and optional MiniLM review.
The Streamlit dashboard supports human review. The email connector runs separately.

## Reading the code

| File | Purpose |
| --- | --- |
| django_backend/tickets/workflow.py | Coordinates routing, duplicate checks and review decisions |
| django_backend/tickets/followup_policy.py | Recognizes service follow-ups and protects ambiguous references |
| app/ai_analyzer.py | Loads local classifier and vectorizer, predicts the category and extracts fields |
| app/duplicate_detector.py | Checks ticket reference, thread and text similarity |
| app/semantic_duplicate_detector.py | Suggests related tickets for human review when enabled |
| django_backend/tickets/processing_service.py | Reserves incoming messages and handles retries |
| django_backend/tickets/ticket_service.py | Creates tickets and adds follow-up comments |
| django_backend/tickets/review_service.py | Processes reviewer decisions |
| review_dashboard.py | Displays the review queue and reviewer actions |
| ml_model/train_model.py | Trains the email classifier using a separately supplied dataset |

## Local setup boundaries

This is a source review snapshot. The existing local project and its Git history are separate.
Provision a dedicated test environment and follow settings.py and app/config.py for configuration.
Install requirements.txt in a virtual environment. The dashboard also uses Streamlit and
requests. Semantic review requires sentence-transformers and an approved local MiniLM cache.
Supply trusted email_classifier.pkl and tfidf_vectorizer.pkl in ml_model/ through an approved
artifact store, or train locally on authorized data. Never load unknown pickle files.
Use a disposable TMS schema with synthetic data. Django models marked managed=False require
separately provisioned tables and database constraints. Review the configuration before
running Django checks or tests. The live database, secrets, mail connector, datasets,
backups and model binaries are excluded.

## Status

Development snapshot for review. Verify uncertain follow-up handling, access control,
data protection, deployment settings and organization-specific integration before rollout.
Keep company source private and grant access only to authorized collaborators.
