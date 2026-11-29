
import logging
import signal
import threading

from app.ai_ml.donor_replacement import (
    refresh_donor_statuses
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 60

stop_event = threading.Event()


def shutdown(signum, frame):
    logger.info("Donor status worker stopping...")
    stop_event.set()


def main():
    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    logger.info("LifeLink donor status worker started.")

    while not stop_event.is_set():
        try:
            result = refresh_donor_statuses()
            logger.info("Donor status refresh: %s", result)

        except Exception:
            logger.exception("Donor status refresh failed")

        stop_event.wait(CHECK_INTERVAL_SECONDS)

    logger.info("Donor status worker stopped.")


if __name__ == "__main__":
    main()
