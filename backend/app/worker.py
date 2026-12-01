"""Run the durable extraction and summary queue outside the web process."""
from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
import signal
import tempfile
import time

from dotenv import load_dotenv

from .jobs import JobWorker, job_worker_mode
from .pg_store import PostgresStore
from .providers import DemoProvider, LLMProvider
from .service import Service


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--health", action="store_true", help="Check the last successful worker heartbeat.")
    args = parser.parse_args()
    heartbeat = Path(tempfile.gettempdir()) / "rdp-worker.heartbeat"
    if args.health:
        try:
            healthy = time.time() - heartbeat.stat().st_mtime < 360
        except OSError:
            healthy = False
        return 0 if healthy else 1

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    dsn = os.getenv("RDP_DATABASE_URL")
    if job_worker_mode() != "external" or not dsn:
        parser.error("独立WorkerにはRDP_JOB_WORKER=externalとPostgreSQL接続設定が必要です。")
    mode = os.getenv("AI_MODE", "demo")
    if mode not in {"demo", "llm"}:
        parser.error("AI_MODEはdemoまたはllmにしてください。")
    config = os.getenv("AI_GENERATION_ENABLED", "true").lower()
    if config not in {"true", "false"}:
        parser.error("AI_GENERATION_ENABLEDはtrueまたはfalseにしてください。")
    selected = LLMProvider() if mode == "llm" else DemoProvider()
    enabled = config == "true" and (mode == "demo" or selected.allowance is not None)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logger = logging.getLogger(__name__)
    heartbeat.unlink(missing_ok=True)
    try:
        store = PostgresStore(dsn)
    except Exception as error:
        logger.error("Workerは保存先を準備できませんでした (%s)。", type(error).__name__)
        return 1

    try:
        service = Service(store, selected, generation_enabled=enabled, external_worker=True)
        worker = JobWorker(service, heartbeat=heartbeat.touch)
        for interrupt in (signal.SIGINT, signal.SIGTERM):
            signal.signal(interrupt, lambda signum, frame: worker.request_stop())
        if enabled:
            logger.info("独立Workerを開始しました。")
        else:
            logger.info("AI生成を停止しています。独立Workerは保存済みジョブを保持します。")
        worker.run()
    finally:
        store.close()
        heartbeat.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
