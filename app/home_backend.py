
import hashlib
import logging
import re
import time
from collections import defaultdict, deque
from threading import Lock

from flask import Blueprint, jsonify, request
from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter
from google.api_core.exceptions import AlreadyExists


home_api = Blueprint("home_api", __name__)

logger = logging.getLogger(__name__)


# ---------------------------------------
# FIRESTORE
# ---------------------------------------

def get_db():
    # Firebase Admin must already be initialized.
    return firestore.client()


# ---------------------------------------
# VALIDATION HELPERS
# ---------------------------------------

def clean_text(value, max_length=500):
    if not isinstance(value, str):
        return ""

    return value.strip()[:max_length]


def valid_email(email):
    return bool(
        re.fullmatch(
            r"[^@\s]+@[^@\s]+\.[^@\s]+",
            email
        )
    )


def json_error(message, status=400):
    return jsonify({
        "success": False,
        "message": message
    }), status


# ---------------------------------------
# BASIC RATE LIMITER
# Development / single-process only.
# Use Redis-backed limits in production.
# ---------------------------------------

_rate_records = defaultdict(deque)
_rate_lock = Lock()


def check_rate_limit(key, limit=5, window=60):
    now = time.monotonic()

    with _rate_lock:
        records = _rate_records[key]

        while records and now - records[0] > window:
            records.popleft()

        if len(records) >= limit:
            return False

        records.append(now)

    return True


def client_rate_key(action):
    # Use request.remote_addr.
    # Configure trusted proxy handling separately
    # when deploying behind a reverse proxy.
    return f"{action}:{request.remote_addr}"


# ---------------------------------------
# FIRESTORE COUNT HELPER
# ---------------------------------------

def count_documents(collection_name, filters=None):
    query = get_db().collection(collection_name)

    for field, operator, value in filters or []:
        query = query.where(
            filter=FieldFilter(field, operator, value)
        )

    result = query.count().get()

    return result[0][0].value


# ---------------------------------------
# 1. HOMEPAGE STATISTICS
# GET /api/home/statistics
# ---------------------------------------

@home_api.route("/api/home/statistics", methods=["GET"])
def home_statistics():
    try:
        donors = count_documents(
            "users",
            [("role", "==", "donor")]
        )

        hospitals = count_documents(
            "hospitals"
        )

        blood_banks = count_documents(
            "blood_banks"
        )

        completed_requests = count_documents(
            "blood_requests",
            [("status", "==", "completed")]
        )

        return jsonify({
            "success": True,
            "statistics": {
                "donors": donors,
                "hospitals": hospitals,
                "blood_banks": blood_banks,
                "completed_requests": completed_requests
            }
        })

    except Exception:
        logger.exception(
            "Failed to load homepage statistics"
        )

        return json_error(
            "Statistics are temporarily unavailable.",
            503
        )


# ---------------------------------------
# 2. PUBLIC VERIFIED HOSPITALS
# GET /api/home/hospitals
# ---------------------------------------

@home_api.route("/api/home/hospitals", methods=["GET"])
def public_hospitals():
    try:
        query = (
            get_db()
            .collection("hospitals")
            .where(
                filter=FieldFilter(
                    "is_verified",
                    "==",
                    True
                )
            )
            .limit(12)
        )

        hospitals = []

        for doc in query.stream():
            data = doc.to_dict() or {}

            hospital_name = clean_text(
                data.get("hospital_name")
                or data.get("name"),
                120
            )

            if not hospital_name:
                continue

            hospitals.append({
                "name": hospital_name,
                "city": clean_text(
                    data.get("city"), 80
                ),
                "state": clean_text(
                    data.get("state"), 80
                )
            })

        return jsonify({
            "success": True,
            "hospitals": hospitals
        })

    except Exception:
        logger.exception(
            "Failed to load hospital directory"
        )

        return json_error(
            "Hospital directory unavailable.",
            503
        )


# ---------------------------------------
# 3. CONTACT FORM
# POST /api/home/contact
# ---------------------------------------

@home_api.route("/api/home/contact", methods=["POST"])
def contact_message():

    if not check_rate_limit(
        client_rate_key("contact"),
        limit=5,
        window=3600
    ):
        return json_error(
            "Too many messages. Please try later.",
            429
        )

    if not request.is_json:
        return json_error(
            "JSON request required.",
            415
        )

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return json_error(
            "Invalid request data."
        )

    name = clean_text(
        data.get("name"), 100
    )

    email = clean_text(
        data.get("email"), 150
    ).lower()

    message = clean_text(
        data.get("message"), 3000
    )

    if len(name) < 2:
        return json_error(
            "Enter a valid full name."
        )

    if not valid_email(email):
        return json_error(
            "Enter a valid email address."
        )

    if len(message) < 10:
        return json_error(
            "Message must contain at least 10 characters."
        )

    try:
        get_db().collection(
            "contact_messages"
        ).add({
            "name": name,
            "email": email,
            "message": message,
            "status": "new",
            "created_at": firestore.SERVER_TIMESTAMP
        })

        return jsonify({
            "success": True,
            "message": "Your message has been received."
        })

    except Exception:
        logger.exception(
            "Failed to save contact message"
        )

        return json_error(
            "Unable to send message. Try again.",
            500
        )


# ---------------------------------------
# 4. NEWSLETTER
# POST /api/home/newsletter
# ---------------------------------------

@home_api.route("/api/home/newsletter", methods=["POST"])
def newsletter_subscription():

    if not check_rate_limit(
        client_rate_key("newsletter"),
        limit=5,
        window=3600
    ):
        return json_error(
            "Too many attempts. Try later.",
            429
        )

    if not request.is_json:
        return json_error(
            "JSON request required.",
            415
        )

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return json_error(
            "Invalid request data."
        )

    email = clean_text(
        data.get("email"), 150
    ).lower()

    if not valid_email(email):
        return json_error(
            "Enter a valid email address."
        )

    doc_id = hashlib.sha256(
        email.encode("utf-8")
    ).hexdigest()

    try:
        reference = (
            get_db()
            .collection("newsletter_subscribers")
            .document(doc_id)
        )

        # Atomic creation prevents duplicate records.
        reference.create({
            "email": email,
            "status": "active",
            "subscribed_at": firestore.SERVER_TIMESTAMP
        })

        return jsonify({
            "success": True,
            "message": "Subscription successful."
        })

    except AlreadyExists:
        return jsonify({
            "success": True,
            "message": "This email is already subscribed."
        })

    except Exception:
        logger.exception(
            "Failed to subscribe newsletter email"
        )

        return json_error(
            "Subscription failed. Try again.",
            500
        )
