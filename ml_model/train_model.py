import pandas as pd
import joblib

from sklearn.model_selection import train_test_split
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, classification_report


# 1. Load the dataset
df = pd.read_csv("ml_model/email_dataset.csv")

X = df["email"]
y = df["category"]


# 2. Split the dataset into training and testing data
X_train, X_test, y_train, y_test = train_test_split(
    X,
    y,
    test_size=0.25,
    random_state=42,
    stratify=y
)


# 3. Convert email text into numerical features
vectorizer = TfidfVectorizer(
    lowercase=True,
    stop_words="english"
)

X_train_tfidf = vectorizer.fit_transform(X_train)
X_test_tfidf = vectorizer.transform(X_test)


# 4. Create and train our ML model
model = LogisticRegression(
    max_iter=1000,
    random_state=42
)

model.fit(X_train_tfidf, y_train)


# 5. Test the model
y_pred = model.predict(X_test_tfidf)

accuracy = accuracy_score(y_test, y_pred)

print("\n===== MODEL RESULTS =====")
print(f"Accuracy: {accuracy:.2f}")

print("\n===== CLASSIFICATION REPORT =====")
print(classification_report(y_test, y_pred, zero_division=0))


# 6. Save the trained model and TF-IDF vectorizer
joblib.dump(model, "ml_model/email_classifier.pkl")
joblib.dump(vectorizer, "ml_model/tfidf_vectorizer.pkl")

print("\n===== MODEL SAVED =====")
print("Model: ml_model/email_classifier.pkl")
print("Vectorizer: ml_model/tfidf_vectorizer.pkl")
