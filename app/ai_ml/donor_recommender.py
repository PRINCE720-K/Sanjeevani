
from datetime import date
from datetime import datetime, timezone
from google.cloud.firestore_v1.base_query import FieldFilter
from app.extensions import db
from app.ai_ml.blood_bank_recommender import calculate_distance
from app.utils.medical_eligibility import check_donor_eligibility


# ==========================================
# CONFIGURATION
# ==========================================

MAX_DONOR_DISTANCE_KM = 60.0

MIN_DONOR_AGE = 18
MAX_DONOR_AGE = 65
MIN_DONOR_WEIGHT_KG = 45


# Preliminary red-cell donor compatibility.
# Final component selection and compatibility
# must be confirmed by the blood bank.

COMPATIBLE_DONORS = {
    "O-": ["O-"],
    "O+": ["O-", "O+"],
    "A-": ["O-", "A-"],
    "A+": ["O-", "O+", "A-", "A+"],
    "B-": ["O-", "B-"],
    "B+": ["O-", "O+", "B-", "B+"],
    "AB-": ["O-", "A-", "B-", "AB-"],
    "AB+": [
        "O-", "O+",
        "A-", "A+",
        "B-", "B+",
        "AB-", "AB+"
    ]
}


# ==========================================
# RECOMMEND DONORS
# ==========================================




def recommend_donors_for_request(request_id):

    # ==========================================
    # 1. GET BLOOD REQUEST
    # ==========================================

    request_doc = (
        db.collection("blood_requests")
        .document(request_id)
        .get()
    )

    if not request_doc.exists:
        raise ValueError("Blood request not found.")

    request_data = request_doc.to_dict() or {}

    hospital_uid = (
        request_data.get("hospital_uid")
        or request_data.get("hospital_id")
    )

    if not hospital_uid:
        raise ValueError("Hospital UID missing.")

    required_group = str(
        request_data.get("blood_group") or ""
    ).strip().upper()

    if required_group not in COMPATIBLE_DONORS:
        raise ValueError("Invalid requested blood group.")

    allowed_groups = list(
        set(COMPATIBLE_DONORS[required_group])
    )

    if not allowed_groups:
        return []

    # ==========================================
    # 2. GET HOSPITAL LOCATION
    # ==========================================

    hospital_doc = (
        db.collection("hospitals")
        .document(hospital_uid)
        .get()
    )

    if not hospital_doc.exists:
        raise ValueError("Hospital not found.")

    hospital_data = hospital_doc.to_dict() or {}

    hospital_location = (
        hospital_data.get("hospital_location") or {}
    )

    try:
        hospital_lat = float(
            hospital_location["latitude"]
        )
        hospital_lon = float(
            hospital_location["longitude"]
        )
    except (KeyError, TypeError, ValueError):
        raise ValueError(
            "Hospital coordinates are missing or invalid."
        )

    if not (
        -90 <= hospital_lat <= 90
        and -180 <= hospital_lon <= 180
    ):
        raise ValueError("Invalid hospital coordinates.")

    # ==========================================
    # 3. FIRESTORE PRE-FILTERING
    # ==========================================
    #
    # Query only donors who are:
    # - Registered as donors
    # - Blood-group compatible
    # - Active
    # - Verified
    # - Available
    #
    # This avoids scanning every donor document.
    #
    # Assumes these fields are stored consistently:
    #
    # role = "donor"
    # status = "active"
    # is_verified = True
    # availability_status = "available"
    # blood_group = "A+" etc.
    # ==========================================

    donors_query = (
        db.collection("users")
        .where(
            filter=FieldFilter(
                "role",
                "==",
                "donor"
            )
        )
        .where(
            filter=FieldFilter(
                "blood_group",
                "in",
                allowed_groups
            )
        )
        .where(
            filter=FieldFilter(
                "status",
                "==",
                "active"
            )
        )
        .where(
            filter=FieldFilter(
                "is_verified",
                "==",
                True
            )
        )
        .where(
            filter=FieldFilter(
                "availability_status",
                "==",
                "Available"
            )
        )
    )

    # ==========================================
    # 4. MEDICAL ELIGIBILITY + DISTANCE
    # ==========================================

    recommendations = []
    now = datetime.now(timezone.utc)

    for document in donors_query.stream():

        donor = document.to_dict() or {}

        # --------------------------------------
        # Medical eligibility / cooldown
        # --------------------------------------

        eligible, reason = check_donor_eligibility(
            donor,
            now=now
        )

        if not eligible:
            continue

        # --------------------------------------
        # Preliminary age and weight checks
        # --------------------------------------

        try:
            age = int(donor.get("age"))
            weight = float(donor.get("weight"))
        except (TypeError, ValueError):
            continue

        if not (
            MIN_DONOR_AGE <= age <= MAX_DONOR_AGE
        ):
            continue

        if weight < MIN_DONOR_WEIGHT_KG:
            continue

        # --------------------------------------
        # Donor GPS coordinates
        # --------------------------------------

        home_location = (
            donor.get("home_location") or {}
        )

        try:
            donor_lat = float(
                home_location["latitude"]
            )
            donor_lon = float(
                home_location["longitude"]
            )
        except (KeyError, TypeError, ValueError):
            continue

        if not (
            -90 <= donor_lat <= 90
            and -180 <= donor_lon <= 180
        ):
            continue

        # --------------------------------------
        # Distance calculation
        # --------------------------------------

        try:
            distance = calculate_distance(
                hospital_lat,
                hospital_lon,
                donor_lat,
                donor_lon
            )
        except (TypeError, ValueError):
            continue

        if not (
            0 <= distance <= MAX_DONOR_DISTANCE_KM
        ):
            continue

        # --------------------------------------
        # Add eligible donor
        # --------------------------------------

        recommendations.append({
            "donor_uid": document.id,
            "donor_name": donor.get(
                "full_name", "Donor"
            ),
            "blood_group": str(
                donor.get("blood_group") or ""
            ).strip().upper(),
            "distance_km": round(distance, 2),
            "city": donor.get("city", ""),
            "availability_status": "Available",
            "ranking_method": "distance_rule_based",
            "medical_screening_required": True
        })

    # ==========================================
    # 5. DISTANCE-BASED RANKING
    # ==========================================

    recommendations.sort(
        key=lambda donor: donor["distance_km"]
    )

    for index, donor in enumerate(
        recommendations,
        start=1
    ):
        donor["rank"] = index

    return recommendations
