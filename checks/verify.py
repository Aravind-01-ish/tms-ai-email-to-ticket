"""Standalone regression runner. No project settings, database files or model loads."""
from pathlib import Path
from types import ModuleType
from unittest.mock import patch
import sys
import unittest

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "source"


def main():
    sys.path[:0] = [str(SOURCE), str(SOURCE / "django_backend"), str(ROOT)]
    import django
    from django.conf import settings
    from django.db import connections
    import sklearn
    from django.core.management import call_command

    if settings.configured:
        raise RuntimeError("Run verify.py in a fresh Python process")
    settings.configure(
        SECRET_KEY="synthetic-isolated-tests-only", USE_TZ=True,
        ALLOWED_HOSTS=["testserver"], ROOT_URLCONF="tickets.urls",
        INSTALLED_APPS=["tickets"], MIDDLEWARE=[],
        DATABASES={alias: {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
                   for alias in ("default", "tms")},
        N8N_API_TOKEN="synthetic-mail", REVIEW_API_TOKEN="synthetic-review",
        LOGGING_CONFIG=None,
    )
    config = ModuleType("app.config")
    config.CONFIDENCE_AUTO_THRESHOLD = 0.85
    config.CONFIDENCE_REVIEW_THRESHOLD = 0.60
    config.SEMANTIC_DUPLICATE_REVIEW_ENABLED = False
    sys.modules["app.config"] = config
    django.setup()
    # Avoid deserializing any model file, even if a local file happens to exist.
    with patch("joblib.load", return_value=None):
        import app.ai_analyzer
    call_command("check")
    print("Python", sys.version.split()[0], "Django", django.get_version(),
          "scikit-learn", sklearn.__version__, flush=True)
    from tickets import models
    db = connections["tms"]
    if db.settings_dict["NAME"] != ":memory:" or db.vendor != "sqlite":
        raise RuntimeError("In-memory SQLite required")
    tables = [models.Customer, models.Product, models.CustomerProduct, models.Ticket,
              models.TicketComment, models.ProcessedMessage, models.ReviewQueue, models.AuditLog]
    with db.schema_editor() as editor:
        for model in tables:
            editor.create_model(model)
        for model in [models.Ticket, models.TicketComment, models.ReviewQueue]:
            table = model._meta.db_table
            editor.execute(f"CREATE UNIQUE INDEX uq_{table}_mid ON {table}(message_id)")
    names = ["tickets.tests", "tickets.test_followup_policy", "tickets.test_followup_workflow"]
    names.append("integration_checks")
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    connections.close_all()
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
