from remediation import ApprovalPackage, build_approval_package
import json
import os
import re
import sqlite3
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypedDict

from dotenv import load_dotenv
from google import genai
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

load_dotenv()

IST = timezone(timedelta(hours=5, minutes=30))
DATA_DIR = Path("data")
DB_PATH = DATA_DIR / "irctc_live.db"
AUDIT_PATH = DATA_DIR / "audit_log.jsonl"

KNOWN_FAULT_TYPES = [
    "TATKAL_AUTH_SATURATION",
    "UPI_PG_TIMEOUT",
    "AADHAAR_OTP_DELAY",
    "BOT_SCRAPER_SURGE",
    "DB_POOL_EXHAUSTION",
    "NIGHTLY_MAINTENANCE_DECOY",
]

ALL_SERVICES = (
    "waf-edge",
    "api-gateway",
    "auth-service",
    "aadhaar-otp-gateway",
    "prs-booking-engine",
    "payment-upi-switch",
)

SERVICE_TOPOLOGY: dict[str, list[str]] = {
    "waf-edge": ["api-gateway"],
    "api-gateway": [
        "auth-service",
        "aadhaar-otp-gateway",
        "prs-booking-engine",
        "payment-upi-switch",
    ],
    "auth-service": ["prs-booking-engine"],
    "aadhaar-otp-gateway": ["prs-booking-engine"],
    "prs-booking-engine": ["payment-upi-switch"],
    "payment-upi-switch": [],
}

BASELINES: dict[str, dict[str, tuple[float, float]]] = {
    "off_peak": {
        "p95_latency_ms": (290.0, 60.0),
        "error_rate_5xx": (0.18, 0.08),
        "cpu_pct": (34.0, 7.0),
        "db_conn_pool_pct": (32.0, 7.0),
        "payment_success_pct": (97.8, 0.8),
        "otp_delivery_ms": (2100.0, 500.0),
        "waf_block_rate": (1.3, 0.4),
    },
    "tatkal_ac": {
        "p95_latency_ms": (980.0, 220.0),
        "error_rate_5xx": (0.60, 0.25),
        "cpu_pct": (70.0, 8.0),
        "db_conn_pool_pct": (65.0, 8.0),
        "payment_success_pct": (93.2, 1.5),
        "otp_delivery_ms": (4200.0, 900.0),
        "waf_block_rate": (6.2, 1.8),
    },
}

TRACKED_METRICS = tuple(BASELINES["off_peak"].keys())

FORBIDDEN_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|DETACH|VACUUM|PRAGMA)\b",
    re.IGNORECASE,
)


def open_readonly_db() -> sqlite3.Connection:
    uri = f"{DB_PATH.resolve().as_uri()}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=5)


def audit_read(tool_name: str, params: dict[str, Any], rows_returned: int) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    entry = {
        "ts": datetime.now(IST).isoformat(timespec="seconds"),
        "tool": tool_name,
        "access": "READ_ONLY",
        "params": params,
        "rows": rows_returned,
    }
    with AUDIT_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def ro_query(tool_name: str, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    cleaned = sql.strip()
    if not cleaned.upper().startswith("SELECT") or ";" in cleaned or FORBIDDEN_SQL_RE.search(cleaned):
        raise PermissionError("Blocked: agent allows single SELECT statements only.")
    conn = open_readonly_db()
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute(cleaned, params).fetchall()]
        audit_read(tool_name, {"sql_params": list(params)}, len(rows))
        return rows
    finally:
        conn.close()


def test_write_blocked() -> str:
    if not DB_PATH.exists():
        return "Database not found yet. Start simulator.py first."
    conn = open_readonly_db()
    try:
        conn.execute("DELETE FROM metrics WHERE id = 1")
        return "UNEXPECTED: write succeeded!"
    except sqlite3.OperationalError as exc:
        return f"BLOCKED AS EXPECTED -> sqlite3.OperationalError: {exc}"
    finally:
        conn.close()


def compute_confidence(
    signal_agreement: float,
    trace_causality: float,
    baseline_strength: float,
    alternatives_ruled_out: float,
    log_coverage: float,
    penalties: float = 0.0,
) -> dict[str, Any]:
    raw = (
        0.30 * signal_agreement
        + 0.25 * trace_causality
        + 0.20 * baseline_strength
        + 0.15 * alternatives_ruled_out
        + 0.10 * log_coverage
        - penalties
    )
    capped = min(0.95, max(0.10, round(raw, 4)))
    band = "HIGH" if capped >= 0.80 else "MEDIUM" if capped >= 0.55 else "LOW_ESCALATE"
    return {
        "confidence_pct": round(capped * 100, 1),
        "raw_before_cap_pct": round(raw * 100, 1),
        "cap_applied": raw > 0.95,
        "band": band,
        "factors": {
            "signal_agreement": round(signal_agreement, 2),
            "trace_causality": round(trace_causality, 2),
            "baseline_strength": round(baseline_strength, 2),
            "alternatives_ruled_out": round(alternatives_ruled_out, 2),
            "log_coverage": round(log_coverage, 2),
            "penalties": round(penalties, 2),
        },
    }


def z_score(val: float, mean: float, std: float) -> float:
    return abs(val - mean) / max(std, 0.01)


def is_tick_bad(row: dict[str, Any]) -> tuple[bool, list[str]]:
    reasons = []
    if row["p95_latency_ms"] > 3500:
        reasons.append(f"p95_latency={row['p95_latency_ms']:.0f}ms (>3500)")
    if row["error_rate_5xx"] >= 5.0:
        reasons.append(f"5xx={row['error_rate_5xx']:.1f}% (>=5.0%)")
    if row["cpu_pct"] >= 92.0:
        reasons.append(f"cpu={row['cpu_pct']:.1f}% (>=92%)")
    if row["db_conn_pool_pct"] >= 92.0:
        reasons.append(f"db_pool={row['db_conn_pool_pct']:.1f}% (>=92%)")
    if row["payment_success_pct"] < 85.0:
        reasons.append(f"payment_ok={row['payment_success_pct']:.1f}% (<85%)")
    if row["otp_delivery_ms"] > 15000:
        reasons.append(f"otp_p95={row['otp_delivery_ms']:.0f}ms (>15000)")
    if row["waf_block_rate"] >= 25.0:
        reasons.append(f"waf_block={row['waf_block_rate']:.1f}% (>=25%)")
    return bool(reasons), reasons


def compute_adaptive_baselines(
    metrics: list[dict[str, Any]],
    window_type: str,
) -> dict[str, tuple[float, float]]:
    prior = BASELINES.get(window_type, BASELINES["off_peak"])
    healthy_rows = [
        r for r in metrics if r.get("window_type") == window_type and not is_tick_bad(r)[0]
    ]
    if len(healthy_rows) < 6:
        return prior

    blended: dict[str, tuple[float, float]] = {}
    for col in TRACKED_METRICS:
        prior_mean, prior_std = prior[col]
        vals = [float(r[col]) for r in healthy_rows if r.get(col) is not None]
        if len(vals) < 6:
            blended[col] = (prior_mean, prior_std)
            continue
        live_mean = statistics.mean(vals)
        live_std = statistics.pstdev(vals)
        blended[col] = (
            round(0.4 * live_mean + 0.6 * prior_mean, 3),
            round(max(live_std, prior_std), 3),
        )
    return blended


def localize_primary_service(breaches: list[dict[str, Any]]) -> tuple[str, str]:
    specialized = [b for b in breaches if b["service"] != "api-gateway"]
    candidates = specialized if specialized else breaches
    breached_names = {b["service"] for b in candidates}

    if len(breached_names) == 1:
        origin = next(iter(breached_names))
        had_gw = any(b["service"] == "api-gateway" for b in breaches)
        note = (
            f"Isolated origin={origin} (api-gateway filtered as upstream symptom)."
            if had_gw and origin != "api-gateway"
            else f"Single breached origin service={origin}."
        )
        return origin, note

    leaves = [
        b for b in candidates
        if not any(dep in breached_names for dep in SERVICE_TOPOLOGY.get(b["service"], []))
    ]
    ranked = sorted(leaves if leaves else candidates, key=lambda x: x["severity_rank"], reverse=True)
    origin = ranked[0]["service"]
    others = sorted(breached_names - {origin})
    return origin, f"Co-breaches detected ({', '.join(others)}); deepest ranked origin={origin}."


def score_all_hypotheses(
    window_type: str,
    primary_service: str,
    latest_metrics: dict[str, Any],
    channel_gap: float,
    error_logs: list[dict[str, Any]],
    slow_traces: list[dict[str, Any]],
    recent_deploy_id: str,
) -> list[tuple[str, float]]:
    codes = {log["error_code"] for log in error_logs}
    ops = {t["operation"] for t in slow_traces if t["service"] == primary_service}

    scores = {
        "TATKAL_AUTH_SATURATION": (
            (0.35 if primary_service == "auth-service" else 0.0)
            + (0.25 if latest_metrics.get("cpu_pct", 0) >= 92.0 else 0.0)
            + (0.10 if window_type == "tatkal_ac" else 0.0)
            + (0.20 if "AUTH_CPU_SAT" in codes else 0.0)
            + (0.10 if "verify_session" in ops else 0.0)
        ),
        "UPI_PG_TIMEOUT": (
            (0.35 if primary_service == "payment-upi-switch" else 0.0)
            + (0.25 if latest_metrics.get("payment_success_pct", 100) < 85.0 else 0.0)
            + (0.10 if latest_metrics.get("p95_latency_ms", 0) >= 6000.0 else 0.0)
            + (0.20 if "PG_TIMEOUT" in codes else 0.0)
            + (0.10 if "confirm_upi" in ops else 0.0)
        ),
        "AADHAAR_OTP_DELAY": (
            (0.35 if primary_service == "aadhaar-otp-gateway" else 0.0)
            + (0.25 if latest_metrics.get("otp_delivery_ms", 0) > 15000.0 else 0.0)
            + (0.10 if window_type == "tatkal_ac" else 0.0)
            + (0.20 if "OTP_GATEWAY_LAG" in codes else 0.0)
            + (0.10 if "verify_otp" in ops else 0.0)
        ),
        "BOT_SCRAPER_SURGE": (
            (0.35 if primary_service == "waf-edge" else 0.0)
            + (0.20 if latest_metrics.get("waf_block_rate", 0) >= 25.0 else 0.0)
            + (0.15 if channel_gap > 8.0 else 0.0)
            + (0.20 if "WAF_403_BOT" in codes else 0.0)
            + (0.10 if "filter_request" in ops else 0.0)
        ),
        "DB_POOL_EXHAUSTION": (
            (0.35 if primary_service == "prs-booking-engine" else 0.0)
            + (0.25 if latest_metrics.get("db_conn_pool_pct", 0) >= 92.0 else 0.0)
            + (0.05 if latest_metrics.get("cpu_pct", 100) < 75.0 else 0.0)
            + (0.05 if recent_deploy_id not in ("", "none", None) else 0.0)
            + (0.20 if "DB_POOL_EXHAUSTED" in codes else 0.0)
            + (0.10 if "lock_berth" in ops else 0.0)
        ),
    }
    return sorted(((k, round(v, 3)) for k, v in scores.items()), key=lambda x: x[1], reverse=True)


class IncidentReport(BaseModel):
    summary: str = Field(description="1-2 sentence explanation of what went wrong and where.")
    root_cause: str = Field(description="Primary diagnosed root cause tied to verified data.")
    why_it_happened: str = Field(description="Causal chain linking logs, traces, metrics, and context.")
    ruled_out: list[str] = Field(description="Other services/causes checked and ruled out.")
    recommended_readonly_checks: list[str] = Field(description="Safe next checks for engineers (no writes).")


class AgentState(TypedDict, total=False):
    status: str
    window_type: str
    metrics: list[dict[str, Any]]
    context: dict[str, Any]
    breaches: list[dict[str, Any]]
    channel_gap: float
    primary_service: str
    origin_note: str
    fault_type: str
    hypothesis_scores: dict[str, float]
    hypothesis_margin: float
    pending_streak: int
    pending_service: str
    latest_ts: str
    error_logs: list[dict[str, Any]]
    slow_traces: list[dict[str, Any]]
    ruled_out_services: list[str]
    confidence: dict[str, Any]
    report: dict[str, Any]
    llm_mode: str
    llm_error: str
    use_llm: bool
    approval_package: dict[str, Any] | None
    gate_status: str
    changes_applied: bool


def observe_node(state: AgentState) -> AgentState:
    if not DB_PATH.exists():
        return {"status": "WAITING_FOR_SIMULATOR"}

    metrics = ro_query(
        "get_recent_metrics",
        """
        SELECT ts, window_type, service, channel, req_per_min, p95_latency_ms,
               error_rate_5xx, cpu_pct, db_conn_pool_pct, payment_success_pct,
               otp_delivery_ms, waf_block_rate
        FROM metrics
        ORDER BY id DESC
        LIMIT 160
        """,
    )
    if not metrics:
        return {"status": "WAITING_FOR_SIMULATOR"}

    ctx_rows = ro_query(
        "get_ops_context",
        "SELECT ts, window_type, recent_deploy_id, notes FROM ops_context ORDER BY id DESC LIMIT 1",
    )
    context = ctx_rows[0] if ctx_rows else {"window_type": "off_peak", "recent_deploy_id": "none", "notes": ""}
    return {
        "metrics": metrics,
        "context": context,
        "window_type": context["window_type"],
        "latest_ts": metrics[0]["ts"],
    }


def detect_node(state: AgentState) -> AgentState:
    if state.get("status") == "WAITING_FOR_SIMULATOR":
        return {}

    window_type = state["window_type"]
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in state["metrics"]:
        key = (row["service"], row["channel"])
        grouped.setdefault(key, [])
        if len(grouped[key]) < 3:
            grouped[key].append(row)

    base = compute_adaptive_baselines(state["metrics"], window_type)
    breaches: list[dict[str, Any]] = []
    max_pending_streak = 0
    pending_service = ""

    gw_web_err = gw_app_err = waf_web_err = waf_app_err = 0.0

    for (service, channel), rows in grouped.items():
        if service == "api-gateway" and channel == "web":
            gw_web_err = rows[0]["error_rate_5xx"]
        elif service == "api-gateway" and channel == "mobile_app":
            gw_app_err = rows[0]["error_rate_5xx"]
        elif service == "waf-edge" and channel == "web":
            waf_web_err = rows[0]["error_rate_5xx"]
        elif service == "waf-edge" and channel == "mobile_app":
            waf_app_err = rows[0]["error_rate_5xx"]

        streak = 0
        first_reasons: list[str] = []
        for idx, r in enumerate(rows):
            bad, reasons = is_tick_bad(r)
            if bad:
                if idx == 0:
                    first_reasons = reasons
                streak += 1
            else:
                break

        if 0 < streak < 3 and service != "api-gateway" and streak > max_pending_streak:
            max_pending_streak = streak
            pending_service = service

        if len(rows) < 3 or streak < 3:
            continue

        latest = rows[0]
        max_z = max(z_score(latest[col], *base[col]) for col in TRACKED_METRICS)
        breaches.append({
            "service": service,
            "channel": channel,
            "reasons": first_reasons,
            "max_z": round(max_z, 2),
            "severity_rank": len(first_reasons) * 10 + max_z,
            "latest": latest,
        })

    channel_gap = round(max(gw_web_err - gw_app_err, waf_web_err - waf_app_err), 2)

    if window_type == "nightly_maintenance":
        non_prs_breaches = [b for b in breaches if b["service"] != "prs-booking-engine"]
        if not non_prs_breaches:
            return {
                "status": "SCHEDULED_MAINTENANCE",
                "primary_service": "prs-booking-engine",
                "fault_type": "NIGHTLY_MAINTENANCE_DECOY",
                "origin_note": "Expected nightly PRS maintenance (11:45 PM - 12:20 AM IST); unrelated services healthy.",
                "breaches": [],
                "channel_gap": channel_gap,
                "pending_streak": 0,
                "pending_service": "",
            }
        breaches = non_prs_breaches

    if not breaches:
        return {
            "status": "NORMAL",
            "breaches": [],
            "channel_gap": channel_gap,
            "fault_type": "NONE",
            "origin_note": "",
            "pending_streak": max_pending_streak,
            "pending_service": pending_service,
        }

    primary, origin_note = localize_primary_service(breaches)
    ranked = sorted(
        breaches,
        key=lambda x: (x["service"] == primary, x["severity_rank"]),
        reverse=True,
    )

    return {
        "status": "ANOMALY_CONFIRMED",
        "breaches": ranked,
        "channel_gap": channel_gap,
        "primary_service": primary,
        "origin_note": origin_note,
        "pending_streak": 3,
        "pending_service": primary,
    }


def route_after_detect(state: AgentState) -> str:
    return "investigate" if state.get("status") == "ANOMALY_CONFIRMED" else END


def investigate_node(state: AgentState) -> AgentState:
    svc = state["primary_service"]

    recent_traces = ro_query(
        "inspect_slow_traces",
        """
        SELECT ts, trace_id, service, operation, duration_ms, status
        FROM traces
        ORDER BY id DESC
        LIMIT 18
        """,
    )
    recent_trace_ids = sorted({t["trace_id"] for t in recent_traces if t.get("trace_id")})
    slow_traces = [t for t in recent_traces if t["status"] == "ERROR"]

    if recent_trace_ids:
        placeholders = ",".join("?" for _ in recent_trace_ids)
        logs = ro_query(
            "query_error_logs",
            f"""
            SELECT ts, trace_id, service, severity, error_code, message
            FROM logs
            WHERE severity IN ('ERROR', 'WARN') AND service = ? AND trace_id IN ({placeholders})
            ORDER BY id DESC
            LIMIT 8
            """,
            (svc, *recent_trace_ids),
        )
    else:
        logs = []

    return {"error_logs": logs, "slow_traces": slow_traces}


def correlate_node(state: AgentState) -> AgentState:
    breached_services = {b["service"] for b in state["breaches"]}
    ruled_out = sorted(set(ALL_SERVICES) - breached_services)
    top_latest = state["breaches"][0]["latest"]

    ranked_hypotheses = score_all_hypotheses(
        window_type=state["window_type"],
        primary_service=state["primary_service"],
        latest_metrics=top_latest,
        channel_gap=state["channel_gap"],
        error_logs=state["error_logs"],
        slow_traces=state["slow_traces"],
        recent_deploy_id=state["context"].get("recent_deploy_id", "none"),
    )

    top_label, top_score = ranked_hypotheses[0]
    second_score = ranked_hypotheses[1][1] if len(ranked_hypotheses) > 1 else 0.0
    margin = round(top_score - second_score, 3)

    fault_type = top_label if top_score >= 0.45 else "UNKNOWN_OR_MULTI_FAULT"
    return {
        "ruled_out_services": ruled_out,
        "fault_type": fault_type,
        "hypothesis_scores": dict(ranked_hypotheses),
        "hypothesis_margin": margin,
    }


def score_confidence_node(state: AgentState) -> AgentState:
    svc = state["primary_service"]
    has_metric = any(b["service"] == svc for b in state["breaches"])
    has_log = len(state["error_logs"]) > 0
    has_trace = any(t["service"] == svc for t in state["slow_traces"])

    stream_count = int(has_metric) + int(has_log) + int(has_trace)
    signal_agreement = 1.0 if stream_count == 3 else 0.65 if stream_count == 2 else 0.30
    trace_causality = 1.0 if has_trace else 0.40

    max_z = max((b["max_z"] for b in state["breaches"] if b["service"] == svc), default=0.0)
    baseline_strength = min(1.0, max_z / 6.0)
    alternatives_ruled_out = len(state["ruled_out_services"]) / 5.0
    log_coverage = min(1.0, len(state["error_logs"]) / 3.0)

    distinct_backend = {b["service"] for b in state["breaches"] if b["service"] != "api-gateway"}
    penalties = 0.0
    if not has_trace:
        penalties += 0.15
    if len(distinct_backend) > 2:
        penalties += 0.20
    if state.get("hypothesis_margin", 1.0) < 0.25:
        penalties += 0.10

    conf = compute_confidence(
        signal_agreement=signal_agreement,
        trace_causality=trace_causality,
        baseline_strength=baseline_strength,
        alternatives_ruled_out=alternatives_ruled_out,
        log_coverage=log_coverage,
        penalties=penalties,
    )
    return {"confidence": conf}


def fallback_report(state: AgentState) -> dict[str, Any]:
    top = state["breaches"][0]
    svc = top["service"]
    fault_type = state.get("fault_type", "UNKNOWN_OR_MULTI_FAULT")
    reasons = ", ".join(top["reasons"])
    deploy = state["context"].get("recent_deploy_id", "none")
    log_msg = state["error_logs"][0]["message"] if state["error_logs"] else "No matching error log."
    origin_note = state.get("origin_note", "")
    return {
        "summary": f"Auto-detected {fault_type} on {svc} ({top['channel']}): {reasons}.",
        "root_cause": f"{fault_type} at {svc} corroborated across fresh 3-tick telemetry (deploy={deploy}).",
        "why_it_happened": f"{origin_note} Evidence: {log_msg} Web-vs-App error gap is {state['channel_gap']}%.",
        "ruled_out": [f"{s} stayed within healthy thresholds" for s in state["ruled_out_services"][:4]],
        "recommended_readonly_checks": [
            f"Inspect {svc} latency/error dashboards and upstream dependency health.",
            "Verify whether recent deployment or external gateway change coincides with breach start.",
            "Confirm pending bookings/payments reconciliation state before any manual action.",
        ],
    }


def _call_gemini(client: genai.Client, model_id: str, prompt: str) -> dict[str, Any]:
    interaction = client.interactions.create(
        model=model_id,
        input=prompt,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": IncidentReport.model_json_schema(),
        },
        generation_config={"thinking_level": "minimal"},
        store=False,
    )
    return IncidentReport.model_validate_json(interaction.output_text).model_dump()


def diagnose_llm_node(state: AgentState) -> AgentState:
    if not state.get("use_llm", True):
        return {"report": fallback_report(state), "llm_mode": "skipped_cached"}

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key in {"paste_your_actual_key_here", "your_google_ai_studio_api_key_here"}:
        return {
            "report": fallback_report(state),
            "llm_mode": "fallback_no_key",
            "llm_error": "Add GEMINI_API_KEY to .env to enable live Gemini synthesis.",
        }

    primary_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    fallback_model = os.getenv("GEMINI_FALLBACK_MODEL", "").strip()

    evidence_payload = {
        "window_type": state["window_type"],
        "recent_deploy_id": state["context"].get("recent_deploy_id"),
        "context_notes": state["context"].get("notes"),
        "locked_fault_type": state["fault_type"],
        "hypothesis_scores": state.get("hypothesis_scores", {}),
        "origin_localization_note": state.get("origin_note", ""),
        "primary_service": state["primary_service"],
        "channel_error_gap_web_minus_app_pct": state["channel_gap"],
        "threshold_breaches": [
            {"service": b["service"], "channel": b["channel"], "reasons": b["reasons"], "z_score": b["max_z"]}
            for b in state["breaches"]
        ],
        "recent_error_logs": state["error_logs"][:5],
        "slow_error_traces": state["slow_traces"][:5],
        "healthy_services_ruled_out": state["ruled_out_services"],
        "locked_confidence_pct": state["confidence"]["confidence_pct"],
    }

    prompt = (
        "You are a strict, read-only SRE root-cause investigator for a simulated IRCTC platform. "
        "Base every claim ONLY on the JSON evidence below. Do not invent numbers, IDs, or mutating actions. "
        "Align strictly with locked_fault_type and do not mention a confidence number different from locked_confidence_pct.\n\n"
        f"EVIDENCE:\n{json.dumps(evidence_payload, indent=2)}"
    )

    with genai.Client(api_key=api_key) as client:
        try:
            report = _call_gemini(client, primary_model, prompt)
            return {"report": report, "llm_mode": f"gemini:{primary_model}", "llm_error": ""}
        except Exception as exc:
            err_text = str(exc)
            retryable = any(tok in err_text for tok in ("429", "RESOURCE_EXHAUSTED", "quota", "503"))
            if retryable and fallback_model and fallback_model != primary_model:
                try:
                    report = _call_gemini(client, fallback_model, prompt)
                    return {"report": report, "llm_mode": f"gemini:{fallback_model}", "llm_error": ""}
                except Exception as fb_exc:
                    err_text = f"primary: {err_text} | fallback: {fb_exc}"
            return {
                "report": fallback_report(state),
                "llm_mode": "fallback_api_error",
                "llm_error": err_text,
            }


def remediation_planner_node(state: AgentState) -> AgentState:
    """Node 7: Build deterministic Level 02 ApprovalPackage from Level 01 RCA state."""
    fault_code = state.get("fault_type", "UNKNOWN_OR_MULTI_FAULT")
    root_service = state.get("primary_service", "none")
    confidence_pct = float((state.get("confidence") or {}).get("confidence_pct", 0.0))

    evidence_refs: list[str] = []
    for log in state.get("error_logs", [])[:4]:
        if log.get("error_code"):
            evidence_refs.append(str(log["error_code"]))
        if log.get("trace_id"):
            evidence_refs.append(str(log["trace_id"]))
    for tr in state.get("slow_traces", [])[:3]:
        if tr.get("trace_id"):
            evidence_refs.append(str(tr["trace_id"]))
    # Deduplicate while preserving order
    evidence_refs = list(dict.fromkeys(evidence_refs))

    pkg: ApprovalPackage = build_approval_package(
        fault_code=fault_code,
        root_cause_service=root_service,
        confidence_pct=confidence_pct,
        evidence_refs=evidence_refs,
    )
    return {
        "approval_package": pkg.model_dump(),
        "gate_status": pkg.gate_status,
        "changes_applied": False,
    }


def human_approval_gate_node(state: AgentState) -> AgentState:
    """Node 8: Hard stop at the Human Approval Gate. Zero changes applied."""
    return {
        "gate_status": state.get("gate_status", "PENDING_HUMAN_APPROVAL"),
        "changes_applied": False,
    }


builder = StateGraph(AgentState)
builder.add_node("observe", observe_node)
builder.add_node("detect", detect_node)
builder.add_node("investigate", investigate_node)
builder.add_node("correlate", correlate_node)
builder.add_node("score_confidence", score_confidence_node)
builder.add_node("diagnose_llm", diagnose_llm_node)
builder.add_node("remediation_planner", remediation_planner_node)
builder.add_node("human_approval_gate", human_approval_gate_node)

builder.add_edge(START, "observe")
builder.add_edge("observe", "detect")
builder.add_conditional_edges(
    "detect",
    route_after_detect,
    {"investigate": "investigate", END: END},
)
builder.add_edge("investigate", "correlate")
builder.add_edge("correlate", "score_confidence")
builder.add_edge("score_confidence", "diagnose_llm")
builder.add_edge("diagnose_llm", "remediation_planner")
builder.add_edge("remediation_planner", "human_approval_gate")
builder.add_edge("human_approval_gate", END)

RCA_GRAPH = builder.compile()


def run_investigation(use_llm: bool = True) -> dict[str, Any]:
    return RCA_GRAPH.invoke({"use_llm": use_llm})


if __name__ == "__main__":
    print(json.dumps(run_investigation(use_llm=True), indent=2))