# Engineering Blast-Radius & Decision Memory

When a migration touches `LedgerDB` on a Thursday afternoon, static architecture docs rarely tell you what breaks three hops upstream, who gets paged at 2 AM, or which incident six months ago forced the current connection-pooling setup.

This tool keeps your microservice topology, ownership, incident timeline, and Architecture Decision Records (ADRs) inside a single embedded **Relate** graph file ([`data/engineering_memory.rl`](data/engineering_memory.rl)) and exposes Cypher-backed risk analysis, counterfactual architecture simulation, and live decision recording from the terminal.

---

## Why a Graph Instead of Wikis or Vector RAG

- **Transitive failure paths are structural, not textual.** Vector search over Markdown docs pulls isolated paragraphs. It cannot distinguish a synchronous *hard* cascade (`APIGateway -> CheckoutService -> PaymentService -> LedgerDB`) from an asynchronous *soft* queue (`CheckoutService -> NotificationService`), or compute who gets paged in Wave 0 vs. Wave 2.
- **Decisions have lineage.** Architecture rules evolve. Tracking `[:SUPERSEDES]` edges between ADRs keeps obsolete policies (`ADR-000`) visibly retired while tying active guardrails (`ADR-001`) back to the exact `SEV-1` incident they closed.
- **Counterfactuals need transactions.** Because Relate runs in-process with ACID transactions, the simulator can remove or soften a dependency inside an uncommitted transaction, recompute the blast radius on the speculative graph, and roll back—leaving `engineering_memory.rl` untouched on disk.

---

## Storage Mode & Persistence

- **Mode:** **Single-File Persistence (`.rl`)** via [`relate-db`](https://relatedb.ai/) (`relate.connect("./data/engineering_memory.rl")`).
- **Committed Store Path:** `./data/engineering_memory.rl`
- **How it works:** Relate packs the superblock, Parquet snapshot, and fsync'd write-ahead log (WAL) into one `.rl` file inside the repo. There is no external database daemon, Docker container, or network port to configure.
- **Safety checks:** `validate_single_file_path()` in `seed.py` and `agent.py` rejects `:memory:` and non-`.rl` paths so writes always land on the `.rl` file and checkpoint cleanly on close.

---

## Graph Model

```mermaid
flowchart LR
  Engineer["Engineer\n(name, role, team, on_call, slack)"]
  Service["Service\n(name, tier, language, status, sla, open_risk)"]
  Incident["Incident\n(id, title, severity, date, root_cause, mttr_minutes)"]
  Decision["Decision\n(id, title, rationale, status, created_at, superseded_at)"]

  Engineer -->|OWNS| Service
  Service -->|DEPENDS_ON| Service
  Incident -->|AFFECTED| Service
  Decision -->|RESOLVED| Incident
  Decision -->|IMPACTS| Service
  Decision -->|SUPERSEDES| Decision
  Engineer -->|AUTHORED| Decision
```

### Seeded Baseline (`python seed.py --reset`)

| Node Label | Key | Seeded Count | Examples |
| --- | --- | --- | --- |
| `Service` | `s.name` | 7 | `APIGateway`, `AuthService`, `CheckoutService`, `PaymentService`, `LedgerDB`, `WebhookWorker`, `NotificationService` |
| `Engineer` | `e.name` | 4 | `Maya Lin`, `Devon Brooks`, `Priya Nair`, `Carlos Mendez` |
| `Incident` | `i.id` | 4 | `INC-2026-014` (`SEV-1`), `INC-2026-029` (`SEV-1`), `INC-2026-041` (`SEV-2`), `INC-2026-053` (`SEV-2`) |
| `Decision` | `d.id` | 5 | `ADR-000` (superseded) -> `ADR-001` .. `ADR-004` (`accepted`) |

Running `python main.py --demo` also persists `ADR-005` (*Add Adaptive Circuit Breaker for LedgerDB Failover*) and re-opens the `.rl` file from disk to verify it survived process checkpointing.

### Example Cypher Queries

```cypher
-- Hard-cascade upstream paths into LedgerDB
MATCH p = (up:Service)-[:DEPENDS_ON*1..6]->(s:Service {name: 'LedgerDB'})
WHERE ALL(r IN relationships(p) WHERE r.criticality = 'hard')
RETURN [n IN nodes(p) | n.name] AS hard_cascade_chain, length(p) AS hops
ORDER BY hops ASC;

-- Bitemporal ADR lineage (active vs. superseded decisions)
MATCH (newer:Decision)-[:SUPERSEDES]->(older:Decision)
RETURN newer.id AS active_adr, newer.title AS current,
       older.id AS retired_adr, older.superseded_at AS retired_on;

-- Incident -> resolving ADR -> authoring engineer provenance
MATCH (e:Engineer)-[:AUTHORED]->(d:Decision)-[:RESOLVED]->(i:Incident)-[:AFFECTED]->(s:Service)
RETURN s.name AS service, i.id AS incident, d.id AS adr, e.name AS author
ORDER BY i.date DESC;
```

---

## Capabilities

1. **Multi-Hop Blast Radius & Bus-Factor Alerts (`get_blast_radius`)**
   Separates synchronous *hard* failure cascades from *soft* async dependencies, calculates a deterministic 0–100 risk score, flags engineers who own multiple services inside the same failure cone, and surfaces open risks along the path.
2. **ACID Transactional What-If Simulator (`simulate_decoupling`)**
   Tests removing or softening `(Source)-[:DEPENDS_ON]->(Target)` inside a Relate `autocommit = False` transaction, recomputes the downstream service's blast radius and risk score on the modified graph, and rolls back in `finally:` so the `.rl` file stays intact.
3. **Graph-Wide SPOF Audit (`find_single_points_of_failure`)**
   Ranks every service in the architecture by blast-radius score, hard upstream fan-in, Tier-0 exposure, and incident history.
4. **Pre-Deploy PR Risk Gate (`assess_change_risk`)**
   Given a list of changed services, returns a `PASS` / `CAUTION` / `BLOCK` verdict, Wave 0 / 1 / 2 escalation lists, and active ADR guardrails. Supports `--json` and `--strict-gate` (exits `2` on `BLOCK`) for CI pipelines.
5. **Bitemporal Decision Lineage (`trace_decision_lineage`, `record_decision`, `record_incident`)**
   Writes new ADRs and incidents directly to `./data/engineering_memory.rl`, optionally superseding older decisions (`[:SUPERSEDES]`) and linking resolved incidents (`[:RESOLVED]`).
6. **Offline HTML Topology Explorer (`visualizer.py`)**
   Exports a zero-dependency interactive SVG graph (`./exports/topology.html`) where clicking a node illuminates its blast cone and clicking any dependency edge simulates decoupling it live in the browser.
7. **Dual-Mode Agent (`EngineeringMemoryAgent`)**
   Uses `GEMINI_API_KEY` or `OPENAI_API_KEY` for natural-language tool-calling when configured, and falls back to a deterministic Cypher intent router (`--offline` or when no API key is present).

---

## Quickstart

### 1. Install Dependencies

Requires Python 3.9+ (tested on Python 3.11).

```bash
pip install -r requirements.txt
```

### 2. Run the 5-Step Demo

Runs multi-hop blast radius & history queries, ranks SPOFs, executes an ACID What-If decoupling simulation (`PaymentService -> LedgerDB`), persists `ADR-005` into `./data/engineering_memory.rl`, reopens the store from disk to verify durability, and exports `./exports/topology.html`:

```bash
python main.py --demo
```

### 3. CLI & CI Commands

```bash
# Rank architectural single points of failure
python main.py --spof

# Test softening PaymentService -> LedgerDB to an async outbox (rolls back via ACID tx)
python main.py --whatif PaymentService LedgerDB --action soften

# CI/CD pre-deploy PR risk gate (exits 2 on BLOCK when --strict-gate is set)
python main.py --preflight LedgerDB --json
python main.py --preflight PaymentService,CheckoutService --strict-gate

# Inspect bitemporal ADR lineage
python main.py --lineage
python main.py --lineage LedgerDB

# Export the standalone interactive HTML explorer
python main.py --export-html exports/topology.html

# Ask a one-off natural-language question
python main.py -q "What breaks if AuthService goes down?"

# Launch the interactive REPL (/blast, /history, /spof, /whatif, /preflight, /lineage, /record, /incident, /export, /cypher)
python main.py
```

### 4. Re-Seed & Run Tests

```bash
# Idempotent seed (safe to run repeatedly)
python seed.py

# Clean rebuild of ./data/engineering_memory.rl
python seed.py --reset

# Run the automated test suite
pytest -v
```

---

## Project Layout

```text
.
├── data/
│   └── engineering_memory.rl   # Single-file Relate graph database (WAL + Parquet snapshot)
├── exports/
│   └── topology.html           # Self-contained interactive HTML topology explorer
├── tests/
│   └── test_graph_agent.py     # Pytest suite (single-file persistence, ACID rollback, gates)
├── agent.py                    # Cypher graph tools, simulator, and dual-mode agent
├── main.py                     # CLI flags, CI risk gate, REPL, and demo runner
├── seed.py                     # Idempotent single-file Relate schema & data seeder
├── visualizer.py               # Offline SVG/HTML topology exporter
├── requirements.txt            # Python dependencies
└── .gitignore                  # Ignores build/env files while tracking ./data/*.rl and ./exports/*.html
```
