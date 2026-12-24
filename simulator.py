import random
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
DATA_DIR = Path("data")
DB_PATH = DATA_DIR / "irctc_live.db"
MODE_FILE = DATA_DIR / "fault_mode.txt"

SERVICES = [
    "api-gateway",
    "auth-service",
    "prs-booking-engine",
    "aadhaar-otp-gateway",
    "payment-upi-switch",
    "waf-edge",
]

ALL_FAULT_MODES = [
    "tatkal_auth",
    "upi_timeout",
    "otp_delay",
    "bot_surge",
    "db_pool",
    "maintenance",
]

GLITCH_MODES = [
    "tatkal_auth",
    "upi_timeout",
    "otp_delay",
    "bot_surge",
    "db_pool",
]

VALID_MODES = {"auto", "normal", *ALL_FAULT_MODES}

# Timing in 3-second ticks:
# 4 normal ticks (12s) -> 6 fault ticks (18s) -> next random error in bag
NORMAL_TICKS_BETWEEN_FAULTS = 4
FAULT_HOLD_TICKS = 6


class AutoChaosScheduler:
    """Cycles healthy traffic and all 6 errors in random order without repeats."""

    def __init__(self, glitch_prob: float = 0.55):
        self.bag: list[str] = []
        self.phase: str = "normal"  # "normal" or "fault"
        self.ticks_left: int = NORMAL_TICKS_BETWEEN_FAULTS
        self.current_fault: str = "normal"
        self.pending_glitch: str | None = None
        self.glitch_prob = glitch_prob

    def _refill_bag(self) -> None:
        self.bag = ALL_FAULT_MODES.copy()
        random.shuffle(self.bag)

    def next_mode(self) -> tuple[str, str]:
        """Returns (effective_mode_to_emit, phase_label_for_terminal)."""
        if self.phase == "normal":
            # Optional 1-tick transient glitch on tick 2 of normal phase (leaves 2 clean ticks before real fault)
            if self.ticks_left == NORMAL_TICKS_BETWEEN_FAULTS - 1 and self.pending_glitch:
                glitch = self.pending_glitch
                self.pending_glitch = None
                self.ticks_left -= 1
                return glitch, f"normal+1tick_glitch({glitch})"

            self.ticks_left -= 1
            if self.ticks_left <= 0:
                if not self.bag:
                    self._refill_bag()
                self.current_fault = self.bag.pop()
                self.phase = "fault"
                self.ticks_left = FAULT_HOLD_TICKS
            return "normal", "normal"

        # Fault phase
        active = self.current_fault
        tick_num = FAULT_HOLD_TICKS - self.ticks_left + 1
        self.ticks_left -= 1
        if self.ticks_left <= 0:
            self.phase = "normal"
            self.ticks_left = NORMAL_TICKS_BETWEEN_FAULTS
            self.pending_glitch = (
                random.choice(GLITCH_MODES) if random.random() < self.glitch_prob else None
            )
        return active, f"fault:{active} ({tick_num}/{FAULT_HOLD_TICKS})"


def init_db() -> sqlite3.Connection:
    DATA_DIR.mkdir(exist_ok=True)
    # Default to "auto" so all 6 errors inject automatically on first launch
    if not MODE_FILE.exists():
        MODE_FILE.write_text("auto", encoding="utf-8")

    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS metrics (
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

        CREATE TABLE IF NOT EXISTS logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT,
            trace_id TEXT,
            service TEXT,
            severity TEXT,
            error_code TEXT,
            message TEXT
        );

        CREATE TABLE IF NOT EXISTS traces (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT,
            trace_id TEXT,
            service TEXT,
            operation TEXT,
            duration_ms REAL,
            status TEXT
        );

        CREATE TABLE IF NOT EXISTS ops_context (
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


def read_control_mode() -> str:
    try:
        mode = MODE_FILE.read_text(encoding="utf-8").strip().lower()
        return mode if mode in VALID_MODES else "auto"
    except OSError:
        return "auto"


def build_tick(mode: str):
    ts = datetime.now(IST).isoformat(timespec="seconds")
    trace_id = f"tr-{uuid.uuid4().hex[:8]}"

    window_type = "off_peak"
    deploy_id = "none"
    notes = "Simulated normal Indian Railways off-peak traffic."

    # Operational context stays realistic (never leaks the fault name to the agent)
    if mode in {"tatkal_auth", "otp_delay"}:
        window_type = "tatkal_ac"
        notes = "10:00 AM IST AC Tatkal booking window active."
    elif mode == "db_pool":
        deploy_id = "PRS-DEPLOY-2026.12.23-r4"
        notes = "Rolling connection-pool config update deployed 4 minutes ago."
    elif mode == "maintenance":
        window_type = "nightly_maintenance"
        notes = "Scheduled nightly maintenance window (11:45 PM - 12:20 AM IST)."

    # Healthy baseline values
    m = {
        s: {
            "req_per_min": random.uniform(220, 340),
            "p95_latency_ms": random.uniform(190, 390),
            "error_rate_5xx": random.uniform(0.05, 0.30),
            "cpu_pct": random.uniform(24, 44),
            "db_conn_pool_pct": random.uniform(22, 42),
            "payment_success_pct": random.uniform(96.5, 99.2),
            "otp_delivery_ms": random.uniform(1300, 2900),
            "waf_block_rate": random.uniform(0.6, 2.0),
        }
        for s in SERVICES
    }

    if window_type == "tatkal_ac":
        for s in SERVICES:
            m[s]["req_per_min"] = random.uniform(1800, 2600)
            m[s]["p95_latency_ms"] = random.uniform(650, 1300)
            m[s]["error_rate_5xx"] = random.uniform(0.3, 0.9)
            m[s]["cpu_pct"] = random.uniform(60, 80)
            m[s]["db_conn_pool_pct"] = random.uniform(55, 76)
            m[s]["payment_success_pct"] = random.uniform(91.0, 95.5)
            m[s]["otp_delivery_ms"] = random.uniform(2800, 5600)
            m[s]["waf_block_rate"] = random.uniform(3.5, 9.0)

    metric_rows = []
    log_rows = []
    trace_rows = []

    span_ops = {
        "waf-edge": "filter_request",
        "api-gateway": "route_api",
        "auth-service": "verify_session",
        "aadhaar-otp-gateway": "verify_otp",
        "prs-booking-engine": "lock_berth",
        "payment-upi-switch": "confirm_upi",
    }

    if mode == "tatkal_auth":
        m["auth-service"].update({
            "req_per_min": random.uniform(4200, 5600),
            "cpu_pct": random.uniform(94, 99),
            "p95_latency_ms": random.uniform(4500, 6800),
            "error_rate_5xx": random.uniform(8.0, 14.5),
        })
        m["api-gateway"]["p95_latency_ms"] = random.uniform(2400, 3400)
        log_rows.append((ts, trace_id, "auth-service", "ERROR", "AUTH_CPU_SAT", "Login queue saturated; thread pool exhausted during Tatkal burst."))

    elif mode == "upi_timeout":
        m["payment-upi-switch"].update({
            "p95_latency_ms": random.uniform(7200, 10800),
            "error_rate_5xx": random.uniform(7.5, 13.0),
            "payment_success_pct": random.uniform(62.0, 74.0),
        })
        log_rows.append((ts, trace_id, "payment-upi-switch", "ERROR", "PG_TIMEOUT", "UPI switch callback timed out after 8000ms; berth lock released or pending reconciliation."))

    elif mode == "otp_delay":
        m["aadhaar-otp-gateway"].update({
            "otp_delivery_ms": random.uniform(19000, 27500),
            "p95_latency_ms": random.uniform(4800, 7900),
            "error_rate_5xx": random.uniform(5.8, 9.5),
        })
        log_rows.append((ts, trace_id, "aadhaar-otp-gateway", "ERROR", "OTP_GATEWAY_LAG", "Aadhaar e-KYC OTP response exceeded 15s SLA threshold."))

    elif mode == "bot_surge":
        m["waf-edge"].update({
            "req_per_min": random.uniform(5800, 7500),
            "waf_block_rate": random.uniform(36.0, 56.0),
        })
        log_rows.append((ts, trace_id, "waf-edge", "ERROR", "WAF_403_BOT", "Automated scraper surge blocked from concentrated IP subnets on web channel."))

    elif mode == "db_pool":
        m["prs-booking-engine"].update({
            "db_conn_pool_pct": random.uniform(95.0, 100.0),
            "p95_latency_ms": random.uniform(4100, 6200),
            "error_rate_5xx": random.uniform(6.5, 12.0),
            "cpu_pct": random.uniform(46, 58),
        })
        log_rows.append((ts, trace_id, "prs-booking-engine", "ERROR", "DB_POOL_EXHAUSTED", "No free PRS DB connections after PRS-DEPLOY-2026.12.23-r4 rollout."))

    elif mode == "maintenance":
        m["prs-booking-engine"].update({
            "req_per_min": random.uniform(5, 20),
            "p95_latency_ms": random.uniform(3800, 4500),
            "error_rate_5xx": 100.0,
        })
        log_rows.append((ts, trace_id, "prs-booking-engine", "WARN", "MAINT_503", "Booking temporarily paused for scheduled nightly maintenance (11:45 PM - 12:20 AM IST)."))

    for s in SERVICES:
        d = m[s]
        if s in {"waf-edge", "api-gateway"}:
            web_err = d["error_rate_5xx"]
            web_lat = d["p95_latency_ms"]
            web_waf = d["waf_block_rate"]
            app_err = random.uniform(0.1, 0.7)
            app_lat = random.uniform(220, 480)
            app_waf = random.uniform(0.5, 2.0)

            if mode == "bot_surge":
                web_err = random.uniform(9.5, 15.0)
                web_lat = random.uniform(3800, 5200)
                web_waf = random.uniform(38.0, 58.0)

            metric_rows.append((ts, window_type, s, "web", d["req_per_min"] * 0.65, web_lat, web_err, d["cpu_pct"], d["db_conn_pool_pct"], d["payment_success_pct"], d["otp_delivery_ms"], web_waf))
            metric_rows.append((ts, window_type, s, "mobile_app", d["req_per_min"] * 0.35, app_lat, app_err, d["cpu_pct"] * 0.85, d["db_conn_pool_pct"], d["payment_success_pct"], d["otp_delivery_ms"], app_waf))
        else:
            metric_rows.append((ts, window_type, s, "both", d["req_per_min"], d["p95_latency_ms"], d["error_rate_5xx"], d["cpu_pct"], d["db_conn_pool_pct"], d["payment_success_pct"], d["otp_delivery_ms"], d["waf_block_rate"]))

        is_slow = (
            (mode == "tatkal_auth" and s == "auth-service")
            or (mode == "upi_timeout" and s == "payment-upi-switch")
            or (mode == "otp_delay" and s == "aadhaar-otp-gateway")
            or (mode == "bot_surge" and s == "waf-edge")
            or (mode == "db_pool" and s == "prs-booking-engine")
            or (mode == "maintenance" and s == "prs-booking-engine")
        )
        duration = (
            d["p95_latency_ms"] * 0.9
            if not is_slow
            else max(d["p95_latency_ms"], d["otp_delivery_ms"] if mode == "otp_delay" else 4200)
        )
        status = "ERROR" if is_slow else "OK"
        trace_rows.append((ts, trace_id, s, span_ops[s], round(duration, 1), status))

    if not log_rows:
        log_rows.append((ts, trace_id, "api-gateway", "INFO", "OK_200", "Booking funnel healthy across web and Rail Connect mobile app."))

    context_row = (ts, window_type, deploy_id, notes)
    return metric_rows, log_rows, trace_rows, context_row


def main():
    conn = init_db()
    scheduler = AutoChaosScheduler()
    print(f"IRCTC Live Simulator started -> {DB_PATH}")
    print("Default control mode: AUTO (randomly cycles all 6 errors + 1-tick glitches). Press Ctrl+C to stop.")

    try:
        while True:
            control = read_control_mode()
            if control == "auto":
                effective_mode, label = scheduler.next_mode()
            else:
                effective_mode, label = control, f"manual:{control}"

            metric_rows, log_rows, trace_rows, context_row = build_tick(effective_mode)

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
            conn.execute("DELETE FROM metrics WHERE id < (SELECT MAX(id) - 1600 FROM metrics)")
            conn.execute("DELETE FROM logs WHERE id < (SELECT MAX(id) - 400 FROM logs)")
            conn.execute("DELETE FROM traces WHERE id < (SELECT MAX(id) - 800 FROM traces)")
            conn.commit()

            print(f"[{context_row[0]}] control={control:<11} active={label:<32} window={context_row[1]}")
            time.sleep(3)
    except KeyboardInterrupt:
        print("\nSimulator stopped.")
    finally:
        conn.close()


if __name__ == "__main__":
    main()