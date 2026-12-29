"""
Level 02 Remediation Recommendation & Human Approval Package Engine.
STRICT INVARIANT: This module is 100% read-only and advisory.
It NEVER executes commands, writes to SQLite, or alters any service configuration.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal
from pydantic import BaseModel, Field

# 6-node synthetic microservice dependency graph (upstream -> downstream)
SERVICE_GRAPH: Dict[str, List[str]] = {
    "waf-edge": ["api-gateway"],
    "api-gateway": ["auth-service", "aadhaar-otp-gateway", "prs-booking-engine"],
    "auth-service": ["prs-booking-engine"],
    "aadhaar-otp-gateway": ["auth-service"],
    "prs-booking-engine": ["payment-upi-switch"],
    "payment-upi-switch": [],
}


class FixProposal(BaseModel):
    action_id: str
    title: str
    target_service: str
    change_type: Literal["scale", "circuit_breaker", "config", "rate_limit", "rollback", "none"]
    proposed_change: str = Field(..., description="Advisory diff/command preview ONLY — never executed")
    evidence_refs: List[str] = Field(default_factory=list)


class RiskAndImpact(BaseModel):
    severity: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    risk_level: Literal["LOW", "MEDIUM", "HIGH"]
    blast_radius_services: List[str]
    passenger_impact: str
    reversibility: str
    side_effects: List[str]


class ValidationPlan(BaseModel):
    read_only_checks: List[str]
    success_criteria: str
    observation_window: str


class RollbackPlan(BaseModel):
    preconditions: List[str]
    rollback_steps: List[str]
    abort_triggers: List[str]


class ApprovalPackage(BaseModel):
    package_id: str
    generated_at_utc: str
    fault_code: str
    root_cause_service: str
    confidence_pct: float
    gate_status: Literal[
        "PENDING_HUMAN_APPROVAL",
        "SUPPRESSED_MAINTENANCE",
        "NO_ACTION_HEALTHY",
    ]
    execution_blocked: bool = True
    changes_applied: bool = False
    proposal: FixProposal
    risk_and_impact: RiskAndImpact
    validation_plan: ValidationPlan
    rollback_plan: RollbackPlan


def compute_blast_radius(root_service: str) -> List[str]:
    """Walk the 6-node DAG downstream from root_service to list affected services."""
    if root_service not in SERVICE_GRAPH:
        return [root_service] if root_service else []
    visited: List[str] = []
    queue: List[str] = list(SERVICE_GRAPH.get(root_service, []))
    while queue:
        node = queue.pop(0)
        if node not in visited:
            visited.append(node)
            for nxt in SERVICE_GRAPH.get(node, []):
                if nxt not in visited:
                    queue.append(nxt)
    return visited


PLAYBOOKS: Dict[str, Dict[str, Any]] = {
    "TATKAL_AUTH_SATURATION": {
        "title": "Scale auth-service replicas & enforce Tatkal session queue cap",
        "target_service": "auth-service",
        "change_type": "scale",
        "proposed_change": (
            "# PREVIEW ONLY (NOT EXECUTED)\n"
            "kubectl scale deployment/auth-service --replicas=12 -n irctc-sim\n"
            "env.SESSION_QUEUE_MAX=4000\n"
            "env.SESSION_TTL_SEC=180"
        ),
        "severity": "HIGH",
        "risk_level": "LOW",
        "passenger_impact": "Temporary login queuing during 10 AM IST Tatkal burst; zero payment loss expected.",
        "reversibility": "High (instant scale-down / config revert)",
        "side_effects": ["Brief pod warm-up latency (~15s)", "Slightly higher cluster memory footprint"],
        "read_only_checks": [
            "Verify auth-service CPU < 75% via metrics endpoint",
            "Verify api-gateway 5xx < 1.5% across 5 consecutive ticks",
            "Confirm login P95 latency < 1,200 ms",
        ],
        "success_criteria": "3–5 consecutive healthy ticks with zero auth session timeouts.",
        "observation_window": "5 ticks (approx. 15 seconds in simulator)",
        "preconditions": ["Verify cluster has spare CPU/memory headroom", "Confirm active Tatkal window"],
        "rollback_steps": [
            "kubectl scale deployment/auth-service --replicas=6 -n irctc-sim",
            "Restore SESSION_QUEUE_MAX and SESSION_TTL_SEC to previous baseline values",
        ],
        "abort_triggers": ["HTTP 5xx rises above 6% for 2 consecutive ticks", "Pod OOMKill events detected"],
    },
    "UPI_PG_TIMEOUT": {
        "title": "Trip UPI primary circuit breaker & shift weight to fallback payment switch",
        "target_service": "payment-upi-switch",
        "change_type": "circuit_breaker",
        "proposed_change": (
            "# PREVIEW ONLY (NOT EXECUTED)\n"
            "payment_router.primary_upi_weight = 0.20\n"
            "payment_router.fallback_pg_weight = 0.80\n"
            "circuit_breaker.timeout_ms = 2500"
        ),
        "severity": "CRITICAL",
        "risk_level": "MEDIUM",
        "passenger_impact": "Reduces failed UPI checkouts; slight increase in redirect time on fallback gateway.",
        "reversibility": "High (traffic weight shift reversible in seconds)",
        "side_effects": ["Higher load on fallback PG", "In-flight UPI intents may require polling"],
        "read_only_checks": [
            "Confirm payment_success_pct >= 96% on payment-upi-switch",
            "Check PG_TIMEOUT trace spans drop to < 1% of total checkout spans",
            "Verify booking completion rate recovers on prs-booking-engine",
        ],
        "success_criteria": "payment_success_pct >= 96% and P95 < 1,800 ms for 5 consecutive ticks.",
        "observation_window": "5 ticks",
        "preconditions": ["Confirm fallback payment switch is healthy and within rate limits"],
        "rollback_steps": [
            "Restore primary_upi_weight = 1.00 and fallback_pg_weight = 0.00",
            "Disable forced circuit breaker override",
        ],
        "abort_triggers": ["Fallback PG error rate exceeds 4%", "Duplicate payment debit alerts increase"],
    },
    "AADHAAR_OTP_DELAY": {
        "title": "Enable OTP retry backoff & async queue buffering on aadhaar-otp-gateway",
        "target_service": "aadhaar-otp-gateway",
        "change_type": "config",
        "proposed_change": (
            "# PREVIEW ONLY (NOT EXECUTED)\n"
            "otp_gateway.retry_backoff_ms = 2000\n"
            "otp_gateway.max_retries = 2\n"
            "otp_gateway.async_queue_enabled = true"
        ),
        "severity": "HIGH",
        "risk_level": "LOW",
        "passenger_impact": "Smooths KYC verification retries and prevents retry storms on auth-service.",
        "reversibility": "High (config flag toggle)",
        "side_effects": ["OTP delivery wait notice shown slightly earlier to users"],
        "read_only_checks": [
            "Confirm otp_delivery_ms drops below 5,000 ms",
            "Verify auth-service retry rate returns to baseline",
        ],
        "success_criteria": "OTP P95 < 5,000 ms and downstream booking drop clears for 5 ticks.",
        "observation_window": "5 ticks",
        "preconditions": ["Confirm upstream OTP provider status page indicates intermittent delay"],
        "rollback_steps": ["Set async_queue_enabled = false and restore default retry_backoff_ms"],
        "abort_triggers": ["Queue depth exceeds 80% capacity", "OTP failure rate exceeds 10%"],
    },
    "BOT_SCRAPER_SURGE": {
        "title": "Tighten WAF rate-limit rules on web edge (preserve Mobile App traffic)",
        "target_service": "waf-edge",
        "change_type": "rate_limit",
        "proposed_change": (
            "# PREVIEW ONLY (NOT EXECUTED)\n"
            "waf.rule['web_bot_limiter'].rpm_per_ip = 30\n"
            "waf.rule['web_bot_limiter'].challenge = 'captcha'\n"
            "waf.channel_exempt = ['mobile_app']"
        ),
        "severity": "HIGH",
        "risk_level": "MEDIUM",
        "passenger_impact": "Blocks automated scrapers on web; legitimate web users may see a CAPTCHA.",
        "reversibility": "High (instant WAF rule rollback)",
        "side_effects": ["Risk of false-positive CAPTCHAs behind shared NAT/office IPs"],
        "read_only_checks": [
            "Confirm Web vs. Mobile App 5xx channel gap narrows below 1.5%",
            "Verify api-gateway RPS stabilizes without blocking mobile app traffic",
        ],
        "success_criteria": "waf_block_rate stabilizes below 10% and API 5xx < 1.5%.",
        "observation_window": "5 ticks",
        "preconditions": ["Verify Mobile App 5xx rate remains healthy (< 1.5%)"],
        "rollback_steps": ["Disable web_bot_limiter rule override and restore previous RPM threshold"],
        "abort_triggers": ["Legitimate web login success drops > 15%", "Mobile App 5xx spikes above 2%"],
    },
    "DB_POOL_EXHAUSTION": {
        "title": "Rollback recent prs-booking-engine deploy & cap DB connections per worker",
        "target_service": "prs-booking-engine",
        "change_type": "rollback",
        "proposed_change": (
            "# PREVIEW ONLY (NOT EXECUTED)\n"
            "kubectl rollout undo deployment/prs-booking-engine -n irctc-sim\n"
            "db_pool.max_connections_per_pod = 25\n"
            "db_pool.idle_timeout_sec = 30"
        ),
        "severity": "CRITICAL",
        "risk_level": "HIGH",
        "passenger_impact": "Stops connection leak causing booking timeouts; brief rolling restart (~20s).",
        "reversibility": "Medium (requires re-deploying patched build after rollback)",
        "side_effects": ["Temporary drop in active idle connections during pod cycling"],
        "read_only_checks": [
            "Confirm db_conn_pool_pct drops below 70% on prs-booking-engine",
            "Verify zero lock-wait timeout errors in fresh error logs",
        ],
        "success_criteria": "db_conn_pool_pct < 70% and booking P95 < 1,500 ms for 5 ticks.",
        "observation_window": "5 ticks",
        "preconditions": ["Confirm last-known-good image tag is available", "Snapshot current deploy metadata"],
        "rollback_steps": [
            "Re-apply previous deployment revision if rollback introduces schema mismatch",
            "Verify read-only DB health before re-opening full traffic",
        ],
        "abort_triggers": ["CrashLoopBackOff on any restarted pod", "Booking 5xx > 8% for 2 ticks"],
    },
}


def build_approval_package(
    fault_code: str,
    root_cause_service: str,
    confidence_pct: float,
    evidence_refs: List[str] | None = None,
) -> ApprovalPackage:
    """
    Build a deterministic, read-only Level 02 ApprovalPackage from Level 01 RCA output.
    Always sets execution_blocked=True and changes_applied=False.
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    refs = evidence_refs or []

    if fault_code == "NIGHTLY_MAINTENANCE_DECOY":
        return ApprovalPackage(
            package_id=f"PKG-MAINT-{int(datetime.now().timestamp())}",
            generated_at_utc=now_iso,
            fault_code=fault_code,
            root_cause_service=root_cause_service or "prs-booking-engine",
            confidence_pct=confidence_pct,
            gate_status="SUPPRESSED_MAINTENANCE",
            execution_blocked=True,
            changes_applied=False,
            proposal=FixProposal(
                action_id="ACT-SUPPRESS",
                title="No action required — scheduled nightly maintenance window",
                target_service=root_cause_service or "prs-booking-engine",
                change_type="none",
                proposed_change="# NO CHANGE PROPOSED (Expected 11:45 PM - 12:20 AM IST window)",
                evidence_refs=refs,
            ),
            risk_and_impact=RiskAndImpact(
                severity="LOW",
                risk_level="LOW",
                blast_radius_services=[],
                passenger_impact="Planned maintenance banner active; no unexpected outage.",
                reversibility="N/A",
                side_effects=["None"],
            ),
            validation_plan=ValidationPlan(
                read_only_checks=["Confirm metrics return to baseline after 12:20 AM IST"],
                success_criteria="Normal off-peak telemetry post-window.",
                observation_window="End of maintenance window",
            ),
            rollback_plan=RollbackPlan(
                preconditions=["N/A"],
                rollback_steps=["No rollback required — no changes proposed."],
                abort_triggers=["Escalate only if degradation persists past 12:20 AM IST."],
            ),
        )

    pb = PLAYBOOKS.get(fault_code)
    if not pb:
        return ApprovalPackage(
            package_id=f"PKG-HEALTHY-{int(datetime.now().timestamp())}",
            generated_at_utc=now_iso,
            fault_code=fault_code or "HEALTHY",
            root_cause_service=root_cause_service or "none",
            confidence_pct=confidence_pct,
            gate_status="NO_ACTION_HEALTHY",
            execution_blocked=True,
            changes_applied=False,
            proposal=FixProposal(
                action_id="ACT-NONE",
                title="System nominal — no remediation required",
                target_service="none",
                change_type="none",
                proposed_change="# NO CHANGE PROPOSED",
                evidence_refs=refs,
            ),
            risk_and_impact=RiskAndImpact(
                severity="LOW",
                risk_level="LOW",
                blast_radius_services=[],
                passenger_impact="None",
                reversibility="N/A",
                side_effects=["None"],
            ),
            validation_plan=ValidationPlan(
                read_only_checks=["Continue read-only monitoring"],
                success_criteria="All KPIs within baseline",
                observation_window="Continuous",
            ),
            rollback_plan=RollbackPlan(
                preconditions=["N/A"],
                rollback_steps=["No rollback required."],
                abort_triggers=["None"],
            ),
        )

    target = pb["target_service"]
    return ApprovalPackage(
        package_id=f"PKG-{fault_code[:6]}-{int(datetime.now().timestamp())}",
        generated_at_utc=now_iso,
        fault_code=fault_code,
        root_cause_service=root_cause_service or target,
        confidence_pct=confidence_pct,
        gate_status="PENDING_HUMAN_APPROVAL",
        execution_blocked=True,
        changes_applied=False,
        proposal=FixProposal(
            action_id=f"ACT-{fault_code[:6]}",
            title=pb["title"],
            target_service=target,
            change_type=pb["change_type"],
            proposed_change=pb["proposed_change"],
            evidence_refs=refs,
        ),
        risk_and_impact=RiskAndImpact(
            severity=pb["severity"],
            risk_level=pb["risk_level"],
            blast_radius_services=compute_blast_radius(target),
            passenger_impact=pb["passenger_impact"],
            reversibility=pb["reversibility"],
            side_effects=pb["side_effects"],
        ),
        validation_plan=ValidationPlan(
            read_only_checks=pb["read_only_checks"],
            success_criteria=pb["success_criteria"],
            observation_window=pb["observation_window"],
        ),
        rollback_plan=RollbackPlan(
            preconditions=pb["preconditions"],
            rollback_steps=pb["rollback_steps"],
            abort_triggers=pb["abort_triggers"],
        ),
    )