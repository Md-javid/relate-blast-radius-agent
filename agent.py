"""Cypher-backed graph tools and dual-mode agent for Relate single-file engineering memory."""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Iterator

from dotenv import load_dotenv
import relate

from seed import DEFAULT_DB_PATH, validate_single_file_path

WRITE_CYPHER_PATTERN = re.compile(
    r"\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|ALTER|LOAD\s+CSV)\b",
    re.IGNORECASE,
)

SYSTEM_PROMPT = """You are the Engineering Blast-Radius & Decision Memory Agent.
You answer architecture, incident, ownership, what-if, and pre-deploy risk questions by querying
an embedded Relate (openCypher) property graph persisted in single-file mode.

Rules:
1. Ground every answer in the graph tools. Never invent services, owners, incidents, or ADRs.
2. Distinguish hard cascades (synchronous failure propagation) from soft dependencies, report risk
   scores, and call out bus-factor alerts when one engineer owns multiple services in a blast radius.
3. For architecture decoupling checks, run simulate_decoupling so the counterfactual uses an ACID
   Relate transaction and rollback.
4. For ADR history, surface superseded decisions alongside active ones via trace_decision_lineage.
5. Keep answers concise, concrete, and directly usable during an outage or PR review.
"""


@dataclass
class AgentResponse:
    """Structured response returned by EngineeringMemoryAgent.ask()."""

    answer: str
    mode: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    raw_results: dict[str, Any] = field(default_factory=dict)
    fallback_note: str | None = None


@contextmanager
def _open_store(
    db_path: Path = DEFAULT_DB_PATH,
    conn: relate.Connection | None = None,
) -> Iterator[relate.Connection]:
    """Yield an active Relate connection, opening and closing safely when not provided."""
    if conn is not None:
        yield conn
        return

    validated = validate_single_file_path(Path(db_path)).resolve()
    if not validated.exists():
        raise FileNotFoundError(
            f"Relate single-file store not found at {validated}. Run 'python seed.py' first."
        )
    if validated.is_dir():
        raise IsADirectoryError(
            f"Expected single-file store (.rl), found directory at {validated}."
        )

    connection = relate.connect(str(validated))
    try:
        yield connection
    finally:
        connection.close()


def _run_timed(
    conn: relate.Connection,
    cypher: str,
    params: dict[str, Any] | None = None,
) -> tuple[list[Any], float]:
    """Execute Cypher, return fetched rows and Relate engine elapsed_ms."""
    cur = conn.execute(cypher, params or {})
    rows = cur.fetchall()
    summary = cur.consume()
    elapsed = float(getattr(summary, "elapsed_ms", 0.0) or 0.0)
    return rows, elapsed


def _resolve_service_name(conn: relate.Connection, service_name: str) -> tuple[str | None, list[str]]:
    """Resolve a service name case-insensitively and return all known service names."""
    all_rows = conn.execute(
        "MATCH (s:Service) RETURN s.name AS name ORDER BY s.name"
    ).fetchall()
    all_names = [row["name"] for row in all_rows]
    needle = service_name.strip().lower()

    for name in all_names:
        if name.lower() == needle:
            return name, all_names

    matches = [name for name in all_names if needle and needle in name.lower()]
    if len(matches) == 1:
        return matches[0], all_names

    return None, all_names


def _clean_owner_list(raw_owners: list[dict[str, Any] | None]) -> list[dict[str, Any]]:
    """Remove null entries produced by OPTIONAL MATCH collect(CASE ...)."""
    seen: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for owner in raw_owners or []:
        if not owner or not owner.get("name"):
            continue
        if owner["name"] not in seen:
            seen.add(owner["name"])
            cleaned.append(owner)
    return cleaned


def _risk_level_from_score(score: int) -> str:
    if score >= 80:
        return "CRITICAL"
    if score >= 55:
        return "HIGH"
    if score >= 30:
        return "MEDIUM"
    return "LOW"


def get_blast_radius(
    service_name: str,
    db_path: Path = DEFAULT_DB_PATH,
    conn: relate.Connection | None = None,
) -> dict[str, Any]:
    """Perform multi-hop upstream/downstream traversal with hard/soft cascade scoring and bus-factor detection."""
    with _open_store(db_path=db_path, conn=conn) as active_conn:
        resolved_name, available = _resolve_service_name(active_conn, service_name)
        if not resolved_name:
            return {
                "found": False,
                "query_service": service_name,
                "error": f"Service '{service_name}' not found.",
                "available_services": available,
            }

        total_ms = 0.0

        target_rows, ms = _run_timed(
            active_conn,
            """
            MATCH (s:Service {name: $name})
            OPTIONAL MATCH (e:Engineer)-[ow:OWNS]->(s)
            RETURN s.name AS name, s.tier AS tier, s.language AS language,
                   s.status AS status, s.sla AS sla, s.open_risk AS open_risk,
                   s.description AS description,
                   collect(CASE WHEN e IS NOT NULL THEN {
                       name: e.name, role: e.role, team: e.team,
                       on_call: e.on_call, slack: e.slack,
                       responsibility: ow.responsibility
                   } END) AS owners
            """,
            {"name": resolved_name},
        )
        total_ms += ms
        target_row = target_rows[0]

        upstream_rows, ms = _run_timed(
            active_conn,
            """
            MATCH p = (up:Service)-[:DEPENDS_ON*1..6]->(target:Service {name: $name})
            WITH up, length(p) AS hop_len, [n IN nodes(p) | n.name] AS chain
            ORDER BY hop_len ASC
            WITH up, min(hop_len) AS min_hops, collect(chain)[0] AS shortest_chain
            OPTIONAL MATCH (e:Engineer)-[:OWNS]->(up)
            WITH up, min_hops, shortest_chain,
                 collect(CASE WHEN e IS NOT NULL THEN {
                     name: e.name, role: e.role, team: e.team,
                     on_call: e.on_call, slack: e.slack
                 } END) AS owners
            RETURN up.name AS service, up.tier AS tier, up.status AS status,
                   up.sla AS sla, up.open_risk AS open_risk,
                   min_hops AS hops, shortest_chain AS path, owners
            ORDER BY hops ASC, service ASC
            """,
            {"name": resolved_name},
        )
        total_ms += ms

        hard_rows, ms = _run_timed(
            active_conn,
            """
            MATCH p = (up:Service)-[:DEPENDS_ON*1..6]->(target:Service {name: $name})
            WHERE ALL(r IN relationships(p) WHERE r.criticality = 'hard')
            RETURN DISTINCT up.name AS service
            """,
            {"name": resolved_name},
        )
        total_ms += ms
        hard_caller_names = {r["service"] for r in hard_rows}

        downstream_rows, ms = _run_timed(
            active_conn,
            """
            MATCH p = (target:Service {name: $name})-[:DEPENDS_ON*1..6]->(down:Service)
            WITH down, length(p) AS hop_len, [n IN nodes(p) | n.name] AS chain
            ORDER BY hop_len ASC
            WITH down, min(hop_len) AS min_hops, collect(chain)[0] AS shortest_chain
            OPTIONAL MATCH (e:Engineer)-[:OWNS]->(down)
            WITH down, min_hops, shortest_chain,
                 collect(CASE WHEN e IS NOT NULL THEN {
                     name: e.name, role: e.role, team: e.team,
                     on_call: e.on_call, slack: e.slack
                 } END) AS owners
            RETURN down.name AS service, down.tier AS tier, down.status AS status,
                   down.sla AS sla, down.open_risk AS open_risk,
                   min_hops AS hops, shortest_chain AS path, owners
            ORDER BY hops ASC, service ASC
            """,
            {"name": resolved_name},
        )
        total_ms += ms

        direct_edges, ms = _run_timed(
            active_conn,
            """
            MATCH (a:Service)-[r:DEPENDS_ON]->(b:Service)
            WHERE a.name = $name OR b.name = $name
            RETURN a.name AS source, b.name AS target,
                   r.criticality AS criticality, r.protocol AS protocol
            ORDER BY source, target
            """,
            {"name": resolved_name},
        )
        total_ms += ms

        # Historical incidents affecting target or any hard-coupled upstream service
        scope_for_incidents = [resolved_name, *sorted(hard_caller_names)]
        incident_rows, ms = _run_timed(
            active_conn,
            """
            MATCH (inc:Incident)-[:AFFECTED]->(s:Service)
            WHERE s.name IN $services
            RETURN DISTINCT inc.id AS id, inc.severity AS severity
            """,
            {"services": scope_for_incidents},
        )
        total_ms += ms

    target_owners = _clean_owner_list(target_row["owners"])
    upstream: list[dict[str, Any]] = []
    downstream: list[dict[str, Any]] = []

    owners_map: dict[str, dict[str, Any]] = {}
    blast_owner_services: dict[str, list[str]] = {}

    for owner in target_owners:
        owners_map[owner["name"]] = {**owner, "services": [resolved_name]}
        blast_owner_services.setdefault(owner["name"], []).append(resolved_name)

    def _register_owners(
        svc_name: str,
        raw_owners: list[dict[str, Any] | None],
        in_blast: bool,
    ) -> list[dict[str, Any]]:
        cleaned = _clean_owner_list(raw_owners)
        for owner in cleaned:
            name = owner["name"]
            if name not in owners_map:
                owners_map[name] = {**owner, "services": [svc_name]}
            elif svc_name not in owners_map[name]["services"]:
                owners_map[name]["services"].append(svc_name)
            if in_blast and svc_name not in blast_owner_services.get(name, []):
                blast_owner_services.setdefault(name, []).append(svc_name)
        return cleaned

    for row in upstream_rows:
        svc_owners = _register_owners(row["service"], row["owners"], in_blast=True)
        cascade_mode = "hard" if row["service"] in hard_caller_names else "soft"
        upstream.append(
            {
                "service": row["service"],
                "tier": row["tier"],
                "status": row["status"],
                "sla": row["sla"],
                "open_risk": row["open_risk"],
                "hops": row["hops"],
                "path": row["path"],
                "cascade_mode": cascade_mode,
                "owners": svc_owners,
            }
        )

    for row in downstream_rows:
        svc_owners = _register_owners(row["service"], row["owners"], in_blast=False)
        downstream.append(
            {
                "service": row["service"],
                "tier": row["tier"],
                "status": row["status"],
                "sla": row["sla"],
                "open_risk": row["open_risk"],
                "hops": row["hops"],
                "path": row["path"],
                "owners": svc_owners,
            }
        )

    open_risks: list[dict[str, Any]] = []
    for svc_record in [
        {
            "service": target_row["name"],
            "scope": "target",
            "hops": 0,
            "tier": target_row["tier"],
            "status": target_row["status"],
            "open_risk": target_row["open_risk"],
        },
        *[
            {
                "service": item["service"],
                "scope": "upstream_caller",
                "hops": item["hops"],
                "tier": item["tier"],
                "status": item["status"],
                "open_risk": item["open_risk"],
            }
            for item in upstream
        ],
        *[
            {
                "service": item["service"],
                "scope": "downstream_dependency",
                "hops": item["hops"],
                "tier": item["tier"],
                "status": item["status"],
                "open_risk": item["open_risk"],
            }
            for item in downstream
        ],
    ]:
        risk = (svc_record["open_risk"] or "").strip()
        if risk and risk.lower() != "none":
            open_risks.append(svc_record)

    # Deterministic 0-100 risk score
    tier_weights = {"Tier-0": 20, "Tier-1": 12, "Tier-2": 6}
    caller_hard_weights = {"Tier-0": 14, "Tier-1": 9, "Tier-2": 5}
    base_pts = tier_weights.get(target_row["tier"], 8)
    status_pts = 10 if target_row["status"] != "healthy" else 0
    hard_pts = sum(
        caller_hard_weights.get(item["tier"], 6)
        for item in upstream
        if item["cascade_mode"] == "hard"
    )
    soft_pts = sum(4 for item in upstream if item["cascade_mode"] == "soft")
    sev1_count = sum(1 for r in incident_rows if r["severity"] == "SEV-1")
    sev2_count = sum(1 for r in incident_rows if r["severity"] == "SEV-2")
    incident_pts = min(20, sev1_count * 8 + sev2_count * 4)
    blast_open_risk_pts = min(
        15,
        sum(3 for r in open_risks if r["scope"] in {"target", "upstream_caller"}),
    )

    risk_score = min(
        100,
        base_pts + status_pts + hard_pts + soft_pts + incident_pts + blast_open_risk_pts,
    )
    risk_level = _risk_level_from_score(risk_score)

    bus_factor_alerts = [
        {
            "engineer": eng_name,
            "owned_in_blast_radius": svcs,
            "count": len(svcs),
            "slack": owners_map[eng_name]["slack"],
        }
        for eng_name, svcs in sorted(blast_owner_services.items())
        if len(svcs) >= 2
    ]

    tier0_upstream = [item["service"] for item in upstream if item["tier"] == "Tier-0"]
    hard_upstream = [item["service"] for item in upstream if item["cascade_mode"] == "hard"]
    soft_upstream = [item["service"] for item in upstream if item["cascade_mode"] == "soft"]

    return {
        "found": True,
        "target": {
            "name": target_row["name"],
            "tier": target_row["tier"],
            "language": target_row["language"],
            "status": target_row["status"],
            "sla": target_row["sla"],
            "open_risk": target_row["open_risk"],
            "description": target_row["description"],
            "owners": target_owners,
        },
        "upstream_impacted": upstream,
        "downstream_dependencies": downstream,
        "direct_edges": [dict(r) for r in direct_edges],
        "owners_to_notify": list(owners_map.values()),
        "bus_factor_alerts": bus_factor_alerts,
        "open_risks": open_risks,
        "risk_score": risk_score,
        "risk_level": risk_level,
        "risk_breakdown": {
            "target_tier": base_pts,
            "target_health": status_pts,
            "hard_upstream_cascades": hard_pts,
            "soft_upstream_callers": soft_pts,
            "incident_history": incident_pts,
            "open_risks_in_path": blast_open_risk_pts,
        },
        "telemetry": {"query_ms": round(total_ms, 2)},
        "summary": {
            "upstream_count": len(upstream),
            "hard_upstream_count": len(hard_upstream),
            "soft_upstream_count": len(soft_upstream),
            "hard_upstream_services": hard_upstream,
            "soft_upstream_services": soft_upstream,
            "downstream_count": len(downstream),
            "total_affected_including_target": 1 + len(upstream),
            "tier0_upstream_exposed": tier0_upstream,
            "open_risk_count": len(open_risks),
            "risk_score": risk_score,
            "risk_level": risk_level,
        },
    }


def investigate_service_history(
    service_name: str,
    db_path: Path = DEFAULT_DB_PATH,
    conn: relate.Connection | None = None,
) -> dict[str, Any]:
    """Retrieve incident and decision history across a service and its dependency closure."""
    with _open_store(db_path=db_path, conn=conn) as active_conn:
        resolved_name, available = _resolve_service_name(active_conn, service_name)
        if not resolved_name:
            return {
                "found": False,
                "query_service": service_name,
                "error": f"Service '{service_name}' not found.",
                "available_services": available,
            }

        total_ms = 0.0
        dep_rows, ms = _run_timed(
            active_conn,
            """
            MATCH p = (target:Service {name: $name})-[:DEPENDS_ON*0..6]->(svc:Service)
            WITH svc, min(length(p)) AS dep_hops
            RETURN svc.name AS service, dep_hops AS hops
            ORDER BY hops ASC, service ASC
            """,
            {"name": resolved_name},
        )
        total_ms += ms

        incident_rows, ms = _run_timed(
            active_conn,
            """
            MATCH p = (target:Service {name: $name})-[:DEPENDS_ON*0..6]->(svc:Service)
            WITH svc, min(length(p)) AS dep_hops
            MATCH (inc:Incident)-[aff:AFFECTED]->(svc)
            OPTIONAL MATCH (dec:Decision)-[:RESOLVED]->(inc)
            OPTIONAL MATCH (auth:Engineer)-[:AUTHORED]->(dec)
            RETURN inc.id AS incident_id, inc.title AS title, inc.severity AS severity,
                   inc.date AS date, inc.root_cause AS root_cause,
                   inc.mttr_minutes AS mttr_minutes, inc.status AS status,
                   svc.name AS affected_service, aff.impact_level AS impact_level,
                   dep_hops AS dependency_hops,
                   dec.id AS decision_id, dec.title AS decision_title,
                   dec.rationale AS decision_rationale, dec.status AS decision_status,
                   dec.created_at AS decision_date,
                   auth.name AS authored_by, auth.team AS author_team
            ORDER BY inc.date DESC, dep_hops ASC, affected_service ASC
            """,
            {"name": resolved_name},
        )
        total_ms += ms

        decision_rows, ms = _run_timed(
            active_conn,
            """
            MATCH p = (target:Service {name: $name})-[:DEPENDS_ON*0..6]->(svc:Service)
            WITH svc, min(length(p)) AS dep_hops
            MATCH (dec:Decision)-[:IMPACTS]->(svc)
            OPTIONAL MATCH (auth:Engineer)-[:AUTHORED]->(dec)
            OPTIONAL MATCH (dec)-[:RESOLVED]->(inc:Incident)
            OPTIONAL MATCH (dec)-[:SUPERSEDES]->(older:Decision)
            OPTIONAL MATCH (newer:Decision)-[:SUPERSEDES]->(dec)
            RETURN dec.id AS decision_id, dec.title AS title, dec.rationale AS rationale,
                   dec.status AS status, dec.created_at AS created_at,
                   dec.superseded_at AS superseded_at,
                   svc.name AS impacted_service, dep_hops AS dependency_hops,
                   auth.name AS authored_by, auth.role AS author_role,
                   inc.id AS resolved_incident_id,
                   older.id AS supersedes_id,
                   newer.id AS superseded_by_id
            ORDER BY dec.created_at DESC, dec.id DESC, dep_hops ASC
            """,
            {"name": resolved_name},
        )
        total_ms += ms

    return {
        "found": True,
        "target_service": resolved_name,
        "inspected_scope": [dict(r) for r in dep_rows],
        "incidents": [dict(r) for r in incident_rows],
        "decisions": [dict(r) for r in decision_rows],
        "telemetry": {"query_ms": round(total_ms, 2)},
        "summary": {
            "scope_service_count": len(dep_rows),
            "incident_records": len(incident_rows),
            "unique_incidents": len({r["incident_id"] for r in incident_rows}),
            "decision_records": len(decision_rows),
            "unique_decisions": len({r["decision_id"] for r in decision_rows}),
        },
    }


def find_single_points_of_failure(
    db_path: Path = DEFAULT_DB_PATH,
    conn: relate.Connection | None = None,
) -> dict[str, Any]:
    """Rank every Service in the graph by blast-radius risk score and hard-cascade exposure."""
    with _open_store(db_path=db_path, conn=conn) as active_conn:
        svc_rows, total_ms = _run_timed(
            active_conn,
            """
            MATCH (s:Service)
            OPTIONAL MATCH (inc:Incident)-[:AFFECTED]->(s)
            RETURN s.name AS name, count(DISTINCT inc) AS direct_incidents
            ORDER BY s.name
            """,
        )

        ranked: list[dict[str, Any]] = []
        for row in svc_rows:
            blast = get_blast_radius(row["name"], db_path=db_path, conn=active_conn)
            total_ms += blast["telemetry"]["query_ms"]
            ranked.append(
                {
                    "service": row["name"],
                    "tier": blast["target"]["tier"],
                    "status": blast["target"]["status"],
                    "risk_score": blast["risk_score"],
                    "risk_level": blast["risk_level"],
                    "hard_upstream_count": blast["summary"]["hard_upstream_count"],
                    "soft_upstream_count": blast["summary"]["soft_upstream_count"],
                    "total_upstream_count": blast["summary"]["upstream_count"],
                    "downstream_count": blast["summary"]["downstream_count"],
                    "tier0_exposed": blast["summary"]["tier0_upstream_exposed"],
                    "direct_incidents": row["direct_incidents"],
                    "owners": [o["name"] for o in blast["target"]["owners"]],
                    "bus_factor_alerts": blast["bus_factor_alerts"],
                    "open_risk": blast["target"]["open_risk"],
                }
            )

    ranked.sort(
        key=lambda item: (
            item["risk_score"],
            item["hard_upstream_count"],
            item["total_upstream_count"],
        ),
        reverse=True,
    )
    return {
        "service_count": len(ranked),
        "ranked_services": ranked,
        "top_spof": ranked[0] if ranked else None,
        "telemetry": {"query_ms": round(total_ms, 2)},
    }


def simulate_decoupling(
    source_service: str,
    target_service: str,
    action: str = "remove",
    db_path: Path = DEFAULT_DB_PATH,
    conn: relate.Connection | None = None,
) -> dict[str, Any]:
    """Run an ACID transactional What-If simulation in Relate and always roll it back.

    Evaluates how removing or softening `(source_service)-[:DEPENDS_ON]->(target_service)`
    changes target blast radius and risk score, then rolls back so the persisted `.rl`
    store remains untouched.
    """
    clean_action = action.strip().lower()
    if clean_action not in {"remove", "soften"}:
        return {
            "success": False,
            "error": f"Invalid action '{action}'. Expected 'remove' or 'soften'.",
        }

    with _open_store(db_path=db_path, conn=conn) as active_conn:
        src_name, available = _resolve_service_name(active_conn, source_service)
        if not src_name:
            return {
                "success": False,
                "error": f"Source service '{source_service}' not found.",
                "available_services": available,
            }

        dst_name, _ = _resolve_service_name(active_conn, target_service)
        if not dst_name:
            return {
                "success": False,
                "error": f"Target service '{target_service}' not found.",
                "available_services": available,
            }

        edge_rows = active_conn.execute(
            """
            MATCH (a:Service {name: $src})-[r:DEPENDS_ON]->(b:Service {name: $dst})
            RETURN r.criticality AS criticality, r.protocol AS protocol
            """,
            {"src": src_name, "dst": dst_name},
        ).fetchall()

        if not edge_rows:
            return {
                "success": False,
                "error": f"No direct dependency edge ({src_name})-[:DEPENDS_ON]->({dst_name}) exists.",
            }

        original_edge = dict(edge_rows[0])
        edge_count_before = active_conn.execute(
            "MATCH ()-[r:DEPENDS_ON]->() RETURN count(r) AS cnt"
        ).single()["cnt"]
        before = get_blast_radius(dst_name, db_path=db_path, conn=active_conn)

        prev_autocommit = active_conn.autocommit
        active_conn.autocommit = False
        try:
            if clean_action == "remove":
                active_conn.execute(
                    """
                    MATCH (a:Service {name: $src})-[r:DEPENDS_ON]->(b:Service {name: $dst})
                    DELETE r
                    """,
                    {"src": src_name, "dst": dst_name},
                )
            else:
                active_conn.execute(
                    """
                    MATCH (a:Service {name: $src})-[r:DEPENDS_ON]->(b:Service {name: $dst})
                    SET r.criticality = 'soft',
                        r.protocol = 'AsyncOutbox'
                    """,
                    {"src": src_name, "dst": dst_name},
                )

            after = get_blast_radius(dst_name, db_path=db_path, conn=active_conn)
        finally:
            active_conn.rollback()
            active_conn.autocommit = prev_autocommit

        # Confirm rollback restored the exact pre-simulation edge state
        restored_edge = active_conn.execute(
            """
            MATCH (a:Service {name: $src})-[r:DEPENDS_ON]->(b:Service {name: $dst})
            RETURN r.criticality AS criticality, r.protocol AS protocol
            """,
            {"src": src_name, "dst": dst_name},
        ).fetchall()
        edge_count_after = active_conn.execute(
            "MATCH ()-[r:DEPENDS_ON]->() RETURN count(r) AS cnt"
        ).single()["cnt"]

    before_up = {u["service"] for u in before["upstream_impacted"]}
    after_up = {u["service"] for u in after["upstream_impacted"]}
    before_hard = set(before["summary"]["hard_upstream_services"])
    after_hard = set(after["summary"]["hard_upstream_services"])
    before_tier0 = set(before["summary"]["tier0_upstream_exposed"])
    after_tier0 = set(after["summary"]["tier0_upstream_exposed"])

    upstream_spared = sorted(before_up - after_up)
    hard_cascade_spared = sorted(before_hard - after_hard)
    tier0_spared = sorted(before_tier0 - after_tier0)

    verify_edge_intact = (
        len(restored_edge) == 1
        and restored_edge[0]["criticality"] == original_edge["criticality"]
        and edge_count_before == edge_count_after
    )

    return {
        "success": True,
        "source_service": src_name,
        "target_service": dst_name,
        "action": clean_action,
        "original_edge": original_edge,
        "risk_score_before": before["risk_score"],
        "risk_level_before": before["risk_level"],
        "risk_score_after": after["risk_score"],
        "risk_level_after": after["risk_level"],
        "risk_delta": after["risk_score"] - before["risk_score"],
        "upstream_count_before": before["summary"]["upstream_count"],
        "upstream_count_after": after["summary"]["upstream_count"],
        "hard_upstream_before": before["summary"]["hard_upstream_count"],
        "hard_upstream_after": after["summary"]["hard_upstream_count"],
        "upstream_spared": upstream_spared,
        "hard_cascade_spared": hard_cascade_spared,
        "tier0_spared": tier0_spared,
        "rolled_back": True,
        "store_mutated": not verify_edge_intact,
        "verify_edge_intact": verify_edge_intact,
        "telemetry": {
            "query_ms": round(
                before["telemetry"]["query_ms"] + after["telemetry"]["query_ms"], 2
            )
        },
    }


def assess_change_risk(
    service_names: str | list[str],
    db_path: Path = DEFAULT_DB_PATH,
    conn: relate.Connection | None = None,
) -> dict[str, Any]:
    """Compute a pre-deploy PR risk gate verdict, escalation waves, and ADR guardrails."""
    raw_names = (
        [part.strip() for part in service_names.split(",") if part.strip()]
        if isinstance(service_names, str)
        else [str(s).strip() for s in service_names if str(s).strip()]
    )
    if not raw_names:
        return {"found": False, "error": "Provide at least one changed service name."}

    with _open_store(db_path=db_path, conn=conn) as active_conn:
        resolved_targets: list[str] = []
        available: list[str] = []
        for raw in raw_names:
            name, available = _resolve_service_name(active_conn, raw)
            if not name:
                return {
                    "found": False,
                    "error": f"Service '{raw}' not found.",
                    "available_services": available,
                }
            if name not in resolved_targets:
                resolved_targets.append(name)

        blasts: list[dict[str, Any]] = []
        histories: list[dict[str, Any]] = []
        for target in resolved_targets:
            blasts.append(get_blast_radius(target, db_path=db_path, conn=active_conn))
            histories.append(investigate_service_history(target, db_path=db_path, conn=active_conn))

    peak_score = max(b["risk_score"] for b in blasts)
    peak_level = _risk_level_from_score(peak_score)
    has_degraded_hard_fanout = any(
        b["target"]["status"] != "healthy" and len(b["summary"]["tier0_upstream_exposed"]) >= 1
        for b in blasts
    )

    if peak_score >= 70 or (peak_score >= 60 and has_degraded_hard_fanout):
        verdict = "BLOCK"
    elif peak_score >= 40:
        verdict = "CAUTION"
    else:
        verdict = "PASS"

    # Build escalation waves: Wave 0 (changed owners), Wave 1 (1-hop), Wave 2 (2+ hop)
    wave_0: dict[str, dict[str, Any]] = {}
    wave_1: dict[str, dict[str, Any]] = {}
    wave_2: dict[str, dict[str, Any]] = {}

    def _add_wave(bucket: dict[str, dict[str, Any]], owner: dict[str, Any], svc: str) -> None:
        key = owner["name"]
        if key not in bucket:
            bucket[key] = {
                "name": owner["name"],
                "slack": owner["slack"],
                "team": owner["team"],
                "on_call": owner["on_call"],
                "services": [svc],
            }
        elif svc not in bucket[key]["services"]:
            bucket[key]["services"].append(svc)

    impacted_union: set[str] = set()
    hard_union: set[str] = set()
    for b in blasts:
        t_name = b["target"]["name"]
        impacted_union.add(t_name)
        for owner in b["target"]["owners"]:
            _add_wave(wave_0, owner, t_name)
        for up in b["upstream_impacted"]:
            impacted_union.add(up["service"])
            if up["cascade_mode"] == "hard":
                hard_union.add(up["service"])
            dest_wave = wave_1 if up["hops"] == 1 else wave_2
            for owner in up["owners"]:
                _add_wave(dest_wave, owner, up["service"])

    # Active ADR guardrails (accepted decisions impacting targets or direct dependencies)
    guardrails_map: dict[str, dict[str, Any]] = {}
    incident_warnings_map: dict[str, dict[str, Any]] = {}
    for h in histories:
        for dec in h["decisions"]:
            if dec["status"] == "accepted" and dec["dependency_hops"] <= 1:
                gid = dec["decision_id"]
                if gid not in guardrails_map:
                    guardrails_map[gid] = {
                        "id": gid,
                        "title": dec["title"],
                        "rationale": dec["rationale"],
                        "services": [dec["impacted_service"]],
                        "author": dec.get("authored_by"),
                    }
                elif dec["impacted_service"] not in guardrails_map[gid]["services"]:
                    guardrails_map[gid]["services"].append(dec["impacted_service"])
        for inc in h["incidents"]:
            iid = inc["incident_id"]
            if iid not in incident_warnings_map:
                incident_warnings_map[iid] = {
                    "id": iid,
                    "severity": inc["severity"],
                    "date": inc["date"],
                    "title": inc["title"],
                    "root_cause": inc["root_cause"],
                    "affected_service": inc["affected_service"],
                }

    total_ms = round(
        sum(b["telemetry"]["query_ms"] for b in blasts)
        + sum(h["telemetry"]["query_ms"] for h in histories),
        2,
    )

    return {
        "found": True,
        "changed_services": resolved_targets,
        "verdict": verdict,
        "peak_risk_score": peak_score,
        "peak_risk_level": peak_level,
        "total_impacted_services": sorted(impacted_union),
        "hard_cascade_services": sorted(hard_union),
        "escalation_waves": {
            "wave_0_approvers": list(wave_0.values()),
            "wave_1_direct_callers": list(wave_1.values()),
            "wave_2_transitive_watch": list(wave_2.values()),
        },
        "active_adr_guardrails": list(guardrails_map.values()),
        "past_incident_warnings": list(incident_warnings_map.values()),
        "per_service_scores": [
            {
                "service": b["target"]["name"],
                "risk_score": b["risk_score"],
                "risk_level": b["risk_level"],
                "upstream_count": b["summary"]["upstream_count"],
                "hard_upstream_count": b["summary"]["hard_upstream_count"],
            }
            for b in blasts
        ],
        "telemetry": {"query_ms": total_ms},
    }


def trace_decision_lineage(
    service_name: str | None = None,
    db_path: Path = DEFAULT_DB_PATH,
    conn: relate.Connection | None = None,
) -> dict[str, Any]:
    """Trace bitemporal ADR lineage (`[:SUPERSEDES]`, status, authors, impacted services)."""
    with _open_store(db_path=db_path, conn=conn) as active_conn:
        resolved_service: str | None = None
        if service_name and service_name.strip():
            resolved_service, available = _resolve_service_name(active_conn, service_name)
            if not resolved_service:
                return {
                    "found": False,
                    "error": f"Service '{service_name}' not found.",
                    "available_services": available,
                }

        if resolved_service:
            rows, ms = _run_timed(
                active_conn,
                """
                MATCH (target:Service {name: $name})-[:DEPENDS_ON*0..6]->(svc:Service)
                WITH collect(DISTINCT svc) AS scope_svcs
                UNWIND scope_svcs AS s
                MATCH (d:Decision)-[:IMPACTS]->(s)
                WITH DISTINCT d
                OPTIONAL MATCH (e:Engineer)-[:AUTHORED]->(d)
                OPTIONAL MATCH (d)-[:IMPACTS]->(imp:Service)
                OPTIONAL MATCH (d)-[:RESOLVED]->(inc:Incident)
                OPTIONAL MATCH (d)-[:SUPERSEDES]->(older:Decision)
                OPTIONAL MATCH (newer:Decision)-[:SUPERSEDES]->(d)
                RETURN d.id AS id, d.title AS title, d.rationale AS rationale,
                       d.status AS status, d.created_at AS created_at,
                       d.superseded_at AS superseded_at,
                       e.name AS author,
                       collect(DISTINCT imp.name) AS impacted_services,
                       collect(DISTINCT inc.id) AS resolved_incidents,
                       collect(DISTINCT older.id) AS supersedes,
                       collect(DISTINCT newer.id) AS superseded_by
                ORDER BY d.id ASC
                """,
                {"name": resolved_service},
            )
        else:
            rows, ms = _run_timed(
                active_conn,
                """
                MATCH (d:Decision)
                OPTIONAL MATCH (e:Engineer)-[:AUTHORED]->(d)
                OPTIONAL MATCH (d)-[:IMPACTS]->(imp:Service)
                OPTIONAL MATCH (d)-[:RESOLVED]->(inc:Incident)
                OPTIONAL MATCH (d)-[:SUPERSEDES]->(older:Decision)
                OPTIONAL MATCH (newer:Decision)-[:SUPERSEDES]->(d)
                RETURN d.id AS id, d.title AS title, d.rationale AS rationale,
                       d.status AS status, d.created_at AS created_at,
                       d.superseded_at AS superseded_at,
                       e.name AS author,
                       collect(DISTINCT imp.name) AS impacted_services,
                       collect(DISTINCT inc.id) AS resolved_incidents,
                       collect(DISTINCT older.id) AS supersedes,
                       collect(DISTINCT newer.id) AS superseded_by
                ORDER BY d.id ASC
                """,
            )

    decisions = []
    for r in rows:
        decisions.append(
            {
                "id": r["id"],
                "title": r["title"],
                "rationale": r["rationale"],
                "status": r["status"],
                "created_at": r["created_at"],
                "superseded_at": r["superseded_at"] or "",
                "author": r["author"] or "Unknown",
                "impacted_services": sorted(x for x in (r["impacted_services"] or []) if x),
                "resolved_incidents": sorted(x for x in (r["resolved_incidents"] or []) if x),
                "supersedes": sorted(x for x in (r["supersedes"] or []) if x),
                "superseded_by": sorted(x for x in (r["superseded_by"] or []) if x),
            }
        )

    return {
        "found": True,
        "scope_service": resolved_service,
        "decisions": decisions,
        "summary": {
            "total": len(decisions),
            "accepted": sum(1 for d in decisions if d["status"] == "accepted"),
            "superseded": sum(1 for d in decisions if d["status"] == "superseded"),
        },
        "telemetry": {"query_ms": round(ms, 2)},
    }


def record_decision(
    title: str,
    rationale: str,
    engineer_name: str,
    service_name: str,
    status: str = "accepted",
    supersedes_id: str | None = None,
    resolves_incident_id: str | None = None,
    db_path: Path = DEFAULT_DB_PATH,
    conn: relate.Connection | None = None,
) -> dict[str, Any]:
    """Persist a new Architecture Decision Record (ADR) into the single-file Relate graph."""
    clean_title = title.strip()
    clean_rationale = rationale.strip()
    clean_engineer = engineer_name.strip()
    clean_status = status.strip() or "accepted"

    if not clean_title or not clean_rationale or not clean_engineer:
        return {
            "success": False,
            "error": "title, rationale, and engineer_name must all be non-empty.",
        }

    with _open_store(db_path=db_path, conn=conn) as active_conn:
        resolved_service, available = _resolve_service_name(active_conn, service_name)
        if not resolved_service:
            return {
                "success": False,
                "error": f"Service '{service_name}' not found.",
                "available_services": available,
            }

        eng_rows = active_conn.execute(
            """
            MATCH (e:Engineer)
            WHERE toLower(e.name) = toLower($name)
            RETURN e.name AS name
            """,
            {"name": clean_engineer},
        ).fetchall()
        eng_row = eng_rows[0] if eng_rows else None

        if eng_row is not None:
            resolved_engineer = eng_row["name"]
        else:
            resolved_engineer = clean_engineer
            slack_handle = "@" + re.sub(r"\s+", ".", resolved_engineer.lower())
            active_conn.execute(
                """
                MERGE (e:Engineer {name: $name})
                SET e.role = COALESCE(e.role, 'Contributing Engineer'),
                    e.team = COALESCE(e.team, 'Platform Engineering'),
                    e.on_call = COALESCE(e.on_call, 'secondary'),
                    e.slack = COALESCE(e.slack, $slack)
                """,
                {"name": resolved_engineer, "slack": slack_handle},
            )

        existing_rows = active_conn.execute(
            """
            MATCH (d:Decision)
            WHERE toLower(d.title) = toLower($title)
            RETURN d.id AS id, d.created_at AS created_at
            """,
            {"title": clean_title},
        ).fetchall()
        existing_dec = existing_rows[0] if existing_rows else None

        today_iso = date.today().isoformat()
        if existing_dec is not None:
            decision_id = existing_dec["id"]
            created_at = existing_dec["created_at"] or today_iso
            action = "updated"
            active_conn.execute(
                """
                MATCH (d:Decision {id: $id})
                SET d.rationale = $rationale,
                    d.status = $status
                """,
                {
                    "id": decision_id,
                    "rationale": clean_rationale,
                    "status": clean_status,
                },
            )
        else:
            id_rows = active_conn.execute("MATCH (d:Decision) RETURN d.id AS id").fetchall()
            max_num = 0
            for row in id_rows:
                match = re.search(r"ADR-(\d+)", str(row["id"] or ""))
                if match:
                    max_num = max(max_num, int(match.group(1)))
            decision_id = f"ADR-{max_num + 1:03d}"
            created_at = today_iso
            action = "created"
            active_conn.execute(
                """
                CREATE (d:Decision {
                    id: $id,
                    title: $title,
                    rationale: $rationale,
                    status: $status,
                    created_at: $created_at,
                    superseded_at: ''
                })
                """,
                {
                    "id": decision_id,
                    "title": clean_title,
                    "rationale": clean_rationale,
                    "status": clean_status,
                    "created_at": created_at,
                },
            )

        active_conn.execute(
            """
            MATCH (e:Engineer {name: $engineer}),
                  (d:Decision {id: $decision_id}),
                  (s:Service {name: $service})
            MERGE (e)-[:AUTHORED]->(d)
            MERGE (d)-[:IMPACTS]->(s)
            """,
            {
                "engineer": resolved_engineer,
                "decision_id": decision_id,
                "service": resolved_service,
            },
        )

        superseded_linked: str | None = None
        if supersedes_id and supersedes_id.strip():
            old_rows = active_conn.execute(
                """
                MATCH (old:Decision)
                WHERE toLower(old.id) = toLower($old_id)
                RETURN old.id AS id
                """,
                {"old_id": supersedes_id.strip()},
            ).fetchall()
            if old_rows and old_rows[0]["id"] != decision_id:
                old_id = old_rows[0]["id"]
                active_conn.execute(
                    """
                    MATCH (newer:Decision {id: $new_id}), (older:Decision {id: $old_id})
                    SET older.status = 'superseded',
                        older.superseded_at = $superseded_at
                    MERGE (newer)-[:SUPERSEDES]->(older)
                    """,
                    {
                        "new_id": decision_id,
                        "old_id": old_id,
                        "superseded_at": today_iso,
                    },
                )
                superseded_linked = old_id

        incident_linked: str | None = None
        if resolves_incident_id and resolves_incident_id.strip():
            inc_rows = active_conn.execute(
                """
                MATCH (inc:Incident)
                WHERE toLower(inc.id) = toLower($inc_id)
                RETURN inc.id AS id
                """,
                {"inc_id": resolves_incident_id.strip()},
            ).fetchall()
            if inc_rows:
                inc_id = inc_rows[0]["id"]
                active_conn.execute(
                    """
                    MATCH (d:Decision {id: $new_id}), (i:Incident {id: $inc_id})
                    MERGE (d)-[:RESOLVED]->(i)
                    """,
                    {"new_id": decision_id, "inc_id": inc_id},
                )
                incident_linked = inc_id

        bookmark = active_conn.commit()

    resolved_path = str(validate_single_file_path(Path(db_path)).resolve())
    return {
        "success": True,
        "action": action,
        "decision_id": decision_id,
        "title": clean_title,
        "rationale": clean_rationale,
        "status": clean_status,
        "created_at": created_at,
        "engineer": resolved_engineer,
        "service": resolved_service,
        "supersedes_id": superseded_linked,
        "resolves_incident_id": incident_linked,
        "bookmark": bookmark,
        "db_path": resolved_path,
    }


def record_incident(
    title: str,
    severity: str,
    root_cause: str,
    service_names: str | list[str],
    mttr_minutes: int = 0,
    db_path: Path = DEFAULT_DB_PATH,
    conn: relate.Connection | None = None,
) -> dict[str, Any]:
    """Persist a new production Incident node and link it to impacted Services."""
    clean_title = title.strip()
    clean_sev = severity.strip().upper() or "SEV-2"
    clean_root = root_cause.strip()
    raw_svcs = (
        [s.strip() for s in service_names.split(",") if s.strip()]
        if isinstance(service_names, str)
        else [str(s).strip() for s in service_names if str(s).strip()]
    )

    if not clean_title or not clean_root or not raw_svcs:
        return {
            "success": False,
            "error": "title, root_cause, and at least one service name are required.",
        }

    with _open_store(db_path=db_path, conn=conn) as active_conn:
        resolved_svcs: list[str] = []
        for raw in raw_svcs:
            name, available = _resolve_service_name(active_conn, raw)
            if not name:
                return {
                    "success": False,
                    "error": f"Service '{raw}' not found.",
                    "available_services": available,
                }
            if name not in resolved_svcs:
                resolved_svcs.append(name)

        existing = active_conn.execute(
            """
            MATCH (i:Incident)
            WHERE toLower(i.title) = toLower($title)
            RETURN i.id AS id, i.date AS date
            """,
            {"title": clean_title},
        ).fetchall()

        today = date.today()
        if existing:
            incident_id = existing[0]["id"]
            inc_date = existing[0]["date"] or today.isoformat()
            action = "updated"
            active_conn.execute(
                """
                MATCH (i:Incident {id: $id})
                SET i.severity = $severity,
                    i.root_cause = $root_cause,
                    i.mttr_minutes = $mttr
                """,
                {
                    "id": incident_id,
                    "severity": clean_sev,
                    "root_cause": clean_root,
                    "mttr": int(mttr_minutes),
                },
            )
        else:
            id_rows = active_conn.execute("MATCH (i:Incident) RETURN i.id AS id").fetchall()
            max_num = 0
            for row in id_rows:
                m = re.search(r"INC-\d{4}-(\d+)", str(row["id"] or ""))
                if m:
                    max_num = max(max_num, int(m.group(1)))
            incident_id = f"INC-{today.year}-{max_num + 1:03d}"
            inc_date = today.isoformat()
            action = "created"
            active_conn.execute(
                """
                CREATE (i:Incident {
                    id: $id,
                    title: $title,
                    severity: $severity,
                    date: $date,
                    root_cause: $root_cause,
                    mttr_minutes: $mttr,
                    status: 'open'
                })
                """,
                {
                    "id": incident_id,
                    "title": clean_title,
                    "severity": clean_sev,
                    "date": inc_date,
                    "root_cause": clean_root,
                    "mttr": int(mttr_minutes),
                },
            )

        for idx, svc in enumerate(resolved_svcs):
            impact = "direct" if idx == 0 else "cascading"
            active_conn.execute(
                """
                MATCH (i:Incident {id: $inc_id}), (s:Service {name: $svc})
                MERGE (i)-[r:AFFECTED]->(s)
                SET r.impact_level = $impact
                """,
                {"inc_id": incident_id, "svc": svc, "impact": impact},
            )
        active_conn.commit()

    return {
        "success": True,
        "action": action,
        "incident_id": incident_id,
        "title": clean_title,
        "severity": clean_sev,
        "date": inc_date,
        "services": resolved_svcs,
    }


def get_graph_summary(
    db_path: Path = DEFAULT_DB_PATH,
    conn: relate.Connection | None = None,
) -> dict[str, Any]:
    """Return graph schema counts, entity inventories, storage stats, memory footprint, and sample Cypher."""
    resolved_path = validate_single_file_path(Path(db_path)).resolve()

    with _open_store(db_path=resolved_path, conn=conn) as active_conn:
        total_ms = 0.0
        rows, ms = _run_timed(active_conn, "MATCH (n) RETURN count(n) AS cnt")
        total_ms += ms
        total_nodes = rows[0]["cnt"]

        rows, ms = _run_timed(active_conn, "MATCH ()-[r]->() RETURN count(r) AS cnt")
        total_ms += ms
        total_rels = rows[0]["cnt"]

        label_rows, ms = _run_timed(
            active_conn,
            """
            MATCH (n)
            UNWIND labels(n) AS label
            RETURN label, count(*) AS cnt
            ORDER BY label
            """,
        )
        total_ms += ms

        rel_rows, ms = _run_timed(
            active_conn,
            """
            MATCH ()-[r]->()
            RETURN type(r) AS rel_type, count(*) AS cnt
            ORDER BY rel_type
            """,
        )
        total_ms += ms

        services, ms = _run_timed(
            active_conn,
            """
            MATCH (s:Service)
            RETURN s.name AS name, s.tier AS tier, s.status AS status, s.open_risk AS open_risk
            ORDER BY s.tier, s.name
            """,
        )
        total_ms += ms

        engineers, ms = _run_timed(
            active_conn,
            """
            MATCH (e:Engineer)
            RETURN e.name AS name, e.role AS role, e.team AS team, e.on_call AS on_call
            ORDER BY e.name
            """,
        )
        total_ms += ms

        decisions, ms = _run_timed(
            active_conn,
            """
            MATCH (d:Decision)
            OPTIONAL MATCH (e:Engineer)-[:AUTHORED]->(d)
            OPTIONAL MATCH (d)-[:IMPACTS]->(s:Service)
            RETURN d.id AS id, d.title AS title, d.status AS status, d.created_at AS created_at,
                   e.name AS author, collect(DISTINCT s.name) AS impacted_services
            ORDER BY d.id
            """,
        )
        total_ms += ms

        mem = active_conn.memory_usage() if hasattr(active_conn, "memory_usage") else None
        memory_used_bytes = int(getattr(mem, "used", 0) or 0)

    size_bytes = resolved_path.stat().st_size if resolved_path.exists() else 0
    return {
        "storage_mode": "Single-File (.rl)",
        "db_path": str(resolved_path),
        "is_single_file": resolved_path.is_file(),
        "size_bytes": size_bytes,
        "memory_used_bytes": memory_used_bytes,
        "total_nodes": total_nodes,
        "total_relationships": total_rels,
        "labels": {r["label"]: r["cnt"] for r in label_rows},
        "relationships": {r["rel_type"]: r["cnt"] for r in rel_rows},
        "services": [dict(r) for r in services],
        "engineers": [dict(r) for r in engineers],
        "decisions": [dict(r) for r in decisions],
        "telemetry": {"query_ms": round(total_ms, 2)},
        "sample_cypher": [
            "MATCH p = (up:Service)-[:DEPENDS_ON*1..6]->(s:Service {name: 'LedgerDB'}) "
            "WHERE ALL(r IN relationships(p) WHERE r.criticality = 'hard') "
            "RETURN [n IN nodes(p) | n.name] AS hard_cascade_chain, length(p) AS hops ORDER BY hops;",
            "MATCH (e:Engineer)-[:OWNS]->(s:Service)<-[:AFFECTED]-(i:Incident)<-[:RESOLVED]-(d:Decision) "
            "RETURN s.name AS service, e.name AS owner, i.id AS incident, d.id AS adr, d.title AS fix;",
            "MATCH (newer:Decision)-[:SUPERSEDES]->(older:Decision) "
            "RETURN newer.id AS active_adr, newer.title AS current, older.id AS superseded_adr, older.superseded_at AS retired_on;",
            "MATCH (s:Service) WHERE s.open_risk <> 'None' "
            "RETURN s.name AS service, s.tier AS tier, s.open_risk AS risk ORDER BY s.tier;",
        ],
    }


def run_readonly_cypher(
    cypher: str,
    db_path: Path = DEFAULT_DB_PATH,
    conn: relate.Connection | None = None,
) -> dict[str, Any]:
    """Execute a read-only Cypher query safely against the single-file Relate store."""
    query = cypher.strip().rstrip(";")
    if not query:
        return {"success": False, "error": "Empty Cypher query."}
    if WRITE_CYPHER_PATTERN.search(query):
        return {
            "success": False,
            "error": "Read-only Cypher console blocks mutating clauses (CREATE/MERGE/DELETE/SET/DROP).",
        }

    with _open_store(db_path=db_path, conn=conn) as active_conn:
        try:
            if hasattr(active_conn, "classify"):
                summary = active_conn.classify(query)
                if getattr(summary, "query_type", "r") != "r":
                    return {
                        "success": False,
                        "error": f"Blocked non-read query (query_type={summary.query_type}).",
                    }
            cur = active_conn.execute(query)
            raw_rows = cur.fetchall()
            summary = cur.consume()
            rows = [row.data() for row in raw_rows]
            return {
                "success": True,
                "row_count": len(rows),
                "rows": rows,
                "query_ms": round(float(getattr(summary, "elapsed_ms", 0.0) or 0.0), 2),
            }
        except relate.Error as exc:
            return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


class EngineeringMemoryAgent:
    """Dual-mode Graph Agent backed by Relate single-file persistence."""

    def __init__(
        self,
        db_path: Path = DEFAULT_DB_PATH,
        force_offline: bool = False,
    ) -> None:
        load_dotenv()
        self.db_path = validate_single_file_path(Path(db_path)).resolve()
        if not self.db_path.exists():
            raise FileNotFoundError(
                f"Relate single-file store not found at {self.db_path}. Run 'python seed.py' first."
            )
        self.conn = relate.connect(str(self.db_path))
        self.force_offline = force_offline
        self.gemini_api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
        self.openai_api_key = (os.getenv("OPENAI_API_KEY") or "").strip()
        self.mode = self._detect_mode()

    def _detect_mode(self) -> str:
        if self.force_offline:
            return "local-router"
        if self.gemini_api_key:
            return "gemini"
        if self.openai_api_key:
            return "openai"
        return "local-router"

    def close(self) -> None:
        """Close the Relate connection and flush a clean single-file checkpoint."""
        if getattr(self, "conn", None) is not None:
            self.conn.close()
            self.conn = None

    def __enter__(self) -> "EngineeringMemoryAgent":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _service_names(self) -> list[str]:
        rows = self.conn.execute(
            "MATCH (s:Service) RETURN s.name AS name ORDER BY s.name"
        ).fetchall()
        return [r["name"] for r in rows]

    def _extract_services(self, text: str) -> list[str]:
        """Extract service names in the order they appear in the user's question."""
        lowered = text.lower()
        found_positions: list[tuple[int, str]] = []
        for svc in self._service_names():
            svc_lower = svc.lower()
            stem = svc_lower.replace("service", "").replace("worker", "").replace("db", "")
            pos = lowered.find(svc_lower)
            if pos == -1 and len(stem) >= 4:
                pos = lowered.find(stem)
            if pos != -1:
                found_positions.append((pos, svc))
        found_positions.sort(key=lambda pair: pair[0])
        return [svc for _, svc in found_positions]

    def ask(self, question: str) -> AgentResponse:
        """Answer an engineering question using LLM tool-calling or the deterministic local router."""
        if self.mode == "gemini":
            try:
                return self._ask_gemini(question)
            except Exception as exc:
                res = self._route_locally(question)
                res.fallback_note = f"Gemini call failed ({exc}); answered via local-router."
                return res

        if self.mode == "openai":
            try:
                return self._ask_openai(question)
            except Exception as exc:
                res = self._route_locally(question)
                res.fallback_note = f"OpenAI call failed ({exc}); answered via local-router."
                return res

        return self._route_locally(question)

    def _dispatch_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "get_blast_radius":
            return get_blast_radius(
                service_name=str(args.get("service_name", "")),
                db_path=self.db_path,
                conn=self.conn,
            )
        if name == "investigate_service_history":
            return investigate_service_history(
                service_name=str(args.get("service_name", "")),
                db_path=self.db_path,
                conn=self.conn,
            )
        if name == "find_single_points_of_failure":
            return find_single_points_of_failure(db_path=self.db_path, conn=self.conn)
        if name == "simulate_decoupling":
            return simulate_decoupling(
                source_service=str(args.get("source_service", "")),
                target_service=str(args.get("target_service", "")),
                action=str(args.get("action", "remove")),
                db_path=self.db_path,
                conn=self.conn,
            )
        if name == "assess_change_risk":
            return assess_change_risk(
                service_names=args.get("service_names", ""),
                db_path=self.db_path,
                conn=self.conn,
            )
        if name == "trace_decision_lineage":
            svc = args.get("service_name")
            return trace_decision_lineage(
                service_name=str(svc) if svc else None,
                db_path=self.db_path,
                conn=self.conn,
            )
        if name == "record_decision":
            return record_decision(
                title=str(args.get("title", "")),
                rationale=str(args.get("rationale", "")),
                engineer_name=str(args.get("engineer_name", "")),
                service_name=str(args.get("service_name", "")),
                status=str(args.get("status", "accepted")),
                supersedes_id=args.get("supersedes_id"),
                resolves_incident_id=args.get("resolves_incident_id"),
                db_path=self.db_path,
                conn=self.conn,
            )
        if name == "get_graph_summary":
            return get_graph_summary(db_path=self.db_path, conn=self.conn)
        return {"error": f"Unknown tool: {name}"}

    def _ask_gemini(self, question: str) -> AgentResponse:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self.gemini_api_key)
        model_name = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

        recorded_calls: list[dict[str, Any]] = []
        raw_results: dict[str, Any] = {}

        def tool_get_blast_radius(service_name: str) -> dict[str, Any]:
            """Find multi-hop upstream/downstream blast radius, risk score, owners, and open risks."""
            res = self._dispatch_tool("get_blast_radius", {"service_name": service_name})
            recorded_calls.append({"tool": "get_blast_radius", "args": {"service_name": service_name}})
            raw_results["blast_radius"] = res
            return res

        def tool_investigate_service_history(service_name: str) -> dict[str, Any]:
            """Find past incidents and resolving decisions affecting a Service or its dependencies."""
            res = self._dispatch_tool("investigate_service_history", {"service_name": service_name})
            recorded_calls.append({"tool": "investigate_service_history", "args": {"service_name": service_name}})
            raw_results["history"] = res
            return res

        def tool_find_single_points_of_failure() -> dict[str, Any]:
            """Audit the entire graph to rank Services by blast-radius risk score and SPOF exposure."""
            res = self._dispatch_tool("find_single_points_of_failure", {})
            recorded_calls.append({"tool": "find_single_points_of_failure", "args": {}})
            raw_results["spof"] = res
            return res

        def tool_simulate_decoupling(
            source_service: str, target_service: str, action: str = "soften"
        ) -> dict[str, Any]:
            """Simulate removing or softening (source)->(target) inside an ACID Relate transaction and rollback."""
            args = {
                "source_service": source_service,
                "target_service": target_service,
                "action": action,
            }
            res = self._dispatch_tool("simulate_decoupling", args)
            recorded_calls.append({"tool": "simulate_decoupling", "args": args})
            raw_results["whatif"] = res
            return res

        def tool_assess_change_risk(service_names: str) -> dict[str, Any]:
            """Evaluate pre-deploy PR risk gate verdict, escalation waves, and ADR guardrails."""
            res = self._dispatch_tool("assess_change_risk", {"service_names": service_names})
            recorded_calls.append({"tool": "assess_change_risk", "args": {"service_names": service_names}})
            raw_results["preflight"] = res
            return res

        def tool_trace_decision_lineage(service_name: str = "") -> dict[str, Any]:
            """Trace bitemporal ADR lineage (active vs superseded decisions) optionally filtered by service."""
            args = {"service_name": service_name} if service_name else {}
            res = self._dispatch_tool("trace_decision_lineage", args)
            recorded_calls.append({"tool": "trace_decision_lineage", "args": args})
            raw_results["lineage"] = res
            return res

        def tool_record_decision(
            title: str,
            rationale: str,
            engineer_name: str,
            service_name: str,
            supersedes_id: str = "",
        ) -> dict[str, Any]:
            """Persist a new Decision (ADR) node linked to an Engineer and Service."""
            args = {
                "title": title,
                "rationale": rationale,
                "engineer_name": engineer_name,
                "service_name": service_name,
                "supersedes_id": supersedes_id or None,
            }
            res = self._dispatch_tool("record_decision", args)
            recorded_calls.append({"tool": "record_decision", "args": args})
            raw_results["decision"] = res
            return res

        def tool_get_graph_summary() -> dict[str, Any]:
            """Return schema counts, service inventory, memory usage, and sample Cypher queries."""
            res = self._dispatch_tool("get_graph_summary", {})
            recorded_calls.append({"tool": "get_graph_summary", "args": {}})
            raw_results["summary"] = res
            return res

        response = client.models.generate_content(
            model=model_name,
            contents=question,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                tools=[
                    tool_get_blast_radius,
                    tool_investigate_service_history,
                    tool_find_single_points_of_failure,
                    tool_simulate_decoupling,
                    tool_assess_change_risk,
                    tool_trace_decision_lineage,
                    tool_record_decision,
                    tool_get_graph_summary,
                ],
                temperature=0.1,
            ),
        )
        answer_text = (response.text or "").strip()
        if not answer_text:
            raise RuntimeError("Empty response from Gemini")
        return AgentResponse(
            answer=answer_text,
            mode=f"gemini ({model_name})",
            tool_calls=recorded_calls,
            raw_results=raw_results,
        )

    def _ask_openai(self, question: str) -> AgentResponse:
        from openai import OpenAI

        client = OpenAI(api_key=self.openai_api_key)
        model_name = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

        tools_schema = [
            {
                "type": "function",
                "function": {
                    "name": "get_blast_radius",
                    "description": "Find multi-hop blast radius, hard/soft cascade risk score, owners, and open risks.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "service_name": {"type": "string", "description": "Service name, e.g. LedgerDB"}
                        },
                        "required": ["service_name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "investigate_service_history",
                    "description": "Find past incidents and Architecture Decision Records affecting a Service or its dependencies.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "service_name": {"type": "string", "description": "Service name, e.g. CheckoutService"}
                        },
                        "required": ["service_name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "find_single_points_of_failure",
                    "description": "Rank all Services by blast-radius risk score and hard-cascade SPOF exposure.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "simulate_decoupling",
                    "description": "Simulate removing or softening (source)->(target) inside an ACID Relate transaction and rollback.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "source_service": {"type": "string"},
                            "target_service": {"type": "string"},
                            "action": {"type": "string", "enum": ["remove", "soften"]},
                        },
                        "required": ["source_service", "target_service"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "assess_change_risk",
                    "description": "Evaluate pre-deploy PR risk gate verdict, escalation waves, and ADR guardrails.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "service_names": {"type": "string", "description": "Comma-separated service names"}
                        },
                        "required": ["service_names"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "trace_decision_lineage",
                    "description": "Trace bitemporal ADR lineage (active vs superseded decisions).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "service_name": {"type": "string"}
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "record_decision",
                    "description": "Persist a new Decision node linked to an Engineer and Service in the Relate graph.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "rationale": {"type": "string"},
                            "engineer_name": {"type": "string"},
                            "service_name": {"type": "string"},
                            "supersedes_id": {"type": "string"},
                        },
                        "required": ["title", "rationale", "engineer_name", "service_name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_graph_summary",
                    "description": "Return graph schema counts, services, memory usage, and sample Cypher queries.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ]

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ]
        recorded_calls: list[dict[str, Any]] = []
        raw_results: dict[str, Any] = {}
        key_map = {
            "get_blast_radius": "blast_radius",
            "investigate_service_history": "history",
            "find_single_points_of_failure": "spof",
            "simulate_decoupling": "whatif",
            "assess_change_risk": "preflight",
            "trace_decision_lineage": "lineage",
            "record_decision": "decision",
            "get_graph_summary": "summary",
        }

        for _ in range(8):
            completion = client.chat.completions.create(
                model=model_name,
                messages=messages,
                tools=tools_schema,
                temperature=0.1,
            )
            msg = completion.choices[0].message
            if not msg.tool_calls:
                return AgentResponse(
                    answer=(msg.content or "").strip(),
                    mode=f"openai ({model_name})",
                    tool_calls=recorded_calls,
                    raw_results=raw_results,
                )

            messages.append(msg.model_dump(exclude_none=True))
            for tc in msg.tool_calls:
                args = json.loads(tc.function.arguments or "{}")
                result = self._dispatch_tool(tc.function.name, args)
                recorded_calls.append({"tool": tc.function.name, "args": args})
                raw_results[key_map.get(tc.function.name, tc.function.name)] = result
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(result),
                    }
                )

        raise RuntimeError("OpenAI tool loop exceeded maximum turns")

    def _route_locally(self, question: str) -> AgentResponse:
        """Deterministic Cypher-backed intent router for offline execution."""
        q_lower = question.lower().strip()
        services = self._extract_services(question)
        tool_calls: list[dict[str, Any]] = []
        raw_results: dict[str, Any] = {}
        sections: list[str] = []

        # 1. Explicit decision recording syntax:
        #    "record decision: <title> | <rationale> | <engineer> | <service>"
        if q_lower.startswith("record decision:") or "record decision:" in q_lower:
            payload = question.split(":", 1)[1]
            parts = [p.strip() for p in payload.split("|")]
            if len(parts) in {4, 5}:
                title, rationale, engineer, svc = parts[:4]
                supersedes_id = parts[4] if len(parts) == 5 else None
                args = {
                    "title": title,
                    "rationale": rationale,
                    "engineer_name": engineer,
                    "service_name": svc,
                    "supersedes_id": supersedes_id,
                }
                res = self._dispatch_tool("record_decision", args)
                tool_calls.append({"tool": "record_decision", "args": args})
                raw_results["decision"] = res
                if res.get("success"):
                    answer = (
                        f"Persisted {res['decision_id']} ({res['action']}): {res['title']}\n"
                        f"Author: {res['engineer']} | Impacted Service: {res['service']} | "
                        f"Status: {res['status']}"
                    )
                else:
                    answer = f"Could not record decision: {res.get('error')}"
                return AgentResponse(
                    answer=answer,
                    mode="local-router",
                    tool_calls=tool_calls,
                    raw_results=raw_results,
                )

        # 2. What-If simulation intent when two services + counterfactual keywords appear
        wants_whatif = len(services) >= 2 and any(
            kw in q_lower
            for kw in ("what if", "what-if", "decouple", "remove", "soften", "async", "circuit")
        )
        if wants_whatif:
            action = "remove" if any(k in q_lower for k in ("remove", "drop", "delete")) else "soften"
            args = {
                "source_service": services[0],
                "target_service": services[1],
                "action": action,
            }
            whatif = self._dispatch_tool("simulate_decoupling", args)
            tool_calls.append({"tool": "simulate_decoupling", "args": args})
            raw_results["whatif"] = whatif
            sections.append(self._format_whatif_summary(whatif))
            return AgentResponse(
                answer="\n\n".join(sections),
                mode="local-router",
                tool_calls=tool_calls,
                raw_results=raw_results,
            )

        # 3. SPOF / chokepoint audit intent
        wants_spof = any(
            kw in q_lower
            for kw in ("spof", "single point", "chokepoint", "riskiest", "most critical", "audit")
        )
        if wants_spof:
            spof = self._dispatch_tool("find_single_points_of_failure", {})
            tool_calls.append({"tool": "find_single_points_of_failure", "args": {}})
            raw_results["spof"] = spof
            sections.append(self._format_spof_summary(spof))

        # 4. Pre-deploy PR gate intent
        wants_preflight = services and any(
            kw in q_lower
            for kw in ("deploy", "safe to", "preflight", "pr ", "pull request", "rollout", "release", "gate")
        )
        if wants_preflight:
            args = {"service_names": ",".join(services)}
            preflight = self._dispatch_tool("assess_change_risk", args)
            tool_calls.append({"tool": "assess_change_risk", "args": args})
            raw_results["preflight"] = preflight
            sections.append(self._format_preflight_summary(preflight))

        # 5. Bitemporal ADR lineage intent
        wants_lineage = any(
            kw in q_lower for kw in ("lineage", "supersed", "replaced", "adr history")
        )
        if wants_lineage:
            args = {"service_name": services[0]} if services else {}
            lineage = self._dispatch_tool("trace_decision_lineage", args)
            tool_calls.append({"tool": "trace_decision_lineage", "args": args})
            raw_results["lineage"] = lineage
            sections.append(self._format_lineage_summary(lineage))

        wants_blast = any(
            kw in q_lower
            for kw in (
                "blast",
                "radius",
                "impact",
                "depend",
                "down",
                "break",
                "fail",
                "risk",
                "owner",
                "who owns",
                "cascade",
                "upstream",
                "downstream",
            )
        )
        wants_history = any(
            kw in q_lower
            for kw in (
                "history",
                "incident",
                "past",
                "outage",
                "adr",
                "decision",
                "resolved",
                "root cause",
                "fix",
                "investigate",
                "why",
            )
        )
        wants_summary = any(
            kw in q_lower
            for kw in (
                "summary",
                "summarize",
                "schema",
                "stats",
                "overview",
                "all services",
                "architecture graph",
                "list services",
                "cypher",
            )
        )

        if services and not (
            wants_blast or wants_history or wants_summary or wants_preflight or wants_lineage or wants_spof
        ):
            wants_blast = True
            wants_history = True

        if not services and not (wants_summary or wants_spof or wants_lineage):
            wants_summary = True

        if services and wants_blast and not wants_preflight:
            target = services[0]
            blast = self._dispatch_tool("get_blast_radius", {"service_name": target})
            tool_calls.append({"tool": "get_blast_radius", "args": {"service_name": target}})
            raw_results["blast_radius"] = blast
            sections.append(self._format_blast_summary(blast))

        if services and wants_history and not wants_lineage:
            target = services[0]
            hist = self._dispatch_tool("investigate_service_history", {"service_name": target})
            tool_calls.append({"tool": "investigate_service_history", "args": {"service_name": target}})
            raw_results["history"] = hist
            sections.append(self._format_history_summary(hist))

        if wants_summary:
            summary = self._dispatch_tool("get_graph_summary", {})
            tool_calls.append({"tool": "get_graph_summary", "args": {}})
            raw_results["summary"] = summary
            sections.append(self._format_graph_summary(summary))

        return AgentResponse(
            answer="\n\n".join(sections),
            mode="local-router",
            tool_calls=tool_calls,
            raw_results=raw_results,
        )

    @staticmethod
    def _format_blast_summary(blast: dict[str, Any]) -> str:
        if not blast.get("found"):
            return f"[!] {blast.get('error')} Available: {', '.join(blast.get('available_services', []))}"

        t = blast["target"]
        s = blast["summary"]
        lines = [
            f"Blast Radius Analysis for {t['name']} ({t['tier']}, status: {t['status']}, SLA: {t['sla']})",
            f"- Risk Score: {blast['risk_score']}/100 [{blast['risk_level']}] "
            f"(query: {blast['telemetry']['query_ms']} ms)",
            f"- Upstream callers impacted: {s['upstream_count']} "
            f"({s['hard_upstream_count']} hard cascade, {s['soft_upstream_count']} soft-only; "
            f"Tier-0 exposed: {', '.join(s['tier0_upstream_exposed']) or 'None'})",
            f"- Downstream dependencies: {s['downstream_count']}",
        ]
        if blast["upstream_impacted"]:
            lines.append("- Cascade paths (caller -> target):")
            for item in blast["upstream_impacted"]:
                lines.append(
                    f"  * {item['service']} [{item['tier']}, {item['cascade_mode']}, {item['hops']} hop(s)]: "
                    f"{' -> '.join(item['path'])}"
                )
        if blast["downstream_dependencies"]:
            lines.append("- Downstream reliance:")
            for item in blast["downstream_dependencies"]:
                lines.append(
                    f"  * {item['service']} [{item['tier']}, {item['hops']} hop(s)]: "
                    f"{' -> '.join(item['path'])}"
                )
        if blast["owners_to_notify"]:
            owners_str = ", ".join(
                f"{o['name']} ({o['slack']}, {o['team']})" for o in blast["owners_to_notify"]
            )
            lines.append(f"- On-call owners to notify: {owners_str}")
        if blast["bus_factor_alerts"]:
            for alert in blast["bus_factor_alerts"]:
                lines.append(
                    f"- [BUS-FACTOR] {alert['engineer']} ({alert['slack']}) owns {alert['count']} services "
                    f"in this blast path: {', '.join(alert['owned_in_blast_radius'])}"
                )
        if blast["open_risks"]:
            lines.append("- Open risks in blast radius:")
            for r in blast["open_risks"]:
                lines.append(f"  * [{r['service']}] {r['open_risk']}")
        return "\n".join(lines)

    @staticmethod
    def _format_history_summary(hist: dict[str, Any]) -> str:
        if not hist.get("found"):
            return f"[!] {hist.get('error')} Available: {', '.join(hist.get('available_services', []))}"

        s = hist["summary"]
        lines = [
            f"Incident & Decision Memory for {hist['target_service']} "
            f"(inspected {s['scope_service_count']} services in {hist['telemetry']['query_ms']} ms):",
        ]
        if hist["incidents"]:
            lines.append("- Past Incidents & Resolving Fixes:")
            seen_pairs: set[tuple[str, str, str | None]] = set()
            for inc in hist["incidents"]:
                key = (inc["incident_id"], inc["affected_service"], inc.get("decision_id"))
                if key in seen_pairs:
                    continue
                seen_pairs.add(key)
                hop_note = (
                    "direct"
                    if inc["dependency_hops"] == 0
                    else f"via {inc['affected_service']} ({inc['dependency_hops']} hop)"
                )
                fix_note = (
                    f"{inc['decision_id']} ({inc['decision_title']}) by {inc['authored_by']}"
                    if inc.get("decision_id")
                    else "No resolving ADR recorded"
                )
                lines.append(
                    f"  * {inc['incident_id']} [{inc['severity']}, {inc['date']}, {hop_note}] "
                    f"{inc['title']} | Root cause: {inc['root_cause']} | Fix: {fix_note}"
                )
        else:
            lines.append("- No past incidents recorded in this dependency closure.")

        if hist["decisions"]:
            lines.append("- Architecture Decisions Impacting Scope:")
            seen_dec: set[tuple[str, str]] = set()
            for dec in hist["decisions"]:
                key = (dec["decision_id"], dec["impacted_service"])
                if key in seen_dec:
                    continue
                seen_dec.add(key)
                sup_note = (
                    f" [superseded by {dec['superseded_by_id']}]"
                    if dec.get("superseded_by_id")
                    else ""
                )
                lines.append(
                    f"  * {dec['decision_id']} [{dec['status']}{sup_note}, {dec['created_at']}] "
                    f"{dec['title']} -> impacts {dec['impacted_service']} "
                    f"(authored by {dec['authored_by'] or 'Unknown'})"
                )
        return "\n".join(lines)

    @staticmethod
    def _format_spof_summary(spof: dict[str, Any]) -> str:
        top = spof.get("top_spof")
        lines = [
            f"Single-Point-of-Failure Audit ({spof['service_count']} services, "
            f"query: {spof['telemetry']['query_ms']} ms):",
        ]
        for idx, item in enumerate(spof["ranked_services"], start=1):
            lines.append(
                f"  {idx}. {item['service']} [{item['tier']}] — Risk {item['risk_score']}/100 "
                f"({item['risk_level']}), {item['hard_upstream_count']} hard / "
                f"{item['total_upstream_count']} total upstream callers, "
                f"{item['direct_incidents']} direct incident(s)"
            )
        if top:
            lines.append(
                f"Top chokepoint: {top['service']} (Risk {top['risk_score']}/100, "
                f"Tier-0 exposed: {', '.join(top['tier0_exposed']) or 'None'})"
            )
        return "\n".join(lines)

    @staticmethod
    def _format_whatif_summary(whatif: dict[str, Any]) -> str:
        if not whatif.get("success"):
            return f"[!] {whatif.get('error')}"
        return (
            f"Transactional What-If Simulation: {whatif['action'].upper()} "
            f"({whatif['source_service']})-[:DEPENDS_ON]->({whatif['target_service']})\n"
            f"- Target Risk Score: {whatif['risk_score_before']}/100 [{whatif['risk_level_before']}] -> "
            f"{whatif['risk_score_after']}/100 [{whatif['risk_level_after']}] "
            f"(delta: {whatif['risk_delta']:+d})\n"
            f"- Hard Cascades: {whatif['hard_upstream_before']} -> {whatif['hard_upstream_after']} "
            f"(spared: {', '.join(whatif['hard_cascade_spared']) or 'None'})\n"
            f"- Upstream Spared Completely: {', '.join(whatif['upstream_spared']) or 'None'}\n"
            f"- Relate Transaction Guarantee: rolled_back={whatif['rolled_back']}, "
            f"verify_edge_intact={whatif['verify_edge_intact']} (store unchanged)"
        )

    @staticmethod
    def _format_preflight_summary(preflight: dict[str, Any]) -> str:
        if not preflight.get("found"):
            return f"[!] {preflight.get('error')}"
        waves = preflight["escalation_waves"]
        lines = [
            f"Pre-Deploy PR Gate for {', '.join(preflight['changed_services'])}: "
            f"VERDICT = {preflight['verdict']} "
            f"(Peak Risk {preflight['peak_risk_score']}/100 [{preflight['peak_risk_level']}])",
            f"- Hard-cascade services exposed: {', '.join(preflight['hard_cascade_services']) or 'None'}",
            f"- Wave 0 (Required Approvers): "
            f"{', '.join(o['name'] + ' ' + o['slack'] for o in waves['wave_0_approvers']) or 'None'}",
            f"- Wave 1 (Direct Caller Owners): "
            f"{', '.join(o['name'] + ' ' + o['slack'] for o in waves['wave_1_direct_callers']) or 'None'}",
            f"- Wave 2 (Transitive Watch): "
            f"{', '.join(o['name'] + ' ' + o['slack'] for o in waves['wave_2_transitive_watch']) or 'None'}",
            f"- Active ADR Guardrails ({len(preflight['active_adr_guardrails'])}): "
            f"{', '.join(g['id'] + ' ' + g['title'] for g in preflight['active_adr_guardrails']) or 'None'}",
        ]
        return "\n".join(lines)

    @staticmethod
    def _format_lineage_summary(lineage: dict[str, Any]) -> str:
        if not lineage.get("found"):
            return f"[!] {lineage.get('error')}"
        scope = lineage["scope_service"] or "All Services"
        lines = [
            f"Bitemporal Decision Lineage ({scope}; {lineage['summary']['accepted']} accepted, "
            f"{lineage['summary']['superseded']} superseded):",
        ]
        for d in lineage["decisions"]:
            rel_notes = []
            if d["supersedes"]:
                rel_notes.append(f"supersedes {', '.join(d['supersedes'])}")
            if d["superseded_by"]:
                rel_notes.append(f"superseded by {', '.join(d['superseded_by'])}")
            suffix = f" ({'; '.join(rel_notes)})" if rel_notes else ""
            lines.append(
                f"  * {d['id']} [{d['status']}, {d['created_at']}]{suffix}: {d['title']} "
                f"| Impacts: {', '.join(d['impacted_services']) or '-'} | Author: {d['author']}"
            )
        return "\n".join(lines)

    @staticmethod
    def _format_graph_summary(summary: dict[str, Any]) -> str:
        kb = summary["size_bytes"] / 1024.0
        labels_str = ", ".join(f"{k}: {v}" for k, v in summary["labels"].items())
        rels_str = ", ".join(f"{k}: {v}" for k, v in summary["relationships"].items())
        return (
            f"Relate Graph Summary ({summary['storage_mode']})\n"
            f"- Store file: {summary['db_path']} ({summary['size_bytes']:,} bytes / {kb:.2f} KB)\n"
            f"- Logical RAM footprint: {summary['memory_used_bytes']:,} bytes "
            f"(query: {summary['telemetry']['query_ms']} ms)\n"
            f"- Nodes ({summary['total_nodes']}): {labels_str}\n"
            f"- Relationships ({summary['total_relationships']}): {rels_str}\n"
            f"- Services tracked: {', '.join(s['name'] for s in summary['services'])}"
        )
