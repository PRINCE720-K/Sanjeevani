import math
import secrets
import time
import os
import uuid
from pathlib import Path
from math import isfinite
from google.api_core.exceptions import AlreadyExists
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from flask import (
    current_app, flash, jsonify, render_template, request, session, redirect, url_for,abort,send_file
)
from google.cloud.firestore_v1.base_query import FieldFilter
import pytz
from firebase_admin import auth as firebase_auth, firestore
from app.blood_bank import blood_bank
from app.extensions import db
from app.utils.auth import login_required, role_required
india_tz = pytz.timezone("Asia/Kolkata")
india_time = datetime.now(india_tz)
ist = pytz.timezone('Asia/Kolkata')
from app.ai_ml.blood_bank_recommender import (
    check_blood_inventory
)
from werkzeug.utils import secure_filename

import re
import traceback
from google.api_core.exceptions import AlreadyExists
from app.ai_ml.request_dispatcher import (
    dispatch_blood_request
)

# =====================================================
# HELPERS
# =====================================================

def _bank_uid():
    return session.get("uid")


def _json_body():
    return request.get_json(silent=True) or {}


def _error(message, status=400):
    return jsonify({
        "success": False,
        "message": message
    }), status


def _clean_text(value):
    return value.strip() if isinstance(value, str) else ""


def _bank_profile():
    uid = _bank_uid()

    if not uid:
        return {}

    doc = db.collection("blood_banks").document(uid).get()
    return doc.to_dict() or {}


def _inventory_rows():
    rows = []

    query = (
    db.collection("blood_inventory")
    .where(
        filter=FieldFilter(
            "blood_bank_uid",
            "==",
            _bank_uid()
        )
    )
)

    for doc in query.stream():
        item = doc.to_dict() or {}
        item["id"] = doc.id
        rows.append(item)

    return sorted(
        rows,
        key=lambda item: str(item.get("blood_group", ""))
    )



# def _assigned_requests():
#     uid = _bank_uid()

#     if not uid:
#         print("BLOOD BANK UID NOT FOUND")
#         return []
    
#     requests_found = {}

#     print("CURRENT BLOOD BANK UID:", uid)

#     for field in (
#         "assigned_blood_bank_uid",
#         "blood_bank_uid"
#     ):
#         try:
#             docs = (
#                 db.collection("blood_requests")
#                 .where(
#                     filter=FieldFilter(
#                         field,
#                         "==",
#                         uid
#                     )
#                 )
#                 .stream()
#             )

#             for doc in docs:
#                 data = doc.to_dict() or {}

#                 requests_found[doc.id] = {
#                     "id": doc.id,
#                     **data
#                 }

#         except Exception as exc:
#             print(
#                 f"REQUEST QUERY ERROR ({field}):",
#                 repr(exc)
#             )

#     result = list(requests_found.values())

#     result.sort(
#         key=lambda item: str(item.get("created_at", "")),
#         reverse=True
#     )

#     print("TOTAL ASSIGNED REQUESTS:", len(result))

#     return result



def _assigned_requests():
    uid = _bank_uid()

    if not uid:
        print("BLOOD BANK UID NOT FOUND")
        return []

    requests_found = {}

    for field in (
        "assigned_blood_bank_uid",
        "blood_bank_uid"
    ):
        try:
            docs = (
                db.collection("blood_requests")
                .where(
                    filter=FieldFilter(
                        field,
                        "==",
                        uid
                    )
                )
                .stream()
            )

            for doc in docs:

                data = doc.to_dict() or {}

                item = {
                    **data,
                    "id": doc.id
                }

                item["receipt_url"] = (
                    url_for(
                        "blood_bank.view_issue_receipt",
                        request_id=doc.id
                    )
                    if item.get("receipt_filename")
                    and str(
                        item.get("status", "")
                    ).strip().lower() == "fulfilled"
                    else None
                )

                requests_found[doc.id] = item

        except Exception:
            current_app.logger.exception(
                "Failed to fetch assigned requests for field %s",
                field
            )

    result = list(requests_found.values())

    result.sort(
        key=lambda item: str(
            item.get("created_at", "")
        ),
        reverse=True
    )

    return result



import re
import requests
from math import isfinite
from urllib.parse import quote, urlparse, parse_qs, unquote
from flask import request, jsonify


ALLOWED_GOOGLE_MAP_HOSTS = {
    "google.com",
    "www.google.com",
    "maps.google.com",
    "google.co.in",
    "www.google.co.in",
    "maps.app.goo.gl",
    "goo.gl"
}


def extract_map_coordinates(url):
    decoded = unquote(url)

    # Google Maps: /@latitude,longitude,zoom
    match = re.search(
        r"@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)",
        decoded
    )

    # Google Maps place URLs: !3dLAT!4dLNG
    if not match:
        match = re.search(
            r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)",
            decoded
        )

    # Google Maps query parameters
    if not match:
        parsed = urlparse(decoded)
        params = parse_qs(parsed.query)

        for key in ("q", "query", "ll", "center"):
            value = params.get(key, [""])[0]

            match = re.search(
                r"(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)",
                value
            )

            if match:
                break

    if not match:
        return None

    latitude = float(match.group(1))
    longitude = float(match.group(2))

    if not (
        isfinite(latitude)
        and isfinite(longitude)
        and -90 <= latitude <= 90
        and -180 <= longitude <= 180
    ):
        return None

    return {
        "latitude": latitude,
        "longitude": longitude
    }


@blood_bank.route("/resolve-map-link", methods=["POST"])
def resolve_blood_bank_map_link():
    try:
        data = request.get_json(silent=True) or {}
        map_url = str(data.get("map_url", "")).strip()

        if not map_url:
            return jsonify({
                "success": False,
                "message": "Google Maps URL is required."
            }), 400

        if len(map_url) > 2048:
            return jsonify({
                "success": False,
                "message": "Google Maps URL is too long."
            }), 400

        parsed = urlparse(map_url)

        if (
            parsed.scheme != "https"
            or parsed.hostname not in ALLOWED_GOOGLE_MAP_HOSTS
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
        ):
            return jsonify({
                "success": False,
                "message": "Invalid Google Maps URL."
            }), 400

        coordinates = extract_map_coordinates(map_url)

        if coordinates:
            return jsonify({
                "success": True,
                **coordinates
            }), 200

        # Only resolve short-link hosts.
        if parsed.hostname not in {
            "maps.app.goo.gl",
            "goo.gl"
        }:
            return jsonify({
                "success": False,
                "message": (
                    "Coordinates not found. Please use a "
                    "Google Maps location link."
                )
            }), 400

        response = requests.get(
            map_url,
            allow_redirects=False,
            timeout=10,
            headers={
                "User-Agent": "Mozilla/5.0"
            }
        )

        if response.status_code not in (301, 302, 303, 307, 308):
            return jsonify({
                "success": False,
                "message": "Unable to resolve Google Maps short link."
            }), 400

        from urllib.parse import urljoin

        expanded_url = urljoin(
            map_url,
            response.headers.get("Location", "")
        )

        expanded = urlparse(expanded_url)

        if (
            expanded.scheme != "https"
            or expanded.hostname not in ALLOWED_GOOGLE_MAP_HOSTS
            or expanded.username is not None
            or expanded.password is not None
            or expanded.port not in (None, 443)
        ):
            return jsonify({
                "success": False,
                "message": "Unsafe redirect destination."
            }), 400

        coordinates = extract_map_coordinates(expanded_url)

        if not coordinates:
            return jsonify({
                "success": False,
                "message": (
                    "Location coordinates not found in this link. "
                    "Please select the location on the map."
                )
            }), 400

        return jsonify({
            "success": True,
            **coordinates
        }), 200

    except requests.RequestException:
        return jsonify({
            "success": False,
            "message": "Google Maps service unavailable."
        }), 502

    except Exception as exc:
        print("BLOOD BANK MAP ERROR:", repr(exc))

        return jsonify({
            "success": False,
            "message": "Unable to resolve Google Maps link."
        }), 500



# Existing project objects:
# blood_bank = your registered Flask Blueprint
# db = initialized Firestore Admin client
#
# Keep your existing OTP and map-link routes.

DRAFT_DURATION = timedelta(minutes=30)


def bb_error(message, status=400):
    return jsonify({
        "success": False,
        "message": message
    }), status


def bb_text(value):
    return value.strip() if isinstance(value, str) else ""


def bb_current_user():
    header = request.headers.get("Authorization", "")

    if not header.startswith("Bearer "):
        raise ValueError("Firebase ID token is missing.")

    token = header[7:].strip()

    if not token:
        raise ValueError("Firebase ID token is missing.")

    decoded = firebase_auth.verify_id_token(
        token,
        check_revoked=True
    )

    uid = decoded.get("uid")
    email = bb_text(decoded.get("email")).lower()

    if not uid or not email:
        raise ValueError("Invalid Firebase account.")

    return uid, email


def bb_draft_ref(uid):
    return db.collection(
        "registration_drafts"
    ).document(f"blood_bank_{uid}")


def bb_validate_profile(data, firebase_email):
    if not isinstance(data, dict):
        raise ValueError("Invalid registration data.")

    fields = [
        "blood_bank_name",
        "registration_number",
        "pincode",
        "city",
        "state",
        "address",
        "phone"
    ]

    profile = {}

    for field in fields:
        profile[field] = bb_text(data.get(field))

        if not profile[field]:
            raise ValueError(
                field.replace("_", " ").title() + " is required."
            )

    email = bb_text(data.get("email")).lower()

    if email != firebase_email:
        raise ValueError(
            "Email does not match Firebase account."
        )

    profile["email"] = firebase_email

    if not re.fullmatch(r"[6-9][0-9]{9}", profile["phone"]):
        raise ValueError("Invalid Indian phone number.")

    if not re.fullmatch(r"[0-9]{6}", profile["pincode"]):
        raise ValueError("Invalid six-digit pincode.")

    location = data.get("blood_bank_location")

    if not isinstance(location, dict):
        raise ValueError("Select Blood Bank location.")

    try:
        lat = float(location.get("latitude"))
        lng = float(location.get("longitude"))
    except (TypeError, ValueError):
        raise ValueError("Invalid location coordinates.")

    if not (
        math.isfinite(lat)
        and math.isfinite(lng)
        and -90 <= lat <= 90
        and -180 <= lng <= 180
    ):
        raise ValueError("Invalid location coordinates.")

    name = bb_text(location.get("location_name"))

    if not name:
        raise ValueError("Location name is required.")

    profile["blood_bank_location"] = {
        "latitude": lat,
        "longitude": lng,
        "location_name": name
    }

    profile["map_url"] = (
        f"https://www.google.com/maps?q={lat},{lng}"
    )

    return profile


def bb_load_draft(uid):
    ref = bb_draft_ref(uid)
    snapshot = ref.get()

    if not snapshot.exists:
        raise ValueError(
            "Registration draft not found. Please register again."
        )

    draft = snapshot.to_dict() or {}

    if draft.get("uid") != uid:
        raise ValueError("Draft ownership mismatch.")

    if draft.get("role") != "blood_bank":
        raise ValueError("Invalid registration draft.")

    expires_at = draft.get("expires_at")

    if not isinstance(expires_at, datetime):
        raise ValueError("Draft expiry is invalid.")

    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if datetime.now(timezone.utc) >= expires_at:
        ref.delete()
        raise ValueError(
            "Registration draft expired. Please register again."
        )

    return draft


@blood_bank.route("/register", methods=["GET"])
def register_page():
    return render_template(
        "Auth/Blood_Bank_Register.html"
    )


@blood_bank.route("/review", methods=["GET"])
def review_blood_bank():
    return render_template(
        "auth/Blood_Bank_Review.html"
    )


@blood_bank.route("/registration-draft", methods=["POST"])
def save_blood_bank_draft():
    try:
        uid, email = bb_current_user()

        data = request.get_json(silent=True) or {}
        profile = bb_validate_profile(data, email)

        if db.collection("blood_banks").document(uid).get().exists:
            return bb_error(
                "Blood Bank profile already exists.", 409
            )

        now = datetime.now(timezone.utc)

        bb_draft_ref(uid).set({
            **profile,
            "uid": uid,
            "role": "blood_bank",
            "created_at": now,
            "expires_at": now + DRAFT_DURATION
        })

        return jsonify({
            "success": True,
            "message": "Blood Bank draft saved.",
            "review_url": url_for(
                "blood_bank.review_blood_bank"
            )
        }), 200

    except ValueError as exc:
        return bb_error(str(exc))

    except firebase_auth.ExpiredIdTokenError:
        return bb_error("Firebase token expired.", 401)

    except firebase_auth.InvalidIdTokenError:
        return bb_error("Invalid Firebase token.", 401)

    except firebase_auth.UserDisabledError:
        return bb_error("Firebase account disabled.", 403)

    except Exception:
        traceback.print_exc()
        return bb_error(
            "Unable to save registration draft.", 500
        )


@blood_bank.route("/registration-draft", methods=["GET"])
def get_blood_bank_draft():
    try:
        uid, email = bb_current_user()
        draft = bb_load_draft(uid)

        if draft.get("email") != email:
            return bb_error(
                "Draft email does not match account.", 403
            )

        fields = [
            "blood_bank_name",
            "registration_number",
            "pincode",
            "city",
            "state",
            "address",
            "email",
            "phone",
            "blood_bank_location",
            "map_url"
        ]

        profile = {
            field: draft.get(field)
            for field in fields
        }

        return jsonify({
            "success": True,
            "profile": profile
        }), 200

    except ValueError as exc:
        return bb_error(str(exc), 404)

    except Exception:
        traceback.print_exc()
        return bb_error("Unable to load draft.", 500)


@blood_bank.route("/save-profile", methods=["POST"])
def save_blood_bank_profile():
    try:
        uid, email = bb_current_user()
        draft = bb_load_draft(uid)

        profile = bb_validate_profile(draft, email)

        # IMPORTANT:
        # Integrate your existing server-side Email OTP
        # and Phone OTP verification checks here.
        #
        # The frontend's verified flags are NOT proof.
        # Do not mark OTP as verified based only on JS.

        profile.update({
            "uid": uid,
            "role": "blood_bank",
            "status": "pending",
            "is_verified": False,
            "created_at": datetime.now(
                timezone.utc
            ).isoformat()
        })

        ref = db.collection(
            "blood_banks"
        ).document(uid)

        try:
            ref.create(profile)
        except AlreadyExists:
            return bb_error(
                "Blood Bank profile already exists.", 409
            )

        bb_draft_ref(uid).delete()

        return jsonify({
            "success": True,
            "message": (
                "Blood Bank registration submitted. "
                "Your profile is pending admin review."
            )
        }), 201

    except ValueError as exc:
        return bb_error(str(exc))

    except firebase_auth.ExpiredIdTokenError:
        return bb_error("Firebase token expired.", 401)

    except firebase_auth.InvalidIdTokenError:
        return bb_error("Invalid Firebase token.", 401)

    except firebase_auth.UserDisabledError:
        return bb_error("Firebase account disabled.", 403)

    except Exception:
        traceback.print_exc()
        return bb_error(
            "Unable to save Blood Bank profile.", 500
        )




# =====================================================
# DASHBOARD
# =====================================================


@blood_bank.route("/dashboard")
@login_required
@role_required("blood_bank")
def dashboard():
    profile = _bank_profile()
    inventory = _inventory_rows()
    requests_list = _assigned_requests()

    total_units = sum(
        int(item.get("units", 0) or 0)
        for item in inventory
    )

    pending_requests = sum(
        1
        for item in requests_list
        if str(item.get("status", "")).strip().lower()
        in (
            "pending",
            "blood_bank_pending",
            "pending_blood_bank"
        )
    )

    # ==========================================
    # BLOOD BANK NOTIFICATIONS
    # ==========================================

    notification_rows = []
    unread_count = 0

    bank_uid = _bank_uid()

    if bank_uid:
        try:
            query = (
                db.collection("notifications")
                .where(
                    filter=FieldFilter(
                        "recipient_uid",
                        "==",
                        bank_uid
                    )
                )
            )

            for doc in query.stream():
                data = doc.to_dict() or {}

                created_at = data.get("created_at")

                # Display-friendly date
                if hasattr(created_at, "strftime"):
                    display_date = created_at.strftime(
                        "%d %b %Y, %I:%M %p"
                    )
                else:
                    display_date = str(created_at or "")

                is_read = data.get("is_read", False)

                notification_rows.append({
                    **data,
                    "id": doc.id,
                    "title": data.get(
                        "title",
                        "Notification"
                    ),
                    "message": data.get(
                        "message",
                        "New notification"
                    ),
                    "is_read": is_read,
                    "created_at": display_date,
                    "_sort_date": (
                        created_at.isoformat()
                        if hasattr(created_at, "isoformat")
                        else str(created_at or "")
                    )
                })

                if not is_read:
                    unread_count += 1

            # Latest notifications first
            notification_rows.sort(
                key=lambda item: item["_sort_date"],
                reverse=True
            )

            for item in notification_rows:
                item.pop("_sort_date", None)

        except Exception:
            current_app.logger.exception(
                "Failed to load Blood Bank notifications"
            )

    # ==========================================
    # RENDER DASHBOARD
    # ==========================================

    return render_template(
        "Dashboard/Blood_bank/Blood_Bank_Dashboard.html",
        name=(
            session.get("name")
            or profile.get(
                "blood_bank_name",
                "Blood Bank"
            )
        ),
        profile=profile,
        inventory=inventory,
        requests=requests_list,
        total_units=total_units,
        pending_requests=pending_requests,
        notifications=notification_rows,
        unread_count=unread_count
    )


# =====================================================
# BLOOD INVENTORY PAGE
# =====================================================

@blood_bank.route("/blood-inventory")
@login_required
@role_required("blood_bank")
def blood_inventory():
    return render_template(
        "Dashboard/Blood_bank/Blood_Inventory.html",
        inventory=_inventory_rows()
    )


# =====================================================
# BLOOD STOCK PAGE
# =====================================================

@blood_bank.route("/blood-stock")
@login_required
@role_required("blood_bank")
def blood_stock():
    inventory = _inventory_rows()
    totals = {}

    for item in inventory:
        group = str(
            item.get("blood_group", "Unknown")
        ).upper()

        totals[group] = (
            totals.get(group, 0)
            + int(item.get("units", 0) or 0)
        )

    return render_template(
        "Dashboard/Blood_bank/Blood_Stock.html",
        inventory=inventory,
        stock_totals=totals,
        total_units=sum(totals.values())
    )


# =====================================================
# HOSPITAL REQUESTS PAGE
# =====================================================

@blood_bank.route("/hospital-req")
@login_required
@role_required("blood_bank")
def hospital_requests():
    return render_template(
        "Dashboard/Blood_bank/Hospital_Req.html",
        requests=_assigned_requests()
    )


# =====================================================
# ISSUE BLOOD PAGE
# =====================================================

@blood_bank.route("/issue-blood")
@login_required
@role_required("blood_bank")
def issue_blood():
    return render_template(
        "Dashboard/Blood_bank/Issue_Blood.html",
        inventory=_inventory_rows(),
        requests=_assigned_requests()
    )


# =====================================================
# REPORT PAGE
# =====================================================

@blood_bank.route("/report")
@login_required
@role_required("blood_bank")
def report():
    inventory = _inventory_rows()
    requests_list = _assigned_requests()

    return render_template(
        "Dashboard/Blood_bank/Report.html",
        inventory=inventory,
        requests=requests_list,
        total_units=sum(
            int(item.get("units", 0) or 0)
            for item in inventory
        ),
        fulfilled_requests=sum(
            1 for item in requests_list
            if str(item.get("status", "")).lower()
            in ("fulfilled", "completed", "issued")
        ),
        pending_requests=sum(
            1 for item in requests_list
            if str(item.get("status", "")).lower()
            in ("pending", "blood_bank_pending")
        )
    )


# =====================================================
# SETTINGS
# =====================================================

@blood_bank.route("/settings", methods=["GET", "POST"])
@login_required
@role_required("blood_bank")
def settings():
    uid = _bank_uid()
    bank_ref = db.collection("blood_banks").document(uid)

    if request.method == "GET":
        return render_template(
            "Dashboard/Blood_bank/settings.html",
            profile=bank_ref.get().to_dict() or {}
        )

    data = _json_body()
    allowed_fields = (
        "blood_bank_name",
        "phone",
        "pincode",
        "city",
        "state",
        "address"
    )

    updates = {}

    for field in allowed_fields:
        if field in data:
            value = data[field]

            if not isinstance(value, str) or not value.strip():
                return _error(
                    f"Invalid value for {field}."
                )

            updates[field] = value.strip()

    if not updates:
        return _error("No settings fields supplied.")

    updates["updated_at"] = india_time
    bank_ref.update(updates)

    return jsonify({
        "success": True,
        "message": "Settings updated successfully."
    })


# =====================================================
# LOGOUT
# =====================================================

@blood_bank.route("/logout")
@login_required
@role_required("blood_bank")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


# =====================================================
# INVENTORY API — GET ALL STOCK
# =====================================================

@blood_bank.route("/inventory", methods=["GET"])
@login_required
@role_required("blood_bank")
def api_get_inventory():
    return jsonify({
        "success": True,
        "inventory": _inventory_rows()
    })


@blood_bank.route("/reports-data", methods=["GET"])
@login_required
@role_required("blood_bank")
def reports_data():
    try:
        return jsonify({
            "success": True,
            "inventory": _inventory_rows(),
            "requests": _assigned_requests()
        }), 200
    except Exception:
        current_app.logger.exception("Failed to load blood bank reports")
        return jsonify({
            "success": False,
            "message": "Unable to load reports right now."
        }), 500

    
# =====================================================
# ADD BLOOD STOCK API (JSON clients)
# =====================================================

@blood_bank.route("/inventory", methods=["POST"])
@login_required
@role_required("blood_bank")
def api_add_inventory():
    data = _json_body()
    group = _clean_text(data.get("blood_group")).upper()
    units = data.get("units")

    if group not in {"A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"}:
        return _error("Select a valid blood group.")

    if isinstance(units, bool) or not isinstance(units, int) or units <= 0:
        return _error("Units must be a whole number greater than zero.")

    try:
        matches = list(
            db.collection("blood_inventory")
            .where(
                filter=FieldFilter(
                    "blood_bank_uid",
                    "==",
                    _bank_uid()
                )
            )
            .where(
                filter=FieldFilter(
                    "blood_group",
                    "==",
                    group
                )
            )
            .limit(1)
            .stream()
        )

        if matches:
            matches[0].reference.update({
                "units": firestore.Increment(units),
                "updated_at": india_time
            })
        else:
            db.collection("blood_inventory").add({
                "blood_bank_uid": _bank_uid(),
                "blood_group": group,
                "units": units,
                "created_at": india_time,
                "updated_at": india_time
            })

        return jsonify({
            "success": True,
            "message": f"{units} units of {group} added successfully."
        }), 201

    except Exception as exc:
        print("ADD STOCK API ERROR:", repr(exc))
        return _error("Unable to add blood stock.", 500)


# =====================================================
# UPDATE OR DELETE INVENTORY
# =====================================================

@blood_bank.route(
    "/inventory/<inventory_id>",
    methods=["PATCH", "DELETE"]
)
@login_required
@role_required("blood_bank")
def api_update_or_delete_inventory(inventory_id):
    inventory_ref = (
        db.collection("blood_inventory")
        .document(inventory_id)
    )

    snapshot = inventory_ref.get()

    if not snapshot.exists:
        return _error("Inventory item not found.", 404)

    item = snapshot.to_dict() or {}

    if item.get("blood_bank_uid") != _bank_uid():
        return _error(
            "You cannot modify another Blood Bank's inventory.",
            403
        )

    # DELETE STOCK RECORD
    if request.method == "DELETE":
        inventory_ref.delete()

        return jsonify({
            "success": True,
            "message": "Inventory item deleted."
        })

    # UPDATE STOCK RECORD
    data = _json_body()
    updates = {}

    if "units" in data:
        units = data["units"]

        if (
            isinstance(units, bool)
            or not isinstance(units, int)
            or units < 0
        ):
            return _error(
                "Units must be a whole number greater than or equal to zero."
            )

        updates["units"] = units

    if "blood_group" in data:
        group = _clean_text(
            data["blood_group"]
        ).upper()

        if group not in {
            "A+", "A-", "B+", "B-",
            "AB+", "AB-", "O+", "O-"
        }:
            return _error("Select a valid blood group.")

        updates["blood_group"] = group

    if not updates:
        return _error("No valid inventory fields supplied.")

    updates["updated_at"] = india_time
    inventory_ref.update(updates)

    return jsonify({
        "success": True,
        "message": "Inventory updated successfully."
    })


# =====================================================
# HOSPITAL REQUESTS API
# =====================================================

@blood_bank.route(
    "/hospital-requests",
    methods=["GET"]
)
@login_required
@role_required("blood_bank")
def api_hospital_requests():
    return jsonify({
        "success": True,
        "requests": _assigned_requests()
    })


# =====================================================
# ACCEPT OR REJECT HOSPITAL REQUEST
# =====================================================



@blood_bank.route(
    "/hospital-requests/<request_id>/respond",
    methods=["POST"]
)
@login_required
@role_required("blood_bank")
def respond_to_hospital_request(request_id):

    data = _json_body()
    action = _clean_text(data.get("action")).lower()

    if action not in {"accept", "reject"}:
        return _error(
            "Action must be 'accept' or 'reject'."
        )

    bank_uid = _bank_uid()

    if not bank_uid:
        return _error("Blood Bank login required.", 401)

    request_ref = (
        db.collection("blood_requests")
        .document(request_id)
    )

    allowed_statuses = {
        "pending",
        "blood_bank_pending",
        "pending_blood_bank"
    }

    def as_utc(value):
        if not isinstance(value, datetime):
            return None

        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)

        return value.astimezone(timezone.utc)

    try:
        # ==========================================
        # 1. INITIAL VALIDATION
        # ==========================================

        snapshot = request_ref.get()

        if not snapshot.exists:
            return _error("Blood request not found.", 404)

        record = snapshot.to_dict() or {}

        assigned_uid = (
            record.get("assigned_blood_bank_uid")
            or record.get("blood_bank_uid")
        )

        if assigned_uid != bank_uid:
            return _error(
                "This request is not assigned to your Blood Bank.",
                403
            )

        if record.get("assignment_status") != "assigned":
            return _error(
                "This request is not awaiting your response.",
                409
            )

        if str(record.get("status", "")).lower() not in allowed_statuses:
            return _error(
                "This request has already been processed.",
                409
            )

        deadline = as_utc(record.get("response_deadline"))

        if deadline is None:
            return _error(
                "Response deadline is missing or invalid.",
                409
            )

        if datetime.now(timezone.utc) >= deadline:
            return _error(
                "The response window has expired. "
                "Please wait for automatic reassignment.",
                409
            )

        # ==========================================
        # 2. CHECK STOCK BEFORE ACCEPTANCE
        # ==========================================

        if action == "accept":

            blood_group = str(
                record.get("blood_group", "")
            ).strip().upper()

            try:
                required_units = int(record.get("units", 0))
            except (TypeError, ValueError):
                return _error("Invalid requested units.", 400)

            if required_units <= 0:
                return _error("Invalid requested units.", 400)

            available_units = check_blood_inventory(
                bank_uid,
                blood_group,
                required_units
            )

            if available_units < required_units:
                return _error(
                    "Insufficient blood stock. "
                    "Please reject this request so another "
                    "Blood Bank can be selected.",
                    409
                )

        # ==========================================
        # 3. FIRESTORE TRANSACTION
        # ==========================================

        transaction = db.transaction()

        @firestore.transactional
        def save_response(transaction):

            current = request_ref.get(transaction=transaction)

            if not current.exists:
                raise ValueError("REQUEST_NOT_FOUND")

            current_data = current.to_dict() or {}

            current_uid = (
                current_data.get("assigned_blood_bank_uid")
                or current_data.get("blood_bank_uid")
            )

            if current_uid != bank_uid:
                raise ValueError("ASSIGNMENT_CHANGED")

            if current_data.get("assignment_status") != "assigned":
                raise ValueError("ALREADY_PROCESSED")

            current_status = str(
                current_data.get("status", "")
            ).lower()

            if current_status not in allowed_statuses:
                raise ValueError("ALREADY_PROCESSED")

            current_deadline = as_utc(
                current_data.get("response_deadline")
            )

            if current_deadline is None:
                raise ValueError("DEADLINE_MISSING")

            if datetime.now(timezone.utc) >= current_deadline:
                raise ValueError("RESPONSE_DEADLINE_EXPIRED")

            # ======================================
            # 4. LOAD CURRENT ASSIGNMENT
            # ======================================

            assignment_id = current_data.get(
                "current_assignment_id"
            )

            if not assignment_id:
                raise ValueError("ASSIGNMENT_NOT_FOUND")

            assignment_ref = (
                db.collection("blood_bank_assignments")
                .document(str(assignment_id))
            )

            assignment_doc = assignment_ref.get(
                transaction=transaction
            )

            if not assignment_doc.exists:
                raise ValueError("ASSIGNMENT_NOT_FOUND")

            assignment_data = assignment_doc.to_dict() or {}

            if (
                str(assignment_data.get("request_id")) != str(request_id)
                or str(assignment_data.get("blood_bank_uid")) != str(bank_uid)
            ):
                raise ValueError("ASSIGNMENT_CHANGED")

            if assignment_data.get("status") != "assigned":
                raise ValueError("ALREADY_PROCESSED")

            now = datetime.now(timezone.utc)

            # ======================================
            # 5. ACCEPT
            # ======================================

            if action == "accept":

                if (
                    current_data.get("donor_accepted")
                    or current_data.get("accepted_donor_uid")
                    or current_data.get("donor_search_status") == "active"
                ):
                    raise ValueError("ALREADY_PROCESSED")

                clinical_deadline = as_utc(
                    current_data.get("required_datetime")
                )

                if (
                    clinical_deadline is not None
                    and now >= clinical_deadline
                ):
                    raise ValueError("RESPONSE_DEADLINE_EXPIRED")

                # Stock is checked before acceptance.
                # Actual stock reservation is not implemented here.
                # The issue-blood transaction must verify stock again.

                request_updates = {
                    "status": "blood_bank_accepted",
                    "assignment_status": "accepted",
                    "blood_bank_response": "accepted",
                    "blood_bank_responded_at": now,
                    "response_deadline": None,
                    "updated_at": now
                }

                assignment_updates = {
                    "status": "accepted",
                    "responded_at": now
                }

            # ======================================
            # 6. REJECT
            # ======================================

            else:

                rejected_uids = list(
                    current_data.get(
                        "rejected_blood_bank_uids"
                    ) or []
                )

                if bank_uid not in rejected_uids:
                    rejected_uids.append(bank_uid)

                tried_uids = list(
                    current_data.get(
                        "tried_blood_bank_uids"
                    ) or []
                )

                if bank_uid not in tried_uids:
                    tried_uids.append(bank_uid)

                request_updates = {
                    "status": "pending",
                    "assignment_status": "searching",
                    "routing_stage": "blood_bank",
                    "blood_bank_response": "rejected",
                    "rejected_blood_bank_uids": rejected_uids,
                    "tried_blood_bank_uids": tried_uids,
                    "assigned_blood_bank_uid": None,
                    "blood_bank_uid": None,
                    "current_assignment_id": None,
                    "assigned_blood_bank_name": None,
                    "assigned_blood_bank_distance_km": None,
                    "assigned_at": None,
                    "response_deadline": None,
                    "blood_bank_available": False,
                    "blood_bank_responded_at": now,
                    "updated_at": now
                }

                assignment_updates = {
                    "status": "rejected",
                    "responded_at": now
                }

            # ======================================
            # 7. ATOMIC UPDATES
            # ======================================

            transaction.update(
                request_ref,
                request_updates
            )

            transaction.update(
                assignment_ref,
                assignment_updates
            )

        save_response(transaction)

        # ==========================================
        # 8. ACCEPT RESPONSE
        # ==========================================

        if action == "accept":
            return jsonify({
                "success": True,
                "status": "blood_bank_accepted",
                "assignment_status": "accepted",
                "message": (
                    "Hospital request accepted successfully. "
                    "Proceed to blood issue after stock confirmation."
                )
            }), 200

        # ==========================================
        # 9. REJECT → NEXT BLOOD BANK
        # ==========================================

        try:
            result = dispatch_blood_request(request_id)
        except Exception:
            current_app.logger.exception(
                "Automatic reassignment failed for request %s",
                request_id
            )
            return jsonify({
                "success": True,
                "status": "reassignment_pending",
                "message": (
                    "Request rejected successfully, but automatic "
                    "reassignment failed. Retry is required."
                )
            }), 202

        dispatch_status = result.get("status")

        if dispatch_status == "assigned":

            selected_bank = result.get("blood_bank") or {}

            return jsonify({
                "success": True,
                "status": "reassigned",
                "assignment_status": "assigned",
                "next_blood_bank": selected_bank.get(
                    "blood_bank_name"
                ),
                "message": (
                    "Request rejected successfully. "
                    "Another suitable Blood Bank has been assigned."
                )
            }), 200

        if dispatch_status in {
            "donor_search_pending",
            "restart_pending",
            "active",
            "searching",
            "notified"
        }:
            return jsonify({
                "success": True,
                "status": dispatch_status,
                "message": (
                    "Request rejected. No other eligible Blood Bank "
                    "was assigned. Donor matching has started "
                    "or is pending."
                )
            }), 200

        return jsonify({
            "success": True,
            "status": "reassignment_pending",
            "message": (
                "Request rejected successfully. "
                "Automatic reassignment needs review."
            )
        }), 202

    # ==========================================
    # 10. VALIDATION ERRORS
    # ==========================================

    except ValueError as exc:

        error_code = str(exc)

        errors = {
            "REQUEST_NOT_FOUND": (
                "Blood request not found.", 404
            ),
            "ASSIGNMENT_CHANGED": (
                "This request has already been reassigned.", 409
            ),
            "ALREADY_PROCESSED": (
                "This request has already been processed.", 409
            ),
            "DEADLINE_MISSING": (
                "Response deadline is missing.", 409
            ),
            "RESPONSE_DEADLINE_EXPIRED": (
                "The response deadline has expired.", 409
            ),
            "ASSIGNMENT_NOT_FOUND": (
                "Current Blood Bank assignment record not found.", 409
            )
        }

        if error_code in errors:
            message, status_code = errors[error_code]
            return _error(message, status_code)

        current_app.logger.exception(
            "Invalid Blood Bank response"
        )

        return _error("Invalid blood request data.", 400)

    except Exception:

        current_app.logger.exception(
            "Unable to process Blood Bank response"
        )

        return _error(
            "Unable to process Blood Bank response.",
            500
        )



# =====================================================
# ISSUE BLOOD - WITH LOCAL RECEIPT UPLOAD
# =====================================================

ALLOWED_RECEIPT_EXTENSIONS = {
    ".pdf", ".jpg", ".jpeg", ".png"
}

MAX_RECEIPT_SIZE = 5 * 1024 * 1024  # 5 MB


def get_receipt_folder():
    folder = Path(
        current_app.instance_path
    ) / "private_receipts"

    folder.mkdir(parents=True, exist_ok=True)
    return folder


def validate_receipt(file):
    if not file or not file.filename:
        raise ValueError("Please upload a receipt.")

    extension = Path(
        secure_filename(file.filename)
    ).suffix.lower()

    if extension not in ALLOWED_RECEIPT_EXTENSIONS:
        raise ValueError(
            "Only PDF, JPG, JPEG and PNG receipts are allowed."
        )

    # Limit file size
    file.stream.seek(0, os.SEEK_END)
    size = file.stream.tell()
    file.stream.seek(0)

    if size == 0:
        raise ValueError("Receipt file is empty.")

    if size > MAX_RECEIPT_SIZE:
        raise ValueError("Receipt must be smaller than 5 MB.")

    # Verify file signature, not just extension
    header = file.stream.read(16)
    file.stream.seek(0)

    valid = (
        (extension == ".pdf" and header.startswith(b"%PDF-"))
        or
        (extension in {".jpg", ".jpeg"} and
         header.startswith(b"\xff\xd8\xff"))
        or
        (extension == ".png" and
         header.startswith(b"\x89PNG\r\n\x1a\n"))
    )

    if not valid:
        raise ValueError("Invalid receipt file content.")

    return extension


@blood_bank.route("/issue-stock", methods=["POST"])
@login_required
@role_required("blood_bank")
def issue_blood_form():

    request_id = request.form.get("request_id", "").strip()
    group = request.form.get("blood_group", "").strip().upper()

    try:
        units = int(request.form.get("units", "0"))
    except (TypeError, ValueError):
        flash("Enter a valid number of units.", "danger")
        return redirect(url_for("blood_bank.issue_blood"))

    valid_groups = {
        "A+", "A-", "B+", "B-",
        "AB+", "AB-", "O+", "O-"
    }

    if not request_id or group not in valid_groups or units <= 0:
        flash(
            "Check the request, blood group and units.",
            "danger"
        )
        return redirect(url_for("blood_bank.issue_blood"))

    receipt = request.files.get("upload_file")

    try:
        extension = validate_receipt(receipt)
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("blood_bank.issue_blood"))

    bank_uid = _bank_uid()

    request_ref = db.collection(
        "blood_requests"
    ).document(request_id)

    matches = list(
        db.collection("blood_inventory")
        .where(
            filter=FieldFilter(
                "blood_bank_uid", "==", bank_uid
            )
        )
        .where(
            filter=FieldFilter(
                "blood_group", "==", group
            )
        )
        .limit(1)
        .stream()
    )

    if not matches:
        flash(
            f"No {group} stock is available.",
            "warning"
        )
        return redirect(url_for("blood_bank.issue_blood"))

    inventory_ref = matches[0].reference

    notification_ref = db.collection(
        "hospital_notifications"
    ).document(f"{request_id}_blood_issued")

    # Save uploaded receipt locally first
    filename = f"{uuid.uuid4().hex}{extension}"
    receipt_path = get_receipt_folder() / filename

    try:
        receipt.save(str(receipt_path))
    except OSError:
        flash("Unable to save receipt.", "danger")
        return redirect(url_for("blood_bank.issue_blood"))

    transaction = db.transaction()

    @firestore.transactional
    def issue_transaction(txn):

        req_snapshot = request_ref.get(transaction=txn)
        stock_snapshot = inventory_ref.get(transaction=txn)

        if not req_snapshot.exists or not stock_snapshot.exists:
            raise ValueError("Record not found.")

        req = req_snapshot.to_dict() or {}
        stock = stock_snapshot.to_dict() or {}

        assigned_uid = (
            req.get("assigned_blood_bank_uid")
            or req.get("blood_bank_uid")
        )

        if assigned_uid != bank_uid:
            raise ValueError(
                "This request is not assigned to your Blood Bank."
            )

        if str(req.get("status", "")).lower() != "blood_bank_accepted":
            raise ValueError(
                "Accept the request before issuing blood."
            )

        if str(req.get("blood_group", "")).upper() != group:
            raise ValueError(
                "Blood group does not match the request."
            )

        requested_units = req.get("units")

        if (
            isinstance(requested_units, bool)
            or not isinstance(requested_units, int)
            or requested_units <= 0
        ):
            raise ValueError("Invalid requested units.")

        if units != requested_units:
            raise ValueError(
                f"This request requires exactly {requested_units} units."
            )

        available = int(stock.get("units", 0) or 0)

        if available < units:
            raise ValueError("Insufficient blood stock.")

        if req.get("donor_accepted") or req.get("accepted_donor_uid"):
            raise ValueError(
                "This request already has an accepted donor."
            )

        hospital_uid = (
            req.get("hospital_uid")
            or req.get("hospital_id")
        )

        if not hospital_uid:
            raise ValueError("Hospital reference missing.")

        # Update inventory
        txn.update(inventory_ref, {
            "units": available - units,
            "updated_at": india_time
        })

        # Update blood request with receipt reference
        txn.update(request_ref, {
            "status": "fulfilled",
            "blood_bank_response": "issued",
            "issued_blood_group": group,
            "issued_units": units,
            "issued_by_blood_bank_uid": bank_uid,
            "issued_at": india_time,
            "updated_at": india_time,

            "receipt_filename": filename,
            "receipt_storage": "local",
            "receipt_uploaded_at": india_time
        })

        txn.set(notification_ref, {
            "hospital_uid": hospital_uid,
            "request_id": request_id,
            "type": "blood_issued",
            "title": "Blood issued by blood bank",
            "message": (
                f"{units} unit(s) of {group} issued "
                "by the assigned blood bank."
            ),
            "blood_bank_uid": bank_uid,
            "is_read": False,
            "created_at": india_time
        })

    try:
        issue_transaction(transaction)

        flash(
            "Blood issued successfully. Receipt saved.",
            "success"
        )

    except ValueError as exc:

        receipt_path.unlink(missing_ok=True)
        flash(str(exc), "warning")

    except Exception as exc:

        receipt_path.unlink(missing_ok=True)
        current_app.logger.exception("ISSUE BLOOD ERROR")

        flash(
            "Unable to issue blood. Please try again.",
            "danger"
        )

    return redirect(url_for("blood_bank.issue_blood"))




# =====================================================
# VIEW BLOOD ISSUE RECEIPT
# =====================================================

@blood_bank.route(
    "/issue-receipt/<request_id>",
    methods=["GET"]
)
@login_required
def view_issue_receipt(request_id):

    snapshot = db.collection(
        "blood_requests"
    ).document(request_id).get()

    if not snapshot.exists:
        abort(404)

    data = snapshot.to_dict() or {}

    # Replace these session keys if your login
    # system uses different names.
    current_uid = session.get("uid")
    current_role = session.get("role")

    if not current_uid or current_role not in {
        "hospital", "blood_bank"
    }:
        abort(403)

    hospital_uid = (
        data.get("hospital_uid")
        or data.get("hospital_id")
    )

    bank_uid = (
        data.get("issued_by_blood_bank_uid")
        or data.get("assigned_blood_bank_uid")
        or data.get("blood_bank_uid")
    )

    if current_role == "hospital":
        if current_uid != hospital_uid:
            abort(403)

    elif current_role == "blood_bank":
        if current_uid != bank_uid:
            abort(403)

    if str(data.get("status", "")).lower() != "fulfilled":
        abort(404)

    filename = data.get("receipt_filename")

    if not filename:
        abort(404)

    # Only permit generated UUID filenames
    import re

    if not re.fullmatch(
        r"[a-f0-9]{32}\.(pdf|jpg|jpeg|png)",
        filename
    ):
        abort(404)

    receipt_path = get_receipt_folder() / filename

    if not receipt_path.is_file():
        abort(404)

    response = send_file(
        receipt_path,
        as_attachment=False
    )
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"

    return response

def _get_blood_bank_notifications():
    uid = _bank_uid()

    if not uid:
        return []

    docs = (
        db.collection("notifications")
        .where(
            filter=FieldFilter(
                "recipient_uid",
                "==",
                uid
            )
        )
        .stream()
    )

    notifications = []

    for doc in docs:
        data = doc.to_dict() or {}

        created_at = data.get("created_at")

        if isinstance(created_at, datetime):
            created_at = created_at.isoformat()
        elif created_at is not None:
            created_at = str(created_at)

        notifications.append({
            "id": doc.id,
            "title": data.get("title", "Notification"),
            "message": data.get("message", ""),
            "type": data.get("type", "info"),
            "request_id": data.get("request_id"),
            "is_read": data.get("is_read", False),
            "created_at": created_at
        })

    notifications.sort(
        key=lambda item: item["created_at"] or "",
        reverse=True
    )

    return notifications


@blood_bank.route(
    "/api/notifications",
    methods=["GET"]
)
@login_required
@role_required("blood_bank")
def api_notifications():

    try:
        notifications = _get_blood_bank_notifications()

        return jsonify({
            "success": True,
            "notifications": notifications,
            "unread_count": sum(
                not item["is_read"]
                for item in notifications
            )
        })

    except Exception:
        current_app.logger.exception(
            "Failed to load Blood Bank notifications"
        )

        return jsonify({
            "success": False,
            "message": "Unable to load notifications."
        }), 500


@blood_bank.route(
    "/notifications/<notification_id>/read",
    methods=["POST"]
)
@login_required
@role_required("blood_bank")
def mark_notification_read_form(notification_id):
    uid = _bank_uid()

    ref = db.collection("notifications").document(notification_id)
    snapshot = ref.get()

    if not snapshot.exists:
        flash("Notification not found.", "warning")
        return redirect(url_for("blood_bank.dashboard"))

    data = snapshot.to_dict() or {}

    if not uid or data.get("recipient_uid") != uid:
        abort(403)

    ref.update({
        "is_read": True,
        "read_at": datetime.now(timezone.utc)
    })

    flash("Notification marked as read.", "success")
    return redirect(url_for("blood_bank.dashboard"))

# Assumes db, blood_bank, donor, login_required and role_required
# are already imported/defined in your project.


def serialize_camp(doc):
    data = doc.to_dict() or {}

    created_at = data.get("created_at")
    if created_at and hasattr(created_at, "isoformat"):
        created_at = created_at.isoformat()

    return {
        "id": doc.id,
        "camp_name": data.get("camp_name", ""),
        "location": data.get("location", ""),
        "camp_date": data.get("camp_date", ""),
        "start_time": data.get("start_time", ""),
        "end_time": data.get("end_time", ""),
        "max_donors": data.get("max_donors", 0),
        "description": data.get("description", ""),
        "status": data.get("status", "upcoming"),
        "blood_bank_uid": data.get("blood_bank_uid", ""),
        "created_at": created_at
    }


# --------------------------------------------------
# BLOOD BANK: CREATE CAMP
# POST /blood-bank/camps
# --------------------------------------------------
@blood_bank.route("/organise-camp")
@login_required
@role_required("blood_bank")
def organise_camp_page():
    return render_template("Dashboard/Blood_bank/Organise_Camp.html")




@blood_bank.route("/camps", methods=["POST"])
@login_required
@role_required("blood_bank")
def create_camp():
    try:
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify(
                success=False,
                message="Invalid request data."
            ), 400

        camp_name = str(data.get("camp_name") or "").strip()
        location = str(data.get("location") or "").strip()
        camp_date = str(data.get("camp_date") or "").strip()
        start_time = str(data.get("start_time") or "").strip()
        end_time = str(data.get("end_time") or "").strip()
        description = str(data.get("description") or "").strip()

        if not all([
            camp_name, location, camp_date,
            start_time, end_time
        ]):
            return jsonify(
                success=False,
                message="Please fill all required fields."
            ), 400

        if (
            len(camp_name) > 120 or
            len(location) > 250 or
            len(description) > 1000
        ):
            return jsonify(
                success=False,
                message="One or more fields exceed the allowed length."
            ), 400

        try:
            latitude = float(data.get("latitude"))
            longitude = float(data.get("longitude"))
        except (TypeError, ValueError):
            return jsonify(
                success=False,
                message="Please select the camp location."
            ), 400

        if not (
            math.isfinite(latitude)
            and math.isfinite(longitude)
            and -90 <= latitude <= 90
            and -180 <= longitude <= 180
        ):
            return jsonify(
                success=False,
                message="Invalid camp location."
            ), 400

        try:
            max_donors = int(data.get("max_donors"))
        except (TypeError, ValueError):
            return jsonify(
                success=False,
                message="Invalid donor capacity."
            ), 400

        if not 1 <= max_donors <= 10000:
            return jsonify(
                success=False,
                message="Maximum donors must be between 1 and 10000."
            ), 400

        try:
            camp_day = datetime.strptime(
                camp_date, "%Y-%m-%d"
            ).date()

            start = datetime.strptime(
                start_time, "%H:%M"
            ).time()

            end = datetime.strptime(
                end_time, "%H:%M"
            ).time()
        except ValueError:
            return jsonify(
                success=False,
                message="Invalid camp date or time."
            ), 400

        india_now = datetime.now(
            ZoneInfo("Asia/Kolkata")
        )

        if camp_day < india_now.date():
            return jsonify(
                success=False,
                message="Camp date cannot be in the past."
            ), 400

        if end <= start:
            return jsonify(
                success=False,
                message="End time must be after start time."
            ), 400

        if (
            camp_day == india_now.date()
            and end <= india_now.time().replace(tzinfo=None)
        ):
            return jsonify(
                success=False,
                message="Camp end time has already passed."
            ), 400

        blood_bank_uid = session.get("uid")

        if not blood_bank_uid:
            return jsonify(
                success=False,
                message="Please log in again."
            ), 401

        coordinates = f"{latitude},{longitude}"

        maps_url = (
            "https://www.google.com/maps/search/?api=1&query="
            + quote(coordinates, safe="")
        )

        directions_url = (
            "https://www.google.com/maps/dir/?api=1&destination="
            + quote(coordinates, safe="")
        )

        camp_ref = db.collection("blood_camps").document()

        camp_data = {
            "camp_name": camp_name,
            "location": location,

            # Internal location data
            "latitude": latitude,
            "longitude": longitude,

            # Links for donors
            "maps_url": maps_url,
            "directions_url": directions_url,

            "camp_date": camp_date,
            "start_time": start_time,
            "end_time": end_time,
            "max_donors": max_donors,
            "registered_donors": 0,
            "description": description,

            "blood_bank_uid": blood_bank_uid,
            "status": "upcoming",
            "visible_to_donors": True,

            "created_at": india_now
        }

        camp_ref.set(camp_data)

        return jsonify(
            success=True,
            message="Camp created and made available to donors.",
            camp_id=camp_ref.id,
            maps_url=maps_url,
            directions_url=directions_url
        ), 201

    except Exception:
        current_app.logger.exception(
            "Error creating blood donation camp"
        )

        return jsonify(
            success=False,
            message="Unable to create camp."
        ), 500

# --------------------------------------------------
# BLOOD BANK: VIEW OWN CAMPS
# GET /blood-bank/camps
# --------------------------------------------------

@blood_bank.route("/camps", methods=["GET"])
@login_required
@role_required("blood_bank")
def get_blood_bank_camps():
    try:
        bank_uid = session.get("uid")

        # Automatically mark expired camps as completed
        sync_expired_camps()

        docs = (
            db.collection("blood_camps")
            .where(
                filter=FieldFilter(
                    "blood_bank_uid",
                    "==",
                    bank_uid
                )
            )
            .stream()
        )

        camps = [serialize_camp(doc) for doc in docs]

        for camp in camps:
            registrations = (
                db.collection("camp_registrations")
                .where(
                    filter=FieldFilter(
                        "camp_id",
                        "==",
                        camp["id"]
                    )
                )
                .where(
                    filter=FieldFilter(
                        "status",
                        "==",
                        "registered"
                    )
                )
                .stream()
            )

            camp["registered_donors"] = sum(1 for _ in registrations)

        # Latest camp date first
        camps.sort(
            key=lambda camp: camp.get("camp_date", ""),
            reverse=True
        )

        return jsonify(success=True, camps=camps), 200

    except Exception as e:
        print("GET BLOOD BANK CAMPS ERROR:", e)
        return jsonify(
            success=False,
            message="Unable to load camps."
        ), 500



@blood_bank.route("/camp-history")
@login_required
@role_required("blood_bank")
def camp_history():
    if not session.get("logged_in") or session.get("role") != "blood_bank":
        return redirect(url_for("auth.login"))

    sync_expired_camps()

    uid = session.get("uid")

    # Get date filters from URL
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()

    # Validate dates
    try:
        if start_date:
            datetime.strptime(start_date, "%Y-%m-%d")

        if end_date:
            datetime.strptime(end_date, "%Y-%m-%d")

        if start_date and end_date and start_date > end_date:
            flash("Start date cannot be after end date.", "warning")
            return redirect(url_for("blood_bank.camp_history"))

    except ValueError:
        flash("Invalid date format.", "danger")
        return redirect(url_for("blood_bank.camp_history"))

    camp_docs = (
        db.collection("blood_camps")
        .where(
            filter=FieldFilter(
                "blood_bank_uid",
                "==",
                uid
            )
        )
        .stream()
    )

    camps = []

    for doc in camp_docs:
        data = doc.to_dict() or {}
        status = data.get("status", "upcoming")

        # Only completed and cancelled camps
        if status not in ["completed", "cancelled"]:
            continue

        camp_date = data.get("camp_date", "")

        # Apply date-wise filter
        if start_date and camp_date < start_date:
            continue

        if end_date and camp_date > end_date:
            continue

        registrations = (
            db.collection("camp_registrations")
            .where(
                filter=FieldFilter(
                    "camp_id",
                    "==",
                    doc.id
                )
            )
            .where(
                filter=FieldFilter(
                    "status",
                    "==",
                    "registered"
                )
            )
            .stream()
        )

        registered_count = sum(1 for _ in registrations)

        camps.append({
            "id": doc.id,
            "camp_name": data.get("camp_name", ""),
            "location": data.get("location", ""),
            "camp_date": camp_date,
            "start_time": data.get("start_time", ""),
            "end_time": data.get("end_time", ""),
            "description": data.get("description", ""),
            "registered_donors": registered_count,
            "status": status
        })

    camps.sort(
        key=lambda camp: camp.get("camp_date", ""),
        reverse=True
    )

    return render_template(
        "Dashboard/Blood_bank/Camp_History.html",
        camps=camps
    )

# ------------- Expire camp ---------------------

def sync_expired_camps():
    # India Standard Time (UTC +5:30)
    india_tz = timezone(timedelta(hours=5, minutes=30))
    now = datetime.now(india_tz)

    camps = db.collection("blood_camps").stream()

    for camp_doc in camps:
        camp = camp_doc.to_dict() or {}

        if camp.get("status") not in ["upcoming", "active", "published"]:
            continue

        camp_date = camp.get("camp_date")
        end_time = camp.get("end_time")

        if not camp_date or not end_time:
            continue

        try:
            end_datetime = datetime.strptime(
                f"{camp_date} {end_time}",
                "%Y-%m-%d %H:%M"
            ).replace(tzinfo=india_tz)

            if now >= end_datetime:
                db.collection("blood_camps").document(
                    camp_doc.id
                ).update({
                    "status": "completed",
                    "completed_at": now
                })

                print("Camp completed:", camp.get("camp_name"))

        except ValueError as e:
            print("Invalid camp date/time:", camp_doc.id, e)


# --------------------------------------------------
# BLOOD BANK: CANCEL OWN CAMP
# POST /blood-bank/camps/<camp_id>/cancel
# --------------------------------------------------


@blood_bank.route("/camps/<camp_id>/cancel", methods=["POST"])
@login_required
@role_required("blood_bank")
def cancel_camp(camp_id):
    try:
        camp_ref = db.collection("blood_camps").document(camp_id)
        camp_doc = camp_ref.get()

        if not camp_doc.exists:
            return jsonify(success=False, message="Camp not found."), 404

        camp_data = camp_doc.to_dict() or {}

        if camp_data.get("blood_bank_uid") != session.get("uid"):
            return jsonify(success=False, message="You cannot cancel this camp."), 403

        if camp_data.get("status") == "completed":
            return jsonify(success=False, message="Completed camps cannot be cancelled."), 400

        camp_ref.update({"status": "cancelled"})

        return jsonify(success=True, message="Camp cancelled successfully."), 200

    except Exception:
        return jsonify(success=False, message="Unable to cancel camp."), 500

# --------------------------------------------------
# BLOOD BANK: VIEW CAMP REGISTRATIONS
# GET /blood-bank/camps/<camp_id>/registrations
# --------------------------------------------------


from flask import jsonify, session, current_app


@blood_bank.route(
    "/camps/<camp_id>/registrations",
    methods=["GET"]
)
@login_required
@role_required("blood_bank")
def get_camp_registrations(camp_id):
    try:
        blood_bank_uid = session.get("uid")

        if not blood_bank_uid:
            return jsonify(
                success=False,
                message="Please log in again."
            ), 401

        # Verify camp ownership
        camp_doc = (
            db.collection("blood_camps")
            .document(camp_id)
            .get()
        )

        if not camp_doc.exists:
            return jsonify(
                success=False,
                message="Camp not found."
            ), 404

        camp = camp_doc.to_dict() or {}

        if camp.get("blood_bank_uid") != blood_bank_uid:
            return jsonify(
                success=False,
                message="You are not authorized to view these donors."
            ), 403

        # Fetch registrations for this camp
        registration_docs = (
            db.collection("camp_registrations")
            .where("camp_id", "==", camp_id)
            .stream()
        )

        registrations = []

        for doc in registration_docs:
            registration = doc.to_dict() or {}

            donor_name = str(
                registration.get("donor_name") or ""
            ).strip()

            donor_phone = str(
                registration.get("donor_phone") or ""
            ).strip()

            donor_uid = registration.get("donor_uid", "")

            # Fallback for older registrations
            if (not donor_name or not donor_phone) and donor_uid:
                donor_doc = (
                    db.collection("users")
                    .document(donor_uid)
                    .get()
                )

                if donor_doc.exists:
                    donor_data = donor_doc.to_dict() or {}

                    if not donor_name:
                        donor_name = str(
                            donor_data.get("full_name") or
                            donor_data.get("name") or ""
                        ).strip()

                    if not donor_phone:
                        donor_phone = str(
                            donor_data.get("phone") or
                            donor_data.get("phone_number") or ""
                        ).strip()

            registrations.append({
                "donor_uid": donor_uid,
                "donor_name": donor_name or "Unknown Donor",
                "donor_phone": donor_phone or "Not Available",
                "status": registration.get(
                    "status", "registered"
                )
            })

        registrations.sort(
            key=lambda r: r["donor_name"].lower()
        )

        return jsonify(
            success=True,
            camp_id=camp_id,
            camp_name=camp.get("camp_name", ""),
            total=len(registrations),
            registrations=registrations
        ), 200

    except Exception:
        current_app.logger.exception(
            "Error loading camp registrations"
        )

        return jsonify(
            success=False,
            message="Unable to load registered donors."
        ), 500



# ==========================================
# EMAIL OTP
# ==========================================

@blood_bank.route("/send-email-otp", methods=["POST"])
def send_email_otp():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()

    if not email or "@" not in email or "." not in email:
        return jsonify({
            "success": False,
            "message": "Please enter a valid email address."
        }), 400

    otp = str(secrets.randbelow(900000) + 100000)

    session["email_otp"] = otp
    session["email_for_otp"] = email
    session["email_otp_time"] = time.time()

    # Development only: OTP terminal mein dikhega.
    # This does NOT send an actual email.
    print(f"[DEV EMAIL OTP] {email}:\n  OTP :  {otp}")

    return jsonify({
        "success": True,
        "message": "OTP generated. Email delivery must be configured separately."
    }), 200


@blood_bank.route("/verify-email-otp", methods=["POST"])
def verify_email_otp():
    data = request.get_json(silent=True) or {}

    email = str(data.get("email", "")).strip().lower()
    entered_otp = str(data.get("otp", "")).strip()

    saved_otp = session.get("email_otp")
    saved_email = session.get("email_for_otp")
    otp_time = session.get("email_otp_time")

    if not saved_otp or not saved_email or not otp_time:
        return jsonify({
            "success": False,
            "message": "Please request a new email OTP."
        }), 400

    if time.time() - otp_time > 300:
        session.pop("email_otp", None)
        session.pop("email_for_otp", None)
        session.pop("email_otp_time", None)

        return jsonify({
            "success": False,
            "message": "OTP expired. Please request a new one."
        }), 400

    if email != saved_email or entered_otp != saved_otp:
        return jsonify({
            "success": False,
            "message": "Invalid email or OTP."
        }), 400

    session["email_verified"] = True
    session["verified_email"] = email

    session.pop("email_otp", None)
    session.pop("email_for_otp", None)
    session.pop("email_otp_time", None)

    return jsonify({
        "success": True,
        "message": "Email verified successfully."
    }), 200


# ==========================================
# PHONE OTP
# ==========================================

@blood_bank.route("/send-phone-otp", methods=["POST"])
def send_phone_otp():
    data = request.get_json(silent=True) or {}
    phone = str(data.get("phone", "")).strip()

    # Indian mobile number validation
    if (
        len(phone) != 10
        or not phone.isdigit()
        or phone[0] not in "6789"
    ):
        return jsonify({
            "success": False,
            "message": "Enter a valid 10-digit Indian mobile number."
        }), 400

    otp = str(secrets.randbelow(900000) + 100000)

    session["phone_otp"] = otp
    session["phone_otp_phone"] = phone
    session["phone_otp_time"] = time.time()

    # Development only: OTP terminal mein dikhega.
    # This does NOT send an actual SMS.
    print(f"[DEV PHONE OTP] {phone}: {otp}")

    return jsonify({
        "success": True,
        "message": "OTP generated. SMS delivery must be configured separately."
    }), 200


@blood_bank.route("/verify-phone-otp", methods=["POST"])
def verify_phone_otp():
    data = request.get_json(silent=True) or {}

    phone = str(data.get("phone", "")).strip()
    entered_otp = str(data.get("otp", "")).strip()

    saved_otp = session.get("phone_otp")
    saved_phone = session.get("phone_otp_phone")
    otp_time = session.get("phone_otp_time")

    if not saved_otp or not saved_phone or not otp_time:
        return jsonify({
            "success": False,
            "message": "Please request a new phone OTP."
        }), 400

    if time.time() - otp_time > 300:
        session.pop("phone_otp", None)
        session.pop("phone_otp_phone", None)
        session.pop("phone_otp_time", None)

        return jsonify({
            "success": False,
            "message": "OTP expired. Please request a new one."
        }), 400

    if phone != saved_phone or entered_otp != saved_otp:
        return jsonify({
            "success": False,
            "message": "Invalid phone number or OTP."
        }), 400

    session["phone_verified"] = True
    session["verified_phone"] = phone

    session.pop("phone_otp", None)
    session.pop("phone_otp_phone", None)
    session.pop("phone_otp_time", None)

    return jsonify({
        "success": True,
        "message": "Phone number verified successfully."
    }), 200
