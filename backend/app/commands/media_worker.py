"""Run the media controller or check its local readiness marker."""

import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

from app.db import create_database_engine
from app.media import queue
from app.media.maintenance import Maintenance
from app.media.storage import S3Storage
from app.media.worker import (
    IPC,
    NANOSECONDS,
    SCRATCH,
    _read_owned,
    clean_scratch,
    pair_lock,
    ready_generation,
    run_attempt,
    validate_scratch,
)
from app.settings import DatabaseSettings


logger = logging.getLogger(__name__)
HEALTH = IPC / "worker.health"


def validate_worker_limits() -> None:
    cgroups = Path("/sys/fs/cgroup")
    quota, period = map(int, (cgroups / "cpu.max").read_text().split())
    if period <= 0 or quota * 4 != period:
        raise RuntimeError("Expected 0.25 CPU for the worker controller")
    memory = int((cgroups / "memory.max").read_text())
    swap = int((cgroups / "memory.swap.max").read_text())
    if memory != 512 * 1024**2 or swap != 0:
        raise RuntimeError("Expected 512 MiB of worker memory and no swap")


def healthy() -> bool:
    try:
        age = time.monotonic_ns() - int(_read_owned(HEALTH, 32))
        return 0 <= age <= 45 * NANOSECONDS
    except (OSError, ValueError):
        return False


def report_ready() -> None:
    pending = IPC / ".worker.health.tmp"
    pending.unlink(missing_ok=True)
    with pending.open("x", encoding="ascii") as file:
        file.write(f"{time.monotonic_ns()}\n")
    pending.replace(HEALTH)


def run() -> None:
    os.umask(0o077)
    stopping = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stopping.set())
    pair = os.environ["CLONETUBE_CODEC_PAIR_ID"]
    validate_worker_limits()
    validate_scratch(pair)
    engine = create_database_engine(DatabaseSettings(os.environ).url)
    storage = S3Storage.from_environment(os.environ)
    with pair_lock(IPC / "worker.lock", create=True) as acquired:
        if not acquired:
            raise RuntimeError("Another controller is using this codec pair")
        HEALTH.unlink(missing_ok=True)
        maintenance = Maintenance(engine, storage, stopping)
        housekeeper = threading.Thread(target=maintenance.run, name="media-housekeeping")
        housekeeper.start()
        reaper = threading.Thread(target=recover_claims, args=(engine, stopping), name="media-recovery")
        reaper.start()
        next_storage_check = 0.0
        try:
            while not stopping.is_set():
                try:
                    now = time.monotonic()
                    if now >= next_storage_check:
                        storage.check_ready()
                        next_storage_check = now + 20
                    validate_scratch(pair)
                    generation = ready_generation() if clean_scratch(SCRATCH, IPC) else None
                    if generation is not None:
                        report_ready()
                        started_ns = time.monotonic_ns()
                        claim = queue.claim_next(engine)
                        if claim is not None:
                            run_attempt(engine, storage, claim, started_ns, generation, stopping, report_ready)
                except Exception as error:
                    HEALTH.unlink(missing_ok=True)
                    logger.warning("Media worker is temporarily unavailable (%s)", type(error).__name__)
                    stopping.wait(2)
                stopping.wait(0.5)
        finally:
            HEALTH.unlink(missing_ok=True)
            stopping.set()
            housekeeper.join()
            reaper.join()
            engine.dispose()


def recover_claims(engine, stopping: threading.Event) -> None:
    while not stopping.is_set():
        try:
            queue.recover_expired_claims(engine)
        except Exception as error:
            logger.warning("Media lease recovery failed (%s)", type(error).__name__)
        stopping.wait(2)


def main() -> None:
    if sys.argv[1:] == ["--healthcheck"]:
        raise SystemExit(0 if healthy() else 1)
    try:
        run()
    except Exception:
        logger.error("MEDIA_WORKER_FATAL")
        raise SystemExit(1) from None


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    main()
