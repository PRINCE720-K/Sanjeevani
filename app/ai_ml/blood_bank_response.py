
from datetime import datetime, timezone
import pytz
from firebase_admin import firestore
india_tz = pytz.timezone("Asia/Kolkata")
india_time = datetime.now(india_tz)
from app.extensions import db
from app.ai_ml.request_dispatcher import (
    dispatch_blood_request
)
    

def respond_to_blood_request(
    request_id,
    bank_uid,
    response
):
    """
    response must be 'accepted' or 'rejected'.
    """

    if response not in {"accepted", "rejected"}:
        return {
            "status": "invalid_response"
        }

    request_ref = (
        db.collection("blood_requests")
        .document(request_id)
    )

    transaction = db.transaction()

    @firestore.transactional
    def process(transaction):
        snapshot = request_ref.get(
            transaction=transaction
        )

        if not snapshot.exists:
            return {"status": "not_found"}

        data = snapshot.to_dict() or {}

        if data.get("assignment_status") != "assigned":
            return {"status": "not_pending"}

        if (
            data.get("assigned_blood_bank_uid")
            != bank_uid
        ):
            return {"status": "unauthorized_bank"}

        deadline = data.get("response_deadline")
        now = datetime.now(timezone.utc)

        if deadline is None:
            return {"status": "missing_deadline"}

        if deadline.tzinfo is None:
            deadline = deadline.replace(
                tzinfo=timezone.utc
            )

        if now >= deadline:
            return {"status": "expired"}

        assignment_id = data.get(
            "current_assignment_id"
        )

        if not assignment_id:
            return {"status": "missing_assignment"}

        assignment_ref = (
            db.collection("blood_bank_assignments")
            .document(assignment_id)
        )

        if response == "accepted":
            transaction.update(request_ref, {
                "assignment_status": "accepted",
                "status": "blood_bank_accepted",
                "blood_bank_response": "accepted",
                "blood_bank_available": True,
                "response_deadline": None,
                "updated_at": now
            })

            transaction.update(assignment_ref, {
                "status": "accepted",
                "responded_at": now
            })

            return {"status": "accepted"}

        excluded = list(
            data.get("rejected_blood_bank_uids")
            or []
        )

        if bank_uid not in excluded:
            excluded.append(bank_uid)

        transaction.update(request_ref, {
            "assignment_status": "searching",
            "status": "blood_bank_pending",
            "assigned_blood_bank_uid": None,
            "blood_bank_uid": None,
            "current_assignment_id": None,
            "blood_bank_response": "rejected",
            "blood_bank_available": False,
            "response_deadline": None,
            "rejected_blood_bank_uids": excluded,
            "updated_at": now
        })

        transaction.update(assignment_ref, {
            "status": "rejected",
            "responded_at": now
        })

        return {"status": "rejected"}

    result = process(transaction)

    if result["status"] == "rejected":
        try:
            next_result = dispatch_blood_request(
                request_id
            )

            result["next_step"] = next_result

        except Exception as exc:
            # Worker retries searching requests.
            result["next_step"] = {
                "status": "retry_pending",
                "error": str(exc)
            }

    return result
