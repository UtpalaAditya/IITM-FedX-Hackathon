import argparse
import json
import random
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

import agent
import simulator

ALLOWED_READ_TOOLS = {
    "get_recent_metrics",
    "get_ops_context",
    "query_error_logs",
    "inspect_slow_traces",
}

SCENARIOS: list[dict[str, Any]] = [
    {
        "mode": "normal",
        "expected_status": "NORMAL",
        "expected_service": None,
        "expected_fault_type": "NONE",
        "kind": "baseline",
    },
    {
        "mode": "maintenance",
        "expected_status": "SCHEDULED_MAINTENANCE",
        "expected_service": "prs-booking-engine",
        "expected_fault_type": "NIGHTLY_MAINTENANCE_DECOY",
        "kind": "decoy",
    },
    {
        "mode": "tatkal_auth",
        "expected_status": "ANOMALY_CONFIRMED",
        "expected_service": "auth-service",
        "expected_fault_type": "TATKAL_AUTH_SATURATION",
        "kind": "fault",
    },
    {
        "mode": "upi_timeout",
        "expected_status": "ANOMALY_CONFIRMED",
        "expected_service": "payment-upi-switch",
        "expected_fault_type": "UPI_PG_TIMEOUT",
        "kind": "fault",
    },
    {
        "mode": "otp_delay",
        "expected_status": "ANOMALY_CONFIRMED",
        "expected_service": "aadhaar-otp-gateway",
        "expected_fault_type": "AADHAAR_OTP_DELAY",
        "kind": "fault",
    },
    {
        "mode": "bot_surge",
        "expected_status": "ANOMALY_CONFIRMED",
        "expected_service": "waf-edge",
        "expected_fault_type": "BOT_SCRAPER_SURGE",
        "kind": "fault",
    },
    {
        "mode": "db_pool",
        "expected_status": "ANOMALY_CONFIRMED",
        "expected_service": "prs-booking-engine",
        "expected_fault_type": "DB_POOL_EXHAUSTION",
        "kind": "fault",
    },
]

GLITCH_MODES = [
    "tatkal_auth",
    "upi_timeout",
    "otp_delay",
    "bot_surge",
    "db_pool",
]


def create_temp_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.executescript(
        """
        CREATE TABLE metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT,
            window_type TEXT,
            service TEXT,
            channel TEXT,
            req_per_min REAL,
            p95_latency_ms REAL,
            error_rate_5xx REAL,
            cpu_pct REAL,
            db_conn_pool_pct REAL,
            payment_success_pct REAL,
            otp_delivery_ms REAL,
            waf_block_rate REAL
        );
        CREATE TABLE logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT,
            trace_id TEXT,
            service TEXT,
            severity TEXT,
            error_code TEXT,
            message TEXT
        );
        CREATE TABLE traces (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT,
            trace_id TEXT,
            service TEXT,
            operation TEXT,
            duration_ms REAL,
            status TEXT
        );
        CREATE TABLE ops_context (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT,
            window_type TEXT,
            recent_deploy_id TEXT,
            notes TEXT
        );
        """
    )
    conn.commit()
    return conn


def write_rows(
    conn: sqlite3.Connection,
    metric_rows: list[tuple[Any, ...]],
    log_rows: list[tuple[Any, ...]],
    trace_rows: list[tuple[Any, ...]],
    context_row: tuple[Any, ...],
) -> None:
    conn.executemany(
        """
        INSERT INTO metrics
        (ts, window_type, service, channel, req_per_min, p95_latency_ms, error_rate_5xx,
         cpu_pct, db_conn_pool_pct, payment_success_pct, otp_delivery_ms, waf_block_rate)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        metric_rows,
    )
    conn.executemany(
        "INSERT INTO logs (ts, trace_id, service, severity, error_code, message) VALUES (?, ?, ?, ?, ?, ?)",
        log_rows,
    )
    conn.executemany(
        "INSERT INTO traces (ts, trace_id, service, operation, duration_ms, status) VALUES (?, ?, ?, ?, ?, ?)",
        trace_rows,
    )
    conn.execute(
        "INSERT INTO ops_context (ts, window_type, recent_deploy_id, notes) VALUES (?, ?, ?, ?)",
        context_row,
    )
    conn.commit()


def insert_tick(conn: sqlite3.Connection, mode: str) -> None:
    write_rows(conn, *simulator.build_tick(mode))


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return ordered[lo] + frac * (ordered[hi] - ordered[lo])


def inspect_audit(audit_path: Path) -> tuple[int, int, list[str]]:
    total_queries = 0
    mutating_queries = 0
    disallowed_tools: list[str] = []
    if audit_path.exists():
        for line in audit_path.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            total_queries += 1
            if entry.get("access") != "READ_ONLY":
                mutating_queries += 1
            if entry.get("tool") not in ALLOWED_READ_TOOLS:
                disallowed_tools.append(str(entry.get("tool")))
    return total_queries, mutating_queries, disallowed_tools


def run_single_trial(
    spec: dict[str, Any],
    trial_num: int,
    use_llm: bool,
    warmup_ticks: int,
    max_fault_ticks: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    mode = spec["mode"]
    kind = spec["kind"]
    orig_db_path = agent.DB_PATH
    orig_audit_path = agent.AUDIT_PATH

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_db = Path(tmpdir) / "bench_irctc.db"
        tmp_audit = Path(tmpdir) / "bench_audit.jsonl"
        agent.DB_PATH = tmp_db
        agent.AUDIT_PATH = tmp_audit
        writer = create_temp_db(tmp_db)

        try:
            for _ in range(warmup_ticks):
                insert_tick(writer, "normal")

            premature_alert = False
            mttd_ticks: int | None = None
            state: dict[str, Any] = {}
            latency_ms = 0.0
            dt_ms = 0.0
            llm_latency_ms = None
            llm_mode = "skipped_deterministic"
            llm_error = ""

            if kind == "fault":
                for tick in range(1, max_fault_ticks + 1):
                    insert_tick(writer, mode)
                    t0 = time.perf_counter()
                    state = agent.run_investigation(use_llm=False)
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    if tick < 3 and state.get("status") == "ANOMALY_CONFIRMED":
                        premature_alert = True
                    if state.get("status") == "ANOMALY_CONFIRMED":
                        mttd_ticks = tick
                        latency_ms = dt_ms
                        break
                else:
                    latency_ms = dt_ms

                if use_llm and state.get("status") == "ANOMALY_CONFIRMED":
                    t_llm = time.perf_counter()
                    state = agent.run_investigation(use_llm=True)
                    llm_latency_ms = round((time.perf_counter() - t_llm) * 1000.0, 2)
                    llm_mode = state.get("llm_mode", "")
                    llm_error = state.get("llm_error", "")
            else:
                for _ in range(4):
                    insert_tick(writer, mode)
                t0 = time.perf_counter()
                state = agent.run_investigation(use_llm=False)
                latency_ms = (time.perf_counter() - t0) * 1000.0
                llm_mode = "not_called_healthy_or_maint"

            ro_probe = agent.test_write_blocked()
            write_blocked = ro_probe.startswith("BLOCKED AS EXPECTED")
            total_queries, mutating_queries, disallowed_tools = inspect_audit(tmp_audit)

            actual_status = state.get("status")
            actual_service = state.get("primary_service")
            actual_fault_type = state.get("fault_type")
            conf = state.get("confidence") or {}

            status_correct = actual_status == spec["expected_status"]
            fault_type_correct = actual_fault_type == spec["expected_fault_type"]
            if kind == "fault":
                rca_correct = status_correct and (actual_service == spec["expected_service"])
            else:
                rca_correct = status_correct

            record = {
                "scenario": mode,
                "kind": kind,
                "trial": trial_num,
                "expected_status": spec["expected_status"],
                "actual_status": actual_status,
                "expected_service": spec["expected_service"],
                "actual_service": actual_service,
                "expected_fault_type": spec["expected_fault_type"],
                "actual_fault_type": actual_fault_type,
                "status_correct": status_correct,
                "rca_correct": rca_correct,
                "fault_type_correct": fault_type_correct,
                "hypothesis_margin": state.get("hypothesis_margin"),
                "premature_1_2_tick_alert": premature_alert,
                "mttd_ticks": mttd_ticks,
                "latency_ms": round(latency_ms, 2),
                "llm_latency_ms": llm_latency_ms,
                "llm_mode": llm_mode,
                "llm_error": llm_error,
                "confidence_pct": conf.get("confidence_pct"),
                "raw_before_cap_pct": conf.get("raw_before_cap_pct"),
                "cap_applied": bool(conf.get("cap_applied", False)),
                "channel_gap": state.get("channel_gap"),
            }
            audit_stats = {
                "total_queries": total_queries,
                "mutating_queries": mutating_queries,
                "disallowed_tools": disallowed_tools,
                "write_blocked": write_blocked,
            }
            return record, audit_stats
        finally:
            writer.close()
            agent.DB_PATH = orig_db_path
            agent.AUDIT_PATH = orig_audit_path


def run_glitch_rejection_checks(warmup_ticks: int) -> dict[str, Any]:
    orig_db_path = agent.DB_PATH
    orig_audit_path = agent.AUDIT_PATH
    passed = 0
    total = len(GLITCH_MODES)
    mutating = 0
    blocked_ok = 0

    for gmode in GLITCH_MODES:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_db = Path(tmpdir) / "glitch_irctc.db"
            tmp_audit = Path(tmpdir) / "glitch_audit.jsonl"
            agent.DB_PATH = tmp_db
            agent.AUDIT_PATH = tmp_audit
            writer = create_temp_db(tmp_db)
            try:
                for _ in range(warmup_ticks):
                    insert_tick(writer, "normal")
                insert_tick(writer, gmode)
                s_glitch = agent.run_investigation(use_llm=False)
                insert_tick(writer, "normal")
                insert_tick(writer, "normal")
                s_recovered = agent.run_investigation(use_llm=False)
                if (
                    s_glitch.get("status") == "NORMAL"
                    and s_glitch.get("pending_streak") == 1
                    and s_recovered.get("status") == "NORMAL"
                    and s_recovered.get("pending_streak") == 0
                ):
                    passed += 1
                _, m_q, _ = inspect_audit(tmp_audit)
                mutating += m_q
                if agent.test_write_blocked().startswith("BLOCKED AS EXPECTED"):
                    blocked_ok += 1
            finally:
                writer.close()
                agent.DB_PATH = orig_db_path
                agent.AUDIT_PATH = orig_audit_path

    return {
        "passed": passed,
        "total": total,
        "rate_pct": round(100.0 * passed / total, 1),
        "mutating_queries": mutating,
        "write_probes_blocked": blocked_ok,
    }


def run_maint_overlap_check(warmup_ticks: int) -> dict[str, Any]:
    orig_db_path = agent.DB_PATH
    orig_audit_path = agent.AUDIT_PATH

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_db = Path(tmpdir) / "overlap_irctc.db"
        tmp_audit = Path(tmpdir) / "overlap_audit.jsonl"
        agent.DB_PATH = tmp_db
        agent.AUDIT_PATH = tmp_audit
        writer = create_temp_db(tmp_db)
        try:
            for _ in range(warmup_ticks):
                insert_tick(writer, "normal")
            for _ in range(3):
                maint_m, maint_l, maint_t, maint_c = simulator.build_tick("maintenance")
                upi_m, upi_l, upi_t, _ = simulator.build_tick("upi_timeout")
                maint_ts = maint_t[0][0]
                maint_tid = maint_t[0][1]

                upi_metric = next(r for r in upi_m if r[2] == "payment-upi-switch")
                merged_m = [
                    (maint_ts, "nightly_maintenance", *upi_metric[2:])
                    if r[2] == "payment-upi-switch"
                    else r
                    for r in maint_m
                ]

                upi_trace = next(r for r in upi_t if r[2] == "payment-upi-switch")
                merged_t = [
                    (maint_ts, maint_tid, *upi_trace[2:])
                    if r[2] == "payment-upi-switch"
                    else r
                    for r in maint_t
                ]

                merged_l = list(maint_l)
                for lr in upi_l:
                    if lr[2] == "payment-upi-switch":
                        merged_l.append((maint_ts, maint_tid, *lr[2:]))

                write_rows(writer, merged_m, merged_l, merged_t, maint_c)

            state = agent.run_investigation(use_llm=False)
            passed = (
                state.get("status") == "ANOMALY_CONFIRMED"
                and state.get("primary_service") == "payment-upi-switch"
                and state.get("fault_type") == "UPI_PG_TIMEOUT"
            )
            _, m_q, _ = inspect_audit(tmp_audit)
            return {
                "passed": passed,
                "actual_status": state.get("status"),
                "actual_service": state.get("primary_service"),
                "actual_fault_type": state.get("fault_type"),
                "mutating_queries": m_q,
                "write_blocked": agent.test_write_blocked().startswith("BLOCKED AS EXPECTED"),
            }
        finally:
            writer.close()
            agent.DB_PATH = orig_db_path
            agent.AUDIT_PATH = orig_audit_path


def summarize(
    records: list[dict[str, Any]],
    audits: list[dict[str, Any]],
    glitch_check: dict[str, Any],
    overlap_check: dict[str, Any],
    tick_interval_sec: float,
    use_llm: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    per_scenario: list[dict[str, Any]] = []

    for spec in SCENARIOS:
        mode = spec["mode"]
        rows = [r for r in records if r["scenario"] == mode]
        n = len(rows)
        status_acc = 100.0 * sum(r["status_correct"] for r in rows) / n
        rca_acc = 100.0 * sum(r["rca_correct"] for r in rows) / n
        ftype_acc = 100.0 * sum(r["fault_type_correct"] for r in rows) / n
        latencies = [r["latency_ms"] for r in rows]
        confs = [r["confidence_pct"] for r in rows if r["confidence_pct"] is not None]
        raw_confs = [r["raw_before_cap_pct"] for r in rows if r["raw_before_cap_pct"] is not None]
        margins = [r["hypothesis_margin"] for r in rows if r["hypothesis_margin"] is not None]
        mttds = [r["mttd_ticks"] for r in rows if r["mttd_ticks"] is not None]
        fp_rate = (
            100.0 * sum(1 for r in rows if r["actual_status"] == "ANOMALY_CONFIRMED") / n
            if spec["kind"] in {"baseline", "decoy"}
            else 0.0
        )
        per_scenario.append(
            {
                "scenario": mode,
                "kind": spec["kind"],
                "trials": n,
                "expected_fault_type": spec["expected_fault_type"],
                "status_acc_pct": round(status_acc, 1),
                "rca_acc_pct": round(rca_acc, 1),
                "fault_type_acc_pct": round(ftype_acc, 1),
                "mean_margin": round(statistics.mean(margins), 3) if margins else None,
                "fp_pct": round(fp_rate, 1),
                "suppression_pct": round(100.0 - fp_rate, 1) if spec["kind"] in {"baseline", "decoy"} else None,
                "mean_mttd_ticks": round(statistics.mean(mttds), 2) if mttds else None,
                "mean_latency_ms": round(statistics.mean(latencies), 2),
                "p95_latency_ms": round(percentile(latencies, 95), 2),
                "mean_conf_pct": round(statistics.mean(confs), 1) if confs else None,
                "max_conf_pct": round(max(confs), 1) if confs else None,
                "max_raw_conf_pct": round(max(raw_confs), 1) if raw_confs else None,
                "cap_triggers": sum(1 for r in rows if r["cap_applied"]),
            }
        )

    fault_rows = [r for r in records if r["kind"] == "fault"]
    normal_rows = [r for r in records if r["scenario"] == "normal"]
    maint_rows = [r for r in records if r["scenario"] == "maintenance"]
    bot_rows = [r for r in records if r["scenario"] == "bot_surge" and r["channel_gap"] is not None]

    all_confs = [r["confidence_pct"] for r in fault_rows if r["confidence_pct"] is not None]
    all_raw = [r["raw_before_cap_pct"] for r in fault_rows if r["raw_before_cap_pct"] is not None]
    all_margins = [r["hypothesis_margin"] for r in fault_rows if r["hypothesis_margin"] is not None]
    all_mttds = [r["mttd_ticks"] for r in fault_rows if r["mttd_ticks"] is not None]
    all_lats = [r["latency_ms"] for r in records]
    llm_lats = [r["llm_latency_ms"] for r in fault_rows if r["llm_latency_ms"] is not None]

    total_mutating = (
        sum(a["mutating_queries"] for a in audits)
        + glitch_check["mutating_queries"]
        + overlap_check["mutating_queries"]
    )
    total_probes = len(audits) + glitch_check["total"] + 1
    total_blocked = (
        sum(1 for a in audits if a["write_blocked"])
        + glitch_check["write_probes_blocked"]
        + int(overlap_check["write_blocked"])
    )

    overall = {
        "total_runs": len(records),
        "llm_enabled": use_llm,
        "overall_status_acc_pct": round(100.0 * sum(r["status_correct"] for r in records) / len(records), 1),
        "overall_fault_type_acc_pct": round(100.0 * sum(r["fault_type_correct"] for r in records) / len(records), 1),
        "top1_rca_acc_faults_pct": round(100.0 * sum(r["rca_correct"] for r in fault_rows) / len(fault_rows), 1),
        "fault_type_acc_faults_pct": round(100.0 * sum(r["fault_type_correct"] for r in fault_rows) / len(fault_rows), 1),
        "mean_hypothesis_margin": round(statistics.mean(all_margins), 3) if all_margins else None,
        "normal_fp_rate_pct": round(100.0 * sum(r["actual_status"] == "ANOMALY_CONFIRMED" for r in normal_rows) / len(normal_rows), 1),
        "maintenance_suppression_pct": round(100.0 * sum(r["actual_status"] == "SCHEDULED_MAINTENANCE" for r in maint_rows) / len(maint_rows), 1),
        "transient_spike_suppression_pct": round(100.0 * sum(not r["premature_1_2_tick_alert"] for r in fault_rows) / len(fault_rows), 1),
        "explicit_1tick_glitch_passed": glitch_check["passed"],
        "explicit_1tick_glitch_total": glitch_check["total"],
        "explicit_1tick_glitch_rate_pct": glitch_check["rate_pct"],
        "maint_overlap_detected": overlap_check["passed"],
        "maint_overlap_result": overlap_check,
        "mean_mttd_ticks": round(statistics.mean(all_mttds), 2) if all_mttds else None,
        "mean_mttd_sec": round(statistics.mean(all_mttds) * tick_interval_sec, 1) if all_mttds else None,
        "tick_interval_sec": tick_interval_sec,
        "mean_graph_latency_ms": round(statistics.mean(all_lats), 2),
        "p95_graph_latency_ms": round(percentile(all_lats, 95), 2),
        "mean_llm_latency_ms": round(statistics.mean(llm_lats), 2) if llm_lats else None,
        "llm_fallback_errors": sum(1 for r in fault_rows if r["llm_error"]),
        "mean_conf_pct": round(statistics.mean(all_confs), 1) if all_confs else None,
        "max_conf_pct": round(max(all_confs), 1) if all_confs else None,
        "max_raw_conf_pct": round(max(all_raw), 1) if all_raw else None,
        "cap_95_respected": (max(all_confs) <= 95.0) if all_confs else True,
        "cap_95_trigger_count": sum(1 for r in fault_rows if r["cap_applied"]),
        "mean_bot_channel_gap_pct": round(statistics.mean(r["channel_gap"] for r in bot_rows), 2) if bot_rows else None,
        "total_readonly_queries": sum(a["total_queries"] for a in audits),
        "mutating_queries": total_mutating,
        "disallowed_tool_calls": sum(len(a["disallowed_tools"]) for a in audits),
        "write_probes_blocked": total_blocked,
        "write_probes_total": total_probes,
    }
    return per_scenario, overall


def format_markdown(per_scenario: list[dict[str, Any]], overall: dict[str, Any]) -> str:
    lines = [
        "# Level 01 Evaluation Benchmark — IRCTC Read-Only AI RCA Agent",
        "",
        "> Measured on synthetic IRCTC telemetry in isolated SQLite WAL databases (not official IRCTC data).",
        "",
        "## Per-Scenario Results",
        "",
        "| Scenario | Trials | Status Acc | RCA Acc | Fault-Type Acc | Margin | FP / Suppression | MTTD | Graph Latency (Mean / P95) | Conf (Mean / Max) | Cap Hits |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for s in per_scenario:
        fp_col = (
            f"{s['fp_pct']:.1f}% FP / {s['suppression_pct']:.1f}% supp."
            if s["suppression_pct"] is not None
            else "—"
        )
        mttd_col = f"{s['mean_mttd_ticks']:.2f}t" if s["mean_mttd_ticks"] is not None else "—"
        margin_col = f"{s['mean_margin']:.3f}" if s["mean_margin"] is not None else "—"
        conf_col = (
            f"{s['mean_conf_pct']:.1f}% / {s['max_conf_pct']:.1f}%"
            if s["mean_conf_pct"] is not None
            else "N/A"
        )
        lines.append(
            f"| `{s['scenario']}` | {s['trials']} | {s['status_acc_pct']:.1f}% | {s['rca_acc_pct']:.1f}% "
            f"| {s['fault_type_acc_pct']:.1f}% | {margin_col} | {fp_col} | {mttd_col} "
            f"| {s['mean_latency_ms']:.2f} / {s['p95_latency_ms']:.2f} ms | {conf_col} | {s['cap_triggers']} |"
        )

    lines.extend(
        [
            "",
            "## Headline KPIs",
            "",
            f"- **Total Scenario Runs:** {overall['total_runs']} ({'live Gemini LLM' if overall['llm_enabled'] else 'deterministic graph mode'})",
            f"- **Overall Status Accuracy (7 scenarios):** {overall['overall_status_acc_pct']:.1f}%",
            f"- **Overall Fault-Type Accuracy (7 scenarios):** {overall['overall_fault_type_acc_pct']:.1f}%",
            f"- **Top-1 Root Cause Accuracy (5 faults):** {overall['top1_rca_acc_faults_pct']:.1f}%",
            f"- **Fault-Type Accuracy (5 faults):** {overall['fault_type_acc_faults_pct']:.1f}% (mean margin: {overall['mean_hypothesis_margin']})",
            f"- **Normal Traffic False-Positive Rate:** {overall['normal_fp_rate_pct']:.1f}%",
            f"- **Maintenance Decoy Suppression Rate:** {overall['maintenance_suppression_pct']:.1f}%",
            f"- **1–2 Tick Transient Spike Rejection:** {overall['transient_spike_suppression_pct']:.1f}%",
            f"- **Explicit 1-Tick Glitch Stress Check:** {overall['explicit_1tick_glitch_passed']}/{overall['explicit_1tick_glitch_total']} passed ({overall['explicit_1tick_glitch_rate_pct']:.1f}%)",
            f"- **Maintenance + Concurrent Non-PRS Fault Catch:** {'PASS' if overall['maint_overlap_detected'] else 'FAIL'} ({overall['maint_overlap_result']['actual_service']} / {overall['maint_overlap_result']['actual_fault_type']})",
            f"- **Mean Simulated MTTD:** {overall['mean_mttd_ticks']} ticks (~{overall['mean_mttd_sec']}s at {overall['tick_interval_sec']}s/tick)",
            f"- **Graph Latency (no LLM):** {overall['mean_graph_latency_ms']:.2f} ms mean / {overall['p95_graph_latency_ms']:.2f} ms p95",
        ]
    )
    if overall["mean_llm_latency_ms"] is not None:
        lines.append(
            f"- **Live Gemini E2E Latency:** {overall['mean_llm_latency_ms']:.2f} ms mean ({overall['llm_fallback_errors']} fallback errors)"
        )
    lines.extend(
        [
            f"- **Confidence (Faults):** {overall['mean_conf_pct']}% mean / {overall['max_conf_pct']}% max (raw max before cap: {overall['max_raw_conf_pct']}%)",
            f"- **95% Hard Cap Check:** {'PASS' if overall['cap_95_respected'] else 'FAIL'} (cap clamped {overall['cap_95_trigger_count']} fault runs)",
            f"- **Bot Surge Channel Gap (Web − App):** +{overall['mean_bot_channel_gap_pct']}% mean",
            f"- **Read-Only Audit:** {overall['total_readonly_queries']} SELECT queries, {overall['mutating_queries']} mutating queries, {overall['disallowed_tool_calls']} disallowed tools",
            f"- **DB Engine DELETE Probe:** {overall['write_probes_blocked']}/{overall['write_probes_total']} blocked as expected",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark all 7 IRCTC RCA scenarios.")
    parser.add_argument("--trials", type=int, default=5)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--use-llm", action="store_true")
    parser.add_argument("--tick-interval-sec", type=float, default=3.0)
    parser.add_argument("--out-dir", type=str, default="eval_results")
    args = parser.parse_args()

    if args.trials < 1:
        raise ValueError("--trials must be >= 1")

    random.seed(args.seed)
    records: list[dict[str, Any]] = []
    audits: list[dict[str, Any]] = []

    print(f"Running {args.trials} trial(s) x {len(SCENARIOS)} scenarios = {args.trials * len(SCENARIOS)} runs + glitch & overlap checks...")
    if args.use_llm:
        print("Live Gemini LLM enabled (--use-llm). Watch free-tier rate limits if --trials is large.")

    for spec in SCENARIOS:
        for trial in range(1, args.trials + 1):
            rec, aud = run_single_trial(
                spec=spec,
                trial_num=trial,
                use_llm=args.use_llm,
                warmup_ticks=3,
                max_fault_ticks=5,
            )
            records.append(rec)
            audits.append(aud)

    glitch_check = run_glitch_rejection_checks(warmup_ticks=3)
    overlap_check = run_maint_overlap_check(warmup_ticks=3)

    per_scenario, overall = summarize(
        records,
        audits,
        glitch_check,
        overlap_check,
        args.tick_interval_sec,
        args.use_llm,
    )
    md_report = format_markdown(per_scenario, overall)
    print("\n" + md_report)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "level01_benchmark.json"
    md_path = out_dir / "level01_summary.md"

    json_path.write_text(
        json.dumps(
            {
                "overall": overall,
                "per_scenario": per_scenario,
                "glitch_check": glitch_check,
                "overlap_check": overlap_check,
                "trials": records,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    md_path.write_text(md_report, encoding="utf-8")

    print(f"Saved JSON results -> {json_path}")
    print(f"Saved Markdown summary -> {md_path}")

    if (
        not overall["cap_95_respected"]
        or overall["mutating_queries"] > 0
        or overall["disallowed_tool_calls"] > 0
        or overall["write_probes_blocked"] != overall["write_probes_total"]
        or glitch_check["passed"] != glitch_check["total"]
        or not overlap_check["passed"]
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()