
from datetime import datetime, timezone

from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter
import pytz
from app.extensions import db
from app.ai_ml.donor_replacement import dispatch_donor_invitations
india_tz = pytz.timezone("Asia/Kolkata")
india_time = datetime.now(india_tz)

ZONE_2_AFTER_MINUTES = 2
ZONE_3_AFTER_MINUTES = 5


def utc_now():
    return datetime.now(timezone.utc)


def as_utc(value):
    if not isinstance(value, datetime):
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def check_and_expand_donor_zones():
    """
    Expand donor search zones:
    Zone 1 -> Zone 2 after 60 minutes
    Zone 2 -> Zone 3 after 120 minutes from search start.
    """

    now = utc_now()

    requests = (
    db.collection("blood_requests")
    .where(
        filter=FieldFilter(
            "donor_search_status", "==", "active"
        )
    )
    .where(
        filter=FieldFilter(
            "status", "==", "pending"
        )
    )
    .where(
        filter=FieldFilter(
            "routing_stage", "==", "donor"
        )
    )
    .stream()
)

    results = []

    for request_doc in requests:
        request_id = request_doc.id

        try:
            data = request_doc.to_dict() or {}

            if data.get("status") != "pending":
                continue

            if (
                data.get("donor_accepted")
                or data.get("accepted_donor_uid")
                or data.get("appointment_id")
                or data.get("donation_completed")
            ):
                continue

            if (
                data.get("assigned_blood_bank_uid")
                or data.get("blood_bank_uid")
            ):
                continue

            clinical_deadline = as_utc(
                data.get("required_datetime")
            )

            if (
                clinical_deadline is not None
                and now >= clinical_deadline
            ):
                continue

            started_at = as_utc(
                data.get("donor_search_started_at")
            )

            if started_at is None:
                print(
                    f"SKIP {request_id}: "
                    "Donor search start time missing"
                )
                continue

            elapsed_minutes = (
                now - started_at
            ).total_seconds() / 60

            try:
                current_zone = int(
                    data.get("current_donor_zone") or 1
                )
            except (TypeError, ValueError):
                print(
                    f"SKIP {request_id}: Invalid donor zone"
                )
                continue

            if current_zone not in {1, 2, 3}:
                print(
                    f"SKIP {request_id}: Invalid donor zone"
                )
                continue

            target_zone = current_zone

            # 120 minutes completed → Zone 3
            if elapsed_minutes >= ZONE_3_AFTER_MINUTES:
                target_zone = 3

            # 60 minutes completed → Zone 2
            elif elapsed_minutes >= ZONE_2_AFTER_MINUTES:
                target_zone = 2

            # Already in the correct zone
            if target_zone <= current_zone:
                continue
            print(
                
                f"Expanding {request_id}: "
                f"Zone {current_zone} -> Zone {target_zone}"
            )

            result = dispatch_donor_invitations(
                request_id=request_id,
                zone=target_zone
            )

            if not isinstance(result, dict):
                result = {
                    "status": "error",
                    "message": "Invalid dispatch response"
                }

            if result.get("status") != "active":
                print(
                    f"Zone expansion needs review for {request_id}:",
                    result
                )

            results.append({
                "request_id": request_id,
                "from_zone": current_zone,
                "to_zone": target_zone,
                "result": result
            })

        except Exception as exc:
            print(
                f"ZONE EXPANSION ERROR {request_id}:",
                repr(exc)
            )

            results.append({
                "request_id": request_id,
                "status": "error",
                "message": str(exc)
            })

    return results


def expire_donor_requests():
    """
    Expire active donor searches when their
    required datetime has passed.
    """

    requests = (
        db.collection("blood_requests")
        .where(
            filter=FieldFilter(
                "donor_search_status", "==", "active"
            )
        )
        .stream()
    )

    expired_count = 0

    for doc in requests:
        ref = doc.reference

        @firestore.transactional
        def expire_if_due(transaction):

            snapshot = ref.get(
                transaction=transaction
            )

            if not snapshot.exists:
                return False

            data = snapshot.to_dict() or {}

            deadline = as_utc(
                data.get("required_datetime")
            )

            if deadline is None:
                return False

            if (
                data.get("status") != "pending"
                or data.get("donor_search_status") != "active"
                or data.get("donor_accepted")
                or data.get("accepted_donor_uid")
                or data.get("appointment_id")
                or data.get("donation_completed")
                or data.get("assigned_blood_bank_uid")
                or data.get("blood_bank_uid")
                or utc_now() < deadline
            ):
                return False

            transaction.update(
                ref,
                {
                    "status": "expired",
                    "donor_search_status": "expired",
                    "deadline_status": "expired",
                    "assignment_status": "expired",
                    "updated_at": india_time
                }
            )

            return True

        try:
            if expire_if_due(db.transaction()):
                expired_count += 1
                print(f"REQUEST EXPIRED: {doc.id}")

        except Exception as exc:
            print(
                f"EXPIRY ERROR {doc.id}:",
                repr(exc)
            )

    return expired_count
