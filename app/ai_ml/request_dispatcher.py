
from datetime import datetime, timedelta, timezone
from math import isfinite

from firebase_admin import firestore

from app.extensions import db

from app.ai_ml.blood_bank_recommender import (
    recommend_blood_banks_for_request
)

from app.ai_ml.donor_replacement import (
    start_donor_replacement
)


MAX_ASSIGNMENT_DISTANCE_KM = 60.0
BANK_RESPONSE_MINUTES = 5.0

TERMINAL_STATUSES = {
    "completed",
    "cancelled",
    "expired",
    "rejected",
    "fulfilled"
}

BANK_PENDING_STATUSES = {
    "pending",
    "blood_bank_pending",
    "pending_blood_bank"
}

DONOR_SEARCH_STATUSES = {
    "restart_pending",
    "donor_search_pending",
    "active",
    "searching",
    "notified",
    "completed"
}


def utc_now():
    return datetime.now(timezone.utc)


def _start_pending_donor_search(request_id):
    """
    Call the existing donor replacement service.
    No blood bank matching is repeated here.
    """
    try:
        donor_result = start_donor_replacement(
            request_id
        )

        return {
            "status": donor_result.get(
                "status", "donor_search_pending"
            ),
            "request_id": request_id,
            "donor_dispatch": donor_result
        }

    except Exception as exc:
        print(
            "DONOR DISPATCH ERROR:",
            request_id,
            repr(exc)
        )

        return {
            "status": "donor_search_pending",
            "request_id": request_id,
            "message": (
                "Donor search requires retry."
            ),
            "error": str(exc)
        }


def dispatch_blood_request(request_id):
    """
    LifeLink blood request dispatcher.

    Workflow:
    1. Validate the request.
    2. Find nearest eligible blood banks.
    3. Exclude previously tried banks.
    4. Assign the nearest remaining bank.
    5. Give the bank 60 minutes to respond.
    6. If no banks remain, start donor matching.

    Safe for repeated dispatch calls using
    Firestore transaction checks.
    """

    request_ref = (
        db.collection("blood_requests")
        .document(request_id)
    )

    try:
        request_doc = request_ref.get()

        if not request_doc.exists:
            return {
                "status": "error",
                "request_id": request_id,
                "message": "Blood request not found."
            }

        request_data = request_doc.to_dict() or {}

        # ----------------------------------
        # Check closed request
        # ----------------------------------

        if request_data.get("status") in TERMINAL_STATUSES:
            return {
                "status": "already_processed",
                "request_id": request_id,
                "message": "Blood request is closed."
            }

        # ----------------------------------
        # Check donor already accepted
        # ----------------------------------

        if (
            request_data.get("donor_accepted")
            or request_data.get("accepted_donor_uid")
            or request_data.get("appointment_id")
        ):
            return {
                "status": "already_processed",
                "request_id": request_id,
                "message": "Donor already accepted."
            }

        # ----------------------------------
        # Check bank already assigned
        # ----------------------------------

        if (
            request_data.get("assignment_status")
            in {"assigned", "accepted", "confirmed", "completed"}
            or request_data.get("assigned_blood_bank_uid")
        ):
            return {
                "status": "already_processed",
                "request_id": request_id,
                "message": "Blood bank already assigned."
            }

        # ----------------------------------
        # Existing donor search
        # ----------------------------------

        donor_status = request_data.get(
            "donor_search_status"
        )

        if donor_status in DONOR_SEARCH_STATUSES:

            if donor_status in {
                "restart_pending",
                "donor_search_pending"
            }:
                return _start_pending_donor_search(
                    request_id
                )

            return {
                "status": "already_processed",
                "request_id": request_id,
                "message": "Donor search already active."
            }

        if request_data.get("routing_stage") == "donor":
            return _start_pending_donor_search(
                request_id
            )

        # ----------------------------------
        # Find eligible blood banks
        # ----------------------------------

        recommendations = (
            recommend_blood_banks_for_request(
                request_id
            ) or []
        )

        excluded_banks = set(
            request_data.get(
                "rejected_blood_bank_uids"
            ) or []
        )

        excluded_banks.update(
            request_data.get(
                "timed_out_blood_bank_uids"
            ) or []
        )

        excluded_banks.update(
            request_data.get(
                "tried_blood_bank_uids"
            ) or []
        )

        eligible_banks = []

        for bank in recommendations:
            bank_uid = bank.get("blood_bank_uid")

            if not bank_uid:
                continue

            if bank_uid in excluded_banks:
                continue

            try:
                distance = float(
                    bank.get("distance_km")
                )
            except (TypeError, ValueError):
                continue

            if not isfinite(distance):
                continue

            if not (
                0 <= distance <= MAX_ASSIGNMENT_DISTANCE_KM
            ):
                continue

            eligible_banks.append({
                **bank,
                "distance_km": distance
            })

        # Nearest bank first
        eligible_banks.sort(
            key=lambda bank: (
                bank["distance_km"],
                -(
                    bank.get("ml_score")
                    if bank.get("ml_score") is not None
                    else 0
                )
            )
        )

        # ----------------------------------
        # Atomic assignment
        # ----------------------------------

        transaction = db.transaction()

        @firestore.transactional
        def commit_assignment(transaction):

            snapshot = request_ref.get(
                transaction=transaction
            )

            if not snapshot.exists:
                return {
                    "status": "error",
                    "message": "Request not found."
                }

            current = snapshot.to_dict() or {}
            now = utc_now()

            if current.get("status") in TERMINAL_STATUSES:
                return {
                    "status": "already_processed"
                }

            if (
                current.get("donor_accepted")
                or current.get("accepted_donor_uid")
                or current.get("appointment_id")
            ):
                return {
                    "status": "already_processed"
                }

            if (
                current.get("assignment_status")
                in {
                    "assigned",
                    "accepted",
                    "confirmed",
                    "completed"
                }
                or current.get(
                    "assigned_blood_bank_uid"
                )
            ):
                return {
                    "status": "already_processed"
                }

            current_donor_status = current.get(
                "donor_search_status"
            )

            if current_donor_status in DONOR_SEARCH_STATUSES:
                return {
                    "status": (
                        "donor_search_pending"
                        if current_donor_status in {
                            "restart_pending",
                            "donor_search_pending"
                        }
                        else "already_processed"
                    )
                }

            if current.get("routing_stage") == "donor":
                return {
                    "status": "donor_search_pending"
                }

            if current.get("status") not in BANK_PENDING_STATUSES:
                return {
                    "status": "already_processed",
                    "message": "Request is not pending."
                }

            # Recheck exclusions inside transaction
            excluded = set(
                current.get(
                    "rejected_blood_bank_uids"
                ) or []
            )

            excluded.update(
                current.get(
                    "timed_out_blood_bank_uids"
                ) or []
            )

            excluded.update(
                current.get(
                    "tried_blood_bank_uids"
                ) or []
            )

            selected = None

            for bank in eligible_banks:
                if bank["blood_bank_uid"] not in excluded:
                    selected = bank
                    break

            # ----------------------------------
            # CASE A: Blood bank available
            # ----------------------------------

            if selected is not None:

                bank_uid = selected["blood_bank_uid"]

                deadline = now + timedelta(
                    minutes=BANK_RESPONSE_MINUTES
                )

                assignment_ref = (
                    db.collection(
                        "blood_bank_assignments"
                    ).document()
                )

                transaction.set(
                    assignment_ref,
                    {
                        "request_id": request_id,
                        "blood_bank_uid": bank_uid,
                        "status": "assigned",
                        "sent_at": now,
                        "response_deadline": deadline,
                        "responded_at": None
                    }
                )

                transaction.update(
                    request_ref,
                    {
                        "status": "blood_bank_pending",
                        "routing_stage": "blood_bank",

                        "assigned_blood_bank_uid":
                            bank_uid,

                        "blood_bank_uid": bank_uid,

                        "current_assignment_id":
                            assignment_ref.id,

                        "assignment_status": "assigned",

                        "assigned_blood_bank_name":
                            selected.get(
                                "blood_bank_name"
                            ),

                        "assigned_blood_bank_distance_km":
                            selected["distance_km"],

                        "blood_bank_checked": True,

                        # Stock is indicated by inventory,
                        # but bank has not confirmed yet.
                        "blood_bank_available": None,

                        "blood_bank_response": "pending",

                        "assigned_at": now,

                        "response_deadline": deadline,

                        "tried_blood_bank_uids":
                            firestore.ArrayUnion(
                                [bank_uid]
                            ),

                        "updated_at": now
                    }
                )

                return {
                    "status": "assigned",
                    "request_id": request_id,
                    "blood_bank": selected,
                    "assignment_id": assignment_ref.id,
                    "response_deadline": (
                        deadline.isoformat()
                    )
                }

            # ----------------------------------
            # CASE B: No remaining blood bank
            # ----------------------------------

            transaction.update(
                request_ref,
                {
                    "status": "pending",
                    "routing_stage": "donor",

                    "assigned_blood_bank_uid": None,
                    "blood_bank_uid": None,

                    "current_assignment_id": None,

                    "assigned_blood_bank_name": None,
                    "assigned_blood_bank_distance_km": None,
                    "assigned_at": None,

                    "blood_bank_checked": True,
                    "blood_bank_available": False,
                    "blood_bank_response": "unavailable",

                    "response_deadline": None,

                    "assignment_status":
                        "donor_search_pending",

                    "donor_search_status":
                        "donor_search_pending",

                    "donor_search_started": False,
                    "current_donor_zone": 0,
                    "donor_search_radius_km": 0,
                    "donor_search_started_at": None,

                    "updated_at": now
                }
            )

            return {
                "status": "donor_search_pending",
                "request_id": request_id,
                "message": (
                    "All eligible blood banks exhausted. "
                    "Starting donor search."
                )
            }

        result = commit_assignment(transaction)

        result.setdefault("request_id", request_id)

        # ----------------------------------
        # Start existing donor matching
        # ----------------------------------

        if result.get("status") == "donor_search_pending":
            return _start_pending_donor_search(
                request_id
            )

        return result

    except Exception as exc:
        print(
            "REQUEST DISPATCH ERROR:",
            request_id,
            repr(exc)
        )

        return {
            "status": "error",
            "request_id": request_id,
            "message": str(exc)
        }
