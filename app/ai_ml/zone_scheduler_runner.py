
import logging

from apscheduler.schedulers.blocking import BlockingScheduler

from app import create_app

from app.ai_ml.donor_zone_scheduler import (
    check_and_expand_donor_zones,
    expire_donor_requests
)

from app.ai_ml.donor_replacement import (
    retry_donor_replacements
)


# ==========================================
# LOGGING CONFIGURATION
# ==========================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

logger = logging.getLogger(__name__)


# ==========================================
# FLASK APPLICATION
# ==========================================

app = create_app()


# ==========================================
# APSCHEDULER
# ==========================================

scheduler = BlockingScheduler(
    timezone="UTC"
)


# ==========================================
# ZONE EXPANSION AND REQUEST EXPIRATION
# ==========================================

def run_zone_check():

    with app.app_context():

        # ----------------------------------
        # 1. Expire overdue donor requests
        # ----------------------------------

        try:
            expire_donor_requests()

            logger.info(
                "Donor request expiration check completed"
            )

        except Exception:
            logger.exception(
                "Error while expiring donor requests"
            )

        # ----------------------------------
        # 2. Expand donor search zones
        # ----------------------------------

        try:
            results = check_and_expand_donor_zones()

            for result in (results or []):
                logger.info(
                    "ZONE UPDATE: %s",
                    result
                )

        except Exception:
            logger.exception(
                "Error while checking donor zones"
            )


# ==========================================
# DONOR REPLACEMENT RETRY
# ==========================================

def run_donor_replacement_retry():

    with app.app_context():

        try:
            results = retry_donor_replacements()

            logger.info(
                "DONOR REPLACEMENT RETRY: %s",
                results
            )

        except Exception:
            logger.exception(
                "Error while retrying donor replacements"
            )


# ==========================================
# REGISTER SCHEDULER JOBS
# ==========================================

# Job 1:
# Check expired requests and expand zones
# every 1 minute.

scheduler.add_job(
    run_zone_check,
    trigger="interval",
    minutes=1,
    id="lifelink_zone_checker",
    max_instances=1,
    coalesce=True,
    replace_existing=True
)


# Job 2:
# Retry pending donor replacement searches
# every 5 minutes.

scheduler.add_job(
    run_donor_replacement_retry,
    trigger="interval",
    minutes=5,
    id="lifelink_donor_replacement_retry",
    max_instances=1,
    coalesce=True,
    replace_existing=True
)


# ==========================================
# START SCHEDULER
# ==========================================

if __name__ == "__main__":

    logger.info(
        "LifeLink Automatic Donor Scheduler Started"
    )

    # Initial zone check
    run_zone_check()

    # Initial replacement retry
    run_donor_replacement_retry()

    try:
        scheduler.start()

    except (KeyboardInterrupt, SystemExit):

        logger.info(
            "LifeLink Donor Scheduler Stopped"
        )
