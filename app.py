import html
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import altair as alt
import pandas as pd
import streamlit as st

from agent import (
    ALL_SERVICES,
    AUDIT_PATH,
    DB_PATH,
    KNOWN_FAULT_TYPES,
    SERVICE_TOPOLOGY,
    is_tick_bad,
    run_investigation,
    test_write_blocked,
)

MODE_FILE = Path("data/fault_mode.txt")
APPROVAL_AUDIT_PATH = Path("data/approval_audit.jsonl")

SCENARIO_OPTIONS = {
    "Auto-Chaos (All 6 Errors Randomly)": "auto",
    "Normal Off-Peak Baseline": "normal",
    "Tatkal Auth Saturation (10 AM IST)": "tatkal_auth",
    "UPI Payment Gateway Timeout": "upi_timeout",
    "Aadhaar OTP Delivery Delay": "otp_delay",
    "Bot Scraper Surge (Web Only)": "bot_surge",
    "DB Pool Exhaustion (Post-Deploy)": "db_pool",
    "Nightly Maintenance Decoy": "maintenance",
}

STATIONS = [
    "NDLS — New Delhi",
    "SBC — KSR Bengaluru",
    "CSMT — Mumbai CST",
    "HWH — Howrah Jn",
    "MAS — MGR Chennai",
    "SC — Secunderabad",
    "PNBE — Patna Jn",
    "ADI — Ahmedabad Jn",
]

TRAVEL_CLASSES = [
    "AC 3 Tier (3A)",
    "AC 2 Tier (2A)",
    "AC Chair Car (CC)",
    "Sleeper (SL)",
    "Vande Bharat EC",
]

FAULT_SHORT_LABELS = {
    "TATKAL_AUTH_SATURATION": "Auth Sat.",
    "UPI_PG_TIMEOUT": "UPI Timeout",
    "AADHAAR_OTP_DELAY": "OTP Delay",
    "BOT_SCRAPER_SURGE": "Bot Surge",
    "DB_POOL_EXHAUSTION": "DB Pool",
    "NIGHTLY_MAINTENANCE_DECOY": "Maint. Decoy",
}

SERVICE_META = {
    "waf-edge": {"short": "WAF Edge", "role": "Bot Filter", "x": 85, "y": 146},
    "api-gateway": {"short": "API Gateway", "role": "Router", "x": 235, "y": 146},
    "auth-service": {"short": "Auth Service", "role": "Sessions", "x": 405, "y": 60},
    "aadhaar-otp-gateway": {"short": "OTP Gateway", "role": "Tatkal KYC", "x": 405, "y": 232},
    "prs-booking-engine": {"short": "PRS Engine", "role": "Berth Lock", "x": 575, "y": 146},
    "payment-upi-switch": {"short": "UPI Switch", "role": "iPAY / UPI", "x": 725, "y": 146},
}

st.set_page_config(
    page_title="IRCTC - AI RCA Portal",
    page_icon="🚆",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
<style>
@keyframes fadeSlide {
    from { opacity: 0; transform: translateY(5px); }
    to { opacity: 1; transform: translateY(0); }
}
.stApp {
    background: #EEF3F9 !important;
    color: #0F172A !important;
}
.block-container {
    padding-top: 0.7rem;
    padding-bottom: 2.2rem;
    max-width: 1500px;
}
.stApp h1, .stApp h2, .stApp h3, .stApp h4,
.stApp [data-testid="stMarkdownContainer"] p,
.stApp [data-testid="stMarkdownContainer"] li,
.stApp label {
    color: #0F172A;
}
.stApp [data-testid="stCaptionContainer"] {
    color: #475569 !important;
}
section[data-testid="stSidebar"] {
    background: linear-gradient(180deg, #162950 0%, #0F1D3B 100%) !important;
    border-right: 3px solid #FB792B;
}
section[data-testid="stSidebar"] h1,
section[data-testid="stSidebar"] h2,
section[data-testid="stSidebar"] h3,
section[data-testid="stSidebar"] p,
section[data-testid="stSidebar"] label,
section[data-testid="stSidebar"] li,
section[data-testid="stSidebar"] span,
section[data-testid="stSidebar"] [data-testid="stCaptionContainer"] {
    color: #F1F5F9 !important;
}
section[data-testid="stSidebar"] [data-baseweb="select"] div,
section[data-testid="stSidebar"] [data-baseweb="select"] span {
    color: #0F172A !important;
}
section[data-testid="stSidebar"] .stButton > button {
    background: #213D77 !important;
    color: #FFFFFF !important;
    border: 1px solid #3B5DA3 !important;
}
section[data-testid="stSidebar"] .stButton > button[kind="primary"] {
    background: #FB792B !important;
    border-color: #E06217 !important;
    color: #FFFFFF !important;
    font-weight: 700 !important;
}
.stApp .stButton > button[kind="primary"],
.stApp .stDownloadButton > button[kind="primary"] {
    background: linear-gradient(135deg, #FB792B 0%, #E56217 100%) !important;
    border: none !important;
    color: #FFFFFF !important;
    font-weight: 800 !important;
    letter-spacing: 0.02em;
    box-shadow: 0 4px 12px rgba(251, 121, 43, 0.30);
}
div[data-testid="stVerticalBlockBorderWrapper"] {
    background: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-top: 4px solid #213D77;
    border-radius: 12px;
    padding: 12px 14px;
    box-shadow: 0 6px 18px rgba(15, 23, 42, 0.07);
}
.portal-card-head {
    background: #213D77;
    color: #FFFFFF;
    padding: 9px 13px;
    border-radius: 8px;
    font-weight: 800;
    font-size: 0.92rem;
    letter-spacing: 0.04em;
    margin-bottom: 10px;
    display: flex;
    justify-content: space-between;
    align-items: center;
}
.portal-tag {
    background: #FB792B;
    color: #FFFFFF;
    font-size: 0.65rem;
    padding: 2px 7px;
    border-radius: 4px;
    letter-spacing: 0.06em;
}
.kpi-card {
    background: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-top: 4px solid var(--accent, #213D77);
    border-radius: 10px;
    padding: 13px 15px;
    min-height: 104px;
    box-shadow: 0 4px 12px rgba(15, 23, 42, 0.06);
    animation: fadeSlide 0.28s ease;
}
.kpi-label {
    font-size: 0.72rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: #64748B;
    margin-bottom: 5px;
}
.kpi-value {
    font-size: 1.24rem;
    font-weight: 800;
    color: #162950;
    line-height: 1.2;
    word-break: break-word;
}
.kpi-delta {
    font-size: 0.78rem;
    color: #475569;
    margin-top: 6px;
}
.cov-chip {
    background: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 8px 8px;
    text-align: center;
    box-shadow: 0 2px 6px rgba(15, 23, 42, 0.04);
}
.cov-chip-hit {
    background: #ECFDF5;
    border: 1.5px solid #059669;
}
.cov-label {
    font-size: 0.72rem;
    color: #334155;
    font-weight: 700;
}
.cov-state {
    font-size: 0.74rem;
    font-weight: 800;
    margin-top: 2px;
}
.agent-step {
    background: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-left: 4px solid var(--accent, #213D77);
    border-radius: 8px;
    padding: 9px 12px;
    margin-bottom: 7px;
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
    animation: fadeSlide 0.22s ease;
}
.agent-name {
    font-size: 0.84rem;
    font-weight: 800;
    color: #162950;
    display: flex;
    justify-content: space-between;
    align-items: center;
}
.agent-desc {
    font-size: 0.80rem;
    color: #334155;
    margin-top: 3px;
    line-height: 1.4;
}
.mini-pill {
    display: inline-block;
    padding: 2px 7px;
    border-radius: 999px;
    font-size: 0.66rem;
    font-weight: 800;
    border: 1px solid currentColor;
}
.rca-card {
    background: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-left: 5px solid var(--accent, #DC2626);
    border-radius: 10px;
    padding: 14px 16px;
    margin: 8px 0 12px 0;
    box-shadow: 0 5px 14px rgba(15, 23, 42, 0.07);
}
.shield-ok {
    background: #064E3B;
    border: 1px solid #10B981;
    border-radius: 8px;
    padding: 9px 11px;
    color: #ECFDF5;
    font-size: 0.77rem;
    margin-top: 6px;
}
.shield-fail {
    background: #7F1D1D;
    border: 1px solid #F87171;
    border-radius: 8px;
    padding: 9px 11px;
    color: #FEF2F2;
    font-size: 0.77rem;
    margin-top: 6px;
}
.mode-badge {
    background: linear-gradient(135deg, rgba(16, 185, 129, 0.16) 0%, rgba(15, 29, 59, 0.72) 100%);
    border: 1px solid rgba(52, 211, 153, 0.45);
    border-left: 4px solid #10B981;
    border-radius: 10px;
    padding: 10px 12px;
    margin-top: 8px;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.22);
}
.mode-badge-label {
    font-size: 0.68rem;
    font-weight: 700;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: #A7F3D0;
    display: flex;
    align-items: center;
    gap: 6px;
}
.mode-badge-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: #10B981;
    box-shadow: 0 0 8px #10B981;
    display: inline-block;
}
.mode-badge-value {
    font-family: ui-monospace, monospace;
    font-size: 0.94rem;
    font-weight: 800;
    color: #FFFFFF;
    margin-top: 4px;
    letter-spacing: 0.03em;
}
.portal-footer {
    background: #213D77;
    color: #E2E8F0;
    border-radius: 10px;
    padding: 12px 18px;
    font-size: 0.76rem;
    text-align: center;
    margin-top: 18px;
    border-top: 3px solid #FB792B;
}
</style>
""",
    unsafe_allow_html=True,
)


def log_human_gate_decision(
    package_id: str,
    fault_code: str,
    decision: str,
    operator: str,
    notes: str,
) -> None:
    """Append human gate decisions to an audit-only JSONL log without touching irctc_live.db."""
    APPROVAL_AUDIT_PATH.parent.mkdir(exist_ok=True)
    entry = {
        "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "package_id": package_id,
        "fault_code": fault_code,
        "decision": decision,
        "operator": operator.strip() or "oncall-sre",
        "notes": notes.strip(),
        "execution_blocked": True,
        "changes_applied": False,
    }
    with APPROVAL_AUDIT_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def render_html_frame(src: str, height: int, alt_text: str) -> None:
    if hasattr(st, "iframe"):
        st.iframe(src, width="stretch", height=height, alt=alt_text)
    else:
        import streamlit.components.v1 as components

        components.html(src, height=height, scrolling=False)


def init_session_state() -> None:
    defaults: dict[str, Any] = {
        "last_event_key": None,
        "cached_report": None,
        "cached_approval_package": None,
        "cached_llm_mode": "",
        "cached_llm_error": "",
        "ro_test_result": "",
        "detected_faults": set(),
        "incident_history": [],
        "action_status": None,
        "manual_run_requested": False,
        "force_llm": False,
        "selected_label": list(SCENARIO_OPTIONS.keys())[0],
        "live_polling": True,
        "poll_interval_sec": 5,
        "route_from": STATIONS[0],
        "route_to": STATIONS[1],
        "travel_class": TRAVEL_CLASSES[0],
    }
    for key, val in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = val


def esc(value: Any) -> str:
    return html.escape(str(value))


def safe_json_for_script(obj: Any) -> str:
    return json.dumps(obj).replace("</", "<\\/")


def read_current_mode() -> str:
    if not MODE_FILE.exists():
        return "auto"
    return MODE_FILE.read_text(encoding="utf-8").strip().lower() or "auto"


def write_mode(mode: str) -> None:
    MODE_FILE.parent.mkdir(exist_ok=True)
    MODE_FILE.write_text(mode, encoding="utf-8")


def open_ui_ro() -> sqlite3.Connection:
    return sqlite3.connect(f"{DB_PATH.resolve().as_uri()}?mode=ro", uri=True, timeout=5)


def load_recent_metrics_df() -> pd.DataFrame:
    if not DB_PATH.exists():
        return pd.DataFrame()
    conn = open_ui_ro()
    try:
        df = pd.read_sql_query(
            """
            SELECT ts, service, channel, p95_latency_ms, error_rate_5xx,
                   cpu_pct, db_conn_pool_pct, payment_success_pct,
                   otp_delivery_ms, waf_block_rate, req_per_min
            FROM metrics
            ORDER BY id DESC
            LIMIT 240
            """,
            conn,
        )
        if df.empty:
            return df
        for col in (
            "p95_latency_ms",
            "error_rate_5xx",
            "cpu_pct",
            "db_conn_pool_pct",
            "payment_success_pct",
            "otp_delivery_ms",
            "waf_block_rate",
            "req_per_min",
        ):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df["tick_label"] = df["ts"].astype(str).str.slice(11, 19)
        return df.sort_values("ts").reset_index(drop=True)
    finally:
        conn.close()


def load_recent_logs(limit: int = 35) -> list[dict[str, Any]]:
    if not DB_PATH.exists():
        return []
    conn = open_ui_ro()
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT ts, trace_id, service, severity, error_code, message
            FROM logs
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]
    finally:
        conn.close()


def extract_latest_by_service(metrics: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for m in metrics:
        svc = m["service"]
        if svc not in latest:
            latest[svc] = dict(m)
        elif float(m["error_rate_5xx"]) > float(latest[svc]["error_rate_5xx"]):
            latest[svc] = dict(m)
    return latest


def extract_channel_errors(metrics: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    out = {
        "waf-edge": {"web": 0.0, "mobile_app": 0.0},
        "api-gateway": {"web": 0.0, "mobile_app": 0.0},
    }
    seen: set[tuple[str, str]] = set()
    for m in metrics:
        svc, ch = m["service"], m["channel"]
        if svc in out and ch in ("web", "mobile_app") and (svc, ch) not in seen:
            seen.add((svc, ch))
            out[svc][ch] = round(float(m["error_rate_5xx"]), 2)
    return out


def build_health_df(metrics: list[dict[str, Any]], window_type: str) -> pd.DataFrame:
    histories: dict[tuple[str, str], list[float]] = {}
    for m in reversed(metrics):
        key = (m["service"], m["channel"])
        histories.setdefault(key, []).append(round(float(m["p95_latency_ms"]), 0))
    seen: set[tuple[str, str]] = set()
    rows: list[dict[str, Any]] = []
    for m in metrics:
        key = (m["service"], m["channel"])
        if key in seen:
            continue
        seen.add(key)
        bad, _ = is_tick_bad(m)
        if window_type == "nightly_maintenance" and m["service"] == "prs-booking-engine":
            svc_status = "🔵 Maintenance"
        elif bad:
            svc_status = "🔴 Degraded"
        else:
            svc_status = "🟢 Healthy"
        rows.append(
            {
                "Service": m["service"],
                "Channel": m["channel"],
                "Status": svc_status,
                "Latency Trend": histories.get(key, [])[-10:],
                "CPU": round(float(m["cpu_pct"]), 1),
                "DB Pool": round(float(m["db_conn_pool_pct"]), 1),
                "P95 (ms)": round(float(m["p95_latency_ms"]), 0),
                "5xx (%)": round(float(m["error_rate_5xx"]), 2),
            }
        )
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).sort_values(["Service", "Channel"]).reset_index(drop=True)


def render_irctc_header(status: str, mode_tag: str) -> str:
    pill_bg, pill_txt = (
        ("#059669", "SYSTEM HEALTHY")
        if status == "NORMAL"
        else ("#2563EB", "MAINT. WINDOW")
        if status == "SCHEDULED_MAINTENANCE"
        else ("#DC2626", "INCIDENT ACTIVE")
        if status == "ANOMALY_CONFIRMED"
        else ("#64748B", "WAITING STREAM")
    )
    return f"""
<!DOCTYPE html>
<html>
<head>
<style>
  *{{ box-sizing: border-box; margin: 0; padding: 0; font-family: 'Segoe UI', Inter, system-ui, sans-serif; }}
  body {{ background: transparent; overflow: hidden; }}
  .shell {{
    border-radius: 10px; overflow: hidden;
    box-shadow: 0 6px 18px rgba(33,61,119,0.16);
    border: 1px solid #CBD5E1;
  }}
  .disclaimer {{
    background: #FFF7ED; color: #9A3412; font-size: 10.5px; font-weight: 700;
    padding: 4px 14px; text-align: center; border-bottom: 1px solid #FED7AA;
    letter-spacing: 0.02em;
  }}
  .topbar {{
    background: #FFFFFF; padding: 7px 18px;
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
    border-bottom: 1px solid #E2E8F0;
  }}
  .brand {{ display: flex; align-items: center; gap: 10px; }}
  .brand-title {{ font-size: 20px; font-weight: 900; color: #213D77; letter-spacing: 0.04em; line-height: 1; }}
  .brand-sub {{ font-size: 10px; font-weight: 700; color: #64748B; letter-spacing: 0.06em; margin-top: 2px; }}
  .util {{ display: flex; align-items: center; gap: 10px; font-size: 11px; color: #334155; font-weight: 600; flex-wrap: wrap; }}
  .clock {{ color: #213D77; font-weight: 800; font-family: ui-monospace, monospace; }}
  .status-pill {{
    background: {pill_bg}; color: #FFFFFF; padding: 3px 10px; border-radius: 999px;
    font-size: 10px; font-weight: 800; letter-spacing: 0.05em;
  }}
  .navbar {{
    background: linear-gradient(90deg, #213D77 0%, #162950 100%);
    padding: 7px 18px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;
  }}
  .nav-links {{ display: flex; gap: 18px; flex-wrap: wrap; }}
  .nav-item {{
    color: #E2E8F0; font-size: 11.5px; font-weight: 700; letter-spacing: 0.05em;
    padding: 3px 2px; border-bottom: 2px solid transparent;
  }}
  .nav-active {{ color: #FFFFFF; border-bottom-color: #FB792B; }}
  .nav-right {{
    color: #FDBA74; font-size: 10.5px; font-weight: 800; letter-spacing: 0.04em;
    font-family: ui-monospace, monospace;
  }}
</style>
</head>
<body>
  <div class="shell">
    <div class="disclaimer">
      SIMULATED IRCTC &bull; 100% Synthetic Telemetry (Not Official IRCTC Portal or Records) &bull; Agent DB Locked Read-Only (?mode=ro)
    </div>
    <div class="topbar">
      <div class="brand">
        <svg width="36" height="36" viewBox="0 0 64 64" fill="none">
          <circle cx="32" cy="32" r="29" fill="#213D77" stroke="#FB792B" stroke-width="3.5"/>
          <circle cx="32" cy="32" r="19" fill="none" stroke="#FFFFFF" stroke-width="2" stroke-dasharray="4 3"/>
          <path d="M22 41L25 22C25.6 19 28 17 32 17C36 17 38.4 19 39 22L42 41H22Z" fill="#FFFFFF"/>
          <rect x="27" y="22" width="10" height="7" rx="1.5" fill="#213D77"/>
          <rect x="24" y="33" width="16" height="3" fill="#FB792B"/>
          <path d="M18 46H46" stroke="#FB792B" stroke-width="3" stroke-linecap="round"/>
        </svg>
        <div>
          <div class="brand-title">IRCTC <span style="color:#FB792B;">RCA</span></div>
          <div class="brand-sub">PASSENGER RESERVATION SYSTEM &bull; LEVEL 01 + 02</div>
        </div>
      </div>
      <div class="util">
        <span class="clock" id="ist-ts">-- --- ---- [--:--:-- IST]</span>
        <span>| A- &nbsp;A &nbsp;A+</span>
        <span>| Read-Only (?mode=ro)</span>
        <span class="status-pill">{esc(pill_txt)}</span>
      </div>
    </div>
    <div class="navbar">
      <div class="nav-links">
        <span class="nav-item nav-active">TRAINS &amp; BOOKING SIM</span>
        <span class="nav-item">PNR / TRACE STATUS</span>
        <span class="nav-item">TATKAL 10 AM MONITOR</span>
        <span class="nav-item">iPAY / UPI SWITCH</span>
        <span class="nav-item">LEVEL 02 APPROVAL GATE</span>
      </div>
      <div class="nav-right">MODE: {esc(mode_tag.upper())} &bull; CAP &le; 95.0%</div>
    </div>
  </div>
  <script>
    function tick() {{
      const now = new Date();
      const d = new Intl.DateTimeFormat('en-IN', {{
        timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', year: 'numeric'
      }}).format(now);
      const t = new Intl.DateTimeFormat('en-IN', {{
        timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false
      }}).format(now);
      const el = document.getElementById('ist-ts');
      if (el) el.textContent = d + ' [' + t + ' IST]';
    }}
    tick();
    setInterval(tick, 1000);
  </script>
</body>
</html>
"""


def render_train_hero_scene(
    status: str,
    window_type: str,
    banner_title: str,
    banner_sub: str,
    route_from: str,
    route_to: str,
    travel_class: str,
    pending_streak: int,
    p95_ms: float,
    err_pct: float,
) -> str:
    if status == "ANOMALY_CONFIRMED":
        sky_top, sky_bot = "#2C1022", "#7F1D1D"
        hill1, hill2 = "#4C1D24", "#2E1118"
        signal_col, signal_label = "#EF4444", "RED • HALT"
        train_anim = "brakeToStop 2.8s cubic-bezier(0.22,1,0.36,1) forwards"
        accent = "#EF4444"
        celestial = '<circle cx="670" cy="52" r="22" fill="#FCA5A5" opacity="0.22"/>'
        stars = ""
        headlight_op = "0.85"
    elif status == "SCHEDULED_MAINTENANCE":
        sky_top, sky_bot = "#0B1633", "#1E3A8A"
        hill1, hill2 = "#15254F", "#0E1A3B"
        signal_col, signal_label = "#38BDF8", "BLUE • MAINT"
        train_anim = "maintPark 1s ease-out forwards"
        accent = "#38BDF8"
        celestial = '<path d="M680 34 A22 22 0 1 0 704 62 A18 18 0 1 1 680 34 Z" fill="#FDE68A"/>'
        stars = "".join(
            f'<circle cx="{sx}" cy="{sy}" r="{sr}" fill="#FFFFFF" opacity="0.8"/>'
            for sx, sy, sr in [(95, 34, 1.5), (165, 22, 1.2), (255, 42, 1.8), (360, 26, 1.3), (470, 38, 1.5), (565, 22, 1.7), (730, 30, 1.4)]
        )
        headlight_op = "0.7"
    elif status == "NORMAL" and pending_streak in (1, 2):
        sky_top, sky_bot = "#B45309", "#FDE68A"
        hill1, hill2 = "#78532A", "#4A341B"
        signal_col, signal_label = "#F59E0B", f"YELLOW • {pending_streak}/3"
        train_anim = "cruise 12.0s linear infinite"
        accent = "#F59E0B"
        celestial = '<circle cx="675" cy="58" r="24" fill="#FEF08A" opacity="0.85"/>'
        stars = ""
        headlight_op = "0.35"
    elif window_type == "tatkal_ac":
        sky_top, sky_bot = "#F97316", "#FEF3C7"
        hill1, hill2 = "#2A5478", "#1E3A5F"
        signal_col, signal_label = "#10B981", "GREEN • TATKAL"
        train_anim = "cruise 6.0s linear infinite"
        accent = "#FB792B"
        celestial = '<circle cx="675" cy="62" r="26" fill="#FDE047" opacity="0.9"/>'
        stars = ""
        headlight_op = "0.28"
    else:
        sky_top, sky_bot = "#1D4ED8", "#BAE6FD"
        hill1, hill2 = "#3B82A6", "#1E5631"
        signal_col, signal_label = "#10B981", "GREEN • CLEAR"
        train_anim = "cruise 6.8s linear infinite"
        accent = "#FB792B"
        celestial = '<circle cx="680" cy="48" r="24" fill="#FDE047" opacity="0.92"/>'
        stars = ""
        headlight_op = "0.18"

    from_code = route_from.split("—")[0].strip()
    to_code = route_to.split("—")[0].strip()
    signal_pulse = (
        '<animate attributeName="opacity" values="1;0.25;1" dur="0.7s" repeatCount="indefinite"/>'
        if status == "ANOMALY_CONFIRMED"
        else ""
    )

    return f"""
<!DOCTYPE html>
<html>
<head>
<style>
  *{{ box-sizing: border-box; margin: 0; padding: 0; font-family: 'Segoe UI', Inter, system-ui, sans-serif; }}
  body {{ background: transparent; overflow: hidden; }}
  .scene {{
    position: relative; width: 100%; height: 292px; border-radius: 12px; overflow: hidden;
    border: 1px solid #CBD5E1; border-top: 4px solid #213D77;
    box-shadow: 0 8px 24px rgba(15,23,42,0.12);
    background: linear-gradient(180deg, {sky_top} 0%, {sky_bot} 100%);
  }}
  .overlay {{
    position: absolute; top: 14px; left: 16px; right: 16px; z-index: 4;
    display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap;
  }}
  .title-card {{
    background: rgba(22, 41, 80, 0.86); backdrop-filter: blur(6px);
    border-left: 4px solid {accent}; border-radius: 10px;
    padding: 10px 14px; color: #FFFFFF; max-width: 520px;
    box-shadow: 0 6px 16px rgba(0,0,0,0.22);
  }}
  .t-head {{ font-size: 16px; font-weight: 800; letter-spacing: 0.01em; }}
  .t-sub {{ font-size: 11.5px; color: #E2E8F0; margin-top: 3px; line-height: 1.35; }}
  .route-chip {{
    margin-top: 7px; display: inline-flex; gap: 8px; align-items: center;
    background: rgba(255,255,255,0.14); padding: 3px 9px; border-radius: 999px;
    font-size: 10.5px; font-weight: 700; color: #FDE68A;
  }}
  .live-chip {{
    background: rgba(255,255,255,0.93); border-radius: 10px; padding: 8px 12px;
    color: #162950; font-size: 11px; font-weight: 800; text-align: right;
    box-shadow: 0 6px 16px rgba(0,0,0,0.18); border: 1px solid #E2E8F0;
  }}
  .live-chip .dot {{
    display: inline-block; width: 8px; height: 8px; border-radius: 50%;
    background: {signal_col}; margin-right: 5px;
    box-shadow: 0 0 8px {signal_col};
  }}
  .live-nums {{ font-family: ui-monospace, monospace; font-size: 10.5px; color: #475569; margin-top: 3px; }}
  @keyframes cruise {{
    0% {{ transform: translateX(-290px); }}
    100% {{ transform: translateX(850px); }}
  }}
  @keyframes brakeToStop {{
    0% {{ transform: translateX(-180px); }}
    100% {{ transform: translateX(270px); }}
  }}
  @keyframes maintPark {{
    0% {{ transform: translateX(220px); }}
    100% {{ transform: translateX(220px); }}
  }}
  @keyframes drift {{
    0% {{ transform: translateX(-90px); }}
    100% {{ transform: translateX(840px); }}
  }}
  @keyframes shimmer {{
    0%, 100% {{ transform: translateX(0); opacity: 0.45; }}
    50% {{ transform: translateX(18px); opacity: 0.8; }}
  }}
  .train-wrap {{
    animation: {train_anim};
    transform-box: fill-box;
  }}
  .cloud1 {{ animation: drift 28s linear infinite; }}
  .cloud2 {{ animation: drift 38s linear infinite -14s; }}
  .wave {{ animation: shimmer 4s ease-in-out infinite; }}
</style>
</head>
<body>
  <div class="scene">
    <div class="overlay">
      <div class="title-card">
        <div class="t-head">{esc(banner_title)}</div>
        <div class="t-sub">{esc(banner_sub)}</div>
        <div class="route-chip">
          <span>🚆 {esc(from_code)} &rarr; {esc(to_code)}</span>
          <span>&bull;</span>
          <span>{esc(travel_class)}</span>
          <span>&bull;</span>
          <span>Vande Bharat</span>
        </div>
      </div>
      <div class="live-chip">
        <div><span class="dot"></span>{esc(signal_label)}</div>
        <div class="live-nums">P95: {p95_ms:,.0f} ms &bull; 5xx: {err_pct:.1f}%</div>
      </div>
    </div>

    <svg width="100%" height="292" viewBox="0 0 800 292" preserveAspectRatio="xMidYMid slice">
      {stars}
      {celestial}
      <g class="cloud1" opacity="0.72">
        <ellipse cx="40" cy="74" rx="34" ry="12" fill="#FFFFFF"/>
        <ellipse cx="64" cy="66" rx="22" ry="12" fill="#FFFFFF"/>
        <ellipse cx="22" cy="72" rx="18" ry="10" fill="#FFFFFF"/>
      </g>
      <g class="cloud2" opacity="0.55">
        <ellipse cx="140" cy="96" rx="40" ry="11" fill="#FFFFFF"/>
        <ellipse cx="164" cy="88" rx="20" ry="10" fill="#FFFFFF"/>
      </g>

      <path d="M0,196 Q140,128 290,174 T610,152 T800,180 L800,292 L0,292 Z" fill="{hill1}" opacity="0.58"/>
      <path d="M0,214 Q165,164 340,206 T690,178 T800,204 L800,292 L0,292 Z" fill="{hill2}"/>

      <rect x="0" y="250" width="800" height="42" fill="#0284C7" opacity="0.55"/>
      <path class="wave" d="M30,264 H150 M260,274 H420 M520,262 H690" stroke="#E0F2FE" stroke-width="2.5" stroke-linecap="round"/>

      <g opacity="0.55">
        <line x1="80" y1="154" x2="80" y2="216" stroke="#334155" stroke-width="3"/>
        <line x1="80" y1="158" x2="96" y2="158" stroke="#334155" stroke-width="2"/>
        <line x1="280" y1="154" x2="280" y2="216" stroke="#334155" stroke-width="3"/>
        <line x1="280" y1="158" x2="296" y2="158" stroke="#334155" stroke-width="2"/>
        <line x1="480" y1="154" x2="480" y2="216" stroke="#334155" stroke-width="3"/>
        <line x1="480" y1="158" x2="496" y2="158" stroke="#334155" stroke-width="2"/>
        <line x1="680" y1="154" x2="680" y2="216" stroke="#334155" stroke-width="3"/>
        <line x1="680" y1="158" x2="696" y2="158" stroke="#334155" stroke-width="2"/>
        <line x1="0" y1="158" x2="800" y2="158" stroke="#1E293B" stroke-width="1.2"/>
        <line x1="0" y1="165" x2="800" y2="165" stroke="#1E293B" stroke-width="1.6"/>
      </g>

      <rect x="0" y="216" width="800" height="10" fill="#CBD5E1"/>
      <rect x="0" y="226" width="800" height="6" fill="#64748B"/>
      <g fill="#94A3B8">
        <path d="M0,232 H800 V250 H740 A45,28 0 0,0 650,250 H590 A45,28 0 0,0 500,250 H440 A45,28 0 0,0 350,250 H290 A45,28 0 0,0 200,250 H140 A45,28 0 0,0 50,250 H0 Z"/>
      </g>

      <g class="train-wrap">
        <polygon points="274,200 370,180 370,218" fill="#FEF08A" opacity="{headlight_op}"/>
        <path d="M120,174 L132,165 L144,174" fill="none" stroke="#1E293B" stroke-width="1.8"/>
        <rect x="4" y="182" width="82" height="29" rx="4" fill="#FFFFFF" stroke="#1E293B" stroke-width="1.4"/>
        <rect x="91" y="182" width="84" height="29" rx="4" fill="#FFFFFF" stroke="#1E293B" stroke-width="1.4"/>
        <path d="M180,182 H246 C260,182 272,193 278,205 C279,209 276,211 272,211 H180 V182 Z" fill="#FFFFFF" stroke="#1E293B" stroke-width="1.4"/>
        <rect x="4" y="199" width="268" height="4.5" fill="#FB792B"/>
        <rect x="4" y="204.5" width="265" height="3" fill="#213D77"/>
        <rect x="86" y="186" width="5" height="22" fill="#334155"/>
        <rect x="175" y="186" width="5" height="22" fill="#334155"/>
        <g fill="#1E3A5F">
          <rect x="13" y="188" width="14" height="7" rx="1.5"/>
          <rect x="32" y="188" width="14" height="7" rx="1.5"/>
          <rect x="51" y="188" width="14" height="7" rx="1.5"/>
          <rect x="69" y="188" width="11" height="7" rx="1.5"/>
          <rect x="100" y="188" width="14" height="7" rx="1.5"/>
          <rect x="119" y="188" width="14" height="7" rx="1.5"/>
          <rect x="138" y="188" width="14" height="7" rx="1.5"/>
          <rect x="157" y="188" width="12" height="7" rx="1.5"/>
          <rect x="190" y="188" width="15" height="7" rx="1.5"/>
          <rect x="210" y="188" width="15" height="7" rx="1.5"/>
          <path d="M235,187 H249 L261,196 H235 Z"/>
        </g>
        <g fill="#0F172A">
          <circle cx="20" cy="213" r="4"/><circle cx="38" cy="213" r="4"/>
          <circle cx="66" cy="213" r="4"/><circle cx="109" cy="213" r="4"/>
          <circle cx="127" cy="213" r="4"/><circle cx="155" cy="213" r="4"/>
          <circle cx="200" cy="213" r="4"/><circle cx="242" cy="213" r="4"/>
        </g>
      </g>

      <g transform="translate(570,136)">
        <rect x="0" y="0" width="6" height="82" fill="#1E293B"/>
        <rect x="-10" y="-4" width="26" height="44" rx="7" fill="#0F172A" stroke="#94A3B8" stroke-width="1.5"/>
        <circle cx="3" cy="9" r="5" fill="#{"EF4444" if status == "ANOMALY_CONFIRMED" else "334155"}">
          {signal_pulse}
        </circle>
        <circle cx="3" cy="21" r="5" fill="#{"F59E0B" if (status == "NORMAL" and pending_streak in (1, 2)) else "334155"}"/>
        <circle cx="3" cy="33" r="5" fill="#{"38BDF8" if status == "SCHEDULED_MAINTENANCE" else ("10B981" if status == "NORMAL" and pending_streak == 0 else "334155")}"/>
      </g>
    </svg>
  </div>
</body>
</html>
"""


def render_station_pipeline(
    metrics: list[dict[str, Any]],
    status: str,
    primary_service: str,
    breaches: list[dict[str, Any]],
    window_type: str,
) -> str:
    latest_map = extract_latest_by_service(metrics)
    breached_set = {b["service"] for b in breaches}
    default_focus = primary_service if primary_service in SERVICE_META else "api-gateway"

    payload: dict[str, Any] = {}
    for svc in ALL_SERVICES:
        m = latest_map.get(svc, {})
        meta = SERVICE_META[svc]
        if window_type == "nightly_maintenance" and svc == "prs-booking-engine" and status == "SCHEDULED_MAINTENANCE":
            st_key, col, tag = "MAINT", "#2563EB", "MAINT DECOY"
        elif status == "ANOMALY_CONFIRMED" and svc == primary_service:
            st_key, col, tag = "ROOT", "#DC2626", "ROOT ORIGIN"
        elif svc in breached_set:
            st_key, col, tag = "SYMPTOM", "#D97706", "SYMPTOM"
        else:
            st_key, col, tag = "HEALTHY", "#059669", "HEALTHY"
        payload[svc] = {
            "service": svc,
            "short": meta["short"],
            "role": meta["role"],
            "state": st_key,
            "color": col,
            "tag": tag,
            "p95": round(float(m.get("p95_latency_ms", 0)), 0),
            "err": round(float(m.get("error_rate_5xx", 0)), 2),
            "cpu": round(float(m.get("cpu_pct", 0)), 1),
            "db": round(float(m.get("db_conn_pool_pct", 0)), 1),
            "upi": round(float(m.get("payment_success_pct", 0)), 1),
            "otp": round(float(m.get("otp_delivery_ms", 0)), 0),
            "waf": round(float(m.get("waf_block_rate", 0)), 1),
        }

    edges_svg = []
    for src, dsts in SERVICE_TOPOLOGY.items():
        if src not in SERVICE_META:
            continue
        x1, y1 = SERVICE_META[src]["x"], SERVICE_META[src]["y"]
        for dst in dsts:
            if dst not in SERVICE_META:
                continue
            x2, y2 = SERVICE_META[dst]["x"], SERVICE_META[dst]["y"]
            is_hot = (payload[src]["color"] == "#DC2626") or (payload[dst]["color"] == "#DC2626")
            e_col = "#DC2626" if is_hot else ("#D97706" if payload[dst]["color"] == "#D97706" else "#213D77")
            dur = "1.1s" if is_hot else "2.0s"
            path_d = f"M{x1},{y1} L{x2},{y2}"
            edges_svg.append(
                f'<path d="{path_d}" stroke="{e_col}" stroke-opacity="0.45" stroke-width="{3.0 if is_hot else 2.2}" fill="none"/>'
                f'<circle r="{4.2 if is_hot else 3.2}" fill="{e_col}">'
                f'<animateMotion dur="{dur}" repeatCount="indefinite" path="{path_d}"/>'
                f'</circle>'
            )

    nodes_svg = []
    for svc in ALL_SERVICES:
        info = payload[svc]
        meta = SERVICE_META[svc]
        x, y, col = meta["x"], meta["y"], info["color"]
        pulse = ""
        if info["state"] in ("ROOT", "SYMPTOM", "MAINT"):
            pulse = (
                f'<rect x="{x-62}" y="{y-32}" width="124" height="64" rx="13" fill="none" stroke="{col}" stroke-width="2">'
                f'<animate attributeName="opacity" values="0.95;0.15;0.95" dur="1.3s" repeatCount="indefinite"/>'
                f'</rect>'
            )
        nodes_svg.append(
            f'<g class="node" data-svc="{esc(svc)}" style="cursor:pointer;">'
            f'{pulse}'
            f'<rect x="{x-58}" y="{y-28}" width="116" height="56" rx="11" fill="#FFFFFF" stroke="{col}" stroke-width="2.4"/>'
            f'<rect x="{x-58}" y="{y-28}" width="116" height="17" rx="10" fill="{col}"/>'
            f'<text x="{x}" y="{y-16}" fill="#FFFFFF" font-size="9.5" font-weight="800" text-anchor="middle">{esc(meta["short"].upper())}</text>'
            f'<text x="{x}" y="{y+3}" fill="#0F172A" font-size="9" font-weight="700" text-anchor="middle">{esc(info["p95"])}ms &bull; {esc(info["err"])}% 5xx</text>'
            f'<text x="{x}" y="{y+18}" fill="{col}" font-size="8.2" font-weight="800" text-anchor="middle">{esc(info["tag"])}</text>'
            f'</g>'
        )

    return f"""
<!DOCTYPE html>
<html>
<head>
<style>
  *{{ box-sizing: border-box; margin: 0; font-family: 'Segoe UI', Inter, sans-serif; }}
  body {{ background: transparent; overflow: hidden; }}
  .wrap {{
    background: #FFFFFF; border: 1px solid #CBD5E1; border-top: 4px solid #213D77;
    border-radius: 12px; padding: 10px 14px 12px 14px;
    box-shadow: 0 5px 16px rgba(15,23,42,0.06);
  }}
  .top {{ font-size: 10.5px; color: #475569; font-weight: 700; display: flex; justify-content: space-between; margin-bottom: 4px; flex-wrap: wrap; gap: 6px; }}
  .hud {{
    margin-top: 6px; padding: 8px 12px; border-radius: 8px;
    background: #F1F5F9; border: 1px solid #CBD5E1;
    display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap;
    font-size: 11px; color: #0F172A;
  }}
  .hud-metrics {{ display: flex; gap: 11px; flex-wrap: wrap; font-family: ui-monospace, monospace; font-size: 10.8px; color: #334155; }}
</style>
</head>
<body>
  <div class="wrap">
    <div class="top">
      <span>LIVE IRCTC BOOKING JUNCTION TOPOLOGY &bull; Hover or click any station node</span>
      <span>
        <span style="color:#059669;">● Healthy</span> &nbsp;
        <span style="color:#D97706;">● Symptom</span> &nbsp;
        <span style="color:#DC2626;">● Root Origin</span> &nbsp;
        <span style="color:#2563EB;">● Maintenance</span>
      </span>
    </div>
    <svg width="100%" viewBox="0 0 810 290" preserveAspectRatio="xMidYMid meet">
      {''.join(edges_svg)}
      {''.join(nodes_svg)}
    </svg>
    <div class="hud">
      <div><b id="h-name" style="color:#213D77;"></b> <span id="h-role" style="color:#64748B;"></span></div>
      <div class="hud-metrics" id="h-metrics"></div>
    </div>
  </div>
  <script>
    const DATA = {safe_json_for_script(payload)};
    function show(id) {{
      const d = DATA[id];
      if (!d) return;
      const nm = document.getElementById('h-name');
      nm.textContent = d.service;
      nm.style.color = d.color;
      document.getElementById('h-role').textContent = '(' + d.role + ' • ' + d.tag + ')';
      document.getElementById('h-metrics').innerHTML =
        '<span>P95:<b>' + d.p95 + 'ms</b></span>' +
        '<span>5xx:<b>' + d.err + '%</b></span>' +
        '<span>CPU:<b>' + d.cpu + '%</b></span>' +
        '<span>Pool:<b>' + d.db + '%</b></span>' +
        '<span>UPI:<b>' + d.upi + '%</b></span>' +
        '<span>OTP:<b>' + d.otp + 'ms</b></span>' +
        '<span>WAF:<b>' + d.waf + '%</b></span>';
    }}
    document.querySelectorAll('.node').forEach(el => {{
      const s = el.getAttribute('data-svc');
      el.addEventListener('mouseenter', () => show(s));
      el.addEventListener('click', () => show(s));
    }});
    show({safe_json_for_script(default_focus)});
  </script>
</body>
</html>
"""


def render_langgraph_rail(status: str, llm_mode: str) -> str:
    is_full = status == "ANOMALY_CONFIRMED"
    nodes = [
        ("Observe", "?mode=ro", "#213D77", True),
        ("Detect", "3-Tick Z", "#D97706" if status == "NORMAL" else "#DC2626" if is_full else "#2563EB", True),
        ("Investigate", "Fresh Trace", "#EA580C", is_full),
        ("Correlate", "Topology", "#7C3AED", is_full),
        ("Confidence", "Cap ≤ 95%", "#CA8A04", is_full),
        ("Gemini", llm_mode.split(":")[0] if (is_full and llm_mode) else "Idle (₹0)", "#059669", is_full),
        ("L2 Plan", "Advisory", "#0284C7", is_full),
        ("Gate", "STOP", "#DC2626", is_full),
    ]
    xs = [52, 148, 244, 340, 436, 532, 628, 724]
    edges = []
    boxes = []
    for idx in range(len(xs) - 1):
        x1, x2 = xs[idx] + 40, xs[idx + 1] - 40
        active = (idx == 0) or is_full
        col = "#213D77" if idx == 0 else ("#059669" if active else "#CBD5E1")
        dash = "" if active else 'stroke-dasharray="4,4"'
        edges.append(f'<line x1="{x1}" y1="34" x2="{x2}" y2="34" stroke="{col}" stroke-width="2.2" {dash}/>')
        if active:
            edges.append(
                f'<circle r="3" fill="#FB792B"><animateMotion dur="1.3s" repeatCount="indefinite" path="M{x1},34 L{x2},34"/></circle>'
            )
    if not is_full:
        edges.append(
            '<path d="M148,56 Q436,86 764,50" fill="none" stroke="#059669" stroke-width="2" stroke-dasharray="4,4"/>'
            '<text x="456" y="77" fill="#059669" font-size="9" text-anchor="middle" font-weight="800">'
            'EARLY EXIT &rarr; END (₹0 GEMINI QUOTA CONSUMED)</text>'
        )
    for (lbl, sub, col, active), x in zip(nodes, xs):
        fill = "#FFFFFF" if active else "#F8FAFC"
        stroke = col if active else "#CBD5E1"
        t_col = "#162950" if active else "#94A3B8"
        boxes.append(
            f'<g><rect x="{x-40}" y="12" width="80" height="44" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="2"/>'
            f'<text x="{x}" y="31" fill="{t_col}" font-size="10" font-weight="800" text-anchor="middle">{esc(lbl)}</text>'
            f'<text x="{x}" y="47" fill="{col if active else "#94A3B8"}" font-size="8" font-weight="700" text-anchor="middle">{esc(sub)}</text></g>'
        )
    return f"""
<!DOCTYPE html>
<html>
<head>
<style>
  *{{ box-sizing: border-box; margin: 0; font-family: 'Segoe UI', Inter, sans-serif; }}
  body {{ background: transparent; overflow: hidden; }}
  .rail {{
    background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 10px; padding: 6px 8px;
    box-shadow: 0 3px 10px rgba(15,23,42,0.05);
  }}
</style>
</head>
<body>
  <div class="rail">
    <svg width="100%" viewBox="0 0 778 84" preserveAspectRatio="xMidYMid meet">
      {''.join(edges)}
      {''.join(boxes)}
    </svg>
  </div>
</body>
</html>
"""


def render_confidence_gauge(confidence: dict[str, Any]) -> str:
    pct = float(confidence.get("confidence_pct", 0.0))
    raw_pct = float(confidence.get("raw_before_cap_pct", 0.0))
    cap_applied = bool(confidence.get("cap_applied", False))
    band = str(confidence.get("band", "STANDBY"))
    factors = confidence.get("factors", {})

    color = "#059669" if pct >= 80 else ("#D97706" if pct >= 55 else "#DC2626")
    if band == "STANDBY":
        color = "#213D77"
    arc_total = 263.89
    dash_filled = (min(95.0, max(0.0, pct)) / 100.0) * arc_total
    cap_start = (95.0 / 100.0) * arc_total
    cap_len = arc_total - cap_start

    factor_specs = [
        ("Signal Agreement (30%)", float(factors.get("signal_agreement", 0)), "#213D77"),
        ("Trace Causality (25%)", float(factors.get("trace_causality", 0)), "#7C3AED"),
        ("Baseline Z-Score (20%)", float(factors.get("baseline_strength", 0)), "#FB792B"),
        ("Alternatives Ruled Out (15%)", float(factors.get("alternatives_ruled_out", 0)), "#059669"),
        ("Log Coverage (10%)", float(factors.get("log_coverage", 0)), "#0284C7"),
    ]
    bars = []
    for lbl, val, col in factor_specs:
        w = max(0, min(100, int(round(val * 100))))
        bars.append(
            f'<div class="frow">'
            f'<div class="fname">{esc(lbl)}</div>'
            f'<div class="ftrack"><div class="ffill" style="width:{w}%;background:{col};"></div></div>'
            f'<div class="fval">{val:.2f}</div>'
            f'</div>'
        )
    pen = float(factors.get("penalties", 0.0))
    badge_html = (
        '<span class="cap-tag">95% HARD CAP APPLIED</span>'
        if cap_applied
        else '<span class="safe-tag">5% EPISTEMIC HEADROOM</span>'
    )

    return f"""
<!DOCTYPE html>
<html>
<head>
<style>
  *{{ box-sizing: border-box; margin: 0; font-family: 'Segoe UI', Inter, sans-serif; }}
  body {{ background: transparent; overflow: hidden; }}
  .panel {{
    background: #FFFFFF; border: 1px solid #CBD5E1; border-top: 4px solid #213D77;
    border-radius: 12px; padding: 12px 15px;
    display: grid; grid-template-columns: 215px 1fr; gap: 14px; align-items: center;
    box-shadow: 0 5px 16px rgba(15,23,42,0.06);
  }}
  .gbox {{ text-align: center; }}
  .val {{ fill: #162950; font-size: 27px; font-weight: 900; }}
  .sub {{ fill: #64748B; font-size: 9.5px; font-weight: 800; letter-spacing: 0.06em; }}
  .cap-tag {{
    display:inline-block; margin-top:3px; padding:2px 8px; border-radius:999px; font-size:9.5px; font-weight:800;
    background:#FEF2F2; color:#B91C1C; border:1px solid #FCA5A5;
  }}
  .safe-tag {{
    display:inline-block; margin-top:3px; padding:2px 8px; border-radius:999px; font-size:9.5px; font-weight:800;
    background:#ECFDF5; color:#047857; border:1px solid #6EE7B7;
  }}
  .raw {{ font-size: 10.5px; color: #64748B; margin-top: 3px; font-family: ui-monospace, monospace; }}
  .frow {{ display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }}
  .fname {{ width: 168px; font-size: 11px; color: #334155; font-weight: 700; }}
  .ftrack {{ flex: 1; height: 9px; background: #E2E8F0; border-radius: 999px; overflow: hidden; }}
  .ffill {{ height: 100%; border-radius: 999px; }}
  .fval {{ width: 32px; text-align: right; font-size: 11px; font-weight: 700; color: #0F172A; font-family: ui-monospace, monospace; }}
  .pen {{ font-size: 10.8px; color: #B91C1C; margin-top: 3px; font-weight: 700; font-family: ui-monospace, monospace; }}
  @media (max-width: 520px) {{ .panel {{ grid-template-columns: 1fr; }} }}
</style>
</head>
<body>
  <div class="panel">
    <div class="gbox">
      <svg width="206" height="118" viewBox="0 0 210 122">
        <path d="M 21 108 A 84 84 0 0 1 189 108" fill="none" stroke="#E2E8F0" stroke-width="15" stroke-linecap="round"/>
        <path d="M 21 108 A 84 84 0 0 1 189 108" fill="none" stroke="#DC2626" stroke-width="15"
              stroke-dasharray="{cap_len:.2f} {arc_total:.2f}" stroke-dashoffset="-{cap_start:.2f}" opacity="0.45"/>
        <path d="M 21 108 A 84 84 0 0 1 189 108" fill="none" stroke="{color}" stroke-width="15" stroke-linecap="round"
              stroke-dasharray="{dash_filled:.2f} {arc_total:.2f}">
          <animate attributeName="stroke-dasharray" from="0 {arc_total:.2f}" to="{dash_filled:.2f} {arc_total:.2f}" dur="0.7s" fill="freeze"/>
        </path>
        <text x="105" y="84" text-anchor="middle" class="val">{pct:.1f}%</text>
        <text x="105" y="102" text-anchor="middle" class="sub">{esc(band)} &bull; MAX 95%</text>
        <text x="178" y="75" fill="#B91C1C" font-size="8.5" font-weight="800">CAP</text>
      </svg>
      <div>{badge_html}</div>
      <div class="raw">Raw before cap: {raw_pct:.1f}%</div>
    </div>
    <div>
      {''.join(bars)}
      <div class="pen">Ambiguity / Multi-Fault Penalties: -{pen:.2f}</div>
    </div>
  </div>
</body>
</html>
"""


def render_log_console(rows: list[dict[str, Any]]) -> str:
    if not rows:
        body = '<div style="color:#94A3B8;">No telemetry logs match the current filter.</div>'
    else:
        items = []
        for r in rows:
            ts = str(r.get("ts", ""))[11:19] or str(r.get("ts", ""))
            sev = str(r.get("severity", "INFO")).upper()
            bg, fg = ("#7F1D1D", "#FECACA") if sev == "ERROR" else ("#78350F", "#FDE68A") if sev == "WARN" else ("#1E3A5F", "#BFDBFE")
            items.append(
                f'<div class="line">'
                f'<span class="ts">{esc(ts)}</span>'
                f'<span class="sev" style="background:{bg};color:{fg};">{esc(sev)}</span>'
                f'<span class="svc">{esc(r.get("service", ""))}</span>'
                f'<span class="code">[{esc(r.get("error_code", ""))}]</span> '
                f'<span class="msg">{esc(r.get("message", ""))}</span>'
                f'</div>'
            )
        body = "".join(items)
    return f"""
<!DOCTYPE html>
<html>
<head>
<style>
  *{{ box-sizing: border-box; margin: 0; }}
  body {{ background: transparent; overflow: hidden; font-family: ui-monospace, Menlo, monospace; }}
  .term {{
    background: #0B1220; border: 1px solid #1E293B; border-top: 3px solid #FB792B;
    border-radius: 10px; padding: 10px 12px; height: 262px; overflow-y: auto;
  }}
  .line {{ padding: 4px 0; border-bottom: 1px solid #1E293B; font-size: 11px; line-height: 1.4; }}
  .ts {{ color: #94A3B8; margin-right: 6px; }}
  .sev {{ padding: 1px 5px; border-radius: 4px; font-size: 9.5px; font-weight: 800; margin-right: 6px; }}
  .svc {{ color: #38BDF8; font-weight: 700; margin-right: 6px; }}
  .code {{ color: #FDBA74; }}
  .msg {{ color: #F1F5F9; }}
</style>
</head>
<body><div class="term">{body}</div></body>
</html>
"""


def render_kpi_card(label: str, value: str, delta: str, accent: str) -> str:
    return (
        f'<div class="kpi-card" style="--accent: {accent};">'
        f'<div class="kpi-label">{esc(label)}</div>'
        f'<div class="kpi-value">{esc(value)}</div>'
        f'<div class="kpi-delta">{esc(delta)}</div>'
        f'</div>'
    )


def render_agent_step(name: str, badge: str, desc: str, accent: str) -> str:
    return (
        f'<div class="agent-step" style="--accent: {accent};">'
        f'<div class="agent-name"><span>{esc(name)}</span>'
        f'<span class="mini-pill" style="color:{accent};">{esc(badge)}</span></div>'
        f'<div class="agent-desc">{esc(desc)}</div>'
        f'</div>'
    )


def build_trace_steps(state: dict[str, Any], llm_mode: str) -> list[tuple[str, str, str, str]]:
    status = state.get("status", "NORMAL")
    window_type = state.get("window_type", "off_peak")
    if status == "NORMAL":
        streak = state.get("pending_streak", 0)
        if streak in (1, 2):
            return [
                ("1. Observer Node", "READ_ONLY", f"Read {window_type} window via SQLite ?mode=ro.", "#213D77"),
                ("2. Threshold Detector", f"HOLD {streak}/3", f"Holding transient spike on {state.get('pending_service')}.", "#D97706"),
                ("3. Downstream Nodes", "SKIPPED", "Short-circuited to END — ₹0 Gemini quota spent.", "#64748B"),
            ]
        return [
            ("1. Observer Node", "READ_ONLY", f"Read {window_type} window via SQLite ?mode=ro.", "#213D77"),
            ("2. Threshold Detector", "CLEAR", "All 6 services within dynamic baselines (0 breaches).", "#059669"),
            ("3. Downstream Nodes", "SKIPPED", "Early exit to END — ₹0 Gemini quota spent.", "#64748B"),
        ]
    if status == "SCHEDULED_MAINTENANCE":
        return [
            ("1. Observer Node", "READ_ONLY", f"Detected context window={window_type} via ?mode=ro.", "#2563EB"),
            ("2. Threshold Detector", "DECOY", state.get("origin_note", "Nightly PRS downtime filtered."), "#2563EB"),
            ("3. Downstream Nodes", "SUPPRESSED", "Expected maintenance window — zero false page.", "#64748B"),
        ]
    svc = state.get("primary_service", "unknown")
    breaches = state.get("breaches", [])
    top_reasons = ", ".join(breaches[0]["reasons"]) if breaches else "Sustained breach"
    margin = float(state.get("hypothesis_margin", 0.0) or 0.0)
    conf = state.get("confidence", {})
    gate_status = state.get("gate_status", "PENDING_HUMAN_APPROVAL")
    return [
        ("1. Observer Node", "READ_ONLY", f"Polled 160 rows & ops context ({window_type}) via ?mode=ro.", "#213D77"),
        ("2. Threshold Detector", "3/3 BREACH", f"Confirmed sustained breach on {svc} ({top_reasons}).", "#DC2626"),
        ("3. Evidence Investigator", "SCOPED", f"Matched fresh trace IDs: {len(state.get('error_logs', []))} log(s), {len(state.get('slow_traces', []))} span(s).", "#EA580C"),
        ("4. Topology Correlator", f"Δ {margin:.2f}", f"{state.get('origin_note', '')} Ruled out {len(state.get('ruled_out_services', []))} service(s).", "#7C3AED"),
        ("5. Confidence Scorer", "≤ 95% CAP", f"Final {conf.get('confidence_pct', 0)}% (raw {conf.get('raw_before_cap_pct', 0)}%).", "#CA8A04"),
        ("6. Synthesis Node", "STRUCTURED", f"Read-only IncidentReport via {llm_mode or 'pending'}.", "#059669"),
        ("7. Remediation Planner", "ADVISORY", "Built blast-radius, validation & rollback package (no writes).", "#0284C7"),
        ("8. Human Approval Gate", "HARD STOP", f"Status: {gate_status} • changes_applied = False.", "#DC2626"),
    ]


def build_threshold_line_chart(
    df: pd.DataFrame,
    y_col: str,
    y_title: str,
    threshold: float,
    threshold_label: str,
) -> alt.Chart:
    line = (
        alt.Chart(df)
        .mark_line(strokeWidth=2.1, interpolate="monotone")
        .encode(
            x=alt.X("tick_label:N", title="IST Time", axis=alt.Axis(labelAngle=-35, labelLimit=70)),
            y=alt.Y(f"{y_col}:Q", title=y_title),
            color=alt.Color("series:N", title="Service (Channel)", legend=alt.Legend(orient="bottom", columns=3)),
            tooltip=[
                alt.Tooltip("tick_label:N", title="Time"),
                alt.Tooltip("series:N", title="Series"),
                alt.Tooltip(f"{y_col}:Q", title=y_title, format=".2f"),
            ],
        )
    )
    thr_df = pd.DataFrame({"val": [threshold], "lbl": [threshold_label]})
    rule = alt.Chart(thr_df).mark_rule(color="#DC2626", strokeDash=[6, 4], strokeWidth=1.8).encode(y="val:Q")
    label = (
        alt.Chart(thr_df)
        .mark_text(align="right", dx=-4, dy=-6, color="#DC2626", fontWeight="bold", fontSize=10)
        .encode(y="val:Q", text="lbl:N", x=alt.value(520))
    )
    return (line + rule + label).properties(height=250).interactive()


def build_error_area_chart(df: pd.DataFrame) -> alt.Chart:
    agg = df.groupby(["tick_label", "service"], as_index=False)["error_rate_5xx"].max()
    area = (
        alt.Chart(agg)
        .mark_area(opacity=0.35, line={"strokeWidth": 2}, interpolate="monotone")
        .encode(
            x=alt.X("tick_label:N", title="IST Time", axis=alt.Axis(labelAngle=-35)),
            y=alt.Y("error_rate_5xx:Q", title="5xx Error Rate (%)"),
            color=alt.Color("service:N", title="Service", legend=alt.Legend(orient="bottom", columns=3)),
            tooltip=[
                alt.Tooltip("tick_label:N", title="Time"),
                alt.Tooltip("service:N", title="Service"),
                alt.Tooltip("error_rate_5xx:Q", title="5xx (%)", format=".2f"),
            ],
        )
    )
    thr_df = pd.DataFrame({"val": [5.0], "lbl": ["SLA Breach 5%"]})
    rule = alt.Chart(thr_df).mark_rule(color="#DC2626", strokeDash=[6, 4], strokeWidth=1.8).encode(y="val:Q")
    return (area + rule).properties(height=250).interactive()


def build_throughput_chart(df: pd.DataFrame) -> alt.Chart:
    agg = df.groupby(["tick_label", "channel"], as_index=False)["req_per_min"].sum()
    return (
        alt.Chart(agg)
        .mark_area(opacity=0.45, line={"strokeWidth": 2.2}, interpolate="monotone")
        .encode(
            x=alt.X("tick_label:N", title="IST Time", axis=alt.Axis(labelAngle=-35)),
            y=alt.Y("req_per_min:Q", title="Requests / Min"),
            color=alt.Color(
                "channel:N",
                title="Channel",
                scale=alt.Scale(domain=["web", "mobile_app"], range=["#213D77", "#FB792B"]),
                legend=alt.Legend(orient="bottom"),
            ),
            tooltip=[
                alt.Tooltip("tick_label:N", title="Time"),
                alt.Tooltip("channel:N", title="Channel"),
                alt.Tooltip("req_per_min:Q", title="Req/min", format=",.0f"),
            ],
        )
        .properties(height=230)
        .interactive()
    )


def build_resource_bar_chart(metrics: list[dict[str, Any]]) -> alt.Chart:
    latest_map = extract_latest_by_service(metrics)
    rows = []
    for svc in ALL_SERVICES:
        m = latest_map.get(svc, {})
        rows.append({"Service": SERVICE_META[svc]["short"], "Metric": "CPU %", "Value": float(m.get("cpu_pct", 0))})
        rows.append({"Service": SERVICE_META[svc]["short"], "Metric": "DB Pool %", "Value": float(m.get("db_conn_pool_pct", 0))})
    bdf = pd.DataFrame(rows)
    bars = (
        alt.Chart(bdf)
        .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
        .encode(
            x=alt.X("Service:N", title=None, axis=alt.Axis(labelAngle=-20)),
            y=alt.Y("Value:Q", scale=alt.Scale(domain=[0, 105]), title="Utilization (%)"),
            xOffset="Metric:N",
            color=alt.Color(
                "Metric:N",
                scale=alt.Scale(domain=["CPU %", "DB Pool %"], range=["#213D77", "#FB792B"]),
                legend=alt.Legend(orient="bottom"),
            ),
            tooltip=["Service:N", "Metric:N", alt.Tooltip("Value:Q", format=".1f")],
        )
    )
    rule = alt.Chart(pd.DataFrame({"val": [92.0]})).mark_rule(color="#DC2626", strokeDash=[5, 4], strokeWidth=1.6).encode(y="val:Q")
    return (bars + rule).properties(height=225)


def build_domain_chart(df: pd.DataFrame) -> alt.Chart:
    dom = df.groupby("tick_label", as_index=False).agg(
        upi_ok=("payment_success_pct", "min"),
        waf_block=("waf_block_rate", "max"),
        otp_sec=("otp_delivery_ms", lambda s: float(s.max()) / 1000.0),
    )
    melted = dom.melt(id_vars="tick_label", var_name="Signal", value_name="Value")
    label_map = {"upi_ok": "UPI OK (%)", "waf_block": "WAF Block (%)", "otp_sec": "OTP Latency (s)"}
    melted["Signal"] = melted["Signal"].map(label_map)
    return (
        alt.Chart(melted)
        .mark_line(strokeWidth=2.3, point=True)
        .encode(
            x=alt.X("tick_label:N", title="IST Time", axis=alt.Axis(labelAngle=-35)),
            y=alt.Y("Value:Q", title="Value (% / sec)"),
            color=alt.Color(
                "Signal:N",
                scale=alt.Scale(domain=["UPI OK (%)", "WAF Block (%)", "OTP Latency (s)"], range=["#059669", "#FB792B", "#7C3AED"]),
                legend=alt.Legend(orient="bottom"),
            ),
            tooltip=["tick_label:N", "Signal:N", alt.Tooltip("Value:Q", format=".2f")],
        )
        .properties(height=225)
        .interactive()
    )


def build_channel_gap_chart(metrics: list[dict[str, Any]]) -> alt.Chart:
    ch_err = extract_channel_errors(metrics)
    rows = [
        {"Layer": "WAF Edge", "Channel": "Web Browser", "5xx (%)": ch_err["waf-edge"]["web"]},
        {"Layer": "WAF Edge", "Channel": "Mobile App", "5xx (%)": ch_err["waf-edge"]["mobile_app"]},
        {"Layer": "API Gateway", "Channel": "Web Browser", "5xx (%)": ch_err["api-gateway"]["web"]},
        {"Layer": "API Gateway", "Channel": "Mobile App", "5xx (%)": ch_err["api-gateway"]["mobile_app"]},
    ]
    cdf = pd.DataFrame(rows)
    return (
        alt.Chart(cdf)
        .mark_bar(cornerRadiusTopLeft=5, cornerRadiusTopRight=5)
        .encode(
            x=alt.X("Layer:N", title=None),
            y=alt.Y("5xx (%):Q", title="5xx Error Rate (%)"),
            xOffset="Channel:N",
            color=alt.Color(
                "Channel:N",
                scale=alt.Scale(domain=["Web Browser", "Mobile App"], range=["#FB792B", "#059669"]),
                legend=alt.Legend(orient="bottom"),
            ),
            tooltip=["Layer:N", "Channel:N", alt.Tooltip("5xx (%):Q", format=".2f")],
        )
        .properties(height=225)
    )


init_session_state()

with st.sidebar:
    st.markdown("## 🚆 IRCTC Control")
    st.caption("External Simulator & Security Controls")
    st.divider()

    st.subheader("1. Live Stream Controls")
    st.session_state.live_polling = st.toggle("Live Auto-Refresh", value=st.session_state.live_polling)
    st.session_state.poll_interval_sec = st.select_slider(
        "Interval (sec)",
        options=[3, 5, 10],
        value=st.session_state.poll_interval_sec,
        disabled=not st.session_state.live_polling,
    )

    st.divider()
    st.subheader("2. Quick Scenario Override")
    st.caption("Writes only to external `data/fault_mode.txt`. Agent stays strictly read-only.")
    quick_buttons = [
        ("Auto-Chaos (All 6)", "auto", "primary"),
        ("Normal Off-Peak", "normal", "secondary"),
        ("Tatkal Auth Sat.", "tatkal_auth", "secondary"),
        ("UPI PG Timeout", "upi_timeout", "secondary"),
        ("OTP Gateway Delay", "otp_delay", "secondary"),
        ("Bot Surge (Web)", "bot_surge", "secondary"),
        ("DB Pool Leak", "db_pool", "secondary"),
        ("Maint. Decoy", "maintenance", "secondary"),
    ]
    for idx, (lbl, mode_val, btn_type) in enumerate(quick_buttons):
        if st.button(lbl, type=btn_type, width="stretch", key=f"sb_btn_{idx}"):
            write_mode(mode_val)
            st.session_state.action_status = None
            st.session_state.manual_run_requested = True
            st.session_state.force_llm = True
            match_lbl = next((k for k, v in SCENARIO_OPTIONS.items() if v == mode_val), st.session_state.selected_label)
            st.session_state.selected_label = match_lbl
            st.toast(f"Simulator mode: `{mode_val}`")
            st.rerun()

    active_mode = read_current_mode().lower()
    mode_palette = {
        "auto": ("#10B981", "rgba(16, 185, 129, 0.16)", "rgba(52, 211, 153, 0.45)", "#A7F3D0"),
        "normal": ("#22C55E", "rgba(34, 197, 94, 0.16)", "rgba(74, 222, 128, 0.45)", "#BBF7D0"),
        "tatkal_auth": ("#F59E0B", "rgba(245, 158, 11, 0.16)", "rgba(251, 191, 36, 0.45)", "#FDE68A"),
        "otp_delay": ("#F59E0B", "rgba(245, 158, 11, 0.16)", "rgba(251, 191, 36, 0.45)", "#FDE68A"),
        "bot_surge": ("#FB792B", "rgba(251, 121, 43, 0.18)", "rgba(253, 186, 116, 0.50)", "#FED7AA"),
        "upi_timeout": ("#EF4444", "rgba(239, 68, 68, 0.16)", "rgba(248, 113, 113, 0.45)", "#FECACA"),
        "db_pool": ("#EF4444", "rgba(239, 68, 68, 0.16)", "rgba(248, 113, 113, 0.45)", "#FECACA"),
        "maintenance": ("#38BDF8", "rgba(56, 189, 248, 0.16)", "rgba(125, 211, 252, 0.45)", "#BAE6FD"),
    }
    accent_c, bg_c, border_c, label_c = mode_palette.get(active_mode, mode_palette["auto"])

    st.markdown(
        f'<div class="mode-badge" style="background: linear-gradient(135deg, {bg_c} 0%, rgba(15, 29, 59, 0.72) 100%); '
        f'border-color: {border_c}; border-left: 4px solid {accent_c};">'
        f'<div class="mode-badge-label" style="color: {label_c};">'
        f'<span class="mode-badge-dot" style="background: {accent_c}; box-shadow: 0 0 8px {accent_c};"></span>'
        f'Active Simulator Mode</div>'
        f'<div class="mode-badge-value">{esc(active_mode.upper())}</div>'
        f'</div>',
        unsafe_allow_html=True,
    )
    st.divider()
    st.subheader("3. Read-Only Engine Proof")
    if st.button("🔒 Attempt DELETE on Agent DB", width="stretch", key="sb_ro_test"):
        st.session_state.ro_test_result = test_write_blocked()
    if st.session_state.ro_test_result:
        ok = st.session_state.ro_test_result.startswith("BLOCKED AS EXPECTED")
        st.markdown(
            f'<div class="{"shield-ok" if ok else "shield-fail"}">'
            f'<b>{"🛡 WRITE BLOCKED BY SQLITE" if ok else "⚠ UNEXPECTED WRITE"}</b><br/>'
            f'<code>{esc(st.session_state.ro_test_result)}</code></div>',
            unsafe_allow_html=True,
        )

active_run_every = st.session_state.poll_interval_sec if st.session_state.live_polling else None


@st.fragment(run_every=active_run_every)
def live_portal() -> None:
    state = run_investigation(use_llm=False)
    status = state.get("status", "UNKNOWN")
    mode_tag = read_current_mode()

    render_html_frame(render_irctc_header(status, mode_tag), height=112, alt_text="IRCTC Navigation Bar")

    if status == "WAITING_FOR_SIMULATOR":
        st.warning("Waiting for live telemetry. Run `python simulator.py` in Terminal 1 to populate `data/irctc_live.db`.")
        return

    window_type = state.get("window_type", "off_peak")
    latest_ts = state.get("latest_ts", "")
    breaches = state.get("breaches", [])
    primary_svc = state.get("primary_service", "All 6 Healthy")
    top_latest = breaches[0]["latest"] if breaches else (state["metrics"][0] if state.get("metrics") else {})
    pending_streak = int(state.get("pending_streak", 0) or 0)
    should_animate = False

    if status == "NORMAL":
        if pending_streak in (1, 2):
            accent, sev_val = "#D97706", f"WATCH ({pending_streak}/3)"
            sev_delta = f"Holding glitch on {state.get('pending_service')}"
            b_title = f"Transient Spike Held — {state.get('pending_service')} ({pending_streak}/3 Ticks)"
            b_sub = "Noise filter active. Alert fires only after 3 consecutive bad ticks (₹0 Gemini quota spent)."
        else:
            accent, sev_val = "#059669", "HEALTHY"
            sev_delta = f"Window: {window_type}"
            b_title = "All 6 IRCTC Services Operating Smoothly"
            b_sub = "Green signal across booking, auth, OTP, PRS & UPI pipelines. Agent polling read-only (?mode=ro)."
        st.session_state.last_event_key = None
        st.session_state.force_llm = False
        st.session_state.manual_run_requested = False

    elif status == "SCHEDULED_MAINTENANCE":
        accent, sev_val = "#2563EB", "MAINT. DECOY"
        sev_delta = "Alert suppressed"
        b_title = "NIGHTLY_MAINTENANCE_DECOY — Suppressed Cleanly"
        b_sub = "11:45 PM – 12:20 AM IST window verified on prs-booking-engine; unrelated services monitored live."
        st.session_state.detected_faults.add("NIGHTLY_MAINTENANCE_DECOY")
        event_key = ("MAINT", "NIGHTLY_MAINTENANCE_DECOY")
        if event_key != st.session_state.last_event_key:
            st.session_state.incident_history.insert(
                0,
                {
                    "timestamp": latest_ts,
                    "fault_type": "NIGHTLY_MAINTENANCE_DECOY",
                    "service": "prs-booking-engine",
                    "action": "SUPPRESSED",
                    "confidence": "N/A",
                    "engine": "rule-filter",
                },
            )
            st.session_state.last_event_key = event_key
            should_animate = st.session_state.manual_run_requested
        st.session_state.force_llm = False
        st.session_state.manual_run_requested = False

    else:
        fault_type = state.get("fault_type", "UNKNOWN_OR_MULTI_FAULT")
        event_key = ("FAULT", fault_type, primary_svc)
        is_new_event = event_key != st.session_state.last_event_key

        if is_new_event or st.session_state.force_llm:
            with st.spinner(f"Auto-detected {fault_type}! Running LangGraph + Gemini RCA + Level 02 Gate..."):
                full_state = run_investigation(use_llm=True)
            st.session_state.cached_report = full_state.get("report")
            st.session_state.cached_approval_package = full_state.get("approval_package")
            st.session_state.cached_llm_mode = full_state.get("llm_mode", "")
            st.session_state.cached_llm_error = full_state.get("llm_error", "")
            state = full_state
            fault_type = state.get("fault_type", fault_type)
            primary_svc = state.get("primary_service", primary_svc)
            if is_new_event:
                st.session_state.action_status = None
                if fault_type in KNOWN_FAULT_TYPES:
                    st.session_state.detected_faults.add(fault_type)
                st.session_state.incident_history.insert(
                    0,
                    {
                        "timestamp": latest_ts,
                        "fault_type": fault_type,
                        "service": primary_svc,
                        "action": "DIAGNOSED → GATE",
                        "confidence": f"{state['confidence']['confidence_pct']}%",
                        "engine": st.session_state.cached_llm_mode,
                    },
                )
            st.session_state.last_event_key = ("FAULT", fault_type, primary_svc)
            st.session_state.force_llm = False
            should_animate = True
            st.session_state.manual_run_requested = False

        conf = state.get(
            "confidence",
            {"confidence_pct": 0.0, "raw_before_cap_pct": 0.0, "cap_applied": False, "band": "LOW_ESCALATE", "factors": {}},
        )
        accent = "#DC2626" if conf["confidence_pct"] >= 80 else "#EA580C"
        sev_val = "CRITICAL (P1)" if conf["confidence_pct"] >= 80 else "HIGH (P2)"
        sev_delta = f"Band: {conf['band']}"
        b_title = f"ANOMALY CONFIRMED — {fault_type}"
        b_sub = (
            f"Root origin isolated to {primary_svc}. Train halted at red signal. "
            f"Confidence {conf['confidence_pct']}% (hard cap 95.0%). Stopped at Human Approval Gate."
        )

    hero_l, hero_r = st.columns([1.0, 1.65], gap="medium")
    with hero_l:
        with st.container(border=True):
            st.markdown(
                '<div class="portal-card-head"><span>🎫 BOOK TICKET &amp; SIMULATE</span>'
                '<span class="portal-tag">SIMULATOR</span></div>',
                unsafe_allow_html=True,
            )
            r1, r2 = st.columns(2)
            with r1:
                st.session_state.route_from = st.selectbox(
                    "From",
                    options=STATIONS,
                    index=STATIONS.index(st.session_state.route_from),
                    key="portal_from",
                )
            with r2:
                st.session_state.route_to = st.selectbox(
                    "To",
                    options=STATIONS,
                    index=STATIONS.index(st.session_state.route_to),
                    key="portal_to",
                )
            st.session_state.travel_class = st.selectbox(
                "Journey Class",
                options=TRAVEL_CLASSES,
                index=TRAVEL_CLASSES.index(st.session_state.travel_class),
                key="portal_class",
            )
            chosen_scenario = st.selectbox(
                "Traffic / Fault Quota Scenario",
                options=list(SCENARIO_OPTIONS.keys()),
                index=list(SCENARIO_OPTIONS.keys()).index(st.session_state.selected_label),
                key="portal_scenario",
            )
            if st.button("🚆 SEARCH & RUN LIVE RCA", type="primary", width="stretch", key="portal_run_btn"):
                st.session_state.selected_label = chosen_scenario
                new_mode = SCENARIO_OPTIONS[chosen_scenario]
                write_mode(new_mode)
                st.session_state.action_status = None
                st.session_state.manual_run_requested = True
                st.session_state.force_llm = True
                st.toast(f"Triggered `{new_mode}` scenario on simulator.py")
                st.rerun()

    with hero_r:
        render_html_frame(
            render_train_hero_scene(
                status=status,
                window_type=window_type,
                banner_title=b_title,
                banner_sub=b_sub,
                route_from=st.session_state.route_from,
                route_to=st.session_state.route_to,
                travel_class=st.session_state.travel_class,
                pending_streak=pending_streak,
                p95_ms=float(top_latest.get("p95_latency_ms", 0)),
                err_pct=float(top_latest.get("error_rate_5xx", 0)),
            ),
            height=298,
            alt_text="Animated Vande Bharat Express Train on Railway Bridge reflecting live system state",
        )

    p95_val = f"{float(top_latest.get('p95_latency_ms', 0)):,.0f} ms"
    err_val = f"{float(top_latest.get('error_rate_5xx', 0)):.1f}%"
    if status == "ANOMALY_CONFIRMED":
        conf = state["confidence"]
        k4_lbl = "Confidence (≤ 95%)"
        k4_val = f"{conf['confidence_pct']}%"
        k4_delta = f"Raw {conf['raw_before_cap_pct']}% • 95% Cap Locked" if conf["cap_applied"] else f"Raw {conf['raw_before_cap_pct']}% • Max 95%"
    else:
        k4_lbl = "Auto-Chaos Coverage"
        k4_val = f"{len(st.session_state.detected_faults)} / 6"
        k4_delta = "Distinct faults caught this session"

    k1, k2, k3, k4 = st.columns(4)
    k1.markdown(render_kpi_card("Signal / Severity", sev_val, sev_delta, accent), unsafe_allow_html=True)
    k2.markdown(render_kpi_card("Isolated Origin", primary_svc, f"Window: {window_type}", "#213D77"), unsafe_allow_html=True)
    k3.markdown(
        render_kpi_card(
            "P95 Latency • 5xx",
            f"{p95_val} • {err_val}",
            f"Web−App gap: {state.get('channel_gap', 0)}%",
            "#FB792B" if status == "ANOMALY_CONFIRMED" else "#059669",
        ),
        unsafe_allow_html=True,
    )
    k4.markdown(render_kpi_card(k4_lbl, k4_val, k4_delta, "#7C3AED"), unsafe_allow_html=True)

    st.write("")
    st.markdown(f"**Auto-Detection Coverage Strip: `{len(st.session_state.detected_faults)} / 6` IRCTC Scenarios Verified**")
    cov_cols = st.columns(6)
    for col, ftype in zip(cov_cols, KNOWN_FAULT_TYPES):
        hit = ftype in st.session_state.detected_faults
        col.markdown(
            f'<div class="{"cov-chip cov-chip-hit" if hit else "cov-chip"}">'
            f'<div class="cov-label">{esc(FAULT_SHORT_LABELS[ftype])}</div>'
            f'<div class="cov-state" style="color:{"#059669" if hit else "#94A3B8"};">'
            f'{"✓ CAUGHT" if hit else "WAITING"}</div></div>',
            unsafe_allow_html=True,
        )

    st.write("")
    top_l, top_r = st.columns([1.3, 1.0], gap="medium")
    with top_l:
        st.subheader("🕸 Live Microservice Booking Junctions")
        render_html_frame(
            render_station_pipeline(state.get("metrics", []), status, primary_svc, breaches, window_type),
            height=364,
            alt_text="Interactive 6-node IRCTC microservice topology with animated packet flow",
        )
    with top_r:
        st.subheader("🎯 Confidence Dial (Hard Cap 95%)")
        gauge_data = (
            state["confidence"]
            if status == "ANOMALY_CONFIRMED"
            else {
                "confidence_pct": 0.0,
                "raw_before_cap_pct": 0.0,
                "cap_applied": False,
                "band": "STANDBY",
                "factors": {
                    "signal_agreement": 0.0,
                    "trace_causality": 0.0,
                    "baseline_strength": 0.0,
                    "alternatives_ruled_out": 1.0,
                    "log_coverage": 0.0,
                    "penalties": 0.0,
                },
            }
        )
        render_html_frame(
            render_confidence_gauge(gauge_data),
            height=190,
            alt_text="Radial confidence gauge capped at 95 percent with 5 weighted factor bars",
        )
        st.caption("**LangGraph Execution Route (8-Node Level 01 + Level 02 Pipeline)**")
        render_html_frame(
            render_langgraph_rail(status, st.session_state.cached_llm_mode),
            height=96,
            alt_text="Animated LangGraph 8-node execution route",
        )

    df_metrics = load_recent_metrics_df()
    if not df_metrics.empty:
        df_metrics["series"] = df_metrics["service"] + " (" + df_metrics["channel"] + ")"
        st.divider()
        st.subheader("📊 Live Multi-Stream Telemetry Graphs")
        g1, g2 = st.columns(2, gap="medium")
        with g1:
            st.markdown("**P95 Latency (`ms`) vs. `3,500 ms` Threshold**")
            st.altair_chart(
                build_threshold_line_chart(df_metrics, "p95_latency_ms", "P95 Latency (ms)", 3500.0, "Critical 3500ms"),
                theme="streamlit",
                width="stretch",
            )
        with g2:
            st.markdown("**5xx Error Rate (`%`) vs. `5.0%` SLA Breach**")
            st.altair_chart(build_error_area_chart(df_metrics), theme="streamlit", width="stretch")

        st.markdown("**Live Ticket-Queue Throughput (`req_per_min`) — Web vs. Mobile App**")
        st.altair_chart(build_throughput_chart(df_metrics), theme="streamlit", width="stretch")

        g3, g4, g5 = st.columns(3, gap="medium")
        with g3:
            st.markdown("**CPU & DB Pool vs. `92%` Limit**")
            st.altair_chart(build_resource_bar_chart(state.get("metrics", [])), theme="streamlit", width="stretch")
        with g4:
            st.markdown("**UPI OK (%) • WAF Block (%) • OTP (s)**")
            st.altair_chart(build_domain_chart(df_metrics), theme="streamlit", width="stretch")
        with g5:
            st.markdown(f"**Web vs. App Isolation (Gap: `{state.get('channel_gap', 0)}%`)**")
            st.altair_chart(build_channel_gap_chart(state.get("metrics", [])), theme="streamlit", width="stretch")

    st.divider()
    d_left, d_right = st.columns([1.15, 1.05], gap="medium")
    with d_left:
        st.subheader("🧠 Root Cause Diagnosis & Safe Read-Only Checks")
        if status == "ANOMALY_CONFIRMED" and st.session_state.cached_report:
            report = st.session_state.cached_report
            conf = state["confidence"]
            cap_note = " • 95% hard cap applied" if conf["cap_applied"] else ""
            st.markdown(
                f'<div class="rca-card" style="--accent:{accent};">'
                f'<div class="agent-name"><span>{esc(state["fault_type"])} — {esc(conf["confidence_pct"])}% Confidence{esc(cap_note)}</span></div>'
                f'<div class="agent-desc" style="margin-top:6px;"><b>Summary:</b> {esc(report["summary"])}</div>'
                f'<div class="agent-desc" style="margin-top:6px;"><b>Root Cause:</b> {esc(report["root_cause"])}</div>'
                f'<div class="agent-desc" style="margin-top:6px;"><b>Why:</b> {esc(report["why_it_happened"])}</div>'
                f'</div>',
                unsafe_allow_html=True,
            )
            st.caption(
                f"Engine: `{st.session_state.cached_llm_mode}` • "
                f"Deploy ID: `{state.get('context', {}).get('recent_deploy_id', 'none')}`"
            )
            if st.session_state.cached_llm_error:
                st.warning(f"LLM fallback reason: {st.session_state.cached_llm_error}")
            st.markdown("**Ruled Out:** " + ", ".join(f"`{s}`" for s in state.get("ruled_out_services", [])))
            st.markdown("**Safe Read-Only Checks:**")
            for item in report.get("recommended_readonly_checks", []):
                st.markdown(f"- {item}")

            export_payload = json.dumps(
                {
                    "timestamp": latest_ts,
                    "fault_type": state["fault_type"],
                    "primary_service": primary_svc,
                    "confidence": conf,
                    "report": report,
                    "approval_package": st.session_state.cached_approval_package,
                    "engine": st.session_state.cached_llm_mode,
                    "access_mode": "STRICT_READ_ONLY",
                    "changes_applied": False,
                },
                indent=2,
            )
            b1, b2 = st.columns(2)
            with b1:
                st.download_button(
                    "📥 Export Evidence JSON",
                    data=export_payload,
                    file_name=f"irctc_rca_{state['fault_type'].lower()}.json",
                    mime="application/json",
                    type="primary",
                    width="stretch",
                    key="dl_evidence_json",
                )
            with b2:
                if st.button("🛑 Escalate to L3 SRE", width="stretch", key="btn_escalate"):
                    st.session_state.action_status = "escalated"
            if st.session_state.action_status == "escalated":
                st.error("Escalated to L3 SRE on-call with evidence JSON attached. Zero write commands executed.")
        elif status == "SCHEDULED_MAINTENANCE":
            st.info(
                "Scheduled nightly maintenance (`11:45 PM – 12:20 AM IST`) detected on `prs-booking-engine`. "
                "Alert suppressed cleanly while non-PRS services stay monitored."
            )
        else:
            st.success(
                "No confirmed incident. Requires **3 consecutive breached ticks** outside maintenance before invoking Gemini "
                "— eliminating false pages and conserving free-tier quota."
            )

        trace_steps = build_trace_steps(state, st.session_state.cached_llm_mode)
        st.markdown("**Agent Node Execution Trace (Level 01 + Level 02)**")
        if should_animate:
            with st.status("Executing Read-Only LangGraph Pipeline...", expanded=True) as pipe_status:
                for nm, bg, desc, col in trace_steps:
                    st.markdown(render_agent_step(nm, bg, desc, col), unsafe_allow_html=True)
                    time.sleep(0.14)
                pipe_status.update(label="Read-Only RCA + Approval Package Complete!", state="complete", expanded=True)
        else:
            for nm, bg, desc, col in trace_steps:
                st.markdown(render_agent_step(nm, bg, desc, col), unsafe_allow_html=True)

    with d_right:
        st.subheader("📡 Live Railway Log Console")
        f1, f2 = st.columns(2)
        with f1:
            svc_filter = st.selectbox("Service Filter", options=["ALL", *ALL_SERVICES], key="log_svc_flt")
        with f2:
            sev_filter = st.selectbox("Severity Filter", options=["ALL", "ERROR", "WARN", "INFO"], key="log_sev_flt")
        all_logs = load_recent_logs(limit=40)
        filtered = [
            r for r in all_logs
            if (svc_filter == "ALL" or r.get("service") == svc_filter)
            and (sev_filter == "ALL" or str(r.get("severity", "")).upper() == sev_filter)
        ]
        render_html_frame(render_log_console(filtered[-25:]), height=274, alt_text="Filterable live log stream console")

    st.divider()
    t_mat, t_hist, t_hyp, t_aud, t_l2 = st.tabs(
        [
            "🧩 Service Matrix (Sparklines)",
            "🗂 Incident Log",
            "🔍 Hypothesis Scores & Traces",
            "🔒 Read-Only Audit Trail",
            "🛡️ Level 02: Remediation & Approval Gate",
        ]
    )
    with t_mat:
        df_health = build_health_df(state.get("metrics", []), window_type)
        if not df_health.empty:
            st.dataframe(
                df_health,
                width="stretch",
                hide_index=True,
                column_config={
                    "Latency Trend": st.column_config.LineChartColumn("Latency Trend (ms)", width="medium"),
                    "CPU": st.column_config.ProgressColumn("CPU %", min_value=0, max_value=100, format="%.0f%%"),
                    "DB Pool": st.column_config.ProgressColumn("DB Pool %", min_value=0, max_value=100, format="%.0f%%"),
                },
            )
    with t_hist:
        if st.session_state.incident_history:
            st.dataframe(pd.DataFrame(st.session_state.incident_history[:25]), width="stretch", hide_index=True)
        else:
            st.caption("Waiting for the first auto-injected error (~15–20 seconds in Auto-Chaos mode).")
    with t_hyp:
        if status == "ANOMALY_CONFIRMED":
            h1, h2 = st.columns(2)
            with h1:
                hyp_scores = state.get("hypothesis_scores", {})
                if hyp_scores:
                    st.dataframe(
                        pd.DataFrame([{"Fault Type": k, "Match Score": v} for k, v in hyp_scores.items()]),
                        width="stretch",
                        hide_index=True,
                        column_config={
                            "Match Score": st.column_config.ProgressColumn("Match Score", min_value=0.0, max_value=1.0, format="%.2f")
                        },
                    )
                st.json(state.get("confidence", {}).get("factors", {}))
            with h2:
                st.write("**Fresh 3-Tick Error Logs**")
                st.json(state.get("error_logs", []))
                st.write("**Slow / Error Traces**")
                st.json(state.get("slow_traces", []))
        else:
            st.caption("Hypothesis scores and fresh 3-tick trace evidence populate when an anomaly confirms.")
    with t_aud:
        if AUDIT_PATH.exists():
            lines = AUDIT_PATH.read_text(encoding="utf-8").splitlines()[-15:]
            st.json([json.loads(line) for line in lines])
        else:
            st.caption("No read-only queries logged yet.")
    with t_l2:
        st.subheader("Level 02: Remediation Recommendation & Human Approval Gate")
        st.warning(
            "**GATE ACTIVE — ZERO CHANGES APPLIED.** "
            "The agent stops here. All proposals below are advisory read-only previews awaiting authorized human review."
        )

        pkg = state.get("approval_package") or (
            st.session_state.cached_approval_package if status == "ANOMALY_CONFIRMED" else None
        )
        if not pkg:
            st.info(
                "No confirmed incident requires remediation right now "
                "(system healthy, waiting for simulator, or in scheduled nightly maintenance)."
            )
        else:
            gate_status = pkg.get("gate_status", "PENDING_HUMAN_APPROVAL")
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Gate Status", gate_status)
            c2.metric("Fault Code", pkg.get("fault_code", "N/A"))
            c3.metric("Confidence (≤ 95%)", f"{pkg.get('confidence_pct', 0.0):.1f}%")
            c4.metric("Changes Applied", "FALSE (Blocked)")

            st.divider()

            prop = pkg.get("proposal", {})
            st.markdown(f"### 1. Proposed Fix (`{prop.get('action_id', 'ACT')}`)")
            st.write(
                f"**{prop.get('title', '')}** — Target service: `{prop.get('target_service', '')}` "
                f"· Type: `{prop.get('change_type', '')}`"
            )
            st.code(prop.get("proposed_change", "# NO CHANGE PROPOSED"), language="bash")
            if prop.get("evidence_refs"):
                st.caption(f"Linked Level 01 Evidence IDs: {', '.join(prop['evidence_refs'])}")

            risk = pkg.get("risk_and_impact", {})
            st.markdown("### 2. Risks & Blast Radius")
            r1, r2, r3 = st.columns(3)
            r1.metric("Severity", risk.get("severity", "LOW"))
            r2.metric("Risk Level", risk.get("risk_level", "LOW"))
            r3.metric("Reversibility", risk.get("reversibility", "N/A"))

            blast = risk.get("blast_radius_services", [])
            st.write(
                "**Downstream Blast Radius:** "
                + (", ".join(f"`{s}`" for s in blast) if blast else "None (terminal leaf service)")
            )
            st.write(f"**Passenger Impact:** {risk.get('passenger_impact', '')}")
            if risk.get("side_effects"):
                st.write("**Potential Side Effects:** " + " · ".join(risk["side_effects"]))

            with st.expander("✅ Validation Approach (Read-Only Checks)", expanded=True):
                val = pkg.get("validation_plan", {})
                for chk in val.get("read_only_checks", []):
                    st.write(f"- {chk}")
                st.caption(
                    f"**Success Criteria:** {val.get('success_criteria', '')} | "
                    f"**Window:** {val.get('observation_window', '')}"
                )

            with st.expander("↩️ Rollback Plan & Abort Triggers", expanded=True):
                rb = pkg.get("rollback_plan", {})
                st.write("**Preconditions:**")
                for p in rb.get("preconditions", []):
                    st.write(f"- {p}")
                st.write("**Rollback Steps (Preview Only):**")
                for s in rb.get("rollback_steps", []):
                    st.code(s, language="bash")
                st.write("**Abort Triggers:**")
                for t in rb.get("abort_triggers", []):
                    st.write(f"- {t}")

            st.divider()
            st.markdown("### 3. Human Approval Gate (Audit-Only — Does Not Execute)")
            operator_name = st.text_input("Operator / SRE Name", value="oncall-sre", key="l2_operator")
            operator_notes = st.text_input(
                "Decision Notes (optional)",
                placeholder="e.g., Approved for manual execution in change window",
                key="l2_notes",
            )

            b1, b2, b3, b4 = st.columns([1, 1, 1, 1.4])
            if b1.button("✅ Approve (Dry-Run)", width="stretch", key="l2_approve"):
                log_human_gate_decision(pkg["package_id"], pkg["fault_code"], "APPROVED_DRY_RUN", operator_name, operator_notes)
                st.success("Decision logged: APPROVED_DRY_RUN. No system changes were applied.")
            if b2.button("❌ Reject", width="stretch", key="l2_reject"):
                log_human_gate_decision(pkg["package_id"], pkg["fault_code"], "REJECTED", operator_name, operator_notes)
                st.error("Decision logged: REJECTED. Package blocked.")
            if b3.button("⏸️ Hold / Escalate", width="stretch", key="l2_hold"):
                log_human_gate_decision(pkg["package_id"], pkg["fault_code"], "HOLD_ESCALATE", operator_name, operator_notes)
                st.warning("Decision logged: HOLD_ESCALATE. Escalated to L3 SRE.")
            with b4:
                st.download_button(
                    "📥 Export Approval Package JSON",
                    data=json.dumps(pkg, indent=2),
                    file_name=f"irctc_approval_package_{pkg.get('fault_code', 'incident').lower()}.json",
                    mime="application/json",
                    type="primary",
                    width="stretch",
                    key="l2_export",
                )

            if APPROVAL_AUDIT_PATH.exists():
                with st.expander("📜 Human Approval Audit Log", expanded=False):
                    lines = APPROVAL_AUDIT_PATH.read_text(encoding="utf-8").strip().splitlines()
                    for line in reversed(lines[-10:]):
                        st.json(json.loads(line))

    st.markdown(
        '<div class="portal-footer">'
        '<b>IRCTC - AI RCA (Level 01 + Level 02)</b> &bull; '
        'Simulated telemetry modeled on public PRS / Indian Railways patterns (not affiliated with IRCTC or CRIS) &bull; '
        'Strict SQLite <code>?mode=ro</code> &bull; Deterministic Confidence Hard-Capped at <b>95.0%</b> &bull; '
        'Zero Auto-Execution (Stops at Human Approval Gate)'
        '</div>',
        unsafe_allow_html=True,
    )


live_portal()