import time
from datetime import datetime, timezone

from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from app.extensions import db
from app.ai_ml.request_dispatcher import dispatch_blood_request


CHECK_INTERVAL_SECONDS = 30

PENDING_STATUSES = {
    "pending",
    "blood_bank_pending",
    "pending_blood_bank"
}


def utc_now():
    return datetime.now(timezone.utc)


def expire_assignment(request_ref):
    """
    Atomically expire a Blood Bank assignment
    after its response deadline.
    """

    transaction = db.transaction()

    @firestore.transactional
    def process(transaction):

        snapshot = request_ref.get(
            transaction=transaction
        )

        if not snapshot.exists:
            return False

        data = snapshot.to_dict() or {}

        if data.get("assignment_status") != "assigned":
            return False

        if data.get("status") not in PENDING_STATUSES:
            return False

        bank_uid = data.get("assigned_blood_bank_uid")
        deadline = data.get("response_deadline")

        if not bank_uid or not isinstance(deadline, datetime):
            return False

        if deadline.tzinfo is None:
            deadline = deadline.replace(
                tzinfo=timezone.utc
            )

        now = utc_now()

        if now < deadline:
            return False

        # ----------------------------------
        # Read current assignment
        # ----------------------------------

        assignment_id = data.get("current_assignment_id")
        assignment_ref = None

        if assignment_id:
            assignment_ref = (
                db.collection("blood_bank_assignments")
                .document(str(assignment_id))
            )

            assignment_snapshot = assignment_ref.get(
                transaction=transaction
            )

            if not assignment_snapshot.exists:
                assignment_ref = None
            else:
                assignment_data = (
                    assignment_snapshot.to_dict() or {}
                )

                if (
                    str(assignment_data.get("request_id"))
                    != request_ref.id
                    or assignment_data.get("blood_bank_uid")
                    != bank_uid
                ):
                    raise ValueError(
                        "Assignment record mismatch"
                    )

        # ----------------------------------
        # Track timed-out bank
        # ----------------------------------

        rejected = list(
            data.get("rejected_blood_bank_uids") or []
        )

        if bank_uid not in rejected:
            rejected.append(bank_uid)

        # ----------------------------------
        # Update assignment
        # ----------------------------------

        if assignment_ref is not None:
            transaction.update(
                assignment_ref,
                {
                    "status": "timed_out",
                    "responded_at": now
                }
            )

        # ----------------------------------
        # Clear current bank assignment
        # ----------------------------------

        transaction.update(
            request_ref,
            {
                "status": "pending",
                "assigned_blood_bank_uid": None,
                "blood_bank_uid": None,
                "current_assignment_id": None,
                "assigned_blood_bank_name": None,
                "assigned_blood_bank_distance_km": None,
                "assigned_at": None,
                "assignment_status": "searching",
                "routing_stage": "blood_bank",
                "blood_bank_available": False,
                "blood_bank_response": "timed_out",
                "rejected_blood_bank_uids": rejected,
                "timed_out_blood_bank_uids": (
                    firestore.ArrayUnion([bank_uid])
                ),
                "tried_blood_bank_uids": (
                    firestore.ArrayUnion([bank_uid])
                ),
                "response_deadline": None,
                "updated_at": now
            }
        )

        return True

    return process(transaction)


def check_expired_assignments():

    requests = (
        db.collection("blood_requests")
        .where(
            filter=FieldFilter(
                "assignment_status",
                "==",
                "assigned"
            )
        )
        .stream()
    )

    for snapshot in requests:

        try:
            request_id = snapshot.id

            expired = expire_assignment(
                snapshot.reference
            )

            if not expired:
                continue

            print(
                f"Request {request_id}: "
                "Blood Bank response timed out."
            )

            result = dispatch_blood_request(
                request_id
            )

            print(
                "REASSIGNMENT:",
                request_id,
                result.get("status")
            )

        except Exception as exc:
            print(
                "TIMEOUT ERROR:",
                snapshot.id,
                repr(exc)
            )


def retry_searching_requests():
    """
    Retry requests that were left in searching
    state due to a crash or dispatcher failure.
    """

    requests = (
        db.collection("blood_requests")
        .where(
            filter=FieldFilter(
                "assignment_status",
                "==",
                "searching"
            )
        )
        .stream()
    )

    for snapshot in requests:

        try:
            data = snapshot.to_dict() or {}

            if data.get("status") not in PENDING_STATUSES:
                continue

            if data.get("routing_stage") == "donor":
                continue

            result = dispatch_blood_request(
                snapshot.id
            )

            print(
                "SEARCH RETRY:",
                snapshot.id,
                result.get("status")
            )

        except Exception as exc:
            print(
                "SEARCH RETRY ERROR:",
                snapshot.id,
                repr(exc)
            )


def run_timeout_worker():

    print(
        "LifeLink Blood Bank Timeout Worker Started"
    )

    while True:

        try:
            check_expired_assignments()
            retry_searching_requests()

        except Exception as exc:
            print(
                "TIMEOUT WORKER ERROR:",
                repr(exc)
            )

        time.sleep(CHECK_INTERVAL_SECONDS)


if __name__ == "__main__":
    run_timeout_worker()