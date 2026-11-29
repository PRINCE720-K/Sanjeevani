
from flask import (
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
    current_app
)

import pytz
from datetime import datetime

india_tz = pytz.timezone("Asia/Kolkata")
india_time = datetime.now(india_tz)
from flask import current_app
from app.admin import admin
from app.extensions import db
from app.utils.auth import login_required, role_required


# ============================================================
# HELPERS
# ============================================================

def normalize_role(role):
    role = str(role or "").strip().lower()

    if role in ("bloodbank", "blood-bank"):
        return "blood_bank"

    return role


def load_collection(collection_name, default_role=None):
    """
    Load all Firestore documents from a collection.
    Preserve the Firestore document ID for View routes.
    """
    records = []

    for snapshot in db.collection(collection_name).stream():
        data = snapshot.to_dict() or {}

        data["id"] = snapshot.id
        data["uid"] = snapshot.id

        if default_role:
            data["role"] = default_role
        else:
            data["role"] = normalize_role(
                data.get("role", "donor")
            )

        records.append(data)

    return records


def get_profile(collection_name, uid, role=None):
    """
    Fetch a single Firestore profile.
    """
    if not uid:
        return None

    snapshot = (
        db.collection(collection_name)
        .document(uid)
        .get()
    )

    if not snapshot.exists:
        return None

    profile = snapshot.to_dict() or {}

    profile["id"] = snapshot.id
    profile["uid"] = snapshot.id

    if role:
        profile["role"] = role
    else:
        profile["role"] = normalize_role(
            profile.get("role", "donor")
        )

    return profile


def find_profile_collection(uid):
    """
    Find a profile for hospital/blood bank verification.

    Donor profiles are intentionally excluded from
    manual admin approval.
    """

    for collection_name in ("hospitals", "blood_banks"):

        ref = db.collection(collection_name).document(uid)
        snapshot = ref.get()

        if snapshot.exists:
            return collection_name, ref, snapshot

    return None, None, None


def get_verification_redirect(collection_name):
    if collection_name == "hospitals":
        return "admin.manage_hospitals"

    if collection_name == "blood_banks":
        return "admin.blood_banks"

    return "admin.dashboard"


# ============================================================
# ADMIN DASHBOARD
# ============================================================


@admin.route("/dashboard", methods=["GET"])
@login_required
@role_required("admin")
def dashboard():

    try:
        users = load_collection("users")

        hospitals = load_collection(
            "hospitals",
            "hospital"
        )

        blood_banks = load_collection(
            "blood_banks",
            "blood_bank"
        )

        # =====================================
        # DASHBOARD STATISTICS
        # =====================================

        regular_users = [
            user for user in users
            if user.get("role") != "admin"
        ]

        total_users = (
            len(regular_users)
            + len(hospitals)
            + len(blood_banks)
        )

        total_donors = sum(
            1 for user in users
            if user.get("role") == "donor"
        )

        total_hospitals = len(hospitals)
        total_bloodbanks = len(blood_banks)

        # =====================================
        # PENDING VERIFICATION USERS
        # =====================================

        recent_users = []

        for hospital in hospitals:

            status = str(
                hospital.get("status", "pending")
            ).lower()

            if (
                status == "pending"
                and not hospital.get("is_verified", False)
            ):
                recent_users.append(hospital)

        for bank in blood_banks:

            status = str(
                bank.get("status", "pending")
            ).lower()

            if (
                status == "pending"
                and not bank.get("is_verified", False)
            ):
                recent_users.append(bank)

        recent_users = recent_users[-5:]

        # =====================================
        # BUILD HOSPITAL LOOKUP
        # =====================================

        hospital_lookup = {}

        for hospital in hospitals:

            hospital_uid = (
                hospital.get("uid")
                or hospital.get("firebase_uid")
                or hospital.get("id")
            )

            if hospital_uid:
                hospital_lookup[str(hospital_uid)] = hospital

        # =====================================
        # RECENT BLOOD REQUESTS
        # =====================================

        blood_requests = []

        for snapshot in (
            db.collection("blood_requests")
            .limit(10)
            .stream()
        ):
            item = snapshot.to_dict() or {}

            item["id"] = snapshot.id

            hospital_name = str(
                item.get("hospital_name") or ""
            ).strip()

            if not hospital_name:
                hospital_data = item.get("hospital")

                if isinstance(hospital_data, dict):
                    hospital_name = str(
                        hospital_data.get("hospital_name")
                        or hospital_data.get("full_name")
                        or ""
                    ).strip()

            item["hospital_name"] = (
                hospital_name or "Unknown Hospital"
            )

            blood_requests.append(item)
        # =====================================
        # RENDER DASHBOARD
        # =====================================

        return render_template(
            "Dashboard/Admin/admin_dashboard.html",
            total_users=total_users,
            total_donors=total_donors,
            total_hospitals=total_hospitals,
            total_bloodbanks=total_bloodbanks,
            recent_users=recent_users,
            requests=blood_requests,
            name=session.get("name")
        )

    except Exception:

        current_app.logger.exception(
            "Admin dashboard error"
        )

        flash(
            "Unable to load admin dashboard.",
            "danger"
        )

        return render_template(
            "Dashboard/Admin/admin_dashboard.html",
            total_users=0,
            total_donors=0,
            total_hospitals=0,
            total_bloodbanks=0,
            recent_users=[],
            requests=[],
            name=session.get("name")
        ), 500


# ============================================================
# MANAGE USERS
# ============================================================

@admin.route("/manage-users", methods=["GET"])
@login_required
@role_required("admin")
def manage_users():
    users = []

    for doc in db.collection("users").stream():
        user = doc.to_dict() or {}

        user["id"] = doc.id
        user["uid"] = doc.id

        users.append(user)

    return render_template(
        "Dashboard/Admin/manage_users.html",
        users=users
    )

# ============================================================
# VIEW USER
# ============================================================

@admin.route("/view-user/<user_id>", methods=["GET"])
@login_required
@role_required("admin")
def view_user(user_id):
    try:
        doc = db.collection("users").document(user_id).get()

        if not doc.exists:
            flash("User profile not found.", "warning")
            return redirect(url_for("admin.manage_users"))

        user = doc.to_dict() or {}

        user["id"] = doc.id
        user["uid"] = doc.id
        user["role"] = str(
            user.get("role") or "donor"
        ).strip().lower()

        return render_template(
            "Dashboard/Admin/view_user.html",
            user=user,
            role=user["role"],
            back_endpoint="admin.manage_users"
        )

    except Exception:
        current_app.logger.exception(
            "Error loading user profile: %s", user_id
        )

        flash("Unable to load user profile.", "danger")
        return redirect(url_for("admin.manage_users"))
# ============================================================
# MANAGE HOSPITALS
# ============================================================

@admin.route("/manage-hospitals", methods=["GET"])
@login_required
@role_required("admin")
def manage_hospitals():

    try:
        hospitals = load_collection(
            "hospitals",
            "hospital"
        )

        return render_template(
            "Dashboard/Admin/hospitals.html",
            hospitals=hospitals
        )

    except Exception:
        current_app.logger.exception(
            "Manage hospitals error"
        )

        flash(
            "Unable to load hospitals.",
            "danger"
        )

        return render_template(
            "Dashboard/Admin/hospitals.html",
            hospitals=[]
        ), 500


# ============================================================
# VIEW HOSPITAL
# ============================================================

@admin.route("/view-hospital/<uid>", methods=["GET"])
@login_required
@role_required("admin")
def view_hospital(uid):

    try:
        hospital = get_profile(
            "hospitals",
            uid,
            "hospital"
        )

        if hospital is None:
            flash("Hospital not found.", "warning")
            return redirect(
                url_for("admin.manage_hospitals")
            )

        return render_template(
            "Dashboard/Admin/view_user.html",
            user=hospital,
            role="hospital",
            back_endpoint="admin.manage_hospitals"
        )

    except Exception:
        current_app.logger.exception(
            "View hospital error"
        )

        flash(
            "Unable to load hospital details.",
            "danger"
        )

        return redirect(
            url_for("admin.manage_hospitals")
        )


# ============================================================
# MANAGE BLOOD BANKS
# ============================================================

@admin.route("/blood-banks", methods=["GET"])
@login_required
@role_required("admin")
def blood_banks():

    try:
        banks = load_collection(
            "blood_banks",
            "blood_bank"
        )

        return render_template(
            "Dashboard/Admin/blood_banks.html",
            blood_banks=banks
        )

    except Exception:
        current_app.logger.exception(
            "Manage blood banks error"
        )

        flash(
            "Unable to load blood banks.",
            "danger"
        )

        return render_template(
            "Dashboard/Admin/blood_banks.html",
            blood_banks=[]
        ), 500


# ============================================================
# VIEW BLOOD BANK
# ============================================================

@admin.route("/blood-banks/<uid>/view", methods=["GET"])
@login_required
@role_required("admin")
def view_blood_bank(uid):

    try:
        bank = get_profile(
            "blood_banks",
            uid,
            "blood_bank"
        )

        if bank is None:
            flash("Blood bank not found.", "warning")
            return redirect(
                url_for("admin.blood_banks")
            )

        return render_template(
            "Dashboard/Admin/view_user.html",
            user=bank,
            role="blood_bank",
            back_endpoint="admin.blood_banks"
        )

    except Exception:
        current_app.logger.exception(
            "View blood bank error"
        )

        flash(
            "Unable to load blood bank details.",
            "danger"
        )

        return redirect(
            url_for("admin.blood_banks")
        )


# ============================================================
# VERIFICATION DETAILS
# KEEP THIS FUNCTION
# ============================================================

@admin.route("/verify-user/<uid>", methods=["GET"])
@login_required
@role_required("admin")
def verify_user(uid):

    try:
        # Check hospital first
        hospital = get_profile(
            "hospitals",
            uid,
            "hospital"
        )

        if hospital is not None:
            return render_template(
                "Dashboard/Admin/verify_user.html",
                user=hospital
            )

        # Check blood bank
        bank = get_profile(
            "blood_banks",
            uid,
            "blood_bank"
        )

        if bank is not None:
            return render_template(
                "Dashboard/Admin/verify_user.html",
                user=bank
            )

        # Donor verification details remain viewable,
        # but donors have no admin approval action.
        donor = get_profile(
            "users",
            uid
        )

        if donor is not None:
            return render_template(
                "Dashboard/Admin/verify_user.html",
                user=donor
            )

        flash(
            "Profile not found.",
            "warning"
        )

        return redirect(
            url_for("admin.dashboard")
        )

    except Exception:
        current_app.logger.exception(
            "Verification details error"
        )

        flash(
            "Unable to load verification details.",
            "danger"
        )

        return redirect(
            url_for("admin.dashboard")
        )


# ============================================================
# APPROVE HOSPITAL / BLOOD BANK
# KEEP VERIFICATION
# ============================================================

@admin.route(
    "/approve-user/<uid>",
    methods=["POST"]
)
@login_required
@role_required("admin")
def approve_user(uid):

    try:
        collection_name, profile_ref, profile_doc = (
            find_profile_collection(uid)
        )

        if profile_doc is None:
            flash(
                "Hospital or blood bank profile not found.",
                "warning"
            )

            return redirect(
                url_for("admin.dashboard")
            )

        # Verify hospital or blood bank.
        profile_ref.update({
            "status": "active",
            "is_verified": True,
            "reject_reason": "",
            "verified_at": india_time
        })

        flash(
            f"{collection_name.replace('_', ' ').title()} "
            "verified successfully.",
            "success"
        )

        return redirect(
            url_for(
                get_verification_redirect(collection_name)
            )
        )

    except Exception:
        current_app.logger.exception(
            "Approval error"
        )

        flash(
            "Unable to approve profile.",
            "danger"
        )

        return redirect(
            url_for("admin.dashboard")
        )


# ============================================================
# REJECT HOSPITAL / BLOOD BANK
# KEEP VERIFICATION
# ============================================================

@admin.route(
    "/reject-user/<uid>",
    methods=["POST"]
)
@login_required
@role_required("admin")
def reject_user(uid):

    try:
        reason = request.form.get(
            "reason", ""
        ).strip()

        if not reason:
            flash(
                "Please provide a rejection reason.",
                "warning"
            )

            return redirect(
                url_for("admin.verify_user", uid=uid)
            )

        collection_name, profile_ref, profile_doc = (
            find_profile_collection(uid)
        )

        if profile_doc is None:
            flash(
                "Hospital or blood bank profile not found.",
                "warning"
            )

            return redirect(
                url_for("admin.dashboard")
            )

        profile_ref.update({
            "status": "rejected",
            "is_verified": False,
            "reject_reason": reason,
            "verified_at": firestore.DELETE_FIELD
        })

        flash(
            f"{collection_name.replace('_', ' ').title()} "
            "rejected.",
            "warning"
        )

        return redirect(
            url_for(
                get_verification_redirect(collection_name)
            )
        )

    except Exception:
        current_app.logger.exception(
            "Rejection error"
        )

        flash(
            "Unable to reject profile.",
            "danger"
        )

        return redirect(
            url_for("admin.dashboard")
        )






# ============================================================
# LOGOUT
# ============================================================

@admin.route("/logout", methods=["GET"])
@login_required
@role_required("admin")
def logout():

    session.clear()

    return redirect(
        url_for("auth.login")
    )
