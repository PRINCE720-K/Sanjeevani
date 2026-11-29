
from datetime import datetime, timezone
from calendar import monthrange


CHECKLIST_KEYS = (
    "serious_illness_last_6_months",
    "surgery_last_6_months",
    "hospitalization_last_6_months",
    "thyroid_condition",
    "cancer_history",
    "smoked_last_24_hours",
    "alcohol_last_24_hours",
    "intoxicants_last_24_hours",
    "currently_unwell",
)

REVIEW_KEYS = {
    "serious_illness_last_6_months",
    "surgery_last_6_months",
    "hospitalization_last_6_months",
    "thyroid_condition",
    "cancer_history",
    "currently_unwell",
}

SHORT_HOLD_KEYS = {
    "smoked_last_24_hours",
    "alcohol_last_24_hours",
    "intoxicants_last_24_hours",
}

COMBINED_KEY = "smoking_or_alcohol_24h"


def add_calendar_months(dt, months=3):
    month = dt.month - 1 + months
    year = dt.year + month // 12
    month = month % 12 + 1

    return dt.replace(
        year=year,
        month=month,
        day=min(dt.day, monthrange(year, month)[1])
    )



def check_donor_eligibility(profile, now=None):
    """
    Check donor eligibility for receiving blood requests.

    Medical declaration provides preliminary clearance only.
    Final eligibility is determined by hospital medical screening.
    """

    now = now or datetime.now(timezone.utc)

    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    # ======================================
    # ACCOUNT STATUS
    # ======================================

    account_status = str(
        profile.get("account_status") or ""
    ).strip().lower()

    if account_status == "disabled":
        return False, "Account is disabled."

    # ======================================
    # MEDICAL ELIGIBILITY STATUS
    # ======================================

    medical_status = str(
        profile.get("medical_eligibility_status") or ""
    ).strip().lower()

    blocked_statuses = {
        "cooldown",
        "reassessment_required",
        "medical_review_required",
        "temporarily_deferred",
        "permanently_deferred"
    }

    if medical_status in blocked_statuses:

        messages = {
            "cooldown":
                "Donation cooldown is active or pending refresh.",

            "reassessment_required":
                "Please complete your medical reassessment.",

            "medical_review_required":
                "Medical review is required.",

            "temporarily_deferred":
                "Donation is temporarily deferred.",

            "permanently_deferred":
                "Donor is permanently deferred."
        }

        return False, messages[medical_status]

    # ======================================
    # NEXT ELIGIBLE DATE
    # ======================================

    next_date = profile.get("next_eligible_date")

    if isinstance(next_date, str):

        try:
            next_date = datetime.fromisoformat(
                next_date.replace("Z", "+00:00")
            )

        except ValueError:
            return False, "Invalid cooldown date."

    if next_date is not None and not isinstance(
        next_date, datetime
    ):
        return False, "Invalid cooldown date."

    if isinstance(next_date, datetime):

        if next_date.tzinfo is None:
            next_date = next_date.replace(
                tzinfo=timezone.utc
            )

        if now < next_date:
            return False, "Donation cooldown is active."

    # ======================================
    # ALLOWED PRELIMINARY STATUSES
    # ======================================

    allowed_statuses = {
        "eligible",
        "preliminarily_clear"
    }

    if medical_status not in allowed_statuses:
        return False, "Medical eligibility confirmation required."

    return True, "Eligible for preliminary screening."


def _normalize_boolean(value):
    """
    Accept actual booleans and yes/no strings.
    Never use bool("no"), because that is True.
    """

    if type(value) is bool:
        return value

    if isinstance(value, str):
        value = value.strip().lower()

        if value == "yes":
            return True

        if value == "no":
            return False

    raise ValueError(
        "Checklist answers must be true/false or yes/no."
    )


def evaluate_declaration(answers):
    if not isinstance(answers, dict):
        raise ValueError("Checklist answers required.")

    received_keys = set(answers)
    expected_keys = set(CHECKLIST_KEYS)

    # Standard 9-question format
    if received_keys == expected_keys:
        normalized = {
            key: _normalize_boolean(answers[key])
            for key in CHECKLIST_KEYS
        }

    # Combined smoking/alcohol format:
    # seven other questions + combined question
    elif received_keys == (
        expected_keys
        - {
            "smoked_last_24_hours",
            "alcohol_last_24_hours"
        }
        | {COMBINED_KEY}
    ):
        normalized = {
            key: _normalize_boolean(value)
            for key, value in answers.items()
        }

        combined_answer = normalized.pop(COMBINED_KEY)

        # Do not invent which activity occurred.
        # Handle combined Yes separately below.
        if combined_answer:
            return "medical_review_required"

        normalized["smoked_last_24_hours"] = False
        normalized["alcohol_last_24_hours"] = False

    else:
        raise ValueError(
            "Complete all required checklist questions."
        )

    if any(normalized[key] for key in REVIEW_KEYS):
        return "medical_review_required"

    if any(normalized[key] for key in SHORT_HOLD_KEYS):
        return "temporarily_deferred"

    return "preliminarily_clear"
