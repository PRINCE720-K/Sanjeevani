import smtplib
import math
from datetime import datetime
import email
from datetime import timezone, timedelta
import random
import traceback
import uuid
from zoneinfo import ZoneInfo
from flask import current_app, request, jsonify, session
import time
from flask import Blueprint, render_template, request, jsonify, session,redirect, url_for,flash
from app.extensions import db
from firebase_admin import auth as firebase_auth
from app.hospital import hospital
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from werkzeug.security import check_password_hash
from werkzeug.exceptions import BadRequest
import re
from google.cloud.firestore_v1.base_query import FieldFilter
from urllib.parse import urlparse, parse_qs
import requests
from flask import request, jsonify
from firebase_admin import firestore
import pytz
from app.utils.auth import login_required, role_required
india_tz = pytz.timezone("Asia/Kolkata")
india_time = datetime.now(india_tz)
ist = pytz.timezone('Asia/Kolkata')
now = datetime.now(ist)
from app.ai_ml.request_dispatcher import dispatch_blood_request
from app.utils.medical_eligibility import (add_calendar_months , check_donor_eligibility)
from app.ai_ml.donor_replacement import (
    start_donor_replacement
)


@hospital.route("/logout")
def hospital_logout():
    """Logout from the shared session; no hospital-specific login is defined here."""
    session.clear()
    flash("You have been logged out successfully.", "success")
    return redirect(url_for("auth.login"))


@hospital.route("/dashboard")
@login_required
def dashboard():
    """Hospital dashboard using the existing shared login session."""
    uid = session.get("uid")

    if not uid or session.get("role") != "hospital":
        flash("Please login with your hospital account.", "warning")
        return redirect(url_for("auth.login"))

    try:
        # Hospital profile and verification
        hospital_doc = db.collection("hospitals").document(uid).get()

        if not hospital_doc.exists:
            flash("Hospital profile not found.", "danger")
            return redirect(url_for("auth.login"))

        hospital_data = hospital_doc.to_dict() or {}

        if (
            hospital_data.get("status") != "active"
            or not hospital_data.get("is_verified", False)
        ):
            flash(
                "Your hospital account is waiting for admin verification.",
                "warning"
            )
            return redirect(url_for("auth.login"))

        hospital_name = hospital_data.get(
            "hospital_name", session.get("hospital_name", "Hospital")
        )
        email_address = hospital_data.get(
            "email", session.get("email", "")
        )

        session["name"] = hospital_name
        session["hospital_name"] = hospital_name
        session["email"] = email_address
        session["logged_in"] = True

        # --------------------------------------------------
        # BLOOD REQUESTS
        # --------------------------------------------------
        request_map = {}

        for field in ("hospital_id", "hospital_uid"):
            for doc in db.collection("blood_requests").where(
                filter=FieldFilter(
                    field,
                    "==",
                    uid
                )
            ).stream():
                item = doc.to_dict() or {}
                item["id"] = doc.id
                request_map[doc.id] = item

        all_requests = list(request_map.values())

        all_requests.sort(
            key=lambda item: str(
                item.get("created_at")
                or item.get("updated_at")
                or ""
            ),
            reverse=True
        )

        active_statuses = {
            "pending",
            "searching",
            "notified",
            "accepted",
            "donor_arrived",
            "health_check",
            "in_progress",
            "processing"
        }

        active_requests = sum(
            1 for item in all_requests
            if str(item.get("status", "pending")).strip().lower()
            in active_statuses
        )

        recent_requests = all_requests[:10]

        # --------------------------------------------------
        # AVAILABLE DONORS
        # --------------------------------------------------
        available_donors = 0

        for doc in db.collection("users").where(
            filter=FieldFilter(
                "role",
                "==",
                "donor"
            )
        ).stream():
            donor = doc.to_dict() or {}

            if (
                donor.get("status") == "active"
                and donor.get("is_verified") is True
                and donor.get("donor_status", "Available") == "Available"
            ):
                available_donors += 1

        # --------------------------------------------------
        # APPOINTMENTS: COUNT ONLY ONGOING APPOINTMENTS
        # --------------------------------------------------
        appointment_map = {}

        for field in ("hospital_id", "hospital_uid"):
            for doc in db.collection("appointments").where(
                filter=FieldFilter(
                    field,
                    "==",
                    uid
                )
            ).stream():
                appointment = doc.to_dict() or {}
                appointment["id"] = doc.id
                appointment_map[doc.id] = appointment

        processing_statuses = {
            "accepted",
            "donor_arrived",
            "health_check",
            "in_progress",
            "processing"
        }

        appointments_count = sum(
            1 for appointment in appointment_map.values()
            if str(
                appointment.get("status", "")
            ).strip().lower() in processing_statuses
        )

        # --------------------------------------------------
        # BLOOD BANK COUNT
        # --------------------------------------------------
        blood_bank_ids = set()

        try:
            for doc in db.collection("blood_banks").stream():
                data = doc.to_dict() or {}

                if (
                    data.get("status", "active") == "active"
                    and data.get("is_verified", True) is True
                ):
                    blood_bank_ids.add(doc.id)

        except Exception as exc:
            print("BLOOD BANK COLLECTION COUNT ERROR:", str(exc))

        try:
            for doc in db.collection("users").where(
                filter=FieldFilter(
                    "role",
                    "==",
                    "blood_bank"
                )
            ).stream():
                data = doc.to_dict() or {}

                if (
                    data.get("status", "active") == "active"
                    and data.get("is_verified", True) is True
                ):
                    blood_bank_ids.add(doc.id)

        except Exception as exc:
            print("BLOOD BANK USER COUNT ERROR:", str(exc))

        blood_banks_count = len(blood_bank_ids)

        # --------------------------------------------------
        # BLOOD INVENTORY
        # --------------------------------------------------
        blood_units = 0

        try:
            for doc in db.collection("blood_inventory").where(
                filter=FieldFilter(
                    "hospital_id",
                    "==",
                    uid
                )
            ).stream():
                inventory = doc.to_dict() or {}
                blood_units += int(inventory.get("units", 0) or 0)

        except Exception as exc:
            print("BLOOD INVENTORY ERROR:", str(exc))

        # --------------------------------------------------
        # COMPLETED DONATION HISTORY
        # --------------------------------------------------
        donation_map = {}

        for field in ("hospital_uid", "hospital_id"):
            try:
                for doc in db.collection("donations").where(
                    filter=FieldFilter(
                        field,
                        "==",
                        uid
                    )   
                ).stream():
                    item = doc.to_dict() or {}
                    item["id"] = doc.id
                    donation_map[doc.id] = item

            except Exception as exc:
                print(
                    "DONATION HISTORY QUERY ERROR:",
                    field,
                    str(exc)
                )

        donation_history = list(donation_map.values())

        donation_history.sort(
            key=lambda item: str(
                item.get("completed_at") or item.get("date") or ""
            ),
            reverse=True
        )

        donation_history = donation_history[:10]

        # --------------------------------------------------
        # NOTIFICATIONS
        # --------------------------------------------------
        notifications = []

        try:
            for doc in db.collection("notifications").where(
                filter=FieldFilter(
                    "user_id",
                    "==",
                    uid
                )
            ).stream():
                item = doc.to_dict() or {}
                item["id"] = doc.id
                notifications.append(item)

        except Exception as exc:
            print("NOTIFICATION ERROR:", str(exc))

        # --------------------------------------------------
        # RENDER DASHBOARD
        # --------------------------------------------------
        return render_template(
            "Dashboard/Hospital/Hospital_Dashboard.html",
            hospital_name=hospital_name,
            name=hospital_name,
            email=email_address,
            uid=uid,
            hospital=hospital_data,
            profile_photo=hospital_data.get("profile_photo", ""),
            active_requests=active_requests,
            available_donors=available_donors,
            appointments_count=appointments_count,
            blood_banks_count=blood_banks_count,
            blood_units=blood_units,
            recent_requests=recent_requests,
            donation_history=donation_history,
            notifications=notifications
        )

    except Exception as exc:
        print("HOSPITAL DASHBOARD ERROR:", str(exc))
        flash(
            "Unable to load the hospital dashboard. Please try again.",
            "danger"
        )
        return redirect(url_for("auth.login"))




@hospital.route("/blood-requests", methods=["GET", "POST"])
@login_required
def create_blood_request():

    uid = session.get("uid")

    if not uid or session.get("role") != "hospital":
        flash(
            "Please login with your hospital account.",
            "warning"
        )
        return redirect(url_for("auth.login"))

    # ==========================================
    # HOSPITAL PROFILE
    # ==========================================

    hospital_doc = (
        db.collection("hospitals")
        .document(uid)
        .get()
    )

    if not hospital_doc.exists:
        flash("Hospital profile not found.", "danger")
        return redirect(url_for("auth.login"))

    hospital_data = hospital_doc.to_dict() or {}

    if (
        hospital_data.get("status") != "active"
        or hospital_data.get("is_verified") is not True
    ):
        flash(
            "Hospital account is not active or verified yet.",
            "warning"
        )
        return redirect(url_for("hospital.dashboard"))

    if request.method == "GET":
        return render_template(
            "Dashboard/Hospital/Blood_Request.html",
            name=hospital_data.get(
                "hospital_name", "Hospital"
            )
        )

    # ==========================================
    # READ FORM DATA
    # ==========================================

    patient_name = request.form.get(
        "patient_name", ""
    ).strip()

    blood_group = request.form.get(
        "blood_group", ""
    ).strip().upper()

    units_raw = request.form.get(
        "units", ""
    ).strip()

    priority = request.form.get(
        "priority", "Normal"
    ).strip()

    required_date = request.form.get(
        "required_date", ""
    ).strip()

    required_time = request.form.get(
        "required_time", ""
    ).strip()

    patient_condition = request.form.get(
        "patient_condition", "Stable"
    ).strip()

    notes = request.form.get(
        "notes", ""
    ).strip()

    # ==========================================
    # VALIDATE PATIENT DETAILS
    # ==========================================

    if not patient_name:
        flash("Patient name is required.", "danger")
        return redirect(
            url_for("hospital.create_blood_request")
        )

    valid_groups = {
        "A+", "A-", "B+", "B-",
        "AB+", "AB-", "O+", "O-"
    }

    if blood_group not in valid_groups:
        flash("Invalid blood group.", "danger")
        return redirect(
            url_for("hospital.create_blood_request")
        )

    try:
        units = int(units_raw)

        if units <= 0:
            raise ValueError

    except (TypeError, ValueError):
        flash(
            "Blood units must be a positive whole number.",
            "danger"
        )
        return redirect(
            url_for("hospital.create_blood_request")
        )

    # ==========================================
    # VALIDATE PRIORITY
    # ==========================================

    valid_priorities = {
        "normal": "Normal",
        "urgent": "Urgent",
        "critical": "Critical",
        "emergency": "Emergency"
    }

    priority_key = priority.lower()

    if priority_key not in valid_priorities:
        flash("Invalid request priority.", "danger")
        return redirect(
            url_for("hospital.create_blood_request")
        )

    priority = valid_priorities[priority_key]

    # ==========================================
    # HOSPITAL REQUIRED DATE & TIME
    # ==========================================

    india_tz = ZoneInfo("Asia/Kolkata")

    now_utc = datetime.now(timezone.utc)
    now_india = now_utc.astimezone(india_tz)

    try:
        required_datetime_local = datetime.strptime(
            f"{required_date} {required_time}",
            "%Y-%m-%d %H:%M"
        ).replace(tzinfo=india_tz)

        required_datetime_utc = (
            required_datetime_local.astimezone(
                timezone.utc
            )
        )

    except ValueError:
        flash(
            "Please enter a valid required date and time.",
            "danger"
        )
        return redirect(
            url_for("hospital.create_blood_request")
        )

    if required_datetime_utc <= now_utc:
        flash(
            "Required date and time must be in the future.",
            "danger"
        )
        return redirect(
            url_for("hospital.create_blood_request")
        )

    # ==========================================
    # INITIAL BLOOD REQUEST DATA
    # ==========================================

    request_data = {

        # --------------------------------------
        # HOSPITAL DETAILS
        # --------------------------------------

        "hospital_id": uid,
        "hospital_uid": uid,

        "hospital_name": hospital_data.get(
            "hospital_name", "Hospital"
        ),

        "hospital_address": hospital_data.get(
            "address", ""
        ),

        "hospital_email": hospital_data.get(
            "email", ""
        ),

        # --------------------------------------
        # PATIENT DETAILS
        # --------------------------------------

        "patient_name": patient_name,
        "blood_group": blood_group,
        "units": units,
        "priority": priority,
        "patient_condition": patient_condition,
        "notes": notes,

        # --------------------------------------
        # REQUIRED DATE AND TIME
        # --------------------------------------

        "required_date": required_date,
        "required_time": required_time,
        "required_datetime": required_datetime_utc,
        "deadline_status": "active",

        # --------------------------------------
        # OVERALL REQUEST STATUS
        # --------------------------------------

        "status": "pending",
        "donation_completed": False,

        # ======================================
        # BLOOD BANK MATCHING
        # ======================================

        # First search Blood Banks.
        # Donor search starts only after
        # all eligible banks are exhausted.

        "routing_stage": "blood_bank",

        "blood_bank_checked": False,
        "blood_bank_available": False,

        # Current Blood Bank
        "assigned_blood_bank_uid": None,
        "blood_bank_uid": None,

        "assigned_blood_bank_name": None,
        "assigned_blood_bank_distance_km": None,

        # Assignment tracking
        "assignment_status": "searching",
        "current_assignment_id": None,
        "assigned_at": None,

        # Dispatcher sets deadline after
        # selecting a Blood Bank.
        "response_deadline": None,
        "blood_bank_response": None,

        # Prevent assigning the same bank again
        "tried_blood_bank_uids": [],

        # Banks that rejected the request
        "rejected_blood_bank_uids": [],

        # Banks that did not respond in time
        "timed_out_blood_bank_uids": [],

        # ======================================
        # AI DONOR MATCHING
        # ======================================

        "donor_search_started": False,
        "donor_search_started_at": None,
        "donor_search_status": "not_started",

        # Zone 0 = search not started
        "current_donor_zone": 0,
        "donor_search_radius_km": 0,

        # Donor response
        "donor_accepted": False,
        "accepted_donor_uid": None,

        "assigned_donor_name": None,
        "assigned_donor_phone": None,

        # ======================================
        # TIMESTAMPS
        # ======================================

        "created_at": now_india,

        "created_timestamp": now_india.strftime(
            "%I:%M %p"
        ),

        "updated_at": now_india
    }

    # ==========================================
    # SAVE BLOOD REQUEST TO FIRESTORE
    # ==========================================

    try:
        request_ref = (
            db.collection("blood_requests")
            .document()
        )

        request_data["request_id"] = request_ref.id

        request_ref.set(request_data)

        print(
            "BLOOD REQUEST CREATED:",
            request_ref.id
        )

    except Exception as exc:

        print(
            "CREATE BLOOD REQUEST ERROR:",
            repr(exc)
        )

        flash(
            "Unable to create blood request.",
            "danger"
        )

        return redirect(
            url_for("hospital.create_blood_request")
        )

    # ==========================================
    # RUN AUTOMATIC BLOOD REQUEST DISPATCHER
    # ==========================================

    try:
        dispatch_result = dispatch_blood_request(
            request_ref.id
        )

        dispatch_status = dispatch_result.get("status")

        print(
            "BLOOD REQUEST DISPATCH:",
            request_ref.id,
            dispatch_result
        )

        # --------------------------------------
        # CASE 1: BLOOD BANK ASSIGNED
        # --------------------------------------

        if dispatch_status == "assigned":

            bank = (
                dispatch_result.get("blood_bank")
                or {}
            )

            bank_name = bank.get(
                "blood_bank_name",
                "Blood Bank"
            )

            flash(
                "Blood request created successfully. "
                f"Assigned to {bank_name}. "
                "Waiting for Blood Bank response "
                "(maximum 1 hour).",
                "success"
            )

        # --------------------------------------
        # CASE 2: DONOR SEARCH
        # --------------------------------------

        elif dispatch_status in {
            "donor_search_pending",
            "restart_pending",
            "active",
            "searching",
            "notified"
        }:

            flash(
                "Blood request created successfully. "
                "No eligible Blood Bank is available. "
                "AI donor matching has started "
                "or is pending.",
                "warning"
            )

        # --------------------------------------
        # CASE 3: DISPATCH FAILED
        # --------------------------------------

        elif dispatch_status == "error":

            flash(
                "Blood request was saved, but "
                "automatic matching failed. "
                "The request needs to be retried.",
                "warning"
            )

        # --------------------------------------
        # CASE 4: OTHER STATUS
        # --------------------------------------

        else:

            flash(
                "Blood request created successfully. "
                f"Dispatch status: {dispatch_status}.",
                "info"
            )

    except Exception as exc:

        print(
            "AI DISPATCH CALL ERROR:",
            repr(exc)
        )

        flash(
            "Blood request saved successfully, "
            "but automatic matching could not complete.",
            "warning"
        )

    # ==========================================
    # REDIRECT TO REQUEST DETAILS
    # ==========================================

    return redirect(
        url_for(
            "hospital.view_blood_request",
            request_id=request_ref.id
        )
    )


@hospital.route("/search-donors")
def search_donors():

    # ==========================================
    # CHECK LOGIN
    # ==========================================

    if not session.get("logged_in"):
        flash("Please login first.", "warning")
        return redirect(url_for("auth.login"))

    # ==========================================
    # CHECK ROLE
    # ==========================================

    if session.get("role") != "hospital":
        flash("Unauthorized access.", "danger")
        return redirect(url_for("auth.login"))

    try:

        # ==========================================
        # GET FILTERS
        # ==========================================

        blood_group = request.args.get(
            "blood_group",
            ""
        ).strip()

        city = request.args.get(
            "city",
            ""
        ).strip()

        # ==========================================
        # GET ALL DONORS
        # ==========================================

        donors = []

        donor_docs = db.collection(
            "users"
        ).stream()

        for doc in donor_docs:

            donor = doc.to_dict() or {}

            # --------------------------------------
            # ONLY DONOR
            # --------------------------------------

            if donor.get("role") != "donor":
                continue

            # --------------------------------------
            # ONLY VERIFIED + ACTIVE DONORS
            # --------------------------------------

            if donor.get("status") != "active":
                continue

            if not donor.get("is_verified", False):
                continue

            # --------------------------------------
            # BLOOD GROUP FILTER
            # --------------------------------------

            if blood_group:

                if donor.get("blood_group", "").lower() != blood_group.lower():
                    continue

            # --------------------------------------
            # CITY FILTER
            # --------------------------------------

            donor_city = donor.get(
                "city",
                donor.get("address", "")
            )

            if city:

                if city.lower() not in str(
                    donor_city
                ).lower():

                    continue

            # --------------------------------------
            # ADD UID
            # --------------------------------------

            donor["uid"] = doc.id

            donors.append(donor)

        # ==========================================
        # RENDER PAGE
        # ==========================================

        return render_template(
            "Dashboard/Hospital/Search_Donors.html",
            donors=donors,
            blood_group=blood_group,
            city=city,
            name=session.get("name")
        )

    except Exception as e:

        print(
            "SEARCH DONORS ERROR:",
            str(e)
        )

        flash(
            "Unable to search donors.",
            "danger"
        )

        return redirect(
            url_for("hospital.dashboard")
        )


# =====================================================
# HOSPITAL: VIEW ACTIVE APPOINTMENTS + DONOR PROFILE
# =====================================================
@hospital.route("/appointments")
def appointments():

    if not session.get("logged_in"):
        flash("Please login first.", "warning")
        return redirect(url_for("auth.login"))

    if session.get("role") != "hospital":
        flash("Access denied.", "danger")
        return redirect(url_for("auth.login"))

    hospital_uid = session.get("uid")

    if not hospital_uid:
        flash("Hospital session expired.", "warning")
        return redirect(url_for("auth.login"))

    # Only these statuses appear in Active Appointments.
    active_statuses = {
        "pending",
        "accepted",
        "donor_arrived",
        "health_check",
        "in_progress"
    }

    try:
        appointments_map = {}

        # Support both fields for older appointment documents.
        for field in ("hospital_uid", "hospital_id"):
            docs = (
                db.collection("appointments")
                .where(
                    filter=FieldFilter(
                        field,
                        "==",
                        hospital_uid
                    )
                )
                .stream()
            )

            for doc in docs:
                appointment = doc.to_dict() or {}
                appointment["id"] = doc.id
                appointments_map[doc.id] = appointment

        # Filter out completed, rejected, and cancelled appointments.
        appointments_list = [
            appointment
            for appointment in appointments_map.values()
            if str(
                appointment.get("status", "pending")
            ).strip().lower() in active_statuses
        ]

        # Fetch donor profiles only for active appointments.
        for appointment in appointments_list:
            donor_uid = appointment.get("donor_uid")
            donor_profile = {}

            if donor_uid:
                donor_doc = (
                    db.collection("users")
                    .document(donor_uid)
                    .get()
                )

                if donor_doc.exists:
                    donor_profile = donor_doc.to_dict() or {}

            appointment["donor_profile"] = donor_profile

            # Support both date/time naming styles.
            appointment["date"] = (
                appointment.get("date")
                or appointment.get("appointment_date")
                or ""
            )
            appointment["address"] = (
                appointment.get("address")
                or donor_profile.get("address")
                or ""
            )

            appointment["time"] = (
                appointment.get("time")
                or appointment.get("appointment_time")
                or ""
            )

        appointments_list.sort(
            key=lambda item: str(item.get("date") or ""),
            reverse=True
        )

        return render_template(
            "Dashboard/Hospital/Appointments.html",
            appointments=appointments_list,
            name=session.get("name"),
            hospital_name=session.get(
                "hospital_name",
                session.get("name", "Hospital")
            )
        )

    except Exception as e:
        print("HOSPITAL APPOINTMENTS ERROR:", str(e))
        flash(
            "Unable to load appointments. Please try again.",
            "danger"
        )

        return render_template(
            "Dashboard/Hospital/Appointments.html",
            appointments=[],
            name=session.get("name"),
            hospital_name=session.get(
                "hospital_name",
                session.get("name", "Hospital")
            )
        )






@hospital.route(
    "/appointment/<appointment_id>/status",
    methods=["POST"]
)
def update_appointment_status(appointment_id):

    # ==========================================
    # HOSPITAL LOGIN
    # ==========================================

    if (
        not session.get("logged_in")
        or session.get("role") != "hospital"
        or not session.get("uid")
    ):
        flash("Hospital login required.", "danger")
        return redirect(url_for("auth.login"))

    hospital_uid = session["uid"]

    new_status = request.form.get(
        "status", ""
    ).strip().lower()

    rejection_reason = request.form.get(
        "rejection_reason", ""
    ).strip()

    # ==========================================
    # ALLOWED STATUS TRANSITIONS
    # ==========================================

    allowed_transitions = {
        "pending": {
            "accepted", "rejected", "cancelled"
        },
        "accepted": {
            "donor_arrived", "rejected", "cancelled"
        },
        "donor_arrived": {
            "health_check", "rejected"
        },
        "health_check": {
            "in_progress", "rejected"
        },
        "in_progress": {
            "completed"
        }
    }

    if new_status not in {
        "accepted",
        "donor_arrived",
        "health_check",
        "in_progress",
        "completed",
        "rejected",
        "cancelled"
    }:
        flash("Invalid appointment status.", "warning")
        return redirect(url_for("hospital.appointments"))

    appointment_ref = (
        db.collection("appointments")
        .document(appointment_id)
    )

    try:

        # ======================================
        # INITIAL APPOINTMENT LOOKUP
        # ======================================

        initial = appointment_ref.get()

        if not initial.exists:
            raise ValueError("Appointment not found.")

        appointment = initial.to_dict() or {}

        request_id = (
            appointment.get("request_id")
            or appointment.get("blood_request_id")
        )

        donor_uid = appointment.get("donor_uid")

        if not request_id or not donor_uid:
            raise ValueError(
                "Appointment has missing donor or request."
            )

        # ======================================
        # FIRESTORE REFERENCES
        # ======================================

        request_ref = (
            db.collection("blood_requests")
            .document(request_id)
        )

        donor_ref = (
            db.collection("users")
            .document(donor_uid)
        )

        donation_ref = (
            db.collection("donations")
            .document(appointment_id)
        )

        certificate_ref = (
            db.collection("certificates")
            .document(appointment_id)
        )

        screening_ref = (
            db.collection("donor_screenings")
            .document(f"{request_id}_{donor_uid}")
        )

        # ======================================
        # FIRESTORE TRANSACTION
        # ======================================

        @firestore.transactional
        def update_transaction(transaction):

            # Read all documents before writing.

            ap_snap = appointment_ref.get(
                transaction=transaction
            )

            req_snap = request_ref.get(
                transaction=transaction
            )

            donor_snap = donor_ref.get(
                transaction=transaction
            )

            screening_snap = screening_ref.get(
                transaction=transaction
            )

            if not all((
                ap_snap.exists,
                req_snap.exists,
                donor_snap.exists
            )):
                raise ValueError(
                    "Appointment, request or donor missing."
                )

            ap = ap_snap.to_dict() or {}
            req = req_snap.to_dict() or {}
            donor_data = donor_snap.to_dict() or {}

            screening = (
                screening_snap.to_dict()
                if screening_snap.exists
                else {}
            ) or {}

            # ==================================
            # VERIFY HOSPITAL OWNERSHIP
            # ==================================

            owner = (
                ap.get("hospital_uid")
                or ap.get("hospital_id")
            )

            request_owner = (
                req.get("hospital_uid")
                or req.get("hospital_id")
            )

            if (
                owner != hospital_uid
                or request_owner != hospital_uid
            ):
                raise PermissionError(
                    "You cannot update this appointment."
                )

            # ==================================
            # VERIFY APPOINTMENT ASSIGNMENT
            # ==================================

            if (
                ap.get("donor_uid") != donor_uid
                or (
                    ap.get("request_id")
                    or ap.get("blood_request_id")
                ) != request_id
            ):
                raise ValueError(
                    "Appointment assignment changed."
                )

            if req.get("appointment_id") != appointment_id:
                raise ValueError(
                    "This appointment is no longer active."
                )

            if req.get("accepted_donor_uid") != donor_uid:
                raise ValueError(
                    "This donor is no longer assigned."
                )

            # ==================================
            # VERIFY STATUS TRANSITION
            # ==================================

            current_status = str(
                ap.get("status") or "pending"
            ).strip().lower()

            if new_status not in allowed_transitions.get(
                current_status, set()
            ):
                raise ValueError(
                    f"Invalid transition: "
                    f"{current_status} to {new_status}."
                )

            # ==================================
            # DONATION ELIGIBILITY CHECKS
            # ==================================

            if new_status in {
                "in_progress",
                "completed"
            }:

                screening_outcome = str(
                    ap.get("screening_outcome") or ""
                ).strip().lower()

                if screening_outcome != "passed":
                    raise ValueError(
                        "Hospital medical screening "
                        "must be passed first."
                    )

                if (
                    screening.get("status")
                    != "preliminarily_clear"
                ):
                    raise ValueError(
                        "Donor pre-acceptance checklist "
                        "is missing or not clear."
                    )

            # ==================================
            # TIMESTAMPS
            # ==================================

            now = datetime.now(timezone.utc)

            india_time = now.astimezone(
                ZoneInfo("Asia/Kolkata")
            )

            ap_updates = {
                "status": new_status,
                "updated_at": now,
                "status_updated_by": hospital_uid
            }

            req_updates = {
                "updated_at": now
            }

            # ==================================
            # DONOR ARRIVED
            # ==================================

            if new_status == "donor_arrived":

                ap_updates["arrived_at"] = now

            # ==================================
            # HEALTH CHECK
            # ==================================

            elif new_status == "health_check":

                ap_updates["health_check_started_at"] = now

                # Initial screening state.
                ap_updates["screening_outcome"] = "pending"

            # ==================================
            # START DONATION
            # ==================================

            elif new_status == "in_progress":

                ap_updates["donation_started_at"] = now

                req_updates.update({
                    "status": "in_progress",
                    "donation_started_at": now
                })

            # ==================================
            # REJECT / CANCEL APPOINTMENT
            # ==================================

            elif new_status in {
                "rejected",
                "cancelled"
            }:

                if new_status == "rejected":

                    ap_updates.update({
                        "rejected_at": now,
                        "rejected_by": hospital_uid,
                        "rejection_reason": (
                            rejection_reason
                            or "Donor not approved"
                        )
                    })

                else:

                    ap_updates.update({
                        "cancelled_at": now,
                        "cancelled_by": hospital_uid
                    })

                excluded = list(
                    req.get("excluded_donor_uids") or []
                )

                if donor_uid not in excluded:
                    excluded.append(donor_uid)

                req_updates.update({
                    "status": "pending",

                    "donor_accepted": False,
                    "accepted_donor_uid": None,

                    "assigned_donor_uid": None,
                    "assigned_donor_name": None,
                    "assigned_donor_phone": None,
                    "assigned_donor_email": None,
                    "assigned_donor_blood_group": None,
                    "assigned_donor_distance_km": None,

                    "appointment_id": None,

                    "donor_search_status": "restart_pending",
                    "donor_search_started": False,

                    "assignment_status": "donor_search_pending",

                    "timer_started": False,

                    "medical_screening_status": None,

                    "excluded_donor_uids": excluded,

                    "is_completed": False,
                    "donation_completed": False
                })

            # ==================================
            # COMPLETE DONATION
            # ==================================

            elif new_status == "completed":

                if req.get("donation_completed") is True:
                    raise ValueError(
                        "Donation already completed."
                    )

                # Provisional project cooldown.
                # Actual eligibility must follow
                # applicable clinical standards.

                next_eligible = add_calendar_months(
                    now, 3
                )

                ap_updates["completed_at"] = now

                req_updates.update({
                    "status": "completed",

                    "is_completed": True,
                    "donation_completed": True,

                    "donor_accepted": True,

                    "donor_search_status": "completed",

                    "completed_at": now
                })

                
                # Verify that this appointment still owns the donor assignment.
                if (
                    donor_data.get("active_appointment_id") != appointment_id
                    or donor_data.get("active_request_id") != request_id
                ):
                    raise ValueError(
                        "Donor active assignment does not match this appointment."
                    )

                transaction.update(
                    donor_ref,
                    {
                        # Donor is no longer occupied by an appointment.
                        "availability_status": "available",

                        # Clear completed assignment.
                        "active_appointment_id": None,
                        "active_request_id": None,

                        # Preserve donation history and cooldown.
                        "last_donation_date": now,
                        "next_eligible_date": next_eligible,
                        "medical_eligibility_status": "cooldown",

                        "updated_at": now
                    }
                )


                donor_name = (
                    ap.get("donor_name")
                    or donor_data.get("full_name")
                    or donor_data.get("name")
                    or "Donor"
                )

                hospital_name = (
                    ap.get("hospital_name")
                    or session.get("hospital_name")
                    or session.get("name")
                    or "Hospital"
                )

                blood_group = (
                    ap.get("blood_group")
                    or donor_data.get("blood_group")
                    or ""
                )

                # ==================================
                # DONATION HISTORY
                # ==================================

                transaction.set(
                    donation_ref,
                    {
                        "appointment_id": appointment_id,
                        "request_id": request_id,

                        "donor_uid": donor_uid,
                        "donor_name": donor_name,

                        "hospital_uid": hospital_uid,
                        "hospital_name": hospital_name,

                        "blood_group": blood_group,

                        "date": india_time.strftime(
                            "%Y-%m-%d"
                        ),

                        "status": "completed",
                        "completed_at": now
                    }
                )

                # ==================================
                # DONATION CERTIFICATE
                # ==================================

                transaction.set(
                    certificate_ref,
                    {
                        "certificate_id": appointment_id,
                        "appointment_id": appointment_id,
                        "donation_id": appointment_id,

                        "donor_uid": donor_uid,
                        "donor_name": donor_name,

                        "hospital_uid": hospital_uid,
                        "hospital_name": hospital_name,

                        "blood_group": blood_group,

                        "donation_date": (
                            india_time.strftime("%Y-%m-%d")
                        ),

                        "status": "completed",
                        "created_at": now
                    }
                )

            # ==================================
            # SAVE APPOINTMENT
            # ==================================

            transaction.update(
                appointment_ref,
                ap_updates
            )

            # ==================================
            # SAVE BLOOD REQUEST
            # ==================================

            transaction.update(
                request_ref,
                req_updates
            )

        # ======================================
        # EXECUTE TRANSACTION
        # ======================================

        update_transaction(
            db.transaction()
        )

        # ======================================
        # DONOR REPLACEMENT
        # ======================================

        if new_status in {
            "rejected",
            "cancelled"
        }:

            try:

                replacement_result = start_donor_replacement(
                    request_id
                )

                current_app.logger.info(
                    "Replacement donor search for %s: %s",
                    request_id,
                    replacement_result
                )

            except Exception:

                current_app.logger.exception(
                    "Donor replacement failed for %s",
                    request_id
                )

        # ======================================
        # SUCCESS MESSAGES
        # ======================================

        if new_status in {
            "rejected",
            "cancelled"
        }:

            flash(
                "Appointment closed. Blood request "
                "queued for next donor search.",
                "warning"
            )

        elif new_status == "completed":

            flash(
                "Donation completed successfully. "
                "Certificate and donor cooldown recorded.",
                "success"
            )

        elif new_status == "in_progress":

            flash(
                "Donation started successfully.",
                "success"
            )

        elif new_status == "health_check":

            flash(
                "Health check started. "
                "Please complete hospital medical screening.",
                "info"
            )

        else:

            flash(
                "Appointment status updated successfully.",
                "success"
            )

    except PermissionError as exc:

        flash(
            str(exc),
            "danger"
        )

    except ValueError as exc:

        flash(
            str(exc),
            "warning"
        )

    except Exception:

        current_app.logger.exception(
            "Hospital appointment status update failed"
        )

        flash(
            "Unable to update appointment status.",
            "danger"
        )

    return redirect(
        url_for("hospital.appointments")
    )


# =====================================================
# HOSPITAL: REQUEST HISTORY
# Includes ALL blood requests and ALL appointments.
# =====================================================


@hospital.route("/request-history")
def request_history():
    if (
        not session.get("logged_in")
        or session.get("role") != "hospital"
    ):
        flash("Please login with your hospital account.", "warning")
        return redirect(url_for("auth.login"))

    hospital_uid = session.get("uid")

    if not hospital_uid:
        flash("Hospital session expired.", "warning")
        return redirect(url_for("auth.login"))

    try:
        # Fetch this hospital's records using either ownership field.
        def fetch_records(collection_name):
            records = {}

            for field in ("hospital_uid", "hospital_id"):
                docs = (
                    db.collection(collection_name)
                    .where(filter=FieldFilter(field, "==", hospital_uid))
                    .stream()
                )

                for doc in docs:
                    data = doc.to_dict() or {}
                    data["id"] = doc.id
                    records[doc.id] = data

            return records

        blood_requests = fetch_records("blood_requests")
        appointments = fetch_records("appointments")

        # Index appointments by the original blood request ID.
        appointments_by_request = {}

        for appointment in appointments.values():
            linked_request_id = (
                appointment.get("request_id")
                or appointment.get("blood_request_id")
                or appointment.get("id")
            )
        
            if linked_request_id:
                appointments_by_request[str(linked_request_id)] = appointment

        history = []
        matched_appointment_ids = set()

        
        # Make one combined row for each blood request.
        for request_id, blood_request in blood_requests.items():
            item = dict(blood_request)

            appointment = appointments_by_request.get(str(request_id))

            if appointment:
                matched_appointment_ids.add(appointment["id"])

                # Keep request information, but show the latest
                # appointment status when an appointment exists.
                item["status"] = (
                    appointment.get("status")
                    or blood_request.get("status")
                    or "unknown"
                )

                item["appointment_status"] = appointment.get("status", "")
                item["has_appointment"] = True
                item["appointment_id"] = appointment["id"]

                item["donor_uid"] = appointment.get("donor_uid", "")
                item["donor_name"] = (
                    appointment.get("donor_name", "")
                )

                # Use the appointment's donor details only for
                # the donor, never as the patient's blood group.
                donor_uid = item.get("donor_uid")
                donor_profile = {}

                if donor_uid:
                    donor_doc = (
                        db.collection("users")
                        .document(donor_uid)
                        .get()
                    )

                    if donor_doc.exists:
                        donor_profile = donor_doc.to_dict() or {}

                item["donor_profile"] = donor_profile
            else:
                item["has_appointment"] = False
                item["appointment_status"] = ""
                item["donor_profile"] = {}

            item["record_type"] = "blood_request"

            # Normalize request fields for the template.
            item["date"] = (
                 blood_request.get("date")
                
            )

            item["time"] = (
                blood_request.get("time")
                
            )

            item["units_display"] = (
                blood_request.get("units_required")
                or blood_request.get("units")
                or ""
            )

            item["urgency_display"] = (
                blood_request.get("urgency")
                or blood_request.get("priority")
                or "unknown"
            )

            item["created_display"] = (
                blood_request.get("created_at")
                or blood_request.get("updated_at")
                or ""
            )

            history.append(item)

        # Keep appointments that do not link to a fetched blood
        # request, rather than silently dropping unrelated records.
        for appointment in appointments.values():
            if appointment["id"] in matched_appointment_ids:
                continue

            item = dict(appointment)
            item["record_type"] = "appointment"
            item["has_appointment"] = True

            donor_uid = item.get("donor_uid")
            donor_profile = {}

            if donor_uid:
                donor_doc = (
                    db.collection("users")
                    .document(donor_uid)
                    .get()
                )

                if donor_doc.exists:
                    donor_profile = donor_doc.to_dict() or {}

            item["donor_profile"] = donor_profile
            item["date"] = (
                item.get("date")
                or item.get("appointment_date")
                or ""
            )
            item["time"] = (
                item.get("time")
                or item.get("appointment_time")
                or ""
            )
            item["units_display"] = (
                item.get("units_required")
                or item.get("units")
                or ""
            )
            item["urgency_display"] = (
                item.get("urgency")
                or item.get("priority")
                or "unknown"
            )
            item["created_display"] = (
                item.get("created_at")
                or item.get("updated_at")
                or ""
            )

            history.append(item)

        def sort_key(item):
            value = (
                item.get("created_display")
                or item.get("date")
                or ""
            )

            IST = timezone(timedelta(hours=5, minutes=30))

            if hasattr(value, "timestamp"):
                try:
                    if hasattr(value, "tzinfo") and value.tzinfo is not None:
                        value = value.astimezone(IST)
                    else:
                        # UTC maan kar IST me convert
                        value = value.replace(tzinfo=timezone.utc).astimezone(IST)

                    return value.strftime("%Y-%m-%d %H:%M:%S")
                except (TypeError, ValueError, OSError):
                    pass

            if hasattr(value, "isoformat"):
                try:
                    if hasattr(value, "tzinfo") and value.tzinfo is not None:
                        value = value.astimezone(IST)
                    else:
                        value = value.replace(tzinfo=timezone.utc).astimezone(IST)

                    return value.isoformat()
                except Exception:
                    pass

            return str(value)

        history.sort(key=sort_key, reverse=True)

        rejected_count = sum(
                1 for item in history
                if str(item.get("status", "")).lower() in ["rejected", "declined"]
        )
        return render_template(
            "Dashboard/Hospital/Request_History.html",
            requests=history,
            rejected_count=rejected_count,
            name=session.get("name"),
            hospital_name=session.get(
                "hospital_name",
                session.get("name", "Hospital")
            )
        )

    except Exception as exc:
        print("REQUEST HISTORY ERROR:", str(exc))
        flash("Unable to load request history.", "danger")
        return redirect(url_for("hospital.dashboard"))




@hospital.route("/profile")
def hospital_profile():

    # ==========================================
    # CHECK LOGIN
    # ==========================================

    if not session.get("logged_in"):
        flash("Please login first.", "warning")
        return redirect(url_for("auth.login"))

    # ==========================================
    # CHECK ROLE
    # ==========================================

    if session.get("role") != "hospital":
        flash("Unauthorized access.", "danger")
        return redirect(url_for("auth.login"))

    uid = session.get("uid")

    if not uid:
        flash("Session expired. Please login again.", "warning")
        return redirect(url_for("auth.login"))

    try:

        # ==========================================
        # GET HOSPITAL PROFILE
        # ==========================================

        hospital_ref = db.collection(
            "hospitals"
        ).document(uid)

        hospital_doc = hospital_ref.get()

        if not hospital_doc.exists:

            flash(
                "Hospital profile not found.",
                "danger"
            )

            return redirect(
                url_for("hospital.dashboard")
            )

        hospital_data = hospital_doc.to_dict() or {}

        return render_template(
            "Dashboard/Hospital/Hospital_Profile.html",
            hospital=hospital_data,
            name=hospital_data.get(
                "hospital_name",
                session.get("name", "Hospital")
            )
        )

    except Exception as e:

        print(
            "HOSPITAL PROFILE ERROR:",
            str(e)
        )

        flash(
            "Unable to load hospital profile.",
            "danger"
        )

        return redirect(
            url_for("hospital.dashboard")
        )

@hospital.route("/profile/update", methods=["POST"])
def update_hospital_profile():

    # CHECK LOGIN
    if not session.get("logged_in"):
        return jsonify({
            "success": False,
            "message": "Please login first."
        }), 401

    # CHECK ROLE
    if session.get("role") != "hospital":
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
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({
                "success": False,
                "message": "Invalid data received."
            }), 400

        hospital_ref = db.collection("hospitals").document(uid)
        hospital_doc = hospital_ref.get()

        if not hospital_doc.exists:
            return jsonify({
                "success": False,
                "message": "Hospital profile not found."
            }), 404

        # SAFE FIELDS ONLY
        allowed_fields = {
            "hospital_name",
            "phone",
            "address",
            "city",
            "state",
            "pincode",
            "hospital_type",
            "contact_person"
        }

        update_data = {}

        for field in allowed_fields:
            if field in data:
                value = data[field]

                if not isinstance(value, str):
                    return jsonify({
                        "success": False,
                        "message": f"Invalid value for {field}."
                    }), 400

                value = value.strip()

                if not value:
                    return jsonify({
                        "success": False,
                        "message": f"{field.replace('_', ' ').title()} cannot be empty."
                    }), 400

                update_data[field] = value

        # VALIDATE PHONE
        if "phone" in update_data:
            phone = update_data["phone"]

            if not phone.isdigit() or len(phone) != 10:
                return jsonify({
                    "success": False,
                    "message": "Enter a valid 10-digit phone number."
                }), 400

        # VALIDATE PINCODE
        if "pincode" in update_data:
            pincode = update_data["pincode"]

            if not pincode.isdigit() or len(pincode) != 6:
                return jsonify({
                    "success": False,
                    "message": "Enter a valid 6-digit pincode."
                }), 400

        # VALIDATE HOSPITAL LOCATION
        if "hospital_location" in data:

            location = data["hospital_location"]

            if not isinstance(location, dict):
                return jsonify({
                    "success": False,
                    "message": "Invalid hospital location."
                }), 400

            try:
                latitude = float(location.get("latitude"))
                longitude = float(location.get("longitude"))
            except (TypeError, ValueError):
                return jsonify({
                    "success": False,
                    "message": "Valid latitude and longitude are required."
                }), 400

            if not (-90 <= latitude <= 90):
                return jsonify({
                    "success": False,
                    "message": "Invalid latitude."
                }), 400

            if not (-180 <= longitude <= 180):
                return jsonify({
                    "success": False,
                    "message": "Invalid longitude."
                }), 400

            location_name = location.get("location_name", "")

            if not isinstance(location_name, str):
                return jsonify({
                    "success": False,
                    "message": "Invalid location name."
                }), 400

            update_data["hospital_location"] = {
                "latitude": latitude,
                "longitude": longitude,
                "location_name": location_name.strip()
            }

        if not update_data:
            return jsonify({
                "success": False,
                "message": "No valid profile data provided."
            }), 400

        # UPDATE FIRESTORE
        hospital_ref.update(update_data)

        # UPDATE SESSION
        if "hospital_name" in update_data:
            session["name"] = update_data["hospital_name"]
            session["hospital_name"] = update_data["hospital_name"]

        if "phone" in update_data:
            session["hospital_phone"] = update_data["phone"]

        return jsonify({
            "success": True,
            "message": "Hospital profile updated successfully."
        }), 200

    except Exception as e:
        print("UPDATE HOSPITAL PROFILE ERROR:", str(e))

        return jsonify({
            "success": False,
            "message": "Unable to update hospital profile."
        }), 500




# ----------------- View Blood Request -----------------

@hospital.route("/blood-request/<request_id>")
@login_required
def view_blood_request(request_id):

    if session.get("role") != "hospital":
        flash("Unauthorized access.", "danger")
        return redirect(url_for("auth.login"))

    hospital_uid = session.get("uid")

    if not hospital_uid:
        session.clear()
        flash("Session expired. Please login again.", "warning")
        return redirect(url_for("auth.login"))

    try:
        request_ref = (
            db.collection("blood_requests")
            .document(request_id)
        )

        request_doc = request_ref.get()

        if not request_doc.exists:
            flash("Blood request not found.", "danger")
            return redirect(url_for("hospital.dashboard"))

        request_data = request_doc.to_dict() or {}

        request_hospital_uid = (
            request_data.get("hospital_uid")
            or request_data.get("hospital_id")
        )

        if request_hospital_uid != hospital_uid:
            flash(
                "You are not authorized to view this request.",
                "danger"
            )
            return redirect(url_for("hospital.dashboard"))

        request_data["id"] = request_id

        # --------------------------------------
        # Fetch currently assigned Blood Bank
        # --------------------------------------

        selected_bank = None

        bank_uid = (
            request_data.get("assigned_blood_bank_uid")
            or request_data.get("blood_bank_uid")
        )

        if bank_uid:
            bank_doc = (
                db.collection("blood_banks")
                .document(bank_uid)
                .get()
            )

            if bank_doc.exists:
                bank_data = bank_doc.to_dict() or {}

                selected_bank = {
                    "uid": bank_uid,
                    "name": bank_data.get(
                        "blood_bank_name",
                        "Blood Bank"
                    ),
                    "address": bank_data.get("address", ""),
                    "city": bank_data.get("city", ""),
                    "phone": bank_data.get("phone", ""),
                    "distance_km": request_data.get(
                        "assigned_blood_bank_distance_km"
                    )
                }

        # --------------------------------------
        # Prepare timestamps for JavaScript
        # --------------------------------------

        deadline = request_data.get("response_deadline")

        if hasattr(deadline, "isoformat"):
            request_data["response_deadline"] = (
                deadline.isoformat()
            )

        created_at = request_data.get("created_at")

        if hasattr(created_at, "isoformat"):
            request_data["created_at"] = (
                created_at.isoformat()
            )

        assigned_at = request_data.get("assigned_at")

        if hasattr(assigned_at, "isoformat"):
            request_data["assigned_at"] = (
                assigned_at.isoformat()
            )

        # --------------------------------------
        # Render existing HTML
        # --------------------------------------

        return render_template(
            "Dashboard/Hospital/Hospital_Blood_Request_Details.html",
            blood_request=request_data,
            selected_bank=selected_bank
        )

    except Exception as exc:
        print("VIEW BLOOD REQUEST ERROR:", repr(exc))

        flash(
            "Unable to load blood request.",
            "danger"
        )

        return redirect(url_for("hospital.dashboard"))



# =========================================================
# PREPARE HOSPITAL REGISTRATION
# =========================================================


# @hospital.route("/prepare-registration", methods=["POST"])
# def hospital_prepare_registration():

#     try:
#         data = request.get_json(silent=True) or {}

#         hospital_name = str(data.get("hospital_name") or "").strip()
#         license_number = str(data.get("license_number") or "").strip()
#         email = str(data.get("email") or "").strip().lower()
#         phone = str(data.get("phone") or "").strip()
#         hospital_type = str(data.get("hospital_type") or "").strip()
#         contact_person = str(data.get("contact_person") or "").strip()
#         address = str(data.get("address") or "").strip()

#         hospital_location = data.get("hospital_location") or {}

#         # =====================================
#         # VALIDATE REQUIRED FIELDS
#         # =====================================

#         if not all([
#             hospital_name,
#             license_number,
#             email,
#             phone,
#             hospital_type,
#             contact_person,
#             address
#         ]):
#             return jsonify({
#                 "success": False,
#                 "message": "Please complete all required fields."
#             }), 400

#         # =====================================
#         # VALIDATE MAP COORDINATES
#         # =====================================

#         if not isinstance(hospital_location, dict):
#             return jsonify({
#                 "success": False,
#                 "message": "Invalid hospital location data."
#             }), 400

#         try:
#             latitude = float(hospital_location.get("latitude"))
#             longitude = float(hospital_location.get("longitude"))

#         except (TypeError, ValueError):
#             return jsonify({
#                 "success": False,
#                 "message": "Please select a valid hospital map location."
#             }), 400

#         if not (
#             math.isfinite(latitude)
#             and math.isfinite(longitude)
#             and -90 <= latitude <= 90
#             and -180 <= longitude <= 180
#         ):
#             return jsonify({
#                 "success": False,
#                 "message": "Invalid hospital coordinates."
#             }), 400

#         # =====================================
#         # FIRESTORE COLLECTION
#         # =====================================

#         hospitals_ref = db.collection("hospitals")

#         # =====================================
#         # CHECK DUPLICATE EMAIL
#         # =====================================

#         email_query = (
#             hospitals_ref
#             .where(
#                 filter=FieldFilter(
#                     "email",
#                     "==",
#                     email
#                 )
#             )
#             .limit(1)
#             .get()
#         )

#         if email_query:
#             return jsonify({
#                 "success": False,
#                 "message": "This email is already registered."
#             }), 409

#         # =====================================
#         # CHECK DUPLICATE PHONE
#         # =====================================

#         phone_query = (
#             hospitals_ref
#             .where(
#                 filter=FieldFilter(
#                     "phone",
#                     "==",
#                     phone
#                 )
#             )
#             .limit(1)
#             .get()
#         )

#         if phone_query:
#             return jsonify({
#                 "success": False,
#                 "message": "This phone number is already registered."
#             }), 409

#         # =====================================
#         # CHECK DUPLICATE LICENSE NUMBER
#         # =====================================

#         license_query = (
#             hospitals_ref
#             .where(
#                 filter=FieldFilter(
#                     "license_number",
#                     "==",
#                     license_number
#                 )
#             )
#             .limit(1)
#             .get()
#         )

#         if license_query:
#             return jsonify({
#                 "success": False,
#                 "message": "This hospital license number is already registered."
#             }), 409

#         # =====================================
#         # PREPARE REGISTRATION DATA
#         # =====================================

#         registration_data = {
#             "hospital_name": hospital_name,
#             "license_number": license_number,
#             "hospital_type": hospital_type,
#             "contact_person": contact_person,
#             "email": email,
#             "phone": phone,
#             "address": address,
#             "hospital_location": {
#                 "latitude": latitude,
#                 "longitude": longitude,
#                 "location_name": str(
#                     hospital_location.get("location_name") or ""
#                 ).strip()
#             }
#         }

#         # =====================================
#         # STORE TEMPORARILY IN SESSION
#         # =====================================

#         session["hospital_registration"] = registration_data
#         session.modified = True

#         # =====================================
#         # SUCCESS RESPONSE
#         # =====================================

#         return jsonify({
#             "success": True,
#             "message": "Registration prepared successfully."
#         }), 200

#     except Exception as e:

#         print("HOSPITAL PREPARE ERROR:", str(e))
#         traceback.print_exc()

#         return jsonify({
#             "success": False,
#             "message": "Unable to prepare hospital registration."
#         }), 500


# =========================================================
# GET TEMPORARY HOSPITAL REGISTRATION
# =========================================================

# @hospital.route("/get_registration", methods=["GET"])
# def hospital_get_registration():

#     data = session.get("hospital_registration")

#     if not data:
#         return jsonify({
#             "success": False,
#             "message": "Hospital registration not found."
#         }), 404

#     return jsonify({
#         "success": True,
#         "data": data
#     }), 200


# =========================================================
# FINAL HOSPITAL REGISTRATION SUBMIT
# =========================================================

# @hospital.route("/submit-registration", methods=["POST"])
# def hospital_submit_registration():

#     try:

#         # -------------------------------------------------
#         # 1. VERIFY FIREBASE ID TOKEN
#         # -------------------------------------------------

#         auth_header = request.headers.get("Authorization", "")

#         if not auth_header.startswith("Bearer "):
#             return jsonify({
#                 "success": False,
#                 "message": "Missing Firebase ID token."
#             }), 401

#         id_token = auth_header.split("Bearer ", 1)[1].strip()

#         if not id_token:
#             return jsonify({
#                 "success": False,
#                 "message": "Firebase ID token is empty."
#             }), 401

#         try:
#             decoded_token = firebase_auth.verify_id_token(id_token)
#         except Exception as e:
#             print("Firebase token verification error:", str(e))

#             return jsonify({
#                 "success": False,
#                 "message": "Invalid or expired Firebase ID token."
#             }), 401

#         firebase_uid = decoded_token.get("uid")
#         firebase_email = str(
#             decoded_token.get("email") or ""
#         ).strip().lower()

#         if not firebase_uid or not firebase_email:
#             return jsonify({
#                 "success": False,
#                 "message": "Firebase account information is missing."
#             }), 401

#         # -------------------------------------------------
#         # 2. GET FRONTEND DATA
#         # -------------------------------------------------

#         payload = request.get_json(silent=True) or {}

#         if not payload:
#             return jsonify({
#                 "success": False,
#                 "message": "Registration data is missing."
#             }), 400

#         # -------------------------------------------------
#         # 3. GET HOSPITAL DETAILS
#         # -------------------------------------------------

#         hospital_name = str(
#             payload.get("hospital_name") or ""
#         ).strip()

#         license_number = str(
#             payload.get("license_number") or ""
#         ).strip()

#         hospital_type = str(
#             payload.get("hospital_type") or ""
#         ).strip()

#         contact_person = str(
#             payload.get("contact_person") or ""
#         ).strip()

#         email = str(
#             payload.get("email") or ""
#         ).strip().lower()

#         phone = str(
#             payload.get("phone") or ""
#         ).strip()

#         address = str(
#             payload.get("address") or ""
#         ).strip()

#         # -------------------------------------------------
#         # 4. VALIDATE REQUIRED FIELDS
#         # -------------------------------------------------

#         required_fields = {
#             "Hospital Name": hospital_name,
#             "License Number": license_number,
#             "Hospital Type": hospital_type,
#             "Contact Person": contact_person,
#             "Email": email,
#             "Phone": phone,
#             "Address": address
#         }

#         for field_name, field_value in required_fields.items():

#             if not field_value:
#                 return jsonify({
#                     "success": False,
#                     "message": f"{field_name} is required."
#                 }), 400

# # -------------------------------------------------
# # 5. VERIFY LIFELINK EMAIL OTP
# # -------------------------------------------------

#         if email != firebase_email:
#             return jsonify({
#                 "success": False,
#                 "message": "Email does not match the Firebase account."
#             }), 403

#         # Check server-side OTP verification
#         if session.get("email_verified") is not True:

#             return jsonify({
#                 "success": False,
#                 "message": "Please verify your email using LifeLink OTP."
#             }), 403

#         # Check verified email matches registration email
#         if session.get("verified_email") != email:

#             return jsonify({
#                 "success": False,
#                 "message": "Email OTP verification does not match."
#             }), 403

#         # Verification must be recent (10 minutes)
#         verified_time = session.get("email_verified_time")

#         if not verified_time or time.time() - verified_time > 600:

#             session.pop("email_verified", None)
#             session.pop("verified_email", None)
#             session.pop("email_verified_time", None)

#             return jsonify({
#                 "success": False,
#                 "message": "Email verification expired. Please verify again."
#             }), 403


#         # -------------------------------------------------
#         # 6. GET HOSPITAL LOCATION
#         # -------------------------------------------------

#         hospital_location = payload.get("hospital_location")

#         if not isinstance(hospital_location, dict):
#             return jsonify({
#                 "success": False,
#                 "message": "Hospital location is required."
#             }), 400

#         try:
#             latitude = float(hospital_location.get("latitude"))
#             longitude = float(hospital_location.get("longitude"))
#         except (TypeError, ValueError):
#             return jsonify({
#                 "success": False,
#                 "message": "Invalid hospital coordinates."
#             }), 400

#         if not (-90 <= latitude <= 90):
#             return jsonify({
#                 "success": False,
#                 "message": "Invalid latitude."
#             }), 400

#         if not (-180 <= longitude <= 180):
#             return jsonify({
#                 "success": False,
#                 "message": "Invalid longitude."
#             }), 400

#         location_name = str(
#             hospital_location.get("location_name") or ""
#         ).strip()

#         # -------------------------------------------------
#         # 7. FIRESTORE COLLECTION
#         # -------------------------------------------------

#         hospitals_ref = db.collection("hospitals")

#         # -------------------------------------------------
#         # 8. CHECK EXISTING FIREBASE UID
#         # -------------------------------------------------

#         existing_hospital = hospitals_ref.document(
#             firebase_uid
#         ).get()

#         if existing_hospital.exists:
#             return jsonify({
#                 "success": False,
#                 "message": "This Firebase account is already registered."
#             }), 409

#         # -------------------------------------------------
#         # 9. CHECK DUPLICATE EMAIL
#         # -------------------------------------------------

#         email_query = (
#             hospitals_ref.where(
#                 filter=FieldFilter(
#                     "email",
#                     "==",
#                     email
#                 )
#             )
#             .limit(1)
#             .get()
#         )

#         if email_query:
#             return jsonify({
#                 "success": False,
#                 "message": "Email already registered."
#             }), 409

#         # -------------------------------------------------
#         # 10. CHECK DUPLICATE PHONE
#         # -------------------------------------------------

#         phone_query = (
#             hospitals_ref.where(
#                 filter=FieldFilter(
#                     "phone",
#                     "==",
#                     phone
#                 )
#             )
#             .limit(1)
#             .get()
#         )

#         if phone_query:
#             return jsonify({
#                 "success": False,
#                 "message": "Phone number already registered."
#             }), 409

#         # -------------------------------------------------
#         # 11. CHECK DUPLICATE LICENSE
#         # -------------------------------------------------

#         license_query = (
#             hospitals_ref
#             .where(
#                 filter=FieldFilter(
#                     "license_number",
#                     "==",
#                     license_number
#                 )
#             )
#             .limit(1)
#             .get()
#         )

#         if license_query:
#             return jsonify({
#                 "success": False,
#                 "message": "Hospital license number already registered."
#             }), 409

#         # -------------------------------------------------
#         # 12. GENERATE USERNAME
#         # -------------------------------------------------

#         username_base = (
#             hospital_name.lower()
#             .replace(" ", "")
#         )

#         username = (
#             f"{username_base}_{str(uuid.uuid4())[:6]}"
#         )

#         # -------------------------------------------------
#         # 13. FINAL HOSPITAL DATA
#         # -------------------------------------------------

#         hospital_data = {

#             "uid": firebase_uid,

#             "role": "hospital",

#             "hospital_name": hospital_name,

#             "license_number": license_number,

#             "hospital_type": hospital_type,

#             "contact_person": contact_person,

#             "email": email,

#             "phone": phone,

#             # Complete hospital address
#             "address": address,

#             # Hospital map coordinates
#             "hospital_location": {
#                 "latitude": latitude,
#                 "longitude": longitude,
#                 "location_name": location_name
#             },

#             "username": username,

#             "status": "pending",

#             "registration_submitted": True,

#             "email_verified": True,

#             # Do not trust a browser-supplied OTP flag.
#             # Set this only after validating OTP on the server.
#             "phone_verified": False,

#             "created_at": time.time()

#         }

#         # -------------------------------------------------
#         # 14. SAVE TO FIRESTORE
#         # -------------------------------------------------

#         hospitals_ref.document(firebase_uid).set(hospital_data)

#         print("========================================")
#         print("HOSPITAL REGISTRATION SUCCESS")
#         print("Firebase UID:", firebase_uid)
#         print("Hospital:", hospital_name)
#         print("Address:", address)
#         print("Location:", latitude, longitude)
#         print("========================================")

#         # Clear temporary registration data
#         session.pop("hospital_registration", None)

#         return jsonify({
#             "success": True,
#             "message": "Hospital registration submitted successfully.",
#             "uid": firebase_uid
#         }), 200

#     except Exception as e:

#         print("\nHOSPITAL FINAL SUBMIT ERROR:")
#         traceback.print_exc()

#         return jsonify({
#             "success": False,
#             "message": "Server error during final submission."
#         }), 500






HOSPITAL_DRAFT_COLLECTION = "registration_drafts"
HOSPITAL_DRAFT_SECONDS = 30 * 60


def hospital_draft_error(message, status=400):
    return jsonify({
        "success": False,
        "message": message
    }), status


def hospital_authenticated_user():
    header = request.headers.get("Authorization", "")

    if not header.startswith("Bearer "):
        raise ValueError("Firebase ID token is missing.")

    token = header[7:].strip()

    if not token:
        raise ValueError("Firebase ID token is empty.")

    return firebase_auth.verify_id_token(
        token,
        check_revoked=True
    )


def hospital_draft_ref(uid):
    # Prefix prevents collisions with donor drafts.
    return db.collection(
        HOSPITAL_DRAFT_COLLECTION
    ).document("hospital_" + uid)


def hospital_validate_data(data, firebase_email):
    fields = [
        "hospital_name",
        "license_number",
        "hospital_type",
        "contact_person",
        "email",
        "phone",
        "address"
    ]

    cleaned = {}

    for field in fields:
        value = data.get(field)

        if not isinstance(value, str) or not value.strip():
            raise ValueError(
                field.replace("_", " ").title() + " is required."
            )

        cleaned[field] = value.strip()

    cleaned["email"] = cleaned["email"].lower()

    if cleaned["email"] != firebase_email:
        raise ValueError(
            "Hospital email does not match Firebase account."
        )

    if not __import__("re").fullmatch(
        r"[6-9]\d{9}", cleaned["phone"]
    ):
        raise ValueError("Enter a valid Indian phone number.")

    if cleaned["hospital_type"] not in (
        "Government", "Private", "Trust"
    ):
        raise ValueError("Invalid hospital type.")

    location = data.get("hospital_location")

    if not isinstance(location, dict):
        raise ValueError("Hospital map location is required.")

    try:
        lat = float(location.get("latitude"))
        lng = float(location.get("longitude"))
    except (ValueError, TypeError):
        raise ValueError("Invalid hospital coordinates.")

    if not (
        math.isfinite(lat)
        and math.isfinite(lng)
        and -90 <= lat <= 90
        and -180 <= lng <= 180
    ):
        raise ValueError("Invalid hospital coordinates.")

    cleaned["hospital_location"] = {
        "latitude": lat,
        "longitude": lng,
        "location_name": str(
            location.get("location_name") or ""
        ).strip()
    }

    return cleaned


def hospital_load_draft(uid):
    snapshot = hospital_draft_ref(uid).get()

    if not snapshot.exists:
        raise ValueError(
            "Hospital registration draft not found."
        )

    draft = snapshot.to_dict() or {}

    if draft.get("uid") != uid:
        raise ValueError("Draft ownership mismatch.")

    if draft.get("role") != "hospital":
        raise ValueError("Invalid registration draft.")

    expires_at = draft.get("expires_at")

    if not isinstance(expires_at, datetime):
        raise ValueError("Draft expiry is missing.")

    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if datetime.now(timezone.utc) >= expires_at:
        hospital_draft_ref(uid).delete()
        raise ValueError(
            "Hospital draft expired. Please register again."
        )

    return draft


def hospital_check_duplicates(data, uid):
    hospitals = db.collection("hospitals")

    existing = hospitals.document(uid).get()

    if existing.exists:
        raise ValueError(
            "This Firebase account is already registered."
        )

    checks = {
        "email": "Email already registered.",
        "phone": "Phone number already registered.",
        "license_number": "Hospital license already registered."
    }

    for field, message in checks.items():
        matches = (
            hospitals
            .where(
                filter=FieldFilter(
                    field, "==", data[field]
                )
            )
            .limit(1)
            .get()
        )

        if matches:
            raise ValueError(message)


# -------------------------------------------
# SAVE HOSPITAL DRAFT
# -------------------------------------------

@hospital.route("/registration-draft", methods=["POST"])
def hospital_save_registration_draft():
    try:
        decoded = hospital_authenticated_user()

        uid = decoded["uid"]
        firebase_email = str(
            decoded.get("email") or ""
        ).strip().lower()

        if not firebase_email:
            return hospital_draft_error(
                "Firebase email is missing.", 401
            )

        payload = request.get_json(silent=True) or {}

        cleaned = hospital_validate_data(
            payload, firebase_email
        )

        hospital_check_duplicates(cleaned, uid)

        now = datetime.now(timezone.utc)

        draft = {
            **cleaned,
            "uid": uid,
            "role": "hospital",
            "created_at": now,
            "expires_at": now + timedelta(
                seconds=HOSPITAL_DRAFT_SECONDS
            )
        }

        hospital_draft_ref(uid).set(draft)

        return jsonify({
            "success": True,
            "message": "Hospital draft saved successfully.",
            "review_url": "/hospital/review"
        }), 200

    except ValueError as exc:
        return hospital_draft_error(str(exc))

    except Exception:
        traceback.print_exc()
        return hospital_draft_error(
            "Unable to save hospital draft.", 500
        )


# -------------------------------------------
# GET HOSPITAL DRAFT
# -------------------------------------------

@hospital.route("/registration-draft", methods=["GET"])
def hospital_get_registration_draft():
    try:
        decoded = hospital_authenticated_user()
        uid = decoded["uid"]

        draft = hospital_load_draft(uid)

        firebase_email = str(
            decoded.get("email") or ""
        ).lower()

        if draft.get("email") != firebase_email:
            return hospital_draft_error(
                "Firebase email mismatch.", 403
            )

        allowed = [
            "hospital_name",
            "license_number",
            "hospital_type",
            "contact_person",
            "email",
            "phone",
            "address",
            "hospital_location"
        ]

        safe_data = {
            field: draft.get(field)
            for field in allowed
        }

        return jsonify({
            "success": True,
            "data": safe_data
        }), 200

    except ValueError as exc:
        return hospital_draft_error(str(exc), 404)

    except Exception:
        traceback.print_exc()
        return hospital_draft_error(
            "Unable to load hospital draft.", 500
        )


# -------------------------------------------
# FINAL HOSPITAL REGISTRATION
# -------------------------------------------

@hospital.route("/submit-registration", methods=["POST"])
def hospital_submit_registration():
    try:
        decoded = hospital_authenticated_user()
        uid = decoded["uid"]

        draft = hospital_load_draft(uid)

        firebase_email = str(
            decoded.get("email") or ""
        ).strip().lower()

        cleaned = hospital_validate_data(
            draft, firebase_email
        )

        hospital_check_duplicates(cleaned, uid)

        # IMPORTANT:
        # Verify hospital email and phone OTP using
        # your existing server-side OTP records here.
        # Never trust frontend verification flags.
        #
        # Existing hospital backend checks:
        # session["email_verified"]
        # session["verified_email"]
        # session["email_verified_time"]
        #
        # Phone OTP verification must also be checked
        # against server-side records before saving.

        if session.get("email_verified") is not True:
            return hospital_draft_error(
                "Please verify hospital email OTP.", 403
            )

        if session.get("verified_email") != cleaned["email"]:
            return hospital_draft_error(
                "Email OTP verification mismatch.", 403
            )

        verified_time = session.get("email_verified_time")

        if (
            not isinstance(verified_time, (int, float))
            or time.time() - verified_time > 600
            or time.time() < verified_time
        ):
            return hospital_draft_error(
                "Email OTP verification expired.", 403
            )

        # Phone verification is intentionally NOT marked
        # verified without a matching server-side check.
        # Integrate your existing phone OTP records here.

        now = datetime.now(timezone.utc)

        hospital_data = {
            **cleaned,
            "uid": uid,
            "role": "hospital",
            "username": (
                cleaned["hospital_name"]
                .lower()
                .replace(" ", "")
                + "_"
                + uuid.uuid4().hex[:6]
            ),
            "status": "pending",
            "registration_submitted": True,
            "email_verified": True,
            "phone_verified": False,
            "created_at": now,
            "updated_at": now
        }

        db.collection("hospitals").document(uid).create(
            hospital_data
        )

        hospital_draft_ref(uid).delete()

        session.pop("hospital_registration", None)

        return jsonify({
            "success": True,
            "message": "Hospital registration submitted successfully.",
            "uid": uid
        }), 200

    except ValueError as exc:
        return hospital_draft_error(str(exc), 400)

    except Exception:
        traceback.print_exc()
        return hospital_draft_error(
            "Unable to submit hospital registration.", 500
        )




# =========================================================
# HOSPITAL REGISTER PAGE
# =========================================================

@hospital.route("/register", methods=["GET"])
def hospital_register():

    return render_template(
        "auth/register_hospital.html"
    )


# =========================================================
# HOSPITAL REVIEW PAGE
# =========================================================

@hospital.route("/review", methods=["GET"])
def hospital_review():

    return render_template(
        "auth/hospital_review.html"
    )



@hospital.route("/resolve-map-link", methods=["POST"])
def resolve_map_link():
    data = request.get_json(silent=True) or {}
    map_url = str(data.get("url", "")).strip()

    if not map_url:
        return jsonify({
            "success": False,
            "message": "Please enter a Google Maps link."
        }), 400

    allowed_hosts = {
        "maps.app.goo.gl",
        "goo.gl",
        "google.com",
        "www.google.com",
        "maps.google.com"
    }

    def valid_google_url(url):
        try:
            parsed = urlparse(url)
            return (
                parsed.scheme == "https"
                and parsed.hostname in allowed_hosts
            )
        except Exception:
            return False

    # Validate the original URL
    if not valid_google_url(map_url):
        return jsonify({
            "success": False,
            "message": "Please enter a valid Google Maps link."
        }), 400

    # Resolve short-link redirects safely
    current_url = map_url

    try:
        with requests.Session() as session:
            for _ in range(6):
                response = session.get(
                    current_url,
                    allow_redirects=False,
                    timeout=10,
                    headers={"User-Agent": "Mozilla/5.0"}
                )

                if response.status_code in (301, 302, 303, 307, 308):
                    next_url = response.headers.get("Location")

                    if not next_url:
                        break

                    from urllib.parse import urljoin
                    current_url = urljoin(current_url, next_url)

                    if not valid_google_url(current_url):
                        return jsonify({
                            "success": False,
                            "message": "Redirected link is not a valid Google Maps link."
                        }), 400

                    continue

                break

        final_url = current_url

        # Extract coordinates from the final URL
        patterns = [
            r"@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)",
            r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)",
            r"[?&](?:q|query|ll)=(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)",
            r"/(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)(?:[/?]|$)"
        ]

        latitude = None
        longitude = None

        for pattern in patterns:
            match = re.search(pattern, final_url)

            if match:
                latitude = float(match.group(1))
                longitude = float(match.group(2))
                break

        # Also check query parameters
        if latitude is None:
            query_params = parse_qs(urlparse(final_url).query)

            for key in ("q", "query", "ll", "center"):
                values = query_params.get(key, [])

                if values:
                    match = re.search(
                        r"(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)",
                        values[0]
                    )

                    if match:
                        latitude = float(match.group(1))
                        longitude = float(match.group(2))
                        break

        if latitude is None or longitude is None:
            return jsonify({
                "success": False,
                "message": "Coordinates could not be found in this Google Maps link."
            }), 422

        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            return jsonify({
                "success": False,
                "message": "Invalid map coordinates."
            }), 422

        return jsonify({
            "success": True,
            "latitude": latitude,
            "longitude": longitude,
            "location_name": "Google Maps Location",
            "resolved_url": final_url
        })

    except requests.RequestException:
        return jsonify({
            "success": False,
            "message": "Unable to open this Google Maps link. Please try again."
        }), 400

    


@hospital.route("/donor/<donor_uid>")
@login_required
@role_required("hospital")
def view_donor(donor_uid):
    donor_doc = db.collection("users").document(donor_uid).get()

    if not donor_doc.exists:
        flash("Donor not found.", "danger")
        return redirect(url_for("hospital.dashboard"))

    donor = donor_doc.to_dict()

    if donor.get("role") != "donor":
        flash("Invalid donor.", "danger")
        return redirect(url_for("hospital.dashboard"))

    return render_template(
        "Dashboard/Hospital/View_Donor.html",
        donor=donor
    )


# =========================================================
# TEMPORARY OTP STORAGE
# =========================================================

hospital_email_otps = {}

hospital_phone_otps = {}

## ---------------- SEND EMAIL OTP ----------------
@hospital.route("/send-email-otp", methods=["POST"])
def send_email_otp():

    data = request.get_json(silent=True) or {}

    email = str(data.get("email") or "").strip().lower()

    if not email:
        return jsonify({
            "success": False,
            "message": "Email is required."
        }), 400

    # Generate 6-digit OTP
    otp = str(random.randint(100000, 999999))

    # Store OTP in Flask session
    session["email_otp"] = otp
    session["email_for_otp"] = email
    session["email_otp_time"] = time.time()

    # Reset previous verification
    session.pop("email_verified", None)
    session.pop("verified_email", None)
    session.pop("email_verified_time", None)

    # Development testing only
    print("=" * 40)
    print("HOSPITAL EMAIL OTP")
    print("Email:", email)
    print("OTP:", otp)
    print("=" * 40)

    return jsonify({
        "success": True,
        "message": "OTP generated successfully."
    }), 200

# ---------------- VERIFY EMAIL OTP ----------------

@hospital.route("/verify-email-otp", methods=["POST"])
def verify_email_otp():

    data = request.get_json(silent=True) or {}

    email = str(data.get("email") or "").strip().lower()
    otp = str(data.get("otp") or "").strip()

    saved_otp = session.get("email_otp")
    saved_email = session.get("email_for_otp")
    otp_time = session.get("email_otp_time")

    if not saved_otp:
        return jsonify({
            "success": False,
            "message": "OTP expired or not generated."
        }), 400

    # Check email
    if email != saved_email:
        return jsonify({
            "success": False,
            "message": "Email does not match."
        }), 400

    # OTP expiry: 5 minutes
    if not otp_time or time.time() - otp_time > 300:

        session.pop("email_otp", None)
        session.pop("email_for_otp", None)
        session.pop("email_otp_time", None)

        return jsonify({
            "success": False,
            "message": "OTP expired. Please request a new OTP."
        }), 400

    # Check OTP
    if otp != saved_otp:
        return jsonify({
            "success": False,
            "message": "Invalid OTP."
        }), 400

    # Mark email verified on server-side session
    session["email_verified"] = True
    session["verified_email"] = email
    session["email_verified_time"] = time.time()

    # Remove OTP after successful verification
    session.pop("email_otp", None)
    session.pop("email_for_otp", None)
    session.pop("email_otp_time", None)

    return jsonify({
        "success": True,
        "message": "Email verified successfully."
    }), 200




@hospital.route("/send-phone-otp", methods=["POST"])
def send_phone_otp():

    data = request.get_json(silent=True) or {}

    phone = str(data.get("phone", "")).strip()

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

@hospital.route("/verify-phone-otp", methods=["POST"])
def verify_phone_otp():

    data = request.get_json(silent=True) or {}

    phone = str(data.get("phone", "")).strip()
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


# =========================================================
# HOSPITAL: ACCEPTED DONOR DETAILS (AUTHENTICATED JSON)
# =========================================================
@hospital.route("/blood-request/<request_id>/accepted-donor", methods=["GET"])
@login_required
def accepted_donor_details(request_id):
    hospital_uid = session.get("uid")
    if session.get("role") != "hospital" or not hospital_uid:
        return jsonify({"success": False, "message": "Unauthorized."}), 403

    try:
        request_doc = db.collection("blood_requests").document(request_id).get()
        if not request_doc.exists:
            return jsonify({"success": False, "message": "Blood request not found."}), 404

        blood_request = request_doc.to_dict() or {}
        owner_uid = blood_request.get("hospital_uid") or blood_request.get("hospital_id")
        if owner_uid != hospital_uid:
            return jsonify({"success": False, "message": "Access denied."}), 403

        donor_uid = blood_request.get("accepted_donor_uid")
        if not blood_request.get("donor_accepted") or not donor_uid:
            return jsonify({"success": True, "accepted": False, "donor": None}), 200

        donor_doc = db.collection("users").document(donor_uid).get()
        if not donor_doc.exists:
            return jsonify({"success": False, "message": "Accepted donor profile not found."}), 404

        donor = donor_doc.to_dict() or {}
        if donor.get("role") != "donor":
            return jsonify({"success": False, "message": "Invalid donor profile."}), 409

        # Only share information needed by the assigned hospital.
        public_donor = {
            "uid": donor_uid,
            "name": donor.get("full_name") or donor.get("name") or blood_request.get("assigned_donor_name") or "Donor",
            "blood_group": donor.get("blood_group"),
            "phone": donor.get("phone"),
            "city": donor.get("city"),
            "availability_status": donor.get("availability_status") or donor.get("donor_status"),
        }
        return jsonify({
            "success": True,
            "accepted": True,
            "request_id": request_id,
            "request_status": blood_request.get("status"),
            "donor": public_donor,
        }), 200
    except Exception as exc:
        print("ACCEPTED DONOR DETAILS ERROR:", repr(exc))
        return jsonify({"success": False, "message": "Unable to load donor details."}), 500


# =========================================================
# HOSPITAL: NOTIFICATIONS
# =========================================================
@hospital.route("/notifications", methods=["GET"])
@login_required
def hospital_notifications():
    hospital_uid = session.get("uid")
    if session.get("role") != "hospital" or not hospital_uid:
        return jsonify({"success": False, "message": "Unauthorized."}), 403

    try:
        # The donor acceptance route writes to hospital_notifications.
        records = {}
        for field in ("hospital_uid", "hospital_id"):
            for doc in db.collection("hospital_notifications").where(
                filter=FieldFilter(
                    field,
                    "==",
                    hospital_uid
                )
            ).stream():
                item = doc.to_dict() or {}
                item["id"] = doc.id
                records[doc.id] = item

        notifications = list(records.values())
        notifications.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
        for item in notifications:
            for key, value in list(item.items()):
                if isinstance(value, datetime):
                    item[key] = value.isoformat()
        return jsonify({"success": True, "notifications": notifications[:100]}), 200
    except Exception as exc:
        print("HOSPITAL NOTIFICATIONS ERROR:", repr(exc))
        return jsonify({"success": False, "message": "Unable to load notifications."}), 500


@hospital.route("/notifications/<notification_id>/read", methods=["POST"])
@login_required
def mark_hospital_notification_read(notification_id):
    hospital_uid = session.get("uid")
    if session.get("role") != "hospital" or not hospital_uid:
        return jsonify({"success": False, "message": "Unauthorized."}), 403

    try:
        notification_ref = db.collection("hospital_notifications").document(notification_id)
        @firestore.transactional
        def mark_read(txn):
            snapshot = notification_ref.get(transaction=txn)
            if not snapshot.exists:
                return "not_found"
            data = snapshot.to_dict() or {}
            if (data.get("hospital_uid") or data.get("hospital_id")) != hospital_uid:
                return "forbidden"
            txn.update(notification_ref, {
                "is_read": True,
                "read_at": datetime.now(timezone.utc),
            })
            return "ok"

        result = mark_read(db.transaction())
        if result == "not_found":
            return jsonify({"success": False, "message": "Notification not found."}), 404
        if result == "forbidden":
            return jsonify({"success": False, "message": "Access denied."}), 403
        return jsonify({"success": True, "message": "Notification marked as read."}), 200
    except Exception as exc:
        print("HOSPITAL NOTIFICATION READ ERROR:", repr(exc))
        return jsonify({"success": False, "message": "Unable to update notification."}), 500



@hospital.route(
    "/appointment/<appointment_id>/medical-screening",
    methods=["POST"]
)
@login_required
@role_required("hospital")
def hospital_medical_screening(appointment_id):

    hospital_uid = session.get("uid")
    is_json_request = request.is_json

    # ==========================================
    # RESPONSE HELPER
    # ==========================================

    def respond(success, message, status_code=200, **extra):

        if is_json_request:
            return jsonify({
                "success": success,
                "message": message,
                **extra
            }), status_code

        flash(
            message,
            "success" if success else "warning"
        )

        return redirect(
            url_for("hospital.appointments")
        )

    # ==========================================
    # HOSPITAL AUTHENTICATION
    # ==========================================

    if not hospital_uid:
        return respond(
            False,
            "Hospital session expired. Please log in again.",
            401
        )

    # Separate medical officer session authorization
    # is not used in this prototype.
    #
    # Hospital role, hospital ownership and
    # screening outcome checks remain enforced.

    # ==========================================
    # READ JSON OR HTML FORM
    # ==========================================

    if is_json_request:
        payload = request.get_json(silent=True)
    else:
        payload = request.form.to_dict()

    if not isinstance(payload, dict):
        return respond(
            False,
            "Invalid screening data.",
            400
        )

    outcome = str(
        payload.get("outcome")
        or payload.get("screening_outcome")
        or ""
    ).strip().lower()

    screening_notes = str(
        payload.get("screening_notes")
        or payload.get("notes")
        or ""
    ).strip()

    # ==========================================
    # VALIDATE SCREENING RESULT
    # ==========================================

    allowed_outcomes = {
        "passed",
        "temporarily_deferred",
        "permanently_deferred"
    }

    if outcome not in allowed_outcomes:
        return respond(
            False,
            "Invalid medical screening outcome.",
            400
        )

    if not screening_notes:
        return respond(
            False,
            "Medical screening notes are required.",
            400
        )

    if len(screening_notes) > 2000:
        return respond(
            False,
            "Medical screening notes are too long.",
            400
        )

    # ==========================================
    # FIRESTORE REFERENCES
    # ==========================================

    appointment_ref = (
        db.collection("appointments")
        .document(appointment_id)
    )

    try:

        # ======================================
        # INITIAL APPOINTMENT LOOKUP
        # ======================================

        appointment_doc = appointment_ref.get()

        if not appointment_doc.exists:
            return respond(
                False,
                "Appointment not found.",
                404
            )

        appointment = appointment_doc.to_dict() or {}

        request_id = (
            appointment.get("request_id")
            or appointment.get("blood_request_id")
        )

        donor_uid = appointment.get("donor_uid")

        if not request_id or not donor_uid:
            return respond(
                False,
                "Incomplete appointment.",
                409
            )

        request_ref = (
            db.collection("blood_requests")
            .document(request_id)
        )

        donor_ref = (
            db.collection("users")
            .document(donor_uid)
        )

        # ======================================
        # FIRESTORE TRANSACTION
        # ======================================

        @firestore.transactional
        def save_screening(transaction):

            # All Firestore reads happen before writes.

            ap_doc = appointment_ref.get(
                transaction=transaction
            )

            req_doc = request_ref.get(
                transaction=transaction
            )

            donor_doc = donor_ref.get(
                transaction=transaction
            )

            if not all((
                ap_doc.exists,
                req_doc.exists,
                donor_doc.exists
            )):
                raise ValueError(
                    "Required appointment, request "
                    "or donor record is missing."
                )

            ap = ap_doc.to_dict() or {}
            req = req_doc.to_dict() or {}

            # ==================================
            # VERIFY HOSPITAL OWNERSHIP
            # ==================================

            appointment_owner = (
                ap.get("hospital_uid")
                or ap.get("hospital_id")
            )

            request_owner = (
                req.get("hospital_uid")
                or req.get("hospital_id")
            )

            if (
                appointment_owner != hospital_uid
                or request_owner != hospital_uid
            ):
                raise PermissionError(
                    "You cannot screen this appointment."
                )

            # ==================================
            # VERIFY ACTIVE APPOINTMENT
            # ==================================

            if req.get("appointment_id") != appointment_id:
                raise ValueError(
                    "This appointment is no longer active."
                )

            if (
                ap.get("donor_uid") != donor_uid
                or req.get("accepted_donor_uid") != donor_uid
            ):
                raise ValueError(
                    "Donor assignment has changed."
                )

            if req.get("donation_completed") is True:
                raise ValueError(
                    "Donation already completed."
                )

            # ==================================
            # VERIFY HEALTH CHECK STATUS
            # ==================================

            current_status = str(
                ap.get("status") or ""
            ).strip().lower()

            if current_status != "health_check":
                raise ValueError(
                    "Move the appointment to Health Check "
                    "before recording medical screening."
                )

            # ==================================
            # PREVENT DUPLICATE SCREENING
            # ==================================

            previous_outcome = str(
                ap.get("screening_outcome") or "pending"
            ).strip().lower()
    
            if previous_outcome not in {
                "",
                "pending"
            }:
                raise ValueError(
                    "Medical screening has already been completed."
                )

            # ==================================
            # SCREENING TIMESTAMP
            # ==================================

            now = india_time

            # ==================================
            # UPDATE APPOINTMENT
            # ==================================

            appointment_updates = {
                "screening_outcome": outcome,
                "screening_notes": screening_notes,

                # Records the hospital account that
                # entered the result, not the identity
                # of an independently verified doctor.
                "screening_recorded_by_hospital_uid": hospital_uid,

                "screening_completed_at": now,
                "updated_at": now,

                "status": (
                    "health_check"
                    if outcome == "passed"
                    else "rejected"
                )
            }

            if outcome != "passed":

                appointment_updates.update({
                    "rejected_at": now,
                    "rejection_reason": (
                        "Hospital medical screening: "
                        + outcome
                    ),
                    "rejected_by": hospital_uid
                })

            transaction.update(
                appointment_ref,
                appointment_updates
            )

            # ==================================
            # SCREENING PASSED
            # ==================================

            if outcome == "passed":

                transaction.update(
                    request_ref,
                    {
                        "medical_screening_status": "passed",
                        "updated_at": now
                    }
                )

                return {
                    "replacement_required": False,
                    "request_id": request_id
                }

            # ==================================
            # SCREENING DEFERRED
            # ==================================

            excluded = list(
                req.get("excluded_donor_uids") or []
            )

            if donor_uid not in excluded:
                excluded.append(donor_uid)

            # ==================================
            # RESET BLOOD REQUEST
            # ==================================

            transaction.update(
                request_ref,
                {
                    "status": "pending",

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

                    "donor_search_status": "restart_pending",
                    "donor_search_started": False,

                    "assignment_status": "donor_search_pending",

                    "medical_screening_status": outcome,

                    "excluded_donor_uids": excluded,

                    "is_completed": False,
                    "donation_completed": False,

                    "updated_at": now
                }
            )

            # ==================================
            # UPDATE DONOR MEDICAL STATUS
            # ==================================

            transaction.update(
                donor_ref,
                {
                    "medical_eligibility_status": outcome,
                    "medical_review_required": True,
                    "updated_at": now
                }
            )

            return {
                "replacement_required": True,
                "request_id": request_id
            }

        # ======================================
        # EXECUTE TRANSACTION
        # ======================================

        result = save_screening(
            db.transaction()
        )

        # ======================================
        # REPLACEMENT DONOR SEARCH
        # ======================================

        replacement_status = None

        if result["replacement_required"]:

            try:

                replacement_result = start_donor_replacement(
                    request_id
                )

                replacement_status = replacement_result

                current_app.logger.info(
                    "Donor replacement result for %s: %s",
                    request_id,
                    replacement_result
                )

            except Exception:

                current_app.logger.exception(
                    "Replacement dispatch failed "
                    "for request %s",
                    request_id
                )

                replacement_status = "restart_pending"

        # ======================================
        # SUCCESS RESPONSE
        # ======================================

        if outcome == "passed":

            message = (
                "Medical screening passed. "
                "Donation can now be started "
                "after all eligibility checks."
            )

        else:

            message = (
                "Medical screening recorded. "
                "Donation blocked and replacement "
                "donor search requested."
            )

        return respond(
            True,
            message,
            200,
            outcome=outcome,
            request_id=request_id,
            replacement_required=result[
                "replacement_required"
            ],
            donor_search_status=(
                replacement_status
                if isinstance(replacement_status, str)
                else (
                    "restart_pending"
                    if result["replacement_required"]
                    else None
                )
            )
        )

    except PermissionError as exc:

        return respond(
            False,
            str(exc),
            403
        )

    except ValueError as exc:

        return respond(
            False,
            str(exc),
            409
        )

    except Exception:

        current_app.logger.exception(
            "Hospital medical screening failed: %s",
            appointment_id
        )

        return respond(
            False,
            "Unable to save medical screening.",
            500
        )


def refresh_donor_cooldown(donor_uid):
    donor_ref = db.collection("users").document(donor_uid)
    donor_doc = donor_ref.get()

    if not donor_doc.exists:
        return False

    donor = donor_doc.to_dict() or {}

    if donor.get("medical_eligibility_status") != "cooldown":
        return False

    next_date = donor.get("next_eligible_date")

    if not isinstance(next_date, datetime):
        return False

    if next_date.tzinfo is None:
        next_date = next_date.replace(tzinfo=timezone.utc)

    if datetime.now(timezone.utc) < next_date:
        return False

    # Do not override any separate medical restriction.
    if donor.get("medical_review_required"):
        return False

    if donor.get("account_status") == "disabled":
        return False

    donor_ref.update({
        "medical_eligibility_status": "eligible",
        "updated_at": india_time
    })

    return True



@hospital.route(
    "/medical-officer/authorize",
    methods=["POST"]
)
@login_required
@role_required("hospital")
def authorize_medical_officer():

    hospital_uid = session.get("uid")

    officer_uid = session.get(
        "verified_medical_officer_uid"
    )

    # Clear previous authorization
    session.pop("medical_screening_authorized", None)
    session.pop("medical_officer_uid", None)

    if not hospital_uid or not officer_uid:
        return jsonify({
            "success": False,
            "message": (
                "Verified medical officer login required."
            )
        }), 403

    try:
        officer_doc = (
            db.collection("medical_officers")
            .document(officer_uid)
            .get()
        )

        if not officer_doc.exists:
            return jsonify({
                "success": False,
                "message": "Medical officer not registered."
            }), 403

        officer = officer_doc.to_dict() or {}

        if officer.get("hospital_uid") != hospital_uid:
            return jsonify({
                "success": False,
                "message": "Medical officer hospital mismatch."
            }), 403

        if officer.get("is_verified") is not True:
            return jsonify({
                "success": False,
                "message": "Medical officer not verified."
            }), 403

        if officer.get("is_active") is not True:
            return jsonify({
                "success": False,
                "message": "Medical officer account inactive."
            }), 403

        session["medical_screening_authorized"] = True
        session["medical_officer_uid"] = officer_uid

        return jsonify({
            "success": True,
            "message": "Medical officer authorized successfully."
        }), 200

    except Exception:
        current_app.logger.exception(
            "Medical officer authorization failed"
        )

        return jsonify({
            "success": False,
            "message": "Authorization service unavailable."
        }), 500