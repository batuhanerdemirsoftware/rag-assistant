"""The indexing worker loop: index queued documents until stopped."""

from __future__ import annotations

import signal
import time
from collections.abc import Callable
from pathlib import Path
from types import FrameType

from sqlalchemy.exc import SQLAlchemyError

from ragassist.indexer import Indexer
from ragassist.logging import get_logger

log = get_logger(__name__)


class Worker:
    """Polls the database; stops cleanly on SIGTERM/SIGINT after the current document."""

    def __init__(
        self,
        indexer: Indexer,
        poll_seconds: float,
        heartbeat: Path | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.indexer = indexer
        self.poll_seconds = poll_seconds
        self.heartbeat = heartbeat
        self.sleep = sleep
        self.stopping = False
        self._stale_checked = False

    def stop(self, signum: int = 0, _frame: FrameType | None = None) -> None:
        """Ask the loop to finish the current document and exit."""
        log.info("worker.stopping", signal=signum)
        self.stopping = True

    def run_once(self) -> bool:
        """Do one round of work. Returns True if a document was processed."""
        if not self._stale_checked:  # once per start, after the database is reachable
            self.indexer.requeue_stale()
            self._stale_checked = True
        did = self.indexer.run_once()
        if self.heartbeat is not None:
            self.heartbeat.touch()
        return did

    def run_forever(self) -> None:
        """Loop until stopped; outages and unexpected errors are logged and retried."""
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        log.info("worker.started", index_version=self.indexer.version)
        failures = 0
        while not self.stopping:
            try:
                did = self.run_once()
                failures = 0
            except SQLAlchemyError as exc:
                failures += 1
                log.error("worker.db_error", error=type(exc).__name__, consecutive=failures)
                self.sleep(min(30.0, self.poll_seconds * 2**failures))
                continue
            except Exception:  # a bug must not stop indexing for good
                failures += 1
                log.exception("worker.unexpected_error", consecutive=failures)
                self.sleep(min(30.0, self.poll_seconds * 2**failures))
                continue
            if not did:
                self.sleep(self.poll_seconds)
        log.info("worker.stopped")
