"""Interactive CLI, CI risk gate, and demo runner for Relate engineering memory."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import relate
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from agent import (
    AgentResponse,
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
from seed import DEFAULT_DB_PATH, validate_single_file_path
from visualizer import DEFAULT_EXPORT_PATH, export_topology_html


def _create_console() -> Console:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    return Console(highlight=False)


console = _create_console()


def _risk_color(level: str) -> str:
    return {
        "CRITICAL": "red",
        "HIGH": "yellow",
        "MEDIUM": "cyan",
        "LOW": "green",
    }.get(level.upper(), "white")


def _render_blast_tables(blast: dict[str, Any]) -> None:
    if not blast.get("found"):
        console.print(f"[red]\\[!][/red] {escape(str(blast.get('error')))}")
        return

    target = blast["target"]
    color = _risk_color(blast["risk_level"])
    console.print(
        f"[bold]{escape(target['name'])}[/bold] ({escape(target['tier'])}) — "
        f"Risk Score: [{color}]{blast['risk_score']}/100 ({escape(blast['risk_level'])})[/{color}] "
        f"| Relate query: {blast['telemetry']['query_ms']} ms"
    )

    if blast["upstream_impacted"]:
        up_table = Table(
            title=f"Upstream Impacted Callers -> {target['name']}",
            box=box.ROUNDED,
            show_lines=False,
        )
        up_table.add_column("Hops", justify="right", style="cyan")
        up_table.add_column("Service", style="bold white")
        up_table.add_column("Tier", style="magenta")
        up_table.add_column("Cascade", style="red")
        up_table.add_column("Cascade Path", style="green")
        up_table.add_column("Owners", style="yellow")
        for row in blast["upstream_impacted"]:
            owners = ", ".join(f"{o['name']} ({o['slack']})" for o in row["owners"]) or "Unassigned"
            up_table.add_row(
                str(row["hops"]),
                escape(row["service"]),
                escape(row["tier"]),
                escape(row["cascade_mode"]),
                escape(" -> ".join(row["path"])),
                escape(owners),
            )
        console.print(up_table)

    if blast["downstream_dependencies"]:
        down_table = Table(
            title=f"Downstream Dependencies <- {target['name']}",
            box=box.ROUNDED,
            show_lines=False,
        )
        down_table.add_column("Hops", justify="right", style="cyan")
        down_table.add_column("Service", style="bold white")
        down_table.add_column("Tier", style="magenta")
        down_table.add_column("Dependency Path", style="blue")
        down_table.add_column("Owners", style="yellow")
        for row in blast["downstream_dependencies"]:
            owners = ", ".join(f"{o['name']} ({o['slack']})" for o in row["owners"]) or "Unassigned"
            down_table.add_row(
                str(row["hops"]),
                escape(row["service"]),
                escape(row["tier"]),
                escape(" -> ".join(row["path"])),
                escape(owners),
            )
        console.print(down_table)

    if blast.get("bus_factor_alerts"):
        for alert in blast["bus_factor_alerts"]:
            console.print(
                f"[yellow][BUS-FACTOR][/yellow] {escape(alert['engineer'])} "
                f"({escape(alert['slack'])}) owns {alert['count']} services in this blast radius: "
                f"{escape(', '.join(alert['owned_in_blast_radius']))}"
            )

    if blast["open_risks"]:
        risk_table = Table(title="Open Risks Across Blast Radius", box=box.SIMPLE)
        risk_table.add_column("Service", style="bold red")
        risk_table.add_column("Scope", style="cyan")
        risk_table.add_column("Open Risk")
        for r in blast["open_risks"]:
            risk_table.add_row(
                escape(r["service"]),
                escape(r["scope"]),
                escape(r["open_risk"]),
            )
        console.print(risk_table)


def _render_history_tables(hist: dict[str, Any]) -> None:
    if not hist.get("found"):
        console.print(f"[red]\\[!][/red] {escape(str(hist.get('error')))}")
        return

    if hist["incidents"]:
        inc_table = Table(
            title=f"Incident Provenance for {hist['target_service']} (+ dependencies)",
            box=box.ROUNDED,
            show_lines=True,
        )
        inc_table.add_column("Incident", style="bold red")
        inc_table.add_column("Sev", style="yellow")
        inc_table.add_column("Affected (Scope)", style="cyan")
        inc_table.add_column("Resolving ADR", style="green")
        inc_table.add_column("Author", style="magenta")
        seen: set[tuple[str, str, str | None]] = set()
        for inc in hist["incidents"]:
            key = (inc["incident_id"], inc["affected_service"], inc.get("decision_id"))
            if key in seen:
                continue
            seen.add(key)
            scope = (
                "direct (0 hops)"
                if inc["dependency_hops"] == 0
                else f"dep ({inc['dependency_hops']} hop)"
            )
            adr_str = (
                f"{inc['decision_id']}: {inc['decision_title']}"
                if inc.get("decision_id")
                else "Pending"
            )
            inc_table.add_row(
                escape(f"{inc['incident_id']} ({inc['date']})\n{inc['title']}"),
                escape(inc["severity"]),
                escape(f"{inc['affected_service']}\n[{scope}]"),
                escape(adr_str),
                escape(inc.get("authored_by") or "-"),
            )
        console.print(inc_table)

    if hist["decisions"]:
        dec_table = Table(
            title=f"Architecture Decisions Impacting {hist['target_service']} Scope",
            box=box.SIMPLE,
        )
        dec_table.add_column("ADR ID", style="bold green")
        dec_table.add_column("Title")
        dec_table.add_column("Impacts", style="cyan")
        dec_table.add_column("Author", style="magenta")
        dec_table.add_column("Status", style="yellow")
        seen_dec: set[tuple[str, str]] = set()
        for dec in hist["decisions"]:
            key = (dec["decision_id"], dec["impacted_service"])
            if key in seen_dec:
                continue
            seen_dec.add(key)
            status_txt = dec["status"]
            if dec.get("superseded_by_id"):
                status_txt = f"{status_txt} -> {dec['superseded_by_id']}"
            dec_table.add_row(
                escape(dec["decision_id"]),
                escape(dec["title"]),
                escape(dec["impacted_service"]),
                escape(dec.get("authored_by") or "Unknown"),
                escape(status_txt),
            )
        console.print(dec_table)


def _render_spof_table(spof: dict[str, Any]) -> None:
    table = Table(
        title=f"Graph-Wide SPOF & Chokepoint Audit ({spof['telemetry']['query_ms']} ms)",
        box=box.ROUNDED,
    )
    table.add_column("Rank", justify="right", style="cyan")
    table.add_column("Service", style="bold white")
    table.add_column("Tier", style="magenta")
    table.add_column("Risk Score", justify="right")
    table.add_column("Hard / Total Up", justify="right", style="yellow")
    table.add_column("Tier-0 Exposed", style="red")
    table.add_column("Owners")

    for idx, item in enumerate(spof["ranked_services"], start=1):
        col = _risk_color(item["risk_level"])
        table.add_row(
            str(idx),
            escape(item["service"]),
            escape(item["tier"]),
            f"[{col}]{item['risk_score']}/100 ({escape(item['risk_level'])})[/{col}]",
            f"{item['hard_upstream_count']} / {item['total_upstream_count']}",
            escape(", ".join(item["tier0_exposed"]) or "-"),
            escape(", ".join(item["owners"]) or "-"),
        )
    console.print(table)


def _render_whatif_panel(whatif: dict[str, Any]) -> None:
    if not whatif.get("success"):
        console.print(f"[red]\\[!][/red] {escape(str(whatif.get('error')))}")
        return

    body = (
        f"Edge Tested : ({escape(whatif['source_service'])})-[:DEPENDS_ON]->({escape(whatif['target_service'])})\n"
        f"Action      : {escape(whatif['action'].upper())} "
        f"(from {escape(whatif['original_edge']['criticality'])}/{escape(whatif['original_edge']['protocol'])})\n"
        f"Risk Delta  : {whatif['risk_score_before']}/100 [{escape(whatif['risk_level_before'])}] -> "
        f"{whatif['risk_score_after']}/100 [{escape(whatif['risk_level_after'])}] ({whatif['risk_delta']:+d})\n"
        f"Hard Cascade: {whatif['hard_upstream_before']} -> {whatif['hard_upstream_after']} "
        f"(spared: {escape(', '.join(whatif['hard_cascade_spared']) or 'None')})\n"
        f"Total Callers Spared: {escape(', '.join(whatif['upstream_spared']) or 'None')}\n"
        f"ACID Rollback Proof : rolled_back={whatif['rolled_back']} | "
        f"verify_edge_intact={whatif['verify_edge_intact']} | store_mutated={whatif['store_mutated']}\n"
        f"Relate Timing       : {whatif['telemetry']['query_ms']} ms"
    )
    console.print(Panel(body, title="Transactional What-If Decoupling Simulator", border_style="yellow"))


def _render_preflight_report(preflight: dict[str, Any]) -> None:
    if not preflight.get("found"):
        console.print(f"[red]\\[!][/red] {escape(str(preflight.get('error')))}")
        return

    verdict = preflight["verdict"]
    v_color = {"BLOCK": "red", "CAUTION": "yellow", "PASS": "green"}.get(verdict, "white")
    waves = preflight["escalation_waves"]

    def _fmt_wave(items: list[dict[str, Any]]) -> str:
        return ", ".join(f"{o['name']} ({o['slack']})" for o in items) or "None"

    body = (
        f"Changed Services : {escape(', '.join(preflight['changed_services']))}\n"
        f"Gate Verdict     : [{v_color}][bold]{escape(verdict)}[/bold][/{v_color}] "
        f"(Peak Risk {preflight['peak_risk_score']}/100 [{escape(preflight['peak_risk_level'])}])\n"
        f"Hard Cascades    : {escape(', '.join(preflight['hard_cascade_services']) or 'None')}\n"
        f"Wave 0 Approvers : {escape(_fmt_wave(waves['wave_0_approvers']))}\n"
        f"Wave 1 Callers   : {escape(_fmt_wave(waves['wave_1_direct_callers']))}\n"
        f"Wave 2 Watch     : {escape(_fmt_wave(waves['wave_2_transitive_watch']))}\n"
        f"Query Latency    : {preflight['telemetry']['query_ms']} ms"
    )
    console.print(Panel(body, title="Pre-Deploy PR Risk Gate", border_style=v_color))

    if preflight["active_adr_guardrails"]:
        g_table = Table(title="Active ADR Guardrails in Change Scope", box=box.SIMPLE)
        g_table.add_column("ADR", style="bold green")
        g_table.add_column("Guardrail")
        g_table.add_column("Services", style="cyan")
        for g in preflight["active_adr_guardrails"]:
            g_table.add_row(
                escape(g["id"]),
                escape(g["title"]),
                escape(", ".join(g["services"])),
            )
        console.print(g_table)


def _render_lineage_table(lineage: dict[str, Any]) -> None:
    if not lineage.get("found"):
        console.print(f"[red]\\[!][/red] {escape(str(lineage.get('error')))}")
        return

    scope = lineage["scope_service"] or "All Services"
    table = Table(
        title=f"Bitemporal Decision Lineage ({scope}) — {lineage['telemetry']['query_ms']} ms",
        box=box.ROUNDED,
        show_lines=True,
    )
    table.add_column("ADR", style="bold cyan")
    table.add_column("Status", style="yellow")
    table.add_column("Date", style="magenta")
    table.add_column("Title")
    table.add_column("Lineage")
    table.add_column("Impacts", style="green")

    for d in lineage["decisions"]:
        rels = []
        if d["supersedes"]:
            rels.append(f"supersedes {', '.join(d['supersedes'])}")
        if d["superseded_by"]:
            rels.append(f"superseded by {', '.join(d['superseded_by'])}")
        if d["resolved_incidents"]:
            rels.append(f"resolved {', '.join(d['resolved_incidents'])}")
        status_col = "dim" if d["status"] == "superseded" else "green"
        table.add_row(
            escape(d["id"]),
            f"[{status_col}]{escape(d['status'])}[/{status_col}]",
            escape(d["created_at"]),
            escape(d["title"]),
            escape("; ".join(rels) or "-"),
            escape(", ".join(d["impacted_services"]) or "-"),
        )
    console.print(table)


def _render_graph_summary(summary: dict[str, Any]) -> None:
    kb = summary["size_bytes"] / 1024.0
    table = Table(title="Relate Single-File Graph Inventory", box=box.ROUNDED)
    table.add_column("Category", style="bold cyan")
    table.add_column("Details")
    table.add_row("Storage Mode", escape(summary["storage_mode"]))
    table.add_row(
        "Database File",
        escape(
            f"{summary['db_path']} (regular_file={summary['is_single_file']}, "
            f"{summary['size_bytes']:,} bytes / {kb:.2f} KB)"
        ),
    )
    table.add_row(
        "Engine Memory & Timing",
        f"{summary['memory_used_bytes']:,} logical bytes | {summary['telemetry']['query_ms']} ms",
    )
    table.add_row(
        f"Nodes ({summary['total_nodes']})",
        escape(", ".join(f"{k}: {v}" for k, v in summary["labels"].items())),
    )
    table.add_row(
        f"Relationships ({summary['total_relationships']})",
        escape(", ".join(f"[:{k}]: {v}" for k, v in summary["relationships"].items())),
    )
    console.print(table)


def _render_response(resp: AgentResponse) -> None:
    if resp.fallback_note:
        console.print(f"[yellow][WARN][/yellow] {escape(resp.fallback_note)}")

    tools_used = ", ".join(
        f"{tc['tool']}({', '.join(f'{k}={v!r}' for k, v in tc['args'].items())})"
        for tc in resp.tool_calls
    ) or "none"

    console.print(
        Panel(
            escape(resp.answer),
            title=f"Agent Response [{escape(resp.mode)}]",
            subtitle=f"Graph tools: {escape(tools_used)}",
            border_style="bright_blue",
        )
    )

    if "blast_radius" in resp.raw_results:
        _render_blast_tables(resp.raw_results["blast_radius"])
    if "history" in resp.raw_results:
        _render_history_tables(resp.raw_results["history"])
    if "spof" in resp.raw_results:
        _render_spof_table(resp.raw_results["spof"])
    if "whatif" in resp.raw_results:
        _render_whatif_panel(resp.raw_results["whatif"])
    if "preflight" in resp.raw_results:
        _render_preflight_report(resp.raw_results["preflight"])
    if "lineage" in resp.raw_results:
        _render_lineage_table(resp.raw_results["lineage"])
    if "summary" in resp.raw_results:
        _render_graph_summary(resp.raw_results["summary"])


def run_demo(db_path: Path, force_offline: bool = False) -> int:
    """Run the 5-step end-to-end demonstration of Relate graph memory and persistence."""
    resolved = validate_single_file_path(db_path).resolve()
    if not resolved.exists():
        console.print(
            f"[red]\\[!][/red] Store not found at {escape(str(resolved))}. Run 'python seed.py' first."
        )
        return 1

    initial_size = resolved.stat().st_size

    with EngineeringMemoryAgent(db_path=resolved, force_offline=force_offline) as agent:
        console.print(
            Panel(
                f"Mode: [bold]{escape(agent.mode)}[/bold]\n"
                f"Persistence: [bold green]Single-File (.rl)[/bold green]\n"
                f"Store Path: {escape(str(resolved))}\n"
                f"Initial File Size: {initial_size:,} bytes ({initial_size / 1024.0:.2f} KB)",
                title="Engineering Blast-Radius & Decision Memory Agent -- Demo",
                border_style="green",
            )
        )

        demo_queries = [
            (
                "Step 1/5: Multi-Hop Blast Radius, Hard/Soft Risk Score & Bus Factor",
                "What is the blast radius if LedgerDB goes down, who owns the affected services, and what are the open risks?",
            ),
            (
                "Step 2/5: Multi-Hop Incident & Decision History",
                "Investigate the incident and decision history for CheckoutService and its dependencies",
            ),
        ]

        for label, prompt in demo_queries:
            console.rule(f"[bold cyan]{label}[/bold cyan]")
            console.print(f"[bold]Question:[/bold] {escape(prompt)}\n")
            resp = agent.ask(prompt)
            _render_response(resp)

        console.rule("[bold cyan]Step 3/5: SPOF Audit & ACID Transactional What-If Simulation[/bold cyan]")
        spof = find_single_points_of_failure(db_path=resolved, conn=agent.conn)
        _render_spof_table(spof)

        whatif = simulate_decoupling(
            "PaymentService",
            "LedgerDB",
            action="soften",
            db_path=resolved,
            conn=agent.conn,
        )
        _render_whatif_panel(whatif)

        console.rule("[bold cyan]Step 4/5: Live Write + Single-File Persistence Verification[/bold cyan]")
        decision_result = record_decision(
            title="Add Adaptive Circuit Breaker for LedgerDB Failover",
            rationale=(
                "Automatically sheds non-critical PaymentService retries when LedgerDB p99 lock "
                "wait exceeds 1500ms, preventing cascading 504s to CheckoutService and APIGateway."
            ),
            engineer_name="Priya Nair",
            service_name="PaymentService",
            status="accepted",
            db_path=resolved,
            conn=agent.conn,
        )
        if not decision_result.get("success"):
            console.print(f"[red]\\[!][/red] Failed to record decision: {escape(str(decision_result))}")
            return 1

        console.print(
            f"[green]\\[OK][/green] Wrote Decision {escape(decision_result['decision_id'])} "
            f"({escape(decision_result['action'])}) -> Author: {escape(decision_result['engineer'])} | "
            f"Service: {escape(decision_result['service'])}"
        )

        console.rule("[bold cyan]Step 5/5: Export Interactive HTML Topology Explorer[/bold cyan]")
        export_info = export_topology_html(
            db_path=resolved,
            output_path=DEFAULT_EXPORT_PATH,
            conn=agent.conn,
        )
        console.print(
            f"[green]\\[OK][/green] Exported offline HTML explorer -> {escape(export_info['output_path'])} "
            f"({export_info['size_bytes']:,} bytes, {export_info['service_count']} services, "
            f"{export_info['edge_count']} edges)"
        )

    # Connection is now closed and checkpointed. Reopen fresh to prove single-file durability.
    console.print("[cyan]\\[i][/cyan] Closed Relate connection; reopening single-file store from disk to verify...")
    with relate.connect(str(resolved)) as verify_conn:
        row = verify_conn.execute(
            """
            MATCH (e:Engineer)-[:AUTHORED]->(d:Decision {id: $id})-[:IMPACTS]->(s:Service)
            RETURN d.id AS id, d.title AS title, d.status AS status,
                   d.created_at AS created_at, e.name AS author, s.name AS service
            """,
            {"id": decision_result["decision_id"]},
        ).single()
        total_decisions = verify_conn.execute(
            "MATCH (d:Decision) RETURN count(d) AS cnt"
        ).single()["cnt"]

    final_size = resolved.stat().st_size
    console.print(
        Panel(
            f"[green]\\[OK] Verified Persisted Node & Edges Across Reopen[/green]\n"
            f"  Decision ID : {escape(row['id'])} ({escape(row['status'])}, {escape(row['created_at'])})\n"
            f"  Title       : {escape(row['title'])}\n"
            f"  Author Edge : ({escape(row['author'])})-[:AUTHORED]->({escape(row['id'])})\n"
            f"  Impact Edge : ({escape(row['id'])})-[:IMPACTS]->({escape(row['service'])})\n"
            f"  Total ADRs  : {total_decisions}\n"
            f"  File on Disk: {escape(str(resolved))} ({final_size:,} bytes / {final_size / 1024.0:.2f} KB)",
            title="Single-File Persistence Proof",
            border_style="green",
        )
    )
    return 0


def _print_help() -> None:
    help_text = (
        "Commands:\n"
        "  <natural language question>       Ask about blast radius, incidents, SPOFs, or ADRs\n"
        "  /blast <Service>                  Multi-hop blast radius & risk score\n"
        "  /history <Service>                Incident & ADR provenance across dependencies\n"
        "  /spof                             Graph-wide SPOF & chokepoint audit\n"
        "  /whatif <Src> <Dst> [remove|soften]  ACID transactional decoupling simulation\n"
        "  /preflight <Svc1,Svc2>            Pre-deploy PR risk gate & escalation waves\n"
        "  /lineage [Service]                Bitemporal ADR lineage (accepted vs superseded)\n"
        "  /record                           Persist a new Decision into the .rl store\n"
        "  /incident                         Persist a new Incident into the .rl store\n"
        "  /export [path.html]               Export interactive HTML topology explorer\n"
        "  /summary                          Graph schema, memory footprint, and sample Cypher\n"
        "  /cypher <READ_ONLY_QUERY>         Execute read-only Cypher directly against Relate\n"
        "  /demo                             Run the 5-step demonstration\n"
        "  /help                             Show this help message\n"
        "  exit | quit                       Checkpoint and close Relate store"
    )
    console.print(Panel(help_text, title="Interactive Commands", border_style="cyan"))


def run_interactive(db_path: Path, force_offline: bool = False) -> int:
    """Start interactive REPL backed by the single-file Relate store."""
    resolved = validate_single_file_path(db_path).resolve()
    if not resolved.exists():
        console.print(
            f"[red]\\[!][/red] Store not found at {escape(str(resolved))}. Run 'python seed.py' first."
        )
        return 1

    with EngineeringMemoryAgent(db_path=resolved, force_offline=force_offline) as agent:
        summary = get_graph_summary(db_path=resolved, conn=agent.conn)
        kb = summary["size_bytes"] / 1024.0
        console.print(
            Panel(
                f"Mode: [bold]{escape(agent.mode)}[/bold] | Store: [green]Single-File (.rl)[/green]\n"
                f"Path: {escape(str(resolved))} ({kb:.2f} KB)\n"
                f"Graph: {summary['total_nodes']} nodes, {summary['total_relationships']} relationships "
                f"({summary['memory_used_bytes']:,} RAM bytes)\n"
                f"Services: {escape(', '.join(s['name'] for s in summary['services']))}\n"
                "Type a question or /help for commands.",
                title="Engineering Blast-Radius & Decision Memory Agent",
                border_style="bright_blue",
            )
        )

        while True:
            try:
                user_input = input("\nrelate-agent> ").strip()
            except (EOFError, KeyboardInterrupt):
                console.print("\n[cyan]\\[i][/cyan] Closing Relate store and exiting.")
                break

            if not user_input:
                continue
            low = user_input.lower()
            if low in {"exit", "quit", "/exit", "/quit"}:
                console.print("[cyan]\\[i][/cyan] Closing Relate store and exiting.")
                break
            if low in {"/help", "help"}:
                _print_help()
                continue
            if low == "/summary":
                s = get_graph_summary(db_path=resolved, conn=agent.conn)
                _render_graph_summary(s)
                console.print("[bold]Sample Cypher Queries:[/bold]")
                for idx, cypher in enumerate(s["sample_cypher"], start=1):
                    console.print(f"  {idx}. {escape(cypher)}")
                continue
            if low.startswith("/blast "):
                svc = user_input.split(" ", 1)[1].strip()
                _render_blast_tables(get_blast_radius(svc, db_path=resolved, conn=agent.conn))
                continue
            if low.startswith("/history "):
                svc = user_input.split(" ", 1)[1].strip()
                _render_history_tables(
                    investigate_service_history(svc, db_path=resolved, conn=agent.conn)
                )
                continue
            if low == "/spof":
                _render_spof_table(find_single_points_of_failure(db_path=resolved, conn=agent.conn))
                continue
            if low.startswith("/whatif "):
                parts = user_input.split()[1:]
                if len(parts) < 2:
                    console.print("[yellow]Usage: /whatif <SourceService> <TargetService> [remove|soften][/yellow]")
                    continue
                act = parts[2] if len(parts) >= 3 else "soften"
                _render_whatif_panel(
                    simulate_decoupling(parts[0], parts[1], action=act, db_path=resolved, conn=agent.conn)
                )
                continue
            if low.startswith("/preflight "):
                svcs = user_input.split(" ", 1)[1].strip()
                _render_preflight_report(assess_change_risk(svcs, db_path=resolved, conn=agent.conn))
                continue
            if low == "/lineage" or low.startswith("/lineage "):
                svc = user_input.split(" ", 1)[1].strip() if " " in user_input else None
                _render_lineage_table(trace_decision_lineage(svc, db_path=resolved, conn=agent.conn))
                continue
            if low == "/record":
                title = input("  Decision title: ").strip()
                rationale = input("  Rationale: ").strip()
                engineer = input("  Authoring engineer: ").strip()
                service = input("  Impacted service: ").strip()
                supersedes = input("  Supersedes ADR ID (optional): ").strip() or None
                res = record_decision(
                    title=title,
                    rationale=rationale,
                    engineer_name=engineer,
                    service_name=service,
                    supersedes_id=supersedes,
                    db_path=resolved,
                    conn=agent.conn,
                )
                if res.get("success"):
                    console.print(
                        f"[green]\\[OK][/green] Persisted {escape(res['decision_id'])} "
                        f"({escape(res['action'])}): {escape(res['title'])} -> {escape(res['service'])} "
                        f"(by {escape(res['engineer'])})"
                    )
                else:
                    console.print(f"[red]\\[!][/red] {escape(str(res.get('error')))}")
                continue
            if low == "/incident":
                title = input("  Incident title: ").strip()
                severity = input("  Severity (SEV-1/SEV-2/SEV-3): ").strip()
                root_cause = input("  Root cause: ").strip()
                services = input("  Impacted service(s), comma-separated: ").strip()
                res = record_incident(
                    title=title,
                    severity=severity,
                    root_cause=root_cause,
                    service_names=services,
                    db_path=resolved,
                    conn=agent.conn,
                )
                if res.get("success"):
                    console.print(
                        f"[green]\\[OK][/green] Persisted {escape(res['incident_id'])} "
                        f"[{escape(res['severity'])}]: {escape(res['title'])} -> "
                        f"{escape(', '.join(res['services']))}"
                    )
                else:
                    console.print(f"[red]\\[!][/red] {escape(str(res.get('error')))}")
                continue
            if low == "/export" or low.startswith("/export "):
                out_arg = user_input.split(" ", 1)[1].strip() if " " in user_input else str(DEFAULT_EXPORT_PATH)
                info = export_topology_html(db_path=resolved, output_path=Path(out_arg), conn=agent.conn)
                console.print(
                    f"[green]\\[OK][/green] Exported {escape(info['output_path'])} "
                    f"({info['size_bytes']:,} bytes)"
                )
                continue
            if low.startswith("/cypher "):
                cypher = user_input.split(" ", 1)[1].strip()
                out = run_readonly_cypher(cypher, db_path=resolved, conn=agent.conn)
                if not out.get("success"):
                    console.print(f"[red]\\[!][/red] {escape(str(out.get('error')))}")
                else:
                    console.print(
                        f"[green]\\[OK][/green] {out['row_count']} row(s) ({out['query_ms']} ms):"
                    )
                    for r in out["rows"]:
                        console.print(f"  {escape(str(r))}")
                continue
            if low == "/demo":
                agent.close()
                run_demo(db_path=resolved, force_offline=force_offline)
                agent.conn = relate.connect(str(resolved))
                continue

            resp = agent.ask(user_input)
            _render_response(resp)

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Engineering Blast-Radius & Decision Memory Agent powered by Relate (.rl single-file)."
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run the 5-step multi-hop, What-If, and persistence verification demo.",
    )
    parser.add_argument(
        "-q",
        "--query",
        type=str,
        default=None,
        help="Run a single natural-language query and exit.",
    )
    parser.add_argument(
        "--spof",
        action="store_true",
        help="Run a graph-wide single-point-of-failure audit and exit.",
    )
    parser.add_argument(
        "--whatif",
        nargs=2,
        metavar=("SOURCE", "TARGET"),
        default=None,
        help="Simulate decoupling SOURCE -> TARGET in an ACID Relate transaction and roll back.",
    )
    parser.add_argument(
        "--action",
        choices=("remove", "soften"),
        default="soften",
        help="Decoupling simulation mode for --whatif (default: soften).",
    )
    parser.add_argument(
        "--preflight",
        type=str,
        default=None,
        help="Run pre-deploy PR risk gate for comma-separated service name(s).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON output for --preflight / --spof / --whatif / --lineage.",
    )
    parser.add_argument(
        "--strict-gate",
        action="store_true",
        help="Exit with code 2 if --preflight returns BLOCK.",
    )
    parser.add_argument(
        "--lineage",
        nargs="?",
        const="",
        default=None,
        metavar="SERVICE",
        help="Trace bitemporal ADR lineage (all services or scoped to SERVICE).",
    )
    parser.add_argument(
        "--export-html",
        nargs="?",
        const=str(DEFAULT_EXPORT_PATH),
        default=None,
        metavar="PATH",
        help="Export offline interactive HTML topology explorer.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="Path to single-file Relate store (.rl). Default: ./data/engineering_memory.rl",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Force built-in local intent router even if an LLM API key is set.",
    )
    args = parser.parse_args()

    resolved = validate_single_file_path(args.db).resolve()

    if args.demo:
        return run_demo(db_path=resolved, force_offline=args.offline)

    if not resolved.exists():
        console.print(
            f"[red]\\[!][/red] Store not found at {escape(str(resolved))}. Run 'python seed.py' first."
        )
        return 1

    if args.spof:
        res = find_single_points_of_failure(db_path=resolved)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            _render_spof_table(res)
        return 0

    if args.whatif:
        src, dst = args.whatif
        res = simulate_decoupling(src, dst, action=args.action, db_path=resolved)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            _render_whatif_panel(res)
        return 0 if res.get("success") else 1

    if args.preflight:
        res = assess_change_risk(args.preflight, db_path=resolved)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            _render_preflight_report(res)
        if not res.get("found"):
            return 1
        if args.strict_gate and res.get("verdict") == "BLOCK":
            return 2
        return 0

    if args.lineage is not None:
        svc = args.lineage.strip() or None
        res = trace_decision_lineage(service_name=svc, db_path=resolved)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            _render_lineage_table(res)
        return 0 if res.get("found") else 1

    if args.export_html is not None:
        res = export_topology_html(db_path=resolved, output_path=Path(args.export_html))
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            console.print(
                f"[green]\\[OK][/green] Exported interactive HTML topology -> {escape(res['output_path'])} "
                f"({res['size_bytes']:,} bytes)"
            )
        return 0

    if args.query:
        with EngineeringMemoryAgent(db_path=resolved, force_offline=args.offline) as agent:
            resp = agent.ask(args.query)
            _render_response(resp)
        return 0

    return run_interactive(db_path=resolved, force_offline=args.offline)


if __name__ == "__main__":
    raise SystemExit(main())
