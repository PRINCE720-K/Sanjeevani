import math
import smtplib
import datetime
import email
import random
import time
from datetime import datetime, timezone
from firebase_admin import firestore
from flask import Blueprint, flash, render_template, request, jsonify, session, redirect, url_for, send_file
from app.ai_ml.donor_replacement import start_donor_replacement
from app.extensions import db
from app.donor import donor
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import uuid
import pytz
import re
from zoneinfo import ZoneInfo
from firebase_admin import auth as firebase_auth
from flask import current_app
from app.utils.auth import login_required, role_required
india_tz = pytz.timezone("Asia/Kolkata")
india_time = datetime.now(india_tz)
from google.cloud.firestore_v1.base_query import FieldFilter
from app.utils.medical_eligibility import (
    CHECKLIST_KEYS,
    evaluate_declaration
)

from flask import (
    session, redirect, url_for, render_template
)

from app.extensions import db
from app.ai_ml.blood_bank_recommender import calculate_distance

from app.utils.medical_eligibility import (
    check_donor_eligibility,
    evaluate_declaration
)


# ---------------- Donor Dashboard ----------------


from datetime import datetime, date, timezone
import logging

from flask import (
    session,
    redirect,
    url_for,
    flash,
    render_template
)

from google.cloud.firestore_v1.base_query import FieldFilter

from app.extensions import db


logger = logging.getLogger(__name__)


# ==========================================
# HELPERS
# ==========================================

def _dashboard_datetime(value):
    """Convert Firestore datetime or ISO string to UTC."""

    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)

        return value.astimezone(timezone.utc)

    if isinstance(value, date):
        return datetime(
            value.year,
            value.month,
            value.day,
            tzinfo=timezone.utc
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

            return parsed.astimezone(timezone.utc)

        except ValueError:
            pass

    return datetime.min.replace(
        tzinfo=timezone.utc
    )


def _dashboard_camp_date(value):
    """Normalize camp dates for chronological sorting."""

    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

    if isinstance(value, str):
        try:
            return date.fromisoformat(
                value[:10]
            )
        except ValueError:
            pass

    return date.max


# ==========================================
# DONOR DASHBOARD
# ==========================================

@donor.route("/dashboard")
def donor_dashboard():

    # ==========================================
    # 1. AUTHENTICATION
    # ==========================================

    if not session.get("logged_in"):
        return redirect(url_for("auth.login"))

    if session.get("role") != "donor":
        flash("Unauthorized access.", "danger")
        return redirect(url_for("auth.login"))

    uid = session.get("uid")

    if not uid:
        session.clear()
        return redirect(url_for("auth.login"))

    try:

        now = datetime.now(timezone.utc)

        # ==========================================
        # 2. DONOR PROFILE
        # ==========================================

        donor_doc = (
            db.collection("users")
            .document(uid)
            .get()
        )

        if not donor_doc.exists:
            flash(
                "Donor profile not found.",
                "danger"
            )
            return redirect(
                url_for("auth.login")
            )

        donor_data = donor_doc.to_dict() or {}

        if donor_data.get("role") != "donor":
            flash(
                "Unauthorized donor profile.",
                "danger"
            )
            return redirect(
                url_for("auth.login")
            )

        name = donor_data.get(
            "full_name",
            session.get("name", "Donor")
        )

        blood_group = donor_data.get(
            "blood_group",
            "Not Set"
        )

        donor_status = donor_data.get(
            "availability_status",
            "Available"
        )

        # ==========================================
        # 3. COMPLETED BLOOD DONATIONS
        # ==========================================
        #
        # Only completed records are fetched.
        # All completed records are retained
        # for accurate totals and deduplication.
        # ==========================================

        completed_records = {}

        donations_query = (
            db.collection("donations")
            .where(
                filter=FieldFilter(
                    "donor_uid", "==", uid
                )
            )
            .where(
                filter=FieldFilter(
                    "status", "==", "completed"
                )
            )
        )

        for doc in donations_query.stream():

            data = doc.to_dict() or {}

            record_id = str(
                data.get("request_id")
                or data.get("appointment_id")
                or doc.id
            )

            completed_records[record_id] = data

        # ==========================================
        # 4. COMPLETED APPOINTMENTS
        # ==========================================
        #
        # Include completed appointments only
        # when donation record is not present.
        # ==========================================

        appointments_query = (
            db.collection("appointments")
            .where(
                filter=FieldFilter(
                    "donor_uid", "==", uid
                )
            )
            .where(
                filter=FieldFilter(
                    "status", "==", "completed"
                )
            )
        )

        for doc in appointments_query.stream():

            data = doc.to_dict() or {}

            record_id = str(
                data.get("request_id")
                or doc.id
            )

            if record_id not in completed_records:
                completed_records[record_id] = data

        donation_history = list(
            completed_records.values()
        )

        donation_history.sort(
            key=lambda item: _dashboard_datetime(
                item.get("completed_at")
                or item.get("date")
                or item.get("appointment_date")
            ),
            reverse=True
        )

        total_donations = len(
            donation_history
        )

        # Preserve existing dashboard metric.
        lives_saved = total_donations

        # ==========================================
        # 5. ACTIVE DONOR INVITATIONS
        # ==========================================
        #
        # Only invitations belonging to this
        # donor with pending/active status.
        # ==========================================

        blood_requests = []

        invitation_docs = (
            db.collection("donor_notifications")
            .where(
                filter=FieldFilter(
                    "donor_uid", "==", uid
                )
            )
            .where(
                filter=FieldFilter(
                    "status",
                    "in",
                    ["pending", "active"]
                )
            )
            .stream()
        )

        seen_request_ids = set()

        # Avoid fetching the same request repeatedly
        # when multiple invitation records exist.
        request_cache = {}

        for invitation_doc in invitation_docs:

            invitation = (
                invitation_doc.to_dict() or {}
            )

            request_id = invitation.get(
                "request_id"
            )

            if not request_id:
                continue

            request_id = str(request_id)

            if request_id in seen_request_ids:
                continue

            invitation_status = str(
                invitation.get("status") or ""
            ).strip().lower()

            if invitation_status not in {
                "pending",
                "active"
            }:
                continue

            # --------------------------------------
            # FETCH BLOOD REQUEST
            # --------------------------------------

            if request_id not in request_cache:

                request_doc = (
                    db.collection("blood_requests")
                    .document(request_id)
                    .get()
                )

                request_cache[request_id] = (
                    request_doc.to_dict() or {}
                ) if request_doc.exists else None

            cached_request = request_cache[
                request_id
            ]

            if cached_request is None:
                continue

            request_data = dict(
                cached_request
            )

            # --------------------------------------
            # ONLY PENDING REQUESTS
            # --------------------------------------

            request_status = str(
                request_data.get("status") or ""
            ).strip().lower()

            if request_status != "pending":
                continue

            # --------------------------------------
            # DONOR SEARCH MUST BE ACTIVE
            # --------------------------------------

            search_status = str(
                request_data.get(
                    "donor_search_status"
                ) or ""
            ).strip().lower()

            if search_status != "active":
                continue

            # --------------------------------------
            # HIDE ASSIGNED REQUESTS
            # --------------------------------------

            if (
                request_data.get("donor_accepted")
                or request_data.get(
                    "accepted_donor_uid"
                )
                or request_data.get(
                    "appointment_id"
                )
                or request_data.get(
                    "assigned_blood_bank_uid"
                )
                or request_data.get(
                    "blood_bank_uid"
                )
            ):
                continue

            # --------------------------------------
            # REQUEST DEADLINE
            # --------------------------------------

            deadline = request_data.get(
                "required_datetime"
            )

            if not isinstance(
                deadline,
                datetime
            ):
                continue

            if deadline.tzinfo is None:
                deadline = deadline.replace(
                    tzinfo=timezone.utc
                )

            if deadline <= now:
                continue

            # --------------------------------------
            # ZONE VALIDATION
            # --------------------------------------

            try:

                invitation_zone = int(
                    invitation.get("zone") or 0
                )

                current_zone = int(
                    request_data.get(
                        "current_donor_zone"
                    ) or 0
                )

            except (TypeError, ValueError):
                continue

            if not (
                1 <= invitation_zone <= 3
            ):
                continue

            if invitation_zone > current_zone:
                continue

            # --------------------------------------
            # ADD VALID INVITATION
            # --------------------------------------

            request_data["id"] = request_id

            request_data["request_id"] = (
                request_id
            )

            request_data["invitation_zone"] = (
                invitation_zone
            )

            request_data["invitation_id"] = (
                invitation_doc.id
            )

            blood_requests.append(
                request_data
            )

            seen_request_ids.add(
                request_id
            )

        # ------------------------------------------
        # LATEST REQUESTS FIRST
        # ------------------------------------------

        blood_requests.sort(
            key=lambda item: _dashboard_datetime(
                item.get("created_at")
            ),
            reverse=True
        )

        # ==========================================
        # 6. UPCOMING BLOOD CAMP
        # ==========================================
        #
        # Filter statuses in Firestore.
        # Then select the nearest upcoming camp.
        # ==========================================

        upcoming_camp = None

        today = now.date()

        camp_docs = (
            db.collection("blood_camps")
            .where(
                filter=FieldFilter(
                    "status",
                    "in",
                    [
                        "upcoming",
                        "active",
                        "published"
                    ]
                )
            )
            .stream()
        )

        available_camps = []

        for doc in camp_docs:

            data = doc.to_dict() or {}

            camp_date = _dashboard_camp_date(
                data.get("camp_date")
                or data.get("date")
            )

            # Exclude past camps.
            if camp_date < today:
                continue

            data["id"] = doc.id

            available_camps.append(
                data
            )

        available_camps.sort(
            key=lambda item: _dashboard_camp_date(
                item.get("camp_date")
                or item.get("date")
            )
        )

        if available_camps:
            upcoming_camp = available_camps[0]

        # ==========================================
        # 7. DONOR NOTIFICATIONS
        # ==========================================
        #
        # Fetch only this donor's notifications.
        # Preserve support for donor_uid/user_uid.
        # ==========================================

        notifications_map = {}

        for field in (
            "donor_uid",
            "user_uid"
        ):

            notification_docs = (
                db.collection("notifications")
                .where(
                    filter=FieldFilter(
                        field, "==", uid
                    )
                )
                .order_by(
                    "created_at",
                    direction="DESCENDING"
                )
                .limit(5)
                .stream()
            )

            for doc in notification_docs:

                data = doc.to_dict() or {}

                data["id"] = doc.id

                notifications_map[
                    f"general_{doc.id}"
                ] = data

        # ==========================================
        # 8. BLOOD REQUEST NOTIFICATIONS
        # ==========================================
        #
        # Reuse validated invitations.
        # No extra Firestore request reads.
        # ==========================================

        for blood_request in blood_requests:

            request_id = blood_request[
                "request_id"
            ]

            notifications_map[
                f"invitation_{request_id}"
            ] = {
                "id": blood_request.get(
                    "invitation_id"
                ),
                "type": "warning",
                "message": (
                    "New blood donation request from "
                    f"{blood_request.get('hospital_name', 'Hospital')} "
                    "for blood group "
                    f"{blood_request.get('blood_group', 'Unknown')}."
                ),
                "created_at": (
                    blood_request.get(
                        "created_at"
                    )
                ),
                "request_id": request_id,
                "is_read": False
            }

        notifications = list(
            notifications_map.values()
        )

        notifications.sort(
            key=lambda item: _dashboard_datetime(
                item.get("created_at")
            ),
            reverse=True
        )

        # ==========================================
        # 9. DONOR ADDRESS
        # ==========================================

        address = (
            donor_data.get("address")
            or ", ".join(
                str(
                    donor_data.get(key, "")
                ).strip()
                for key in (
                    "area",
                    "city",
                    "district",
                    "state",
                    "pincode"
                )
                if donor_data.get(key)
            )
            or "Not Available"
        )

        # ==========================================
        # 10. RENDER DASHBOARD
        # ==========================================

        return render_template(
            "Dashboard/Donor/Donor_Dashboard.html",

            name=name,
            blood_group=blood_group,

            phone=donor_data.get(
                "phone",
                "Not Available"
            ),

            email=donor_data.get(
                "email",
                session.get("email", "")
            ),

            address=address,

            gender=donor_data.get(
                "gender",
                "Not Available"
            ),

            age=donor_data.get(
                "age",
                "Not Available"
            ),

            weight=donor_data.get(
                "weight",
                "Not Available"
            ),

            donor=donor_data,

            profile_photo=donor_data.get(
                "profile_photo"
            ),

            donor_status=donor_status,

            total_donations=total_donations,

            lives_saved=lives_saved,

            donation_history=(
                donation_history[:5]
            ),

            blood_requests=(
                blood_requests[:10]
            ),

            upcoming_camp=upcoming_camp,

            notifications=(
                notifications[:5]
            )
        )

    except Exception:
        logger.exception(
            "DONOR DASHBOARD ERROR"
        )

        flash(
            "Unable to load donor dashboard.",
            "danger"
        )

        return redirect(
            url_for("auth.login")
        )
   


# =========================================================
# DONOR MY PROFILE
# =========================================================

@donor.route("/profile")
def donor_profile():

    if not session.get("logged_in"):
        return redirect(url_for("auth.login"))

    if session.get("role") != "donor":
        return redirect(url_for("auth.login"))

    uid = session.get("uid")

    if not uid:
        session.clear()
        return redirect(url_for("auth.login"))

    try:
        print("STEP 1: Getting Firestore document")

        donor_ref = db.collection("users").document(uid)

        print("STEP 2: Fetching document")

        donor_doc = donor_ref.get()

        print("STEP 3: Document fetched")

        if not donor_doc.exists:
            return "Donor profile not found.", 404

        donor_data = donor_doc.to_dict() or {}

        print("STEP 4: Donor data loaded")
        print("DONOR DATA:", donor_data)

        return render_template(
            "Dashboard/Donor/My_Profile.html",
            donor=donor_data
        )

    except Exception as e:

        import traceback
        traceback.print_exc()

        return f"Profile Error: {str(e)}", 500


# =========================================================
# UPDATE DONOR PROFILE
# =========================================================

@donor.route("/profile/update", methods=["POST"])
def update_donor_profile():

    # 1. LOGIN CHECK
    if not session.get("logged_in"):
        return jsonify({
            "success": False,
            "message": "Please login first."
        }), 401

    # 2. ROLE CHECK
    if session.get("role") != "donor":
        return jsonify({
            "success": False,
            "message": "Unauthorized access."
        }), 403

    # 3. GET UID
    uid = session.get("uid")

    if not uid:
        return jsonify({
            "success": False,
            "message": "User session expired."
        }), 401

    # 4. GET JSON
    data = request.get_json(silent=True)

    if not isinstance(data, dict) or not data:
        return jsonify({
            "success": False,
            "message": "Invalid request data."
        }), 400

    try:

        # 5. FIRESTORE DONOR DOCUMENT
        donor_ref = db.collection("users").document(uid)
        donor_doc = donor_ref.get()

        if not donor_doc.exists:
            return jsonify({
                "success": False,
                "message": "Donor profile not found."
            }), 404

        current_data = donor_doc.to_dict() or {}

        # 6. ALLOWED FIELDS
        # Only normal donor profile fields are allowed.
        allowed_fields = {
            "full_name",
            "phone",
            "weight",
            "address",
            "area",
            "city",
            "district",
            "state",
            "pincode"
        }

        if set(data.keys()) - allowed_fields:
            return jsonify({
                "success": False,
                "message": "Some fields cannot be edited."
            }), 400

        update_data = {}

        # 7. FULL NAME
        if "full_name" in data:

            full_name = data["full_name"]

            if not isinstance(full_name, str):
                return jsonify({
                    "success": False,
                    "message": "Invalid name."
                }), 400

            full_name = full_name.strip()

            if not full_name or len(full_name) > 100:
                return jsonify({
                    "success": False,
                    "message": "Name must be 1-100 characters."
                }), 400

            update_data["full_name"] = full_name

        # 8. PHONE NUMBER
        if "phone" in data:

            phone = data["phone"]

            if not isinstance(phone, str):
                return jsonify({
                    "success": False,
                    "message": "Invalid phone number."
                }), 400

            phone = phone.strip()

            if not phone.isdigit() or len(phone) != 10:
                return jsonify({
                    "success": False,
                    "message": "Enter a valid 10-digit phone number."
                }), 400

            # If phone changes, require OTP verification.
            if phone != str(current_data.get("phone", "")):

                if session.get("verified_phone") != phone:
                    return jsonify({
                        "success": False,
                        "message": "Verify your new phone number using OTP first."
                    }), 403

                update_data["phone_verified"] = True

            # Check duplicate phone
            phone_query = (
                db.collection("users")
                .where(
                    filter=FieldFilter(
                        "phone",
                        "==",
                        phone
                    )
                )
                .stream()
            )

            for doc in phone_query:
                if doc.id != uid:
                    return jsonify({
                        "success": False,
                        "message": "Phone number already registered."
                    }), 409

            update_data["phone"] = phone

        # 9. WEIGHT
        if "weight" in data:

            try:
                weight = float(data["weight"])
            except (ValueError, TypeError):
                return jsonify({
                    "success": False,
                    "message": "Invalid weight."
                }), 400

            if not 1 <= weight <= 500:
                return jsonify({
                    "success": False,
                    "message": "Weight must be between 1 and 500 kg."
                }), 400

            update_data["weight"] = weight

        # 10. ADDRESS FIELDS
        for field in ("area", "city", "district", "state"):

            if field in data:

                value = data[field]

                if not isinstance(value, str):
                    return jsonify({
                        "success": False,
                        "message": f"Invalid {field}."
                    }), 400

                value = value.strip()

                if not value or len(value) > 100:
                    return jsonify({
                        "success": False,
                        "message": f"Enter a valid {field}."
                    }), 400

                update_data[field] = value

        # 11. PIN CODE
        if "pincode" in data:

            pincode = data["pincode"]

            if not isinstance(pincode, str):
                return jsonify({
                    "success": False,
                    "message": "PIN code must be text."
                }), 400

            pincode = pincode.strip()

            if not pincode.isdigit() or len(pincode) != 6:
                return jsonify({
                    "success": False,
                    "message": "Enter a valid 6-digit PIN code."
                }), 400

            update_data["pincode"] = pincode

        # 12. BUILD COMPLETE ADDRESS
        address_fields = (
            "area", "city", "district", "state", "pincode"
        )

        if any(field in update_data for field in address_fields):

            merged_address = {
                field: update_data.get(
                    field,
                    current_data.get(field, "")
                )
                for field in address_fields
            }

            update_data["address"] = ", ".join(
                str(value).strip()
                for value in merged_address.values()
                if value is not None and str(value).strip()
            )

        # 13. CHECK EMPTY UPDATE
        if not update_data:
            return jsonify({
                "success": False,
                "message": "No profile changes provided."
            }), 400

        # 14. SAVE FIRESTORE
        donor_ref.update(update_data)

        # 15. UPDATE SESSION NAME
        if "full_name" in update_data:
            session["name"] = update_data["full_name"]

        return jsonify({
            "success": True,
            "message": "Profile updated successfully."
        }), 200

    except Exception as e:

        print("UPDATE DONOR PROFILE ERROR:", str(e))

        return jsonify({
            "success": False,
            "message": "Unable to update profile."
        }), 500
    

# =========================================================
# VERIFY DONOR IS AT SAVED HOME LOCATION USING GPS
# =========================================================


@donor.route("/profile/verify-home-location", methods=["POST"])
def verify_home_location():

    import math

    # 1. LOGIN CHECK
    if not session.get("logged_in"):
        return jsonify({
            "success": False,
            "message": "Please login first."
        }), 401

    # 2. ROLE CHECK
    if session.get("role") != "donor":
        return jsonify({
            "success": False,
            "message": "Unauthorized access."
        }), 403

    uid = session.get("uid")

    if not uid:
        return jsonify({
            "success": False,
            "message": "Session expired."
        }), 401

    try:
        # 3. GET PHONE GPS DATA
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({
                "success": False,
                "message": "Invalid GPS data."
            }), 400

        latitude = float(data.get("latitude"))
        longitude = float(data.get("longitude"))
        accuracy = float(data.get("accuracy"))

        # 4. VALIDATE GPS
        if not all(map(math.isfinite, [
            latitude, longitude, accuracy
        ])):
            return jsonify({
                "success": False,
                "message": "Invalid GPS values."
            }), 400

        if not -90 <= latitude <= 90:
            return jsonify({
                "success": False,
                "message": "Invalid latitude."
            }), 400

        if not -180 <= longitude <= 180:
            return jsonify({
                "success": False,
                "message": "Invalid longitude."
            }), 400

        MAX_GPS_ACCURACY = 100

        if not 0 < accuracy <= MAX_GPS_ACCURACY:
            return jsonify({
                "success": False,
                "message": (
                    f"GPS accuracy is {accuracy:.2f}m. "
                    "Please try again outdoors."
                )
            }), 400

        # 5. GET DONOR DOCUMENT
        user_ref = db.collection("users").document(uid)
        user_doc = user_ref.get()

        if not user_doc.exists:
            return jsonify({
                "success": False,
                "message": "Donor profile not found."
            }), 404

        current_time = datetime.now(timezone.utc)

        # 6. SAVE PHONE GPS AS HOME LOCATION
        phone_home_location = {
            "latitude": latitude,
            "longitude": longitude,
            "accuracy": accuracy,
            "location_type": "home",
            "saved_at": current_time
        }

        user_ref.update({
            "home_location": phone_home_location,
            "home_location_source": "phone_gps",
            "home_location_verified": False,
            "home_location_saved_at": current_time
        })

        print("\n========== PHONE HOME LOCATION SAVED ==========")
        print("UID:", uid)
        print("GPS Accuracy:", accuracy)
        print("Location saved from phone GPS")
        print("================================================")

        # 7. VERIFY THE SAVED LOCATION
        # Current phone location and saved home location
        # are now the same, so distance is approximately 0.

        home_lat = latitude
        home_lon = longitude

        EARTH_RADIUS = 6371000

        lat1 = math.radians(home_lat)
        lat2 = math.radians(latitude)

        dlat = math.radians(latitude - home_lat)
        dlon = math.radians(longitude - home_lon)

        a = (
            math.sin(dlat / 2) ** 2
            + math.cos(lat1) * math.cos(lat2)
            * math.sin(dlon / 2) ** 2
        )

        distance = 2 * EARTH_RADIUS * math.asin(
            min(1, math.sqrt(a))
        )

        ALLOWED_DISTANCE = 150
        is_verified = distance <= ALLOWED_DISTANCE

        # 8. UPDATE VERIFICATION STATUS
        update_data = {
            "home_location_check_distance_m": round(distance, 2),
            "home_location_check_accuracy_m": round(accuracy, 2),
            "home_location_last_checked_at": current_time,
            "home_location_verified": is_verified
        }

        if is_verified:
            update_data["home_location_verified_at"] = current_time

        user_ref.update(update_data)

        # 9. RESPONSE
        return jsonify({
            "success": is_verified,
            "verified": is_verified,
            "message": (
                "Phone GPS location saved and home location verified."
                if is_verified else
                "Home location verification failed."
            ),
            "distance_m": round(distance, 2),
            "accuracy_m": round(accuracy, 2)
        }), 200 if is_verified else 400

    except (TypeError, ValueError):
        return jsonify({
            "success": False,
            "message": "Invalid GPS coordinates."
        }), 400

    except Exception as e:
        print("HOME GPS ERROR:", str(e))

        return jsonify({
            "success": False,
            "message": "Unable to save home location."
        }), 500


    

# ---------------- BLOOD REQUEST ----------------


DONOR_ZONE_RADIUS = {
    1: 10.0,
    2: 25.0,
    3: 50.0
}


# Preliminary red blood cell compatibility.
# Final compatibility is determined by the hospital.
COMPATIBLE_DONORS = {
    "O-": {"O-"},
    "O+": {"O-", "O+"},
    "A-": {"O-", "A-"},
    "A+": {"O-", "O+", "A-", "A+"},
    "B-": {"O-", "B-"},
    "B+": {"O-", "O+", "B-", "B+"},
    "AB-": {"O-", "A-", "B-", "AB-"},
    "AB+": {
        "O-", "O+", "A-", "A+",
        "B-", "B+", "AB-", "AB+"
    }
}


@donor.route("/blood-requests")
def blood_requests():

    # ==========================================
    # LOGIN / ROLE VALIDATION
    # ==========================================

    if not session.get("logged_in"):
        return redirect(url_for("auth.login"))

    if session.get("role") != "donor":
        return redirect(url_for("auth.login"))

    donor_uid = session.get("uid")

    if not donor_uid:
        session.clear()
        return redirect(url_for("auth.login"))

    try:

        # ======================================
        # DONOR PROFILE
        # ======================================

        donor_doc = (
            db.collection("users")
            .document(donor_uid)
            .get()
        )

        if not donor_doc.exists:
            session.clear()
            return redirect(url_for("auth.login"))

        donor_data = donor_doc.to_dict() or {}

        requests = []

        if (
            donor_data.get("role") != "donor"
            or donor_data.get("status") != "active"
            or donor_data.get("is_verified") is not True
            or str(
                donor_data.get(
                    "availability_status", ""
                )
            ).strip().lower() != "available"
        ):
            return render_template(
                "Dashboard/Donor/Blood_Requests.html",
                requests=requests,
                donor=donor_data,
                name=session.get("name")
            )

        donor_blood_group = str(
            donor_data.get("blood_group", "")
        ).strip().upper()

        try:
            donor_age = int(donor_data.get("age", 0))
            donor_weight = float(
                donor_data.get("weight", 0)
            )
        except (TypeError, ValueError):
            donor_age = 0
            donor_weight = 0

        if (
            not 18 <= donor_age <= 65
            or donor_weight < 45
        ):
            return render_template(
                "Dashboard/Donor/Blood_Requests.html",
                requests=requests,
                donor=donor_data,
                name=session.get("name")
            )

        home_location = (
            donor_data.get("home_location") or {}
        )

        donor_lat = home_location.get("latitude")
        donor_lon = home_location.get("longitude")

        if donor_lat is None or donor_lon is None:
            return render_template(
                "Dashboard/Donor/Blood_Requests.html",
                requests=requests,
                donor=donor_data,
                name=session.get("name")
            )

        donor_lat = float(donor_lat)
        donor_lon = float(donor_lon)

        # ======================================
        # LOAD ACTIVE DONOR SEARCH REQUESTS
        # ======================================

        request_docs = (
            db.collection("blood_requests")
            .where(
                filter=FieldFilter(
                    "donor_search_status",
                    "==",
                    "active"
                )
            )
            .stream()
        )

        now_utc = datetime.now(timezone.utc)

        for doc in request_docs:

            data = doc.to_dict() or {}

            # Only pending requests

            
            if donor_uid in (
                data.get("excluded_donor_uids") or []
            ):
                continue

            if data.get("status") != "pending":
                continue

            if data.get("donor_search_started") is not True:
                continue

            if data.get("donor_accepted") is True:
                continue

            if data.get("donation_completed") is True:
                continue

            if data.get("deadline_status") != "active":
                continue

            # ==================================
            # HOSPITAL DEADLINE
            # ==================================

            deadline = data.get("required_datetime")

            if not isinstance(deadline, datetime):
                continue

            if deadline.tzinfo is None:
                deadline = deadline.replace(
                    tzinfo=timezone.utc
                )

            if now_utc >= deadline:
                continue

            # ==================================
            # BLOOD GROUP COMPATIBILITY
            # ==================================

            requested_group = str(
                data.get("blood_group", "")
            ).strip().upper()

            compatible_groups = COMPATIBLE_DONORS.get(
                requested_group, set()
            )

            if donor_blood_group not in compatible_groups:
                continue

            # ==================================
            # CHECK CURRENT ZONE
            # ==================================

            try:
                current_zone = int(
                    data.get("current_donor_zone", 0)
                )
            except (ValueError, TypeError):
                continue

            if current_zone not in DONOR_ZONE_RADIUS:
                continue

            radius = DONOR_ZONE_RADIUS[current_zone]

            # ==================================
            # HOSPITAL LOCATION
            # ==================================

            hospital_uid = (
                data.get("hospital_uid")
                or data.get("hospital_id")
            )

            if not hospital_uid:
                continue

            hospital_doc = (
                db.collection("hospitals")
                .document(hospital_uid)
                .get()
            )

            if not hospital_doc.exists:
                continue

            hospital_data = (
                hospital_doc.to_dict() or {}
            )

            hospital_location = (
                hospital_data.get(
                    "hospital_location"
                ) or {}
            )

            hospital_lat = (
                hospital_location.get("latitude")
            )

            hospital_lon = (
                hospital_location.get("longitude")
            )

            if (
                hospital_lat is None
                or hospital_lon is None
            ):
                continue

            distance = calculate_distance(
                float(hospital_lat),
                float(hospital_lon),
                donor_lat,
                donor_lon
            )

            # Cumulative zone rule:
            # Zone 2 -> 0 to 25 km
            # Zone 3 -> 0 to 50 km

            if distance > radius:
                continue

            # ==================================
            # DONOR-SPECIFIC RESPONSE
            # ==================================

            notification_id = (
                f"{doc.id}_{donor_uid}"
            )

            notification_doc = (
                db.collection("donor_notifications")
                .document(notification_id)
                .get()
            )

            if not notification_doc.exists:
                continue

            notification_data = notification_doc.to_dict() or {}
            if notification_data.get("donor_uid") != donor_uid or notification_data.get("request_id") != doc.id:
                continue
            if notification_data.get("status") not in {"pending", "notified"}:
                continue
            actual_zone = 1 if distance <= 10 else 2 if distance <= 25 else 3
            try:
                invited_zone = int(notification_data.get("zone", 0))
            except (TypeError, ValueError):
                continue
            if invited_zone != actual_zone or invited_zone > current_zone:
                continue

            # ==================================
            # PREPARE REQUEST FOR TEMPLATE
            # ==================================

            data["request_id"] = doc.id

            data["distance_km"] = round(
                distance, 2
            )

            data["donor_zone"] = (
                1 if distance <= 10
                else 2 if distance <= 25
                else 3
            )

            data["current_donor_zone"] = (
                current_zone
            )

            requests.append(data)

        # Nearest requests first
        requests.sort(
            key=lambda item: item["distance_km"]
        )

        return render_template(
            "Dashboard/Donor/Blood_Requests.html",
            requests=requests,
            donor=donor_data,
            name=session.get("name")
        )

    except Exception as exc:

        print(
            "DONOR BLOOD REQUESTS ERROR:",
            repr(exc)
        )

        return (
            "Unable to load blood requests.",
            500
        )


# =========================================================
# DONOR ACCEPT BLOOD REQUEST
# =========================================================

from datetime import datetime, timezone
from math import isfinite

from app.ai_ml.blood_bank_recommender import calculate_distance


DONOR_ZONE_RADIUS = {
    1: 10.0,
    2: 25.0,
    3: 50.0
}




def validate_donor_request_access(
    donor_uid,
    request_id,
    donor_data,
    request_data,
    hospital_data,
    notification_data
):
    now_utc = datetime.now(timezone.utc)

    
    # DONATION COOLDOWN AND MEDICAL STATUS

    medical_status = str(
        donor_data.get("medical_eligibility_status") or ""
    ).strip().lower()

    if medical_status in {
        "medical_review_required",
        "temporarily_deferred",
        "permanently_deferred"
    }:
        raise ValueError("MEDICAL_CLEARANCE_REQUIRED")

    next_eligible = donor_data.get("next_eligible_date")

    if next_eligible:
        if isinstance(next_eligible, str):
            try:
                next_eligible = datetime.fromisoformat(
                    next_eligible.replace("Z", "+00:00")
                )
            except ValueError:
                raise ValueError("INVALID_ELIGIBILITY_DATE")

        if not isinstance(next_eligible, datetime):
            raise ValueError("INVALID_ELIGIBILITY_DATE")

        if next_eligible.tzinfo is None:
            next_eligible = next_eligible.replace(
                tzinfo=timezone.utc
            )

        if now_utc < next_eligible:
            raise ValueError("DONATION_COOLDOWN_ACTIVE")

    if donor_data.get("medical_review_required") is True:
        raise ValueError("MEDICAL_CLEARANCE_REQUIRED")


    # ==========================================
    # DONOR ACCOUNT
    # ==========================================

    if (
        donor_data.get("role") != "donor"
        or donor_data.get("status") != "active"
        or donor_data.get("is_verified") is not True
        or str(
            donor_data.get("availability_status", "")
        ).strip().lower() != "available"
    ):
        raise ValueError("DONOR_NOT_AVAILABLE")

    try:
        age = int(donor_data.get("age", 0))
        weight = float(donor_data.get("weight", 0))

        if not isfinite(weight):
            raise ValueError

    except (TypeError, ValueError):
        raise ValueError("DONOR_PROFILE_INCOMPLETE")

    if not 18 <= age <= 65 or weight < 45:
        raise ValueError("DONOR_PROFILE_INCOMPLETE")
    
    excluded_donors = set(
        request_data.get("excluded_donor_uids") or []
    )

    if donor_uid in excluded_donors:
        raise ValueError("DONOR_PREVIOUSLY_REJECTED")


    # ==========================================
    # REQUEST STATUS
    # ==========================================

    if request_data.get("status") != "pending":
        raise ValueError("REQUEST_ALREADY_ACCEPTED")

    if (
        request_data.get("donor_search_started") is not True
        or request_data.get("donor_search_status") != "active"
    ):
        raise ValueError("DONOR_SEARCH_NOT_ACTIVE")

    if (
        request_data.get("donor_accepted") is True
        or request_data.get("accepted_donor_uid")
        or request_data.get("donation_completed") is True
    ):
        raise ValueError("REQUEST_ALREADY_ACCEPTED")

    if request_data.get("deadline_status") != "active":
        raise ValueError("REQUEST_EXPIRED")

    # ==========================================
    # BLOOD BANK ASSIGNMENT
    # ==========================================

    if (
        request_data.get("assigned_blood_bank_uid")
        or request_data.get("blood_bank_uid")
        or request_data.get("assignment_status") in {
            "assigned",
            "accepted",
            "confirmed",
            "completed"
        }
    ):
        raise ValueError("BLOOD_BANK_ASSIGNED")

    # ==========================================
    # HOSPITAL DEADLINE
    # ==========================================

    deadline = request_data.get("required_datetime")

    if not isinstance(deadline, datetime):
        raise ValueError("REQUEST_DEADLINE_MISSING")

    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)

    if now_utc >= deadline:
        raise ValueError("REQUEST_EXPIRED")

    # ==========================================
    # BLOOD GROUP COMPATIBILITY
    # ==========================================

    donor_group = str(
        donor_data.get("blood_group", "")
    ).strip().upper()

    requested_group = str(
        request_data.get("blood_group", "")
    ).strip().upper()

    if donor_group not in COMPATIBLE_DONORS.get(
        requested_group, set()
    ):
        raise ValueError("BLOOD_GROUP_MISMATCH")

    # ==========================================
    # CURRENT ZONE
    # ==========================================

    try:
        zone = int(
            request_data.get("current_donor_zone", 0)
        )
    except (TypeError, ValueError):
        raise ValueError("ZONE_NOT_ACTIVE")

    if zone not in DONOR_ZONE_RADIUS:
        raise ValueError("ZONE_NOT_ACTIVE")

    # ==========================================
    # INVITATION VALIDATION
    # ==========================================

    if not notification_data:
        raise ValueError("INVITATION_NOT_FOUND")

    if (
        notification_data.get("donor_uid") != donor_uid
        or notification_data.get("request_id") != request_id
    ):
        raise ValueError("INVITATION_MISMATCH")

    if notification_data.get("status") not in {
        "pending", "notified"
    }:
        raise ValueError("INVITATION_CLOSED")

    try:
        invited_zone = int(
            notification_data.get("zone", 0)
        )
    except (TypeError, ValueError):
        raise ValueError("INVITATION_MISMATCH")

    if invited_zone not in DONOR_ZONE_RADIUS:
        raise ValueError("INVITATION_MISMATCH")

    if invited_zone > zone:
        raise ValueError("ZONE_NOT_ACTIVE")

    # ==========================================
    # DONOR / HOSPITAL LOCATION
    # ==========================================

    donor_location = (
        donor_data.get("home_location") or {}
    )

    hospital_location = (
        hospital_data.get("hospital_location") or {}
    )

    try:
        donor_lat = float(
            donor_location["latitude"]
        )
        donor_lon = float(
            donor_location["longitude"]
        )
        hospital_lat = float(
            hospital_location["latitude"]
        )
        hospital_lon = float(
            hospital_location["longitude"]
        )

    except (KeyError, TypeError, ValueError):
        raise ValueError("LOCATION_UNAVAILABLE")

    coordinates = (
        donor_lat,
        donor_lon,
        hospital_lat,
        hospital_lon
    )

    if not all(isfinite(value) for value in coordinates):
        raise ValueError("LOCATION_UNAVAILABLE")

    if (
        not -90 <= donor_lat <= 90
        or not -180 <= donor_lon <= 180
        or not -90 <= hospital_lat <= 90
        or not -180 <= hospital_lon <= 180
    ):
        raise ValueError("LOCATION_UNAVAILABLE")

    # ==========================================
    # DISTANCE VALIDATION
    # ==========================================

    distance = calculate_distance(
        hospital_lat,
        hospital_lon,
        donor_lat,
        donor_lon
    )

    if not isfinite(distance) or distance < 0:
        raise ValueError("LOCATION_UNAVAILABLE")

    if distance > DONOR_ZONE_RADIUS[zone]:
        raise ValueError("ZONE_NOT_ACTIVE")

    actual_zone = (
        1 if distance <= 10
        else 2 if distance <= 25
        else 3
    )

    if invited_zone != actual_zone:
        raise ValueError("INVITATION_MISMATCH")

    return round(distance, 2)





@donor.route(
    "/blood-requests/<request_id>/medical-checklist",
    methods=["POST"]
)
@login_required
@role_required("donor")
def submit_donor_medical_checklist(request_id):

    donor_uid = session.get("uid")

    if not donor_uid:
        return jsonify(
            success=False,
            message="Donor login required."
        ), 401

    payload = request.get_json(silent=True) or {}

    try:
        status = evaluate_declaration(
            payload.get("answers")
        )
    except ValueError as exc:
        return jsonify(
            success=False,
            message=str(exc)
        ), 400

    invitation_ref = db.collection(
        "donor_notifications"
    ).document(f"{request_id}_{donor_uid}")

    invitation = invitation_ref.get()

    if not invitation.exists:
        return jsonify(
            success=False,
            message="Invitation not found."
        ), 403

    invitation_data = invitation.to_dict() or {}

    if (
        invitation_data.get("donor_uid") != donor_uid
        or invitation_data.get("request_id") != request_id
        or invitation_data.get("status") not in {
            "pending", "notified"
        }
    ):
        return jsonify(
            success=False,
            message="No active invitation."
        ), 403

    donor_ref = db.collection(
        "users"
    ).document(donor_uid)

    donor_doc = donor_ref.get()

    if not donor_doc.exists:
        return jsonify(
            success=False,
            message="Donor profile not found."
        ), 404

    eligible, reason = check_donor_eligibility(
        donor_doc.to_dict() or {}
    )

    if not eligible:
        return jsonify(
            success=False,
            message=reason
        ), 403

    screening_ref = db.collection(
        "donor_screenings"
    ).document(f"{request_id}_{donor_uid}")

    screening_ref.set({
        "request_id": request_id,
        "donor_uid": donor_uid,
        "answers": payload["answers"],
        "status": status,
        "submitted_at": india_time
    })

    if status == "medical_review_required":
        donor_ref.update({
            "medical_eligibility_status":
                "medical_review_required",
            "medical_review_required": True,
            "updated_at": india_time
        })

    elif status == "temporarily_deferred":
        donor_ref.update({
            "medical_eligibility_status":
                "temporarily_deferred",
            "updated_at": india_time
        })

    return jsonify({
        "success": True,
        "status": status,
        "can_accept": status == "preliminarily_clear",
        "message": (
            "Hospital medical screening is mandatory."
        )
    }), 200

# =========================================================
# DONOR ACCEPT BLOOD REQUEST + CREATE APPOINTMENT
# =========================================================





@donor.route(
    "/blood-requests/accept/<request_id>",
    methods=["POST"]
)
def accept_blood_request(request_id):

    # ==========================================
    # LOGIN AND ROLE VALIDATION
    # ==========================================

    if not session.get("logged_in"):
        return jsonify({
            "success": False,
            "message": "Please login first."
        }), 401

    if session.get("role") != "donor":
        return jsonify({
            "success": False,
            "message": "Only donors can accept blood requests."
        }), 403

    donor_uid = session.get("uid")

    if not donor_uid:
        return jsonify({
            "success": False,
            "message": "Donor session expired."
        }), 401

    # ==========================================
    # FIRESTORE REFERENCES
    # ==========================================

    donor_ref = db.collection(
        "users"
    ).document(donor_uid)

    request_ref = db.collection(
        "blood_requests"
    ).document(request_id)

    appointment_ref = db.collection(
        "appointments"
    ).document()

    appointment_id = appointment_ref.id

    notification_ref = db.collection(
        "donor_notifications"
    ).document(f"{request_id}_{donor_uid}")

    screening_ref = db.collection(
        "donor_screenings"
    ).document(f"{request_id}_{donor_uid}")

    hospital_notification_ref = db.collection(
        "hospital_notifications"
    ).document(f"{appointment_id}_donor_accepted")

    try:

        # ======================================
        # GET HOSPITAL REFERENCE
        # ======================================

        initial_request_doc = request_ref.get()

        if not initial_request_doc.exists:
            raise ValueError("REQUEST_NOT_FOUND")

        initial_request = (
            initial_request_doc.to_dict() or {}
        )

        hospital_uid = (
            initial_request.get("hospital_uid")
            or initial_request.get("hospital_id")
        )

        if not hospital_uid:
            raise ValueError("HOSPITAL_NOT_FOUND")

        hospital_ref = db.collection(
            "hospitals"
        ).document(hospital_uid)

        # ======================================
        # FIRESTORE TRANSACTION
        # ======================================

        @firestore.transactional
        def accept_transaction(transaction):

            # ==================================
            # READ ALL DOCUMENTS FIRST
            # ==================================

            request_doc = request_ref.get(
                transaction=transaction
            )

            donor_doc = donor_ref.get(
                transaction=transaction
            )

            hospital_doc = hospital_ref.get(
                transaction=transaction
            )

            notification_doc = notification_ref.get(
                transaction=transaction
            )

            screening_doc = screening_ref.get(
                transaction=transaction
            )

            # ==================================
            # DOCUMENT VALIDATION
            # ==================================

            if not request_doc.exists:
                raise ValueError("REQUEST_NOT_FOUND")

            if not donor_doc.exists:
                raise ValueError("DONOR_NOT_FOUND")

            if not hospital_doc.exists:
                raise ValueError("HOSPITAL_NOT_FOUND")

            if not notification_doc.exists:
                raise ValueError("INVITATION_NOT_FOUND")

            request_data = request_doc.to_dict() or {}
            donor_data = donor_doc.to_dict() or {}
            hospital_data = hospital_doc.to_dict() or {}

            notification_data = (
                notification_doc.to_dict() or {}
            )

            latest_hospital_uid = (
                request_data.get("hospital_uid")
                or request_data.get("hospital_id")
            )

            if latest_hospital_uid != hospital_uid:
                raise ValueError("HOSPITAL_CHANGED")

            # ==================================
            # PREVENT DUPLICATE REQUEST ACCEPT
            # ==================================

            if (
                request_data.get("donor_accepted") is True
                or request_data.get("accepted_donor_uid")
                or request_data.get("appointment_id")
                or request_data.get("status") != "pending"
            ):
                raise ValueError(
                    "REQUEST_ALREADY_ACCEPTED"
                )

            # ==================================
            # DONOR SEARCH MUST BE ACTIVE
            # ==================================

            if (
                request_data.get("donor_search_status")
                != "active"
            ):
                raise ValueError(
                    "DONOR_SEARCH_NOT_ACTIVE"
                )

            # ==================================
            # BLOOD BANK ASSIGNMENT PROTECTION
            # ==================================

            if (
                request_data.get("assigned_blood_bank_uid")
                or request_data.get("blood_bank_uid")
                or request_data.get("current_assignment_id")
                or request_data.get("routing_stage")
                   == "blood_bank"
            ):
                raise ValueError(
                    "BLOOD_BANK_ASSIGNED"
                )

            # ==================================
            # DONOR ACCOUNT VALIDATION
            # ==================================

            if donor_data.get("role") != "donor":
                raise ValueError(
                    "DONOR_NOT_AVAILABLE"
                )

            if donor_data.get("status") != "active":
                raise ValueError(
                    "DONOR_NOT_AVAILABLE"
                )

            if donor_data.get("is_verified") is not True:
                raise ValueError(
                    "DONOR_NOT_AVAILABLE"
                )

            if str(
                donor_data.get(
                    "availability_status", ""
                )
            ).strip().lower() != "available":
                raise ValueError(
                    "DONOR_NOT_AVAILABLE"
                )

            # ==================================
            # MULTIPLE ACCEPTANCE PROTECTION
            # ==================================

            # These fields are stored on the donor
            # document to reserve the donor.
            #
            # All acceptance transactions read and
            # update this same donor document.

            if (
                donor_data.get("active_appointment_id")
                or donor_data.get("active_request_id")
            ):
                raise ValueError(
                    "DONOR_ALREADY_ASSIGNED"
                )

            # ==================================
            # PREVENT REJECTED DONOR REUSE
            # ==================================

            excluded_donors = set(
                request_data.get(
                    "excluded_donor_uids"
                ) or []
            )

            if donor_uid in excluded_donors:
                raise ValueError(
                    "DONOR_PREVIOUSLY_REJECTED"
                )

            # ==================================
            # INVITATION VALIDATION
            # ==================================

            if (
                notification_data.get("request_id")
                != request_id
                or notification_data.get("donor_uid")
                != donor_uid
                or notification_data.get("type")
                   != "blood_request_invitation"
            ):
                raise ValueError(
                    "INVITATION_MISMATCH"
                )

            if (
                notification_data.get("status")
                != "pending"
            ):
                raise ValueError(
                    "INVITATION_CLOSED"
                )

            # ==================================
            # PROFILE MEDICAL ELIGIBILITY
            # ==================================

            eligible, reason = (
                check_donor_eligibility(donor_data)
            )

            if not eligible:
                raise ValueError(
                    "MEDICAL_CLEARANCE_REQUIRED"
                )

            # ==================================
            # PRELIMINARY MEDICAL CHECKLIST
            # ==================================

            if not screening_doc.exists:
                raise ValueError(
                    "MEDICAL_CHECKLIST_REQUIRED"
                )

            screening_data = (
                screening_doc.to_dict() or {}
            )

            if (
                screening_data.get("donor_uid")
                != donor_uid
                or screening_data.get("request_id")
                != request_id
            ):
                raise ValueError(
                    "MEDICAL_CHECKLIST_NOT_CLEAR"
                )

            checklist_answers = (
                screening_data.get("answers")
            )

            if not isinstance(
                checklist_answers, dict
            ):
                raise ValueError(
                    "MEDICAL_CHECKLIST_NOT_CLEAR"
                )

            try:
                checklist_status = (
                    evaluate_declaration(
                        checklist_answers
                    )
                )

            except ValueError:
                raise ValueError(
                    "MEDICAL_CHECKLIST_NOT_CLEAR"
                )

            if (
                screening_data.get("status")
                != "preliminarily_clear"
                or checklist_status
                != "preliminarily_clear"
            ):
                raise ValueError(
                    "MEDICAL_CHECKLIST_NOT_CLEAR"
                )

            # ==================================
            # ZONE / BLOOD GROUP / DEADLINE
            # ==================================

            distance = (
                validate_donor_request_access(
                    donor_uid=donor_uid,
                    request_id=request_id,
                    donor_data=donor_data,
                    request_data=request_data,
                    hospital_data=hospital_data,
                    notification_data=notification_data
                )
            )

            # ==================================
            # HOSPITAL INFORMATION
            # ==================================

            hospital_name = (
                hospital_data.get("hospital_name")
                or request_data.get("hospital_name")
                or "Hospital"
            )

            hospital_address = (
                hospital_data.get("address")
                or request_data.get("hospital_address")
                or ""
            )

            hospital_phone = (
                hospital_data.get("phone")
                or hospital_data.get("contact_number")
                or hospital_data.get("hospital_phone")
                or ""
            )

            hospital_email = (
                hospital_data.get("email")
                or request_data.get("hospital_email")
                or ""
            )

            hospital_location = (
                hospital_data.get("hospital_location")
                or {}
            )

            try:
                hospital_lat = float(
                    hospital_location["latitude"]
                )

                hospital_lon = float(
                    hospital_location["longitude"]
                )

                if not (
                    isfinite(hospital_lat)
                    and isfinite(hospital_lon)
                    and -90 <= hospital_lat <= 90
                    and -180 <= hospital_lon <= 180
                ):
                    raise ValueError

            except (KeyError, TypeError, ValueError):
                raise ValueError(
                    "LOCATION_UNAVAILABLE"
                )

            # ==================================
            # DONOR INFORMATION
            # ==================================

            donor_name = (
                donor_data.get("full_name")
                or "Donor"
            )

            donor_phone = (
                donor_data.get("phone") or ""
            )

            donor_email = (
                donor_data.get("email") or ""
            )

            donor_blood_group = (
                donor_data.get("blood_group") or ""
            )

            donor_city = (
                donor_data.get("city") or ""
            )

            donor_area = (
                donor_data.get("area") or ""
            )

            # ==================================
            # DATE AND TIME
            # ==================================

            now_utc = datetime.now(timezone.utc)

            now_india = now_utc.astimezone(
                ZoneInfo("Asia/Kolkata")
            )

            # ==================================
            # APPOINTMENT DATA
            # ==================================

            appointment_data = {

                "appointment_id": appointment_id,
                "request_id": request_id,

                # Donor
                "donor_uid": donor_uid,
                "donor_name": donor_name,
                "donor_phone": donor_phone,
                "donor_email": donor_email,
                "donor_blood_group": donor_blood_group,
                "donor_city": donor_city,
                "donor_area": donor_area,

                # Hospital
                "hospital_uid": hospital_uid,
                "hospital_id": hospital_uid,
                "hospital_name": hospital_name,
                "hospital_address": hospital_address,
                "hospital_phone": hospital_phone,
                "hospital_email": hospital_email,

                "hospital_location": {
                    "latitude": hospital_lat,
                    "longitude": hospital_lon
                },

                # Blood request
                "blood_group": request_data.get(
                    "blood_group"
                ),

                "units": request_data.get("units"),
                "priority": request_data.get("priority"),

                "required_datetime": (
                    request_data.get("required_datetime")
                ),

                # Appointment
                "location": hospital_address,
                "distance_km": distance,
                "status": "accepted",

                # Preliminary screening completed.
                # Final screening remains pending.
                "preliminary_screening_status":
                    "preliminarily_clear",

                "screening_outcome": "pending",

                "timer_started": True,
                "accepted_at": now_utc,
                "created_at": now_utc,
                "updated_at": now_utc,

                "date": now_india.strftime(
                    "%d-%m-%Y"
                ),

                "time": now_india.strftime(
                    "%I:%M %p"
                ),

                "donation_completed": False
            }

            # ==================================
            # ATOMIC FIRESTORE WRITES
            # ==================================

            transaction.create(
                appointment_ref,
                appointment_data
            )

            # Update blood request
            transaction.update(
                request_ref,
                {
                    "status": "accepted",
                    "assignment_status": "donor_accepted",

                    "donor_accepted": True,
                    "accepted_donor_uid": donor_uid,

                    "assigned_donor_uid": donor_uid,
                    "assigned_donor_name": donor_name,
                    "assigned_donor_phone": donor_phone,
                    "assigned_donor_email": donor_email,

                    "assigned_donor_blood_group":
                        donor_blood_group,

                    "assigned_donor_distance_km":
                        distance,

                    "donor_search_status": "completed",
                    "appointment_id": appointment_id,

                    "timer_started": True,
                    "accepted_at": now_utc,
                    "updated_at": now_utc,

                    "date": now_india.strftime(
                        "%d-%m-%Y"
                    ),

                    "time": now_india.strftime(
                        "%I:%M %p"
                    )
                }
            )

            # ==================================
            # RESERVE DONOR ATOMICALLY
            # ==================================

            transaction.update(
                donor_ref,
                {
                    "availability_status": "busy",
                    "active_request_id": request_id,
                    "active_appointment_id": appointment_id,
                    "updated_at": now_utc
                }
            )

            # ==================================
            # UPDATE DONOR INVITATION
            # ==================================

            transaction.update(
                notification_ref,
                {
                    "status": "accepted",
                    "responded_at": now_utc,
                    "updated_at": now_utc
                }
            )

            # ==================================
            # HOSPITAL NOTIFICATION
            # ==================================

            transaction.set(
                hospital_notification_ref,
                {
                    "hospital_uid": hospital_uid,
                    "request_id": request_id,
                    "appointment_id": appointment_id,
                    "donor_uid": donor_uid,

                    "type": "donor_accepted",
                    "title": "Blood Request Accepted",

                    "message": (
                        f"{donor_name} accepted your "
                        "blood request. View the "
                        "appointment for donor details."
                    ),

                    "is_read": False,
                    "created_at": now_utc
                }
            )

            return {
                "appointment_id": appointment_id,
                "distance_km": distance
            }

        # ======================================
        # EXECUTE TRANSACTION
        # ======================================

        result = accept_transaction(
            db.transaction()
        )

        return jsonify({
            "success": True,
            "message": (
                "Blood request accepted successfully. "
                "Your appointment has been created."
            ),
            "request_id": request_id,
            "appointment_id": result["appointment_id"],
            "distance_km": result["distance_km"],

            "redirect": url_for(
                "donor.accepted_appointment_details",
                record_id=result["appointment_id"]
            )
        }), 200

    # ==========================================
    # EXPECTED VALIDATION ERRORS
    # ==========================================

    except ValueError as exc:

        error_code = str(exc)

        error_messages = {

            "REQUEST_NOT_FOUND": (
                404, "Blood request not found."
            ),

            "DONOR_NOT_FOUND": (
                404, "Donor profile not found."
            ),

            "HOSPITAL_NOT_FOUND": (
                404, "Hospital profile not found."
            ),

            "REQUEST_ALREADY_ACCEPTED": (
                409, "This request is already accepted."
            ),

            "REQUEST_EXPIRED": (
                409, "Hospital deadline has passed."
            ),

            "REQUEST_DEADLINE_MISSING": (
                409, "Hospital deadline is missing."
            ),

            "DONOR_NOT_AVAILABLE": (
                403, "Donor account is unavailable."
            ),

            "DONOR_ALREADY_ASSIGNED": (
                409,
                "You already have an active blood donation appointment."
            ),

            "DONOR_PROFILE_INCOMPLETE": (
                403, "Donor profile is incomplete."
            ),

            "BLOOD_GROUP_MISMATCH": (
                403, "Blood group is not compatible."
            ),

            "DONOR_SEARCH_NOT_ACTIVE": (
                409, "Donor search is not active."
            ),

            "ZONE_NOT_ACTIVE": (
                403, "Your donor zone is not active."
            ),

            "LOCATION_UNAVAILABLE": (
                409,
                "Hospital or donor location is unavailable."
            ),

            "INVITATION_NOT_FOUND": (
                403, "You have not been invited."
            ),

            "INVITATION_MISMATCH": (
                403, "Invitation does not belong to you."
            ),

            "INVITATION_CLOSED": (
                409, "Invitation is already closed."
            ),

            "BLOOD_BANK_ASSIGNED": (
                409, "Request is assigned to a blood bank."
            ),

            "HOSPITAL_CHANGED": (
                409, "Hospital information changed."
            ),

            "MEDICAL_CHECKLIST_REQUIRED": (
                403,
                "Complete the medical checklist before accepting."
            ),

            "MEDICAL_CHECKLIST_NOT_CLEAR": (
                403,
                "Medical checklist requires review."
            ),

            "DONATION_COOLDOWN_ACTIVE": (
                403,
                "Your donation cooldown period is active."
            ),

            "MEDICAL_CLEARANCE_REQUIRED": (
                403,
                "Medical clearance is required before donation."
            ),

            "DONOR_PREVIOUSLY_REJECTED": (
                403,
                "You cannot accept this request again."
            ),

            "INVALID_ELIGIBILITY_DATE": (
                403,
                "Your eligibility date requires verification."
            )
        }

        status_code, message = error_messages.get(
            error_code,
            (400, "Unable to accept blood request.")
        )

        return jsonify({
            "success": False,
            "message": message
        }), status_code

    # ==========================================
    # UNEXPECTED ERRORS
    # ==========================================

    except Exception:

        current_app.logger.exception(
            "ACCEPT BLOOD REQUEST ERROR"
        )

        return jsonify({
            "success": False,
            "message": "Unable to accept blood request."
        }), 500





@donor.route("/appointment/<record_id>", methods=["GET"])
def accepted_appointment_details(record_id):

    # ==========================================
    # LOGIN / ROLE VALIDATION
    # ==========================================

    if not session.get("logged_in"):
        return redirect(url_for("auth.login"))

    if session.get("role") != "donor":
        return "Access denied.", 403

    donor_uid = session.get("uid")

    if not donor_uid:
        return redirect(url_for("auth.login"))

    try:

        # ======================================
        # FETCH APPOINTMENT BY DOCUMENT ID
        # ======================================

        appointment_ref = (
            db.collection("appointments")
            .document(record_id)
        )

        appointment_doc = appointment_ref.get()

        if not appointment_doc.exists:
            return "Appointment not found.", 404

        appointment = appointment_doc.to_dict() or {}

        # ======================================
        # VERIFY DONOR OWNERSHIP
        # ======================================

        if appointment.get("donor_uid") != donor_uid:
            return "Access denied.", 403

        appointment["id"] = appointment_doc.id
        appointment["appointment_id"] = appointment_doc.id

        request_id = appointment.get("request_id")
        request_data = {}

        # ======================================
        # FETCH LINKED BLOOD REQUEST
        # ======================================

        if request_id:

            request_doc = (
                db.collection("blood_requests")
                .document(request_id)
                .get()
            )

            if request_doc.exists:
                request_data = request_doc.to_dict() or {}

                assigned_donor_uid = (
                    request_data.get("accepted_donor_uid")
                    or request_data.get("assigned_donor_uid")
                )

                if (
                    assigned_donor_uid
                    and assigned_donor_uid != donor_uid
                ):
                    return "Access denied.", 403

        # ======================================
        # PREPARE DETAILS
        # ======================================

        appointment.setdefault(
            "hospital_name",
            request_data.get("hospital_name") or "Hospital"
        )

        appointment.setdefault(
            "hospital_address",
            request_data.get("hospital_address") or ""
        )

        appointment.setdefault(
            "location",
            appointment.get("hospital_address") or ""
        )

        appointment.setdefault(
            "blood_group",
            request_data.get("blood_group") or ""
        )

        appointment.setdefault(
            "units",
            request_data.get("units") or 1
        )

        appointment.setdefault(
            "priority",
            request_data.get("priority") or "Normal"
        )

        appointment.setdefault("status", "accepted")
        appointment.setdefault("screening_outcome", "pending")

        # ======================================
        # RENDER SINGLE APPOINTMENT DETAILS
        # ======================================

        return render_template(
            "Dashboard/Donor/Appointment_Details.html",
            appointment=appointment,
            request_data=request_data,
            request_id=request_id
        )

    except Exception:

        current_app.logger.exception(
            "DONOR APPOINTMENT DETAILS ERROR: %s",
            record_id
        )

        return "Unable to load appointment.", 500


# ---------------- appointment ----------------
@donor.route("/appointments")
def donor_appointments():

    if not session.get("logged_in"):
        return redirect(url_for("auth.login"))

    if session.get("role") != "donor":
        return redirect(url_for("auth.login"))

    uid = session.get("uid")

    if not uid:
        return redirect(url_for("auth.login"))

    try:
        appointments_ref = (
            db.collection("appointments")
            .where(
                filter=FieldFilter(
                    "donor_uid",
                    "==",
                    uid
                )
            )
            .stream()
        )

        appointments = []

        for doc in appointments_ref:
            appointment = doc.to_dict() or {}
            appointment["id"] = doc.id
            appointments.append(appointment)

        appointments.sort(
            key=lambda item: (
                str(item.get("date", "")),
                str(item.get("time", ""))
            )
        )

        return render_template(
            "Dashboard/Donor/Appointments.html",
            name=session.get("name", "Donor"),
            appointments=appointments
        )

    except Exception as e:
        print("DONOR APPOINTMENTS ERROR:", str(e))

        return render_template(
            "Dashboard/Donor/Appointments.html",
            name=session.get("name", "Donor"),
            appointments=[]
        )

    
@donor.route("/blood-requests/reject/<request_id>", methods=["POST"])
def reject_blood_request(request_id):
    if not session.get("logged_in") or not session.get("uid"):
        return jsonify({"success": False, "message": "Please log in."}), 401
    if session.get("role") != "donor":
        return jsonify({"success": False, "message": "Unauthorized."}), 403

    donor_uid = str(session["uid"])
    invitation_ref = db.collection("donor_notifications").document(
        f"{request_id}_{donor_uid}"
    )
    request_ref = db.collection("blood_requests").document(request_id)
    transaction = db.transaction()

    @firestore.transactional
    def reject_transaction(txn):
        req_doc = request_ref.get(transaction=txn)
        invitation_doc = invitation_ref.get(transaction=txn)
        if not req_doc.exists:
            raise ValueError("REQUEST_NOT_FOUND")
        if not invitation_doc.exists:
            raise ValueError("INVITATION_NOT_FOUND")
        req = req_doc.to_dict() or {}
        invitation = invitation_doc.to_dict() or {}
        if invitation.get("donor_uid") != donor_uid or invitation.get("request_id") != request_id:
            raise ValueError("NOT_OWNER")
        if invitation.get("status") not in {"pending", "notified"}:
            raise ValueError("INVITATION_CLOSED")
        if req.get("status") != "pending" or req.get("donor_search_status") != "active":
            raise ValueError("REQUEST_NOT_ACTIVE")
        now = datetime.now(timezone.utc)

        txn.update(invitation_ref, {
            "status": "rejected",
            "responded_at": now,
            "updated_at": now
        })

        txn.update(request_ref, {
            "excluded_donor_uids": firestore.ArrayUnion([donor_uid]),
            "updated_at": now
        })        

    try:
        reject_transaction(transaction)
        return jsonify({"success": True, "message": "Request declined."}), 200
    except ValueError as exc:
        code = str(exc)
        status = 404 if code in {"REQUEST_NOT_FOUND", "INVITATION_NOT_FOUND"} else 403 if code == "NOT_OWNER" else 409
        return jsonify({"success": False, "message": code}), status
    except Exception:
        return jsonify({"success": False, "message": "Unable to decline request."}), 500



@donor.route(
    "/appointment/<appointment_id>/cancel",
    methods=["POST"]
)
def cancel_appointment(appointment_id):

    # ==========================================
    # LOGIN AND ROLE VALIDATION
    # ==========================================

    if not session.get("logged_in") or not session.get("uid"):
        return jsonify({
            "success": False,
            "message": "Please log in."
        }), 401

    if session.get("role") != "donor":
        return jsonify({
            "success": False,
            "message": "Only donors can cancel appointments."
        }), 403

    uid = str(session["uid"])

    # ==========================================
    # FIRESTORE REFERENCES
    # ==========================================

    appointment_ref = (
        db.collection("appointments")
        .document(appointment_id)
    )

    donor_ref = (
        db.collection("users")
        .document(uid)
    )

    try:

        # ======================================
        # READ APPOINTMENT TO FIND REQUEST ID
        # ======================================

        initial_appointment_doc = appointment_ref.get()

        if not initial_appointment_doc.exists:
            raise ValueError("APPOINTMENT_NOT_FOUND")

        initial_appointment = (
            initial_appointment_doc.to_dict() or {}
        )

        if str(initial_appointment.get("donor_uid", "")) != uid:
            raise ValueError("NOT_OWNER")

        request_id = initial_appointment.get("request_id")

        if not request_id:
            raise ValueError("REQUEST_NOT_FOUND")

        request_id = str(request_id)

        request_ref = (
            db.collection("blood_requests")
            .document(request_id)
        )

        invitation_ref = (
            db.collection("donor_notifications")
            .document(f"{request_id}_{uid}")
        )

        hospital_notice_ref = (
            db.collection("hospital_notifications")
            .document(f"{appointment_id}_donor_cancelled")
        )

        # ======================================
        # FIRESTORE TRANSACTION
        # ======================================

        @firestore.transactional
        def cancel_transaction(transaction):

            # ==================================
            # READ ALL DOCUMENTS FIRST
            # ==================================

            appointment_doc = appointment_ref.get(
                transaction=transaction
            )

            request_doc = request_ref.get(
                transaction=transaction
            )

            donor_doc = donor_ref.get(
                transaction=transaction
            )

            invitation_doc = invitation_ref.get(
                transaction=transaction
            )

            # ==================================
            # VALIDATE DOCUMENTS
            # ==================================

            if not appointment_doc.exists:
                raise ValueError("APPOINTMENT_NOT_FOUND")

            if not request_doc.exists:
                raise ValueError("REQUEST_NOT_FOUND")

            if not donor_doc.exists:
                raise ValueError("DONOR_NOT_FOUND")

            appointment = appointment_doc.to_dict() or {}
            request_data = request_doc.to_dict() or {}
            donor_data = donor_doc.to_dict() or {}

            # ==================================
            # APPOINTMENT OWNERSHIP
            # ==================================

            if str(appointment.get("donor_uid", "")) != uid:
                raise ValueError("NOT_OWNER")

            if str(appointment.get("request_id", "")) != request_id:
                raise ValueError("REQUEST_MISMATCH")

            if appointment.get("status") != "accepted":
                raise ValueError("CANNOT_CANCEL")

            if appointment.get("donation_completed") is True:
                raise ValueError("CANNOT_CANCEL")

            # ==================================
            # VERIFY CURRENT REQUEST ASSIGNMENT
            # ==================================

            if request_data.get("status") != "accepted":
                raise ValueError("REQUEST_NOT_ACTIVE")

            if str(
                request_data.get("accepted_donor_uid") or ""
            ) != uid:
                raise ValueError("NOT_ASSIGNED")

            if str(
                request_data.get("appointment_id") or ""
            ) != appointment_id:
                raise ValueError("APPOINTMENT_MISMATCH")

            # ==================================
            # VERIFY DONOR RESERVATION
            # ==================================

            if str(
                donor_data.get("active_appointment_id") or ""
            ) != appointment_id:
                raise ValueError("DONOR_RESERVATION_MISMATCH")

            if str(
                donor_data.get("active_request_id") or ""
            ) != request_id:
                raise ValueError("DONOR_RESERVATION_MISMATCH")

            # ==================================
            # DEADLINE VALIDATION
            # ==================================

            now = datetime.now(timezone.utc)

            deadline = request_data.get("required_datetime")

            if isinstance(deadline, datetime):

                if deadline.tzinfo is None:
                    deadline = deadline.replace(
                        tzinfo=timezone.utc
                    )
                else:
                    deadline = deadline.astimezone(
                        timezone.utc
                    )

                deadline_valid = deadline > now

            else:
                deadline_valid = False

            # ==================================
            # HOSPITAL DETAILS
            # ==================================

            hospital_uid = (
                request_data.get("hospital_uid")
                or request_data.get("hospital_id")
                or appointment.get("hospital_uid")
            )

            donor_name = (
                donor_data.get("full_name")
                or appointment.get("donor_name")
                or "Donor"
            )

            # ==================================
            # 1. CANCEL APPOINTMENT
            # ==================================

            transaction.update(
                appointment_ref,
                {
                    "status": "cancelled",
                    "cancelled_by": "donor",
                    "cancelled_by_uid": uid,
                    "cancelled_at": now,
                    "updated_at": now,
                    "timer_started": False,
                    "donation_completed": False
                }
            )

            # ==================================
            # 2. RESET BLOOD REQUEST
            # ==================================

            request_updates = {
                "status": (
                    "pending"
                    if deadline_valid
                    else "expired"
                ),

                "assignment_status": (
                    "donor_search_pending"
                    if deadline_valid
                    else "expired"
                ),

                "donor_accepted": False,
                "accepted_donor_uid": None,

                "assigned_donor_uid": None,
                "assigned_donor_name": None,
                "assigned_donor_phone": None,
                "assigned_donor_email": None,
                "assigned_donor_blood_group": None,
                "assigned_donor_distance_km": None,

                "appointment_id": None,

                "timer_started": False,
                "accepted_at": None,

                "donor_search_started": False,
                "donor_search_started_at": None,

                "donor_search_status": (
                    "restart_pending"
                    if deadline_valid
                    else "expired"
                ),

                "current_donor_zone": 0,
                "donor_search_radius_km": 0,

                "deadline_status": (
                    "active"
                    if deadline_valid
                    else "expired"
                ),

                "routing_stage": (
                    "donor"
                    if deadline_valid
                    else "expired"
                ),

                "updated_at": now,

                # Prevent cancelled donor from
                # receiving this request again.
                "excluded_donor_uids":
                    firestore.ArrayUnion([uid])
            }

            transaction.update(
                request_ref,
                request_updates
            )

            # ==================================
            # 3. RELEASE DONOR RESERVATION
            # ==================================

            transaction.update(
                donor_ref,
                {
                    "availability_status": "available",
                    "active_request_id": None,
                    "active_appointment_id": None,
                    "updated_at": now
                }
            )

            # ==================================
            # 4. CLOSE DONOR INVITATION
            # ==================================

            if invitation_doc.exists:

                invitation_data = (
                    invitation_doc.to_dict() or {}
                )

                if (
                    invitation_data.get("request_id") == request_id
                    and invitation_data.get("donor_uid") == uid
                ):

                    transaction.update(
                        invitation_ref,
                        {
                            "status": "cancelled",
                            "cancelled_at": now,
                            "responded_at": now,
                            "updated_at": now
                        }
                    )

            # ==================================
            # 5. HOSPITAL NOTIFICATION
            # ==================================

            transaction.set(
                hospital_notice_ref,
                {
                    "hospital_uid": hospital_uid,
                    "request_id": request_id,
                    "appointment_id": appointment_id,
                    "donor_uid": uid,

                    "type": "donor_cancelled",

                    "title": "Donor Cancelled Appointment",

                    "message": (
                        f"{donor_name} cancelled the "
                        "accepted blood donation appointment. "
                        + (
                            "A replacement donor search "
                            "will be attempted."
                            if deadline_valid
                            else
                            "The request deadline has passed."
                        )
                    ),

                    "is_read": False,
                    "created_at": now
                }
            )

            return {
                "request_id": request_id,
                "appointment_id": appointment_id,
                "deadline_valid": deadline_valid
            }

        # ======================================
        # EXECUTE ATOMIC TRANSACTION
        # ======================================

        result = cancel_transaction(
            db.transaction()
        )

        # ======================================
        # START DONOR REPLACEMENT
        # ======================================

        replacement_status = "not_started"
        replacement_result = None

        if result["deadline_valid"]:

            try:
                replacement_result = (
                    start_donor_replacement(
                        result["request_id"]
                    )
                )

                replacement_status = (
                    replacement_result.get("status", "unknown")
                    if isinstance(replacement_result, dict)
                    else "unknown"
                )

            except Exception:
                replacement_status = "error"

                current_app.logger.exception(
                    "DONOR REPLACEMENT ERROR"
                )

        # ======================================
        # BUILD RESPONSE
        # ======================================

        if not result["deadline_valid"]:

            message = (
                "Appointment cancelled successfully. "
                "The request deadline has passed."
            )

        elif replacement_status in {"active", "partial"}:

            message = (
                "Appointment cancelled successfully. "
                "Replacement donor search started."
            )

        else:

            message = (
                "Appointment cancelled successfully. "
                "Replacement donor search is pending "
                "or could not be started."
            )

        return jsonify({
            "success": True,
            "message": message,

            "appointment_id": result["appointment_id"],
            "request_id": result["request_id"],

            "donor_released": True,

            "replacement_status": replacement_status,

            "replacement_result": replacement_result
        }), 200

    # ==========================================
    # EXPECTED VALIDATION ERRORS
    # ==========================================

    except ValueError as exc:

        error_code = str(exc)

        error_messages = {
            "APPOINTMENT_NOT_FOUND": (
                404,
                "Appointment not found."
            ),

            "REQUEST_NOT_FOUND": (
                404,
                "Blood request not found."
            ),

            "DONOR_NOT_FOUND": (
                404,
                "Donor profile not found."
            ),

            "NOT_OWNER": (
                403,
                "This appointment does not belong to you."
            ),

            "CANNOT_CANCEL": (
                409,
                "This appointment cannot be cancelled."
            ),

            "REQUEST_NOT_ACTIVE": (
                409,
                "Blood request is no longer accepted."
            ),

            "NOT_ASSIGNED": (
                409,
                "You are not the assigned donor."
            ),

            "APPOINTMENT_MISMATCH": (
                409,
                "Appointment assignment has changed."
            ),

            "REQUEST_MISMATCH": (
                409,
                "Appointment request does not match."
            ),

            "DONOR_RESERVATION_MISMATCH": (
                409,
                "Donor reservation does not match this appointment."
            )
        }

        status_code, message = error_messages.get(
            error_code,
            (400, "Unable to cancel appointment.")
        )

        return jsonify({
            "success": False,
            "message": message
        }), status_code

    # ==========================================
    # UNEXPECTED ERRORS
    # ==========================================

    except Exception:

        current_app.logger.exception(
            "CANCEL APPOINTMENT ERROR"
        )

        return jsonify({
            "success": False,
            "message": "Unable to cancel appointment."
        }), 500

# ---------------- Donor Donation History ----------------

@donor.route("/donation-history")
def donation_history():

    uid = session.get("uid")

    if not session.get("logged_in") or not uid:
        return redirect(url_for("auth.login"))

    if session.get("role") != "donor":
        return redirect(url_for("auth.login"))

    try:
        donor_doc = db.collection("users").document(uid).get()

        if not donor_doc.exists:
            return redirect(url_for("auth.login"))

        donor_data = donor_doc.to_dict() or {}

        history_by_id = {}

        # ------------------------------------------
        # 1. COMPLETED DONATIONS
        # ------------------------------------------

        donations_ref = (
            db.collection("donations")
            .where(
                filter=FieldFilter(
                    "donor_uid",
                    "==",
                    uid
                )
            )
            .stream()
        )

        for doc in donations_ref:

            data = doc.to_dict() or {}

            if str(data.get("status", "")).lower() != "completed":
                continue

            data["id"] = doc.id
            data["history_type"] = "Donation"

            record_key = str(
                data.get("request_id") or doc.id
            )

            history_by_id[record_key] = data

        # ------------------------------------------
        # 2. COMPLETED APPOINTMENTS
        # ------------------------------------------

        appointments_ref = (
            db.collection("appointments")
            .where(
                filter=FieldFilter(
                    "donor_uid",
                    "==",
                    uid
                )
            )
            .stream()
        )

        for doc in appointments_ref:

            data = doc.to_dict() or {}

            if str(data.get("status", "")).lower() != "completed":
                continue

            data["id"] = doc.id
            data["history_type"] = "Appointment"

            record_key = str(
                data.get("request_id") or doc.id
            )

            if record_key not in history_by_id:
                history_by_id[record_key] = data
            else:
                # Fill missing hospital information
                # without replacing the donation record.

                existing = history_by_id[record_key]

                for field in (
                    "hospital_uid",
                    "hospital_id",
                    "hospital_name",
                    "hospital_address",
                    "hospital_location",
                    "location",
                    "appointment_id",
                ):
                    if not existing.get(field) and data.get(field):
                        existing[field] = data[field]

        # ------------------------------------------
        # 3. FETCH MISSING HOSPITAL INFORMATION
        # ------------------------------------------

        hospital_cache = {}
        request_cache = {}

        for record in history_by_id.values():

            request_id = record.get("request_id")

            # Get linked blood request
            request_data = {}

            if request_id:

                if request_id not in request_cache:

                    request_doc = (
                        db.collection("blood_requests")
                        .document(str(request_id))
                        .get()
                    )

                    request_cache[request_id] = (
                        request_doc.to_dict() or {}
                        if request_doc.exists
                        else {}
                    )

                request_data = request_cache[request_id]

            # Fill hospital details from blood request
            for field in (
                "hospital_uid",
                "hospital_id",
                "hospital_name",
                "hospital_address",
                "hospital_location",
            ):
                if not record.get(field) and request_data.get(field):
                    record[field] = request_data[field]

            hospital_uid = (
                record.get("hospital_uid")
                or record.get("hospital_id")
            )

            # Get hospital profile
            hospital_data = {}

            if hospital_uid:

                hospital_uid = str(hospital_uid)

                if hospital_uid not in hospital_cache:

                    hospital_doc = (
                        db.collection("hospitals")
                        .document(hospital_uid)
                        .get()
                    )

                    hospital_cache[hospital_uid] = (
                        hospital_doc.to_dict() or {}
                        if hospital_doc.exists
                        else {}
                    )

                hospital_data = hospital_cache[hospital_uid]

            # Hospital name
            record["hospital_name"] = (
                record.get("hospital_name")
                or hospital_data.get("hospital_name")
                or "Hospital"
            )

            # Hospital address
            hospital_address = (
                record.get("hospital_address")
                or record.get("location")
                or hospital_data.get("address")
                or request_data.get("hospital_address")
                or ""
            )

            record["hospital_address"] = hospital_address

            # Preserve the location field used by HTML
            record["location"] = hospital_address

            # Hospital GPS coordinates
            hospital_location = (
                record.get("hospital_location")
                or hospital_data.get("hospital_location")
                or request_data.get("hospital_location")
                or {}
            )

            if not isinstance(hospital_location, dict):
                hospital_location = {}

            record["hospital_location"] = hospital_location

            # Useful for HTML display
            record["hospital_location_display"] = (
                hospital_address or "Not Available"
            )

        # ------------------------------------------
        # 4. SORT DONATION HISTORY
        # ------------------------------------------

        donation_history = list(history_by_id.values())

        from datetime import datetime, timezone

        def history_sort_key(item):

            value = (
                item.get("completed_at")
                or item.get("date")
                or item.get("appointment_date")
            )

            if isinstance(value, datetime):
                if value.tzinfo is None:
                    value = value.replace(tzinfo=timezone.utc)
                return value.timestamp()

            if isinstance(value, str):
                for fmt in (
                    "%Y-%m-%d",
                    "%d-%m-%Y",
                    "%Y-%m-%d %H:%M:%S",
                ):
                    try:
                        parsed = datetime.strptime(value, fmt)
                        return parsed.replace(
                            tzinfo=timezone.utc
                        ).timestamp()
                    except ValueError:
                        continue

            return 0

        donation_history.sort(
            key=history_sort_key,
            reverse=True
        )

        total_donations = len(donation_history)
        lives_saved = total_donations

        # ------------------------------------------
        # 5. RENDER HISTORY
        # ------------------------------------------

        return render_template(
            "Dashboard/Donor/Donation_History.html",
            name=donor_data.get(
                "full_name",
                session.get("name", "Donor")
            ),
            blood_group=donor_data.get(
                "blood_group",
                "Not Set"
            ),
            total_donations=total_donations,
            lives_saved=lives_saved,
            donation_history=donation_history
        )

    except Exception:
        current_app.logger.exception(
            "DONATION HISTORY ERROR"
        )

        return "Unable to load donation history.", 500
# ---------------- Certificate Download ----------------
@donor.route("/certificates")
def donor_certificates():

    uid = session.get("uid")
    if not session.get("logged_in") or not uid:
        return redirect(url_for("auth.login"))

    if session.get("role") != "donor":
        flash("Unauthorized access.", "danger")
        return redirect(url_for("auth.login"))

    certificates = []

    total_donations = 0
    lives_saved = 0
    blood_group = "Not Set"

    try:

        # -------------------------------
        # DONOR PROFILE
        # -------------------------------

        donor_doc = (
            db.collection("users")
            .document(uid)
            .get()
        )

        if donor_doc.exists:

            donor_data = donor_doc.to_dict() or {}

            blood_group = donor_data.get(
                "blood_group",
                "Not Set"
            )

            completed_donation_docs = (
                db.collection("donations")
                .where(
                    filter=FieldFilter(
                        "donor_uid",
                        "==",
                        uid
                    )
                )
                .where(
                    filter=FieldFilter(
                        "status",
                        "==",
                        "completed"
                    )
                )
                .stream()
            )
            total_donations = sum(1 for _ in completed_donation_docs)
            lives_saved = total_donations


        # -------------------------------
        # CERTIFICATES
        # -------------------------------

        certificate_docs = (
            db.collection("certificates")
            .where(
                filter=FieldFilter(
                    "donor_uid",
                    "==",
                    uid
                )
            )
            .stream()
        )

        for doc in certificate_docs:

            data = doc.to_dict() or {}

            data["id"] = doc.id

            certificates.append(data)


    except Exception as e:

        print(
            "CERTIFICATE PAGE ERROR:",
            str(e)
        )


    return render_template(
        "Dashboard/Donor/Certificates.html",

        name=session.get(
            "name",
            "Donor"
        ),

        profile_photo=session.get(
            "profile_photo"
        ),

        blood_group=blood_group,

        total_donations=total_donations,

        lives_saved=lives_saved,

        certificates=certificates
    )




# ---------------- Download Individual Certificate as PDF ----------------
@donor.route("/certificates/<certificate_id>/download")
def download_donor_certificate(certificate_id):
    """
    Generates a PDF certificate only when the certificate document belongs
    to the currently logged-in donor.
    """
    uid = session.get("uid")
    if not session.get("logged_in") or not uid:
        return redirect(url_for("auth.login"))

    if session.get("role") != "donor":
        flash("Unauthorized access.", "danger")
        return redirect(url_for("auth.login"))

    try:
        certificate_doc = (
            db.collection("certificates")
            .document(certificate_id)
            .get()
        )

        if not certificate_doc.exists:
            flash("Certificate not found.", "danger")
            return redirect(url_for("donor.donor_certificates"))

        certificate = certificate_doc.to_dict() or {}

        # Ownership check prevents downloading another donor's certificate.
        if str(certificate.get("donor_uid", "")) != str(uid):
            flash("You are not allowed to download this certificate.", "danger")
            return redirect(url_for("donor.donor_certificates"))

        # Certificate is valid only when the source donation is completed.
        if str(certificate.get("status", "completed")).lower() != "completed":
            flash("This certificate is not available yet.", "warning")
            return redirect(url_for("donor.donor_certificates"))

        # Import locally so the rest of donor routes can still load if
        # reportlab has not yet been installed.
        from io import BytesIO
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

        donor_doc = db.collection("users").document(uid).get()
        donor_data = donor_doc.to_dict() if donor_doc.exists else {}

        donor_name = (
            certificate.get("donor_name")
            or certificate.get("name")
            or (donor_data or {}).get("full_name")
            or session.get("name")
            or "Blood Donor"
        )
        blood_group = (
            certificate.get("blood_group")
            or (donor_data or {}).get("blood_group")
            or "Not specified"
        )
        hospital_name = (
            certificate.get("hospital_name")
            or certificate.get("hospital")
            or "LifeLink Verified Donation"
        )
        certificate_number = (
            certificate.get("certificate_id")
            or certificate.get("id")
            or certificate_doc.id
        )
        donation_date = (
            certificate.get("date")
            or certificate.get("donation_date")
            or certificate.get("completed_at")
            or certificate.get("created_at")
            or "Date not recorded"
        )

        # Convert Firestore timestamps/datetime values into readable text.
        if hasattr(donation_date, "strftime"):
            donation_date = donation_date.strftime("%d %B %Y")
        elif hasattr(donation_date, "to_datetime"):
            donation_date = donation_date.to_datetime().strftime("%d %B %Y")
        else:
            donation_date = str(donation_date)

        buffer = BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=landscape(A4),
            rightMargin=22 * mm,
            leftMargin=22 * mm,
            topMargin=18 * mm,
            bottomMargin=18 * mm,
            title=f"LifeLink Donation Certificate - {certificate_number}",
            author="LifeLink"
        )

        styles = getSampleStyleSheet()
        title_style = ParagraphStyle(
            "LifeLinkTitle", parent=styles["Title"],
            fontName="Helvetica-Bold", fontSize=27, leading=33,
            alignment=TA_CENTER, textColor=colors.HexColor("#4F46E5"),
            spaceAfter=5
        )
        subtitle_style = ParagraphStyle(
            "LifeLinkSubtitle", parent=styles["Normal"],
            fontSize=12, leading=18, alignment=TA_CENTER,
            textColor=colors.HexColor("#475569")
        )
        heading_style = ParagraphStyle(
            "CertificateHeading", parent=styles["Heading1"],
            fontSize=21, leading=27, alignment=TA_CENTER,
            textColor=colors.HexColor("#0F172A"), spaceBefore=8,
            spaceAfter=15
        )
        body_style = ParagraphStyle(
            "CertificateBody", parent=styles["Normal"],
            fontSize=13, leading=21, alignment=TA_CENTER,
            textColor=colors.HexColor("#334155")
        )
        name_style = ParagraphStyle(
            "DonorName", parent=styles["Heading1"],
            fontSize=25, leading=32, alignment=TA_CENTER,
            textColor=colors.HexColor("#111827"), spaceBefore=4,
            spaceAfter=12
        )
        small_style = ParagraphStyle(
            "CertificateSmall", parent=styles["Normal"],
            fontSize=9, leading=13, alignment=TA_CENTER,
            textColor=colors.HexColor("#64748B")
        )

        story = [
            Paragraph("Sanajivani", title_style),
            Paragraph("A Hybrid AI Based Blood Donor Matching and Emergency Response System", subtitle_style),
            Spacer(1, 8 * mm),
            Paragraph("CERTIFICATE OF BLOOD DONATION", heading_style),
            Paragraph("This certificate is presented to", body_style),
            Spacer(1, 2 * mm),
            Paragraph(donor_name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"), name_style),
            Paragraph(
                "in recognition of a recorded completed blood donation. "
                "Your contribution can help support patients in need.",
                body_style
            ),
            Spacer(1, 7 * mm),
        ]

        details = [
            ["Blood Group", str(blood_group), "Donation Date", str(donation_date)],
            ["Hospital / Centre", str(hospital_name), "Certificate ID", str(certificate_number)]
        ]
        detail_table = Table(details, colWidths=[36*mm, 65*mm, 36*mm, 75*mm], hAlign="CENTER")
        detail_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#EEF2FF")),
            ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#EEF2FF")),
            ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#1E293B")),
            ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
            ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 9),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ]))
        story.extend([
            detail_table,
            Spacer(1, 7 * mm),
            Paragraph("Issued by Sanajivani • Keep this certificate for your records", small_style)
        ])

        def draw_border(canvas, document):
            canvas.saveState()
            width, height = landscape(A4)
            canvas.setStrokeColor(colors.HexColor("#4F46E5"))
            canvas.setLineWidth(2)
            canvas.roundRect(10*mm, 10*mm, width-20*mm, height-20*mm, 5*mm, stroke=1, fill=0)
            canvas.setStrokeColor(colors.HexColor("#C7D2FE"))
            canvas.setLineWidth(0.7)
            canvas.roundRect(13*mm, 13*mm, width-26*mm, height-26*mm, 4*mm, stroke=1, fill=0)
            canvas.restoreState()

        doc.build(story, onFirstPage=draw_border, onLaterPages=draw_border)
        buffer.seek(0)

        from flask import send_file
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(certificate_number))
        return send_file(
            buffer,
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"LifeLink_Certificate_{safe_id}.pdf"
        )

    except ImportError:
        flash("PDF library missing. Install it using: pip install reportlab", "danger")
        return redirect(url_for("donor.donor_certificates"))
    except Exception as e:
        print("CERTIFICATE DOWNLOAD ERROR:", str(e))
        flash("Unable to generate certificate PDF.", "danger")
        return redirect(url_for("donor.donor_certificates"))



    
# ---------------- SAVE USER ----------------

# =====================================================
# HELPER: CHECK IF A VALUE BELONGS TO ANOTHER USER
# =====================================================



def verify_firebase_request_uid(expected_uid=None):
    """Verify the Firebase ID token sent as Authorization: Bearer <token>.

    Never trust a UID supplied only in request JSON. Returns the verified
    Firebase UID, or None when the token is missing/invalid/mismatched.
    """
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None
    token = header.split(" ", 1)[1].strip()
    if not token:
        return None
    try:
        decoded = firebase_auth.verify_id_token(token, check_revoked=True)
        token_uid = str(decoded.get("uid", "")).strip()
        token_email = str(decoded.get("email", "")).strip().lower()
        if not token_uid or (expected_uid and token_uid != str(expected_uid)):
            return None
        # Keep verified token claims available to the caller.
        request.firebase_user = {"uid": token_uid, "email": token_email, "claims": decoded}
        return token_uid
    except Exception as exc:
        print("FIREBASE ID TOKEN VERIFICATION FAILED:", str(exc))
        return None


def registration_verification_error(uid, email, phone):
    """Return a JSON error response unless both custom OTPs match this form."""
    token_user = getattr(request, "firebase_user", {})
    token_email = str(token_user.get("email", "")).strip().lower()
    if token_email and token_email != email:
        return jsonify({"success": False, "message": "Firebase account email does not match."}), 403
    verified_email = str(session.get("verified_email", "")).strip().lower()
    if not session.get("email_verified") or verified_email != email:
        return jsonify({"success": False, "message": "Please verify this email address again."}), 400
    verified_phone = str(session.get("verified_phone", "")).strip()
    if not session.get("phone_verified") or verified_phone != phone:
        return jsonify({"success": False, "message": "Please verify this phone number again."}), 400
    return None

def find_duplicate_user(field, value, uid):
    """
    Returns a duplicate user document if the value belongs
    to a different UID. Otherwise returns None.
    """
    if not value:
        return None

    query = (
        db.collection("users")
        .where(
            filter=FieldFilter(
                field,
                "==",
                value
            )
        )
        .limit(10)
        .stream()
    )

    for doc in query:
        existing_data = doc.to_dict() or {}
        existing_uid = str(
            existing_data.get("uid") or doc.id
        ).strip()

        if existing_uid != uid:
            return doc

    return None


# =====================================================
# SAVE USER
# =====================================================

@donor.route("/save-user", methods=["POST"])
def save_user():
    """Save/update the authenticated donor registration draft."""
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({"success": False, "message": "Invalid request data."}), 400

        uid = str(data.get("uid", "")).strip()
        email = str(data.get("email", "")).strip().lower()
        phone = str(data.get("phone", "")).strip()
        aadhaar = str(data.get("aadhaar_number", "")).strip()
        if not uid or not email:
            return jsonify({"success": False, "message": "Firebase UID and email are required."}), 400

        verified_uid = verify_firebase_request_uid(uid)
        if not verified_uid:
            return jsonify({"success": False, "message": "Valid Firebase login token is required."}), 401
        verification_error = registration_verification_error(uid, email, phone)
        if verification_error:
            return verification_error

        if phone and (not phone.isdigit() or len(phone) != 10 or phone[0] not in "6789"):
            return jsonify({"success": False, "message": "Enter a valid Indian 10-digit phone number."}), 400
        if aadhaar and (not aadhaar.isdigit() or len(aadhaar) != 12):
            return jsonify({"success": False, "message": "Enter a valid 12-digit Aadhaar format."}), 400

        user_ref = db.collection("users").document(uid)
        existing_user = user_ref.get()
        if existing_user.exists:
            existing_data = existing_user.to_dict() or {}
            if str(existing_data.get("email", "")).strip().lower() != email:
                return jsonify({"success": False, "message": "This Firebase account is linked to a different email."}), 409

        for field, value, message in [
            ("email", email, "Email already registered."),
            ("phone", phone, "Phone number already registered."),
            ("aadhaar_number", aadhaar, "Aadhaar already registered."),
        ]:
            if value and find_duplicate_user(field, value, uid):
                return jsonify({"success": False, "message": message}), 409

        user_data = {
            "uid": uid,
            "full_name": str(data.get("full_name", "")).strip(),
            "email": email,
            "phone": phone,
            "aadhaar_number": aadhaar,
            "birth_date": data.get("birth_date"),
            "age": data.get("age"),
            "weight": data.get("weight"),
            "gender": data.get("gender"),
            "address": str(data.get("address", "")).strip(),
            "blood_group": data.get("blood_group"),
            "role": "donor",
            "status": "active",
            "availability_status": "Available",
            "registration_submitted": True,
            "email_verified": True,
            "phone_verified": True,
            # Aadhaar format validation is NOT UIDAI identity verification.
            "aadhaar_format_valid": bool(aadhaar),
            "updated_at": india_time
        }
        if not existing_user.exists:
            user_data["created_at"] = india_time
        user_ref.set(user_data, merge=True)
        return jsonify({"success": True, "message": "Registration saved successfully.", "uid": uid, "already_registered": existing_user.exists}), 200
    except Exception as e:
        print("SAVE USER ERROR:", str(e))
        return jsonify({"success": False, "message": "Server error while saving user."}), 500


# =====================================================
# GET USER
# =====================================================

@donor.route("/get-user/<uid>", methods=["GET"])
def get_user(uid):
    """Return only non-sensitive profile fields to the account owner."""
    token_uid = verify_firebase_request_uid(uid)
    session_uid = str(session.get("uid", ""))
    if token_uid != uid and not (session.get("logged_in") and session_uid == uid):
        return jsonify({"success": False, "message": "Authentication required."}), 401
    try:
        doc = db.collection("users").document(uid).get()
        if not doc.exists:
            return jsonify({"success": False, "message": "User not found."}), 404
        raw = doc.to_dict() or {}
        safe_fields = (
            "uid", "full_name", "email", "phone", "birth_date", "age",
            "weight", "gender", "address", "state", "district", "city",
            "area", "pincode", "blood_group", "role", "status",
            "availability_status", "profile_photo"
        )
        user_data = {key: raw[key] for key in safe_fields if key in raw}
        user_data.setdefault("uid", doc.id)
        return jsonify({"success": True, "user": user_data}), 200
    except Exception as e:
        print("GET USER ERROR:", str(e))
        return jsonify({"success": False, "message": "Could not retrieve user."}), 500


# =====================================================
# SUBMIT DONOR REGISTRATION
# =====================================================


@donor.route("/submit-registration", methods=["POST"])
def submit_registration():
    """
    Finalize donor registration.

    - Verify Firebase authentication
    - Load registration draft by authenticated UID
    - Decrypt Aadhaar on server
    - Verify email and phone OTP
    - Validate donor details
    - Check duplicate registration
    - Save user in Firestore
    - Delete temporary draft after successful save
    """

    try:
        # ------------------------------------------
        # 1. REQUEST VALIDATION
        # ------------------------------------------
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({
                "success": False,
                "message": "Invalid JSON request."
            }), 400

        uid = str(data.get("uid") or "").strip()

        if not uid:
            return jsonify({
                "success": False,
                "message": "Firebase UID is required."
            }), 400

        # ------------------------------------------
        # 2. VERIFY FIREBASE TOKEN
        # ------------------------------------------
        verified_uid = verify_firebase_request_uid(uid)

        if not verified_uid:
            return jsonify({
                "success": False,
                "message": "Valid Firebase login token is required."
            }), 401

        # ------------------------------------------
        # 3. LOAD AUTHENTICATED DRAFT
        # ------------------------------------------
        decoded = donor_draft_auth()

        if not decoded or decoded.get("uid") != uid:
            return jsonify({
                "success": False,
                "message": "Firebase authentication mismatch."
            }), 401

        try:
            draft = donor_draft_load_verified(decoded)

        except PermissionError:
            return jsonify({
                "success": False,
                "message": "Registration draft account mismatch."
            }), 403

        except ValueError as error:
            return jsonify({
                "success": False,
                "message": str(error)
            }), 410

        # Use server-side draft values, not submitted
        # frontend profile fields.
        email = str(
            draft.get("email") or ""
        ).strip().lower()

        phone = str(
            draft.get("phone") or ""
        ).strip()

        if not email:
            return jsonify({
                "success": False,
                "message": "Draft email is missing."
            }), 400

        # ------------------------------------------
        # 4. VERIFY EMAIL AND PHONE OTP
        # ------------------------------------------
        verification_error = registration_verification_error(
            uid,
            email,
            phone
        )

        if verification_error:
            return verification_error

        # ------------------------------------------
        # 5. PHONE VALIDATION
        # ------------------------------------------
        if not re.fullmatch(r"[6-9]\d{9}", phone):
            return jsonify({
                "success": False,
                "message": "Enter a valid Indian 10-digit phone number."
            }), 400

        # ------------------------------------------
        # 6. DECRYPT AADHAAR FROM DRAFT
        # ------------------------------------------
        try:
            aadhaar = donor_draft_decrypt_aadhaar(
                draft
            )

        except ValueError as error:
            return jsonify({
                "success": False,
                "message": str(error)
            }), 400

        # Format validation only.
        # This is NOT official UIDAI verification.
        if not re.fullmatch(r"\d{12}", aadhaar):
            return jsonify({
                "success": False,
                "message": "Invalid Aadhaar format."
            }), 400

        # ------------------------------------------
        # 7. PERSONAL DETAILS VALIDATION
        # ------------------------------------------
        full_name = str(
            draft.get("full_name") or ""
        ).strip()

        birth_date = str(
            draft.get("birth_date") or ""
        ).strip()

        gender = str(
            draft.get("gender") or ""
        ).strip()

        blood_group = str(
            draft.get("blood_group") or ""
        ).strip().upper()

        if not full_name or len(full_name) > 100:
            return jsonify({
                "success": False,
                "message": "Enter a valid full name."
            }), 400

        if blood_group not in {
            "A+", "A-", "B+", "B-",
            "AB+", "AB-", "O+", "O-"
        }:
            return jsonify({
                "success": False,
                "message": "Select a valid blood group."
            }), 400

        if gender not in {
            "Male", "Female", "Other"
        }:
            return jsonify({
                "success": False,
                "message": "Select a valid gender."
            }), 400

        # ------------------------------------------
        # 8. DATE OF BIRTH / AGE VALIDATION
        # ------------------------------------------
        try:
            dob = date.fromisoformat(birth_date)

        except (TypeError, ValueError):
            return jsonify({
                "success": False,
                "message": "Invalid date of birth."
            }), 400

        today = datetime.now(
            timezone.utc
        ).date()

        if dob > today:
            return jsonify({
                "success": False,
                "message": "Date of birth cannot be in the future."
            }), 400

        age = (
            today.year - dob.year
            - (
                (today.month, today.day)
                < (dob.month, dob.day)
            )
        )

        if age < 18:
            return jsonify({
                "success": False,
                "message": "Donor must be at least 18 years old."
            }), 400

        # ------------------------------------------
        # 9. WEIGHT VALIDATION
        # ------------------------------------------
        try:
            weight = float(
                draft.get("weight")
            )

        except (TypeError, ValueError):
            return jsonify({
                "success": False,
                "message": "Enter a valid weight."
            }), 400

        if (
            not math.isfinite(weight)
            or weight <= 0
            or weight > 500
        ):
            return jsonify({
                "success": False,
                "message": "Enter a valid weight between 0 and 500 kg."
            }), 400

        # ------------------------------------------
        # 10. ADDRESS VALIDATION
        # ------------------------------------------
        state = str(
            draft.get("state") or ""
        ).strip()

        district = str(
            draft.get("district") or ""
        ).strip()

        city = str(
            draft.get("city") or district
        ).strip()

        area = str(
            draft.get("area") or ""
        ).strip()

        pincode = str(
            draft.get("pincode") or ""
        ).strip()

        if not state or not district or not area:
            return jsonify({
                "success": False,
                "message": "Complete home address is required."
            }), 400

        if not re.fullmatch(r"\d{6}", pincode):
            return jsonify({
                "success": False,
                "message": "Enter a valid 6-digit pincode."
            }), 400

        # ------------------------------------------
        # 11. HOME GPS VALIDATION
        # ------------------------------------------
        home_location = draft.get(
            "home_location"
        )

        if not isinstance(home_location, dict):
            return jsonify({
                "success": False,
                "message": "Home GPS location is required."
            }), 400

        try:
            latitude = float(
                home_location.get("latitude")
            )

            longitude = float(
                home_location.get("longitude")
            )

            accuracy = float(
                home_location.get("accuracy")
            )

        except (TypeError, ValueError):
            return jsonify({
                "success": False,
                "message": "Invalid home GPS coordinates."
            }), 400

        if (
            not math.isfinite(latitude)
            or not math.isfinite(longitude)
            or not math.isfinite(accuracy)
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
            or accuracy <= 0
        ):
            return jsonify({
                "success": False,
                "message": "Invalid home GPS location."
            }), 400

        verified_location = {
            "latitude": latitude,
            "longitude": longitude,
            "accuracy": accuracy,
            "saved_at": home_location.get(
                "saved_at"
            ),
            "location_type": "home"
        }

        # ------------------------------------------
        # 12. CHECK EXISTING USER
        # ------------------------------------------
        user_ref = db.collection(
            "users"
        ).document(uid)

        existing_user = user_ref.get()

        existing_data = (
            existing_user.to_dict() or {}
            if existing_user.exists
            else {}
        )

        if existing_user.exists:

            existing_email = str(
                existing_data.get("email") or ""
            ).strip().lower()

            if existing_email != email:
                return jsonify({
                    "success": False,
                    "message": (
                        "This Firebase account is already "
                        "registered with different details."
                    )
                }), 409

            if existing_data.get(
                "registration_submitted"
            ) is True:

                # Registration already completed.
                # Remove leftover draft.
                try:
                    donor_draft_reference(
                        uid
                    ).delete()
                except Exception:
                    pass

                return jsonify({
                    "success": True,
                    "message": "This registration already exists.",
                    "uid": uid,
                    "already_registered": True
                }), 200

        # ------------------------------------------
        # 13. DUPLICATE CHECK
        # ------------------------------------------
        duplicate_fields = [
            (
                "email",
                email,
                "This email is already registered."
            ),
            (
                "phone",
                phone,
                "This phone number is already registered."
            ),
            (
                "aadhaar_number",
                aadhaar,
                "This Aadhaar number is already registered."
            )
        ]

        for field, value, message in duplicate_fields:

            if find_duplicate_user(
                field,
                value,
                uid
            ):
                return jsonify({
                    "success": False,
                    "message": message
                }), 409

        # ------------------------------------------
        # 14. BUILD USER DATA
        # ------------------------------------------
        user_data = {
            "uid": uid,
            "full_name": full_name,
            "email": email,
            "phone": phone,

            # Preserves your current users schema.
            # Consider replacing plaintext Aadhaar
            # with a protected identifier later.
            "aadhaar_number": aadhaar,
            "aadhaar_format_valid": True,

            "birth_date": birth_date,
            "age": age,
            "weight": weight,
            "gender": gender,

            "address": str(
                draft.get("address") or ""
            ).strip(),

            "state": state,
            "district": district,
            "city": city,
            "area": area,
            "pincode": pincode,

            "home_location": verified_location,

            "blood_group": blood_group,

            "role": "donor",
            "status": "active",
            "availability_status": "Available",

            "registration_submitted": True,
            "email_verified": True,
            "phone_verified": True,

            # Aadhaar format validation only.
            "aadhaar_verified": False,

            "updated_at": india_time,

            # Avoid claiming official identity verification.
            "is_verified": True
        }

        if not existing_user.exists:
            user_data["created_at"] = (
                india_time
            )

        # ------------------------------------------
        # 15. SAVE FINAL REGISTRATION
        # ------------------------------------------
        user_ref.set(
            user_data,
            merge=True
        )

        # ------------------------------------------
        # 16. DELETE TEMPORARY DRAFT
        # ------------------------------------------
        try:
            donor_draft_reference(
                uid
            ).delete()

        except Exception as cleanup_error:
            print(
                "DRAFT CLEANUP ERROR:",
                str(cleanup_error)
            )

        # ------------------------------------------
        # 17. SET DONOR SESSION
        # ------------------------------------------
        session["uid"] = uid
        session["email"] = email
        session["name"] = full_name
        session["role"] = "donor"

        return jsonify({
            "success": True,
            "message": "Registration submitted successfully.",
            "uid": uid,
            "already_registered": False
        }), 200

    except Exception as error:

        print(
            "SUBMIT REGISTRATION ERROR:",
            str(error)
        )

        return jsonify({
            "success": False,
            "message": "Server error while saving registration."
        }), 500


# ---------------- LOGOUT ----------------

@donor.route("/logout")
def logout():

    session.clear()

    return render_template("auth/login.html")

# ---------------- COMPLETE REGISTRATION ----------------

@donor.route("/complete-registration", methods=["POST"])
def complete_registration():
    # Legacy endpoint was unauthenticated and allowed arbitrary UID writes.
    # Keep the URL temporarily for old clients, but refuse unsafe writes.
    return jsonify({
        "success": False,
        "message": "This legacy endpoint is disabled. Use /donor/submit-registration with a Firebase ID token."
    }), 410


# ---------------- Camp Notifications ----------------

def _camp_date_sort_value(value):
    """Return a sortable value for common Firestore camp date formats."""
    if value is None:
        return "9999-12-31"

    # Firestore Timestamp / Python datetime
    if hasattr(value, "timestamp"):
        try:
            return datetime.fromtimestamp(value.timestamp(), timezone.utc).isoformat()
        except Exception:
            pass

    # Date strings such as 2026-12-31 sort correctly as text.
    return str(value).strip() or "9999-12-31"


@donor.route("/camp")
def camp_notifications():
    if not session.get("logged_in") or not session.get("uid"):
        return redirect(url_for("auth.login"))

    if session.get("role") != "donor":
        flash("Only donors can view blood camps.", "danger")
        return redirect(url_for("auth.login"))

    try:
        camp_docs = db.collection("blood_camps").stream()
        camps = []

        for doc in camp_docs:
            camp = doc.to_dict() or {}
            camp["id"] = doc.id

            status = str(camp.get("status", "upcoming")).strip().lower()
            # Keep only camps open/visible to donors.
            if status in ("upcoming", "active", "published"):
                camps.append(camp)

        camps.sort(key=lambda item: _camp_date_sort_value(item.get("camp_date") or item.get("date")))

        return render_template(
            "Dashboard/Donor/Camp_Details.html",
            camps=camps,
            name=session.get("name", "Donor")
        )

    except Exception as e:
        print("CAMP NOTIFICATIONS ERROR:", str(e))
        flash("Unable to load camp notifications.", "danger")
        return redirect(url_for("donor.donor_dashboard"))


# ---------------- Camp Details and Registration ----------------


import math
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import quote

from flask import (
    request, session, redirect, url_for,
    flash, render_template, current_app
)
from google.cloud import firestore


@donor.route("/camp/<camp_id>", methods=["GET", "POST"])
def camp_detail(camp_id):

    if not session.get("logged_in") or not session.get("uid"):
        return redirect(url_for("auth.login"))

    if session.get("role") != "donor":
        flash("Only donors can register for a blood camp.", "danger")
        return redirect(url_for("auth.login"))

    uid = session["uid"]

    india_now = datetime.now(
        ZoneInfo("Asia/Kolkata")
    )

    camp_ref = db.collection("blood_camps").document(camp_id)

    registration_ref = (
        db.collection("camp_registrations")
        .document(f"{camp_id}_{uid}")
    )

    try:
        camp_doc = camp_ref.get()

        if not camp_doc.exists:
            flash("Blood camp not found.", "warning")
            return redirect(url_for("donor.camp_notifications"))

        camp = camp_doc.to_dict() or {}
        camp["id"] = camp_doc.id

        camp_status = str(
            camp.get("status", "upcoming")
        ).strip().lower()

        if camp_status not in (
            "upcoming", "active", "published"
        ):
            flash(
                "Registration for this camp is unavailable.",
                "warning"
            )
            return redirect(
                url_for("donor.camp_notifications")
            )

        if not camp.get("visible_to_donors", True):
            flash("This camp is unavailable.", "warning")
            return redirect(
                url_for("donor.camp_notifications")
            )

        # =====================================
        # DATE / TIME
        # =====================================

        camp_date = str(camp.get("camp_date") or "")
        end_time = str(camp.get("end_time") or "")

        try:
            camp_end = datetime.strptime(
                f"{camp_date} {end_time}",
                "%Y-%m-%d %H:%M"
            ).replace(
                tzinfo=ZoneInfo("Asia/Kolkata")
            )
        except ValueError:
            flash("Invalid camp schedule.", "danger")
            return redirect(
                url_for("donor.camp_notifications")
            )

        camp_expired = camp_end <= india_now

        # =====================================
        # GOOGLE MAPS LINKS
        # =====================================

        camp["maps_url"] = None
        camp["directions_url"] = None

        try:
            lat = float(camp["latitude"])
            lng = float(camp["longitude"])

            if (
                math.isfinite(lat)
                and math.isfinite(lng)
                and -90 <= lat <= 90
                and -180 <= lng <= 180
            ):
                coordinates = quote(
                    f"{lat},{lng}", safe=""
                )

                camp["maps_url"] = (
                    "https://www.google.com/maps/search/"
                    "?api=1&query=" + coordinates
                )

                camp["directions_url"] = (
                    "https://www.google.com/maps/dir/"
                    "?api=1&destination=" + coordinates
                )

        except (KeyError, TypeError, ValueError):
            pass

        # =====================================
        # CURRENT REGISTRATION
        # =====================================

        registration_doc = registration_ref.get()
        is_registered = registration_doc.exists

        # =====================================
        # REGISTER DONOR
        # =====================================

        if request.method == "POST":

            if camp_expired:
                flash(
                    "Registration is closed because this camp has ended.",
                    "warning"
                )
                return redirect(
                    url_for("donor.camp_detail", camp_id=camp_id)
                )

            donor_doc = (
                db.collection("users")
                .document(uid)
                .get()
            )

            donor_data = (
                donor_doc.to_dict() or {}
                if donor_doc.exists else {}
            )

            transaction = db.transaction()

            @firestore.transactional
            def register_donor(transaction):

                current_camp_doc = camp_ref.get(
                    transaction=transaction
                )

                current_registration_doc = (
                    registration_ref.get(
                        transaction=transaction
                    )
                )

                if not current_camp_doc.exists:
                    return "not_found"

                current_camp = (
                    current_camp_doc.to_dict() or {}
                )

                if current_registration_doc.exists:
                    return "already_registered"

                if str(
                    current_camp.get("status", "")
                ).lower() not in {
                    "upcoming", "active", "published"
                }:
                    return "closed"

                if not current_camp.get(
                    "visible_to_donors", True
                ):
                    return "closed"

                try:
                    current_end = datetime.strptime(
                        str(current_camp["camp_date"]) + " " +
                        str(current_camp["end_time"]),
                        "%Y-%m-%d %H:%M"
                    ).replace(
                        tzinfo=ZoneInfo("Asia/Kolkata")
                    )
                except (KeyError, ValueError, TypeError):
                    return "closed"

                if current_end <= datetime.now(
                    ZoneInfo("Asia/Kolkata")
                ):
                    return "closed"

                try:
                    max_donors = int(
                        current_camp.get("max_donors", 0)
                    )
                    registered = int(
                        current_camp.get(
                            "registered_donors", 0
                        )
                    )
                except (TypeError, ValueError):
                    return "closed"

                if max_donors <= 0 or registered >= max_donors:
                    return "full"

                now = datetime.now(
                    ZoneInfo("Asia/Kolkata")
                )

                transaction.set(
                    registration_ref,
                    {
                        "camp_id": camp_id,
                        "camp_name": current_camp.get(
                            "camp_name", ""
                        ),
                        "donor_uid": uid,
                        "donor_name": donor_data.get(
                            "full_name",
                            session.get("name", "Donor")
                        ),
                        "donor_phone": donor_data.get(
                            "phone", ""
                        ),
                        "status": "registered",
                        "created_at": now,
                        "updated_at": now
                    }
                )

                transaction.update(
                    camp_ref,
                    {
                        "registered_donors": registered + 1,
                        "updated_at": now
                    }
                )

                return "success"

            result = register_donor(transaction)

            messages = {
                "success": (
                    "Successfully registered for the blood camp.",
                    "success"
                ),
                "already_registered": (
                    "You are already registered for this camp.",
                    "info"
                ),
                "full": (
                    "This camp has reached its maximum donor capacity.",
                    "warning"
                ),
                "closed": (
                    "Registration for this camp is closed.",
                    "warning"
                ),
                "not_found": (
                    "Blood camp not found.",
                    "danger"
                )
            }

            text, category = messages.get(
                result,
                ("Unable to register.", "danger")
            )

            flash(text, category)

            return redirect(
                url_for("donor.camp_detail", camp_id=camp_id)
            )

        # =====================================
        # RENDER DETAILS
        # =====================================

        return render_template(
            "Dashboard/Donor/Camp_Detail.html",
            camp=camp,
            is_registered=is_registered,
            camp_expired=camp_expired,
            name=session.get("name", "Donor")
        )

    except Exception:
        current_app.logger.exception(
            "CAMP REGISTRATION ERROR"
        )

        flash(
            "Unable to process camp registration.",
            "danger"
        )

        return redirect(
            url_for("donor.camp_notifications")
        )


# ---------------- Medical Reassessment ----------------


@donor.route(
    "/medical-reassessment",
    methods=["POST"]
)
def medical_reassessment():

    # ======================================
    # 1. AUTHENTICATION
    # ======================================

    if (
        not session.get("logged_in")
        or session.get("role") != "donor"
        or not session.get("uid")
    ):
        return jsonify({
            "success": False,
            "message": "Donor login required."
        }), 401

    donor_uid = session["uid"]

    # ======================================
    # 2. REQUEST VALIDATION
    # ======================================

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({
            "success": False,
            "message": "Invalid request data."
        }), 400

    answers = data.get("answers")

    if not isinstance(answers, dict):
        return jsonify({
            "success": False,
            "message": "Medical checklist is required."
        }), 400

    required_keys = set(CHECKLIST_KEYS)

    if set(answers.keys()) != required_keys:
        return jsonify({
            "success": False,
            "message": "Please complete all checklist questions."
        }), 400

    for key in CHECKLIST_KEYS:
        if type(answers[key]) is not bool:
            return jsonify({
                "success": False,
                "message": f"Invalid answer for {key}."
            }), 400

    # ======================================
    # 3. EVALUATE MEDICAL DECLARATION
    # ======================================

    try:
        evaluation = evaluate_declaration(answers)

        if isinstance(evaluation, dict):
            result_status = evaluation.get("status")

        elif isinstance(evaluation, (tuple, list)):
            result_status = evaluation[0]

        elif isinstance(evaluation, str):
            result_status = evaluation

        else:
            raise ValueError(
                "Unsupported medical evaluator result."
            )

        allowed_results = {
            "preliminarily_clear",
            "medical_review_required",
            "temporarily_deferred"
        }

        if result_status not in allowed_results:
            raise ValueError(
                "Invalid medical evaluation status."
            )

    except (ValueError, TypeError, IndexError) as exc:
        current_app.logger.warning(
            "Medical declaration evaluation failed: %s",
            str(exc)
        )

        return jsonify({
            "success": False,
            "message": "Unable to evaluate medical checklist."
        }), 400

    # ======================================
    # 4. FIRESTORE REFERENCES
    # ======================================

    donor_ref = (
        db.collection("users")
        .document(donor_uid)
    )

    now = datetime.now(timezone.utc)

    # ======================================
    # 5. FIRESTORE TRANSACTION
    # ======================================

    @firestore.transactional
    def save_medical_assessment(transaction):

        donor_snapshot = donor_ref.get(
            transaction=transaction
        )

        if not donor_snapshot.exists:
            raise ValueError(
                "Donor profile not found."
            )

        donor_data = donor_snapshot.to_dict() or {}

        if donor_data.get("role") != "donor":
            raise PermissionError(
                "Invalid donor account."
            )

        if donor_data.get("status") != "active":
            raise PermissionError(
                "Donor account is not active."
            )

        medical_status = str(
            donor_data.get(
                "medical_eligibility_status"
            ) or "not_assessed"
        ).strip().lower()

        # ==================================
        # FIRST ASSESSMENT OR REASSESSMENT
        # ==================================

        if medical_status == "not_assessed":
            assessment_type = "initial"

        elif medical_status == "reassessment_required":
            assessment_type = "reassessment"

        else:
            raise ValueError(
                "Medical assessment is not currently available."
            )

        # ==================================
        # CHECK COOLDOWN FOR REASSESSMENT
        # ==================================

        if assessment_type == "reassessment":

            next_date = donor_data.get(
                "next_eligible_date"
            )

            if next_date is None:
                raise ValueError(
                    "Next eligible date is missing."
                )

            if isinstance(next_date, str):
                try:
                    next_date = datetime.fromisoformat(
                        next_date.replace("Z", "+00:00")
                    )
                except ValueError:
                    raise ValueError(
                        "Invalid next eligible date."
                    )

            if not isinstance(next_date, datetime):
                raise ValueError(
                    "Invalid next eligible date."
                )

            if next_date.tzinfo is None:
                next_date = next_date.replace(
                    tzinfo=timezone.utc
                )

            if now < next_date:
                raise ValueError(
                    "Donation waiting period is still active."
                )

        # ==================================
        # SAVE ASSESSMENT
        # ==================================

        updates = {
            "medical_eligibility_status": result_status,
            "medical_declaration": answers,
            "medical_screening_completed": True,
            "medical_assessment_type": assessment_type,
            "medical_eligibility_checked_at": now,
            "updated_at": now
        }

        if assessment_type == "initial":
            updates["medical_assessment_at"] = now

        else:
            updates["medical_reassessment_at"] = now

        transaction.update(
            donor_ref,
            updates
        )

        return {
            "status": result_status,
            "assessment_type": assessment_type
        }

    # ======================================
    # 6. EXECUTE TRANSACTION
    # ======================================

    try:
        result = save_medical_assessment(
            db.transaction()
        )

        final_status = result["status"]
        assessment_type = result["assessment_type"]

    except PermissionError as exc:
        return jsonify({
            "success": False,
            "message": str(exc)
        }), 403

    except ValueError as exc:
        return jsonify({
            "success": False,
            "message": str(exc)
        }), 400

    except Exception:
        current_app.logger.exception(
            "Donor medical assessment failed"
        )

        return jsonify({
            "success": False,
            "message": (
                "Unable to complete medical assessment."
            )
        }), 500

    # ======================================
    # 7. DELETE OLD REASSESSMENT NOTIFICATIONS
    # ======================================

    deleted_notifications = 0

    if assessment_type == "reassessment":
        try:
            deleted_notifications = (
                delete_reassessment_notifications(
                    donor_uid
                )
            )

        except Exception:
            current_app.logger.exception(
                "Failed to delete reassessment reminders"
            )

    # ======================================
    # 8. RESPONSE MESSAGES
    # ======================================

    messages = {
        "preliminarily_clear": (
            "Your medical declaration was submitted "
            "successfully. You passed the preliminary "
            "checklist. Final eligibility requires "
            "hospital medical screening."
        ),

        "medical_review_required": (
            "Your medical declaration requires review "
            "by authorized medical staff. You cannot "
            "receive new donor invitations at this time."
        ),

        "temporarily_deferred": (
            "Your declaration indicates a temporary "
            "medical deferral. Please follow medical "
            "guidance before donating."
        )
    }

    return jsonify({
        "success": True,
        "status": final_status,
        "assessment_type": assessment_type,
        "message": messages[final_status],
        "notifications_deleted": deleted_notifications
    }), 200

# ---------------- DELETE OUTDATED REASSESSMENT NOTIFICATIONS ----------------


def delete_reassessment_notifications(donor_uid):
    donor_ref = db.collection("users").document(donor_uid)
    donor_snapshot = donor_ref.get()

    if not donor_snapshot.exists:
        return 0

    donor_data = donor_snapshot.to_dict() or {}

    medical_status = str(
        donor_data.get("medical_eligibility_status") or ""
    ).strip().lower()

    # Only after reassessment has been completed.
    completed_statuses = {
        "preliminarily_clear",
        "eligible",
        "medical_review_required",
        "temporarily_deferred"
    }

    if medical_status not in completed_statuses:
        return 0

    if not donor_data.get("medical_reassessment_at"):
        return 0

    deleted_ids = set()

    for field in ("donor_uid", "user_uid"):
        query = (
            db.collection("notifications")
            .where(
                filter=FieldFilter(
                    field, "==", donor_uid
                )
            )
        )

        for snapshot in query.stream():
            if snapshot.id in deleted_ids:
                continue

            data = snapshot.to_dict() or {}

            title = str(
                data.get("title") or ""
            ).strip().lower()

            message = str(
                data.get("message") or ""
            ).strip().lower()

            event = str(
                data.get("event") or ""
            ).strip().lower()

            is_reminder = (
                (
                    title == "donation cooldown completed"
                    and "medical reassessment" in message
                )
                or (
                    event == "cooldown_completed"
                    and data.get("requires_reassessment") is True
                )
                or (
                    snapshot.id.startswith(
                        f"cooldown_complete_{donor_uid}_"
                    )
                    and "medical reassessment" in message
                )
            )

            if not is_reminder:
                continue

            snapshot.reference.delete()
            deleted_ids.add(snapshot.id)

    return len(deleted_ids)



## ---------------- SEND EMAIL OTP ----------------
@donor.route("/send-email-otp", methods=["POST"])
def send_email_otp():
    data = request.get_json(silent=True) or {}
    email_value = str(data.get("email", "")).strip().lower()
    if not email_value or len(email_value) > 254 or "@" not in email_value:
        return jsonify({"success": False, "message": "Enter a valid email address."}), 400
    otp = str(random.randint(100000, 999999))
    session["email_otp"] = otp
    session["email_for_otp"] = email_value
    session["email_verified"] = False
    session.pop("verified_email", None)
    print("EMAIL OTP (DEVELOPMENT ONLY):", email_value, otp)
    return jsonify({"success": True, "message": "OTP generated for development testing."}), 200


@donor.route("/verify-email-otp", methods=["POST"])
def verify_email_otp():
    data = request.get_json(silent=True) or {}
    email_value = str(data.get("email", "")).strip().lower()
    otp = str(data.get("otp", "")).strip()
    saved_otp = str(session.get("email_otp", ""))
    saved_email = str(session.get("email_for_otp", "")).strip().lower()
    if not saved_otp:
        return jsonify({"success": False, "message": "OTP expired or not generated."}), 400
    if email_value != saved_email:
        return jsonify({"success": False, "message": "Email does not match."}), 400
    if not otp or otp != saved_otp:
        return jsonify({"success": False, "message": "Invalid OTP."}), 400
    session["email_verified"] = True
    session["verified_email"] = email_value
    session.pop("email_otp", None)
    session.pop("email_for_otp", None)
    return jsonify({"success": True, "message": "Email verified successfully."}), 200

@donor.route("/send-phone-otp", methods=["POST"])
def send_phone_otp():

    data = request.get_json()

    phone = data.get("phone", "").strip()

    # Validate Indian 10-digit number
    if not phone or not phone.isdigit() or len(phone) != 10:
        return jsonify({
            "success": False,
            "message": "Enter a valid 10 digit phone number."
        }), 400

    if phone[0] not in "6789":
        return jsonify({
            "success": False,
            "message": "Enter a valid Indian phone number."
        }), 400


    # A newly requested number must be verified again.
    session["phone_verified"] = False
    session.pop("verified_phone", None)

    # Generate 6 digit OTP
    otp = str(random.randint(100000, 999999))


    # Store OTP temporarily in Flask session
    session["phone_otp"] = otp
    session["phone_otp_phone"] = phone
    session["phone_otp_time"] = time.time()


    # -------------------------------------------------
    # DEVELOPMENT ONLY
    # Print OTP in terminal
    # -------------------------------------------------

    print("=" * 50)
    print("PHONE OTP")
    print("Phone :", phone)
    print("OTP   :", otp)
    print("=" * 50)


    return jsonify({
        "success": True,
        "message": "OTP generated successfully."
    })


# =====================================================
# VERIFY PHONE OTP
# =====================================================

@donor.route("/verify-phone-otp", methods=["POST"])
def verify_phone_otp():

    data = request.get_json()

    phone = data.get("phone", "").strip()
    otp = data.get("otp", "").strip()


    if not phone or not otp:
        return jsonify({
            "success": False,
            "message": "Phone number and OTP are required."
        }), 400


    # Check whether OTP exists
    saved_otp = session.get("phone_otp")
    saved_phone = session.get("phone_otp_phone")
    otp_time = session.get("phone_otp_time")


    if not saved_otp:
        return jsonify({
            "success": False,
            "message": "OTP not found. Please send OTP again."
        }), 400


    # Check phone number
    if saved_phone != phone:
        return jsonify({
            "success": False,
            "message": "Phone number does not match."
        }), 400


    # OTP expires after 5 minutes
    if not otp_time or time.time() - otp_time > 300:

        session.pop("phone_otp", None)
        session.pop("phone_otp_phone", None)
        session.pop("phone_otp_time", None)

        return jsonify({
            "success": False,
            "message": "OTP expired. Please request a new OTP."
        }), 400


    # Check OTP
    if saved_otp != otp:
        return jsonify({
            "success": False,
            "message": "Invalid OTP."
        }), 400


    # -------------------------------------------------
    # OTP VERIFIED
    # -------------------------------------------------

    session["phone_verified"] = True
    session["verified_phone"] = phone


    # Remove OTP after successful verification
    session.pop("phone_otp", None)
    session.pop("phone_otp_phone", None)
    session.pop("phone_otp_time", None)


    return jsonify({
        "success": True,
        "message": "Phone verified successfully."
    })




import os
import re

from datetime import datetime, timedelta, timezone

from flask import request, jsonify
from firebase_admin import auth as firebase_auth
from firebase_admin import firestore
from cryptography.fernet import Fernet, InvalidToken


# Existing donor Blueprint and Firestore db
# must already be initialized in this module.


DRAFT_COLLECTION = "registration_drafts"
DRAFT_DURATION_MINUTES = 30

DONOR_DRAFT_FIELDS = (
    "full_name",
    "phone",
    "birth_date",
    "age",
    "weight",
    "gender",
    "blood_group",
    "state",
    "district",
    "city",
    "area",
    "pincode",
    "home_location",
)


def donor_draft_cipher():
    key = os.environ.get(
        "DONOR_DRAFT_ENCRYPTION_KEY"
    )

    if not key:
        raise RuntimeError(
            "DONOR_DRAFT_ENCRYPTION_KEY is not configured."
        )

    return Fernet(key.encode("utf-8"))


def donor_draft_auth():
    header = request.headers.get(
        "Authorization", ""
    )

    if not header.startswith("Bearer "):
        return None

    token = header[7:].strip()

    if not token:
        return None

    try:
        return firebase_auth.verify_id_token(
            token,
            check_revoked=True
        )
    except Exception:
        return None


def donor_draft_reference(uid):
    return db.collection(
        DRAFT_COLLECTION
    ).document(
        "donor_" + uid
    )


def donor_draft_expired(draft):
    expires_at = draft.get("expires_at")

    if not isinstance(expires_at, datetime):
        return True

    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(
            tzinfo=timezone.utc
        )

    return (
        expires_at <= datetime.now(timezone.utc)
    )


def donor_draft_email(decoded):
    return str(
        decoded.get("email") or ""
    ).strip().lower()


def donor_draft_mask_aadhaar(aadhaar):
    return "XXXX-XXXX-" + aadhaar[-4:]


def donor_draft_decrypt_aadhaar(draft):
    encrypted = draft.get("aadhaar_encrypted")

    if not encrypted:
        raise ValueError(
            "Aadhaar information is missing."
        )

    try:
        aadhaar = donor_draft_cipher().decrypt(
            encrypted.encode("utf-8")
        ).decode("utf-8")

    except InvalidToken:
        raise ValueError(
            "Aadhaar information could not be decrypted."
        )

    if not re.fullmatch(r"\d{12}", aadhaar):
        raise ValueError(
            "Stored Aadhaar format is invalid."
        )

    return aadhaar


def donor_draft_load_verified(decoded):
    uid = decoded["uid"]

    snapshot = donor_draft_reference(uid).get()

    if not snapshot.exists:
        raise ValueError(
            "Registration draft not found."
        )

    draft = snapshot.to_dict() or {}

    if donor_draft_expired(draft):
        raise ValueError(
            "Registration draft expired."
        )

    if (
        draft.get("uid") != uid
        or draft.get("email") != donor_draft_email(decoded)
        or draft.get("role") != "donor"
    ):
        raise PermissionError(
            "Registration draft account mismatch."
        )

    return draft


# =====================================================
# POST - SAVE REGISTRATION DRAFT
# =====================================================

@donor.route(
    "/registration-draft",
    methods=["POST"]
)
def save_donor_draft():

    decoded = donor_draft_auth()

    if not decoded:
        return jsonify({
            "success": False,
            "message": "Invalid or missing Firebase token."
        }), 401

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({
            "success": False,
            "message": "Invalid JSON request."
        }), 400

    uid = decoded["uid"]
    email = donor_draft_email(decoded)

    submitted_email = str(
        data.get("email") or ""
    ).strip().lower()

    if not email or submitted_email != email:
        return jsonify({
            "success": False,
            "message": "Firebase email mismatch."
        }), 403

    aadhaar = str(
        data.get("aadhaar_number") or ""
    ).strip()

    if not re.fullmatch(r"\d{12}", aadhaar):
        return jsonify({
            "success": False,
            "message": "Enter a valid 12-digit Aadhaar number."
        }), 400

    try:
        encrypted_aadhaar = (
            donor_draft_cipher()
            .encrypt(aadhaar.encode("utf-8"))
            .decode("utf-8")
        )

        draft = {
            field: data.get(field)
            for field in DONOR_DRAFT_FIELDS
        }

        draft.update({
            "uid": uid,
            "email": email,
            "role": "donor",

            "aadhaar_encrypted":
                encrypted_aadhaar,

            "aadhaar_last4":
                aadhaar[-4:],

            "email_verified":
                data.get("email_verified") is True,

            "phone_verified":
                data.get("phone_verified") is True,

            "updated_at":
                india_time,

            "expires_at":
                datetime.now(timezone.utc)
                + timedelta(
                    minutes=DRAFT_DURATION_MINUTES
                )
        })

        donor_draft_reference(uid).set(draft)

        return jsonify({
            "success": True,
            "message": "Registration draft saved.",
            "review_url": "/register-review"
        }), 200

    except RuntimeError:
        return jsonify({
            "success": False,
            "message": "Server encryption is not configured."
        }), 500

    except Exception:
        return jsonify({
            "success": False,
            "message": "Unable to save registration draft."
        }), 500


# =====================================================
# GET - LOAD REGISTRATION REVIEW
# =====================================================

@donor.route(
    "/registration-draft",
    methods=["GET"]
)
def get_donor_draft():

    decoded = donor_draft_auth()

    if not decoded:
        return jsonify({
            "success": False,
            "message": "Authentication required."
        }), 401

    try:
        draft = donor_draft_load_verified(decoded)

        safe_data = {
            field: draft.get(field)
            for field in DONOR_DRAFT_FIELDS
        }

        safe_data.update({
            "uid": decoded["uid"],
            "email": donor_draft_email(decoded),
            "role": "donor",

            "aadhaar_masked":
                "XXXX-XXXX-" +
                str(draft.get("aadhaar_last4") or ""),

            "aadhaar_verified":
                bool(draft.get("aadhaar_encrypted")),

            "email_verified":
                draft.get("email_verified") is True,

            "phone_verified":
                draft.get("phone_verified") is True
        })

        return jsonify({
            "success": True,
            "data": safe_data
        }), 200

    except PermissionError as error:
        return jsonify({
            "success": False,
            "message": str(error)
        }), 403

    except ValueError as error:
        return jsonify({
            "success": False,
            "message": str(error)
        }), 404

    except Exception:
        return jsonify({
            "success": False,
            "message": "Unable to retrieve registration draft."
        }), 500


# =====================================================
# DELETE - REMOVE REGISTRATION DRAFT
# =====================================================

@donor.route(
    "/registration-draft",
    methods=["DELETE"]
)
def delete_donor_draft():

    decoded = donor_draft_auth()

    if not decoded:
        return jsonify({
            "success": False,
            "message": "Authentication required."
        }), 401

    try:
        donor_draft_reference(
            decoded["uid"]
        ).delete()

        return jsonify({
            "success": True,
            "message": "Draft deleted."
        }), 200

    except Exception:
        return jsonify({
            "success": False,
            "message": "Unable to delete draft."
        }), 500
