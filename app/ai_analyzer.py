import re
import joblib
from pathlib import Path

from .models import EmailInput, AIAnalysis
BASE_DIR = Path(__file__).resolve().parent.parent


# Load our own trained ML model
MODEL_PATH = BASE_DIR / "ml_model" / "email_classifier.pkl"
VECTORIZER_PATH = BASE_DIR / "ml_model" / "tfidf_vectorizer.pkl"

model = joblib.load(MODEL_PATH)
vectorizer = joblib.load(VECTORIZER_PATH)


def analyze_email(email: EmailInput) -> AIAnalysis:

    # Combine subject and body
    text = f"{email.subject}\n{email.body}".strip()

    # Convert email text into TF-IDF features
    features = vectorizer.transform([text])

    # Predict category using our trained ML model
    prediction = model.predict(features)[0]

    # Get confidence score
    probabilities = model.predict_proba(features)[0]
    confidence = float(max(probabilities))

    # -----------------------------------
    # Ticket decision
    # -----------------------------------

    if prediction == "TECHNICAL_ISSUE":
        is_ticket = True

    else:
        is_ticket = False

    # -----------------------------------
    # Extract product
    # -----------------------------------

    product_name = None

    product_match = re.search(
        r"\b(Device X Pro|Device X|Machine M)\b",
        text,
        re.IGNORECASE
    )

    if product_match:
        product_name = product_match.group(1)

    # -----------------------------------
    # Extract model
    # -----------------------------------

    model_number = None

    model_match = re.search(
        r"\b(DX\d+|MM\d+)\b",
        text,
        re.IGNORECASE
    )

    if model_match:
        model_number = model_match.group(1).upper()

    # -----------------------------------
    # Extract site
    # -----------------------------------

    site = None

    site_match = re.search(
        r"\b(Gurgaon|Jaipur|Hyderabad|Delhi|Mumbai|Bengaluru)\b",
        text,
        re.IGNORECASE
    )

    if site_match:
        site = site_match.group(1)

    # -----------------------------------
    # Issue information
    # -----------------------------------

    issue_summary = None
    issue_description = None
    issue_category = None
    priority = None

    if is_ticket:

        issue_summary = (
            email.subject.strip()
            if email.subject.strip()
            else "Customer-reported technical issue"
        )

        issue_description = email.body.strip()

        issue_category = "PRODUCT_MALFUNCTION"

        # Simple priority rules
        urgent_words = [
            "urgent",
            "urgently",
            "critical",
            "immediate",
            "down",
            "not starting"
        ]

        if any(word in text.lower() for word in urgent_words):
            priority = "HIGH"
        else:
            priority = "MEDIUM"

    # -----------------------------------
    # Return analysis
    # -----------------------------------

    return AIAnalysis(
        category=prediction,
        is_ticket=is_ticket,
        customer_email=email.sender_email,
        customer_name=email.sender_name,
        company_name=None,
        product_name=product_name,
        model=model_number,
        site=site,
        issue_summary=issue_summary,
        issue_description=issue_description,
        issue_category=issue_category,
        priority=priority,
        confidence_score=confidence,
    )