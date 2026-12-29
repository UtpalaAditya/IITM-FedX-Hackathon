<div align="center">

# 🚄 IRCTC - AI RCA

### Autonomous Read-Only Root Cause Analysis & Governed Remediation (Level 01 + Level 02)

![Python](https://img.shields.io/badge/Python-3.10%2B-213D77?style=for-the-badge&logo=python&logoColor=white)
![Streamlit](https://img.shields.io/badge/Streamlit-Live%20Portal-FB792B?style=for-the-badge&logo=streamlit&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-8--Node%20DAG-059669?style=for-the-badge)
![SQLite RO](https://img.shields.io/badge/Database-URI%20%3Fmode%3Dro-DC2626?style=for-the-badge&logo=sqlite&logoColor=white)
![Confidence Cap](https://img.shields.io/badge/Confidence%20Cap-%E2%89%A4%2095.0%25-7C3AED?style=for-the-badge)
![Level 02 Gate](https://img.shields.io/badge/Execution-Blocked%20%2F%20Human%20Gate-D97706?style=for-the-badge)
![Data](https://img.shields.io/badge/Telemetry-100%25%20Synthetic-0284C7?style=for-the-badge)

**Observe** &rarr; **Filter Noise** &rarr; **Detect (3-Tick)** &rarr; **Investigate** &rarr; **Correlate Topology** &rarr; **Score (&le; 95%)** &rarr; **Diagnose** &rarr; **L2 Remediation Plan** &rarr; **Human Approval Gate (STOP)**

</div>

---

> ### ⚠️ Disclaimer
> *This repository implements a **100% synthetic simulator** modeled on public Indian Railways / PRS architectural patterns. It is **not affiliated with IRCTC or CRIS**, has zero connectivity to production systems, and never processes real passenger data or government identifiers.*

---

## 🏗️ System Architecture & Flowcharts

### 1. Synthetic Microservice Topology

```mermaid
flowchart LR
    WAF["waf-edge<br/>(Bot Filter)"] --> GW["api-gateway<br/>(Router)"]
    GW --> AUTH["auth-service<br/>(Sessions)"]
    GW --> OTP["aadhaar-otp-gateway<br/>(Tatkal KYC)"]
    GW --> PRS["prs-booking-engine<br/>(Berth Lock)"]
    PRS --> UPI["payment-upi-switch<br/>(iPAY / UPI)"]

    style WAF fill:#213D77,color:#fff,stroke:#FB792B,stroke-width:2px
    style GW fill:#213D77,color:#fff,stroke:#FB792B,stroke-width:2px
    style AUTH fill:#1E3A5F,color:#fff,stroke:#38BDF8,stroke-width:1.5px
    style OTP fill:#1E3A5F,color:#fff,stroke:#38BDF8,stroke-width:1.5px
    style PRS fill:#162950,color:#fff,stroke:#FB792B,stroke-width:2px
    style UPI fill:#065F46,color:#fff,stroke:#10B981,stroke-width:2px
```

### 2. Read-Only 8-Node LangGraph Execution Pipeline (Level 01 + Level 02)

```mermaid
flowchart TD
    S["External simulator.py<br/>(Writes synthetic telemetry)"] -->|WAL / SQLite| DB[("data/irctc_live.db")]
    DB -->|"Strict URI ?mode=ro<br/>(SELECT-only)"| N1["1. Observer Node<br/>Ingest 160-row window + ops context"]
    N1 --> N2{"2. Threshold Detector<br/>3/3 Bad Ticks & Not Maintenance?"}
    N2 -->|"No / Transient (1-2 ticks)<br/>or Maint. Decoy"| END_FAST["EARLY EXIT → END<br/>(₹0 Gemini Quota Consumed)"]
    N2 -->|"Yes (3/3 Confirmed)"| N3["3. Evidence Investigator<br/>Match fresh trace IDs + error logs"]
    N3 --> N4["4. Topology Correlator<br/>Walk DAG • Rule out symptoms • Δ margin"]
    N4 --> N5["5. Confidence Scorer<br/>5-Factor Weighted Model • Cap ≤ 95.0%"]
    N5 --> N6["6. Synthesis Node (Gemini)<br/>Structured IncidentReport JSON"]
    N6 --> N7["7. L2 Remediation Planner<br/>remediation.py • Advisory ApprovalPackage"]
    N7 --> N8["8. Human Approval Gate<br/>HARD STOP • changes_applied = False"]
    N8 --> UI["Streamlit Portal<br/>Level 01 RCA • Level 02 Gate • Audit Trail"]
```

---

## 🛡️ Level 02: Remediation & Human Approval Gate

Once Level 01 confirms a fault across 3 consecutive ticks, **Node 7 (`remediation.py`)** generates a deterministic, **advisory-only** `ApprovalPackage` and **Node 8** halts execution cleanly at the human approval gate:

| Pillar | What the Approval Package Includes |
| :--- | :--- |
| **Proposed Fix** | `action_id`, target service, change type (`scale`, `circuit_breaker`, `config`, `rate_limit`, `rollback`), preview-only diff/command, and linked Level 01 evidence IDs. |
| **Risks & Impact** | `severity`, `risk_level`, `reversibility`, downstream `blast_radius_services` computed from the 6-node DAG, passenger impact summary, and potential side effects. |
| **Validation Approach** | Read-only post-change checks, explicit success criteria, and observation window (tick count). |
| **Rollback Plan** | Preconditions, preview-only rollback commands, and automatic abort triggers. |

> **Hard Safety Invariant:** Every generated package enforces `execution_blocked: true` and `changes_applied: false`. Clicking **Approve (Dry-Run)**, **Reject**, or **Hold / Escalate** in the portal only appends an audit record to `data/approval_audit.jsonl`—it **never** modifies `irctc_live.db` or executes any fix.

---

## 🧪 Fault Injection Catalogue (6/6 Scenarios)

| Fault Code | Scenario | Primary Service | Key Signal Signature |
| :--- | :--- | :--- | :--- |
| `TATKAL_AUTH_SATURATION` | Tatkal Auth Saturation (10 AM IST) | `auth-service` | P95 latency & CPU spike, session queuing, cascading gateway 5xx |
| `UPI_PG_TIMEOUT` | UPI Payment Gateway Timeout | `payment-upi-switch` | `payment_success_pct < 85%`, elevated P95, `PG_TIMEOUT` trace spans |
| `AADHAAR_OTP_DELAY` | Aadhaar OTP Delivery Delay | `aadhaar-otp-gateway` | `otp_delivery_ms > 15,000 ms`, auth retry storms, drop in bookings |
| `BOT_SCRAPER_SURGE` | Bot Scraper Surge (Web Only) | `waf-edge` | `waf_block_rate ≥ 25%`, high **Web − Mobile App** 5xx channel gap |
| `DB_POOL_EXHAUSTION` | DB Pool Exhaustion (Post-Deploy) | `prs-booking-engine` | `db_conn_pool_pct ≥ 92%`, lock contention, correlated deploy ID |
| `NIGHTLY_MAINTENANCE_DECOY` | Nightly Maintenance Decoy | `prs-booking-engine` | `11:45 PM – 12:20 AM IST` expected window — **suppressed cleanly** |

---

## 🎯 Deterministic Confidence Model

The confidence score measures **evidence strength** and is computed strictly in deterministic Python before the LLM synthesis step runs:

```text
C_raw   = 100 * (0.30 * S_sig + 0.25 * S_trace + 0.20 * S_z + 0.15 * S_rule + 0.10 * S_log - P_amb)
C_final = min(95.0, max(10.0, C_raw))
```

| Symbol | Component | Weight | What It Measures |
| :---: | :--- | :---: | :--- |
| `S_sig` | **Signal Agreement** | **30%** | Cross-metric alignment (latency, 5xx, CPU, DB pool, domain KPIs) |
| `S_trace` | **Trace Causality** | **25%** | Span-level evidence linking root origin to downstream symptoms |
| `S_z` | **Baseline Z-Score** | **20%** | Magnitude of deviation from the active traffic-window baseline |
| `S_rule` | **Alternatives Ruled Out** | **15%** | Fraction of competing hypotheses / services eliminated via topology |
| `S_log` | **Log Coverage** | **10%** | Completeness of fresh 3-tick error log evidence |
| `P_amb` | **Ambiguity Penalty** | `−` | Deducted when signals conflict, data is missing, or multiple faults overlap |

> **Why cap at `95.0%`?** Maintaining a permanent **5% epistemic headroom** ensures the agent never projects fabricated certainty under incomplete observability.

---

## 🔒 Security Boundaries & Guardrails

- **Database Read-Only Lock (`?mode=ro`):** Every agent query opens SQLite using the read-only URI flag (`file:...?mode=ro`). Write operations fail at the storage engine level.
- **Live Write-Block Verification:** Click **`🔒 Attempt DELETE on Agent DB`** in the portal sidebar to execute `test_write_blocked()` and verify the block live.
- **Zero Auto-Execution:** Level 02 stops hard at Node 8 (`Human Approval Gate`). No remediation commands are ever executed.
- **Process Isolation:** Fault injection writes only to `data/fault_mode.txt` via the external `simulator.py` process.
- **Prompt-Injection Defense:** Log messages, trace attributes, and error codes are delimited strictly as untrusted evidence—never parsed as instructions.
- **Immutable Audit Trails:** Every read-only SQL query logs to `data/audit_log.jsonl`, and every human approval decision logs to `data/approval_audit.jsonl`.

---

## 📂 Repository Structure

```text
IITM-FedX-Hackathon/
├── app.py                  # Streamlit portal (Level 01 Dashboard + Level 02 Approval Gate)
├── agent.py                # LangGraph 8-node read-only RCA & gate engine
├── remediation.py          # Level 02 advisory playbook, blast-radius & rollback builder
├── simulator.py            # External synthetic telemetry generator & fault injector
├── data/
│   ├── fault_mode.txt      # Decoupled scenario override control file
│   ├── audit_log.jsonl     # Append-only read-only query audit log (runtime)
│   └── approval_audit.jsonl # Append-only human gate decision log (runtime)
├── docs/
│   └── IRCTC_AI_Agent.pptx
│    └──IRCTC_AI_RCA_IITM_Final.pptx
├── requirements.txt        # Pinned Python dependencies
└── README.md
```

---

## 🚀 Quickstart (Run Locally)

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Start the telemetry simulator (Terminal 1)
python simulator.py

# 3. Launch the read-only AI RCA portal (Terminal 2)
streamlit run app.py
```

Open **`http://localhost:8501`** in your browser. In **Auto-Chaos** mode, the portal cycles through all 6 IRCTC fault scenarios automatically—or use the sidebar buttons to trigger any specific scenario on demand and inspect the **🛡️ Level 02: Remediation & Approval Gate** tab.

---

## 👥 Project Details

| Field | Detail |
| :--- | :--- |
| **Project** | IRCTC - AI RCA (Level 01 + Level 02 Complete Solution) |
| **Team** | ALPHYNEX |
| **Members** | Aditya, Joshna, Sravani, Dharani |
| **Institute** | GITAM (Gandhi Institute of Technology and Management) |
| **GitHub** | [https://github.com/UtpalaAditya/IITM-FedX-Hackathon](https://github.com/UtpalaAditya/IITM-FedX-Hackathon) |
