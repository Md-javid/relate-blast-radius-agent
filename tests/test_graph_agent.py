"""Automated test suite for Relate single-file engineering memory and graph tools."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest
import relate

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from agent import (
    EngineeringMemoryAgent,
    assess_change_risk,
    find_single_points_of_failure,
    get_blast_radius,
    get_graph_summary,
    investigate_service_history,
    record_decision,
    record_incident,
    run_readonly_cypher,
    simulate_decoupling,
    trace_decision_lineage,
)
from seed import seed_database, validate_single_file_path
from visualizer import export_topology_html


@pytest.fixture()
def seeded_db(tmp_path: Path) -> Path:
    db_file = tmp_path / "test_memory.rl"
    seed_database(db_path=db_file, reset=True)
    return db_file


def test_single_file_path_enforcement(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        validate_single_file_path(Path(":memory:"))
    with pytest.raises(ValueError):
        validate_single_file_path(tmp_path / "folder_store.relate")
    valid = validate_single_file_path(tmp_path / "valid_store.rl")
    assert valid.suffix == ".rl"


def test_seed_is_idempotent_and_has_bitemporal_lineage(seeded_db: Path) -> None:
    first = get_graph_summary(db_path=seeded_db)
    second_seed = seed_database(db_path=seeded_db, reset=False)

    assert seeded_db.is_file()
    assert first["total_nodes"] == 20
    assert first["total_relationships"] == 44
    assert second_seed["total_nodes"] == 20
    assert second_seed["total_relationships"] == 44
    assert first["relationships"].get("SUPERSEDES") == 1

    lineage = trace_decision_lineage(service_name="LedgerDB", db_path=seeded_db)
    assert lineage["found"] is True
    by_id = {d["id"]: d for d in lineage["decisions"]}
    assert by_id["ADR-000"]["status"] == "superseded"
    assert "ADR-001" in by_id["ADR-000"]["superseded_by"]
    assert "ADR-000" in by_id["ADR-001"]["supersedes"]


def test_blast_radius_hard_vs_soft_and_bus_factor(seeded_db: Path) -> None:
    blast = get_blast_radius("LedgerDB", db_path=seeded_db)
    assert blast["found"] is True
    assert blast["risk_score"] >= 70
    assert blast["risk_level"] in {"HIGH", "CRITICAL"}
    assert set(blast["summary"]["hard_upstream_services"]) == {
        "APIGateway",
        "CheckoutService",
        "PaymentService",
        "WebhookWorker",
    }
    assert blast["summary"]["soft_upstream_count"] == 0
    # Devon Brooks owns CheckoutService + PaymentService inside LedgerDB's blast path
    flagged = {a["engineer"]: a["count"] for a in blast["bus_factor_alerts"]}
    assert flagged.get("Devon Brooks", 0) >= 2


def test_acid_whatif_simulation_rolls_back_cleanly(seeded_db: Path) -> None:
    before_summary = get_graph_summary(db_path=seeded_db)
    sim = simulate_decoupling(
        "PaymentService",
        "LedgerDB",
        action="soften",
        db_path=seeded_db,
    )

    assert sim["success"] is True
    assert sim["rolled_back"] is True
    assert sim["verify_edge_intact"] is True
    assert sim["store_mutated"] is False
    assert sim["risk_score_after"] < sim["risk_score_before"]
    assert "PaymentService" in sim["hard_cascade_spared"]
    assert "CheckoutService" in sim["hard_cascade_spared"]

    # Removing PaymentService -> LedgerDB spares all 3 callers from hard cascade
    # (soft path via PaymentService -> WebhookWorker -> LedgerDB still exists)
    sim_remove = simulate_decoupling(
        "PaymentService",
        "LedgerDB",
        action="remove",
        db_path=seeded_db,
    )
    assert sim_remove["success"] is True
    assert set(sim_remove["hard_cascade_spared"]) == {
        "APIGateway",
        "CheckoutService",
        "PaymentService",
    }

    # Removing APIGateway -> CheckoutService completely disconnects APIGateway from CheckoutService
    sim_cut = simulate_decoupling(
        "APIGateway",
        "CheckoutService",
        action="remove",
        db_path=seeded_db,
    )
    assert sim_cut["success"] is True
    assert "APIGateway" in sim_cut["upstream_spared"]

    after_summary = get_graph_summary(db_path=seeded_db)
    assert after_summary["total_relationships"] == before_summary["total_relationships"]
    assert after_summary["relationships"] == before_summary["relationships"]

    with relate.connect(str(seeded_db)) as conn:
        edge = conn.execute(
            "MATCH (:Service {name:'PaymentService'})-[r:DEPENDS_ON]->(:Service {name:'LedgerDB'}) "
            "RETURN r.criticality AS c, r.protocol AS p"
        ).single()
        assert edge["c"] == "hard"
        assert edge["p"] == "SQL/TLS"


def test_spof_audit_and_preflight_gate(seeded_db: Path) -> None:
    spof = find_single_points_of_failure(db_path=seeded_db)
    assert spof["service_count"] == 7
    assert spof["top_spof"]["service"] == "LedgerDB"

    gate_block = assess_change_risk("LedgerDB", db_path=seeded_db)
    assert gate_block["found"] is True
    assert gate_block["verdict"] == "BLOCK"
    assert len(gate_block["escalation_waves"]["wave_0_approvers"]) >= 1
    assert len(gate_block["active_adr_guardrails"]) >= 1

    gate_low = assess_change_risk("NotificationService", db_path=seeded_db)
    assert gate_low["found"] is True
    assert gate_low["verdict"] in {"PASS", "CAUTION"}


def test_record_decision_supersedes_and_incident_persistence(seeded_db: Path) -> None:
    inc = record_incident(
        title="CheckoutService Cart Lock Contention",
        severity="SEV-2",
        root_cause="Redis lock lease expired during PaymentService timeout.",
        service_names=["CheckoutService", "PaymentService"],
        mttr_minutes=28,
        db_path=seeded_db,
    )
    assert inc["success"] is True
    assert inc["incident_id"].startswith("INC-")

    dec = record_decision(
        title="Enforce Adaptive Circuit Breaker on LedgerDB Clients",
        rationale="Replaces static pooling thresholds with dynamic lock-wait shedding.",
        engineer_name="Priya Nair",
        service_name="PaymentService",
        supersedes_id="ADR-001",
        resolves_incident_id=inc["incident_id"],
        db_path=seeded_db,
    )
    assert dec["success"] is True
    assert dec["supersedes_id"] == "ADR-001"
    assert dec["resolves_incident_id"] == inc["incident_id"]

    # Reopen from disk to prove single-file persistence
    lineage = trace_decision_lineage(db_path=seeded_db)
    by_id = {d["id"]: d for d in lineage["decisions"]}
    assert by_id["ADR-001"]["status"] == "superseded"
    assert dec["decision_id"] in by_id["ADR-001"]["superseded_by"]
    assert inc["incident_id"] in by_id[dec["decision_id"]]["resolved_incidents"]

    hist = investigate_service_history("CheckoutService", db_path=seeded_db)
    assert any(r["incident_id"] == inc["incident_id"] for r in hist["incidents"])


def test_readonly_cypher_guard_and_local_router(seeded_db: Path) -> None:
    blocked = run_readonly_cypher("CREATE (x:Service {name:'Bad'})", db_path=seeded_db)
    assert blocked["success"] is False

    ok = run_readonly_cypher("MATCH (s:Service) RETURN s.name AS name ORDER BY name", db_path=seeded_db)
    assert ok["success"] is True
    assert ok["row_count"] == 7

    with EngineeringMemoryAgent(db_path=seeded_db, force_offline=True) as agent:
        r_spof = agent.ask("What are our single points of failure?")
        assert "spof" in r_spof.raw_results

        r_whatif = agent.ask("What if we decouple PaymentService from LedgerDB?")
        assert "whatif" in r_whatif.raw_results

        r_gate = agent.ask("Is it safe to deploy LedgerDB?")
        assert "preflight" in r_gate.raw_results


def test_export_topology_html(seeded_db: Path, tmp_path: Path) -> None:
    out_html = tmp_path / "topology.html"
    res = export_topology_html(db_path=seeded_db, output_path=out_html)
    assert res["success"] is True
    assert out_html.is_file()
    html = out_html.read_text(encoding="utf-8")
    assert "LedgerDB" in html
    assert "APIGateway" in html
    assert "ADR-000" in html
    assert "What-If" in html
