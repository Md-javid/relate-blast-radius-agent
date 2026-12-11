"""Idempotent seeder for the Engineering Blast-Radius & Decision Memory Graph.

Initializes Relate in single-file persistence mode (`./data/engineering_memory.rl`)
and populates Services, Engineers, Incidents, Decisions, and their relationships.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import relate

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "engineering_memory.rl"

SERVICES: list[dict[str, Any]] = [
    {
        "name": "APIGateway",
        "tier": "Tier-0",
        "language": "Go",
        "status": "healthy",
        "sla": "99.99%",
        "open_risk": "Rate-limit burst tuning pending for peak traffic",
        "description": "Edge ingress proxy, TLS termination, JWT verification, and request routing.",
    },
    {
        "name": "AuthService",
        "tier": "Tier-0",
        "language": "Rust",
        "status": "healthy",
        "sla": "99.99%",
        "open_risk": "JWKS rotation telemetry alert threshold not yet calibrated",
        "description": "OAuth2/OIDC token issuer, JWKS key server, and session introspection.",
    },
    {
        "name": "CheckoutService",
        "tier": "Tier-1",
        "language": "TypeScript",
        "status": "healthy",
        "sla": "99.95%",
        "open_risk": "Idempotency key cleanup job lags during flash sales",
        "description": "Order orchestration, cart locking, and payment initiation workflow.",
    },
    {
        "name": "PaymentService",
        "tier": "Tier-0",
        "language": "Go",
        "status": "degraded-watch",
        "sla": "99.99%",
        "open_risk": "Retry storm amplification when LedgerDB lock wait exceeds 2s",
        "description": "Payment capture, PSP gateway integration, and idempotent charge execution.",
    },
    {
        "name": "LedgerDB",
        "tier": "Tier-0",
        "language": "PostgreSQL",
        "status": "degraded-watch",
        "sla": "99.999%",
        "open_risk": "Single-writer connection pool saturation under batch settlement",
        "description": "Double-entry financial ledger store with strict serializable invariants.",
    },
    {
        "name": "WebhookWorker",
        "tier": "Tier-2",
        "language": "Python",
        "status": "healthy",
        "sla": "99.9%",
        "open_risk": "Dead-letter queue replay lacks per-merchant concurrency cap",
        "description": "Asynchronous outbound merchant webhook delivery and DLQ processor.",
    },
    {
        "name": "NotificationService",
        "tier": "Tier-2",
        "language": "Python",
        "status": "healthy",
        "sla": "99.9%",
        "open_risk": "None",
        "description": "Transactional email, SMS, and push receipt dispatch service.",
    },
]

ENGINEERS: list[dict[str, Any]] = [
    {
        "name": "Maya Lin",
        "role": "Staff Platform Engineer",
        "team": "Core Edge & Identity",
        "on_call": "primary",
        "slack": "@maya.lin",
    },
    {
        "name": "Devon Brooks",
        "role": "Principal Payments Architect",
        "team": "Payments & Ledger",
        "on_call": "primary",
        "slack": "@devon.brooks",
    },
    {
        "name": "Priya Nair",
        "role": "Senior Site Reliability Engineer",
        "team": "Storage & Data Infra",
        "on_call": "secondary",
        "slack": "@priya.nair",
    },
    {
        "name": "Carlos Mendez",
        "role": "Senior Backend Engineer",
        "team": "Async Messaging & Comms",
        "on_call": "primary",
        "slack": "@carlos.mendez",
    },
]

INCIDENTS: list[dict[str, Any]] = [
    {
        "id": "INC-2026-014",
        "title": "LedgerDB Connection Pool Exhaustion During Settlement",
        "severity": "SEV-1",
        "date": "2026-02-18",
        "root_cause": (
            "Unbounded long-lived settlement connections exhausted LedgerDB max_connections, "
            "blocking PaymentService writes and cascading 504 timeouts into CheckoutService."
        ),
        "mttr_minutes": 47,
        "status": "resolved",
    },
    {
        "id": "INC-2026-029",
        "title": "AuthService JWKS Cache Stampede",
        "severity": "SEV-1",
        "date": "2026-04-09",
        "root_cause": (
            "Synchronized JWKS TTL expiry across APIGateway edge nodes triggered a thundering herd "
            "against AuthService, causing 503 responses at ingress."
        ),
        "mttr_minutes": 31,
        "status": "resolved",
    },
    {
        "id": "INC-2026-041",
        "title": "PaymentService Retry Storm Amplifying LedgerDB Latency",
        "severity": "SEV-2",
        "date": "2026-06-22",
        "root_cause": (
            "Missing jittered backoff and non-idempotent client retries multiplied write contention "
            "on LedgerDB during a transient PSP slowdown."
        ),
        "mttr_minutes": 62,
        "status": "resolved",
    },
    {
        "id": "INC-2026-053",
        "title": "WebhookWorker DLQ Backlog Starving NotificationService",
        "severity": "SEV-2",
        "date": "2026-09-03",
        "root_cause": (
            "Shared worker queue prioritized failing merchant webhook retries ahead of "
            "NotificationService dispatch jobs, delaying order receipts by 40 minutes."
        ),
        "mttr_minutes": 54,
        "status": "resolved",
    },
]

DECISIONS: list[dict[str, Any]] = [
    {
        "id": "ADR-000",
        "title": "Direct Per-Pod PostgreSQL Connection Pools",
        "rationale": (
            "Initial microservice launch opened direct pools from each service replica to "
            "LedgerDB with static per-pod limits."
        ),
        "status": "superseded",
        "created_at": "2025-11-10",
        "superseded_at": "2026-02-20",
    },
    {
        "id": "ADR-001",
        "title": "Introduce PgBouncer Transaction Pooling in Front of LedgerDB",
        "rationale": (
            "Multiplexes PaymentService and WebhookWorker sessions via transaction pooling to cap "
            "backend PostgreSQL connections under batch settlement spikes."
        ),
        "status": "accepted",
        "created_at": "2026-02-20",
        "superseded_at": "",
    },
    {
        "id": "ADR-002",
        "title": "Staggered Background Refresh for AuthService JWKS Keys",
        "rationale": (
            "Eliminates synchronized edge cache expiration by refreshing JWKS keys in the background "
            "with +/-20% jitter while serving stale-while-revalidate."
        ),
        "status": "accepted",
        "created_at": "2026-04-11",
        "superseded_at": "",
    },
    {
        "id": "ADR-003",
        "title": "Mandatory Idempotency Keys and Exponential Backoff with Jitter",
        "rationale": (
            "Prevents duplicate charges and bounds retry amplification across CheckoutService and "
            "PaymentService during downstream latency spikes."
        ),
        "status": "accepted",
        "created_at": "2026-06-25",
        "superseded_at": "",
    },
    {
        "id": "ADR-004",
        "title": "Isolate WebhookWorker Retry Queues from NotificationService",
        "rationale": (
            "Separates bulk DLQ replay lanes from customer receipt dispatch so merchant endpoint "
            "outages cannot starve NotificationService."
        ),
        "status": "accepted",
        "created_at": "2026-09-05",
        "superseded_at": "",
    },
]

DEPENDS_ON_EDGES: list[dict[str, str]] = [
    {"from": "APIGateway", "to": "AuthService", "criticality": "hard", "protocol": "gRPC"},
    {"from": "APIGateway", "to": "CheckoutService", "criticality": "hard", "protocol": "HTTP/2"},
    {"from": "CheckoutService", "to": "AuthService", "criticality": "hard", "protocol": "gRPC"},
    {"from": "CheckoutService", "to": "PaymentService", "criticality": "hard", "protocol": "gRPC"},
    {"from": "CheckoutService", "to": "NotificationService", "criticality": "soft", "protocol": "AsyncQueue"},
    {"from": "PaymentService", "to": "LedgerDB", "criticality": "hard", "protocol": "SQL/TLS"},
    {"from": "PaymentService", "to": "WebhookWorker", "criticality": "soft", "protocol": "AsyncQueue"},
    {"from": "WebhookWorker", "to": "LedgerDB", "criticality": "hard", "protocol": "SQL/TLS"},
    {"from": "WebhookWorker", "to": "NotificationService", "criticality": "soft", "protocol": "HTTP/2"},
]

OWNS_EDGES: list[dict[str, str]] = [
    {"engineer": "Maya Lin", "service": "APIGateway", "responsibility": "primary-owner"},
    {"engineer": "Maya Lin", "service": "AuthService", "responsibility": "primary-owner"},
    {"engineer": "Devon Brooks", "service": "CheckoutService", "responsibility": "primary-owner"},
    {"engineer": "Devon Brooks", "service": "PaymentService", "responsibility": "primary-owner"},
    {"engineer": "Priya Nair", "service": "LedgerDB", "responsibility": "primary-owner"},
    {"engineer": "Carlos Mendez", "service": "WebhookWorker", "responsibility": "primary-owner"},
    {"engineer": "Carlos Mendez", "service": "NotificationService", "responsibility": "primary-owner"},
]

AFFECTED_EDGES: list[dict[str, str]] = [
    {"incident": "INC-2026-014", "service": "LedgerDB", "impact_level": "direct"},
    {"incident": "INC-2026-014", "service": "PaymentService", "impact_level": "cascading"},
    {"incident": "INC-2026-014", "service": "CheckoutService", "impact_level": "cascading"},
    {"incident": "INC-2026-029", "service": "AuthService", "impact_level": "direct"},
    {"incident": "INC-2026-029", "service": "APIGateway", "impact_level": "cascading"},
    {"incident": "INC-2026-041", "service": "PaymentService", "impact_level": "direct"},
    {"incident": "INC-2026-041", "service": "LedgerDB", "impact_level": "secondary"},
    {"incident": "INC-2026-053", "service": "WebhookWorker", "impact_level": "direct"},
    {"incident": "INC-2026-053", "service": "NotificationService", "impact_level": "cascading"},
]

RESOLVED_EDGES: list[dict[str, str]] = [
    {"decision": "ADR-001", "incident": "INC-2026-014"},
    {"decision": "ADR-002", "incident": "INC-2026-029"},
    {"decision": "ADR-003", "incident": "INC-2026-041"},
    {"decision": "ADR-004", "incident": "INC-2026-053"},
]

IMPACTS_EDGES: list[dict[str, str]] = [
    {"decision": "ADR-000", "service": "LedgerDB"},
    {"decision": "ADR-001", "service": "LedgerDB"},
    {"decision": "ADR-001", "service": "PaymentService"},
    {"decision": "ADR-002", "service": "AuthService"},
    {"decision": "ADR-002", "service": "APIGateway"},
    {"decision": "ADR-003", "service": "PaymentService"},
    {"decision": "ADR-003", "service": "CheckoutService"},
    {"decision": "ADR-004", "service": "WebhookWorker"},
    {"decision": "ADR-004", "service": "NotificationService"},
]

AUTHORED_EDGES: list[dict[str, str]] = [
    {"engineer": "Priya Nair", "decision": "ADR-000"},
    {"engineer": "Priya Nair", "decision": "ADR-001"},
    {"engineer": "Maya Lin", "decision": "ADR-002"},
    {"engineer": "Devon Brooks", "decision": "ADR-003"},
    {"engineer": "Carlos Mendez", "decision": "ADR-004"},
]

SUPERSEDES_EDGES: list[dict[str, str]] = [
    {"newer": "ADR-001", "older": "ADR-000"},
]


def validate_single_file_path(db_path: Path) -> Path:
    """Enforce Relate's single-file `.rl` persistence path requirement."""
    if str(db_path).strip() == ":memory:":
        raise ValueError("In-memory mode (':memory:') is forbidden; pass a '.rl' file path.")
    if db_path.suffix.lower() != ".rl":
        raise ValueError(
            f"Relate single-file persistence requires a '.rl' extension, got: {db_path}"
        )
    return db_path


def seed_database(db_path: Path = DEFAULT_DB_PATH, reset: bool = False) -> dict[str, Any]:
    """Initialize and idempotently seed the single-file Relate graph database."""
    db_path = validate_single_file_path(db_path).resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    if reset and db_path.exists():
        if db_path.is_dir():
            raise IsADirectoryError(f"Expected a single file at {db_path}, found directory.")
        db_path.unlink()

    with relate.connect(str(db_path)) as conn:
        # 1. Schema uniqueness constraints (idempotent)
        constraints = [
            "CREATE CONSTRAINT service_name IF NOT EXISTS FOR (s:Service) REQUIRE s.name IS UNIQUE",
            "CREATE CONSTRAINT engineer_name IF NOT EXISTS FOR (e:Engineer) REQUIRE e.name IS UNIQUE",
            "CREATE CONSTRAINT incident_id IF NOT EXISTS FOR (i:Incident) REQUIRE i.id IS UNIQUE",
            "CREATE CONSTRAINT decision_id IF NOT EXISTS FOR (d:Decision) REQUIRE d.id IS UNIQUE",
        ]
        for stmt in constraints:
            conn.execute(stmt)

        # 2. Seed nodes with MERGE so repeated runs stay idempotent
        conn.execute(
            """
            UNWIND $items AS row
            MERGE (s:Service {name: row.name})
            SET s.tier = row.tier,
                s.language = row.language,
                s.status = row.status,
                s.sla = row.sla,
                s.open_risk = row.open_risk,
                s.description = row.description
            """,
            {"items": SERVICES},
        )

        conn.execute(
            """
            UNWIND $items AS row
            MERGE (e:Engineer {name: row.name})
            SET e.role = row.role,
                e.team = row.team,
                e.on_call = row.on_call,
                e.slack = row.slack
            """,
            {"items": ENGINEERS},
        )

        conn.execute(
            """
            UNWIND $items AS row
            MERGE (i:Incident {id: row.id})
            SET i.title = row.title,
                i.severity = row.severity,
                i.date = row.date,
                i.root_cause = row.root_cause,
                i.mttr_minutes = row.mttr_minutes,
                i.status = row.status
            """,
            {"items": INCIDENTS},
        )

        conn.execute(
            """
            UNWIND $items AS row
            MERGE (d:Decision {id: row.id})
            SET d.title = row.title,
                d.rationale = row.rationale,
                d.status = row.status,
                d.created_at = row.created_at,
                d.superseded_at = row.superseded_at
            """,
            {"items": DECISIONS},
        )

        # 3. Seed relationships with MERGE
        conn.execute(
            """
            UNWIND $edges AS edge
            MATCH (src:Service {name: edge.from}), (dst:Service {name: edge.to})
            MERGE (src)-[r:DEPENDS_ON]->(dst)
            SET r.criticality = edge.criticality,
                r.protocol = edge.protocol
            """,
            {"edges": DEPENDS_ON_EDGES},
        )

        conn.execute(
            """
            UNWIND $edges AS edge
            MATCH (e:Engineer {name: edge.engineer}), (s:Service {name: edge.service})
            MERGE (e)-[r:OWNS]->(s)
            SET r.responsibility = edge.responsibility
            """,
            {"edges": OWNS_EDGES},
        )

        conn.execute(
            """
            UNWIND $edges AS edge
            MATCH (i:Incident {id: edge.incident}), (s:Service {name: edge.service})
            MERGE (i)-[r:AFFECTED]->(s)
            SET r.impact_level = edge.impact_level
            """,
            {"edges": AFFECTED_EDGES},
        )

        conn.execute(
            """
            UNWIND $edges AS edge
            MATCH (d:Decision {id: edge.decision}), (i:Incident {id: edge.incident})
            MERGE (d)-[:RESOLVED]->(i)
            """,
            {"edges": RESOLVED_EDGES},
        )

        conn.execute(
            """
            UNWIND $edges AS edge
            MATCH (d:Decision {id: edge.decision}), (s:Service {name: edge.service})
            MERGE (d)-[:IMPACTS]->(s)
            """,
            {"edges": IMPACTS_EDGES},
        )

        conn.execute(
            """
            UNWIND $edges AS edge
            MATCH (e:Engineer {name: edge.engineer}), (d:Decision {id: edge.decision})
            MERGE (e)-[:AUTHORED]->(d)
            """,
            {"edges": AUTHORED_EDGES},
        )

        conn.execute(
            """
            UNWIND $edges AS edge
            MATCH (newer:Decision {id: edge.newer}), (older:Decision {id: edge.older})
            MERGE (newer)-[:SUPERSEDES]->(older)
            """,
            {"edges": SUPERSEDES_EDGES},
        )

        total_nodes = conn.execute("MATCH (n) RETURN count(n) AS cnt").single()["cnt"]
        total_rels = conn.execute("MATCH ()-[r]->() RETURN count(r) AS cnt").single()["cnt"]

        label_rows = conn.execute(
            """
            MATCH (n)
            UNWIND labels(n) AS label
            RETURN label, count(*) AS cnt
            ORDER BY label
            """
        ).fetchall()

        rel_rows = conn.execute(
            """
            MATCH ()-[r]->()
            RETURN type(r) AS rel_type, count(*) AS cnt
            ORDER BY rel_type
            """
        ).fetchall()

    size_bytes = db_path.stat().st_size
    return {
        "db_path": str(db_path),
        "is_single_file": db_path.is_file(),
        "size_bytes": size_bytes,
        "total_nodes": total_nodes,
        "total_relationships": total_rels,
        "labels": {r["label"]: r["cnt"] for r in label_rows},
        "relationships": {r["rel_type"]: r["cnt"] for r in rel_rows},
    }


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Seed the Relate single-file Engineering Blast-Radius & Decision Memory graph."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="Path to single-file Relate store (.rl). Default: ./data/engineering_memory.rl",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Remove existing .rl database file before seeding.",
    )
    args = parser.parse_args()

    stats = seed_database(db_path=args.db, reset=args.reset)
    kb = stats["size_bytes"] / 1024.0

    print("[OK] Relate Single-File Persistence Seed Complete")
    print(f"  Storage Mode : Single-File (.rl)")
    print(f"  Database File: {stats['db_path']} (regular_file={stats['is_single_file']})")
    print(f"  File Size    : {stats['size_bytes']:,} bytes ({kb:.2f} KB)")
    print(f"  Total Nodes  : {stats['total_nodes']}")
    for label, cnt in stats["labels"].items():
        print(f"    - {label}: {cnt}")
    print(f"  Total Rels   : {stats['total_relationships']}")
    for rel_type, cnt in stats["relationships"].items():
        print(f"    - [:{rel_type}]: {cnt}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
