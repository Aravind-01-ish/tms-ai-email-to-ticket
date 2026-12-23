
import os
from dotenv import load_dotenv

load_dotenv()

CONFIDENCE_AUTO_THRESHOLD = float(
    os.getenv("CONFIDENCE_AUTO_THRESHOLD", "0.85")
)

CONFIDENCE_REVIEW_THRESHOLD = float(
    os.getenv("CONFIDENCE_REVIEW_THRESHOLD", "0.60")
)

DUPLICATE_SIMILARITY_THRESHOLD = float(
    os.getenv("DUPLICATE_SIMILARITY_THRESHOLD", "0.85")
)

REVIEW_DUPLICATE_THRESHOLD = float(
    os.getenv("REVIEW_DUPLICATE_THRESHOLD", "0.70")
)


# Optional semantic duplicate review
SEMANTIC_DUPLICATE_REVIEW_ENABLED = (
    os.getenv(
        "SEMANTIC_DUPLICATE_REVIEW_ENABLED",
        "false"
    ).strip().lower() in {"1", "true", "yes", "on"}
)
