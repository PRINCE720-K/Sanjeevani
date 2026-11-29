import smtplib
import datetime
import random
import time
from flask import Blueprint, render_template, request, jsonify, session, redirect, url_for
from app.extensions import db, firebase_auth 
from app.auth import auth                     
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart


# ---------------- REGISTER PAGE ----------------
@auth.route("/login", methods=["GET"])
def login():
    return render_template("auth/login.html")

@auth.route("/register")
def register():
    return render_template("auth/register.html")


@auth.route("/register/donor")
def register_donor():
    return render_template("auth/register_donor.html")


@auth.route("/register/hospital")
def register_hospital():
    return render_template("auth/register_hospital.html")


@auth.route("/register/blood-bank")
def register_blood_bank():
    return render_template("auth/Blood_Bank_Register.html")

@auth.route("/register_step2")
def register_step2():
    return render_template("auth/register_step2.html")

@auth.route("/register-review")
def register_review():
    return render_template("auth/register_review.html")




@auth.route("/verify-token", methods=["POST"])
def verify_token():

    try:

        # =====================================================
        # 1. GET TOKEN
        # =====================================================

        data = request.get_json(silent=True)

        if not data or not data.get("idToken"):
            return jsonify({
                "success": False,
                "message": "ID token is missing."
            }), 400

        id_token = data["idToken"].strip()

        # =====================================================
        # 2. VERIFY FIREBASE TOKEN
        # =====================================================

        decoded_token = firebase_auth.verify_id_token(id_token)

        uid = decoded_token.get("uid")
        firebase_email = decoded_token.get("email", "")

        if not uid:
            return jsonify({
                "success": False,
                "message": "Firebase UID not found."
            }), 401

        # =====================================================
        # 3. SEARCH PROFILE
        # =====================================================

        profile = None
        collection_name = None

        # ---------------- DONOR ----------------

        doc = (
            db.collection("users")
            .document(uid)
            .get()
        )

        if doc.exists:

            profile = doc.to_dict() or {}
            collection_name = "users"

        # ---------------- HOSPITAL ----------------

        if profile is None:

            doc = (
                db.collection("hospitals")
                .document(uid)
                .get()
            )

            if doc.exists:

                profile = doc.to_dict() or {}
                collection_name = "hospitals"

        # ---------------- BLOOD BANK ----------------

        if profile is None:

            doc = (
                db.collection("blood_banks")
                .document(uid)
                .get()
            )

            if doc.exists:

                profile = doc.to_dict() or {}
                collection_name = "blood_banks"

        # =====================================================
        # 4. PROFILE NOT FOUND
        # =====================================================

        if profile is None:

            return jsonify({
                "success": False,
                "message":
                    "Firebase account exists, but LifeLink profile was not found in Firestore."
            }), 404

        # =====================================================
        # 5. GET ROLE
        # =====================================================

        role = profile.get("role")

        if not role:

            if collection_name == "users":
                role = "donor"

            elif collection_name == "hospitals":
                role = "hospital"

            elif collection_name == "blood_banks":
                role = "blood_bank"

        if not role:

            return jsonify({
                "success": False,
                "message": "User role is missing."
            }), 400

        # =====================================================
        # 6. CHECK STATUS
        # =====================================================

        status = profile.get("status", "pending")

        if status == "rejected":

            return jsonify({
                "success": False,
                "message":
                    "Your account has been rejected by the administrator."
            }), 403

        if status != "active":

            return jsonify({
                "success": False,
                "message":
                    "Your account is waiting for admin verification."
            }), 403

        # =====================================================
        # 7. CHECK ADMIN VERIFICATION
        # =====================================================

        is_verified = profile.get("is_verified", False)

        if not is_verified:

            return jsonify({
                "success": False,
                "message":
                    "Your account has not been verified by the administrator."
            }), 403

        # =====================================================
        # 8. GET NAME
        # =====================================================

        name = (
            profile.get("full_name")
            or profile.get("hospital_name")
            or profile.get("blood_bank_name")
            or "User"
        )

        profile_email = profile.get(
            "email",
            firebase_email
        )

        # =====================================================
        # 9. CREATE FLASK SESSION
        # =====================================================

        session.clear()

        session["uid"] = uid
        session["email"] = profile_email
        session["name"] = name
        session["role"] = role
        session["profile_collection"] = collection_name
        session["logged_in"] = True

        session.permanent = True

        # =====================================================
        # DEBUG
        # =====================================================

        print("========================================")
        print("LOGIN SUCCESS")
        print("UID:", session.get("uid"))
        print("EMAIL:", session.get("email"))
        print("NAME:", session.get("name"))
        print("ROLE:", session.get("role"))
        print("COLLECTION:", session.get("profile_collection"))
        print("SESSION:", dict(session))
        print("========================================")

        # =====================================================
        # 10. SUCCESS
        # =====================================================

        return jsonify({

            "success": True,

            "message":
                "Login successful.",

            "uid":
                uid,

            "email":
                profile_email,

            "role":
                role,

            "collection":
                collection_name

        }), 200

    # =========================================================
    # FIREBASE TOKEN ERROR
    # =========================================================

    except firebase_auth.InvalidIdTokenError:

        return jsonify({
            "success": False,
            "message":
                "Invalid or expired Firebase ID token."
        }), 401

    # =========================================================
    # FIREBASE USER DISABLED
    # =========================================================

    except firebase_auth.UserDisabledError:

        return jsonify({
            "success": False,
            "message":
                "This Firebase account has been disabled."
        }), 403

    # =========================================================
    # GENERAL ERROR
    # =========================================================

    except Exception as e:

        print("VERIFY TOKEN ERROR:", str(e))

        return jsonify({
            "success": False,
            "message":
                "Authentication failed. Please login again."
        }), 500
# ---------------- CHECK USER ----------------
@auth.route("/check-user", methods=["POST"])
def check_user():
    data = request.get_json()
    email = data.get("email").lower()

    try:
        user = firebase_auth.get_user_by_email(email)   # ✅ use firebase_auth
        return jsonify({"exists": True, "uid": user.uid})
    except firebase_auth.UserNotFoundError:
        return jsonify({"exists": False}), 404