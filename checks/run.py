"""Test the current checkout in a temporary directory with synthetic SQLite data."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCES = """
app/ai_analyzer.py app/duplicate_detector.py app/models.py app/semantic_duplicate_detector.py
app/validators.py review_dashboard.py requirements.txt
django_backend/tickets/authentication.py django_backend/tickets/db_router.py
django_backend/tickets/followup_policy.py django_backend/tickets/models.py
django_backend/tickets/processing_service.py django_backend/tickets/review_service.py
django_backend/tickets/test_followup_policy.py django_backend/tickets/test_followup_workflow.py
django_backend/tickets/tests.py django_backend/tickets/ticket_service.py
django_backend/tickets/urls.py django_backend/tickets/views.py django_backend/tickets/workflow.py
""".split()


def copy_source(path, target):
    if not path.is_file() or path.resolve() != path:
        raise SystemExit("Missing or redirected file " + path.name)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(path.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trusted-model-dir", type=Path,
                        help="Optional trusted ml_model directory outside this checkout. Pickle files can execute code.")
    args = parser.parse_args()
    env = {k: v for k, v in os.environ.items() if k in (
        "HOME", "PATH", "LANG", "LC_ALL", "TEMP", "TMPDIR", "TMP", "HF_HOME",
        "HF_HUB_CACHE", "SENTENCE_TRANSFORMERS_HOME", "TRANSFORMERS_CACHE", "XDG_CACHE_HOME",
        "HUGGINGFACE_HUB_CACHE", "VIRTUAL_ENV")}
    env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
               STREAMLIT_BROWSER_GATHER_USAGE_STATS="false", TOKENIZERS_PARALLELISM="false")
    with tempfile.TemporaryDirectory(prefix="tms-checks-") as directory:
        sandbox = Path(directory).resolve()
        source = sandbox / "source"
        for name in SOURCES:
            copy_source(ROOT / name, source / name)
        for package in ("app", "django_backend/tickets"):
            (source / package / "__init__.py").touch()
        for name in ("verify.py", "integration_checks.py", "check_dashboard.py", "model_checks.py"):
            copy_source(ROOT / "checks" / name, sandbox / name)
        for name in ("verify.py", "check_dashboard.py"):
            proc = subprocess.run([sys.executable, "-I", "-B", name], cwd=sandbox, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            if proc.returncode:
                print(proc.stdout)
                raise SystemExit("Failed " + name)
            print(name, *[line for line in proc.stdout.splitlines()
                          if line.startswith(("Python ", "Ran ", "OK"))], flush=True)
        if args.trusted_model_dir is None:
            print("ML artifact checks skipped. No model files were loaded.")
            return
        model_dir = args.trusted_model_dir.resolve()
        if model_dir.name != "ml_model" or model_dir.is_relative_to(ROOT):
            raise SystemExit("Choose the trusted ml_model folder outside this checkout.")
        subprocess.run([sys.executable, "-I", "-B", str(sandbox / "model_checks.py"),
                        str(source), "--trust-local-models"], cwd=model_dir.parent, env=env, check=True)


if __name__ == "__main__":
    main()
