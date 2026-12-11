"""Self-contained interactive HTML topology explorer exported from the Relate graph."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import relate

from agent import (
    _open_store,
    find_single_points_of_failure,
    get_graph_summary,
    investigate_service_history,
    trace_decision_lineage,
)
from seed import DEFAULT_DB_PATH

DEFAULT_EXPORT_PATH = Path(__file__).resolve().parent / "exports" / "topology.html"

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Engineering Blast-Radius &amp; Decision Memory Explorer</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;500;600;700&family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet" />
  <style>
    :root {
      --bg: #050506;
      --ink: #f4f4f5;
      --ink-2: #d4d4d8;
      --muted: #9a9aa1;
      --muted-2: #62626a;

      --glass-fill: linear-gradient(160deg, rgba(255, 255, 255, 0.10), rgba(255, 255, 255, 0.025));
      --glass-border: rgba(255, 255, 255, 0.12);
      --glass-hair: rgba(255, 255, 255, 0.075);
      --glass-shadow:
        inset 0 1px 0 rgba(255, 255, 255, 0.22),
        inset 0 -1px 0 rgba(255, 255, 255, 0.04),
        0 28px 70px -28px rgba(0, 0, 0, 0.85);

      /* Monochrome semantics: brightness + dash pattern instead of hue */
      --hard: #ffffff;
      --soft: #bdbdc4;
      --down: #85858f;

      --display: "Space Grotesk", "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      --sans: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      --mono: "JetBrains Mono", "Cascadia Code", "Fira Code", ui-monospace, monospace;
      --ease: cubic-bezier(0.16, 1, 0.3, 1);
    }

    * { box-sizing: border-box; }

    html { background: var(--bg); }

    body {
      margin: 0;
      position: relative;
      background:
        radial-gradient(1100px 560px at 18% -8%, rgba(255, 255, 255, 0.055), transparent 70%),
        var(--bg);
      color: var(--ink);
      font-family: var(--sans);
      font-size: 14px;
      line-height: 1.5;
      min-height: 100vh;
      display: flex;
      flex-direction: column;
      -webkit-font-smoothing: antialiased;
    }

    ::selection { background: rgba(255, 255, 255, 0.28); color: #fff; }

    ::-webkit-scrollbar { width: 9px; height: 9px; }
    ::-webkit-scrollbar-track { background: transparent; }
    ::-webkit-scrollbar-thumb { background: rgba(255, 255, 255, 0.13); border-radius: 99px; }
    ::-webkit-scrollbar-thumb:hover { background: rgba(255, 255, 255, 0.22); }

    :focus-visible { outline: 2px solid rgba(255, 255, 255, 0.7); outline-offset: 2px; }

    .mono {
      font-family: var(--mono);
      font-variant-numeric: tabular-nums;
    }

    /* ---------- Liquid ambient background ---------- */
    .ambient {
      position: fixed;
      inset: 0;
      z-index: 0;
      overflow: hidden;
      pointer-events: none;
    }
    .blob {
      position: absolute;
      filter: blur(90px);
      will-change: transform, border-radius;
    }
    .blob.b1 {
      top: -9rem; left: -8rem; width: 36rem; height: 36rem;
      background: rgba(255, 255, 255, 0.16);
      border-radius: 60% 40% 30% 70% / 60% 30% 70% 40%;
      animation: drift1 26s ease-in-out infinite;
    }
    .blob.b2 {
      top: 30%; right: -10rem; width: 42rem; height: 42rem;
      background: rgba(190, 190, 200, 0.11);
      border-radius: 40% 60% 70% 30% / 40% 50% 60% 50%;
      animation: drift2 32s ease-in-out infinite;
    }
    .blob.b3 {
      bottom: -10rem; left: 28%; width: 38rem; height: 38rem;
      background: rgba(255, 255, 255, 0.10);
      border-radius: 50% 50% 40% 60% / 30% 60% 40% 70%;
      animation: drift3 29s ease-in-out infinite;
    }
    @keyframes drift1 {
      0%, 100% { transform: translate(0, 0) scale(1); border-radius: 60% 40% 30% 70% / 60% 30% 70% 40%; }
      33% { transform: translate(4%, 6%) scale(1.08); border-radius: 30% 60% 70% 40% / 50% 60% 30% 60%; }
      66% { transform: translate(-3%, -4%) scale(0.96); border-radius: 50% 50% 40% 60% / 40% 50% 60% 50%; }
    }
    @keyframes drift2 {
      0%, 100% { transform: translate(0, 0) scale(1); border-radius: 40% 60% 70% 30% / 40% 50% 60% 50%; }
      50% { transform: translate(-6%, 5%) scale(1.1); border-radius: 60% 40% 30% 70% / 60% 30% 70% 40%; }
    }
    @keyframes drift3 {
      0%, 100% { transform: translate(0, 0) scale(1); border-radius: 50% 50% 40% 60% / 30% 60% 40% 70%; }
      40% { transform: translate(5%, -5%) scale(0.94); border-radius: 30% 70% 60% 40% / 60% 40% 60% 40%; }
      70% { transform: translate(-4%, 3%) scale(1.05); border-radius: 60% 40% 50% 50% / 50% 60% 40% 50%; }
    }

    /* ---------- Liquid glass surfaces ---------- */
    .topbar,
    .canvas-pane,
    .inspector {
      background: var(--glass-fill);
      border: 1px solid var(--glass-border);
      box-shadow: var(--glass-shadow);
      -webkit-backdrop-filter: blur(22px) saturate(140%);
      backdrop-filter: blur(22px) saturate(140%);
    }

    .topbar {
      position: relative;
      z-index: 2;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      margin: 16px 20px 14px;
      padding: 14px 22px;
      border-radius: 26px;
      flex-wrap: wrap;
    }

    .brand {
      display: flex;
      flex-direction: column;
      gap: 2px;
    }

    .brand h1 {
      margin: 0;
      font-family: var(--display);
      font-size: 17px;
      font-weight: 600;
      letter-spacing: -0.02em;
      color: var(--ink);
    }

    .brand .sub {
      font-size: 11.5px;
      color: var(--muted);
    }

    .metrics-strip {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }

    .pill {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 6px 14px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.05);
      border: 1px solid var(--glass-hair);
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.12);
      font-size: 12px;
      color: var(--ink);
    }

    .pill .k { color: var(--muted); }

    .btn {
      appearance: none;
      background: rgba(255, 255, 255, 0.08);
      color: var(--ink);
      border: 1px solid rgba(255, 255, 255, 0.16);
      border-radius: 999px;
      padding: 7px 16px;
      font-family: var(--sans);
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.2);
      transition: background 400ms var(--ease), border-color 400ms var(--ease), transform 400ms var(--ease);
    }

    .btn:hover {
      background: rgba(255, 255, 255, 0.16);
      border-color: rgba(255, 255, 255, 0.34);
    }
    .btn:active { transform: scale(0.97); }
    .btn { white-space: nowrap; flex-shrink: 0; }

    .workspace {
      position: relative;
      z-index: 1;
      flex: 1;
      display: grid;
      grid-template-columns: minmax(0, 1.45fr) minmax(340px, 0.95fr);
      gap: 16px;
      padding: 0 20px 20px;
      min-height: 0;
    }

    @media (max-width: 1020px) {
      .workspace { grid-template-columns: 1fr; }
      .inspector { position: static !important; max-height: none !important; }
    }

    .canvas-pane {
      display: flex;
      flex-direction: column;
      border-radius: 30px;
      overflow: hidden;
      min-width: 0;
    }

    .canvas-toolbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 14px 22px;
      border-bottom: 1px solid var(--glass-hair);
      flex-wrap: wrap;
    }

    .legend {
      display: flex;
      align-items: center;
      gap: 16px;
      flex-wrap: wrap;
      font-size: 12px;
      color: var(--muted);
    }

    .legend-item {
      display: inline-flex;
      align-items: center;
      gap: 7px;
    }

    .swatch {
      width: 10px;
      height: 10px;
      border-radius: 999px;
      display: inline-block;
    }
    .sw-hard { background: var(--hard); box-shadow: 0 0 10px rgba(255, 255, 255, 0.55); }
    .sw-soft { background: transparent; border: 1.5px dashed var(--soft); }
    .sw-down { background: var(--down); }

    .whatif-banner {
      display: none;
      margin: 14px 22px 0;
      padding: 11px 16px;
      border-radius: 16px;
      background: rgba(255, 255, 255, 0.08);
      border: 1px solid rgba(255, 255, 255, 0.28);
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.18);
      color: var(--ink);
      font-size: 12.5px;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
    }

    .whatif-banner.active { display: flex; }

    .svg-wrap {
      flex: 1;
      padding: 18px;
      overflow: auto;
      display: flex;
      align-items: center;
      justify-content: center;
    }

    svg#topology-svg {
      width: 100%;
      max-width: 960px;
      height: auto;
      min-height: 480px;
      user-select: none;
    }

    /* ---------- Edges ---------- */
    .edge-group { cursor: pointer; }
    .edge-line {
      fill: none;
      stroke-width: 2;
      stroke-linecap: round;
      transition: stroke 600ms var(--ease), opacity 600ms var(--ease), stroke-width 600ms var(--ease);
    }
    .edge-group:hover .edge-line { stroke-width: 3; }
    .edge-hit {
      fill: none;
      stroke: transparent;
      stroke-width: 14;
    }
    .edge-label-bg {
      fill: rgba(8, 8, 10, 0.82);
      stroke: rgba(255, 255, 255, 0.14);
      stroke-width: 1;
      rx: 9;
    }
    .edge-label {
      fill: var(--muted);
      font-family: var(--mono);
      font-size: 10px;
      text-anchor: middle;
      dominant-baseline: central;
      pointer-events: none;
    }
    .edge-decoupled .edge-line {
      stroke: #5a5a63 !important;
      stroke-dasharray: 3 6;
      opacity: 0.4;
    }
    .edge-decoupled .edge-label {
      text-decoration: line-through;
      fill: var(--ink);
    }

    /* ---------- Nodes (glass tiles) ---------- */
    .node-card {
      cursor: pointer;
      transition: opacity 600ms var(--ease), filter 600ms var(--ease);
      filter: drop-shadow(0 10px 18px rgba(0, 0, 0, 0.55));
    }
    .node-card text:not(.mono) { font-family: var(--display); letter-spacing: -0.01em; }
    .node-rect {
      fill: url(#glass-grad);
      stroke: rgba(255, 255, 255, 0.16);
      stroke-width: 1.2;
      rx: 18;
      transition: stroke 600ms var(--ease), fill 600ms var(--ease), stroke-width 600ms var(--ease);
    }
    .node-card:hover .node-rect {
      fill: url(#glass-grad-hi);
      stroke: rgba(255, 255, 255, 0.45);
    }
    .node-selected { filter: drop-shadow(0 0 16px rgba(255, 255, 255, 0.28)) drop-shadow(0 10px 18px rgba(0, 0, 0, 0.55)); }
    .node-selected .node-rect {
      fill: url(#glass-grad-sel);
      stroke: #ffffff;
      stroke-width: 2;
    }
    .node-upstream-hard .node-rect {
      fill: url(#glass-grad-hi);
      stroke: var(--hard);
      stroke-width: 1.8;
    }
    .node-upstream-soft .node-rect {
      stroke: var(--soft);
      stroke-width: 1.5;
      stroke-dasharray: 5 4;
    }
    .node-downstream .node-rect {
      stroke: var(--down);
      stroke-width: 1.5;
    }
    .node-dimmed { opacity: 0.3; }

    /* ---------- Inspector ---------- */
    .inspector {
      position: sticky;
      top: 16px;
      align-self: start;
      max-height: calc(100vh - 32px);
      border-radius: 30px;
      padding: 20px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 18px;
    }

    .section-title {
      margin: 0 0 9px;
      font-family: var(--display);
      font-size: 13px;
      font-weight: 500;
      letter-spacing: -0.01em;
      color: var(--muted);
    }

    .card {
      background: rgba(255, 255, 255, 0.04);
      border: 1px solid var(--glass-hair);
      border-radius: 20px;
      padding: 16px 18px;
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.12);
    }

    .svc-header {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 10px;
    }

    .svc-name {
      margin: 0;
      font-family: var(--display);
      font-size: 21px;
      font-weight: 600;
      letter-spacing: -0.02em;
    }

    .badge {
      display: inline-flex;
      align-items: center;
      padding: 2px 10px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 600;
      border: 1px solid transparent;
      white-space: nowrap;
    }
    .badge-critical { background: #f4f4f5; color: #0a0a0b; border-color: #f4f4f5; font-weight: 700; }
    .badge-high { background: rgba(255, 255, 255, 0.16); color: #ffffff; border-color: rgba(255, 255, 255, 0.5); }
    .badge-medium { background: rgba(255, 255, 255, 0.07); color: var(--ink-2); border-color: rgba(255, 255, 255, 0.26); }
    .badge-low { background: transparent; color: var(--muted); border-color: rgba(255, 255, 255, 0.16); }
    .badge-superseded { background: transparent; color: var(--muted-2); border-color: rgba(255, 255, 255, 0.1); text-decoration: line-through; }

    .kv-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 10px;
      margin-top: 12px;
      font-size: 12.5px;
    }
    .kv-item .k { color: var(--muted); font-size: 11px; display: block; }

    .list-stack {
      display: flex;
      flex-direction: column;
      gap: 8px;
    }

    .list-row {
      padding: 10px 13px;
      border-radius: 14px;
      background: rgba(255, 255, 255, 0.035);
      border: 1px solid var(--glass-hair);
      font-size: 12.5px;
      transition: background 400ms var(--ease), border-color 400ms var(--ease);
    }
    .list-row:hover {
      background: rgba(255, 255, 255, 0.07);
      border-color: rgba(255, 255, 255, 0.16);
    }

    .list-row .meta {
      font-size: 11.5px;
      color: var(--muted);
      margin-top: 2px;
    }

    .spof-bar {
      height: 5px;
      background: rgba(255, 255, 255, 0.08);
      border-radius: 999px;
      overflow: hidden;
      margin-top: 7px;
    }
    .spof-bar > span {
      display: block;
      height: 100%;
      border-radius: 999px;
      transition: width 800ms var(--ease);
    }

    @media (prefers-reduced-motion: reduce) {
      .blob { animation: none; }
      * { transition-duration: 0.01ms !important; }
    }
  </style>
</head>
<body>
  <div class="ambient" aria-hidden="true">
    <i class="blob b1"></i><i class="blob b2"></i><i class="blob b3"></i>
  </div>

  <header class="topbar">
    <div class="brand">
      <h1>Engineering Blast-Radius &amp; Decision Memory</h1>
      <div class="sub mono" id="store-meta"></div>
    </div>
    <div class="metrics-strip">
      <div class="pill"><span class="k">Nodes</span> <strong class="mono" id="stat-nodes">-</strong></div>
      <div class="pill"><span class="k">Edges</span> <strong class="mono" id="stat-edges">-</strong></div>
      <div class="pill"><span class="k">Top SPOF</span> <strong class="mono" id="stat-spof">-</strong></div>
      <button class="btn" id="reset-btn" type="button">Reset Topology</button>
    </div>
  </header>

  <main class="workspace">
    <section class="canvas-pane">
      <div class="canvas-toolbar">
        <div class="legend">
          <span class="legend-item"><span class="swatch sw-hard"></span> Hard Blast Caller</span>
          <span class="legend-item"><span class="swatch sw-soft"></span> Soft Caller / Degraded</span>
          <span class="legend-item"><span class="swatch sw-down"></span> Downstream Dependency</span>
          <span class="legend-item"><span class="mono">solid</span> = hard edge &middot; <span class="mono">dashed</span> = soft edge</span>
        </div>
        <div class="sub" style="font-size: 12px; color: var(--muted);">
          Click a node to trace blast radius &middot; Click an edge to toggle What-If decoupling
        </div>
      </div>

      <div class="whatif-banner" id="whatif-banner">
        <span id="whatif-text"></span>
        <button class="btn" id="clear-edges-btn" type="button">Restore Edges</button>
      </div>

      <div class="svg-wrap">
        <svg id="topology-svg" viewBox="0 0 920 500" xmlns="http://www.w3.org/2000/svg">
          <defs>
            <marker id="arrow-default" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#5a5a63" />
            </marker>
            <marker id="arrow-hard" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#ffffff" />
            </marker>
            <marker id="arrow-soft" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#bdbdc4" />
            </marker>
            <marker id="arrow-down" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#85858f" />
            </marker>
            <linearGradient id="glass-grad" x1="0" y1="0" x2="0.35" y2="1">
              <stop offset="0" stop-color="#ffffff" stop-opacity="0.13" />
              <stop offset="1" stop-color="#ffffff" stop-opacity="0.03" />
            </linearGradient>
            <linearGradient id="glass-grad-hi" x1="0" y1="0" x2="0.35" y2="1">
              <stop offset="0" stop-color="#ffffff" stop-opacity="0.2" />
              <stop offset="1" stop-color="#ffffff" stop-opacity="0.06" />
            </linearGradient>
            <linearGradient id="glass-grad-sel" x1="0" y1="0" x2="0.35" y2="1">
              <stop offset="0" stop-color="#ffffff" stop-opacity="0.32" />
              <stop offset="1" stop-color="#ffffff" stop-opacity="0.1" />
            </linearGradient>
          </defs>
          <g id="layer-edges"></g>
          <g id="layer-nodes"></g>
        </svg>
      </div>
    </section>

    <aside class="inspector" id="inspector"></aside>
  </main>

  <script>
    const GRAPH = __GRAPH_JSON__;

    const DEFAULT_POS = {
      APIGateway:          { x: 40,  y: 135 },
      AuthService:         { x: 280, y: 45  },
      CheckoutService:     { x: 280, y: 225 },
      PaymentService:      { x: 520, y: 165 },
      WebhookWorker:       { x: 520, y: 335 },
      LedgerDB:            { x: 740, y: 120 },
      NotificationService: { x: 740, y: 335 },
    };

    const NODE_W = 152;
    const NODE_H = 74;

    const state = {
      selectedService: GRAPH.top_spof || (GRAPH.services[0] && GRAPH.services[0].name) || null,
      decoupledEdges: new Set(),
    };

    function edgeKey(e) {
      return `${e.source}->${e.target}`;
    }

    function riskClass(level) {
      return `badge-${(level || "low").toLowerCase()}`;
    }

    function riskColor(score) {
      if (score >= 80) return "#ffffff";
      if (score >= 55) return "#d4d4d8";
      if (score >= 30) return "#9a9aa1";
      return "#62626a";
    }

    function nodePosition(name, idx) {
      if (DEFAULT_POS[name]) return DEFAULT_POS[name];
      const col = idx % 4;
      const row = Math.floor(idx / 4);
      return { x: 40 + col * 225, y: 40 + row * 120 };
    }

    function computeReachability(targetName, ignoreDecoupled = true) {
      const upstream = new Map(); // svc -> { hops, hardOnly }
      const downstream = new Map(); // svc -> hops

      const activeEdges = GRAPH.edges.filter(
        (e) => !ignoreDecoupled || !state.decoupledEdges.has(edgeKey(e))
      );

      // BFS upstream
      const upQueue = [{ name: targetName, hops: 0, hardOnly: true }];
      while (upQueue.length > 0) {
        const cur = upQueue.shift();
        for (const e of activeEdges) {
          if (e.target !== cur.name) continue;
          const nextHard = cur.hardOnly && e.criticality === "hard";
          const nextHops = cur.hops + 1;
          const prev = upstream.get(e.source);
          if (!prev || nextHops < prev.hops || (!prev.hardOnly && nextHard)) {
            upstream.set(e.source, {
              hops: prev ? Math.min(prev.hops, nextHops) : nextHops,
              hardOnly: prev ? (prev.hardOnly || nextHard) : nextHard,
            });
            upQueue.push({ name: e.source, hops: nextHops, hardOnly: nextHard });
          }
        }
      }

      // BFS downstream
      const downQueue = [{ name: targetName, hops: 0 }];
      while (downQueue.length > 0) {
        const cur = downQueue.shift();
        for (const e of activeEdges) {
          if (e.source !== cur.name) continue;
          const nextHops = cur.hops + 1;
          if (!downstream.has(e.target) || nextHops < downstream.get(e.target)) {
            downstream.set(e.target, nextHops);
            downQueue.push({ name: e.target, hops: nextHops });
          }
        }
      }

      return { upstream, downstream, activeEdges };
    }

    function renderTopbar() {
      document.getElementById("store-meta").textContent =
        `${GRAPH.storage_mode} | ${GRAPH.db_path} (${(GRAPH.size_bytes / 1024).toFixed(2)} KB)`;
      document.getElementById("stat-nodes").textContent = GRAPH.total_nodes;
      document.getElementById("stat-edges").textContent = GRAPH.total_relationships;
      document.getElementById("stat-spof").textContent =
        GRAPH.top_spof ? `${GRAPH.top_spof} (${GRAPH.services_by_name[GRAPH.top_spof].risk_score}/100)` : "-";
    }

    function renderGraph() {
      const edgeLayer = document.getElementById("layer-edges");
      const nodeLayer = document.getElementById("layer-nodes");
      edgeLayer.innerHTML = "";
      nodeLayer.innerHTML = "";

      const posMap = {};
      GRAPH.services.forEach((s, i) => { posMap[s.name] = nodePosition(s.name, i); });

      const sel = state.selectedService;
      const reach = sel ? computeReachability(sel, true) : { upstream: new Map(), downstream: new Map(), activeEdges: GRAPH.edges };
      const baseline = sel ? computeReachability(sel, false) : reach;

      // What-if banner update
      const banner = document.getElementById("whatif-banner");
      if (state.decoupledEdges.size > 0 && sel) {
        const spared = [...baseline.upstream.keys()].filter((k) => !reach.upstream.has(k));
        banner.classList.add("active");
        document.getElementById("whatif-text").innerHTML =
          `<strong>What-If Active:</strong> ${state.decoupledEdges.size} edge(s) decoupled (` +
          `${[...state.decoupledEdges].join(", ")}). Upstream callers on <span class="mono">${sel}</span>: ` +
          `<span class="mono">${baseline.upstream.size} &rarr; ${reach.upstream.size}</span>` +
          (spared.length ? ` (spared: <span class="mono">${spared.join(", ")}</span>)` : "");
      } else {
        banner.classList.remove("active");
      }

      // Draw edges
      for (const e of GRAPH.edges) {
        const p1 = posMap[e.source];
        const p2 = posMap[e.target];
        if (!p1 || !p2) continue;

        const x1 = p1.x + NODE_W;
        const y1 = p1.y + NODE_H / 2;
        const x2 = p2.x;
        const y2 = p2.y + NODE_H / 2;
        const dx = Math.max(40, Math.abs(x2 - x1) * 0.45);
        const pathD = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;

        const mx = (x1 + x2) / 2;
        const my = (y1 + y2) / 2 - 8;

        const key = edgeKey(e);
        const isDecoupled = state.decoupledEdges.has(key);

        let stroke = "#5a5a63";
        let marker = "url(#arrow-default)";
        let opacity = 0.72;

        if (!isDecoupled && sel) {
          const srcInUp = e.source === sel || reach.upstream.has(e.source);
          const dstInUp = e.target === sel || reach.upstream.has(e.target);
          const srcInDown = e.source === sel || reach.downstream.has(e.source);
          const dstInDown = reach.downstream.has(e.target);

          if (srcInUp && dstInUp && e.source !== sel) {
            const upInfo = reach.upstream.get(e.source);
            if (upInfo && upInfo.hardOnly && e.criticality === "hard") {
              stroke = "#ffffff";
              marker = "url(#arrow-hard)";
            } else {
              stroke = "#bdbdc4";
              marker = "url(#arrow-soft)";
            }
            opacity = 1;
          } else if (srcInDown && dstInDown) {
            stroke = "#85858f";
            marker = "url(#arrow-down)";
            opacity = 0.95;
          } else {
            opacity = 0.22;
          }
        }

        const g = document.createElementNS("http://www.w3.org/2000/svg", "g");
        g.setAttribute("class", `edge-group ${isDecoupled ? "edge-decoupled" : ""}`);
        g.addEventListener("click", (ev) => {
          ev.stopPropagation();
          if (state.decoupledEdges.has(key)) state.decoupledEdges.delete(key);
          else state.decoupledEdges.add(key);
          renderGraph();
          renderInspector();
        });

        const hit = document.createElementNS("http://www.w3.org/2000/svg", "path");
        hit.setAttribute("class", "edge-hit");
        hit.setAttribute("d", pathD);

        const line = document.createElementNS("http://www.w3.org/2000/svg", "path");
        line.setAttribute("class", "edge-line");
        line.setAttribute("d", pathD);
        line.setAttribute("stroke", stroke);
        line.setAttribute("opacity", String(opacity));
        line.setAttribute("marker-end", marker);
        if (e.criticality === "soft") line.setAttribute("stroke-dasharray", "6 4");

        const pillW = e.protocol.length * 6.5 + 14;
        const bg = document.createElementNS("http://www.w3.org/2000/svg", "rect");
        bg.setAttribute("class", "edge-label-bg");
        bg.setAttribute("x", String(mx - pillW / 2));
        bg.setAttribute("y", String(my - 9));
        bg.setAttribute("width", String(pillW));
        bg.setAttribute("height", "18");

        const lbl = document.createElementNS("http://www.w3.org/2000/svg", "text");
        lbl.setAttribute("class", "edge-label");
        lbl.setAttribute("x", String(mx));
        lbl.setAttribute("y", String(my));
        lbl.textContent = isDecoupled ? `OFF:${e.protocol}` : e.protocol;

        g.appendChild(hit);
        g.appendChild(line);
        g.appendChild(bg);
        g.appendChild(lbl);
        edgeLayer.appendChild(g);
      }

      // Draw nodes
      GRAPH.services.forEach((s, idx) => {
        const pos = posMap[s.name];
        const g = document.createElementNS("http://www.w3.org/2000/svg", "g");

        let cls = "node-card";
        if (s.name === sel) cls += " node-selected";
        else if (reach.upstream.has(s.name)) {
          cls += reach.upstream.get(s.name).hardOnly ? " node-upstream-hard" : " node-upstream-soft";
        } else if (reach.downstream.has(s.name)) {
          cls += " node-downstream";
        } else if (sel) {
          cls += " node-dimmed";
        }

        g.setAttribute("class", cls);
        g.setAttribute("transform", `translate(${pos.x}, ${pos.y})`);
        g.addEventListener("click", () => {
          state.selectedService = s.name;
          renderGraph();
          renderInspector();
        });

        const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
        rect.setAttribute("class", "node-rect");
        rect.setAttribute("width", String(NODE_W));
        rect.setAttribute("height", String(NODE_H));

        const statusDot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
        statusDot.setAttribute("cx", "14");
        statusDot.setAttribute("cy", "18");
        statusDot.setAttribute("r", "4.5");
        statusDot.setAttribute("fill", s.status === "healthy" ? "#f4f4f5" : "#62626a");

        const title = document.createElementNS("http://www.w3.org/2000/svg", "text");
        title.setAttribute("x", "25");
        title.setAttribute("y", "22");
        title.setAttribute("fill", "#f4f4f5");
        title.setAttribute("font-size", "12.5");
        title.setAttribute("font-weight", "650");
        title.textContent = s.name;

        const meta = document.createElementNS("http://www.w3.org/2000/svg", "text");
        meta.setAttribute("x", "14");
        meta.setAttribute("y", "41");
        meta.setAttribute("fill", "#9a9aa1");
        meta.setAttribute("font-size", "11");
        meta.setAttribute("class", "mono");
        meta.textContent = `${s.tier} · ${s.language}`;

        const riskTxt = document.createElementNS("http://www.w3.org/2000/svg", "text");
        riskTxt.setAttribute("x", "14");
        riskTxt.setAttribute("y", "60");
        riskTxt.setAttribute("fill", riskColor(s.risk_score));
        riskTxt.setAttribute("font-size", "11");
        riskTxt.setAttribute("font-weight", "600");
        riskTxt.setAttribute("class", "mono");
        riskTxt.textContent = `Risk ${s.risk_score}/100`;

        g.appendChild(rect);
        g.appendChild(statusDot);
        g.appendChild(title);
        g.appendChild(meta);
        g.appendChild(riskTxt);
        nodeLayer.appendChild(g);
      });
    }

    function escapeHtml(text) {
      return String(text ?? "")
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;");
    }

    function renderInspector() {
      const panel = document.getElementById("inspector");
      const s = GRAPH.services_by_name[state.selectedService];
      if (!s) {
        panel.innerHTML = `<div class="card">Select a service node to inspect.</div>`;
        return;
      }

      const reach = computeReachability(s.name, true);
      const upList = [...reach.upstream.entries()]
        .sort((a, b) => a[1].hops - b[1].hops)
        .map(([name, info]) =>
          `<div class="list-row">
            <strong>${escapeHtml(name)}</strong>
            <span class="mono" style="float:right; color:${info.hardOnly ? "#ffffff" : "#bdbdc4"}">
              ${info.hops} hop · ${info.hardOnly ? "hard" : "soft"}
            </span>
          </div>`
        ).join("");

      const ownersHtml = (s.owners || []).map((o) =>
        `<div class="list-row">
          <strong>${escapeHtml(o.name)}</strong> <span class="mono" style="color:var(--ink-2)">${escapeHtml(o.slack)}</span>
          <div class="meta">${escapeHtml(o.role)} · ${escapeHtml(o.team)} (${escapeHtml(o.on_call)})</div>
        </div>`
      ).join("") || `<div class="list-row">No assigned owners</div>`;

      const incHtml = (s.incidents || []).map((inc) =>
        `<div class="list-row">
          <strong>${escapeHtml(inc.incident_id)}</strong>
          <span class="badge badge-critical" style="margin-left:6px">${escapeHtml(inc.severity)}</span>
          <span class="mono" style="float:right; color:var(--muted)">${escapeHtml(inc.date)}</span>
          <div style="margin-top:4px">${escapeHtml(inc.title)}</div>
          <div class="meta">Scope: ${inc.dependency_hops === 0 ? "direct" : `${inc.affected_service} (${inc.dependency_hops} hop)`} · Fix: ${escapeHtml(inc.decision_id || "Pending")}</div>
        </div>`
      ).join("") || `<div class="list-row">No recorded incidents in scope.</div>`;

      const decHtml = (s.decisions || []).map((d) => {
        const isSup = d.status === "superseded";
        return `<div class="list-row">
          <strong class="mono">${escapeHtml(d.id)}</strong>
          <span class="badge ${isSup ? "badge-superseded" : "badge-low"}" style="margin-left:6px">${escapeHtml(d.status)}</span>
          <span class="mono" style="float:right; color:var(--muted)">${escapeHtml(d.created_at)}</span>
          <div style="margin-top:4px; ${isSup ? "text-decoration: line-through; color: var(--muted);" : ""}">${escapeHtml(d.title)}</div>
          <div class="meta">Author: ${escapeHtml(d.author)}${d.supersedes.length ? ` · Supersedes: ${escapeHtml(d.supersedes.join(", "))}` : ""}${d.superseded_by.length ? ` · Superseded by: ${escapeHtml(d.superseded_by.join(", "))}` : ""}</div>
        </div>`;
      }).join("") || `<div class="list-row">No ADRs linked.</div>`;

      const spofHtml = GRAPH.spof_ranking.slice(0, 5).map((item) => {
        const col = riskColor(item.risk_score);
        return `<div class="list-row" style="cursor:pointer" onclick="window.__selectService('${escapeHtml(item.service)}')">
          <div style="display:flex; justify-content:space-between;">
            <strong>${escapeHtml(item.service)}</strong>
            <span class="mono" style="color:${col}">${item.risk_score}/100</span>
          </div>
          <div class="spof-bar"><span style="width:${item.risk_score}%; background:${col}"></span></div>
        </div>`;
      }).join("");

      panel.innerHTML = `
        <div class="card">
          <div class="svc-header">
            <div>
              <h2 class="svc-name">${escapeHtml(s.name)}</h2>
              <div class="meta" style="color:var(--muted)">${escapeHtml(s.description)}</div>
            </div>
            <span class="badge ${riskClass(s.risk_level)} mono">${s.risk_score}/100 ${escapeHtml(s.risk_level)}</span>
          </div>
          <div class="kv-grid">
            <div class="kv-item"><span class="k">Tier / Runtime</span><span class="mono">${escapeHtml(s.tier)} · ${escapeHtml(s.language)}</span></div>
            <div class="kv-item"><span class="k">Status / SLA</span><span class="mono">${escapeHtml(s.status)} · ${escapeHtml(s.sla)}</span></div>
            <div class="kv-item"><span class="k">Active Upstream Callers</span><span class="mono">${reach.upstream.size}</span></div>
            <div class="kv-item"><span class="k">Downstream Targets</span><span class="mono">${reach.downstream.size}</span></div>
          </div>
          <div style="margin-top:12px; font-size:12px; color:var(--ink-2);">
            <strong>Open Risk:</strong> ${escapeHtml(s.open_risk)}
          </div>
        </div>

        <div>
          <h3 class="section-title">Active Blast Callers (${reach.upstream.size})</h3>
          <div class="list-stack">${upList || '<div class="list-row">Ingress / no upstream callers.</div>'}</div>
        </div>

        <div>
          <h3 class="section-title">On-Call Owners</h3>
          <div class="list-stack">${ownersHtml}</div>
        </div>

        <div>
          <h3 class="section-title">Incident Provenance</h3>
          <div class="list-stack">${incHtml}</div>
        </div>

        <div>
          <h3 class="section-title">Decision Memory &amp; Lineage</h3>
          <div class="list-stack">${decHtml}</div>
        </div>

        <div>
          <h3 class="section-title">Graph Chokepoint Ranking</h3>
          <div class="list-stack">${spofHtml}</div>
        </div>
      `;
    }

    window.__selectService = (name) => {
      state.selectedService = name;
      renderGraph();
      renderInspector();
    };

    document.getElementById("reset-btn").addEventListener("click", () => {
      state.decoupledEdges.clear();
      state.selectedService = GRAPH.top_spof || (GRAPH.services[0] && GRAPH.services[0].name) || null;
      renderGraph();
      renderInspector();
    });

    document.getElementById("clear-edges-btn").addEventListener("click", () => {
      state.decoupledEdges.clear();
      renderGraph();
      renderInspector();
    });

    renderTopbar();
    renderGraph();
    renderInspector();
  </script>
</body>
</html>
"""


def export_topology_html(
    db_path: Path = DEFAULT_DB_PATH,
    output_path: Path = DEFAULT_EXPORT_PATH,
    conn: relate.Connection | None = None,
) -> dict[str, Any]:
    """Export an offline single-file HTML topology explorer from the Relate `.rl` store."""
    with _open_store(db_path=db_path, conn=conn) as active_conn:
        summary = get_graph_summary(db_path=db_path, conn=active_conn)
        spof = find_single_points_of_failure(db_path=db_path, conn=active_conn)
        lineage = trace_decision_lineage(db_path=db_path, conn=active_conn)

        edge_rows = active_conn.execute(
            """
            MATCH (a:Service)-[r:DEPENDS_ON]->(b:Service)
            RETURN a.name AS source, b.name AS target,
                   r.criticality AS criticality, r.protocol AS protocol
            ORDER BY source, target
            """
        ).fetchall()

        svc_rows = active_conn.execute(
            """
            MATCH (s:Service)
            OPTIONAL MATCH (e:Engineer)-[:OWNS]->(s)
            RETURN s.name AS name, s.tier AS tier, s.language AS language,
                   s.status AS status, s.sla AS sla, s.open_risk AS open_risk,
                   s.description AS description,
                   collect(CASE WHEN e IS NOT NULL THEN {
                       name: e.name, role: e.role, team: e.team,
                       on_call: e.on_call, slack: e.slack
                   } END) AS owners
            ORDER BY s.name
            """
        ).fetchall()

        spof_by_name = {item["service"]: item for item in spof["ranked_services"]}
        decisions_by_service: dict[str, list[dict[str, Any]]] = {}
        for dec in lineage["decisions"]:
            for svc_name in dec["impacted_services"]:
                decisions_by_service.setdefault(svc_name, []).append(dec)

        services_payload: list[dict[str, Any]] = []
        services_by_name: dict[str, dict[str, Any]] = {}
        for row in svc_rows:
            name = row["name"]
            hist = investigate_service_history(name, db_path=db_path, conn=active_conn)
            spof_entry = spof_by_name.get(name, {})

            # Deduplicate incidents by (incident_id, affected_service)
            seen_inc: set[tuple[str, str]] = set()
            clean_incidents: list[dict[str, Any]] = []
            for inc in hist.get("incidents", []):
                k = (inc["incident_id"], inc["affected_service"])
                if k in seen_inc:
                    continue
                seen_inc.add(k)
                clean_incidents.append(
                    {
                        "incident_id": inc["incident_id"],
                        "title": inc["title"],
                        "severity": inc["severity"],
                        "date": inc["date"],
                        "affected_service": inc["affected_service"],
                        "dependency_hops": inc["dependency_hops"],
                        "decision_id": inc.get("decision_id"),
                    }
                )

            owners = [o for o in (row["owners"] or []) if o and o.get("name")]
            entry = {
                "name": name,
                "tier": row["tier"],
                "language": row["language"],
                "status": row["status"],
                "sla": row["sla"],
                "open_risk": row["open_risk"],
                "description": row["description"],
                "risk_score": spof_entry.get("risk_score", 0),
                "risk_level": spof_entry.get("risk_level", "LOW"),
                "owners": owners,
                "incidents": clean_incidents,
                "decisions": decisions_by_service.get(name, []),
            }
            services_payload.append(entry)
            services_by_name[name] = entry

    graph_payload = {
        "storage_mode": summary["storage_mode"],
        "db_path": summary["db_path"],
        "size_bytes": summary["size_bytes"],
        "total_nodes": summary["total_nodes"],
        "total_relationships": summary["total_relationships"],
        "top_spof": spof["top_spof"]["service"] if spof.get("top_spof") else None,
        "spof_ranking": spof["ranked_services"],
        "services": services_payload,
        "services_by_name": services_by_name,
        "edges": [dict(r) for r in edge_rows],
    }

    safe_json = json.dumps(graph_payload, indent=2).replace("</", "<\\/")
    html_output = HTML_TEMPLATE.replace("__GRAPH_JSON__", safe_json)

    out_path = Path(output_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_output, encoding="utf-8")

    return {
        "success": True,
        "output_path": str(out_path),
        "size_bytes": out_path.stat().st_size,
        "service_count": len(services_payload),
        "edge_count": len(edge_rows),
    }
