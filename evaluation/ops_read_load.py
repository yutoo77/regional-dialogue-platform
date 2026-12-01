"""Measure scoped operations reads on a disposable PostgreSQL test database."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
from statistics import median
import time
import tracemalloc
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from backend.app import ops_overview
from backend.app.pg_store import PostgresStore
from backend.app.telemetry import Diagnostics


@contextmanager
def isolated_store():
    dsn = os.environ["RDP_TEST_DATABASE_URL"]
    cfg = conninfo_to_dict(dsn)
    if (cfg.get("host") not in {"localhost", "127.0.0.1", "::1"} or cfg.get("hostaddr") not in {None, "127.0.0.1", "::1"}
            or cfg.get("service") or not cfg.get("dbname", "").endswith("_test")):
        raise ValueError("Use a loopback PostgreSQL database ending in _test")
    schema = sql.Identifier("rdp_load_" + uuid4().hex)
    with psycopg.connect(dsn, autocommit=True) as owner:
        owner.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            store = PostgresStore(make_conninfo(dsn, options="-c search_path=" + schema.as_string(owner)))
            try:
                yield store
            finally:
                store.close()
        finally:
            owner.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


def seed(store, end):
    with store.transaction() as conn:
        with conn.cursor().copy("""COPY rdp_ops_spans
            (facility,trace_id,span_id,parent_id,subject,name,started_at,duration_ms,outcome,attributes,survey_id)
            FROM STDIN""") as stream:
            for index in range(4900):
                facility = "scale-facility" if index < 4200 else "scale-other"
                failed, held = index % 79 == 3, index % 29 == 4
                outcome = "error" if failed else "held" if held else "ok"
                call = {"task": "guidance", "model": "fixture-sol", "effort": "low", "prompt_version": "v1", "reserved_usd": .01}
                call.update({"reason": "timeout"} if failed else {"input_tokens": 500, "output_tokens": 100, "estimate_usd": .001})
                rows = (
                    ("turn.request", 1000 + index % 220, outcome, {}), ("turn.receive", 2, "ok", {}),
                    ("turn.route", 13, "ok", {"route": "guidance"}), ("rag.search", 45, "ok", {"candidates": 3}),
                    ("provider.call", 590 + index % 220, "error" if failed else "ok", call),
                    ("guidance", 800, outcome, {"attempts": 2 if index % 3 == 0 else 1,
                                                "reason": "no_evidence" if held else "response_failed" if failed else "assessed_sufficient"}),
                    ("worker.job", 200 + index % 130, "ok", {"task": "extract", "attempts": 1, "queue_ms": 500}),
                )
                for offset, (name, duration, status, attrs) in enumerate(rows):
                    parent = f"{index * 7 + 1:032x}" if offset else None
                    stream.write_row((facility, f"{index + 1:032x}", f"{index*7 + offset + 1:032x}", parent,
                                      f"{index // 3:032x}", name, end - 600 - (index % 4200) * 140 + offset * .01,
                                      duration, status, json.dumps(dict(attrs, data_mode="demo"), separators=(",", ":")), "scale-survey"))
        conn.execute("ANALYZE rdp_ops_spans")


def measure(operation):
    operation()
    wall, cpu = [], []
    for _ in range(5):
        start, process = time.perf_counter(), time.process_time()
        operation()
        wall.append(round(1000 * (time.perf_counter() - start), 1))
        cpu.append(round(1000 * (time.process_time() - process), 1))
    tracemalloc.start()
    try:
        result = operation()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return {"wall_ms": wall, "median_ms": median(wall), "cpu_median_ms": median(cpu),
            "python_peak_mib": round(peak / 2**20, 3), "response_bytes": len(json.dumps(result).encode()),
            "scoped_spans": result.get("sample_size"), "filtered_traces": result.get("total")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with isolated_store() as store:
        end = time.time()
        seed(store, end)
        ops = Diagnostics(store, data_mode="demo")
        with patch.object(ops_overview, "time", SimpleNamespace(time=lambda: end)):
            results = []
            for hours in (24, 168):
                common = dict(hours=hours, survey=None, subject=None)
                for view in ("full", "current", "usage", "history"):
                    stats = measure(lambda: ops_overview.read_overview(
                        ops, "scale-facility", **common, data_mode="demo", worker_mode="external", view=view))
                    results.append({"hours": hours, "view": view, **stats})
                for status in ("all", "failed"):
                    stats = measure(lambda: ops_overview.read_trace_list(
                        ops, "scale-facility", **common, status=status, page=1, page_size=15))
                    results.append({"hours": hours, "view": "traces/" + status, **stats})
    args.output.write_text(json.dumps({"source": "synthetic", "fixture": "operations-read-v1", "results": results}, indent=2) + "\n",
                           encoding="utf-8")


if __name__ == "__main__":
    main()
