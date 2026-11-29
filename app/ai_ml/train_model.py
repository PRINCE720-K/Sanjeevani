
from pathlib import Path

import joblib
import numpy as np

from sklearn.ensemble import RandomForestClassifier
from sklearn.model_selection import train_test_split
from sklearn.metrics import (
    accuracy_score,
    classification_report
)


# --------------------------------------
# Model configuration
# --------------------------------------

MODEL_DIR = Path(__file__).resolve().parent / "models"
MODEL_PATH = MODEL_DIR / "blood_bank_ranker.joblib"

FEATURE_NAMES = [
    "distance_km",
    "stock_ratio",
    "priority_score"
]

RANDOM_SEED = 42


# --------------------------------------
# Generate synthetic training dataset
# --------------------------------------

def generate_training_data(n_samples=5000):

    rng = np.random.default_rng(RANDOM_SEED)

    distance = rng.uniform(0, 100, n_samples)

    stock_ratio = rng.uniform(1, 10, n_samples)

    priority_score = rng.integers(1, 4, n_samples)

    # Simulated suitability rule.
    # These are NOT actual hospital outcomes.
    simulated_score = (
        0.55 * (1 - distance / 100)
        + 0.30 * np.minimum(stock_ratio / 5, 1)
        + 0.15 * (priority_score / 3)
    )

    labels = (simulated_score >= 0.60).astype(int)

    X = np.column_stack([
        distance,
        stock_ratio,
        priority_score
    ])

    return X, labels


# --------------------------------------
# Train ML model
# --------------------------------------

def train_model():

    print("Generating synthetic dataset...")

    X, y = generate_training_data()

    X_train, X_test, y_train, y_test = train_test_split(
        X,
        y,
        test_size=0.20,
        random_state=RANDOM_SEED,
        stratify=y
    )

    model = RandomForestClassifier(
        n_estimators=200,
        max_depth=10,
        min_samples_leaf=5,
        random_state=RANDOM_SEED,
        n_jobs=-1
    )

    print("Training Random Forest model...")

    model.fit(X_train, y_train)

    predictions = model.predict(X_test)

    print("\nSynthetic Test Accuracy:",
          round(accuracy_score(y_test, predictions) * 100, 2), "%")

    print("\nClassification Report:")
    print(classification_report(y_test, predictions))

    MODEL_DIR.mkdir(parents=True, exist_ok=True)

    artifact = {
        "model": model,
        "feature_names": FEATURE_NAMES,
        "model_version": "prototype_v1",
        "training_data": "synthetic",
        "validated_on_real_outcomes": False
    }

    joblib.dump(artifact, MODEL_PATH)

    print("\nModel saved at:", MODEL_PATH)


if __name__ == "__main__":
    train_model()
