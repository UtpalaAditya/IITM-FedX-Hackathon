# IITM-FedX-Hackathon
Autonomous Read-Only AI RCA Agent on an IRCTC-inspired synthetic live data platform
<div align="center">

# 🚄 IRCTC - AI RCA

### Autonomous Read-Only Root Cause Analysis Agent on an IRCTC-Inspired Synthetic System

![Python](https://img.shields.io/badge/Python-3.10%2B-213D77?style=for-the-badge&logo=python&logoColor=white)
![Streamlit](https://img.shields.io/badge/Streamlit-Live%20Portal-FB792B?style=for-the-badge&logo=streamlit&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-6--Node%20DAG-059669?style=for-the-badge)
![SQLite RO](https://img.shields.io/badge/Database-URI%20%3Fmode%3Dro-DC2626?style=for-the-badge&logo=sqlite&logoColor=white)
![Confidence Cap](https://img.shields.io/badge/Confidence%20Cap-%E2%89%A4%2095.0%25-7C3AED?style=for-the-badge)
![Data](https://img.shields.io/badge/Telemetry-100%25%20Synthetic-0284C7?style=for-the-badge)

**Observe** &rarr; **Filter Noise** &rarr; **Detect (3-Tick)** &rarr; **Investigate** &rarr; **Correlate Topology** &rarr; **Score (&le; 95%)** &rarr; **Diagnose**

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

### 2. Read-Only LangGraph Execution Pipeline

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
    N6 --> UI["Streamlit Portal<br/>Live KPIs • Graphs • Audit Trail • Export"]
```

---

## 📂 Repository Structure

```text
irctc-readonly-rca/
├── app.py                  # Streamlit portal, Altair telemetry charts & SVG dashboard
├── agent.py                # LangGraph 6-node read-only RCA engine & confidence scorer
├── simulator.py            # External synthetic telemetry generator & fault injector
├── data/
│   └── fault_mode.txt      # Decoupled scenario override control file
├── docs/
│   └── IRCTC_RCA_Agent_IITM_White_Theme.pptx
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
Open **`http://localhost:8501`** in your browser. In **Auto-Chaos** mode, the portal cycles through all 6 IRCTC fault scenarios automatically—or use the sidebar buttons to trigger any specific scenario on demand.
Open **`http://localhost:8501`** in your browser. In **Auto-Chaos** mode, the portal cycles through all 6 IRCTC fault scenarios automatically—or use the sidebar buttons to trigger any specific scenario on demand.
