
import math
from pathlib import Path
from datetime import datetime, timedelta, timezone

import joblib
import numpy as np

from app.extensions import db
from google.cloud.firestore_v1.base_query import FieldFilter


# ==========================================
# CONFIGURATION
# ==========================================

MODEL_PATH = (
    Path(__file__).resolve().parent
    / "models"
    / "blood_bank_ranker.joblib"
)

VALID_BLOOD_GROUPS = {
    "A+", "A-", "B+", "B-",
    "AB+", "AB-", "O+", "O-"
}

PRIORITY_SCORES = {
    "normal": 1,
    "urgent": 2,
    "critical": 3,
    "emergency": 3
}

MAX_SEARCH_DISTANCE_KM = 60.0
MAX_MODEL_DISTANCE_KM = 60.0

# Fallback notification expiry if request has no expiry
NOTIFICATION_EXPIRY_HOURS = 1

# Request statuses that end the recommendation
FINAL_REQUEST_STATUSES = {
    "fulfilled",
    "completed",
    "cancelled",
    "canceled",
    "expired",
    "rejected",
    "blood_bank_rejected"
}


# ==========================================
# LOAD ML MODEL
# ==========================================

def load_ml_model():
    if not MODEL_PATH.exists():
        raise FileNotFoundError(
            f"ML model not found: {MODEL_PATH}. "
            "Run python -m app.ai_ml.train_model first."
        )

    artifact = joblib.load(MODEL_PATH)

    if artifact.get("training_data") != "synthetic":
        raise ValueError(
            "Unexpected training data metadata."
        )

    expected_features = [
        "distance_km",
        "stock_ratio",
        "priority_score"
    ]

    if artifact.get("feature_names") != expected_features:
        raise ValueError(
            "ML model feature mismatch."
        )

    return artifact["model"]


# ==========================================
# DISTANCE CALCULATION
# ==========================================

def calculate_distance(lat1, lon1, lat2, lon2):
    radius = 6371.0

    lat1, lon1, lat2, lon2 = map(
        math.radians,
        [
            float(lat1),
            float(lon1),
            float(lat2),
            float(lon2)
        ]
    )

    dlat = lat2 - lat1
    dlon = lon2 - lon1

    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1)
        * math.cos(lat2)
        * math.sin(dlon / 2) ** 2
    )

    a = min(1.0, max(0.0, a))

    return (
        2 * radius
        * math.asin(math.sqrt(a))
    )


# ==========================================
# ACTIVE BLOOD BANKS
# ==========================================

def get_active_blood_banks():
    banks = []

    for document in db.collection(
        "blood_banks"
    ).stream():

        bank = document.to_dict() or {}

        if (
            bank.get("status") == "active"
            and bank.get("is_verified") is True
        ):
            bank["uid"] = document.id
            banks.append(bank)

    return banks


# ==========================================
# INVENTORY CHECK
# ==========================================

def check_blood_inventory(
    bank_uid,
    blood_group,
    required_units
):
    available_units = 0

    documents = (
        db.collection("blood_inventory")
        .where(
            filter=FieldFilter(
                "blood_bank_uid",
                "==",
                bank_uid
            )
        )
        .stream()
    )

    for document in documents:
        inventory = document.to_dict() or {}

        if (
            str(
                inventory.get("blood_group", "")
            ).strip().upper() == blood_group
        ):
            available_units += max(
                0,
                int(inventory.get("units", 0) or 0)
            )

    return available_units


# ==========================================
# ML SUITABILITY
# ==========================================

def predict_suitability(
    model,
    distance_km,
    stock_ratio,
    priority_score
):
    features = np.array([[
        distance_km,
        stock_ratio,
        priority_score
    ]], dtype=float)

    probability = model.predict_proba(
        features
    )[0]

    class_labels = list(model.classes_)

    if 1 not in class_labels:
        raise ValueError(
            "Positive suitability class missing."
        )

    positive_index = class_labels.index(1)

    return round(
        float(
            probability[positive_index]
        ) * 100,
        2
    )


# ==========================================
# DATE HELPERS
# ==========================================

def _as_utc_datetime(value):
    if value is None:
        return None

    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(
                tzinfo=timezone.utc
            )

        return value.astimezone(
            timezone.utc
        )

    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )

            if parsed.tzinfo is None:
                parsed = parsed.replace(
                    tzinfo=timezone.utc
                )

            return parsed.astimezone(
                timezone.utc
            )

        except ValueError:
            return None

    return None


def _notification_expiry(request_data):
    now = datetime.now(timezone.utc)

    # Use the request's expiry if available
    for field in (
        "expires_at",
        "expiry_at",
        "expiration_time"
    ):
        expiry = _as_utc_datetime(
            request_data.get(field)
        )

        if expiry is not None:
            return expiry

    # Default expiry
    return now + timedelta(
        hours=NOTIFICATION_EXPIRY_HOURS
    )


# ==========================================
# NOTIFICATION DOCUMENT ID
# ==========================================

def _notification_id(request_id, bank_uid):
    return (
        f"blood_recommendation_"
        f"{request_id}_{bank_uid}"
    )


# ==========================================
# DELETE REQUEST NOTIFICATIONS
# ==========================================

def remove_blood_bank_recommendation_notifications(
    request_id
):
    """
    Remove recommendation notifications for a request.
    Call this when the request expires or finishes.
    """

    documents = (
        db.collection("notifications")
        .where(
            filter=FieldFilter(
                "request_id",
                "==",
                request_id
            )
        )
        .stream()
    )

    deleted_count = 0

    for document in documents:
        data = document.to_dict() or {}

        if data.get("type") != "blood_recommendation":
            continue

        document.reference.delete()
        deleted_count += 1

    return deleted_count


# ==========================================
# CREATE RECOMMENDATION NOTIFICATIONS
# ==========================================

def sync_blood_bank_recommendation_notifications(
    request_id,
    request_data,
    recommendations,
    hospital_name
):
    """
    Create alerts for eligible recommended banks.

    Repeated calls will not reset existing alerts.
    Alerts for banks no longer recommended are removed.
    """

    now = datetime.now(timezone.utc)
    expires_at = _notification_expiry(
        request_data
    )

    status = str(
        request_data.get("status", "")
    ).strip().lower()

    if (
        status in FINAL_REQUEST_STATUSES
        or expires_at <= now
    ):
        remove_blood_bank_recommendation_notifications(
            request_id
        )
        return 0

    collection = db.collection(
        "notifications"
    )

    valid_notification_ids = set()

    blood_group = str(
        request_data.get("blood_group", "")
    ).strip().upper()

    units = int(
        request_data.get("units", 0) or 0
    )

    created_count = 0

    for bank in recommendations:
        bank_uid = bank["blood_bank_uid"]

        notification_id = _notification_id(
            request_id,
            bank_uid
        )

        valid_notification_ids.add(
            notification_id
        )

        notification_ref = collection.document(
            notification_id
        )

        # Do not recreate or reset existing notification
        existing = notification_ref.get()

        if existing.exists:
            continue

        notification_ref.create({
            "recipient_uid": bank_uid,
            "recipient_role": "blood_bank",

            "request_id": request_id,

            "title": "New Blood Request Recommendation",

            "message": (
                f"{hospital_name} needs "
                f"{units} unit(s) of "
                f"{blood_group} blood. "
                f"Your blood bank is eligible "
                f"for review."
            ),

            "type": "blood_recommendation",

            "blood_group": blood_group,
            "units": units,

            "priority": request_data.get(
                "priority", "Normal"
            ),

            "distance_km": bank.get(
                "distance_km"
            ),

            "ml_score": bank.get(
                "ml_score"
            ),

            "is_read": False,

            "created_at": now,
            "expires_at": expires_at
        })

        created_count += 1

    # Remove notifications for banks no longer eligible
    existing_documents = (
        collection
        .where(
            filter=FieldFilter(
                "request_id",
                "==",
                request_id
            )
        )
        .stream()
    )

    for document in existing_documents:
        data = document.to_dict() or {}

        if data.get("type") != "blood_recommendation":
            continue

        if document.id not in valid_notification_ids:
            document.reference.delete()

    return created_count


# ==========================================
# MAIN AI/ML RECOMMENDATION
# ==========================================

def recommend_blood_banks_for_request(
    request_id
):
    request_doc = (
        db.collection("blood_requests")
        .document(request_id)
        .get()
    )

    if not request_doc.exists:
        raise ValueError(
            "Blood request not found."
        )

    request_data = request_doc.to_dict() or {}

    status = str(
        request_data.get("status", "")
    ).strip().lower()

    # Remove notifications for finished requests
    if status in FINAL_REQUEST_STATUSES:
        remove_blood_bank_recommendation_notifications(
            request_id
        )
        return []

    # Do not recommend for expired requests
    expires_at = _as_utc_datetime(
        request_data.get("expires_at")
    )

    if (
        expires_at is not None
        and expires_at <= datetime.now(timezone.utc)
    ):
        remove_blood_bank_recommendation_notifications(
            request_id
        )
        return []

    hospital_uid = (
        request_data.get("hospital_uid")
        or request_data.get("hospital_id")
    )

    if not hospital_uid:
        raise ValueError(
            "Hospital UID missing."
        )

    blood_group = str(
        request_data.get("blood_group", "")
    ).strip().upper()

    if blood_group not in VALID_BLOOD_GROUPS:
        raise ValueError(
            "Invalid blood group."
        )

    required_units = int(
        request_data.get("units", 0)
    )

    if required_units <= 0:
        raise ValueError(
            "Invalid required units."
        )

    priority = str(
        request_data.get(
            "priority",
            "Normal"
        )
    ).strip().lower()

    priority_score = PRIORITY_SCORES.get(
        priority, 1
    )

    hospital_doc = (
        db.collection("hospitals")
        .document(hospital_uid)
        .get()
    )

    if not hospital_doc.exists:
        raise ValueError(
            "Hospital not found."
        )

    hospital_data = hospital_doc.to_dict() or {}

    hospital_name = hospital_data.get(
        "hospital_name",
        "Hospital"
    )

    hospital_location = (
        hospital_data.get(
            "hospital_location"
        ) or {}
    )

    hospital_lat = hospital_location.get(
        "latitude"
    )

    hospital_lon = hospital_location.get(
        "longitude"
    )

    if (
        hospital_lat is None
        or hospital_lon is None
    ):
        raise ValueError(
            "Hospital coordinates missing."
        )

    model = load_ml_model()
    recommendations = []

    excluded_uids = set(
        request_data.get(
            "rejected_blood_bank_uids"
        ) or []
    )

    for bank in get_active_blood_banks():
        bank_uid = bank["uid"]

        if bank_uid in excluded_uids:
            continue

        bank_location = (
            bank.get(
                "blood_bank_location"
            ) or {}
        )

        bank_lat = bank_location.get(
            "latitude"
        )

        bank_lon = bank_location.get(
            "longitude"
        )

        if (
            bank_lat is None
            or bank_lon is None
        ):
            continue

        distance = calculate_distance(
            hospital_lat,
            hospital_lon,
            bank_lat,
            bank_lon
        )

        if distance > MAX_SEARCH_DISTANCE_KM:
            continue

        available_units = check_blood_inventory(
            bank_uid,
            blood_group,
            required_units
        )

        if available_units < required_units:
            continue

        stock_ratio = (
            available_units / required_units
        )

        if distance <= MAX_MODEL_DISTANCE_KM:
            ml_score = predict_suitability(
                model,
                distance,
                stock_ratio,
                priority_score
            )

            ranking_method = "ml_prototype"

        else:
            ml_score = None
            ranking_method = "distance_fallback"

        recommendations.append({
            "blood_bank_uid": bank_uid,

            "blood_bank_name": bank.get(
                "blood_bank_name",
                "Unknown"
            ),

            "blood_group": blood_group,

            "required_units": required_units,

            "available_units": available_units,

            "distance_km": round(
                distance, 2
            ),

            "priority": priority,

            "ml_score": ml_score,

            "ranking_method": ranking_method,

            "city": bank.get(
                "city", ""
            ),

            "location_name": bank_location.get(
                "location_name", ""
            ),

            "status": "eligible"
        })

    # Nearest eligible bank first
    recommendations.sort(
        key=lambda bank: (
            bank["distance_km"],
            -(
                bank["ml_score"]
                if bank["ml_score"] is not None
                else 0
            ),
            -bank["available_units"]
        )
    )

    for index, bank in enumerate(
        recommendations,
        start=1
    ):
        bank["rank"] = index

    # ======================================
    # CREATE / SYNC FIRESTORE NOTIFICATIONS
    # ======================================

    sync_blood_bank_recommendation_notifications(
        request_id=request_id,
        request_data=request_data,
        recommendations=recommendations,
        hospital_name=hospital_name
    )

    return recommendations
