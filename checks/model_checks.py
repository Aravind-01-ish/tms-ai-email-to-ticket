"""Offline TMS staging regression. Only load trusted model files you trained.
Uses a temporary test copy and in-memory databases.
No server, live configuration, network model downloads or permanent database.
"""
from pathlib import Path
from types import ModuleType
from unittest.mock import patch
import argparse
import json
import os
import sys

def require(condition, message):
    if not condition:
        raise SystemExit("STOP: " + message)


def setup(work, paths):
    os.chdir(work)
    sys.path[:0] = [str(work), str(work / "django_backend")]
    os.environ.pop("DJANGO_SETTINGS_MODULE", None)
    import django
    import joblib
    from django.conf import settings
    from django.db import connections
    require(not settings.configured, "Start a fresh Python process")
    settings.configure(
        SECRET_KEY="temporary-offline-replay", USE_TZ=True, ROOT_URLCONF="tickets.urls",
        ALLOWED_HOSTS=["testserver"], INSTALLED_APPS=["tickets"], MIDDLEWARE=[],
        N8N_API_TOKEN="offline-only-mail", REVIEW_API_TOKEN="offline-only-review",
        DATABASES={alias: {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
                   for alias in ("default", "tms")},
        LOGGING_CONFIG=None,
    )
    config = ModuleType("app.config")
    config.CONFIDENCE_AUTO_THRESHOLD = 0.85
    config.CONFIDENCE_REVIEW_THRESHOLD = 0.60
    config.SEMANTIC_DUPLICATE_REVIEW_ENABLED = True
    sys.modules["app.config"] = config
    django.setup()
    from tickets import models as m
    for connection in connections.all():
        require(connection.vendor == "sqlite" and connection.settings_dict["NAME"] == ":memory:",
                "Database isolation failed")
    with connections["tms"].schema_editor() as editor:
        for table in (m.Customer, m.Product, m.CustomerProduct, m.Ticket, m.TicketComment,
                      m.ProcessedMessage, m.ReviewQueue, m.AuditLog):
            editor.create_model(table)
        for table in (m.Ticket, m.TicketComment, m.ReviewQueue):
            name = table._meta.db_table
            editor.execute(f"CREATE UNIQUE INDEX uq_{name}_msg ON {name}(message_id)")
    # Redirect only the analyzer's initial two file loads. Use actual estimators.
    loaded = {p.name: joblib.load(p) for p in paths}
    with patch.object(joblib, "load", side_effect=lambda p: loaded[Path(p).name]):
        from app import ai_analyzer
    from tickets import workflow
    for module in (workflow, m, ai_analyzer):
        require(Path(module.__file__).resolve().is_relative_to(work), "Unexpected import path")
    print("In-memory SQLite verified. Local classifier and vectorizer loaded. MiniLM review enabled in this process only.")


def run_case(label, subject, body, expected, seed=None):
    from django.test import Client
    from tickets import models as m
    from app import semantic_duplicate_detector as detector
    from tickets import workflow
    db = "tms"
    customer, product = "C1", "P1"
    sender = "demo@example.test"
    mid = "offline-" + label
    target = "TMS-12AB34CD"
    client = Client()
    tickets = m.Ticket.objects.using(db)
    comments = m.TicketComment.objects.using(db)
    reviews = m.ReviewQueue.objects.using(db)
    m.Customer.objects.using(db).create(customer_id=customer, name="Demo", email=sender)
    m.Product.objects.using(db).create(product_id=product, product_name="Device X", model="DX100")
    m.CustomerProduct.objects.using(db).create(customer_id=customer, product_id=product)
    if seed:
        tickets.create(ticket_id=target, customer_id=customer, product_id=product,
                       subject=seed[0], description=seed[1], status="OPEN",
                       message_id="seed", thread_id="seed-thread")
    before = tickets.count()
    message = dict(message_id=mid, thread_id=mid, sender_email=sender,
                   subject=subject, body=body)

    def post():
        response = client.post("/process-email", message, content_type="application/json",
                               HTTP_AUTHORIZATION="Bearer offline-only-mail")
        if response.status_code != 200:
            raise AssertionError(f"HTTP {response.status_code}")
        return response.json()

    def counts():
        return tickets.count() - before, comments.count(), reviews.count()

    # Both spies call through to the original functions with no replacement outputs.
    with patch.object(workflow, "check_duplicate", wraps=workflow.check_duplicate) as legacy, \
         patch.object(detector, "check_semantic_duplicate",
                      wraps=detector.check_semantic_duplicate) as semantic:
        result = post()
    ai, action = result["ai"], result["action"]
    dup = result["duplicate_check"]
    detail = dup.get("method") or result.get("review_reason") or dup.get("reason", "")
    print(f"{label}: {ai['category']} {ai['confidence_score']:.2%} -> {action} | {detail}")
    print("  New tickets, comments, pending reviews:", counts(),
          "| MiniLM checks:", semantic.call_count)
    errors = []
    def check(condition, problem):
        if not condition:
            errors.append(problem)
    check(action == expected, "expected " + expected)
    check(counts() == (int(expected == "AUTO_CREATED"), int(expected == "UPDATED_EXISTING_TICKET"),
                      int(expected == "HUMAN_REVIEW")), "wrong database effects")
    check(m.ProcessedMessage.objects.using(db).filter(message_id=mid, status="COMPLETED").exists(),
          "message did not complete")
    if expected == "HUMAN_REVIEW":
        row = reviews.filter(message_id=mid, status="PENDING").first()
        check(row is not None, "review not pending")
        if row and label in ("semantic", "demo"):
            check(json.loads(row.payload).get("duplicate_check") == dup, "review evidence missing")
    if label == "create":
        check(tickets.filter(customer_id=customer, product_id=product, status="OPEN",
                             message_id=mid).exists(), "incorrect created ticket")
        check(semantic.call_count == 1, "semantic fallback bypassed")
    elif label == "unmapped":
        check(result["customer_match"].get("matched") and
              result["product_match"].get("matched") is False and not legacy.called,
              "expected unmapped product review")
    elif label == "sales":
        check(not ai["is_ticket"] and ai["category"] == "SALES_QUERY",
              "sales classification differed")
    elif label == "explicit":
        check(dup.get("reason") == "Explicit ticket ID reference" and
              comments.filter(message_id=mid, ticket_id=target).exists() and not semantic.called,
              "expected an explicit, correctly targeted update")
    elif label == "demo":
        check(dup.get("method") == "FOLLOWUP_REVIEW", "follow-up protection was not used")
    elif label == "semantic":
        print("  Candidate:", dup.get("ticket_id"), "| Similarity:", dup.get("similarity"))
        check(legacy.call_count == semantic.call_count == 1 and
              dup.get("method") == "MINILM_SEMANTIC" and dup.get("status") == "REVIEW" and
              dup.get("reason") == "Semantic complaint similarity" and
              dup.get("ticket_id") == target and
              (dup.get("similarity") or 0) >= detector.SEMANTIC_REVIEW_THRESHOLD,
              "expected a real semantic candidate for the seeded power fault")
    prior = counts()
    check(post()["action"] == "ALREADY_PROCESSED" and counts() == prior,
          "replay did not preserve counts")
    if errors:
        raise AssertionError(", ".join(errors))


def run():
    from django.db import transaction
    from tickets.test_followup_policy import DEMO_BODY
    from app.semantic_duplicate_detector import get_semantic_model
    print("Loading cached MiniLM on CPU. No downloads.")
    try:
        get_semantic_model()
    except (OSError, ImportError, RuntimeError, ValueError) as error:
        print("STOP: Cached MiniLM could not load.", type(error).__name__)
        print("Check the original virtual environment and local cache. No model tests passed.")
        return 1
    cases = [
        ("create", "Device X DX100 Fluid Leakage",
         "Our Device X DX100 is leaking fluid during operation. The equipment is not operating "
         "properly and requires urgent technical support and repair.", "AUTO_CREATED"),
        ("unmapped", "Machine M MM300 Not Starting at Hyderabad Site",
         "Hi Team,\n\nWe are having an issue with our Machine M, model MM300, at the Hyderabad "
         "site. The machine suddenly stopped working yesterday and is not starting even after "
         "restarting it several times.\n\nOur work has been affected since then. Could you please "
         "arrange for a technician to inspect the machine and resolve the issue as soon as possible?"
         "\n\nRegards,\nTest User", "HUMAN_REVIEW"),
        ("sales", "Request for quotation for Device X Pro DX200",
         "Hi Sales Team, we are interested in purchasing two units of Device X Pro DX200. "
         "Please send a quotation with pricing, available discounts and delivery timeline.",
         "NO_TICKET"),
        ("explicit", "Device X DX100 Fluid Leakage - TMS-12AB34CD",
         "Our Device X DX100 is leaking fluid during operation. The equipment is not operating "
         "properly and requires urgent technical support and repair. Please update ticket "
         "TMS-12AB34CD.", "UPDATED_EXISTING_TICKET",
         ("DX100 leak", "Fluid detected near the housing.")),
        ("demo", "DX100 losing settings", DEMO_BODY, "HUMAN_REVIEW"),
        ("semantic", "DX100 still has no power",
         "Our Device X DX100 refuses to switch on despite checking the electrical supply.",
         "HUMAN_REVIEW", ("Device X DX100 power failure",
         "Our Device X DX100 will not turn on even after we checked the power supply.")),
    ]
    failures = 0
    for case in cases:
        try:
            with transaction.atomic(using="tms"):
                run_case(*case)
                transaction.set_rollback(True, using="tms")
        except Exception as exc:
            failures += 1
            print(f"  CHECK {case[0]}: {type(exc).__name__}: {exc}")
        else:
            print("  PASS including replay")
    print(f"Result: {len(cases)-failures}/{len(cases)} cases passed. All fixtures rolled back.")
    return int(failures > 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path, help="Path to the Phase 1 source sandbox")
    parser.add_argument("--trust-local-models", action="store_true")
    args = parser.parse_args()
    require(args.trust_local_models, "Only use --trust-local-models for trusted local models.")
    stage = args.stage.resolve()
    require(stage == Path(__file__).resolve().parent / "source",
            "Choose the generated staging source.")
    models = [Path.cwd().resolve() / "ml_model" / name
              for name in ("email_classifier.pkl", "tfidf_vectorizer.pkl")]
    for path in models:
        require(path.is_file() and path.resolve() == path,
                f"Run from the original project root. Missing or redirected model: {path.name}")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false")
    setup(stage, models)
    from django.db import connections
    try:
        return run()
    finally:
        connections.close_all()


if __name__ == "__main__":
    raise SystemExit(main())
