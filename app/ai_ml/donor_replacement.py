
from datetime import datetime, timezone
from math import isfinite

from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter
import pytz

from app.extensions import db
from app.ai_ml.blood_bank_recommender import calculate_distance
from app.utils.medical_eligibility import check_donor_eligibility


# ==========================================
# CONFIGURATION
# ==========================================
india_tz = pytz.timezone("Asia/Kolkata")
india_time = datetime.now(india_tz)

DONOR_ZONE_RADIUS = {
    1: 10.0,
    2: 25.0,
    3: 50.0
}

INVITATION_BATCH_SIZE = 40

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


# ==========================================
# COMMON HELPERS
# ==========================================

def utc_now():
    return datetime.now(timezone.utc)


def as_utc(value):
    if not isinstance(value, datetime):
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def _coordinates(location):
    if not isinstance(location, dict):
        return None

    try:
        lat = float(location["latitude"])
        lon = float(location["longitude"])

        if not (
            isfinite(lat)
            and isfinite(lon)
            and -90 <= lat <= 90
            and -180 <= lon <= 180
        ):
            return None

        return lat, lon

    except (KeyError, TypeError, ValueError):
        return None


def _deadline_valid(data, now=None):
    now = now or utc_now()
    deadline = as_utc(data.get("required_datetime"))

    return deadline is not None and deadline > now


def _zone_for_distance(distance):
    if distance <= 10:
        return 1

    if distance <= 25:
        return 2

    return 3


def _chunks(items, size):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _donor_eligible(donor):

    if donor.get("role") != "donor":
        return False

    if donor.get("status") != "active":
        return False

    if donor.get("is_verified") is not True:
        return False

    if str(
        donor.get("availability_status", "")
    ).strip().lower() != "available":
        return False

    # Donor cannot accept multiple requests.
    if (
        donor.get("active_appointment_id")
        or donor.get("active_request_id")
    ):
        return False

    try:
        age = int(donor.get("age", 0))
        weight = float(donor.get("weight", 0))

        if not isfinite(weight):
            return False

        if not 18 <= age <= 65:
            return False

        if weight < 45:
            return False

    except (TypeError, ValueError):
        return False

    try:
        eligible, _ = check_donor_eligibility(donor)
        return eligible is True

    except (ValueError, TypeError):
        return False


def _request_ready(data, now=None):

    if data.get("status") != "pending":
        return False

    if data.get("donor_search_status") not in {
        "restart_pending",
        "donor_search_pending",
        "active"
    }:
        return False

    if (
        data.get("donor_accepted")
        or data.get("accepted_donor_uid")
        or data.get("appointment_id")
        or data.get("donation_completed")
    ):
        return False

    if (
        data.get("assigned_blood_bank_uid")
        or data.get("blood_bank_uid")
        or data.get("routing_stage") == "blood_bank"
        or data.get("assignment_status") in {
            "assigned",
            "accepted",
            "confirmed",
            "completed"
        }
    ):
        return False
    
    if data.get("routing_stage") != "donor":
        return False
    
    return _deadline_valid(data, now)


# ==========================================
# PREPARE DONOR REPLACEMENT
# ==========================================

def prepare_donor_replacement(request_id):

    request_ref = (
        db.collection("blood_requests")
        .document(request_id)
    )

    @firestore.transactional
    def prepare(transaction):

        snapshot = request_ref.get(
            transaction=transaction
        )

        if not snapshot.exists:
            return {
                "status": "error",
                "request_id": request_id,
                "message": "Request not found."
            }

        data = snapshot.to_dict() or {}
        now = utc_now()

        if data.get("status") in {
            "completed",
            "cancelled",
            "expired",
            "rejected",
            "fulfilled"
        }:
            return {
                "status": "closed",
                "request_id": request_id
            }

        if (
            data.get("donor_accepted")
            or data.get("accepted_donor_uid")
            or data.get("appointment_id")
            or data.get("donation_completed")
        ):
            return {
                "status": "already_assigned",
                "request_id": request_id
            }

        if data.get("status") != "pending":
            return {
                "status": "not_ready",
                "request_id": request_id
            }

        if data.get("donor_search_status") not in {
            "restart_pending",
            "donor_search_pending",
            "active"
        }:
            return {
                "status": "not_ready",
                "request_id": request_id
            }

        if (
            data.get("assigned_blood_bank_uid")
            or data.get("blood_bank_uid")
            or data.get("routing_stage") == "blood_bank"
            or data.get("assignment_status") in {
                "assigned",
                "accepted",
                "confirmed",
                "completed"
            }
        ):
            return {
                "status": "blood_bank_assigned",
                "request_id": request_id
            }

        if not _deadline_valid(data, now):

            transaction.update(request_ref, {
                "status": "expired",
                "donor_search_status": "expired",
                "deadline_status": "expired",
                "updated_at": now
            })

            return {
                "status": "expired",
                "request_id": request_id
            }

        return {
            "status": "ready",
            "request_id": request_id,
            "search_status": data.get(
                "donor_search_status"
            ),
            "current_zone": data.get(
                "current_donor_zone"
            ),
            "excluded_donor_uids": list(
                data.get("excluded_donor_uids") or []
            )
        }

    try:
        return prepare(db.transaction())

    except Exception as exc:
        print("DONOR PREPARATION ERROR:", repr(exc))

        return {
            "status": "error",
            "request_id": request_id,
            "message": str(exc)
        }


# ==========================================
# DISPATCH DONOR INVITATIONS
# ==========================================



def dispatch_donor_invitations(request_id, zone=1):
    """
    LifeLink optimized donor invitation dispatcher.

    Preserves:
    - ABO-compatible donor matching
    - Donor medical eligibility
    - Distance-based ranking
    - Zone-based invitations
    - Transactional safety
    - Duplicate invitation prevention
    - Existing invitation responses

    Optimizes:
    - Firestore donor queries
    - Unnecessary reads for unavailable donors
    - Candidate selection
    """

    # ==========================================
    # 1. VALIDATE ZONE
    # ==========================================

    try:
        zone = int(zone)

    except (TypeError, ValueError):
        return {
            "status": "error",
            "request_id": request_id,
            "message": "Invalid donor zone."
        }

    if zone not in DONOR_ZONE_RADIUS:
        return {
            "status": "error",
            "request_id": request_id,
            "message": "Invalid donor zone."
        }

    request_ref = (
        db.collection("blood_requests")
        .document(request_id)
    )

    try:

        # ==========================================
        # 2. FETCH BLOOD REQUEST
        # ==========================================

        request_doc = request_ref.get()

        if not request_doc.exists:
            return {
                "status": "error",
                "request_id": request_id,
                "message": "Request not found."
            }

        data = request_doc.to_dict() or {}

        if not _request_ready(data):
            return {
                "status": "not_ready",
                "request_id": request_id
            }

        # ==========================================
        # 3. HOSPITAL DETAILS
        # ==========================================

        hospital_uid = (
            data.get("hospital_uid")
            or data.get("hospital_id")
        )

        if not hospital_uid:
            return {
                "status": "error",
                "request_id": request_id,
                "message": "Hospital UID missing."
            }

        hospital_ref = (
            db.collection("hospitals")
            .document(hospital_uid)
        )

        hospital_doc = hospital_ref.get()

        if not hospital_doc.exists:
            return {
                "status": "error",
                "request_id": request_id,
                "message": "Hospital not found."
            }

        hospital_data = hospital_doc.to_dict() or {}

        hospital_coords = _coordinates(
            hospital_data.get("hospital_location")
        )

        if not hospital_coords:
            return {
                "status": "error",
                "request_id": request_id,
                "message": "Hospital GPS missing."
            }

        # ==========================================
        # 4. BLOOD GROUP COMPATIBILITY
        # ==========================================

        requested_group = str(
            data.get("blood_group", "")
        ).strip().upper()

        compatible = COMPATIBLE_DONORS.get(
            requested_group
        )

        if not compatible:
            return {
                "status": "error",
                "request_id": request_id,
                "message": "Invalid blood group."
            }

        compatible_groups = list(compatible)

        radius = DONOR_ZONE_RADIUS[zone]

        excluded = set(
            data.get("excluded_donor_uids") or []
        )

        # ==========================================
        # 5. OPTIMIZED FIRESTORE DONOR QUERY
        # ==========================================
        #
        # Filter donors in Firestore before
        # transferring their documents.
        #
        # Confirmed Firestore value:
        # availability_status = "available"
        # ==========================================

        donor_docs = (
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
                    compatible_groups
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
            .stream()
        )

        # ==========================================
        # 6. BUILD ELIGIBLE CANDIDATES
        # ==========================================

        candidates = []

        for donor_doc in donor_docs:

            donor_uid = donor_doc.id

            if donor_uid in excluded:
                continue

            donor_data = (
                donor_doc.to_dict() or {}
            )

            # Preserve all eligibility checks:
            # - Active donor
            # - Verified donor
            # - Available donor
            # - No active appointment/request
            # - Age and weight
            # - Medical eligibility

            if not _donor_eligible(donor_data):
                continue

            donor_group = str(
                donor_data.get(
                    "blood_group",
                    ""
                )
            ).strip().upper()

            if donor_group not in compatible:
                continue

            donor_coords = _coordinates(
                donor_data.get(
                    "home_location"
                )
            )

            if not donor_coords:
                continue

            try:

                distance = float(
                    calculate_distance(
                        hospital_coords[0],
                        hospital_coords[1],
                        donor_coords[0],
                        donor_coords[1]
                    )
                )

            except (TypeError, ValueError,OverflowError):
                continue

            if (
                not isfinite(distance)
                or distance < 0
                or distance > radius
            ):
                continue

            actual_zone = _zone_for_distance(
                distance
            )

            if actual_zone not in DONOR_ZONE_RADIUS:
                continue

            if actual_zone > zone:
                continue

            candidates.append({
                "donor_uid": donor_uid,
                "distance_km": round(
                    distance,
                    2
                ),
                "zone": actual_zone
            })

        # ==========================================
        # 7. NEAREST DONORS FIRST
        # ==========================================

        candidates.sort(
            key=lambda item: (
                item["distance_km"],
                item["donor_uid"]
            )
        )

        # ==========================================
        # 8. ACTIVATE DONOR SEARCH
        # ==========================================

        @firestore.transactional
        def activate_search(transaction):

            snapshot = request_ref.get(
                transaction=transaction
            )

            if not snapshot.exists:
                raise ValueError(
                    "REQUEST_NOT_FOUND"
                )

            latest = snapshot.to_dict() or {}

            if not _request_ready(latest):
                raise ValueError(
                    "REQUEST_NOT_READY"
                )

            previous_status = latest.get(
                "donor_search_status"
            )

            try:
                current_zone = int(
                    latest.get(
                        "current_donor_zone"
                    ) or 0
                )
            except (TypeError, ValueError):
                raise ValueError(
                    "INVALID_CURRENT_ZONE"
                )

            timestamp = utc_now()

            # --------------------------------------
            # RESTART SEARCH
            # --------------------------------------

            if previous_status == "restart_pending":

                if zone != 1:
                    raise ValueError(
                        "RESTART_MUST_BEGIN_AT_ZONE_1"
                    )

                active_zone = 1
                started_at = timestamp

            # --------------------------------------
            # EXISTING ACTIVE SEARCH
            # --------------------------------------

            elif previous_status == "active":

                if zone < current_zone:
                    raise ValueError(
                        "ZONE_ALREADY_ADVANCED"
                    )

                active_zone = max(
                    current_zone,
                    zone
                )

                started_at = (
                    latest.get(
                        "donor_search_started_at"
                    )
                    or timestamp
                )

            # --------------------------------------
            # INITIAL SEARCH
            # --------------------------------------

            else:

                if zone != 1:
                    raise ValueError(
                        "INITIAL_SEARCH_MUST_BEGIN_AT_ZONE_1"
                    )

                active_zone = 1
                started_at = timestamp

            # --------------------------------------
            # UPDATE SEARCH STATUS
            # --------------------------------------

            transaction.update(
                request_ref,
                {
                    "donor_search_status": "active",

                    "donor_search_started": True,

                    "donor_search_started_at":
                        started_at,

                    "current_donor_zone":
                        active_zone,

                    "donor_search_radius_km":
                        DONOR_ZONE_RADIUS[
                            active_zone
                        ],

                    "deadline_status": "active",

                    "assignment_status":
                        "donor_search",

                    "updated_at": timestamp
                }
            )

            return {
                "zone": active_zone,
                "started_at": started_at
            }

        activation = activate_search(
            db.transaction()
        )

        # ==========================================
        # 9. SAVE INVITATIONS IN BATCHES
        # ==========================================

        created_count = 0
        existing_count = 0
        errors = []

        @firestore.transactional
        def save_batch(transaction, batch):

            # All transaction reads must occur
            # before any transaction writes.

            latest_doc = request_ref.get(
                transaction=transaction
            )

            if not latest_doc.exists:
                raise ValueError(
                    "REQUEST_NOT_FOUND"
                )

            latest = (
                latest_doc.to_dict() or {}
            )

            if not _request_ready(latest):
                raise ValueError(
                    "REQUEST_NOT_READY"
                )

            if (
                latest.get(
                    "donor_search_status"
                ) != "active"
            ):
                raise ValueError(
                    "SEARCH_NOT_ACTIVE"
                )

            try:
                latest_zone = int(
                    latest.get(
                        "current_donor_zone"
                    ) or 0
                )
            except (TypeError, ValueError):
                raise ValueError(
                    "INVALID_CURRENT_ZONE"
                )

            if latest_zone < zone:
                raise ValueError(
                    "ZONE_NOT_ACTIVE"
                )

            latest_hospital_uid = (
                latest.get("hospital_uid")
                or latest.get("hospital_id")
            )

            if latest_hospital_uid != hospital_uid:
                raise ValueError(
                    "HOSPITAL_CHANGED"
                )

            latest_group = str(
                latest.get(
                    "blood_group",
                    ""
                )
            ).strip().upper()

            if latest_group != requested_group:
                raise ValueError(
                    "BLOOD_GROUP_CHANGED"
                )

            latest_excluded = set(
                latest.get(
                    "excluded_donor_uids"
                ) or []
            )

            # --------------------------------------
            # READ DONOR AND INVITATION DOCUMENTS
            # --------------------------------------

            reads = []

            for candidate in batch:

                donor_uid = candidate[
                    "donor_uid"
                ]

                donor_ref = (
                    db.collection("users")
                    .document(donor_uid)
                )

                notification_ref = (
                    db.collection(
                        "donor_notifications"
                    )
                    .document(
                        f"{request_id}_{donor_uid}"
                    )
                )

                donor_snapshot = donor_ref.get(
                    transaction=transaction
                )

                notification_snapshot = (
                    notification_ref.get(
                        transaction=transaction
                    )
                )

                reads.append({
                    "candidate": candidate,
                    "donor_snapshot":
                        donor_snapshot,
                    "notification_ref":
                        notification_ref,
                    "notification_snapshot":
                        notification_snapshot
                })

            timestamp = utc_now()

            created = 0
            existing = 0

            # --------------------------------------
            # VALIDATE AND CREATE INVITATIONS
            # --------------------------------------

            for item in reads:

                candidate = item["candidate"]

                donor_uid = candidate[
                    "donor_uid"
                ]

                if donor_uid in latest_excluded:
                    continue

                notification_snapshot = item[
                    "notification_snapshot"
                ]

                # Never overwrite an existing
                # invitation or its response.

                if notification_snapshot.exists:
                    existing += 1
                    continue

                donor_snapshot = item[
                    "donor_snapshot"
                ]

                if not donor_snapshot.exists:
                    continue

                donor_data = (
                    donor_snapshot.to_dict()
                    or {}
                )

                # Revalidate eligibility in
                # the transaction.

                if not _donor_eligible(
                    donor_data
                ):
                    continue

                donor_group = str(
                    donor_data.get(
                        "blood_group",
                        ""
                    )
                ).strip().upper()

                if donor_group not in compatible:
                    continue

                donor_coords = _coordinates(
                    donor_data.get(
                        "home_location"
                    )
                )

                if not donor_coords:
                    continue

                try:

                    distance = float(
                        calculate_distance(
                            hospital_coords[0],
                            hospital_coords[1],
                            donor_coords[0],
                            donor_coords[1]
                        )
                    )

                except (TypeError, ValueError):
                    continue

                if (
                    not isfinite(distance)
                    or distance < 0
                    or distance > radius
                ):
                    continue

                actual_zone = _zone_for_distance(
                    distance
                )

                if actual_zone not in DONOR_ZONE_RADIUS:
                    continue

                if actual_zone > latest_zone:
                    continue

                # ----------------------------------
                # CREATE INVITATION
                # ----------------------------------

                transaction.create(
                    item["notification_ref"],
                    {
                        "request_id": request_id,

                        "donor_uid": donor_uid,

                        "hospital_uid":
                            hospital_uid,

                        "blood_group":
                            requested_group,

                        "zone": actual_zone,

                        "distance_km": round(
                            distance,
                            2
                        ),

                        "status": "pending",

                        "type":
                            "blood_request_invitation",

                        "is_read": False,

                        "created_at":
                            timestamp,

                        "updated_at":
                            timestamp
                    }
                )

                created += 1

            return {
                "created": created,
                "existing": existing
            }

        # ==========================================
        # 10. PROCESS INVITATION BATCHES
        # ==========================================

        for batch in _chunks(
            candidates,
            INVITATION_BATCH_SIZE
        ):

            try:

                batch_result = save_batch(
                    db.transaction(),
                    batch
                )

                created_count += (
                    batch_result["created"]
                )

                existing_count += (
                    batch_result["existing"]
                )

            except Exception as exc:

                errors.append(str(exc))

                print(
                    "DONOR INVITATION BATCH ERROR:",
                    request_id,
                    repr(exc)
                )

                latest_doc = request_ref.get()

                if (
                    not latest_doc.exists
                    or not _request_ready(
                        latest_doc.to_dict() or {}
                    )
                ):
                    break

        # ==========================================
        # 11. RETURN RESULT
        # ==========================================

        return {
            "status": (
                "partial"
                if errors
                else "active"
            ),

            "request_id": request_id,

            "zone": activation["zone"],

            "radius_km":
                DONOR_ZONE_RADIUS[
                    activation["zone"]
                ],

            "eligible_candidates":
                len(candidates),

            "new_invitations":
                created_count,

            "existing_invitations":
                existing_count,

            "failed_batches":
                len(errors)
        }

    except Exception as exc:

        print(
            "DONOR DISPATCH ERROR:",
            request_id,
            repr(exc)
        )

        return {
            "status": "error",
            "request_id": request_id,
            "message": str(exc)
        }

# ==========================================
# START OR RESUME DONOR REPLACEMENT
# ==========================================

def start_donor_replacement(request_id):

    result = prepare_donor_replacement(
        request_id
    )

    if result.get("status") != "ready":
        return result

    search_status = result.get("search_status")

    # If already active, retry invitations
    # in the currently active zone.
    if search_status == "active":

        try:
            zone = int(
                result.get("current_zone") or 1
            )

        except (TypeError, ValueError):
            zone = 1

        if zone not in DONOR_ZONE_RADIUS:
            zone = 1

    else:
        # New search or cancellation restart.
        zone = 1

    return dispatch_donor_invitations(
        request_id=request_id,
        zone=zone
    )


# ==========================================
# RETRY PENDING / ACTIVE SEARCHES
# ==========================================

def retry_donor_replacements():

    results = {
        "checked": 0,
        "started": 0,
        "partial": 0,
        "errors": 0
    }

    for search_status in (
        "restart_pending",
        "donor_search_pending",
        "active"
    ):

        request_docs = (
            db.collection("blood_requests")
            .where(
                filter=FieldFilter(
                    "donor_search_status",
                    "==",
                    search_status
                )
            )
            .stream()
        )

        for request_doc in request_docs:

            data = request_doc.to_dict() or {}

            if not _request_ready(data):
                continue

            results["checked"] += 1

            result = start_donor_replacement(
                request_doc.id
            )

            status = result.get("status")

            if status == "active":
                results["started"] += 1

            elif status == "partial":
                results["partial"] += 1

            elif status == "error":
                results["errors"] += 1

    return results



import os

def refresh_donor_statuses():
    """
    Refresh donor cooldown, availability and notifications.

    Synthetic testing:
      LIFELINK_TEST_MODE=1
      donor.is_test_donor=True

    Never enable test mode for real donor accounts.
    """

    results = {
        "checked": 0,
        "updated": 0,
        "notifications_created": 0,
        "errors": 0
    }

    test_mode = (
        os.getenv("LIFELINK_TEST_MODE") == "1"
    )



    now = utc_now()

    donor_docs = (
        db.collection("users")
        .where(
            filter=FieldFilter("role", "==", "donor")
        )
        .where(
            filter=FieldFilter(
                "medical_eligibility_status",
                "==",
                "cooldown"
            )
        )
        .where(
            filter=FieldFilter(
                "next_eligible_date",
                "<=",
                now
            )
        )
        .stream()
    )

    @firestore.transactional
    def update_donor(transaction, donor_ref):

        snapshot = donor_ref.get(
            transaction=transaction
        )

        if not snapshot.exists:
            return False, False

        donor = snapshot.to_dict() or {}

        if donor.get("role") != "donor":
            return False, False

        now = utc_now()
        updates = {}

        medical_status = str(
            donor.get("medical_eligibility_status", "")
        ).strip().lower()

        next_date = as_utc(
            donor.get("next_eligible_date")
        )

        expired = (
            next_date is not None
            and now >= next_date
        )

        synthetic_test_donor = (
            test_mode
            and donor.get("is_test_donor") is True
        )

        notification_ref = None
        notification_exists = False
        cooldown_finished = False

        # -----------------------------------
        # 1. COOLDOWN EXPIRY
        # -----------------------------------

        if expired:

            if (
                synthetic_test_donor
                and medical_status in {
                    "cooldown",
                    "reassessment_required"
                }
            ):
                updates[
                    "medical_eligibility_status"
                ] = "preliminarily_clear"

                cooldown_finished = True

            elif medical_status == "cooldown":

                updates[
                    "medical_eligibility_status"
                ] = "reassessment_required"

                cooldown_finished = True

        if cooldown_finished:

            notification_id = (
                f"cooldown_complete_"
                f"{donor_ref.id}_"
                f"{int(next_date.timestamp())}"
            )

            notification_ref = (
                db.collection("notifications")
                .document(notification_id)
            )

            notification_snapshot = (
                notification_ref.get(
                    transaction=transaction
                )
            )

            notification_exists = (
                notification_snapshot.exists
            )

        # -----------------------------------
        # 2. APPOINTMENT STATUS
        # -----------------------------------

        appointment_id = donor.get(
            "active_appointment_id"
        )

        if appointment_id:

            appointment_ref = (
                db.collection("appointments")
                .document(str(appointment_id))
            )

            appointment_snapshot = (
                appointment_ref.get(
                    transaction=transaction
                )
            )

            if appointment_snapshot.exists:

                appointment = (
                    appointment_snapshot.to_dict()
                    or {}
                )

                appointment_status = str(
                    appointment.get("status", "")
                ).strip().lower()

                if (
                    appointment.get("donor_uid")
                    == donor_ref.id
                    and appointment_status in {
                        "completed",
                        "cancelled",
                        "rejected"
                    }
                ):

                    updates.update({
                        "availability_status": "available",
                        "active_appointment_id": None,
                        "active_request_id": None
                    })

        # -----------------------------------
        # 3. UPDATE DONOR
        # -----------------------------------

        if updates:

            updates["updated_at"] = now

            transaction.update(
                donor_ref,
                updates
            )

        # -----------------------------------
        # 4. NOTIFICATION
        # -----------------------------------

        notification_created = False

        if (
            cooldown_finished
            and notification_ref is not None
            and not notification_exists
        ):

            if synthetic_test_donor:

                message = (
                    "Test donor cooldown completed. "
                    "The synthetic donor is ready "
                    "for invitation workflow testing."
                )

            else:

                message = (
                    "Your donation waiting period "
                    "has ended. Please complete "
                    "your medical reassessment "
                    "before receiving invitations."
                )

            transaction.create(
                notification_ref,
                {
                    "donor_uid": donor_ref.id,
                    "user_uid": donor_ref.id,
                    "type": "success",
                    "title": "Donation Cooldown Completed",
                    "message": message,
                    "is_read": False,
                    "created_at": now,
                    "updated_at": now
                }
            )

            notification_created = True

        return bool(updates), notification_created

    # ---------------------------------------
    # PROCESS DONORS
    # ---------------------------------------

    for donor_doc in donor_docs:

        results["checked"] += 1

        try:

            updated, notification_created = (
                update_donor(
                    db.transaction(),
                    donor_doc.reference
                )
            )

            if updated:
                results["updated"] += 1

            if notification_created:
                results["notifications_created"] += 1

        except Exception as exc:

            results["errors"] += 1

            print(
                "[DONOR STATUS REFRESH ERROR]",
                donor_doc.id,
                repr(exc),
                flush=True
            )

    return results
