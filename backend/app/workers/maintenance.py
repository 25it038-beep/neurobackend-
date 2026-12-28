"""Background maintenance worker for NEURO Cloud.

Periodically:
1. Expires stale token reservations (releasing held funds back to users).
2. Renews due monthly free-tier subscriptions.
"""
import signal
import time

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.db.session import get_session_factory, init_db_engine
from app.services.tokens import expire_stale_reservations, renew_due_free_subscriptions

logger = get_logger("neuro.worker")
_running = True


def _handle_stop(_signum, _frame):
    global _running
    _running = False


def main(interval_seconds: int = 60) -> None:
    cfg = get_settings()
    configure_logging(cfg.debug)
    init_db_engine(cfg.normalized_database_url)
    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    logger.info("NEURO maintenance worker started", extra={"extra_data": {"interval": interval_seconds}})
    session_factory = get_session_factory()
    while _running:
        try:
            with session_factory() as db:
                expired = expire_stale_reservations(db)
                renewed = renew_due_free_subscriptions(db)
                if expired or renewed:
                    logger.info(
                        "Maintenance tick",
                        extra={"extra_data": {"expired_reservations": expired, "renewed_free": renewed}},
                    )
        except Exception as exc:
            logger.error("Maintenance tick failed", extra={"extra_data": {"error": str(exc)}})
        for _ in range(interval_seconds):
            if not _running:
                break
            time.sleep(1)
    logger.info("NEURO maintenance worker stopped")


if __name__ == "__main__":
    main()
