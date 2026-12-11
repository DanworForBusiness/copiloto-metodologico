const API_BASE = "/comercial/tablero-odoo/api";

let globalTagId  = 0;
let allTagsList  = [];   // [{id, name}] — populated by loadGlobalTagFilter

/** Returns the tag_id for the BI (Base Instalada) tag, or 0 if not found. */
function _biTagId() {
  const bi = allTagsList.find(t =>
    t.name.toLowerCase().includes("base") && t.name.toLowerCase().includes("instal")
  );
  return bi ? bi.id : 0;
}

async function loadGlobalTagFilter() {
  const res = await fetch(`${API_BASE}/crm/tags`);
  if (!res.ok) return;
  const tags = await res.json();
  allTagsList = tags;
  const sel = document.getElementById("global-tag-select");
  if (!sel || !tags.length) return;
  sel.innerHTML = `<option value="0">Todas las etiquetas</option>` +
    tags.map(t => `<option value="${t.id}">${fixStr(t.name)}</option>`).join("");
}

// ── Frontend data cache (per tag_id) ─────────────────────────────────────────
// Avoids re-fetching Odoo on every tag switch; cleared on manual "Actualizar".
const _tagDataCache = {};

async function onGlobalTagChange(value) {
  globalTagId = parseInt(value) || 0;
  licenciasLoaded    = false;
  leadsLoaded        = false;
  lostHistoryLoaded  = false;
  myTasksLoaded      = false;
  detalleLoaded      = false;
  // Use cached data if available (no Odoo round-trip)
  await refreshAll(false);
}

const COLORS = {
  indigo: "#6366f1",
  emerald: "#10b981",
  sky: "#0ea5e9",
  amber: "#f59e0b",
  rose: "#f43f5e",
  violet: "#8b5cf6",
  teal: "#14b8a6",
  orange: "#f97316",
};

const PALETTE = Object.values(COLORS);

let charts = {};

// ---------------------------------------------------------------------------
// Encoding fix — Odoo devuelve bytes UTF-8 mal decodificados como CP1252
// ---------------------------------------------------------------------------

const CP1252_MAP = {
  0x20AC:0x80,0x201A:0x82,0x0192:0x83,0x201E:0x84,0x2026:0x85,
  0x2020:0x86,0x2021:0x87,0x02C6:0x88,0x2030:0x89,0x0160:0x8A,
  0x2039:0x8B,0x0152:0x8C,0x017D:0x8E,0x2018:0x91,0x2019:0x92,
  0x201C:0x93,0x201D:0x94,0x2022:0x95,0x2013:0x96,0x2014:0x97,
  0x02DC:0x98,0x2122:0x99,0x0161:0x9A,0x203A:0x9B,0x0153:0x9C,
  0x017E:0x9E,0x0178:0x9F,
};

function fixStr(s) {
  if (typeof s !== "string") return s;
  try {
    const bytes = [];
    for (const char of s) {
      const cp = char.codePointAt(0);
      if (cp < 0x100) {
        bytes.push(cp);
      } else if (cp in CP1252_MAP) {
        bytes.push(CP1252_MAP[cp]);
      }
    }
    return new TextDecoder("utf-8", { fatal: true }).decode(new Uint8Array(bytes));
  } catch {
    return s;
  }
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function fmt(n) {
  if (n === null || n === undefined) return "—";
  return Number(n).toLocaleString("es-AR");
}

function fmtMoney(n) {
  if (n === null || n === undefined) return "—";
  return "$" + Number(n).toLocaleString("es-AR", { minimumFractionDigits: 0, maximumFractionDigits: 0 });
}

function setEl(id, text) {
  const el = document.getElementById(id);
  if (el) el.textContent = text;
}

function setConnection(ok, label) {
  const dot = document.getElementById("conn-dot");
  const text = document.getElementById("conn-text");
  dot.className = `w-2 h-2 rounded-full ${ok ? "bg-emerald-400" : "bg-red-400"}`;
  text.textContent = label;
}

function setRefreshing(isRefreshing) {
  const dot        = document.getElementById("conn-dot");
  const text       = document.getElementById("conn-text");
  const tagSel     = document.getElementById("global-tag-select");
  const refreshBtn = document.getElementById("refresh-btn");
  const banner     = document.getElementById("refresh-banner");
  const hint       = document.getElementById("refresh-hint");

  if (isRefreshing) {
    if (dot)    dot.className = "w-2 h-2 rounded-full bg-amber-400 pulse";
    if (text)   text.textContent = "Actualizando...";
    if (banner) banner.classList.remove("hidden");
    if (hint)   hint.classList.add("hidden");
    if (tagSel) {
      tagSel.disabled = true;
      tagSel.classList.add("opacity-50", "cursor-not-allowed");
    }
    if (refreshBtn) {
      refreshBtn.disabled = true;
      refreshBtn.classList.add("opacity-60", "cursor-not-allowed");
    }
  } else {
    if (banner) banner.classList.add("hidden");
    if (hint)   hint.classList.remove("hidden");
    if (tagSel) {
      tagSel.disabled = false;
      tagSel.classList.remove("opacity-50", "cursor-not-allowed");
    }
    if (refreshBtn) {
      refreshBtn.disabled = false;
      refreshBtn.classList.remove("opacity-60", "cursor-not-allowed");
    }
    // dot/text restored by subsequent setConnection() call
  }
}

function makeChart(id, type, labels, datasets, options = {}) {
  const ctx = document.getElementById(id);
  if (!ctx) return;

  if (charts[id]) {
    charts[id].destroy();
  }

  charts[id] = new Chart(ctx, {
    type,
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { labels: { color: "#94a3b8", font: { size: 12 } } },
      },
      scales: type !== "pie" && type !== "doughnut" ? {
        x: { ticks: { color: "#64748b" }, grid: { color: "#1e293b" } },
        y: { ticks: { color: "#64748b" }, grid: { color: "#334155" } },
      } : {},
      ...options,
    },
  });
}

// ---------------------------------------------------------------------------
// Data fetchers
// ---------------------------------------------------------------------------

async function fetchHealth() {
  const res = await fetch(`${API_BASE}/health`);
  return res.json();
}

async function fetchSummary() {
  const res = await fetch(`${API_BASE}/crm/summary?tag_id=${globalTagId}`);
  if (!res.ok) throw new Error("summary fetch failed");
  return res.json();
}

async function fetchPipeline() {
  const res = await fetch(`${API_BASE}/crm/pipeline?tag_id=${globalTagId}`);
  if (!res.ok) throw new Error("pipeline fetch failed");
  return res.json();
}

async function fetchActivities() {
  const res = await fetch(`${API_BASE}/crm/activities?tag_id=${globalTagId}`);
  if (!res.ok) throw new Error("activities fetch failed");
  return res.json();
}

async function fetchOppByMonth() {
  const res = await fetch(`${API_BASE}/crm/opp-by-month?tag_id=${globalTagId}`);
  if (!res.ok) throw new Error("opp-by-month fetch failed");
  return res.json();
}

async function fetchOrigen() {
  const res = await fetch(`${API_BASE}/crm/origen?tag_id=${globalTagId}`);
  if (!res.ok) throw new Error("origen fetch failed");
  return res.json();
}

async function fetchLostReasons() {
  const res = await fetch(`${API_BASE}/crm/lost-reasons?tag_id=${globalTagId}`);
  if (!res.ok) throw new Error("lost-reasons fetch failed");
  return res.json();
}

let _kpiDrillYear = new Date().getFullYear();

async function fetchKpiDetail(year = _kpiDrillYear) {
  const res = await fetch(`${API_BASE}/crm/kpi-detail?tag_id=${globalTagId}&year=${year}`);
  if (!res.ok) throw new Error("kpi-detail fetch failed");
  return res.json();
}

async function fetchPipelineByMonth() {
  const res = await fetch(`${API_BASE}/crm/pipeline-by-month?tag_id=${globalTagId}`);
  if (!res.ok) throw new Error("pipeline-by-month fetch failed");
  return res.json();
}

async function fetchPipelineAnalytics() {
  const res = await fetch(`${API_BASE}/crm/pipeline-analytics?tag_id=${globalTagId}`);
  if (!res.ok) throw new Error("pipeline-analytics fetch failed");
  return res.json();
}

let currentStage      = 0;    // 0 = todas las etapas, >0 = stage_id específico
let validStageIds     = [];   // IDs de etapas 1–8
let prospectStageId   = null; // ID de etapa 0-Prospecto
let suspendedStageIds = [];   // IDs de etapas con "suspendido" en el nombre

async function fetchStages() {
  const res = await fetch(`${API_BASE}/crm/stages`);
  if (!res.ok) return [];
  return res.json();
}

async function fetchRelevamiento(stageId = 0) {
  let url = `${API_BASE}/crm/relevamiento?stage_id=${stageId}&tag_id=${globalTagId}`;
  if (stageId === 0 && validStageIds.length > 0) {
    url += `&stage_ids=${validStageIds.join(",")}`;
  }
  const res = await fetch(url);
  if (!res.ok) throw new Error("relevamiento fetch failed");
  return res.json();
}

async function onStageChange(value) {
  currentStage = parseInt(value) || 0;
  sortCol = null;
  delete tableSortState["relevamiento-body"];

  const tbody = document.getElementById("relevamiento-body");
  const countEl = document.getElementById("relevamiento-count");
  if (tbody) tbody.innerHTML = `<tr><td colspan="8" class="text-center py-8 text-slate-500">Cargando...</td></tr>`;
  if (countEl) countEl.textContent = "Cargando...";
  try {
    const data = await fetchRelevamiento(currentStage);
    renderRelevamiento(data);
  } catch {
    showTableError("Error al cargar datos");
  }
}

let allOpportunities  = [];
let lastProspectsData = [];
let lastSuspendedData = [];
let lastKpiDrillMeta  = { opps: [], showStage: false, showHoras: false };
let lastLostOpps      = [];

async function loadStageOptions() {
  const stages = await fetchStages();
  if (!stages.length) return;

  // Always set these globals — needed by panels regardless of whether the
  // legacy stage-select element exists in the DOM.
  const prospectStage = stages.find(s => /^0/.test(fixStr(s.name)));
  prospectStageId = prospectStage ? prospectStage.id : null;

  validStageIds = stages
    .filter(s => /^[1-8]/.test(fixStr(s.name)))
    .map(s => s.id);

  suspendedStageIds = stages
    .filter(s => fixStr(s.name).toLowerCase().includes("suspendido"))
    .map(s => s.id);

  // Legacy stage-select (kept for backwards compat; may not be in DOM)
  const select = document.getElementById("stage-select");
  if (!select) return;

  const filtered = stages.filter(s => /^[0-8]/.test(fixStr(s.name)));
  let defaultId = 0;
  const options = filtered.map(s => {
    const name = fixStr(s.name);
    const isDefault = name.toLowerCase().includes("relevamiento");
    if (isDefault) defaultId = s.id;
    return `<option value="${s.id}">${name}</option>`;
  });

  select.innerHTML = `<option value="0">Todas las etapas</option>` + options.join("");
  select.value = defaultId || "0";
  currentStage = parseInt(select.value) || 0;
}

// ---------------------------------------------------------------------------
// Sortable-table infrastructure (per-table state)
// ---------------------------------------------------------------------------

const tableSortState    = {};  // tableId -> { col, dir }
const tableRenderReg    = {};  // tableId -> rerenderFn

function registerTableSort(tableId, renderFn) {
  tableRenderReg[tableId] = renderFn;
}

function onColSort(tableId, col) {
  const s = tableSortState[tableId] || { col: null, dir: 1 };
  s.dir = s.col === col ? s.dir * -1 : 1;
  s.col = col;
  tableSortState[tableId] = s;
  if (tableRenderReg[tableId]) tableRenderReg[tableId]();
}

/** Returns a sortable <th> string for a given table. */
function makeSortTh(tableId, col, align, label, extraCls = '') {
  const s = tableSortState[tableId] || {};
  const active = s.col === col;
  const icon   = active
    ? (s.dir === 1
        ? `<span class="text-indigo-400 ml-1 text-xs">▲</span>`
        : `<span class="text-indigo-400 ml-1 text-xs">▼</span>`)
    : `<span class="text-slate-600 ml-1 text-xs">⇅</span>`;
  return `<th onclick="onColSort('${tableId}','${col}')"
    class="text-${align} py-1.5 pr-2 font-medium cursor-pointer select-none hover:text-slate-200 ${extraCls}">${label}${icon}</th>`;
}

/** Applies the current sort for tableId to data using keyFns. Returns sorted copy. */
function applyTableSort(tableId, data, keyFns) {
  const s = tableSortState[tableId];
  if (!s || !s.col || !keyFns[s.col]) return data;
  const key = keyFns[s.col];
  return [...data].sort((a, b) => {
    const av = key(a), bv = key(b);
    if (av < bv) return -s.dir;
    if (av > bv) return  s.dir;
    return 0;
  });
}

/** Writes a sortable thead row into a <thead id="..."> element. */
function writeThead(theadId, thHtml) {
  const el = document.getElementById(theadId);
  if (!el) return;
  const cls = 'text-slate-400 text-xs uppercase tracking-wider border-b border-slate-700';
  el.innerHTML = el.tagName === 'THEAD'
    ? `<tr class="${cls}">${thHtml}</tr>`
    : thHtml;
}

// Key-function maps for each table type
const PRIORITY_LABELS = { "0": "", "1": "⭐ Media", "2": "⭐⭐ Alta", "3": "⭐⭐⭐ Muy Alta" };
const PRIORITY_COLORS = { "0": "", "1": "text-yellow-400", "2": "text-orange-400", "3": "text-red-400" };

function fmtPriority(p) {
  const label = PRIORITY_LABELS[p] ?? "";
  if (!label) return "";
  const color = PRIORITY_COLORS[p] ?? "";
  return `<span class="text-xs ${color}">${label}</span>`;
}

const SORT_KEYS = {   // opp tables (renderTable)
  name:         o => (o.name   || "").toLowerCase(),
  client:       o => (o.client || "").toLowerCase(),
  seller:       o => (o.seller || "").toLowerCase(),
  stage:        o => (o.stage  || "").toLowerCase(),
  revenue:      o => o.revenue      ?? 0,
  horas:        o => (o.horas != null && o.horas !== false) ? Number(o.horas) : -Infinity,
  pond_horas:   o => {
    const h = (o.horas != null && o.horas !== false) ? Number(o.horas) : 0;
    const p = o.probability ?? 0;
    return h * p / 100;
  },
  probability:  o => o.probability  ?? -1,
  priority:     o => Number(o.priority ?? 0),
  next_action:  o => (o.activities && o.activities.length) ? Math.min(...o.activities.map(a => a.days_until)) : Infinity,
  last_response:o => o.days_elapsed ?? Infinity,
};
const SORT_KEYS_ACT = {
  date:   a => a.days_until ?? Infinity,
  type:   a => (a.type   || "").toLowerCase(),
  opp:    a => (a.opp    || "").toLowerCase(),
  client: a => (a.client || "").toLowerCase(),
  user:   a => (a.user   || "").toLowerCase(),
};
const SORT_KEYS_DRILL = {
  name:    o => (o.name   || "").toLowerCase(),
  client:  o => (o.client || "").toLowerCase(),
  seller:  o => (o.seller || "").toLowerCase(),
  stage:   o => (o.stage  || "").toLowerCase(),
  revenue: o => o.revenue ?? 0,
  horas:   o => o.horas   ?? -1,
};
const SORT_KEYS_LOST_PANEL = {
  name:    o => (o.name   || "").toLowerCase(),
  client:  o => (o.client || "").toLowerCase(),
  seller:  o => (o.seller || "").toLowerCase(),
  motivo:  o => (o.motivo || "").toLowerCase(),
  horas:   o => o.horas   ?? -1,
  revenue: o => o.revenue ?? 0,
};
const SORT_KEYS_CLI = {
  name:            c => fixStr(c.name || "").toLowerCase(),
  segmento:        c => fixStr(c.segmento || "").toLowerCase(),
  seller:          c => (c.sellers || []).join(", ").toLowerCase(),
  active:          c => c.active.length,
  prospect:        c => c.prospects.length,
  horas_ganadas:   c => c.horas_ganadas ?? 0,
  ultimo_proyecto: c => fixStr(c.ultimo_proyecto || "").toLowerCase(),
};
const SORT_KEYS_AGE = {
  name:     o => (o.name   || "").toLowerCase(),
  client:   o => (o.client || "").toLowerCase(),
  seller:   o => (o.seller || "").toLowerCase(),
  stage:    o => (o.stage  || "").toLowerCase(),
  age_days: o => o.age_days ?? 0,
};
const SORT_KEYS_STAGE_TIME = {
  stage:        s => (s.stage || "").toLowerCase(),
  avg_days:     s => s.avg_days     ?? -1,
  sample_count: s => s.sample_count ?? 0,
};
const SORT_KEYS_CONV = {
  stage:    s => (s.stage || "").toLowerCase(),
  entered:  s => s.entered  ?? 0,
  advanced: s => s.advanced ?? -1,
  rate:     s => s.rate     ?? -1,
};
const SORT_KEYS_CLOSE = {
  name:   o => (o.name   || "").toLowerCase(),
  client: o => (o.client || "").toLowerCase(),
  seller: o => (o.seller || "").toLowerCase(),
  days:   o => o.days ?? 0,
};
const SORT_KEYS_PT_DETAIL = {
  entry_date:    o => o.entry_date    || "zzzz",
  name:          o => (o.name        || "").toLowerCase(),
  client:        o => (o.client      || "").toLowerCase(),
  seller:        o => (o.seller      || "").toLowerCase(),
  horas:         o => o.horas        ?? -1,
  ingreso:       o => o.ingreso      ?? -1,
  origen:        o => (o.origen      || "").toLowerCase(),
  status:        o => (o.status      || "").toLowerCase(),
  last_response: o => o.last_response || "zzzz",
};
const SORT_KEYS_STAGNANT = {
  name:          o => (o.name   || "").toLowerCase(),
  client:        o => (o.client || "").toLowerCase(),
  seller:        o => (o.seller || "").toLowerCase(),
  stage:         o => (o.stage  || "").toLowerCase(),
  days_stagnant: o => o.days_stagnant ?? 0,
  last_response: o => o.last_response || "zzzz",
  priority:      o => Number(o.priority ?? 0),
};

// Legacy shims (kept for any remaining internal references)
let sortCol = null;
let sortDir = 1;
function sortBy(col)    { onColSort('relevamiento-body', col); }
function sortIcon(col)  {
  const s = tableSortState['relevamiento-body'] || {};
  if (s.col !== col) return `<span class="text-slate-600 ml-1">⇅</span>`;
  return s.dir === 1 ? `<span class="text-indigo-400 ml-1">▲</span>`
                     : `<span class="text-indigo-400 ml-1">▼</span>`;
}

function populateTagFilter(opportunities) {
  const select = document.getElementById("tag-select");
  if (!select) return;
  const current = select.value;
  const allTagsRaw = [...new Set(opportunities.flatMap(o => o.tags || []))].sort();
  select.innerHTML = `<option value="">Todas las etiquetas</option>` +
    allTagsRaw.map(t => `<option value="${t}" ${t === current ? "selected" : ""}>${fixStr(t)}</option>`).join("");
}

function populateSellerFilter(opportunities) {
  const select = document.getElementById("seller-select");
  if (!select) return;
  const current = select.value;
  const sellers = [...new Set(opportunities.map(o => o.seller || "").filter(Boolean))].sort();
  select.innerHTML = `<option value="">Todos los vendedores</option>` +
    sellers.map(s => `<option value="${s}" ${s === current ? "selected" : ""}>${fixStr(s)}</option>`).join("");
}

function applyFilters() {
  const tagVal    = document.getElementById("tag-select")?.value    || "";
  const licVal    = document.getElementById("licencias-select")?.value || "";
  const sellerVal = document.getElementById("seller-select")?.value  || "";
  const searchVal = (document.getElementById("search-input")?.value  || "").toLowerCase().trim();

  let filtered = allOpportunities.filter(opp => {
    if (tagVal    && !(opp.tags || []).includes(tagVal))          return false;
    if (licVal    && opp.licencias !== licVal)                    return false;
    if (sellerVal && opp.seller    !== sellerVal)                 return false;
    if (searchVal && !fixStr(opp.name).toLowerCase().includes(searchVal)) return false;
    return true;
  });

  const countEl = document.getElementById("relevamiento-count");
  if (countEl) countEl.textContent = `${filtered.length} oportunidad${filtered.length !== 1 ? "es" : ""}`;

  renderTable(filtered, currentStage === 0);

  // Also propagate global seller filter to the active panel if open
  if (currentKpiView === "active") {
    // Sync the panel's seller select so it stays consistent, then filter
    const panelSellerSel = document.getElementById("active-seller-select");
    if (panelSellerSel && sellerVal !== undefined) {
      // Only override panel filter if a global seller is selected
      if (sellerVal) panelSellerSel.value = sellerVal;
    }
    filterActiveOpps();
  }
}

// ---------------------------------------------------------------------------
// Render functions
// ---------------------------------------------------------------------------

function _renderKpiProspActivas(data, split, fmt) {
  // Count (always from summary)
  setEl("kpi-prospects", fmt(data.prospects));
  split("kpi-prospects-split", data.prospects_nn, data.prospects_bi);
  setEl("kpi-total", fmt(data.total_opportunities));
  split("kpi-active-split", data.total_nn, data.total_bi);
  // Metric: hours or revenue — delegate to refresh functions
  _ptUpdateProspCard();
  _refreshActiveCard();
}

function _refreshActiveCard() {
  if (!_b3SummaryData) return;
  const data  = _b3SummaryData;
  const isLic = _ptView === "licencias";
  const fmt   = n => (n ?? 0).toLocaleString("es-AR");

  if (isLic) {
    const rev = data.total_revenue || 0;
    setEl("kpi-active-hours", `$${fmt(Math.round(rev))}`);
    const sp = document.getElementById("kpi-active-hours-split");
    if (sp) sp.innerHTML = "";
  } else {
    const nnL = data.nn_label || "NN";
    const biL = data.bi_label || "BI";
    setEl("kpi-active-hours", data.total_hours ? `${fmt(data.total_hours)} hs` : "");
    const el = document.getElementById("kpi-active-hours-split");
    if (el) el.innerHTML =
      `<span class="px-1.5 py-0.5 rounded text-xs bg-sky-900/50 text-sky-300">${nnL}: ${fmt(data.total_hours_nn ?? 0)} hs</span>` +
      `<span class="px-1.5 py-0.5 rounded text-xs bg-orange-900/50 text-orange-300">${biL}: ${fmt(data.total_hours_bi ?? 0)} hs</span>`;
  }
}

function renderSummary(data) {
  _b3SummaryData = data;
  _b3PopulateCards(); // refresh B3 suspended card with real counts
  _b2PopulateCards(); // refresh B2 prospects card
  const nnL = data.nn_label || "NN";
  const biL = data.bi_label || "BI";

  // helper: genera los dos badges NN / BI (y opcionalmente "Sin clasif." si total > NN+BI)
  function split(elId, nnVal, biVal, fmtFn = fmt, total = null) {
    const el = document.getElementById(elId);
    if (!el) return;
    const otros = total != null ? total - (nnVal ?? 0) - (biVal ?? 0) : 0;
    el.innerHTML =
      `<span class="px-1.5 py-0.5 rounded text-xs bg-sky-900/50 text-sky-300">${nnL}: ${fmtFn(nnVal ?? 0)}</span>` +
      `<span class="px-1.5 py-0.5 rounded text-xs bg-orange-900/50 text-orange-300">${biL}: ${fmtFn(biVal ?? 0)}</span>` +
      (otros > 0 ? `<span class="px-1.5 py-0.5 rounded text-xs bg-slate-700/60 text-slate-400">Sin clasif.: ${fmtFn(otros)}</span>` : "");
  }

  // Prospectos + Activas — respetan _ptView (hs vs ingreso)
  _renderKpiProspActivas(data, split, fmt);

  // Pipeline Total (horas etapas 0 + 1–8)
  const pipeHours = data.pipeline_hours ?? data.total_hours;
  setEl("kpi-pipeline-total", pipeHours != null ? `${fmt(pipeHours)} hs` : "—");
  split("kpi-pipeline-total-split",
    data.pipeline_hours_nn ?? data.total_hours_nn,
    data.pipeline_hours_bi ?? data.total_hours_bi,
    v => `${fmt(v)} hs`);

  // Pipeline Ponderado (solo horas ponderadas etapas 0 + 1–8)
  const pipeWHours = data.pipeline_weighted_hours ?? data.weighted_hours;
  setEl("kpi-weighted-hours", pipeWHours != null ? `${fmt(pipeWHours)} hs pond.` : "—");
  split("kpi-weighted-hours-split",
    data.pipeline_weighted_hours_nn ?? data.weighted_hours_nn,
    data.pipeline_weighted_hours_bi ?? data.weighted_hours_bi,
    v => `${fmt(v)} hs`);

  // Ganadas
  setEl("kpi-won", fmt(data.won));
  split("kpi-won-split",        data.won_nn,       data.won_bi,       fmt,                    data.won);
  setEl("kpi-won-hours",  data.won_hours  ? `${fmt(data.won_hours)} hs`  : "");
  split("kpi-won-hours-split",  data.won_hours_nn, data.won_hours_bi, v => `${fmt(v)} hs`,    data.won_hours);
  _renderWonAnnualBadges(data.won_hours_nn ?? 0, data.won_hours_bi ?? 0, data.won_hours_lic ?? 0, _ptView, _ptTipo, "kpi-won-nn-badge", data.won_hours ?? 0);

  // Perdidas
  setEl("kpi-lost", fmt(data.lost));
  split("kpi-lost-split",       data.lost_nn,      data.lost_bi,       fmt,                   data.lost);
  setEl("kpi-lost-hours", data.lost_hours ? `${fmt(data.lost_hours)} hs` : "");
  split("kpi-lost-hours-split", data.lost_hours_nn, data.lost_hours_bi, v => `${fmt(v)} hs`,  data.lost_hours);

  // Suspendidas
  setEl("kpi-suspended", fmt(data.suspended));
  split("kpi-suspended-split",       data.suspended_nn,       data.suspended_bi,       fmt,              data.suspended);
  setEl("kpi-suspended-hours", data.suspended_hours ? `${fmt(data.suspended_hours)} hs` : "");
  split("kpi-suspended-hours-split", data.suspended_hours_nn, data.suspended_hours_bi, v => `${fmt(v)} hs`, data.suspended_hours);

  // Conversión (dos tasas)
  setEl("kpi-conversion",      `${data.conversion_rate}%`);
  setEl("kpi-conversion-susp", `${data.conversion_rate_susp ?? "—"}%`);

  // Update objectives progress bars with latest won hours
  renderObjectivosProgress(data);
  // Actualizar métricas calculadas del tab Objetivos
  _objFillCalcKpis(data);
}

// hsNN/hsBI/hsLic: horas reales ya calculadas desde los opps filtrados
// view: "servicios"|"licencias"; tipo: "all"|"nn"|"bi"
// badgeId: ID del span badge (único, siempre una fila)
// totalHours: total real ya calculado (para tipo=all, evita perder opps sin tipo)
function _renderWonAnnualBadges(hsNN, hsBI, hsLic, view, tipo, badgeId, totalHours) {
  const id      = badgeId || "kpi-won-nn-badge";
  const year    = new Date().getFullYear();

  function sumOdoo(tipo) {
    const yearData = (_licCierresOdooData[tipo] || {})[String(year)] || {};
    let t = 0;
    for (let q = 1; q <= 4; q++) t += yearData[`Q${q}`] ?? 0;
    return t;
  }

  const el = document.getElementById(id);
  if (!el) return;

  let actual, obj;
  if (view === "licencias") {
    actual = hsLic;
    obj    = sumOdoo("lic");
  } else if (tipo === "bi") {
    actual = hsBI;
    obj    = sumOdoo("bi");
  } else if (tipo === "nn") {
    actual = hsNN;
    obj    = sumOdoo("nn");
  } else {
    // todos: usar total real (incluye opps sin tipo_opp definido)
    actual = totalHours != null ? totalHours : (hsNN + hsBI);
    obj    = sumOdoo("nn") + sumOdoo("bi");
  }

  if (!obj) { el.textContent = "Sin obj."; el.className = "text-xs text-slate-500"; return; }
  const pct   = Math.round(actual / obj * 100);
  const color = pct >= 100 ? "text-emerald-400" : pct >= 75 ? "text-yellow-400" : "text-red-400";
  const sign  = pct >= 100 ? " ✓" : "";
  el.textContent = `${fmtNum(Math.round(actual))} / ${fmtNum(obj)} hs · ${pct}%${sign}`;
  el.className = `text-xs ${color}`;
}

function renderPipeline(data) {
  const labels   = data.stages.map((s) => fixStr(s.name));
  const counts   = data.stages.map((s) => s.count);
  const revenues = data.stages.map((s) => s.revenue);

  makeChart("chart-pipeline", "bar", labels, [{
    label: "Oportunidades",
    data: counts,
    backgroundColor: PALETTE,
    borderRadius: 6,
  }]);

  makeChart("chart-revenue", "bar", labels, [{
    label: "Ingreso Esperado ($)",
    data: revenues,
    backgroundColor: COLORS.indigo,
    borderRadius: 6,
  }], {
    plugins: {
      legend: { display: false },
      tooltip: {
        callbacks: {
          label: (ctx) => ` $${Number(ctx.parsed.y).toLocaleString("es-AR")} · ${data.stages[ctx.dataIndex].count} opp.`,
        },
      },
    },
  });
}

function daysColor(days) {
  if (days === null || days === undefined) return "text-slate-400";
  if (days <= 7)  return "text-emerald-400 font-semibold";
  if (days <= 15) return "text-amber-400 font-semibold";
  if (days <= 30) return "text-orange-400 font-semibold";
  return "text-red-400 font-bold";
}

function daysBadgeBg(days) {
  if (days === null || days === undefined) return "bg-slate-700 text-slate-400";
  if (days <= 7)  return "bg-emerald-500/20 text-emerald-400";
  if (days <= 15) return "bg-amber-400/20 text-amber-400";
  if (days <= 30) return "bg-orange-500/20 text-orange-400";
  return "bg-red-500/20 text-red-400";
}

function actionBadgeBg(days) {
  if (days === null || days === undefined) return "bg-slate-700 text-slate-400";
  if (days < 0)  return "bg-red-500/20 text-red-400";
  if (days <= 2) return "bg-orange-500/20 text-orange-400";
  if (days <= 7) return "bg-amber-400/20 text-amber-400";
  return "bg-emerald-500/20 text-emerald-400";
}

/**
 * Renders the relevamiento-style table.
 * @param {Array}  opportunities - Opp array
 * @param {boolean} showStage    - Show stage column
 * @param {string}  tbodyId      - tbody element ID
 * @param {string}  theadId      - thead or tr element ID
 */
function renderTable(opportunities, showStage = false, tbodyId = "relevamiento-body", theadId = "relevamiento-thead") {
  const tbody = document.getElementById(tbodyId);
  const cols = showStage ? 13 : 12;

  // Sort
  const sorted = applyTableSort(tbodyId, opportunities, SORT_KEYS);

  // Sortable headers — no Ingreso column
  const thContent =
    makeSortTh(tbodyId, "name",          "left",   "Oportunidad") +
    makeSortTh(tbodyId, "client",        "left",   "Cliente") +
    makeSortTh(tbodyId, "seller",        "left",   "Vendedor") +
    (showStage ? makeSortTh(tbodyId, "stage", "left", "Etapa") : "") +
    `<th class="text-left py-1.5 pr-2 font-medium">Etiquetas</th>` +
    `<th class="text-center py-1.5 pr-2 font-medium">Lic.</th>` +
    makeSortTh(tbodyId, "horas",         "center", "Hs") +
    makeSortTh(tbodyId, "pond_horas",    "center", "Hs Pond.") +
    makeSortTh(tbodyId, "probability",   "center", "Prob.") +
    makeSortTh(tbodyId, "priority",      "center", "Prior.") +
    makeSortTh(tbodyId, "next_action",   "center", "Próx. Acción") +
    makeSortTh(tbodyId, "last_response", "center", "Últ. Resp.") +
    `<th class="text-center py-1.5 font-medium">Días resp.</th>`;

  writeThead(theadId, thContent);

  if (!tbody) return;

  if (!sorted || sorted.length === 0) {
    tbody.innerHTML = `<tr><td colspan="${cols}" class="text-center py-8 text-slate-500">No hay oportunidades</td></tr>`;
    return;
  }

  const rows = sorted.map((opp) => {
    const name   = fixStr(opp.name);
    const client = fixStr(opp.client);
    const seller = fixStr(opp.seller);
    const stage  = fixStr(opp.stage || "");
    const tags   = (opp.tags || []).map(fixStr);
    const lic    = opp.licencias;
    const days   = opp.days_elapsed;
    const prob   = opp.probability != null ? `${Math.round(opp.probability)}%` : "—";
    const horas  = opp.horas != null && opp.horas !== false ? opp.horas : "—";
    const pondHs = (opp.horas != null && opp.horas !== false && opp.probability != null)
      ? Math.round(Number(opp.horas) * opp.probability / 100)
      : "—";

    const daysText    = days !== null && days !== undefined ? `${days}d` : "—";
    const badgeClass  = daysBadgeBg(days);

    const licBadge = lic === "Si"
      ? `<span class="px-1.5 py-0.5 rounded-full text-xs bg-indigo-500/20 text-indigo-400">Sí</span>`
      : lic === "No"
        ? `<span class="px-1.5 py-0.5 rounded-full text-xs bg-slate-600 text-slate-400">No</span>`
        : `<span class="text-slate-600">—</span>`;
    const tagBadges = tags.length
      ? tags.map(t => `<span class="px-1.5 py-0.5 rounded-full text-xs bg-violet-500/20 text-violet-300 mr-0.5">${t}</span>`).join("")
      : `<span class="text-slate-600">—</span>`;

    const acts = opp.activities || [];
    const nextCell = acts.length
      ? acts.map(a => {
          const duaText = a.days_until < 0 ? `venc. ${Math.abs(a.days_until)}d` : `${a.days_until}d`;
          const cls = actionBadgeBg(a.days_until);
          const label = a.type ? `${a.date} · ${fixStr(a.type)}` : a.date;
          return `<span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-xs ${cls} mb-0.5">${label} <span class="opacity-75">(${duaText})</span></span>`;
        }).join("<br>")
      : `<span class="text-slate-600">—</span>`;

    return `
      <tr class="hover:bg-slate-700/30 transition-colors text-xs" data-opp-name="${name.replace(/"/g,'&quot;')}" data-opp-client="${client.replace(/"/g,'&quot;')}">
        <td class="py-1.5 pr-2 text-slate-100 font-medium">${name}</td>
        <td class="py-1.5 pr-2 text-slate-300">${client}</td>
        <td class="py-1.5 pr-2 text-slate-300">${seller}</td>
        ${showStage ? `<td class="py-1.5 pr-2 text-slate-400">${stage}</td>` : ""}
        <td class="py-1.5 pr-2">${tagBadges}</td>
        <td class="py-1.5 pr-2 text-center">${licBadge}</td>
        <td class="py-1.5 pr-2 text-center text-slate-300">${horas}</td>
        <td class="py-1.5 pr-2 text-center text-violet-300">${pondHs}</td>
        <td class="py-1.5 pr-2 text-center text-slate-300">${prob}</td>
        <td class="py-1.5 pr-2 text-center">${fmtPriority(opp.priority)}</td>
        <td class="py-1.5 pr-2 text-center">${nextCell}</td>
        <td class="py-1.5 pr-2 text-center text-slate-300">${opp.last_response ?? "—"}</td>
        <td class="py-1.5 text-center">
          <span class="px-1.5 py-0.5 rounded-full text-xs ${badgeClass}">${daysText}</span>
        </td>
      </tr>`;
  });

  // ── Totals row ──────────────────────────────────────────────────────────────
  const totalHoras    = sorted.reduce((s, o) => s + ((o.horas != null && o.horas !== false) ? Number(o.horas) : 0), 0);
  const totalPondHs   = sorted.reduce((s, o) => {
    const h = (o.horas != null && o.horas !== false) ? Number(o.horas) : 0;
    const p = o.probability ?? 0;
    return s + Math.round(h * p / 100);
  }, 0);
  const tfootCls = "py-1.5 pr-2 text-slate-300 font-semibold border-t border-slate-600";
  rows.push(`
    <tr class="bg-slate-800/60 text-xs">
      <td class="${tfootCls}" colspan="${showStage ? 6 : 5}">Total (${sorted.length})</td>
      <td class="${tfootCls} text-center">${totalHoras}</td>
      <td class="${tfootCls} text-center text-violet-300">${totalPondHs}</td>
      <td class="${tfootCls}"></td>
      <td class="${tfootCls}"></td>
      <td class="${tfootCls}"></td>
      <td class="${tfootCls}"></td>
      <td class="${tfootCls}"></td>
    </tr>`);

  tbody.innerHTML = rows.join("");
}

function renderRelevamiento(data) {
  const countEl = document.getElementById("relevamiento-count");

  if (data.error) {
    showTableError(data.error);
    if (countEl) countEl.textContent = "Error al cargar";
    return;
  }

  allOpportunities = data.opportunities || [];
  populateTagFilter(allOpportunities);
  populateSellerFilter(allOpportunities);
  applyFilters();
}

let allActivities = [];

function populateUserFilter(activities) {
  const sel = document.getElementById("activity-user-select");
  if (!sel) return;
  const current = sel.value;
  const users = [...new Set(activities.map(a => a.user).filter(Boolean))].sort();
  sel.innerHTML = `<option value="">Todos los responsables</option>` +
    users.map(u => `<option value="${u}" ${u === current ? "selected" : ""}>${fixStr(u)}</option>`).join("");
}

let activityPeriod = "all"; // "all" | "week:0" | "week:1" | "week:2" ...

function setActivityPeriod(period) {
  activityPeriod = period;
  // Toggle button styles using data-period attribute
  document.querySelectorAll(".act-period-btn").forEach(btn => {
    const active = btn.dataset.period === period;
    btn.className = `act-period-btn px-3 py-1.5 text-xs font-medium transition-colors ${active ? "bg-indigo-600 text-white" : "bg-slate-700 text-slate-300 hover:bg-slate-600"}`;
  });
  filterActivities();
}

function _daysToEndOfWeek() {
  // Returns days from today until end of Sunday of current week
  const day = new Date().getDay(); // 0=Sun, 1=Mon, ..., 6=Sat
  return day === 0 ? 0 : 7 - day;
}
function _daysSinceMonday() {
  const day = new Date().getDay();
  return day === 0 ? 6 : day - 1; // days since last Monday
}

function filterActivities() {
  const userVal = document.getElementById("activity-user-select")?.value || "";

  let filtered = allActivities.filter(a => {
    if (userVal && a.user !== userVal) return false;
    if (activityPeriod !== "all") {
      const weekOffset = parseInt(activityPeriod.split(":")[1] ?? "0", 10);
      const du = a.days_until;
      if (du == null) return false;
      // Compute start/end of target week in days relative to today
      const since   = _daysSinceMonday();
      const toEnd   = _daysToEndOfWeek();
      const weekStart = weekOffset * 7 - since;   // e.g. week:0 → Monday of this week
      const weekEnd   = weekOffset * 7 + toEnd;   // e.g. week:0 → Sunday of this week
      if (du < weekStart || du > weekEnd) return false;
    }
    return true;
  });

  renderActivityTable(filtered);
  const countEl = document.getElementById("activities-count");
  const labels = { "week:0": " esta semana", "week:1": " próxima semana", "week:2": " en 2 semanas" };
  const suffix = labels[activityPeriod] || "";
  if (countEl) countEl.textContent = `${filtered.length} actividad${filtered.length !== 1 ? "es" : ""}${suffix}`;
}

function renderActivityTable(activities) {
  const tbody = document.getElementById("activities-body");
  if (!tbody) return;

  const thContent =
    makeSortTh("activities-body", "date",   "center", "Fecha",       "whitespace-nowrap") +
    makeSortTh("activities-body", "type",   "left",   "Tipo",        "whitespace-nowrap") +
    makeSortTh("activities-body", "opp",    "left",   "Oportunidad") +
    makeSortTh("activities-body", "client", "left",   "Cliente",     "whitespace-nowrap") +
    makeSortTh("activities-body", "user",   "left",   "Responsable", "whitespace-nowrap") +
    `<th class="text-left py-1.5 pr-3 font-medium">Detalle</th>`;
  writeThead("activities-thead", thContent);

  if (!activities.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="text-center py-8 text-slate-500">Sin actividades pendientes</td></tr>`;
    return;
  }

  const overdue  = activities.filter(a => a.days_until != null && a.days_until < 0)
                             .sort((a, b) => a.days_until - b.days_until);
  const upcoming = activities.filter(a => a.days_until == null || a.days_until >= 0)
                             .sort((a, b) => (a.days_until ?? 0) - (b.days_until ?? 0));

  function makeRow(a, rowCls = "") {
    const cls   = actionBadgeBg(a.days_until);
    const dText = a.days_until === null ? "" :
                  a.days_until < 0  ? ` (venc. ${Math.abs(a.days_until)}d)` :
                  a.days_until === 0 ? " (hoy)" : ` (${a.days_until}d)`;
    const detail = [fixStr(a.summary), fixStr(a.note)].filter(Boolean).join(" · ") || "—";
    const oppLink = a.opp_id
      ? `<a href="https://danwor3.odoo.com/odoo/crm/${a.opp_id}" target="_blank" rel="noopener"
            class="hover:text-indigo-300 transition-colors" title="Ver en Odoo">${fixStr(a.opp)}</a>`
      : fixStr(a.opp);
    return `
      <tr class="hover:bg-slate-700/30 transition-colors ${rowCls}">
        <td class="py-1.5 pr-3 text-center whitespace-nowrap">
          <span class="px-1.5 py-0.5 rounded-full text-xs ${cls}">${a.date ?? "—"}${dText}</span>
        </td>
        <td class="py-1.5 pr-3 text-slate-400 whitespace-nowrap">${fixStr(a.type)}</td>
        <td class="py-1.5 pr-3 text-slate-100">${oppLink}</td>
        <td class="py-1.5 pr-3 text-slate-300 whitespace-nowrap">${fixStr(a.client)}</td>
        <td class="py-1.5 pr-3 text-slate-300 whitespace-nowrap">${fixStr(a.user)}</td>
        <td class="py-1.5 text-slate-400 max-w-xs truncate" title="${detail}">${detail}</td>
      </tr>`;
  }

  let html = "";
  if (overdue.length) {
    html += `<tr class="bg-red-950/50"><td colspan="6" class="py-1.5 px-3">
      <span class="text-xs font-semibold text-red-400 uppercase tracking-wider">⚠ Retrasadas — ${overdue.length}</span>
    </td></tr>`;
    html += overdue.map(a => makeRow(a, "bg-red-950/20")).join("");
  }
  if (upcoming.length) {
    if (overdue.length) {
      html += `<tr class="bg-slate-800/50"><td colspan="6" class="py-1.5 px-3">
        <span class="text-xs font-semibold text-slate-400 uppercase tracking-wider">Pendientes — ${upcoming.length}</span>
      </td></tr>`;
    }
    html += upcoming.map(a => makeRow(a)).join("");
  }
  tbody.innerHTML = html;
}

function renderActivities(data) {
  allActivities = data || [];
  populateUserFilter(allActivities);
  filterActivities();
}

// ---------------------------------------------------------------------------
// Month/week table (MAIN — no panel)
// ---------------------------------------------------------------------------

let allOppByMonth = [];
let expandedMonth = null;

function fmtMonth(ym) {
  const [y, m] = ym.split("-");
  return new Date(+y, +m - 1, 1).toLocaleDateString("es-AR", { month: "long", year: "numeric" });
}

function fmtDateShort(dateStr) {
  if (!dateStr) return "";
  const [, m, d] = dateStr.split("-");
  return `${d}/${m}`;
}

function getWeekOfMonth(dateStr) {
  return Math.ceil(new Date(dateStr).getDate() / 7);
}

function statusColor(status) {
  if (status === "Ganada")  return "text-emerald-400";
  if (status === "Perdida") return "text-red-400";
  return "text-slate-300";
}

function populateYearFilter(data) {
  const sel = document.getElementById("opp-month-year");
  if (!sel) return;
  const years = [...new Set(data.map(d => d.month.substring(0, 4)))].sort().reverse();
  const curYear = String(new Date().getFullYear());
  sel.innerHTML = years.map(y => `<option value="${y}" ${y === curYear ? "selected" : ""}>${y}</option>`).join("");
}

function filterOppByYear() {
  closeMonthDrill();
  expandedMonth = null;
  const year = document.getElementById("opp-month-year")?.value || "";
  const filtered = allOppByMonth.filter(d => d.month.startsWith(year));
  drawMonthTable(filtered);
}

function toggleMonthExpand(month) {
  expandedMonth = expandedMonth === month ? null : month;
  closeMonthDrill();
  const year = document.getElementById("opp-month-year")?.value || "";
  drawMonthTable(allOppByMonth.filter(d => d.month.startsWith(year)));
}

function drawMonthTable(data) {
  const tbody = document.getElementById("opp-by-month-body");
  if (!tbody) return;
  if (!data || !data.length) {
    tbody.innerHTML = `<tr><td colspan="2" class="text-center py-6 text-slate-500 text-xs">Sin datos</td></tr>`;
    return;
  }
  const max = Math.max(...data.map(d => d.count));
  const rows = [];

  for (const d of data) {
    const pct        = Math.round((d.count / max) * 100);
    const isExpanded = expandedMonth === d.month;
    rows.push(`
      <tr class="hover:bg-slate-700/30 transition-colors cursor-pointer select-none" onclick="toggleMonthExpand('${d.month}')">
        <td class="py-1.5 pr-2 text-slate-300 text-xs capitalize truncate">
          <span class="text-slate-500 mr-1 text-xs">${isExpanded ? "▼" : "▶"}</span>${fmtMonth(d.month)}
        </td>
        <td class="py-1.5 text-right">
          <div class="flex items-center justify-end gap-1.5">
            <div class="bg-slate-700 rounded-full h-1.5 w-10 flex-shrink-0">
              <div class="bg-indigo-500 h-1.5 rounded-full" style="width:${pct}%"></div>
            </div>
            <span class="text-slate-200 text-xs font-semibold w-6 text-right flex-shrink-0">${d.count}</span>
          </div>
        </td>
      </tr>`);

    if (isExpanded) {
      const byWeek = {};
      for (const o of (d.opportunities || [])) {
        const w = getWeekOfMonth(o.entry_date);
        if (!byWeek[w]) byWeek[w] = [];
        byWeek[w].push(o);
      }
      const weekMax = Math.max(...Object.values(byWeek).map(arr => arr.length), 1);
      for (const [wk, opps] of Object.entries(byWeek).sort((a, b) => +a[0] - +b[0])) {
        const wPct   = Math.round((opps.length / weekMax) * 100);
        const days   = opps.map(o => o.entry_date).sort();
        const label  = `Sem. ${wk} (${fmtDateShort(days[0])}–${fmtDateShort(days[days.length - 1])})`;
        rows.push(`
          <tr class="hover:bg-indigo-900/20 transition-colors cursor-pointer bg-slate-800/40"
              onclick="event.stopPropagation(); showWeekDrill('${d.month}', ${wk})">
            <td class="py-1 pl-7 pr-4 text-slate-400 text-xs">${label}</td>
            <td class="py-1">
              <div class="flex items-center justify-end gap-2">
                <div class="flex-1 bg-slate-700 rounded-full h-1 max-w-20">
                  <div class="bg-indigo-400 h-1 rounded-full" style="width:${wPct}%"></div>
                </div>
                <span class="text-slate-300 text-xs w-5 text-right">${opps.length}</span>
              </div>
            </td>
          </tr>`);
      }
    }
  }
  tbody.innerHTML = rows.join("");
}

function renderOppByMonth(data) {
  allOppByMonth = data || [];
  populateYearFilter(allOppByMonth);
  filterOppByYear();
  _renderCreatedWeeklyKpi(allOppByMonth);
}

function _renderCreatedWeeklyKpi(monthData) {
  const today   = new Date();
  const monday  = d => { const c = new Date(d); c.setDate(c.getDate() - ((c.getDay() + 6) % 7)); c.setHours(0,0,0,0); return c; };
  const thisMonday  = monday(today);
  const lastMonday  = new Date(thisMonday); lastMonday.setDate(lastMonday.getDate() - 7);
  const beforeMonday = new Date(lastMonday); beforeMonday.setDate(beforeMonday.getDate() - 7);

  let thisWeek = 0, lastWeek = 0;
  (monthData || []).forEach(m => {
    (m.opportunities || []).forEach(o => {
      const d = new Date(o.entry_date);
      if (d >= thisMonday)  thisWeek++;
      else if (d >= lastMonday) lastWeek++;
    });
  });

  setEl("kpi-created-this-week", thisWeek || "0");
  setEl("kpi-created-last-week", lastWeek || "0");
}

function showCreatedDrill() {
  const section = document.getElementById("created-drill-section");
  if (!section) return;
  section.classList.remove("hidden");
  section.scrollIntoView({ behavior: "smooth", block: "start" });

  const data = allOppByMonth || [];
  const curY = new Date().getFullYear().toString();

  // Populate year select
  const yearSel = document.getElementById("created-drill-year-select");
  if (yearSel && !yearSel.options.length) {
    const years = [...new Set(data.map(d => d.month.slice(0, 4)))].sort().reverse();
    years.forEach(y => {
      const opt = document.createElement("option");
      opt.value = y; opt.textContent = y;
      if (y === curY) opt.selected = true;
      yearSel.appendChild(opt);
    });
  }

  // Seller ranking for current year
  _renderCreatedSellerRanking(data, yearSel?.value || curY);
  renderCreatedDrillTable();
}

function _renderCreatedSellerRanking(data, year) {
  const wrap = document.getElementById("created-drill-seller-ranking");
  if (!wrap) return;
  const opps = data.filter(d => d.month.startsWith(year)).flatMap(d => d.opportunities || []);
  const map  = {};
  opps.forEach(o => { const s = o.seller || "Sin vendedor"; map[s] = (map[s] || 0) + 1; });
  const rows = Object.entries(map).sort((a, b) => b[1] - a[1]);
  const maxV = rows[0]?.[1] || 1;
  if (!rows.length) { wrap.innerHTML = `<p class="text-slate-500 text-xs">Sin datos</p>`; return; }
  wrap.innerHTML = `<div class="space-y-2">
    ${rows.map(([seller, count], i) => `
      <div class="flex items-center gap-3 text-xs">
        <span class="text-slate-500 w-4 text-right">${i + 1}</span>
        <span class="text-slate-300 w-40 truncate">${fixStr(seller)}</span>
        <div class="flex-1 bg-slate-700 rounded-full h-2" style="min-width:4rem">
          <div class="bg-cyan-500 h-2 rounded-full" style="width:${Math.round(count / maxV * 100)}%"></div>
        </div>
        <span class="text-cyan-400 font-medium w-16 text-right">${count} opp${count !== 1 ? "s" : ""}</span>
      </div>`).join("")}
  </div>`;
}

let _createdExpandedMonth = null;

function renderCreatedDrillTable() {
  const yearSel = document.getElementById("created-drill-year-select");
  const year    = yearSel?.value || new Date().getFullYear().toString();
  const data    = allOppByMonth || [];

  _renderCreatedSellerRanking(data, year);

  // Descending order
  const yearData = data.filter(d => d.month.startsWith(year))
    .sort((a, b) => b.month.localeCompare(a.month));

  const summary = document.getElementById("created-drill-summary");
  const total   = yearData.reduce((s, d) => s + d.count, 0);
  const totalHs = yearData.reduce((s, d) =>
    s + (d.opportunities || []).reduce((ss, o) => ss + (o.horas || 0), 0), 0);
  if (summary) summary.textContent = `${total} oportunidades · ${totalHs} hs en ${year}`;

  const tbody = document.getElementById("created-drill-month-body");
  if (!tbody) return;

  const maxCount = Math.max(...yearData.map(d => d.count), 1);
  const rows = [];

  yearData.forEach(d => {
    const isExpanded = _createdExpandedMonth === d.month;
    const monthHs    = (d.opportunities || []).reduce((s, o) => s + (o.horas || 0), 0);
    const barPct     = Math.round(d.count / maxCount * 100);

    rows.push(`
      <tr class="hover:bg-slate-700/30 transition-colors cursor-pointer select-none"
          onclick="_toggleCreatedMonth('${d.month}')">
        <td class="py-1.5 pr-3 text-slate-200 font-medium capitalize">
          <span class="text-slate-500 mr-1 text-xs">${isExpanded ? "▼" : "▶"}</span>${fmtMonth(d.month)}
        </td>
        <td class="py-1.5 pr-3 text-center text-slate-200 font-semibold">${d.count}</td>
        <td class="py-1.5 pr-3 text-center text-cyan-300">${monthHs || "—"}</td>
        <td class="py-1.5">
          <div class="flex items-center gap-2">
            <div class="flex-1 bg-slate-700 rounded-full h-1.5" style="min-width:4rem">
              <div class="bg-cyan-500 h-1.5 rounded-full" style="width:${barPct}%"></div>
            </div>
            <button onclick="event.stopPropagation(); _showCreatedDetail('${d.month}', null)"
              class="text-xs text-slate-500 hover:text-cyan-400 transition-colors whitespace-nowrap">ver todo</button>
          </div>
        </td>
      </tr>`);

    if (isExpanded) {
      // Build week buckets — always all weeks of the month
      const [y, m]      = d.month.split("-").map(Number);
      const daysInMonth = new Date(y, m, 0).getDate();
      const totalWeeks  = Math.ceil(daysInMonth / 7);
      const byWeek      = {};
      (d.opportunities || []).forEach(o => {
        const w = getWeekOfMonth(o.entry_date);
        if (!byWeek[w]) byWeek[w] = [];
        byWeek[w].push(o);
      });
      const weekMax = Math.max(...Object.values(byWeek).map(a => a.length), 1);

      for (let wk = 1; wk <= totalWeeks; wk++) {
        const opps     = byWeek[wk] || [];
        const weekHs   = opps.reduce((s, o) => s + (o.horas || 0), 0);
        const wPct     = Math.round((opps.length / weekMax) * 100);
        const dayStart = (wk - 1) * 7 + 1;
        const dayEnd   = Math.min(wk * 7, daysInMonth);
        const padZ     = n => String(n).padStart(2, "0");
        const label    = `Sem. ${wk} (${padZ(dayStart)}/${padZ(m)}–${padZ(dayEnd)}/${padZ(m)})`;
        const hasOpps  = opps.length > 0;

        rows.push(`
          <tr class="${hasOpps ? "hover:bg-cyan-900/10 cursor-pointer" : "opacity-40"} transition-colors bg-slate-800/40"
              ${hasOpps ? `onclick="event.stopPropagation(); _showCreatedDetail('${d.month}', ${wk})"` : ""}>
            <td class="py-1 pl-7 pr-3 text-slate-400 text-xs">${label}</td>
            <td class="py-1 pr-3 text-center ${hasOpps ? "text-slate-300" : "text-slate-600"} text-xs">${opps.length}</td>
            <td class="py-1 pr-3 text-center ${hasOpps ? "text-cyan-400" : "text-slate-600"} text-xs">${weekHs || (hasOpps ? "—" : "0")}</td>
            <td class="py-1">
              <div class="flex items-center gap-2">
                <div class="flex-1 bg-slate-700 rounded-full h-1" style="min-width:4rem">
                  <div class="bg-cyan-400 h-1 rounded-full" style="width:${wPct}%"></div>
                </div>
              </div>
            </td>
          </tr>`);
      }
    }
  });

  tbody.innerHTML = rows.length
    ? rows.join("")
    : `<tr><td colspan="4" class="text-center py-6 text-slate-500">Sin datos</td></tr>`;
}

function _toggleCreatedMonth(month) {
  _createdExpandedMonth = _createdExpandedMonth === month ? null : month;
  document.getElementById("created-drill-detail")?.classList.add("hidden");
  renderCreatedDrillTable();
}

function _showCreatedDetail(month, week) {
  const entry = allOppByMonth.find(d => d.month === month);
  if (!entry) return;
  let opps = entry.opportunities || [];
  if (week !== null) opps = opps.filter(o => getWeekOfMonth(o.entry_date) === week);
  opps = [...opps].sort((a, b) => a.entry_date.localeCompare(b.entry_date));

  const label = week !== null
    ? `Semana ${week} de ${fmtMonth(month)}`
    : fmtMonth(month);

  const detail = document.getElementById("created-drill-detail");
  const title  = document.getElementById("created-drill-detail-title");
  const tbody  = document.getElementById("created-drill-detail-body");
  if (!detail || !tbody) return;

  if (title) title.textContent = `${label} — ${opps.length} oportunidad${opps.length !== 1 ? "es" : ""}`;

  tbody.innerHTML = opps.length ? opps.map(o => `
    <tr class="hover:bg-slate-700/30 transition-colors">
      <td class="py-1.5 pr-3 text-slate-400">${o.entry_fmt}</td>
      <td class="py-1.5 pr-3 text-slate-100">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client) || "—"}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.seller) || "—"}</td>
      <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.origen || "—")}</td>
      <td class="py-1.5 ${statusColor(o.status)} font-medium">${fixStr(o.status)}</td>
    </tr>`).join("")
    : `<tr><td colspan="6" class="text-center py-4 text-slate-500">Sin oportunidades</td></tr>`;

  detail.classList.remove("hidden");
  detail.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function showWeekDrill(month, week) {
  const entry = allOppByMonth.find(d => d.month === month);
  if (!entry) return;
  const opps = (entry.opportunities || [])
    .filter(o => getWeekOfMonth(o.entry_date) === +week)
    .sort((a, b) => a.entry_date.localeCompare(b.entry_date));
  _showMonthDrillOpps(`Semana ${week} de ${fmtMonth(month)}`, opps);
}

function _showMonthDrillOpps(titleText, opps) {
  const section = document.getElementById("month-drill-section");
  const title   = document.getElementById("month-drill-title");
  const summary = document.getElementById("month-drill-summary");
  const tbody   = document.getElementById("month-drill-body");
  if (!section) return;

  title.textContent   = titleText;
  summary.textContent = `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""} · ordenadas por fecha de entrada`;

  tbody.innerHTML = opps.map(o => `
    <tr class="hover:bg-slate-700/30 transition-colors">
      <td class="py-1.5 pr-3 text-slate-400">${o.entry_fmt}</td>
      <td class="py-1.5 pr-3 text-slate-100">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client)}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.seller)}</td>
      <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.origen || "—")}</td>
      <td class="py-1.5 ${statusColor(o.status)} font-medium">${fixStr(o.status)}</td>
    </tr>`).join("");

  section.classList.remove("hidden");
  section.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function closeMonthDrill() {
  document.getElementById("month-drill-section")?.classList.add("hidden");
}

// ---------------------------------------------------------------------------
// Doughnut helper + Origen (kept for reference; canvas may not exist)
// ---------------------------------------------------------------------------

let lostReasonsData = [];

function makeDoughnut(id, labels, counts, onClick = null) {
  const ctx = document.getElementById(id);
  if (!ctx) return;
  if (charts[id]) charts[id].destroy();
  charts[id] = new Chart(ctx, {
    type: "doughnut",
    data: {
      labels,
      datasets: [{
        data: counts,
        backgroundColor: PALETTE,
        borderColor: "#1e293b",
        borderWidth: 2,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      onClick: onClick || undefined,
      plugins: {
        legend: {
          position: "right",
          labels: { color: "#94a3b8", font: { size: 11 }, padding: 12, boxWidth: 12 },
        },
        tooltip: {
          callbacks: {
            label: ctx => ` ${ctx.label}: ${ctx.parsed}`,
          },
        },
      },
    },
  });
}

function renderOrigen(data) {
  // Main canvas removed; data stored globally and rendered in panel
  const labels = data.map(d => fixStr(d.label));
  const counts = data.map(d => d.count);
  makeDoughnut("chart-origen", labels, counts); // silently skipped if canvas absent
}

function renderLostReasons(data) {
  // Main canvas removed; data stored globally and rendered in panel
  lostReasonsData = data;
  const labels = data.map(d => fixStr(d.label));
  const counts = data.map(d => d.count);
  makeDoughnut("chart-lost-reasons", labels, counts); // silently skipped if canvas absent
}

function showDrill(reason) {
  const section = document.getElementById("lost-drill-section");
  if (!section) return;
  document.getElementById("lost-drill-title").textContent  = `Motivo: ${fixStr(reason.label)}`;
  document.getElementById("lost-drill-summary").textContent = `${reason.count} oportunidad${reason.count !== 1 ? "es" : ""} · ${reason.total_hours} hs`;
  document.getElementById("lost-drill-body").innerHTML = (reason.opportunities || []).map(o => `
    <tr class="hover:bg-slate-700/30 transition-colors">
      <td class="py-1.5 pr-3 text-slate-100">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client)}</td>
      <td class="py-1.5 text-center text-slate-300">${o.horas ?? "—"}</td>
    </tr>`).join("");
  section.classList.remove("hidden");
  section.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function closeDrill() {
  document.getElementById("lost-drill-section")?.classList.add("hidden");
}

// ---------------------------------------------------------------------------
// KPI drill-down (Ganadas)
// ---------------------------------------------------------------------------

let kpiDetailData = null;
let _b3SummaryData = null; // summary payload for B3 suspended card counts
let _kpiDrillType = null;

function showKpiDrill(type) {
  if (!kpiDetailData) return;
  const section = document.getElementById("kpi-drill-section");
  if (!section) return;
  _kpiDrillType = type;

  const labels = {
    active: "Oportunidades Activas (etapas 1–8)",
    won:    "Ganadas",
    lost:   "Perdidas",
  };
  const allOpps   = kpiDetailData[type] || [];
  const showStage = type === "active";
  const showHoras = type !== "active";
  const showMotivo = type === "lost";

  // Save all opps for filtering; filtered opps in lastKpiDrillMeta.opps
  lastKpiDrillMeta = { allOpps, opps: allOpps, showStage, showHoras, showMotivo };
  registerTableSort("kpi-drill-body", () => _renderKpiDrillBody());

  const year = kpiDetailData.year || _kpiDrillYear;
  document.getElementById("kpi-drill-title").textContent   = `${labels[type] || "Detalle"} ${type !== "active" ? year : ""}`.trim();
  document.getElementById("kpi-drill-summary").textContent = `${allOpps.length} oportunidad${allOpps.length !== 1 ? "es" : ""}`;

  // Year selector (only for won/lost)
  const yearWrap = document.getElementById("kpi-drill-year-wrap");
  const yearSel  = document.getElementById("kpi-drill-year-select");
  if (yearWrap) yearWrap.classList.toggle("hidden", type === "active");
  if (yearSel && type !== "active" && !yearSel.options.length) {
    const curY = new Date().getFullYear();
    for (let y = curY; y >= curY - 5; y--) {
      const opt = document.createElement("option");
      opt.value = y; opt.textContent = y;
      if (y === _kpiDrillYear) opt.selected = true;
      yearSel.appendChild(opt);
    }
  }
  if (yearSel) yearSel.value = _kpiDrillYear;

  // Seller filter (won/lost only)
  const sellerWrap = document.getElementById("kpi-drill-seller-wrap");
  const sellerSel  = document.getElementById("kpi-drill-seller-select");
  if (sellerWrap) sellerWrap.classList.toggle("hidden", type === "active");
  if (sellerSel && type !== "active") {
    const sellers = ["", ...new Set(allOpps.map(o => o.seller).filter(Boolean))].sort();
    sellerSel.innerHTML = `<option value="">Todos los vendedores</option>` +
      sellers.filter(Boolean).map(s => `<option value="${s}">${fixStr(s)}</option>`).join("");
  }

  // Charts visibility
  const chartsDiv  = document.getElementById("kpi-drill-charts");
  const motivosWrap = document.getElementById("kpi-drill-motivos-wrap");
  if (chartsDiv) chartsDiv.classList.toggle("hidden", type === "active");
  if (motivosWrap) motivosWrap.classList.toggle("hidden", !showMotivo);

  _renderKpiDrillBody();
  _renderKpiDrillSellerRanking(type !== "active" ? allOpps : null, type === "lost" ? "red" : "emerald");
  if (showMotivo) _renderKpiDrillMotivos(allOpps);

  section.classList.remove("hidden");
  section.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function filterKpiDrill() {
  const sellerSel = document.getElementById("kpi-drill-seller-select");
  const seller    = sellerSel?.value || "";
  const { allOpps, showStage, showHoras, showMotivo } = lastKpiDrillMeta;
  const filtered  = seller ? allOpps.filter(o => o.seller === seller) : allOpps;
  lastKpiDrillMeta.opps = filtered;
  _renderKpiDrillBody();
  _renderKpiDrillSellerRanking(allOpps, _kpiDrillType === "lost" ? "red" : "emerald");
  if (showMotivo) _renderKpiDrillMotivos(filtered);
}

async function changeKpiDrillYear(year) {
  _kpiDrillYear = parseInt(year);
  // Refetch kpi-detail with new year
  try {
    kpiDetailData = await fetchKpiDetail(_kpiDrillYear);
    if (_kpiDrillType) showKpiDrill(_kpiDrillType);
  } catch {}
}

function _renderKpiDrillSellerRanking(opps, color = "emerald") {
  const wrap = document.getElementById("kpi-drill-seller-ranking");
  if (!wrap) return;
  if (!opps || !opps.length) { wrap.innerHTML = ""; return; }

  const map = {};
  opps.forEach(o => {
    const s = o.seller || "Sin vendedor";
    if (!map[s]) map[s] = { count: 0, horas: 0 };
    map[s].count++;
    map[s].horas += o.horas ?? 0;
  });
  const rows = Object.entries(map).sort((a, b) => b[1].horas - a[1].horas);
  const maxH = rows[0]?.[1].horas || 1;
  const barColor  = color === "red" ? "bg-red-500"     : "bg-emerald-500";
  const textColor = color === "red" ? "text-red-400"   : "text-emerald-400";

  wrap.innerHTML = `
    <h3 class="text-xs font-semibold text-slate-400 uppercase tracking-wider mb-3">Ranking por vendedor</h3>
    <div class="space-y-2">
      ${rows.map(([seller, d], i) => `
        <div class="flex items-center gap-3 text-xs">
          <span class="text-slate-500 w-4 text-right">${i + 1}</span>
          <span class="text-slate-300 w-40 truncate">${fixStr(seller)}</span>
          <div class="flex-1 bg-slate-700 rounded-full h-2" style="min-width:4rem">
            <div class="${barColor} h-2 rounded-full" style="width:${Math.round(d.horas / maxH * 100)}%"></div>
          </div>
          <span class="${textColor} font-medium w-16 text-right">${d.horas} hs</span>
          <span class="text-slate-500 w-20 text-right">${d.count} opp${d.count !== 1 ? "s" : ""}</span>
        </div>`).join("")}
    </div>`;
}

function _renderKpiDrillMotivos(opps) {
  const canvas = document.getElementById("kpi-drill-motivos-chart");
  if (!canvas) return;
  const map = {};
  opps.forEach(o => {
    const m = o.motivo || "Sin motivo";
    map[m] = (map[m] || 0) + 1;
  });
  const entries = Object.entries(map).sort((a, b) => b[1] - a[1]);
  const labels  = entries.map(([k]) => fixStr(k));
  const counts  = entries.map(([, v]) => v);
  makeDoughnut("kpi-drill-motivos-chart", labels, counts);
}

let _kpiDrillExpandedMonths = new Set(); // months expanded in grouped view

function _renderKpiDrillBody() {
  const { opps, showStage, showHoras, showMotivo } = lastKpiDrillMeta;
  const tbody = document.getElementById("kpi-drill-body");
  if (!tbody) return;

  const isGrouped = _kpiDrillType === "won" || _kpiDrillType === "lost";
  const horasColor = _kpiDrillType === "lost" ? "text-red-400" : "text-emerald-400";

  // Won / Lost: grouped by month hierarchy
  if (isGrouped) {
    const thContent =
      `<th class="py-1.5 pr-2 w-5 font-medium"></th>` +
      `<th class="text-left py-1.5 pr-3 font-medium">Mes / Oportunidad</th>` +
      `<th class="text-left py-1.5 pr-3 font-medium">Cliente</th>` +
      `<th class="text-left py-1.5 pr-3 font-medium">Vendedor</th>` +
      `<th class="text-center py-1.5 font-medium">Horas</th>` +
      (showMotivo ? `<th class="text-left py-1.5 font-medium">Motivo</th>` : "");
    writeThead("kpi-drill-thead", thContent);

    // Group by month descending
    const byMonth = {};
    for (const o of opps) {
      const m = o.month || "Sin fecha";
      if (!byMonth[m]) byMonth[m] = [];
      byMonth[m].push(o);
    }
    const months = Object.keys(byMonth).sort((a, b) => {
      if (a === "Sin fecha") return 1;
      if (b === "Sin fecha") return -1;
      return b.localeCompare(a); // descending
    });

    const rows = [];
    let grandTotal = 0;

    for (const m of months) {
      const monthOpps  = byMonth[m];
      const monthHoras = monthOpps.reduce((s, o) => s + (o.horas ?? 0), 0);
      grandTotal += monthHoras;
      const expanded   = _kpiDrillExpandedMonths.has(m);
      const label      = m === "Sin fecha" ? "Sin fecha" : fmtMonthLabel(m);
      const extraCols  = showMotivo ? `<td class="py-2 text-slate-500 text-xs"></td>` : "";

      rows.push(`
        <tr class="bg-slate-800/50 hover:bg-slate-700/40 cursor-pointer transition-colors"
            onclick="_toggleKpiDrillMonth('${m}')">
          <td class="py-2 pr-2 text-center text-slate-500 select-none text-xs">${expanded ? "▼" : "▶"}</td>
          <td class="py-2 pr-3 text-slate-200 font-semibold text-xs uppercase tracking-wide">
            ${label} <span class="text-slate-500 font-normal">(${monthOpps.length})</span>
          </td>
          <td class="py-2 pr-3 text-slate-500 text-xs"></td>
          <td class="py-2 pr-3 text-slate-500 text-xs"></td>
          <td class="py-2 text-center ${horasColor} font-bold text-xs">${monthHoras || "—"}</td>
          ${extraCols}
        </tr>`);

      if (expanded) {
        for (const o of monthOpps) {
          const motivoCell = showMotivo
            ? `<td class="py-1.5 text-slate-400 text-xs pl-3">${fixStr(o.motivo) || "—"}</td>`
            : "";
          rows.push(`
            <tr class="hover:bg-slate-700/20 transition-colors bg-slate-900/20">
              <td class="py-1.5 pr-2"></td>
              <td class="py-1.5 pr-3 text-slate-100 pl-3">${fixStr(o.name)}</td>
              <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.client)}</td>
              <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.seller)}</td>
              <td class="py-1.5 text-center text-slate-300">${o.horas ?? "—"}</td>
              ${motivoCell}
            </tr>`);
        }
      }
    }

    // Grand total row
    const totalColspan = showMotivo ? 4 : 4;
    rows.push(`
      <tr class="bg-slate-800/60 text-xs border-t border-slate-600">
        <td colspan="4" class="py-1.5 pr-3 text-slate-300 font-semibold">Total (${opps.length})</td>
        <td class="py-1.5 text-center ${horasColor} font-bold">${grandTotal || "—"}</td>
        ${showMotivo ? `<td></td>` : ""}
      </tr>`);

    tbody.innerHTML = rows.join("");
    return;
  }

  // Flat table (active, other types)
  const sorted = applyTableSort("kpi-drill-body", opps, SORT_KEYS_DRILL);
  const thContent =
    makeSortTh("kpi-drill-body", "name",    "left",   "Oportunidad") +
    makeSortTh("kpi-drill-body", "client",  "left",   "Cliente") +
    makeSortTh("kpi-drill-body", "seller",  "left",   "Vendedor") +
    (showStage  ? makeSortTh("kpi-drill-body", "stage",  "left",   "Etapa")  : "") +
    (showHoras  ? makeSortTh("kpi-drill-body", "horas",  "center", "Horas")  : "") +
    (showMotivo ? `<th class="text-left py-1.5 pr-3 font-medium">Motivo</th>` : "");
  writeThead("kpi-drill-thead", thContent);

  const rows = sorted.map(o => `
    <tr class="hover:bg-slate-700/30 transition-colors">
      <td class="py-1.5 pr-3 text-slate-100">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client)}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.seller)}</td>
      ${showStage  ? `<td class="py-1.5 pr-3 text-slate-400">${fixStr(o.stage)}</td>` : ""}
      ${showHoras  ? `<td class="py-1.5 pr-3 text-center text-slate-300">${o.horas ?? "—"}</td>` : ""}
      ${showMotivo ? `<td class="py-1.5 text-slate-400 text-xs">${fixStr(o.motivo) || "—"}</td>` : ""}
    </tr>`);

  const tfCls = "py-1.5 pr-3 text-slate-300 font-semibold border-t border-slate-600 text-xs";
  const baseColspan = 3 + (showStage ? 1 : 0);
  let totalsRow = `<tr class="bg-slate-800/60 text-xs"><td class="${tfCls}" colspan="${baseColspan}">Total (${sorted.length})</td>`;
  if (showHoras) {
    const totalHoras = sorted.reduce((s, o) => s + (o.horas ?? 0), 0);
    totalsRow += `<td class="${tfCls} text-center">${totalHoras}</td>`;
  }
  if (showMotivo) totalsRow += `<td class="${tfCls}"></td>`;
  totalsRow += `</tr>`;
  rows.push(totalsRow);
  tbody.innerHTML = rows.join("");
}

function _toggleKpiDrillMonth(month) {
  if (_kpiDrillExpandedMonths.has(month)) _kpiDrillExpandedMonths.delete(month);
  else _kpiDrillExpandedMonths.add(month);
  _renderKpiDrillBody();
}

function fmtMonthLabel(ym) {
  if (!ym || ym === "Sin fecha") return "Sin fecha";
  const [y, m] = ym.split("-");
  return new Date(+y, +m - 1, 1).toLocaleDateString("es-AR", { month: "long", year: "numeric" });
}

function closeKpiDrill() {
  document.getElementById("kpi-drill-section")?.classList.add("hidden");
}

// ---------------------------------------------------------------------------
// Pipeline por mes (kept; canvas may not exist — silently skipped)
// ---------------------------------------------------------------------------

function fmtMonthShort(ym) {
  if (ym === "Sin fecha") return ym;
  const [y, m] = ym.split("-");
  return new Date(+y, +m - 1, 1).toLocaleDateString("es-AR", { month: "short", year: "2-digit" });
}

function renderPipelineByMonth(data) {
  const ctx = document.getElementById("chart-pipeline-by-month");
  if (!ctx) return; // canvas removed — handled by panel
  if (charts["chart-pipeline-by-month"]) charts["chart-pipeline-by-month"].destroy();
  // ... (kept for backwards-compat; not rendered without canvas)
}

function renderSellers(data) {
  const labels = data.map((s) => fixStr(s.seller));
  const counts = data.map((s) => s.count);
  makeChart("chart-sellers", "bar", labels, [{
    label: "Oportunidades activas",
    data: counts,
    backgroundColor: COLORS.sky,
    borderRadius: 6,
  }], {
    indexAxis: "y",
    plugins: { legend: { display: false } },
  });
}

// ===========================================================================
// KPI PANEL SYSTEM
// ===========================================================================

let currentKpiView      = null;   // null | 'prospects' | 'active' | 'lost' | 'suspended'
let currentAnalyticsView = null;  // null | 'age' | 'stage-time' | 'conversion' | 'close' | 'stagnant'
let lastAnalyticsData   = null;

let funnelMode = 'normal'; // 'normal' | 'ponderado'
let pbmMode    = 'normal'; // 'normal' | 'ponderado'

// Global cached data for panels
let lastPipelineData   = null;
let lastPbmData        = null;
let lastOrigenData     = null;
let lastLostData       = null;
let lastOppByMonthData = null;

// Active panel state
let allActiveOppsForPanel = [];
let expandedMonthP        = null;
let lostReasonsDataP      = [];
let lostMotivoFilter      = null;   // null = no filter, string = filter by this motivo label

// ---------------------------------------------------------------------------
// Panel navigation
// ---------------------------------------------------------------------------

function setKpiView(view) {
  // Toggle: clicking the same view closes it
  if (currentKpiView === view) {
    closeKpiView();
    return;
  }

  currentKpiView = view;

  // Hide all panels
  ["panel-suspended", "panel-prospects", "panel-active", "panel-lost"].forEach(id => {
    document.getElementById(id)?.classList.add("hidden");
  });

  // Clear card highlights
  document.getElementById("kpi-card-prospects")?.classList.remove("border-slate-400");
  document.getElementById("kpi-card-active")?.classList.remove("border-indigo-500");
  document.getElementById("kpi-card-lost")?.classList.remove("border-red-500");
  document.getElementById("kpi-card-suspended")?.classList.remove("border-amber-500");

  // Show selected panel + highlight card
  if (view === "suspended") {
    document.getElementById("panel-suspended")?.classList.remove("hidden");
    document.getElementById("kpi-card-suspended")?.classList.add("border-amber-500");
    renderSuspendedPanel();
  } else if (view === "prospects") {
    document.getElementById("panel-prospects")?.classList.remove("hidden");
    document.getElementById("kpi-card-prospects")?.classList.add("border-slate-400");
    renderProspectsPanel();
  } else if (view === "active") {
    document.getElementById("panel-active")?.classList.remove("hidden");
    document.getElementById("kpi-card-active")?.classList.add("border-indigo-500");
    renderActivePanel();
  } else if (view === "lost") {
    document.getElementById("panel-lost")?.classList.remove("hidden");
    document.getElementById("kpi-card-lost")?.classList.add("border-red-500");
    renderLostPanel();
  }

  // Scroll to panel
  document.getElementById(`panel-${view}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function closeKpiView() {
  currentKpiView = null;
  ["panel-suspended", "panel-prospects", "panel-active", "panel-lost"].forEach(id => {
    document.getElementById(id)?.classList.add("hidden");
  });
  document.getElementById("kpi-card-prospects")?.classList.remove("border-slate-400");
  document.getElementById("kpi-card-active")?.classList.remove("border-indigo-500");
  document.getElementById("kpi-card-lost")?.classList.remove("border-red-500");
  document.getElementById("kpi-card-suspended")?.classList.remove("border-amber-500");
}

// ===========================================================================
// ANALYTICS PANEL SYSTEM
// ===========================================================================

const ANALYTICS_VIEWS = ['age', 'stage-time', 'conversion', 'close', 'stagnant', 'lead-conv'];

function setAnalyticsView(view) {
  if (currentAnalyticsView === view) {
    closeAnalyticsView();
    return;
  }
  currentAnalyticsView = view;

  // Hide all analytics panels
  ANALYTICS_VIEWS.forEach(v => {
    document.getElementById(`panel-analytics-${v}`)?.classList.add("hidden");
  });

  // Clear all card highlights
  ANALYTICS_VIEWS.forEach(v => {
    document.getElementById(`analytics-card-${v}`)?.classList.remove(
      "border-cyan-500","border-violet-500","border-emerald-500","border-sky-500","border-orange-500"
    );
  });

  const highlightMap = {
    "age":        "border-cyan-500",
    "stage-time": "border-violet-500",
    "conversion": "border-emerald-500",
    "close":      "border-sky-500",
    "stagnant":   "border-orange-500",
    "lead-conv":  "border-teal-500",
  };

  document.getElementById(`panel-analytics-${view}`)?.classList.remove("hidden");
  document.getElementById(`analytics-card-${view}`)?.classList.add(highlightMap[view] || "");

  if (lastAnalyticsData) {
    renderAnalyticsPanel(view, lastAnalyticsData);
  }

  document.getElementById(`panel-analytics-${view}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function closeAnalyticsView() {
  currentAnalyticsView = null;
  ANALYTICS_VIEWS.forEach(v => {
    document.getElementById(`panel-analytics-${v}`)?.classList.add("hidden");
    document.getElementById(`analytics-card-${v}`)?.classList.remove(
      "border-cyan-500","border-violet-500","border-emerald-500","border-sky-500","border-orange-500"
    );
  });
}

// ── Temperatura de las Oportunidades ─────────────────────────────────────────
let _temperaturaData = null;

function renderTemperaturaCard(data) {
  _temperaturaData = data;
  const total = (data.opportunities || []).length;
  setEl("kpi-temperatura-count", total);
  setEl("b2-kpi-temperatura", total);
  // If panel is open, refresh it
  if (!document.getElementById("temperatura-panel")?.classList.contains("hidden")) {
    _renderTemperaturaPanel();
  }
  if (_b2ActivePanel === "temperatura") _b2RenderTemperaturaTable();
}

async function toggleTemperaturaPanel() {
  const panel = document.getElementById("temperatura-panel");
  if (!panel) return;
  const isHidden = panel.classList.contains("hidden");
  panel.classList.toggle("hidden", !isHidden);
  if (!isHidden) return;
  if (!_temperaturaData) {
    const tbody = document.getElementById("temperatura-panel-body");
    if (tbody) tbody.innerHTML = `<tr><td colspan="8" class="text-center py-8 text-slate-500">Cargando...</td></tr>`;
    try {
      const res = await fetch(`${API_BASE}/crm/temperatura?tag_id=${globalTagId}`);
      if (res.ok) {
        const data = await res.json();
        _temperaturaData = data;
        setEl("kpi-temperatura-count", (data.opportunities || []).length);
        setEl("b2-kpi-temperatura", (data.opportunities || []).length);
      }
    } catch (e) { console.error("temperatura fetch error", e); }
  }
  _renderTemperaturaPanel();
}

function _renderTemperaturaPanel() {
  const opps = (_temperaturaData?.opportunities || []);
  const tbody = document.getElementById("temperatura-panel-body");
  const summary = document.getElementById("temperatura-panel-summary");
  if (summary) summary.textContent = `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""} con campos de calificación vacíos`;
  if (!tbody) return;

  if (!opps.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="text-center py-8 text-slate-500">Todas las oportunidades están completamente calificadas 🎉</td></tr>`;
    return;
  }

  const missingBadge = (field, missing) => missing.includes(field)
    ? `<span class="px-1 py-0.5 rounded bg-red-900/60 text-red-300" style="font-size:10px">Vacío</span>`
    : `<span class="text-slate-500">—</span>`;

  const todayIso2 = new Date().toISOString().slice(0, 10);
  tbody.innerHTML = opps.map(o => {
    const na = o.next_activity || "";
    const naFmt = na ? na.slice(8,10)+"/"+na.slice(5,7)+"/"+na.slice(2,4) : "—";
    const naColor = na ? (na < todayIso2 ? "text-red-400" : "text-emerald-400") : "text-slate-600";
    return `<tr class="hover:bg-slate-700/30 transition-colors" style="font-size:11px">
      <td class="py-1.5 pr-2 text-slate-100 font-medium truncate" style="max-width:160px" title="${fixStr(o.name)}">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-2 text-slate-400 truncate" style="max-width:130px" title="${fixStr(o.client)}">${fixStr(o.client) || "—"}</td>
      <td class="py-1.5 pr-2 text-slate-400 whitespace-nowrap">${fixStr(o.seller) || "—"}</td>
      <td class="py-1.5 pr-2 text-slate-300 whitespace-nowrap">${fixStr(o.stage) || "—"}</td>
      <td class="py-1.5 pr-2 text-center ${naColor} whitespace-nowrap">${naFmt}</td>
      <td class="py-1.5 pr-2 text-center whitespace-nowrap">
        ${o.presupuesto ? `<span class="text-slate-300">${fixStr(o.presupuesto)}</span>` : missingBadge("¿Tiene Presupuesto?", o.missing)}
      </td>
      <td class="py-1.5 pr-2 text-center whitespace-nowrap">
        ${o.timing ? `<span class="text-slate-300">${fixStr(o.timing)}</span>` : missingBadge("Timing del Proyecto", o.missing)}
      </td>
      <td class="py-1.5 pr-2 text-center whitespace-nowrap">
        ${o.decisor ? `<span class="text-slate-300">${fixStr(o.decisor)}</span>` : missingBadge("Decisor", o.missing)}
      </td>
      <td class="py-1.5 text-center whitespace-nowrap">
        ${o.prioridad ? `<span class="text-slate-300">${fixStr(o.prioridad)}</span>` : missingBadge("Prioridad Cliente", o.missing)}
      </td>
    </tr>`;
  }).join("");
}

function renderAnalyticsCards(data) {
  lastAnalyticsData = data;
  _b2PopulateCards(); // refresh B2 stagnant card with analytics data
  if (_b2ActivePanel === "stagnant") _b2RenderStagnantTables(); // refresh detail if open
  _b4PopulateCards(); // refresh B4 analytics block

  // Edad del pipeline
  const age = data.pipeline_age || {};
  setEl("analytics-age", age.avg_days != null ? `${age.avg_days}d` : "—");
  setEl("analytics-age-sub", `${age.count} oportunidades activas`);

  // Tiempo por etapa — show weighted avg across stages with data
  const stages = data.avg_time_per_stage || [];
  const stagesWithData = stages.filter(s => s.avg_days != null);
  const overallAvgStage = stagesWithData.length
    ? Math.round(stagesWithData.reduce((sum, s) => sum + s.avg_days, 0) / stagesWithData.length)
    : null;
  setEl("analytics-stage-time", overallAvgStage != null ? `${overallAvgStage}d` : "—");
  setEl("analytics-stage-time-sub", stagesWithData.length
    ? `${stagesWithData.length} etapas con datos`
    : "sin datos de historial");

  // Conversión etapa a etapa — show minimum rate (bottleneck)
  const convRates = (data.stage_conversion || []).filter(s => s.rate !== null).map(s => s.rate);
  const minRate = convRates.length ? Math.min(...convRates) : null;
  setEl("analytics-conversion", minRate != null ? `${minRate}%` : "—");
  setEl("analytics-conversion-sub", minRate != null ? "tasa mínima (cuello de botella)" : "sin datos");

  // Tiempo de cierre
  const close = data.avg_close_time || {};
  setEl("analytics-close", close.avg_days != null ? `${close.avg_days}d` : "—");
  setEl("analytics-close-sub", `${close.count || 0} oportunidades ganadas`);

  // Estancadas
  const stag = data.stagnant || {};
  setEl("analytics-stagnant", stag.count != null ? fmt(stag.count) : "—");
  setEl("analytics-stagnant-sub", `+${stag.threshold_days || 30} días sin movimiento`);

  // Re-render the open panel if any
  if (currentAnalyticsView) {
    renderAnalyticsPanel(currentAnalyticsView, data);
  }
}

function renderAnalyticsPanel(view, data) {
  switch (view) {
    case "age":        renderAnalyticsPanelAge(data.pipeline_age);       break;
    case "stage-time": renderAnalyticsPanelStageTime(data.avg_time_per_stage); break;
    case "conversion": renderAnalyticsPanelConversion(data.stage_conversion);  break;
    case "close":      renderAnalyticsPanelClose(data.avg_close_time);   break;
    case "stagnant":   renderAnalyticsPanelStagnant(data.stagnant);      break;
    case "lead-conv":  fetchAndRenderLeadConversion();                    break;
  }
}

// ── Edad del pipeline ────────────────────────────────────────────────────────

function ageDaysColor(d) {
  if (d <= 30) return "bg-emerald-500/20 text-emerald-400";
  if (d <= 60) return "bg-amber-400/20 text-amber-400";
  if (d <= 90) return "bg-orange-500/20 text-orange-400";
  return "bg-red-500/20 text-red-400";
}

function renderAnalyticsPanelAge(data) {
  if (!data) return;
  const opps = data.opportunities || [];
  const countEl = document.getElementById("analytics-age-count");
  if (countEl) countEl.textContent =
    `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""} · promedio: ${data.avg_days} días`;

  registerTableSort("analytics-age-body", () => renderAnalyticsPanelAge(lastAnalyticsData?.pipeline_age));

  const tbody = document.getElementById("analytics-age-body");
  if (!tbody) return;

  const sorted = applyTableSort("analytics-age-body", opps, SORT_KEYS_AGE);
  const thContent =
    makeSortTh("analytics-age-body", "name",     "left",   "Oportunidad") +
    makeSortTh("analytics-age-body", "client",   "left",   "Cliente") +
    makeSortTh("analytics-age-body", "seller",   "left",   "Vendedor") +
    makeSortTh("analytics-age-body", "stage",    "left",   "Etapa") +
    `<th class="text-center py-1.5 pr-3 font-medium">Creación</th>` +
    makeSortTh("analytics-age-body", "age_days", "center", "Edad");
  writeThead("analytics-age-thead", thContent);

  if (!sorted.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="text-center py-8 text-slate-500">Sin datos</td></tr>`;
    return;
  }

  const ageRows = sorted.map(o => {
    const cls = ageDaysColor(o.age_days);
    const dateFmt = o.create_date
      ? new Date(o.create_date + "T00:00:00").toLocaleDateString("es-AR", {day:"2-digit",month:"2-digit",year:"2-digit"})
      : "—";
    return `
      <tr class="hover:bg-slate-700/30 transition-colors">
        <td class="py-1.5 pr-3 text-slate-100 font-medium">${fixStr(o.name)}</td>
        <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client)}</td>
        <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.seller)}</td>
        <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.stage)}</td>
        <td class="py-1.5 pr-3 text-center text-slate-400">${dateFmt}</td>
        <td class="py-1.5 text-center">
          <span class="px-1.5 py-0.5 rounded-full text-xs ${cls}">${o.age_days}d</span>
        </td>
      </tr>`;
  });
  const avgAge = sorted.length
    ? Math.round(sorted.reduce((s, o) => s + (o.age_days ?? 0), 0) / sorted.length) : 0;
  const agtfCls = "py-1.5 text-slate-300 font-semibold border-t border-slate-600 text-xs";
  ageRows.push(`
    <tr class="bg-slate-800/60 text-xs">
      <td class="${agtfCls} pr-3" colspan="5">Promedio (${sorted.length})</td>
      <td class="${agtfCls} text-center">${avgAge}d</td>
    </tr>`);
  tbody.innerHTML = ageRows.join("");
}

// ── Tiempo promedio por etapa ─────────────────────────────────────────────────

function renderAnalyticsPanelStageTime(stages) {
  if (!stages || !stages.length) return;

  // Chart
  const ctx = document.getElementById("chart-stage-time-a");
  if (ctx) {
    if (charts["chart-stage-time-a"]) charts["chart-stage-time-a"].destroy();
    const labels = stages.map(s => fixStr(s.stage));
    const values = stages.map(s => s.avg_days ?? 0);
    charts["chart-stage-time-a"] = new Chart(ctx, {
      type: "bar",
      data: {
        labels,
        datasets: [{
          label: "Días promedio",
          data: values,
          backgroundColor: COLORS.violet,
          borderRadius: 5,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        indexAxis: "y",
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: c => ` ${c.parsed.x} días` } },
        },
        scales: {
          x: { ticks: { color: "#64748b" }, grid: { color: "#334155" } },
          y: { ticks: { color: "#94a3b8", font: { size: 10 } }, grid: { color: "#1e293b" } },
        },
      },
    });
  }

  // Table
  const tbody = document.getElementById("analytics-stage-time-body");
  if (!tbody) return;
  registerTableSort("analytics-stage-time-body", () => renderAnalyticsPanelStageTime(lastAnalyticsData?.avg_time_per_stage));
  const stageSorted = applyTableSort("analytics-stage-time-body", stages, SORT_KEYS_STAGE_TIME);
  const stageThContent =
    makeSortTh("analytics-stage-time-body", "stage",        "left",   "Etapa") +
    makeSortTh("analytics-stage-time-body", "avg_days",     "center", "Días Prom.") +
    makeSortTh("analytics-stage-time-body", "sample_count", "center", "Muestras");
  writeThead("analytics-stage-time-thead", stageThContent);
  const stageRows = stageSorted.map(s => {
    const avgText = s.avg_days != null ? `${s.avg_days}d` : "—";
    const color   = s.avg_days == null ? "text-slate-500"
                  : s.avg_days <= 14   ? "text-emerald-400"
                  : s.avg_days <= 30   ? "text-amber-400"
                  : s.avg_days <= 60   ? "text-orange-400"
                  : "text-red-400";
    return `
      <tr class="hover:bg-slate-700/30 transition-colors">
        <td class="py-1.5 pr-3 text-slate-300">${fixStr(s.stage)}</td>
        <td class="py-1.5 pr-3 text-center font-semibold ${color}">${avgText}</td>
        <td class="py-1.5 text-center text-slate-500">${s.sample_count}</td>
      </tr>`;
  });
  // Totals: sum samples, weighted average of days
  const totalSamples = stageSorted.reduce((s, r) => s + (r.sample_count ?? 0), 0);
  const weightedDays = totalSamples > 0
    ? Math.round(stageSorted.reduce((s, r) => s + (r.avg_days ?? 0) * (r.sample_count ?? 0), 0) / totalSamples)
    : null;
  const stfCls = "py-1.5 text-slate-300 font-semibold border-t border-slate-600 text-xs";
  stageRows.push(`
    <tr class="bg-slate-800/60 text-xs">
      <td class="${stfCls} pr-3">Total / Promedio</td>
      <td class="${stfCls} pr-3 text-center">${weightedDays != null ? weightedDays + "d" : "—"}</td>
      <td class="${stfCls} text-center">${totalSamples}</td>
    </tr>`);
  tbody.innerHTML = stageRows.join("");
}

// ── Conversión etapa a etapa ──────────────────────────────────────────────────

function renderAnalyticsPanelConversion(stages) {
  if (!stages || !stages.length) return;

  // Only rows with a "next" stage (last stage has no rate)
  const withRate = stages.filter(s => s.rate !== null);

  // Chart — horizontal bar of rates
  const ctx = document.getElementById("chart-conversion-a");
  if (ctx) {
    if (charts["chart-conversion-a"]) charts["chart-conversion-a"].destroy();
    const labels = withRate.map(s => fixStr(s.stage) + " →");
    const values = withRate.map(s => s.rate);
    const bgs    = values.map(r => r >= 60 ? COLORS.emerald : r >= 30 ? COLORS.amber : COLORS.rose);
    charts["chart-conversion-a"] = new Chart(ctx, {
      type: "bar",
      data: {
        labels,
        datasets: [{
          label: "Tasa de avance (%)",
          data: values,
          backgroundColor: bgs,
          borderRadius: 5,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        indexAxis: "y",
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: c => ` ${c.parsed.x}%` } },
        },
        scales: {
          x: { min: 0, max: 100, ticks: { color: "#64748b", callback: v => `${v}%` }, grid: { color: "#334155" } },
          y: { ticks: { color: "#94a3b8", font: { size: 10 } }, grid: { color: "#1e293b" } },
        },
      },
    });
  }

  // Table
  const tbody = document.getElementById("analytics-conversion-body");
  if (!tbody) return;
  registerTableSort("analytics-conversion-body", () => renderAnalyticsPanelConversion(lastAnalyticsData?.stage_conversion));
  const convSorted = applyTableSort("analytics-conversion-body", stages, SORT_KEYS_CONV);
  const convThContent =
    makeSortTh("analytics-conversion-body", "stage",    "left",   "Etapa") +
    makeSortTh("analytics-conversion-body", "entered",  "center", "Entraron") +
    makeSortTh("analytics-conversion-body", "advanced", "center", "Avanzaron") +
    makeSortTh("analytics-conversion-body", "rate",     "center", "Tasa");
  writeThead("analytics-conversion-thead", convThContent);
  const convRows = convSorted.map(s => {
    const rateTxt = s.rate != null ? `${s.rate}%` : "—";
    const rateColor = s.rate == null ? "text-slate-500"
                    : s.rate >= 60   ? "text-emerald-400"
                    : s.rate >= 30   ? "text-amber-400"
                    : "text-red-400";
    const advTxt = s.advanced != null ? s.advanced : "—";
    return `
      <tr class="hover:bg-slate-700/30 transition-colors">
        <td class="py-1.5 pr-3 text-slate-300">${fixStr(s.stage)}</td>
        <td class="py-1.5 pr-3 text-center text-slate-400">${s.entered}</td>
        <td class="py-1.5 pr-3 text-center text-slate-400">${advTxt}</td>
        <td class="py-1.5 text-center font-semibold ${rateColor}">${rateTxt}</td>
      </tr>`;
  });
  // Totals: sum entered and advanced (rate % excluded)
  const totEntered  = convSorted.reduce((s, r) => s + (r.entered  ?? 0), 0);
  const totAdvanced = convSorted.reduce((s, r) => s + (r.advanced ?? 0), 0);
  const ctfCls = "py-1.5 text-slate-300 font-semibold border-t border-slate-600 text-xs";
  convRows.push(`
    <tr class="bg-slate-800/60 text-xs">
      <td class="${ctfCls} pr-3">Total</td>
      <td class="${ctfCls} pr-3 text-center">${totEntered}</td>
      <td class="${ctfCls} pr-3 text-center">${totAdvanced}</td>
      <td class="${ctfCls}"></td>
    </tr>`);
  tbody.innerHTML = convRows.join("");
}

// ── Tiempo promedio de cierre ─────────────────────────────────────────────────

function renderAnalyticsPanelClose(data) {
  if (!data) return;
  const opps = data.opportunities || [];
  const countEl = document.getElementById("analytics-close-count");
  if (countEl) countEl.textContent =
    `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""} ganadas · promedio: ${data.avg_days} días`;

  registerTableSort("analytics-close-body", () => renderAnalyticsPanelClose(lastAnalyticsData?.avg_close_time));

  const tbody = document.getElementById("analytics-close-body");
  if (!tbody) return;

  const closeSorted = applyTableSort("analytics-close-body", opps, SORT_KEYS_CLOSE);
  const closeThContent =
    makeSortTh("analytics-close-body", "name",   "left",   "Oportunidad") +
    makeSortTh("analytics-close-body", "client", "left",   "Cliente") +
    makeSortTh("analytics-close-body", "seller", "left",   "Vendedor") +
    makeSortTh("analytics-close-body", "days",   "center", "Días");
  writeThead("analytics-close-thead", closeThContent);

  if (!closeSorted.length) {
    tbody.innerHTML = `<tr><td colspan="4" class="text-center py-8 text-slate-500">Sin oportunidades ganadas este año</td></tr>`;
    return;
  }
  const closeRows = closeSorted.map(o => {
    const color = o.days <= 30  ? "text-emerald-400"
                : o.days <= 90  ? "text-amber-400"
                : o.days <= 180 ? "text-orange-400"
                : "text-red-400";
    return `
      <tr class="hover:bg-slate-700/30 transition-colors">
        <td class="py-1.5 pr-3 text-slate-100 font-medium">${fixStr(o.name)}</td>
        <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client)}</td>
        <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.seller)}</td>
        <td class="py-1.5 text-center font-semibold ${color}">${o.days}d</td>
      </tr>`;
  });
  const avgDays = closeSorted.length ? Math.round(closeSorted.reduce((s, o) => s + (o.days ?? 0), 0) / closeSorted.length) : 0;
  const cltfCls = "py-1.5 text-slate-300 font-semibold border-t border-slate-600 text-xs";
  closeRows.push(`
    <tr class="bg-slate-800/60 text-xs">
      <td class="${cltfCls} pr-3" colspan="3">Promedio (${closeSorted.length})</td>
      <td class="${cltfCls} text-center">${avgDays}d</td>
    </tr>`);
  tbody.innerHTML = closeRows.join("");
}

// ── Oportunidades estancadas ──────────────────────────────────────────────────

function stagnantDaysBg(d) {
  if (d <= 60) return "bg-amber-400/20 text-amber-400";
  if (d <= 90) return "bg-orange-500/20 text-orange-400";
  return "bg-red-500/20 text-red-400";
}

function renderAnalyticsPanelStagnant(data) {
  if (!data) return;
  window._lastStagnantData = data;
  const allOpps = data.opportunities || [];

  // Populate stage filter (only on first call or when stages change)
  const stageSelect = document.getElementById("stagnant-filter-stage");
  if (stageSelect) {
    const stages = [...new Set(allOpps.map(o => o.stage).filter(Boolean))].sort();
    const currentVal = stageSelect.value;
    stageSelect.innerHTML = `<option value="">Todas las etapas</option>` +
      stages.map(s => `<option value="${s}" ${s === currentVal ? "selected" : ""}>${s}</option>`).join("");
  }

  const filterStage = stageSelect?.value || "";
  const opps = filterStage ? allOpps.filter(o => o.stage === filterStage) : allOpps;

  const countEl = document.getElementById("analytics-stagnant-count");
  if (countEl) countEl.textContent =
    `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""} sin movimiento en más de ${data.threshold_days || 30} días`;

  registerTableSort("analytics-stagnant-body", () => renderAnalyticsPanelStagnant(window._lastStagnantData));

  const tbody = document.getElementById("analytics-stagnant-body");
  if (!tbody) return;

  const stagSorted = applyTableSort("analytics-stagnant-body", opps, SORT_KEYS_STAGNANT);
  const stagThContent =
    makeSortTh("analytics-stagnant-body", "name",          "left",   "Oportunidad") +
    makeSortTh("analytics-stagnant-body", "client",        "left",   "Cliente") +
    makeSortTh("analytics-stagnant-body", "seller",        "left",   "Vendedor") +
    makeSortTh("analytics-stagnant-body", "stage",         "left",   "Etapa") +
    makeSortTh("analytics-stagnant-body", "priority",      "center", "Prior.") +
    `<th class="text-center py-1.5 pr-3 font-medium">Últ. mov.</th>` +
    makeSortTh("analytics-stagnant-body", "last_response", "center", "Últ. resp. cliente") +
    makeSortTh("analytics-stagnant-body", "days_stagnant", "center", "Días estanc.");
  writeThead("analytics-stagnant-thead", stagThContent);

  if (!stagSorted.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="text-center py-8 text-slate-500">No hay oportunidades estancadas 🎉</td></tr>`;
    return;
  }
  const stagRows = stagSorted.map(o => {
    const cls = stagnantDaysBg(o.days_stagnant);
    return `
      <tr class="hover:bg-slate-700/30 transition-colors">
        <td class="py-1.5 pr-3 text-slate-100 font-medium">${fixStr(o.name)}</td>
        <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client)}</td>
        <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.seller)}</td>
        <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.stage)}</td>
        <td class="py-1.5 pr-3 text-center">${fmtPriority(o.priority)}</td>
        <td class="py-1.5 pr-3 text-center text-slate-400">${o.last_move_date}</td>
        <td class="py-1.5 pr-3 text-center ${o.last_response ? "text-slate-300" : "text-slate-600"}">${o.last_response || "—"}</td>
        <td class="py-1.5 text-center">
          <span class="px-1.5 py-0.5 rounded-full text-xs ${cls}">${o.days_stagnant}d</span>
        </td>
      </tr>`;
  });
  const avgStagnant = stagSorted.length
    ? Math.round(stagSorted.reduce((s, o) => s + (o.days_stagnant ?? 0), 0) / stagSorted.length) : 0;
  const sgtfCls = "py-1.5 text-slate-300 font-semibold border-t border-slate-600 text-xs";
  stagRows.push(`
    <tr class="bg-slate-800/60 text-xs">
      <td class="${sgtfCls} pr-3" colspan="7">Promedio (${stagSorted.length})</td>
      <td class="${sgtfCls} text-center">${avgStagnant}d</td>
    </tr>`);
  tbody.innerHTML = stagRows.join("");
}

// ---------------------------------------------------------------------------
// PANEL: PROSPECTOS
// ---------------------------------------------------------------------------

function filterProspects() {
  const sellerVal = document.getElementById("prospects-seller-select")?.value || "";
  const search    = (document.getElementById("prospects-search")?.value || "").toLowerCase().trim();

  const filtered = lastProspectsData.filter(o => {
    if (sellerVal && (o.seller || "") !== sellerVal) return false;
    if (search) {
      const hay = `${o.name} ${o.client}`.toLowerCase();
      if (!hay.includes(search)) return false;
    }
    return true;
  });

  const countEl = document.getElementById("prospects-count");
  if (countEl) countEl.textContent = `${filtered.length} prospecto${filtered.length !== 1 ? "s" : ""}`;
  renderTable(filtered, false, "prospects-body", "prospects-thead");
}

async function renderProspectsPanel() {
  const countEl = document.getElementById("prospects-count");
  if (countEl) countEl.textContent = "Cargando...";

  const tbody = document.getElementById("prospects-body");
  if (tbody) tbody.innerHTML = `<tr><td colspan="12" class="text-center py-8 text-slate-500">Cargando...</td></tr>`;

  try {
    if (!prospectStageId) {
      if (countEl) countEl.textContent = "No se encontró la etapa 0-Prospecto";
      if (tbody) tbody.innerHTML = `<tr><td colspan="12" class="text-center py-8 text-slate-500">No se encontró la etapa 0-Prospecto</td></tr>`;
      return;
    }
    const data = await fetchRelevamiento(prospectStageId);
    if (data.error) {
      if (countEl) countEl.textContent = "Error al cargar";
      return;
    }
    const opps = data.opportunities || [];
    lastProspectsData = opps;

    // Populate seller filter
    const sel = document.getElementById("prospects-seller-select");
    if (sel) {
      const current = sel.value;
      const sellers = [...new Set(opps.map(o => o.seller).filter(Boolean))].sort();
      sel.innerHTML = `<option value="">Todos los vendedores</option>` +
        sellers.map(s => `<option value="${s}" ${s === current ? "selected" : ""}>${fixStr(s)}</option>`).join("");
    }

    filterProspects();
  } catch (e) {
    if (countEl) countEl.textContent = "Error al cargar";
  }
}

// ---------------------------------------------------------------------------
// PANEL: SUSPENDIDAS
// ---------------------------------------------------------------------------

async function renderSuspendedPanel() {
  const countEl = document.getElementById("suspended-count");
  const tbody   = document.getElementById("suspended-body");
  if (countEl) countEl.textContent = "Cargando...";
  if (tbody)   tbody.innerHTML = `<tr><td colspan="12" class="text-center py-8 text-slate-500">Cargando...</td></tr>`;

  try {
    if (!suspendedStageIds.length) {
      if (countEl) countEl.textContent = "No se encontró ninguna etapa 'Suspendido'";
      if (tbody)   tbody.innerHTML = `<tr><td colspan="12" class="text-center py-8 text-slate-500">No se encontró ninguna etapa Suspendido</td></tr>`;
      return;
    }

    const url = `${API_BASE}/crm/relevamiento?stage_id=0&stage_ids=${suspendedStageIds.join(",")}&tag_id=${globalTagId}`;
    const res  = await fetch(url);
    if (!res.ok) throw new Error("fetch failed");
    const data = await res.json();

    if (data.error) {
      if (countEl) countEl.textContent = "Error al cargar";
      return;
    }

    const opps = data.opportunities || [];
    lastSuspendedData = opps;

    // Populate seller filter
    const sel = document.getElementById("suspended-seller-select");
    if (sel) {
      const current = sel.value;
      const sellers = [...new Set(opps.map(o => o.seller).filter(Boolean))].sort();
      sel.innerHTML = `<option value="">Todos los vendedores</option>` +
        sellers.map(s => `<option value="${s}" ${s === current ? "selected" : ""}>${fixStr(s)}</option>`).join("");
    }

    filterSuspendedPanel();
  } catch (e) {
    if (countEl) countEl.textContent = "Error al cargar";
    if (tbody)   tbody.innerHTML = `<tr><td colspan="12" class="text-center py-8 text-red-400">Error al cargar datos</td></tr>`;
  }
}

function filterSuspendedPanel() {
  const seller = document.getElementById("suspended-seller-select")?.value || "";
  const filtered = seller ? lastSuspendedData.filter(o => o.seller === seller) : lastSuspendedData;
  const countEl = document.getElementById("suspended-count");
  if (countEl) countEl.textContent = `${filtered.length} oportunidad${filtered.length !== 1 ? "es" : ""} suspendida${filtered.length !== 1 ? "s" : ""}`;
  renderTable(filtered, true, "suspended-body", "suspended-thead");
}

// ---------------------------------------------------------------------------
// PANEL: ACTIVAS
// ---------------------------------------------------------------------------

async function renderActivePanel() {
  if (lastPipelineData)   renderFunnelPanel();
  if (lastPbmData)        renderPbmPanel();
  if (lastOrigenData)     renderOrigenPanel();
  if (lastOppByMonthData) {
    populateYearFilterP(lastOppByMonthData);
    filterOppByYearP();
  }
  await loadActivePanelOpps();
}

// Funnel chart in panel
function renderFunnelPanel() {
  if (!lastPipelineData) return;
  const ctx = document.getElementById("chart-funnel-p");
  if (!ctx) return;
  if (charts["chart-funnel-p"]) charts["chart-funnel-p"].destroy();

  const stages = lastPipelineData.stages || [];
  const labels = stages.map(s => fixStr(s.name));

  // Count is always real count; in ponderado mode only hours are weighted
  const ds1Data = stages.map(s => s.count);
  const ds2Data = funnelMode === "normal"
    ? stages.map(s => s.hours || 0)
    : stages.map(s => Math.round((s.w_hours || 0) * 10) / 10);
  const label2 = funnelMode === "normal" ? "Horas" : "Horas Ponderadas";

  const btnEl = document.getElementById("btn-funnel-mode");
  if (btnEl) btnEl.textContent = funnelMode === "normal" ? "Ver Ponderado" : "Ver Normal";

  charts["chart-funnel-p"] = new Chart(ctx, {
    type: "bar",
    data: {
      labels,
      datasets: [
        {
          label: "Oportunidades",
          data: ds1Data,
          backgroundColor: COLORS.indigo,
          borderRadius: 4,
          yAxisID: "y",
        },
        {
          label: label2,
          data: ds2Data,
          backgroundColor: COLORS.teal,
          borderRadius: 4,
          yAxisID: "y1",
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { labels: { color: "#94a3b8", font: { size: 11 } } },
        tooltip: {
          callbacks: {
            label: (ctx) => ctx.datasetIndex === 0
              ? ` ${ctx.parsed.y} opp.`
              : ` ${ctx.parsed.y} hs`,
          },
        },
      },
      scales: {
        x:  { ticks: { color: "#64748b", font: { size: 10 } }, grid: { color: "#1e293b" } },
        y:  { type: "linear", position: "left",  ticks: { color: COLORS.indigo }, grid: { color: "#334155" } },
        y1: { type: "linear", position: "right", ticks: { color: COLORS.teal },  grid: { drawOnChartArea: false } },
      },
    },
  });
}

function toggleFunnelMode() {
  funnelMode = funnelMode === "normal" ? "ponderado" : "normal";
  renderFunnelPanel();
}

// Pipeline-by-month chart in panel
function renderPbmPanel() {
  if (!lastPbmData) return;
  const ctx = document.getElementById("chart-pbm-p");
  if (!ctx) return;
  if (charts["chart-pbm-p"]) charts["chart-pbm-p"].destroy();

  const labels = lastPbmData.map(d => fmtMonthShort(d.month));
  const btnEl  = document.getElementById("btn-pbm-mode");
  if (btnEl) btnEl.textContent = pbmMode === "normal" ? "Ver Ponderado" : "Ver Normal";

  // normal = solo horas reales | ponderado = solo horas ponderadas
  const datasets = pbmMode === "normal"
    ? [{
        label: "Horas",
        data: lastPbmData.map(d => d.hours || 0),
        backgroundColor: COLORS.teal,
        borderRadius: 6,
      }]
    : [{
        label: "Horas Ponderadas",
        data: lastPbmData.map(d => d.weighted_hours || 0),
        backgroundColor: COLORS.violet,
        borderRadius: 6,
      }];

  charts["chart-pbm-p"] = new Chart(ctx, {
    type: "bar",
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { labels: { color: "#94a3b8", font: { size: 12 } } },
        tooltip: {
          callbacks: { label: (ctx) => ` ${ctx.parsed.y} hs` },
        },
      },
      scales: {
        x: { ticks: { color: "#64748b" }, grid: { color: "#1e293b" } },
        y: { ticks: { color: "#64748b" }, grid: { color: "#334155" } },
      },
      onClick: (event, elements) => {
        if (!elements.length) return;
        const idx     = elements[0].index;
        const monthData = lastPbmData[idx];
        if (monthData) _showPbmDrill(monthData);
      },
    },
  });
  ctx.style.cursor = "pointer";
}

function togglePbmMode() {
  pbmMode = pbmMode === "normal" ? "ponderado" : "normal";
  closePbmDrill();
  renderPbmPanel();
}

function _showPbmDrill(monthData) {
  const section = document.getElementById("pbm-drill-section");
  if (!section) return;

  const monthLabel = monthData.month === "Sin fecha" ? "Sin fecha de cierre" : fmtMonth(monthData.month);
  document.getElementById("pbm-drill-title").textContent = `Mes de cierre: ${monthLabel}`;
  document.getElementById("pbm-drill-summary").textContent =
    `${monthData.count} oportunidad${monthData.count !== 1 ? "es" : ""} · ${monthData.hours} hs totales · ${monthData.weighted_hours} hs ponderadas`;

  const opps = monthData.opportunities || [];
  document.getElementById("pbm-drill-body").innerHTML = opps.length
    ? opps.map(o => {
        const deadlineCell = o.deadline
          ? (o.deadline_adj
              ? `<span class="text-emerald-400">${o.deadline}</span> <span class="text-xs text-emerald-600" title="Fecha Cierre Ajustado">Aj.</span>`
              : `<span class="text-slate-400">${o.deadline}</span>`)
          : `<span class="text-slate-600">—</span>`;
        return `
      <tr class="hover:bg-slate-700/30 transition-colors">
        <td class="py-1.5 pr-3 text-slate-100">${fixStr(o.name)}</td>
        <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client)}</td>
        <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.seller)}</td>
        <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.stage)}</td>
        <td class="py-1.5 pr-3 whitespace-nowrap">${deadlineCell}</td>
        <td class="py-1.5 pr-3 text-center text-violet-300 font-medium">${o.hours > 0 ? o.hours : "—"}</td>
        <td class="py-1.5 text-center text-slate-400">${o.probability}%</td>
      </tr>`;
      }).join("")
    : `<tr><td colspan="7" class="text-center py-6 text-slate-500">Sin oportunidades</td></tr>`;

  section.classList.remove("hidden");
  section.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

// ---------------------------------------------------------------------------
// Pipeline drill-down — horas por mes de cierre (desde KPI cards)
// ---------------------------------------------------------------------------

let _pipelineDrillMode = "total"; // "total" | "ponderado"

function openPipelineDrill(mode) {
  _pipelineDrillMode = mode;
  const section = document.getElementById("pipeline-drill-section");
  if (!section) return;

  // Populate stage and seller selects
  const data = lastPbmData || [];
  const allOpps = data.flatMap(d => d.opportunities || []);
  const stageSel  = document.getElementById("pipeline-drill-stage-select");
  const sellerSel = document.getElementById("pipeline-drill-seller-select");
  if (stageSel && stageSel.options.length <= 1) {
    const stages = [...new Set(allOpps.map(o => o.stage).filter(Boolean))].sort();
    stages.forEach(s => {
      const opt = document.createElement("option"); opt.value = s; opt.textContent = fixStr(s);
      stageSel.appendChild(opt);
    });
  }
  if (sellerSel && sellerSel.options.length <= 1) {
    const sellers = [...new Set(allOpps.map(o => o.seller).filter(Boolean))].sort();
    sellers.forEach(s => {
      const opt = document.createElement("option"); opt.value = s; opt.textContent = fixStr(s);
      sellerSel.appendChild(opt);
    });
  }

  section.classList.remove("hidden");
  section.scrollIntoView({ behavior: "smooth", block: "start" });
  _renderPipelineDrillMonths();
}

function closePipelineDrill() {
  document.getElementById("pipeline-drill-section")?.classList.add("hidden");
  document.getElementById("pipeline-drill-opps-section")?.classList.add("hidden");
}

function _renderPipelineDrillMonths() {
  const rawData  = lastPbmData || [];
  const mode     = _pipelineDrillMode;
  const isPond   = mode === "ponderado";
  const stageF   = document.getElementById("pipeline-drill-stage-select")?.value  || "";
  const sellerF  = document.getElementById("pipeline-drill-seller-select")?.value || "";

  const title   = document.getElementById("pipeline-drill-title");
  const summary = document.getElementById("pipeline-drill-summary");
  const thead   = document.getElementById("pipeline-drill-months-thead");
  const tbody   = document.getElementById("pipeline-drill-months-body");
  if (!tbody) return;

  if (title) title.textContent = isPond ? "Forecast Ponderado — por mes de cierre" : "Forecast — por mes de cierre";

  // Apply stage / seller filters by rebuilding month buckets
  const data = rawData.map(d => {
    const opps = (d.opportunities || []).filter(o =>
      (!stageF  || o.stage  === stageF) &&
      (!sellerF || o.seller === sellerF)
    );
    const hours          = opps.reduce((s, o) => s + (o.hours || 0), 0);
    const weighted_hours = opps.reduce((s, o) => s + Math.round((o.hours || 0) * (o.probability || 0) / 100), 0);
    return { ...d, count: opps.length, hours: Math.round(hours * 10) / 10, weighted_hours: Math.round(weighted_hours * 10) / 10, opportunities: opps };
  });

  // Sort by month ascending; "Sin fecha" goes last
  const sorted = [...data].sort((a, b) => {
    if (a.month === "Sin fecha") return 1;
    if (b.month === "Sin fecha") return -1;
    return a.month < b.month ? -1 : a.month > b.month ? 1 : 0;
  });

  // Filter months with hours
  const relevant = sorted.filter(d => isPond ? d.weighted_hours > 0 : d.hours > 0);
  const totalHs  = relevant.reduce((s, d) => s + (isPond ? d.weighted_hours : d.hours), 0);
  if (summary) summary.textContent = `${relevant.length} meses · ${fmt(totalHs)} hs totales`;

  if (thead) thead.innerHTML = `<tr class="text-slate-400 text-xs uppercase tracking-wider border-b border-slate-700">
    <th class="text-left py-1.5 pr-3 font-medium">Mes</th>
    <th class="text-center py-1.5 pr-3 font-medium">Opps.</th>
    <th class="text-right py-1.5 pr-3 font-medium">${isPond ? "Hs Pond." : "Hs Total"}</th>
    <th class="text-right py-1.5 font-medium">% del total</th>
  </tr>`;

  const maxHs = Math.max(...relevant.map(d => isPond ? d.weighted_hours : d.hours), 1);

  tbody.innerHTML = relevant.length ? relevant.map(d => {
    const hs  = isPond ? d.weighted_hours : d.hours;
    const pct = totalHs > 0 ? ((hs / totalHs) * 100).toFixed(1) : 0;
    const bar = Math.round((hs / maxHs) * 100);
    const label = d.month === "Sin fecha" ? "Sin fecha de cierre" : fmtMonth(d.month);
    return `<tr class="hover:bg-slate-700/30 transition-colors cursor-pointer"
                onclick="_showPipelineDrillOpps('${d.month}')">
      <td class="py-1.5 pr-3 text-slate-200">${label}</td>
      <td class="py-1.5 pr-3 text-center text-slate-400">${d.count}</td>
      <td class="py-1.5 pr-3 text-right">
        <div class="flex items-center justify-end gap-2">
          <div class="w-24 bg-slate-700 rounded-full h-1.5">
            <div class="bg-violet-500 h-1.5 rounded-full" style="width:${bar}%"></div>
          </div>
          <span class="text-violet-300 font-semibold w-12 text-right">${fmt(hs)} hs</span>
        </div>
      </td>
      <td class="py-1.5 text-right text-slate-400">${pct}%</td>
    </tr>`;
  }).join("") : `<tr><td colspan="4" class="text-center py-6 text-slate-500">Sin datos</td></tr>`;
}

function _showPipelineDrillOpps(month) {
  const data     = lastPbmData || [];
  const monthData = data.find(d => d.month === month);
  if (!monthData) return;

  const section = document.getElementById("pipeline-drill-opps-section");
  const title   = document.getElementById("pipeline-drill-opps-title");
  const tbody   = document.getElementById("pipeline-drill-opps-body");
  if (!section || !tbody) return;

  const isPond   = _pipelineDrillMode === "ponderado";
  const label    = month === "Sin fecha" ? "Sin fecha de cierre" : fmtMonth(month);
  const opps     = (monthData.opportunities || []).sort((a, b) => (b.hours || 0) - (a.hours || 0));

  if (title) title.textContent = `${label} — ${opps.length} oportunidades`;

  tbody.innerHTML = opps.length ? opps.map(o => {
    const prob    = o.probability ?? 0;
    const hs      = o.hours || 0;
    const pond    = Math.round(hs * prob / 100);
    const dateCell = o.deadline
      ? (o.deadline_adj
          ? `<span class="text-emerald-400">${o.deadline}</span> <span class="text-emerald-600 text-xs">Aj.</span>`
          : `<span class="text-slate-400">${o.deadline}</span>`)
      : `<span class="text-slate-600">—</span>`;
    return `<tr class="hover:bg-slate-700/30 transition-colors">
      <td class="py-1.5 pr-3 text-slate-100">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client)}</td>
      <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.seller)}</td>
      <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.stage)}</td>
      <td class="py-1.5 pr-3 text-center text-slate-300">${prob}%</td>
      <td class="py-1.5 pr-3 text-center text-violet-300 font-semibold">${hs > 0 ? hs : "—"}${isPond && hs > 0 ? ` <span class="text-violet-500 text-xs">(${pond})</span>` : ""}</td>
      <td class="py-1.5 text-center whitespace-nowrap">${dateCell}</td>
    </tr>`;
  }).join("") : `<tr><td colspan="7" class="text-center py-4 text-slate-500">Sin oportunidades</td></tr>`;

  section.classList.remove("hidden");
  section.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function closePbmDrill() {
  document.getElementById("pbm-drill-section")?.classList.add("hidden");
}

// Origen doughnut in panel — with % labels, custom legend, click drill-down
function renderOrigenPanel() {
  if (!lastOrigenData) return;
  const total  = lastOrigenData.reduce((s, d) => s + d.count, 0);
  const labels = lastOrigenData.map(d => fixStr(d.label));
  const counts = lastOrigenData.map(d => d.count);

  // Populate origen breakdown table
  const breakdownTbody = document.getElementById("origen-breakdown-body");
  if (breakdownTbody && lastOrigenData.length) {
    const max = Math.max(...lastOrigenData.map(d => d.count), 1);
    breakdownTbody.innerHTML = lastOrigenData
      .slice().sort((a, b) => b.count - a.count)
      .map((d, i) => {
        const pct = total > 0 ? ((d.count / total) * 100).toFixed(1) : 0;
        const bar = Math.round(d.count / max * 100);
        const bg  = PALETTE[lastOrigenData.indexOf(d) % PALETTE.length];
        return `<tr class="hover:bg-slate-700/30 transition-colors cursor-pointer"
                    onclick="_showOrigenDrill(lastOrigenData[${lastOrigenData.indexOf(d)}])">
          <td class="py-1.5 pr-3 text-slate-300">${fixStr(d.label)}</td>
          <td class="py-1.5 pr-3 text-center text-slate-200 font-semibold">${d.count}</td>
          <td class="py-1.5">
            <div class="flex items-center gap-2">
              <div class="flex-1 bg-slate-700 rounded-full h-1.5" style="min-width:3rem">
                <div class="h-1.5 rounded-full" style="width:${bar}%;background:${bg}"></div>
              </div>
              <span class="text-slate-500 text-xs w-8 text-right">${pct}%</span>
            </div>
          </td>
        </tr>`;
      }).join("");
  }

}

function _showOrigenDrill(item) {
  const section = document.getElementById("origen-drill-section-p");
  const title   = document.getElementById("origen-drill-title-p");
  const summary = document.getElementById("origen-drill-summary-p");
  const tbody   = document.getElementById("origen-drill-body-p");
  if (!section || !tbody) return;

  title.textContent   = `Origen: ${fixStr(item.label)}`;
  summary.textContent = `${item.count} oportunidad${item.count !== 1 ? "es" : ""} · ${item.pct}% del total`;

  const opps = item.opportunities || [];
  tbody.innerHTML = opps.length
    ? opps.map(o => `
      <tr class="hover:bg-slate-700/30 transition-colors">
        <td class="py-1.5 pr-3 text-slate-100">${fixStr(o.name)}</td>
        <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.seller) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.stage) || "—"}</td>
        <td class="py-1.5 pr-3 text-center text-slate-300">${o.probability != null ? Math.round(o.probability) + "%" : "—"}</td>
        <td class="py-1.5 text-center text-violet-300">${o.horas ?? "—"}</td>
      </tr>`).join("")
    : `<tr><td colspan="6" class="text-center py-6 text-slate-500">Sin oportunidades</td></tr>`;

  section.classList.remove("hidden");
  section.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

// ---------------------------------------------------------------------------
// Panel monthly table (with -p suffix IDs)
// ---------------------------------------------------------------------------

function populateYearFilterP(data) {
  const sel = document.getElementById("opp-month-year-p");
  if (!sel) return;
  const years = [...new Set(data.map(d => d.month.substring(0, 4)))].sort().reverse();
  const curYear = String(new Date().getFullYear());
  sel.innerHTML = years.map(y =>
    `<option value="${y}" ${y === curYear ? "selected" : ""}>${y}</option>`
  ).join("");
}

function filterOppByYearP() {
  closeMonthDrillP();
  expandedMonthP = null;
  const year    = document.getElementById("opp-month-year-p")?.value || "";
  const data    = lastOppByMonthData || [];
  const filtered = data.filter(d => d.month.startsWith(year));
  const total   = filtered.reduce((s, d) => s + d.count, 0);
  const totalEl = document.getElementById("opp-year-total-p");
  if (totalEl) totalEl.textContent = year
    ? `${total} oportunidad${total !== 1 ? "es" : ""} creadas en ${year}`
    : `${total} oportunidad${total !== 1 ? "es" : ""} en total`;
  drawMonthTableP(filtered);
}

function toggleMonthExpandP(month) {
  expandedMonthP = expandedMonthP === month ? null : month;
  closeMonthDrillP();
  const year = document.getElementById("opp-month-year-p")?.value || "";
  const data  = lastOppByMonthData || [];
  drawMonthTableP(data.filter(d => d.month.startsWith(year)));
}

function drawMonthTableP(data) {
  const tbody = document.getElementById("opp-by-month-body-p");
  if (!tbody) return;
  if (!data || !data.length) {
    tbody.innerHTML = `<tr><td colspan="2" class="text-center py-6 text-slate-500 text-xs">Sin datos</td></tr>`;
    return;
  }
  const max  = Math.max(...data.map(d => d.count));
  const rows = [];

  for (const d of data) {
    const pct        = Math.round((d.count / max) * 100);
    const isExpanded = expandedMonthP === d.month;

    rows.push(`
      <tr class="hover:bg-slate-700/30 transition-colors cursor-pointer select-none"
          onclick="toggleMonthExpandP('${d.month}')">
        <td class="py-1.5 pr-2 text-slate-300 text-xs capitalize truncate">
          <span class="text-slate-500 mr-1 text-xs">${isExpanded ? "▼" : "▶"}</span>${fmtMonth(d.month)}
        </td>
        <td class="py-1.5 text-right">
          <div class="flex items-center justify-end gap-1.5">
            <div class="bg-slate-700 rounded-full h-1.5 w-10 flex-shrink-0">
              <div class="bg-indigo-500 h-1.5 rounded-full" style="width:${pct}%"></div>
            </div>
            <span class="text-slate-200 text-xs font-semibold w-6 text-right flex-shrink-0">${d.count}</span>
          </div>
        </td>
      </tr>`);

    if (isExpanded) {
      const byWeek = {};
      for (const o of (d.opportunities || [])) {
        const w = getWeekOfMonth(o.entry_date);
        if (!byWeek[w]) byWeek[w] = [];
        byWeek[w].push(o);
      }
      // Always show all weeks of the month (1 to N), filling empty weeks with 0
      const [y, m]    = d.month.split("-").map(Number);
      const daysInMonth = new Date(y, m, 0).getDate();
      const totalWeeks  = Math.ceil(daysInMonth / 7);
      const weekMax     = Math.max(...Object.values(byWeek).map(arr => arr.length), 1);

      for (let wk = 1; wk <= totalWeeks; wk++) {
        const opps  = byWeek[wk] || [];
        const wPct  = Math.round((opps.length / weekMax) * 100);
        // Calculate date range for this week
        const dayStart = (wk - 1) * 7 + 1;
        const dayEnd   = Math.min(wk * 7, daysInMonth);
        const padZ = n => String(n).padStart(2, "0");
        const rangeLabel = `${padZ(dayStart)}/${padZ(m)}–${padZ(dayEnd)}/${padZ(m)}`;
        const label = `Sem. ${wk} (${rangeLabel})`;
        const canClick = opps.length > 0;
        rows.push(`
          <tr class="${canClick ? "hover:bg-indigo-900/20 cursor-pointer" : "opacity-50"} transition-colors bg-slate-800/40"
              ${canClick ? `onclick="event.stopPropagation(); showWeekDrillP('${d.month}', ${wk})"` : ""}>
            <td class="py-1 pl-7 pr-2 text-slate-400 text-xs truncate">${label}</td>
            <td class="py-1 text-right">
              <div class="flex items-center justify-end gap-1.5">
                <div class="bg-slate-700 rounded-full h-1 w-8 flex-shrink-0">
                  <div class="bg-indigo-400 h-1 rounded-full" style="width:${wPct}%"></div>
                </div>
                <span class="${opps.length ? "text-slate-300" : "text-slate-600"} text-xs w-6 text-right flex-shrink-0">${opps.length}</span>
              </div>
            </td>
          </tr>`);
      }
    }
  }
  tbody.innerHTML = rows.join("");
}

function showWeekDrillP(month, week) {
  const data  = lastOppByMonthData || [];
  const entry = data.find(d => d.month === month);
  if (!entry) return;
  const opps = (entry.opportunities || [])
    .filter(o => getWeekOfMonth(o.entry_date) === +week)
    .sort((a, b) => a.entry_date.localeCompare(b.entry_date));
  _showMonthDrillOppsP(`Semana ${week} de ${fmtMonth(month)}`, opps);
}

function _showMonthDrillOppsP(titleText, opps) {
  const section = document.getElementById("month-drill-section-p");
  if (!section) return;

  document.getElementById("month-drill-title-p").textContent   = titleText;
  document.getElementById("month-drill-summary-p").textContent =
    `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""} · ordenadas por fecha de entrada`;

  document.getElementById("month-drill-body-p").innerHTML = opps.map(o => `
    <tr class="hover:bg-slate-700/30 transition-colors">
      <td class="py-1.5 pr-3 text-slate-400">${o.entry_fmt}</td>
      <td class="py-1.5 pr-3 text-slate-100">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client)}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.seller)}</td>
      <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.origen || "—")}</td>
      <td class="py-1.5 ${statusColor(o.status)} font-medium">${fixStr(o.status)}</td>
    </tr>`).join("");

  section.classList.remove("hidden");
  section.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function closeMonthDrillP() {
  document.getElementById("month-drill-section-p")?.classList.add("hidden");
}

// ---------------------------------------------------------------------------
// Active panel — relevamiento table for stages 1–8
// ---------------------------------------------------------------------------

async function loadActivePanelOpps() {
  const countEl = document.getElementById("active-opps-count");
  if (countEl) countEl.textContent = "Cargando...";

  const tbody = document.getElementById("active-opps-body");
  if (tbody) tbody.innerHTML = `<tr><td colspan="12" class="text-center py-8 text-slate-500">Cargando...</td></tr>`;

  try {
    const data = await fetchRelevamiento(0); // 0 = all valid stage IDs (1–8)
    allActiveOppsForPanel = data.opportunities || [];
    populateActivePanelStageFilter(allActiveOppsForPanel);
    populateActivePanelSellerFilter(allActiveOppsForPanel);
    populateSellerFilter(allActiveOppsForPanel);   // also fill global seller filter
    filterActiveOpps();
  } catch (e) {
    if (countEl) countEl.textContent = "Error al cargar";
  }
}

function populateActivePanelStageFilter(opps) {
  const sel = document.getElementById("active-stage-select");
  if (!sel) return;
  const current = sel.value;
  // Extract unique stage names, sorted by the leading digit
  const stages = [...new Set(opps.map(o => o.stage || "").filter(Boolean))]
    .sort((a, b) => {
      const na = parseInt(a) || 99;
      const nb = parseInt(b) || 99;
      return na - nb;
    });
  sel.innerHTML = `<option value="">Todas las etapas</option>` +
    stages.map(s => `<option value="${s}" ${s === current ? "selected" : ""}>${fixStr(s)}</option>`).join("");
}

function populateActivePanelSellerFilter(opps) {
  const sel = document.getElementById("active-seller-select");
  if (!sel) return;
  const sellers = [...new Set(opps.map(o => o.seller || "").filter(Boolean))].sort();
  sel.innerHTML = `<option value="">Todos los vendedores</option>` +
    sellers.map(s => `<option value="${s}">${fixStr(s)}</option>`).join("");
}

function filterActiveOpps() {
  const searchVal = (document.getElementById("active-search")?.value  || "").toLowerCase().trim();
  const stageVal  =  document.getElementById("active-stage-select")?.value  || "";
  const sellerVal =  document.getElementById("active-seller-select")?.value || "";

  let filtered = allActiveOppsForPanel.filter(o => {
    if (stageVal  && o.stage  !== stageVal)  return false;
    if (sellerVal && o.seller !== sellerVal) return false;
    if (searchVal && !fixStr(o.name).toLowerCase().includes(searchVal)) return false;
    return true;
  });

  const countEl = document.getElementById("active-opps-count");
  if (countEl) countEl.textContent = `${filtered.length} oportunidad${filtered.length !== 1 ? "es" : ""}`;

  renderTable(filtered, true, "active-opps-body", "active-opps-thead");
}

// ---------------------------------------------------------------------------
// PANEL: PERDIDAS
// ---------------------------------------------------------------------------

let _lostPanelYear = new Date().getFullYear();

async function reloadLostPanel() {
  const sel = document.getElementById("lost-panel-year-select");
  if (sel) _lostPanelYear = parseInt(sel.value);
  try {
    const res = await fetch(`${API_BASE}/crm/kpi-detail?tag_id=${globalTagId}&year=${_lostPanelYear}`);
    if (res.ok) {
      const data = await res.json();
      lastLostOpps = data.lost || [];
    }
  } catch {}
  renderLostPanel(true);
}

function renderLostPanel(skipReset = false) {
  if (!skipReset) {
    lostMotivoFilter = null;
    _lostPanelYear   = new Date().getFullYear();
  }

  // Populate year selector
  const yearSel = document.getElementById("lost-panel-year-select");
  if (yearSel && !yearSel.options.length) {
    const curY = new Date().getFullYear();
    for (let y = curY; y >= curY - 5; y--) {
      const opt = document.createElement("option");
      opt.value = y; opt.textContent = y;
      if (y === _lostPanelYear) opt.selected = true;
      yearSel.appendChild(opt);
    }
  }
  if (yearSel) yearSel.value = _lostPanelYear;

  // Use kpiDetailData.lost (already filtered by year on load, or updated via reloadLostPanel)
  lastLostOpps = kpiDetailData?.lost || [];

  // Populate seller selector
  const sellerSel = document.getElementById("lost-panel-seller-select");
  if (sellerSel) {
    const prev = sellerSel.value;
    const sellers = [...new Set(lastLostOpps.map(o => o.seller).filter(Boolean))].sort();
    sellerSel.innerHTML = `<option value="">Todos los vendedores</option>` +
      sellers.map(s => `<option value="${s}">${fixStr(s)}</option>`).join("");
    if (prev && sellers.includes(prev)) sellerSel.value = prev;
  }

  // Summary
  const summaryEl = document.getElementById("lost-panel-summary");
  if (summaryEl) summaryEl.textContent = `${lastLostOpps.length} oportunidades perdidas en ${_lostPanelYear}`;

  renderLostReasonsPanel();
  _renderLostSellerRanking();
  registerTableSort("lost-panel-body", _renderLostListBody);
  _renderLostListBody();
}

function _renderLostSellerRanking() {
  const wrap = document.getElementById("lost-panel-seller-ranking");
  if (!wrap) return;
  const opps = lastLostOpps || [];
  if (!opps.length) { wrap.innerHTML = `<p class="text-slate-500 text-xs">Sin datos</p>`; return; }
  const map = {};
  opps.forEach(o => {
    const s = o.seller || "Sin vendedor";
    if (!map[s]) map[s] = { count: 0, horas: 0 };
    map[s].count++;
    map[s].horas += o.horas ?? 0;
  });
  const rows = Object.entries(map).sort((a, b) => b[1].horas - a[1].horas);
  const maxH = rows[0]?.[1].horas || 1;
  wrap.innerHTML = `<div class="space-y-2">
    ${rows.map(([seller, d], i) => `
      <div class="flex items-center gap-3 text-xs">
        <span class="text-slate-500 w-4 text-right">${i + 1}</span>
        <span class="text-slate-300 w-32 truncate">${fixStr(seller)}</span>
        <div class="flex-1 bg-slate-700 rounded-full h-2" style="min-width:3rem">
          <div class="bg-red-500 h-2 rounded-full" style="width:${Math.round(d.horas / maxH * 100)}%"></div>
        </div>
        <span class="text-red-400 font-medium w-14 text-right">${d.horas} hs</span>
        <span class="text-slate-500 w-16 text-right">${d.count} opp${d.count !== 1 ? "s" : ""}</span>
      </div>`).join("")}
  </div>`;
}

function renderLostReasonsPanel() {
  if (!lastLostData) return;
  lostReasonsDataP = lastLostData;
  const labels = lastLostData.map(d => fixStr(d.label));
  const counts = lastLostData.map(d => d.count);

  const ctx = document.getElementById("chart-lost-reasons-p");
  if (!ctx) return;
  if (charts["chart-lost-reasons-p"]) charts["chart-lost-reasons-p"].destroy();

  charts["chart-lost-reasons-p"] = new Chart(ctx, {
    type: "doughnut",
    data: {
      labels,
      datasets: [{
        data: counts,
        backgroundColor: PALETTE,
        borderColor: "#1e293b",
        borderWidth: 2,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      onClick: (evt, elements) => {
        if (!elements || !elements.length) {
          // Click on empty area → clear filter
          lostMotivoFilter = null;
        } else {
          const idx   = elements[0].index;
          const label = labels[idx];
          // Toggle: clicking the same segment again clears the filter
          lostMotivoFilter = lostMotivoFilter === label ? null : label;
        }
        _renderLostListBody();
      },
      plugins: {
        legend: {
          position: "right",
          labels: { color: "#94a3b8", font: { size: 11 }, padding: 12, boxWidth: 12 },
        },
        tooltip: {
          callbacks: { label: ctx => ` ${ctx.label}: ${ctx.parsed} — click para filtrar tabla` },
        },
      },
    },
  });
}

function clearLostMotivoFilter() {
  lostMotivoFilter = null;
  _renderLostListBody();
}

let _lostExpandedMonths = new Set();

function _renderLostListBody() {
  const tbody = document.getElementById("lost-panel-body");
  if (!tbody) return;

  const sellerFilter = document.getElementById("lost-panel-seller-select")?.value || "";

  // Update header to show active filter
  const headerEl = document.getElementById("lost-panel-filter-label");
  if (headerEl) {
    if (lostMotivoFilter) {
      headerEl.innerHTML = `<span class="text-amber-300 font-medium">Motivo: ${fixStr(lostMotivoFilter)}</span>
        <button onclick="clearLostMotivoFilter()" class="ml-2 text-xs text-slate-400 hover:text-slate-200 underline">✕</button>`;
    } else {
      headerEl.textContent = "";
    }
  }

  if (!lastLostOpps.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="text-center py-6 text-slate-500 text-xs">Sin oportunidades perdidas</td></tr>`;
    return;
  }

  // Apply motivo + seller filters
  let filtered = lastLostOpps;
  if (lostMotivoFilter) filtered = filtered.filter(o => fixStr(o.motivo || "") === lostMotivoFilter);
  if (sellerFilter)     filtered = filtered.filter(o => o.seller === sellerFilter);

  // Header
  writeThead("lost-panel-thead",
    `<th class="py-1.5 pr-2 w-5 font-medium"></th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Mes / Oportunidad</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Cliente</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Vendedor</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Motivo</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">F. Pérdida</th>` +
    `<th class="text-center py-1.5 font-medium">Hs</th>`
  );

  // Group by month descending
  const byMonth = {};
  for (const o of filtered) {
    const m = o.month || "Sin fecha";
    if (!byMonth[m]) byMonth[m] = [];
    byMonth[m].push(o);
  }
  const months = Object.keys(byMonth).sort((a, b) => {
    if (a === "Sin fecha") return 1;
    if (b === "Sin fecha") return -1;
    return b.localeCompare(a);
  });

  const rows = [];
  let grandTotal = 0;

  for (const m of months) {
    const monthOpps  = byMonth[m];
    const monthHoras = monthOpps.reduce((s, o) => s + (o.horas ?? 0), 0);
    grandTotal += monthHoras;
    const expanded = _lostExpandedMonths.has(m);
    const label    = m === "Sin fecha" ? "Sin fecha" : fmtMonthLabel(m);

    rows.push(`
      <tr class="bg-slate-800/50 hover:bg-slate-700/40 cursor-pointer transition-colors"
          onclick="_toggleLostMonth('${m}')">
        <td class="py-2 pr-2 text-center text-slate-500 select-none text-xs">${expanded ? "▼" : "▶"}</td>
        <td class="py-2 pr-3 text-slate-200 font-semibold text-xs uppercase tracking-wide">
          ${label} <span class="text-slate-500 font-normal">(${monthOpps.length})</span>
        </td>
        <td class="py-2 pr-3 text-slate-500 text-xs"></td>
        <td class="py-2 pr-3 text-slate-500 text-xs"></td>
        <td class="py-2 pr-3 text-slate-500 text-xs"></td>
        <td class="py-2 pr-3 text-slate-500 text-xs"></td>
        <td class="py-2 text-center text-red-400 font-bold text-xs">${monthHoras || "—"}</td>
      </tr>`);

    if (expanded) {
      for (const o of monthOpps) {
        const dcFmt = o.date_closed ? o.date_closed.slice(8,10) + "/" + o.date_closed.slice(5,7) + "/" + o.date_closed.slice(2,4) : "—";
        rows.push(`
          <tr class="hover:bg-slate-700/20 transition-colors bg-slate-900/20">
            <td class="py-1.5 pr-2"></td>
            <td class="py-1.5 pr-3 text-slate-100 pl-3">${fixStr(o.name)}</td>
            <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.client)}</td>
            <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.seller || "—")}</td>
            <td class="py-1.5 pr-3 text-slate-400 text-xs">${fixStr(o.motivo || "—")}</td>
            <td class="py-1.5 pr-3 text-center text-slate-400 text-xs whitespace-nowrap">${dcFmt}</td>
            <td class="py-1.5 text-center text-slate-300">${o.horas ?? "—"}</td>
          </tr>`);
      }
    }
  }

  const tfCls = "py-1.5 pr-3 text-slate-300 font-semibold border-t border-slate-600 text-xs";
  rows.push(`
    <tr class="bg-slate-800/60 text-xs">
      <td colspan="6" class="${tfCls}">Total (${filtered.length})</td>
      <td class="${tfCls} text-center text-red-400">${grandTotal || "—"}</td>
    </tr>`);

  tbody.innerHTML = rows.join("");
}

function _toggleLostMonth(month) {
  if (_lostExpandedMonths.has(month)) _lostExpandedMonths.delete(month);
  else _lostExpandedMonths.add(month);
  _renderLostListBody();
}

let _lostDrillReasonP = null;

function showDrillP(reason) {
  const section = document.getElementById("lost-drill-section-p");
  if (!section) return;
  _lostDrillReasonP = reason;

  document.getElementById("lost-drill-title-p").textContent   = `Motivo: ${fixStr(reason.label)}`;
  document.getElementById("lost-drill-summary-p").textContent =
    `${reason.count} oportunidad${reason.count !== 1 ? "es" : ""} · ${reason.total_hours} hs`;

  // Populate seller filter
  const sellerSel = document.getElementById("lost-drill-seller-select-p");
  if (sellerSel) {
    const prev    = sellerSel.value;
    const sellers = [...new Set((reason.opportunities || []).map(o => o.seller).filter(Boolean))].sort();
    sellerSel.innerHTML = `<option value="">Todos los vendedores</option>` +
      sellers.map(s => `<option value="${s}">${fixStr(s)}</option>`).join("");
    if (prev && sellers.includes(prev)) sellerSel.value = prev;
  }

  _renderLostDrillBodyP();
  section.classList.remove("hidden");
  section.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function _renderLostDrillBodyP() {
  const reason    = _lostDrillReasonP;
  const tbody     = document.getElementById("lost-drill-body-p");
  if (!reason || !tbody) return;
  const seller    = document.getElementById("lost-drill-seller-select-p")?.value || "";
  const opps      = (reason.opportunities || []).filter(o => !seller || o.seller === seller);
  tbody.innerHTML = opps.map(o => `
    <tr class="hover:bg-slate-700/30 transition-colors">
      <td class="py-1.5 pr-3 text-slate-100">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client)}</td>
      <td class="py-1.5 text-center text-slate-300">${o.horas ?? "—"}</td>
    </tr>`).join("") ||
    `<tr><td colspan="3" class="text-center py-4 text-slate-500">Sin resultados</td></tr>`;
}

function closeDrillP() {
  document.getElementById("lost-drill-section-p")?.classList.add("hidden");
}

// ---------------------------------------------------------------------------
// Main refresh loop
// ---------------------------------------------------------------------------

function showTableError(message) {
  const tbody = document.getElementById("relevamiento-body");
  const countEl = document.getElementById("relevamiento-count");
  if (tbody) tbody.innerHTML = `<tr><td colspan="6" class="text-center py-8 text-red-400">${message}</td></tr>`;
  if (countEl) countEl.textContent = "Sin datos";
}

async function refreshAll(forceRefresh = false) {
  // Only show the loading banner when actually going to the backend
  const willFetch = forceRefresh || !_tagDataCache[globalTagId];
  if (willFetch) setRefreshing(true);
  try {
    await _refreshAll(forceRefresh);
  } finally {
    if (willFetch) setRefreshing(false);
  }
}

async function _refreshAll(forceRefresh = false) {
  if (forceRefresh) {
    // Clear frontend cache for all tags + tell backend to purge its cache
    Object.keys(_tagDataCache).forEach(k => delete _tagDataCache[k]);
    try { await fetch(`${API_BASE}/crm/refresh`, { method: "POST" }); } catch (_) {}
  }

  let health;
  try {
    health = await fetchHealth();
  } catch (_) {
    setConnection(false, "Backend no disponible — ¿está corriendo uvicorn?");
    showTableError("El servidor no está corriendo. Abrí la Terminal y ejecutá: uvicorn main:app --reload --port 8000");
    return;
  }

  if (health.status !== "ok") {
    setConnection(false, `Error Odoo: ${health.detail || "credenciales incorrectas"}`);
    showTableError(`No se pudo conectar con Odoo: ${health.detail || "revisá las credenciales en .env"}`);
    return;
  }

  setConnection(true, "Conectado");

  // ── Use frontend cache if available (tag switch without force) ────────────
  let cached = _tagDataCache[globalTagId];
  const authHdr = { headers: { "Accept": "application/json" } };
  if (!cached) {
    const curYear = new Date().getFullYear();
    const results = await Promise.allSettled([
      fetchSummary(),
      fetchPipeline(),
      fetchPipelineByMonth(),
      fetchKpiDetail(),
      fetchActivities(),
      fetchOppByMonth(),
      fetchOrigen(),
      fetchLostReasons(),
      fetchPipelineAnalytics(),
      fetch(`${API_BASE}/crm/lead-conversion/summary?tag_id=${globalTagId}`).then(r => r.ok ? r.json() : null),
      fetch(`${API_BASE}/crm/temperatura?tag_id=${globalTagId}`).then(r => r.ok ? r.json() : null),
      fetch(`${API_BASE}/crm/conversion-prospecto?tag_id=${globalTagId}&year=${curYear}`).then(r => r.ok ? r.json() : null),
      fetch(`${API_BASE}/crm/prospectos-by-month`, authHdr).then(r => r.ok ? r.json() : null),
    ]);
    cached = {
      summary:           results[0].status === "fulfilled" ? results[0].value : null,
      pipeline:          results[1].status === "fulfilled" ? results[1].value : null,
      pipelineByMonth:   results[2].status === "fulfilled" ? results[2].value : null,
      kpiDetail:         results[3].status === "fulfilled" ? results[3].value : null,
      activities:        results[4].status === "fulfilled" ? results[4].value : null,
      oppByMonth:        results[5].status === "fulfilled" ? results[5].value : null,
      origen:            results[6].status === "fulfilled" ? results[6].value : null,
      lostReasons:       results[7].status === "fulfilled" ? results[7].value : null,
      analytics:         results[8].status === "fulfilled" ? results[8].value : null,
      leadConvSummary:   results[9].status === "fulfilled" ? results[9].value : null,
      temperatura:       results[10].status === "fulfilled" ? results[10].value : null,
      convProspecto:     results[11].status === "fulfilled" ? results[11].value : null,
      prospectosByMonth: results[12].status === "fulfilled" ? results[12].value : null,
    };
    _tagDataCache[globalTagId] = cached;
  }

  // ── Apply data to UI ──────────────────────────────────────────────────────
  if (cached.summary)         renderSummary(cached.summary);

  if (cached.pipeline) {
    lastPipelineData = cached.pipeline;
    renderPipeline(cached.pipeline);
  }

  if (cached.pipelineByMonth) {
    lastPbmData = cached.pipelineByMonth;
  }

  if (cached.kpiDetail) {
    kpiDetailData = cached.kpiDetail;
    populateSellerFilter(kpiDetailData.active || []);
    _b3Refresh();
    _b2PopulateCards();
  }

  if (cached.activities)      renderActivities(cached.activities);

  if (cached.oppByMonth) {
    lastOppByMonthData = cached.oppByMonth;
    renderOppByMonth(cached.oppByMonth);
  }

  if (cached.prospectosByMonth) {
    allProspectosByMonth     = cached.prospectosByMonth;
    _prospectosByMonthLoaded = true;
    _ptUpdateProspCard();
    _ptRenderWeeklyKpis();
  }

  // Carga prospectos-detail en paralelo sin bloquear el resto
  if (!_b2ProspectsLoaded) {
    fetch(`${API_BASE}/crm/prospectos-detail?tag_id=${globalTagId}`, authHdr)
      .then(r => r.ok ? r.json() : [])
      .then(data => {
        _b2ProspectsData   = data || [];
        _b2ProspectsLoaded = true;
        _b2PopulateCards();
      })
      .catch(() => {});
  }

  if (cached.convProspecto) {
    _ptConvData = cached.convProspecto;
    _ptConvRefreshUI();
  } else {
    _ptLoadConversion();
  }

  if (cached.origen) {
    lastOrigenData = cached.origen;
    renderOrigen(cached.origen);
  }

  if (cached.lostReasons) {
    lastLostData = cached.lostReasons;
    renderLostReasons(cached.lostReasons);
  }

  if (cached.analytics)       renderAnalyticsCards(cached.analytics);

  if (cached.leadConvSummary) {
    const lc = cached.leadConvSummary;
    setEl("analytics-lead-conv-any", `${lc.rate_any_conv}%`);
    setEl("analytics-lead-conv-adv", `${lc.rate_adv_opp}%`);
  }

  if (cached.temperatura) renderTemperaturaCard(cached.temperatura);

  // ── Re-render whatever panel / tab is currently open ─────────────────────
  _rerenderOpenPanels(cached);

  // Refrescar datos de Odoo (cierres por Q) — siempre, para que "Actualizar" los traiga actualizados
  _licCierresOdooData = { lic: {}, nn: {}, bi: {} };
  _objLoadLicCierresOdoo();

  setEl("last-update", new Date().toLocaleTimeString("es-AR"));
}

function _rerenderOpenPanels(cached) {
  // KPI panels
  switch (currentKpiView) {
    case "active":
      renderFunnelPanel();
      if (cached?.pipelineByMonth) renderPbmPanel();
      if (cached?.oppByMonth) { populateYearFilterP(lastOppByMonthData); filterOppByYearP(); }
      if (cached?.origen) renderOrigenPanel();
      loadActivePanelOpps();
      break;
    case "won":
      if (cached?.kpiDetail && _kpiDrillType) showKpiDrill(_kpiDrillType);
      break;
    case "lost":
      if (cached?.kpiDetail) { lastLostOpps = kpiDetailData.lost || []; renderLostPanel(true); }
      if (cached?.lostReasons) renderLostReasonsPanel();
      break;
    case "suspended":
      renderSuspendedPanel();
      break;
    case "prospects":
      renderProspectsPanel();
      break;
  }

  // Analytics panel
  if (currentAnalyticsView === "lead-conv" && cached?.leadConvSummary) {
    const lc = cached.leadConvSummary;
    lastLeadConvData = { ...lc, prospect_list:[], opp_list:[], won_list:[], lost_opp_list:[], still_lead_list:[], lost_lead_list:[] };
    _renderLeadConvPanel();
    fetchAndRenderLeadConversion();
  }

  // KPI drill open (won/lost detail)
  const drillOpen = !document.getElementById("kpi-drill-section")?.classList.contains("hidden");
  if (drillOpen && _kpiDrillType && cached?.kpiDetail) showKpiDrill(_kpiDrillType);

  // Created drill open
  const createdOpen = !document.getElementById("created-drill-section")?.classList.contains("hidden");
  if (createdOpen && cached?.oppByMonth) showCreatedDrill();

  // Pipeline drill open
  const pipelineDrillOpen = !document.getElementById("pipeline-drill-section")?.classList.contains("hidden");
  if (pipelineDrillOpen && _pipelineDrillMode && cached?.pipelineByMonth) openPipelineDrill(_pipelineDrillMode);

  // Lazy tabs — reset loaded flags and reload if currently visible
  clientesLoaded    = false;
  exClientesLoaded  = false;
  licenciasLoaded   = false;
  _licProfileLoaded = false;
  myTasksLoaded     = false;
  lostHistoryLoaded = false;
  leadsLoaded       = false;
  detalleLoaded     = false;

  const tabVisible = id => !document.getElementById(id)?.classList.contains("hidden");
  if (tabVisible("tab-clientes")) {
    if (_clientesSubTab === "ex-clientes") loadExClientesTab();
    else if (_clientesSubTab === "perfilamiento") loadLicProfiles();
    else loadClientesTab();
  }
  if (tabVisible("tab-licencias"))     loadLicenciasTab();
  if (tabVisible("tab-my-tasks"))      loadMyTasksTab();
  if (tabVisible("tab-lost-history"))  loadLostHistoryTab();
  if (tabVisible("tab-leads"))         loadLeadsTab();
  if (tabVisible("tab-detalle"))       loadDetalleTab();
  if (tabVisible("tab-analisis") && _analisisBlockState["analisis-b1"]) renderPtCreatedTable();
}

// ---------------------------------------------------------------------------
// Licencias tab
// ---------------------------------------------------------------------------

let allLicenciasOpps = [];
let licenciasLoaded  = false;

/**
 * Fetches ALL active opportunities (no stage restriction) for licencias tab.
 * By omitting stage_ids the backend returns every active lead.
 */
async function fetchAllActiveOpps() {
  const res = await fetch(`${API_BASE}/crm/relevamiento?stage_id=0&tag_id=${globalTagId}`);
  if (!res.ok) throw new Error("fetch failed");
  return res.json();
}

async function loadLicenciasTab() {
  const countEl = document.getElementById("licencias-count");
  const tbody   = document.getElementById("licencias-body");
  if (countEl) countEl.textContent = "Cargando...";
  if (tbody)   tbody.innerHTML = `<tr><td colspan="12" class="text-center py-8 text-slate-500">Cargando...</td></tr>`;

  try {
    const data = await fetchAllActiveOpps();
    // Filter to only opps with licencias = "Si"
    allLicenciasOpps = (data.opportunities || []).filter(o => o.licencias === "Si");
    licenciasLoaded  = true;
    populateLicenciasFilters(allLicenciasOpps);
    filterLicenciasOpps();
    loadLicProfiles();
  } catch (e) {
    if (countEl) countEl.textContent = "Error al cargar";
    if (tbody)   tbody.innerHTML = `<tr><td colspan="12" class="text-center py-8 text-red-400">Error al cargar datos</td></tr>`;
  }
}

function populateLicenciasFilters(opps) {
  // Stage filter
  const stageSel = document.getElementById("licencias-stage-select");
  if (stageSel) {
    const stages = [...new Set(opps.map(o => o.stage || "").filter(Boolean))]
      .sort((a, b) => (parseInt(a) || 99) - (parseInt(b) || 99));
    stageSel.innerHTML = `<option value="">Todas las etapas</option>` +
      stages.map(s => `<option value="${s}">${fixStr(s)}</option>`).join("");
  }
  // Seller filter
  const sellerSel = document.getElementById("licencias-seller-select");
  if (sellerSel) {
    const sellers = [...new Set(opps.map(o => o.seller || "").filter(Boolean))].sort();
    sellerSel.innerHTML = `<option value="">Todos los vendedores</option>` +
      sellers.map(s => `<option value="${s}">${fixStr(s)}</option>`).join("");
  }
}

function filterLicenciasOpps() {
  const searchVal = (document.getElementById("licencias-search")?.value  || "").toLowerCase().trim();
  const stageVal  =  document.getElementById("licencias-stage-select")?.value  || "";
  const sellerVal =  document.getElementById("licencias-seller-select")?.value || "";

  let filtered = allLicenciasOpps.filter(o => {
    if (stageVal  && o.stage  !== stageVal)  return false;
    if (sellerVal && o.seller !== sellerVal) return false;
    if (searchVal && !fixStr(o.name).toLowerCase().includes(searchVal)) return false;
    return true;
  });

  const countEl = document.getElementById("licencias-count");
  if (countEl) countEl.textContent = `${filtered.length} oportunidad${filtered.length !== 1 ? "es" : ""} con licencias`;

  renderTable(filtered, true, "licencias-body", "licencias-thead");

  // Add click-to-navigate and 👁 profile button on each row
  document.querySelectorAll("#licencias-body tr[data-opp-name]").forEach(tr => {
    tr.style.cursor = "pointer";
    tr.title = "Ver en Detalle Oportunidades";
    tr.addEventListener("click", (e) => {
      if (e.target.closest(".eye-btn")) return;
      navigateToDetalle(tr.dataset.oppName);
    }, { once: true });

    // Add eye button to first td
    const firstTd = tr.querySelector("td:first-child");
    if (firstTd && !firstTd.querySelector(".eye-btn")) {
      const clientName = tr.dataset.oppClient || "";
      const eyeBtn = document.createElement("button");
      eyeBtn.className = "eye-btn text-slate-500 hover:text-indigo-400 transition-colors mr-1 text-xs";
      eyeBtn.title = "Ver perfil de licenciamiento";
      eyeBtn.textContent = "👁";
      eyeBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        setLicProfileEyeFilter(clientName);
      });
      firstTd.prepend(eyeBtn);
    }
  });
}

// ---------------------------------------------------------------------------
// Tab navigation
// ---------------------------------------------------------------------------

function switchTab(tab) {
  const tabs = ["dashboard", "actividades", "licencias", "clientes", "my-tasks", "lost-history", "leads", "detalle", "objetivos", "gen-demanda", "analisis", "forecast", "load-controls"];
  tabs.forEach(t => {
    document.getElementById(`tab-${t}`)?.classList.toggle("hidden", t !== tab);
    const btn = document.getElementById(`tab-btn-${t}`);
    if (!btn) return;
    // Don't touch buttons hidden by the mode selector
    if (btn.dataset.modeHidden === "1") return;
    if (t === tab) {
      btn.className = "px-5 py-2 rounded-lg text-sm font-medium transition-colors dw-btn-primary";
    } else {
      btn.className = "px-5 py-2 rounded-lg text-sm font-medium transition-colors bg-slate-700 text-slate-300 hover:bg-slate-600";
    }
  });
  if (tab === "licencias"     && !licenciasLoaded)     loadLicenciasTab();
  if (tab === "clientes"      && !clientesLoaded)      loadClientesTab();
  if (tab === "my-tasks"      && !myTasksLoaded)        loadMyTasksTab();
  if (tab === "lost-history"  && !lostHistoryLoaded)   loadLostHistoryTab();
  if (tab === "leads"         && !leadsLoaded)         loadLeadsTab();
  if (tab === "detalle"       && !detalleLoaded)       loadDetalleTab();
  if (tab === "analisis")                              loadAnalisisTab();
  if (tab === "objetivos")                             loadObjetivosTab();
  if (tab === "gen-demanda")                           _gdInit();
  if (tab === "forecast")                              _fcInit();
  if (tab === "load-controls")                         _lcLoad();
  _initTabFeedback();
}

// ---------------------------------------------------------------------------
// Tab: CLIENTES
// ---------------------------------------------------------------------------

let allClientes      = [];
let clientesLoaded   = false;
let expandedClientes = new Set();
let allExClientes    = [];
let exClientesLoaded = false;
let _clientesSubTab  = "clientes";

function switchClientesSubTab(tab) {
  _clientesSubTab = tab;
  const tabs = ["leads", "clientes", "ex-clientes", "perfilamiento"];
  tabs.forEach(t => {
    document.getElementById(`sub-tab-${t}`)?.classList.toggle("hidden", t !== tab);
    const btn = document.getElementById(`sub-tab-btn-${t}`);
    if (!btn) return;
    btn.className = t === tab
      ? "px-4 py-1.5 rounded-lg text-sm font-medium transition-colors dw-btn-primary"
      : "px-4 py-1.5 rounded-lg text-sm font-medium transition-colors bg-slate-700 text-slate-300 hover:bg-slate-600";
  });
  if (tab === "ex-clientes" && !exClientesLoaded) loadExClientesTab();
  if (tab === "perfilamiento") {
    if (!_licProfileLoaded) loadLicProfiles();
    else filterLicProfile();
  }
  if (tab === "leads" && !_leadsLoaded) _leadsInit();
}

async function fetchClients() {
  const res = await fetch(`${API_BASE}/crm/clients?tag_id=${globalTagId}`);
  if (!res.ok) throw new Error(`clients fetch failed: ${res.status}`);
  return res.json();
}

async function loadClientesTab() {
  const countEl = document.getElementById("clientes-count");
  const tbody   = document.getElementById("clientes-body");
  if (countEl) countEl.textContent = "Cargando...";
  if (tbody)   tbody.innerHTML = `<tr><td colspan="5" class="text-center py-8 text-slate-500">Cargando...</td></tr>`;

  try {
    const data = await fetchClients();
    allClientes    = data.clients || [];
    clientesLoaded = true;
    expandedClientes.clear();
    _updateClientesStats(allClientes);
    _populateClienteSellerFilter(allClientes);
    filterClientes();
  } catch (e) {
    if (countEl) countEl.textContent = "Error al cargar";
    if (tbody)   tbody.innerHTML = `<tr><td colspan="5" class="text-center py-8 text-red-400">Error al cargar datos</td></tr>`;
  }
}

async function loadExClientesTab() {
  const countEl = document.getElementById("ex-clientes-count");
  const tbody   = document.getElementById("ex-clientes-body");
  if (countEl) countEl.textContent = "Cargando...";
  if (tbody)   tbody.innerHTML = `<tr><td colspan="4" class="text-center py-8 text-slate-500">Cargando...</td></tr>`;

  try {
    const res  = await fetch(`${API_BASE}/crm/ex-clients`);
    if (!res.ok) throw new Error("ex-clients fetch failed");
    const data = await res.json();
    allExClientes    = data.clients || [];
    exClientesLoaded = true;

    const withOpps = allExClientes.filter(c => (c.active.length + (c.history || []).length) > 0).length;
    setEl("ex-clientes-stat-total",     fmt(allExClientes.length));
    setEl("ex-clientes-stat-with-opps", fmt(withOpps));

    // Populate seller filter
    const sel = document.getElementById("ex-clientes-seller-select");
    if (sel) {
      const sellers = [...new Set(allExClientes.flatMap(c => c.sellers || []))].sort();
      sel.innerHTML = `<option value="">Todos los vendedores</option>` +
        sellers.map(s => `<option value="${s}">${fixStr(s)}</option>`).join("");
    }

    filterExClientes();
  } catch (e) {
    if (countEl) countEl.textContent = "Error al cargar";
    if (tbody)   tbody.innerHTML = `<tr><td colspan="4" class="text-center py-8 text-red-400">Error al cargar datos</td></tr>`;
  }
}

function filterExClientes() {
  const searchVal = (document.getElementById("ex-clientes-search")?.value || "").toLowerCase().trim();
  const sellerVal =  document.getElementById("ex-clientes-seller-select")?.value || "";

  const filtered = allExClientes.filter(c => {
    if (searchVal && !fixStr(c.name).toLowerCase().includes(searchVal)) return false;
    if (sellerVal && !(c.sellers || []).includes(sellerVal))              return false;
    return true;
  });

  const countEl = document.getElementById("ex-clientes-count");
  if (countEl) countEl.textContent = `${filtered.length} ex cliente${filtered.length !== 1 ? "s" : ""}`;

  const tbody = document.getElementById("ex-clientes-body");
  if (!tbody) return;

  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="4" class="text-center py-8 text-slate-500">No hay ex clientes que coincidan</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered.map(c => {
    const sellerText  = (c.sellers || []).map(fixStr).join(", ") || "—";
    const activeCount   = c.active.length;
    const prospectCount = (c.prospects || []).length;
    const activeBadge = activeCount > 0
      ? `<span class="px-2 py-0.5 rounded-full bg-indigo-500/20 text-indigo-400 font-bold">${activeCount}</span>`
      : `<span class="text-slate-600">—</span>`;
    const prospectBadge = prospectCount > 0
      ? `<span class="px-2 py-0.5 rounded-full bg-amber-400/20 text-amber-400 font-bold">${prospectCount}</span>`
      : `<span class="text-slate-600">—</span>`;
    return `<tr class="hover:bg-slate-700/30 transition-colors">
      <td class="py-2 pr-3 text-slate-100 font-medium">${fixStr(c.name)}</td>
      <td class="py-2 pr-3 text-slate-400">${sellerText}</td>
      <td class="py-2 pr-3 text-center">${activeBadge}</td>
      <td class="py-2 text-center">${prospectBadge}</td>
    </tr>`;
  }).join("");
}

function _populateClienteSellerFilter(clients) {
  const sel = document.getElementById("clientes-seller-select");
  if (!sel) return;
  const current = sel.value;
  const sellers = [...new Set(clients.flatMap(c => c.sellers || []))].sort();
  sel.innerHTML = `<option value="">Todos los vendedores</option>` +
    sellers.map(s => `<option value="${s}" ${s === current ? "selected" : ""}>${fixStr(s)}</option>`).join("");
}

function _updateClientesStats(clients) {
  const withActive   = clients.filter(c => c.active.length   > 0).length;
  const onlyProspect = clients.filter(c => c.active.length === 0 && c.prospects.length > 0).length;
  setEl("clientes-stat-total",    fmt(clients.length));
  setEl("clientes-stat-active",   fmt(withActive));
  setEl("clientes-stat-prospect", fmt(onlyProspect));
}

function filterClientes() {
  const searchVal = (document.getElementById("clientes-search")?.value || "").toLowerCase().trim();
  const sellerVal =  document.getElementById("clientes-seller-select")?.value || "";
  const filterVal =  document.getElementById("clientes-filter")?.value  || "all";

  let filtered = allClientes.filter(c => {
    if (searchVal && !fixStr(c.name).toLowerCase().includes(searchVal)) return false;
    if (sellerVal && !(c.sellers || []).includes(sellerVal))              return false;
    if (filterVal === "active"   && c.active.length === 0)                           return false;
    if (filterVal === "prospect" && (c.prospects.length === 0 || c.active.length > 0)) return false;
    if (filterVal === "none"     && (c.active.length > 0 || c.prospects.length > 0)) return false;
    return true;
  });

  const countEl = document.getElementById("clientes-count");
  if (countEl) countEl.textContent = `${filtered.length} cliente${filtered.length !== 1 ? "s" : ""}`;

  renderClientesTable(filtered);
}

function toggleClienteExpand(pid) {
  if (expandedClientes.has(pid)) {
    expandedClientes.delete(pid);
  } else {
    expandedClientes.add(pid);
  }
  filterClientes(); // re-render preserving current filter/search
}

function renderClientesTable(clients) {
  const tbody = document.getElementById("clientes-body");
  if (!tbody) return;

  const sorted = applyTableSort("clientes-body", clients, SORT_KEYS_CLI);

  const thContent =
    `<th class="text-center py-1.5 pr-2 font-medium w-6"></th>` +
    makeSortTh("clientes-body", "name",             "left",   "Cliente") +
    makeSortTh("clientes-body", "segmento",         "left",   "Segmento") +
    makeSortTh("clientes-body", "seller",           "left",   "Vendedor") +
    makeSortTh("clientes-body", "active",           "center", "Activas") +
    makeSortTh("clientes-body", "prospect",         "center", "Prospectos") +
    makeSortTh("clientes-body", "horas_ganadas",    "center", "Hs ganadas") +
    makeSortTh("clientes-body", "ultimo_proyecto",  "left",   "Último proy.");
  writeThead("clientes-thead", thContent);

  if (!sorted.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="text-center py-8 text-slate-500">No hay clientes que coincidan</td></tr>`;
    return;
  }

  const rows = [];
  for (const c of sorted) {
    const isExpanded = expandedClientes.has(c.id);
    const hasOpps    = c.active.length > 0 || c.prospects.length > 0;
    const sellerText = (c.sellers || []).map(fixStr).join(", ") || "—";

    // Badges
    const activeBadge = c.active.length > 0
      ? `<span class="px-2 py-0.5 rounded-full bg-indigo-500/20 text-indigo-400 font-bold">${c.active.length}</span>`
      : `<span class="text-slate-700">—</span>`;
    const prospectBadge = c.prospects.length > 0
      ? `<span class="px-2 py-0.5 rounded-full bg-amber-400/20 text-amber-400 font-bold">${c.prospects.length}</span>`
      : `<span class="text-slate-700">—</span>`;

    const licBadge = c.has_licencias
      ? `<span class="ml-1.5 px-1.5 py-0.5 rounded text-xs font-medium bg-sky-500/20 text-sky-400 border border-sky-500/30">Licencias</span>`
      : "";

    const segText   = fixStr(c.segmento) || "—";
    const hsGan     = c.horas_ganadas > 0 ? `<span class="text-violet-300">${fmt(c.horas_ganadas)}</span>` : `<span class="text-slate-700">—</span>`;
    const ultiProy  = c.ultimo_proyecto ? `<span class="text-slate-400 truncate max-w-xs" title="${fixStr(c.ultimo_proyecto)}">${fixStr(c.ultimo_proyecto)}</span>` : `<span class="text-slate-700">—</span>`;

    rows.push(`
      <tr class="hover:bg-slate-700/30 transition-colors ${hasOpps ? "cursor-pointer" : ""}"
          ${hasOpps ? `onclick="toggleClienteExpand(${c.id})"` : ""}>
        <td class="py-2 pr-2 text-center text-slate-500 text-xs w-6 select-none">
          ${hasOpps ? (isExpanded ? "▼" : "▶") : ""}
        </td>
        <td class="py-2 pr-3 text-slate-100 font-medium">${fixStr(c.name)}${licBadge}</td>
        <td class="py-2 pr-3 text-slate-500 text-xs whitespace-nowrap">${segText}</td>
        <td class="py-2 pr-3 text-slate-400 text-xs">${sellerText}</td>
        <td class="py-2 pr-3 text-center">${activeBadge}</td>
        <td class="py-2 pr-3 text-center">${prospectBadge}</td>
        <td class="py-2 pr-3 text-center text-xs">${hsGan}</td>
        <td class="py-2 text-xs max-w-xs">${ultiProy}</td>
      </tr>`);

    if (isExpanded) {
      // ── Activas ──
      if (c.active.length > 0) {
        rows.push(`
          <tr class="bg-indigo-950/40 border-t border-indigo-900/30">
            <td></td>
            <td colspan="7" class="py-1.5 pl-5 pr-3">
              <span class="text-xs font-semibold text-indigo-400 uppercase tracking-wider">
                Activas — etapas 1–8 (${c.active.length})
              </span>
            </td>
          </tr>`);
        for (const o of c.active) {
          const prob  = o.probability != null ? `<span class="text-amber-300">${Math.round(o.probability)}%</span>` : `<span class="text-slate-600">—</span>`;
          const horas = o.horas  ? `<span class="text-violet-300">${fmt(o.horas)} hs</span>` : `<span class="text-slate-600">—</span>`;
          rows.push(`
            <tr class="bg-indigo-950/20 hover:bg-indigo-950/30 transition-colors">
              <td></td>
              <td class="py-1.5 pl-8 pr-3 text-slate-200">${fixStr(o.name)}</td>
              <td class="py-1.5 pr-3 text-slate-400 text-xs">${fixStr(o.seller) || "—"}</td>
              <td class="py-1.5 pr-3 text-slate-400 text-xs">${fixStr(o.stage)}</td>
              <td class="py-1.5 pr-2 text-right text-xs whitespace-nowrap">${prob} · ${horas}</td>
            </tr>`);
        }
      }
      // ── Prospectos ──
      if (c.prospects.length > 0) {
        rows.push(`
          <tr class="bg-amber-950/40 border-t border-amber-900/30">
            <td></td>
            <td colspan="7" class="py-1.5 pl-5 pr-3">
              <span class="text-xs font-semibold text-amber-400 uppercase tracking-wider">
                Prospectos — etapa 0 (${c.prospects.length})
              </span>
            </td>
          </tr>`);
        for (const o of c.prospects) {
          const prob  = o.probability != null ? `<span class="text-amber-300">${Math.round(o.probability)}%</span>` : `<span class="text-slate-600">—</span>`;
          const horas = o.horas  ? `<span class="text-violet-300">${fmt(o.horas)} hs</span>` : `<span class="text-slate-600">—</span>`;
          rows.push(`
            <tr class="bg-amber-950/20 hover:bg-amber-950/30 transition-colors">
              <td></td>
              <td class="py-1.5 pl-8 pr-3 text-slate-200">${fixStr(o.name)}</td>
              <td class="py-1.5 pr-3 text-slate-400 text-xs">${fixStr(o.seller) || "—"}</td>
              <td class="py-1.5 pr-3 text-slate-400 text-xs">${fixStr(o.stage)}</td>
              <td class="py-1.5 pr-2 text-right text-xs whitespace-nowrap">${prob} · ${horas}</td>
            </tr>`);
        }
      }
      // Divider after expansion
      rows.push(`<tr class="border-t border-slate-700/50"><td colspan="5" class="py-0"></td></tr>`);
    }
  }

  // Totals row (only for top-level sorted, not expanded sub-rows)
  const totalActive   = sorted.reduce((s, c) => s + c.active.length,   0);
  const totalProspect = sorted.reduce((s, c) => s + c.prospects.length, 0);
  const tfCls = "py-2 text-slate-300 font-semibold border-t border-slate-600 text-xs";
  rows.push(`
    <tr class="bg-slate-800/60 text-xs">
      <td class="${tfCls}"></td>
      <td class="${tfCls} pr-3">Total (${sorted.length})</td>
      <td class="${tfCls} pr-3"></td>
      <td class="${tfCls} pr-3 text-center">${totalActive}</td>
      <td class="${tfCls} text-center">${totalProspect}</td>
    </tr>`);

  tbody.innerHTML = rows.join("");
}

// ===========================================================================
// Tab: LEADS
// ===========================================================================

let allLeadsCompanies = [];
let leadsLoaded       = false;
let expandedLeads     = new Set(); // Set of company keys currently expanded

const SORT_KEYS_LEADS = {
  name:  c => fixStr(c.name || "").toLowerCase(),
  count: c => c.leads.length,
};
const SORT_KEYS_LEAD_DETAIL = {
  name:    l => (l.name    || "").toLowerCase(),
  contact: l => (l.contact || "").toLowerCase(),
  seller:  l => (l.seller  || "").toLowerCase(),
  stage:   l => (l.stage   || "").toLowerCase(),
  date:    l => l.create_date || "",
};

async function fetchLeadsData() {
  const res = await fetch(`${API_BASE}/crm/leads?tag_id=${globalTagId}`);
  if (!res.ok) throw new Error("leads fetch failed");
  return res.json();
}

async function loadLeadsTab() {
  const countEl = document.getElementById("leads-count");
  const tbody   = document.getElementById("leads-body");
  if (countEl) countEl.textContent = "Cargando...";
  if (tbody)   tbody.innerHTML = `<tr><td colspan="4" class="text-center py-8 text-slate-500">Cargando...</td></tr>`;

  try {
    const data    = await fetchLeadsData();
    allLeadsCompanies = data.companies || [];
    leadsLoaded = true;
    expandedLeads.clear();

    // Stats
    const totalLeads     = data.total_leads     || 0;
    const totalCompanies = data.total_companies || 0;
    const noCompany      = allLeadsCompanies.filter(c => c.name === "Sin empresa").reduce((s,c) => s + c.leads.length, 0);
    setEl("leads-stat-leads",     fmt(totalLeads));
    setEl("leads-stat-companies", fmt(totalCompanies));
    setEl("leads-stat-nocompany", fmt(noCompany));
    setEl("leads-count", `${fmt(totalCompanies)} empresa${totalCompanies !== 1 ? "s" : ""} · ${fmt(totalLeads)} lead${totalLeads !== 1 ? "s" : ""}`);

    _populateLeadsFilters(allLeadsCompanies);
    filterLeads();
  } catch (e) {
    if (countEl) countEl.textContent = "Error al cargar";
    if (tbody)   tbody.innerHTML = `<tr><td colspan="4" class="text-center py-8 text-red-400">Error al cargar datos</td></tr>`;
  }
}

function _populateLeadsFilters(companies) {
  const allLeads = companies.flatMap(c => c.leads);
  const sellerSel = document.getElementById("leads-seller-select");
  if (sellerSel) {
    const sellers = [...new Set(allLeads.map(l => l.seller).filter(Boolean))].sort();
    sellerSel.innerHTML = `<option value="">Todos los vendedores</option>` +
      sellers.map(s => `<option value="${s}">${fixStr(s)}</option>`).join("");
  }
  const sourceSel = document.getElementById("leads-source-select");
  if (sourceSel) {
    const sources = [...new Set(allLeads.map(l => l.source).filter(Boolean))].sort();
    sourceSel.innerHTML = `<option value="">Todas las fuentes</option>` +
      sources.map(s => `<option value="${s}">${fixStr(s)}</option>`).join("");
  }
}

function clearLeadsFilters() {
  ["leads-search","leads-seller-select","leads-source-select","leads-date-from","leads-date-to"]
    .forEach(id => { const el = document.getElementById(id); if (el) el.value = ""; });
  filterLeads();
}

function filterLeads() {
  const searchVal  = (document.getElementById("leads-search")?.value         || "").toLowerCase().trim();
  const sellerVal  =  document.getElementById("leads-seller-select")?.value  || "";
  const sourceVal  =  document.getElementById("leads-source-select")?.value  || "";
  const dateFrom   =  document.getElementById("leads-date-from")?.value       || "";
  const dateTo     =  document.getElementById("leads-date-to")?.value         || "";

  // Filter individual leads first, then keep companies that have at least one matching lead
  const filtered = allLeadsCompanies.map(c => {
    const matchingLeads = c.leads.filter(l => {
      if (sellerVal && l.seller !== sellerVal) return false;
      if (sourceVal && l.source !== sourceVal) return false;
      if (dateFrom  && l.create_date < dateFrom) return false;
      if (dateTo    && l.create_date > dateTo)   return false;
      if (searchVal) {
        const matchName    = fixStr(l.name).toLowerCase().includes(searchVal);
        const matchContact = fixStr(l.contact).toLowerCase().includes(searchVal);
        const matchCompany = fixStr(c.name).toLowerCase().includes(searchVal);
        if (!matchName && !matchContact && !matchCompany) return false;
      }
      return true;
    });
    return matchingLeads.length ? { ...c, leads: matchingLeads } : null;
  }).filter(Boolean);

  renderLeadsTable(filtered);
}

function toggleLeadExpand(key) {
  if (expandedLeads.has(key)) {
    expandedLeads.delete(key);
  } else {
    expandedLeads.add(key);
  }
  filterLeads();
}

function renderLeadsTable(companies) {
  const tbody = document.getElementById("leads-body");
  if (!tbody) return;

  const sorted = applyTableSort("leads-body", companies, SORT_KEYS_LEADS);

  const thContent =
    `<th class="text-center py-1.5 pr-2 font-medium w-6"></th>` +
    makeSortTh("leads-body", "name",  "left",   "Empresa") +
    makeSortTh("leads-body", "count", "center", "Leads");
  writeThead("leads-thead", thContent);

  if (!sorted.length) {
    tbody.innerHTML = `<tr><td colspan="3" class="text-center py-8 text-slate-500">No hay leads que coincidan</td></tr>`;
    return;
  }

  const rows = [];
  for (const c of sorted) {
    const key        = `${c.id}_${c.name}`;
    const isExpanded = expandedLeads.has(key);
    const countBadge = `<span class="px-2 py-0.5 rounded-full bg-emerald-500/20 text-emerald-400 font-bold text-xs">${c.leads.length}</span>`;

    rows.push(`
      <tr class="hover:bg-slate-700/30 transition-colors cursor-pointer"
          onclick="toggleLeadExpand('${key.replace(/'/g, "\\'")}')">
        <td class="py-2 pr-2 text-center text-slate-500 text-xs w-6 select-none">${isExpanded ? "▼" : "▶"}</td>
        <td class="py-2 pr-3 text-slate-100 font-medium">${fixStr(c.name)}</td>
        <td class="py-2 text-center">${countBadge}</td>
      </tr>`);

    if (isExpanded) {
      // Sub-header for the lead list
      rows.push(`
        <tr class="bg-slate-800/60 border-t border-slate-700/50">
          <td></td>
          <td colspan="2" class="py-1 pl-4 pr-3">
            <table class="w-full text-xs">
              <thead>
                <tr class="text-slate-500 uppercase tracking-wider border-b border-slate-700/50">
                  <th class="text-left py-1 pr-3 font-medium">Lead</th>
                  <th class="text-left py-1 pr-3 font-medium">Nombre y Apellido</th>
                  <th class="text-left py-1 pr-3 font-medium">Email</th>
                  <th class="text-left py-1 pr-3 font-medium">Vendedor</th>
                  <th class="text-left py-1 pr-3 font-medium">Fuente</th>
                  <th class="text-left py-1 font-medium">Fecha</th>
                </tr>
              </thead>
              <tbody>
                ${c.leads.map(l => `
                  <tr class="hover:bg-slate-700/20 transition-colors">
                    <td class="py-1 pr-3 text-slate-200">${fixStr(l.name)}</td>
                    <td class="py-1 pr-3 text-slate-300">${fixStr(l.contact) || "—"}</td>
                    <td class="py-1 pr-3 text-slate-400">
                      ${l.email ? `<a href="mailto:${l.email}" class="hover:text-sky-300 transition-colors" onclick="event.stopPropagation()">${l.email}</a>` : "—"}
                    </td>
                    <td class="py-1 pr-3 text-slate-400">${fixStr(l.seller) || "—"}</td>
                    <td class="py-1 pr-3 text-slate-500">${fixStr(l.source) || "—"}</td>
                    <td class="py-1 text-slate-500">${l.create_date || "—"}</td>
                  </tr>`).join("")}
              </tbody>
            </table>
          </td>
        </tr>`);

      rows.push(`<tr class="border-t border-slate-700/30"><td colspan="3" class="py-0"></td></tr>`);
    }
  }

  // Totals row
  const totalLeads = sorted.reduce((s, c) => s + c.leads.length, 0);
  const ltfCls = "py-2 text-slate-300 font-semibold border-t border-slate-600 text-xs";
  rows.push(`
    <tr class="bg-slate-800/60 text-xs">
      <td class="${ltfCls}"></td>
      <td class="${ltfCls} pr-3">Total (${sorted.length} empresas)</td>
      <td class="${ltfCls} text-center">${totalLeads}</td>
    </tr>`);

  tbody.innerHTML = rows.join("");
}

// ===========================================================================
// OBJETIVOS DE HORAS
// ===========================================================================

let _cachedObjectivos = { nn: 0, bi: 0 };

async function _loadObjectivos() {
  try {
    const res = await fetch(`${API_BASE}/crm/objectives`);
    if (res.ok) _cachedObjectivos = await res.json();
  } catch {}
}

function openObjectivos() {
  const nn = document.getElementById("obj-input-nn");
  const bi = document.getElementById("obj-input-bi");
  if (nn) nn.value = _cachedObjectivos.nn || "";
  if (bi) bi.value = _cachedObjectivos.bi || "";
  document.getElementById("obj-overlay")?.classList.remove("hidden");
  document.getElementById("obj-panel")?.classList.remove("hidden");
}

function closeObjectivos() {
  document.getElementById("obj-overlay")?.classList.add("hidden");
  document.getElementById("obj-panel")?.classList.add("hidden");
}

async function saveObjectivos() {
  const nn = parseFloat(document.getElementById("obj-input-nn")?.value) || 0;
  const bi = parseFloat(document.getElementById("obj-input-bi")?.value) || 0;
  try {
    await fetch(`${API_BASE}/crm/objectives`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ nn, bi }),
    });
  } catch {}
  _cachedObjectivos = { nn, bi };
  closeObjectivos();
  renderObjectivosProgress();
}

/**
 * Updates the Target NN / Target BI KPI cards.
 * Uses won_hours_nn / won_hours_bi from the last summary call.
 * Call this whenever summary data arrives OR objectives are saved.
 */
let _lastSummaryForObj = null;  // cached summary payload

function renderObjectivosProgress(summaryData) {
  if (summaryData) _lastSummaryForObj = summaryData;
  const data = _lastSummaryForObj;

  const saved = _cachedObjectivos;
  const targetNN = saved.nn || 0;
  const targetBI = saved.bi || 0;

  const cardCombined = document.getElementById("kpi-target-combined");
  const hasTargets = !!(targetNN || targetBI);
  if (cardCombined) cardCombined.classList.toggle("hidden", !hasTargets);

  // Coverage inline section in pipeline card
  const coverageInline = document.getElementById("kpi-pipeline-coverage");
  if (coverageInline) coverageInline.classList.toggle("hidden", !hasTargets);

  if (!hasTargets) return;

  const actualNN = data?.won_hours_nn ?? 0;
  const actualBI = data?.won_hours_bi ?? 0;

  // Pipeline hours for coverage (0+1-8)
  const pipeNN = data?.pipeline_hours_nn ?? data?.total_hours_nn ?? 0;
  const pipeBI = data?.pipeline_hours_bi ?? data?.total_hours_bi ?? 0;

  function updateKpiCard(valId, ofId, barId, pctId, actual, target, barHeightClass, okColor, overColor) {
    const pct      = target > 0 ? Math.min(Math.round((actual / target) * 100), 100) : 0;
    const overflow = target > 0 && actual > target;
    setEl(valId, actual ? `${fmt(actual)} hs` : "0 hs");
    setEl(ofId,  target ? `de ${fmt(target)} hs` : "de — hs");
    const barEl = document.getElementById(barId);
    if (barEl) {
      barEl.style.width = `${pct}%`;
      barEl.className = `${barHeightClass} rounded-full transition-all duration-500 ${overflow ? overColor : okColor}`;
    }
    setEl(pctId, target > 0 ? `${pct}%${overflow ? " ✓" : ""}` : "—");
  }

  // Total row
  const totalActual = actualNN + actualBI;
  const totalTarget = targetNN + targetBI;
  updateKpiCard("kpi-target-total-val", "kpi-target-total-of", "kpi-target-total-bar", "kpi-target-total-pct",
                totalActual, totalTarget, "h-1.5", "bg-indigo-500", "bg-emerald-400");

  // NN sub-row (only if target set)
  if (targetNN) {
    updateKpiCard("kpi-target-nn-val", "kpi-target-nn-of", "kpi-target-nn-bar", "kpi-target-nn-pct",
                  actualNN, targetNN, "h-1", "bg-sky-500", "bg-emerald-400");
  }
  // BI sub-row (only if target set)
  if (targetBI) {
    updateKpiCard("kpi-target-bi-val", "kpi-target-bi-of", "kpi-target-bi-bar", "kpi-target-bi-pct",
                  actualBI, targetBI, "h-1", "bg-orange-500", "bg-emerald-400");
  }

  // Coverage card — pipeline / target ratio
  function fmtCoverage(pipe, target) {
    if (!target) return "—";
    const ratio = pipe / target;
    const pct   = Math.round(ratio * 100);
    const color = ratio >= 2 ? "text-emerald-300" : ratio >= 1 ? "text-amber-300" : "text-red-300";
    return { text: `${(ratio).toFixed(1)}x`, subtext: `${pct}%`, color };
  }

  const covNNVal = document.getElementById("kpi-coverage-nn-val");
  const covBIVal = document.getElementById("kpi-coverage-bi-val");

  if (covNNVal) {
    const cov = fmtCoverage(pipeNN, targetNN);
    if (typeof cov === "object") {
      covNNVal.textContent = cov.text;
      covNNVal.className   = `text-xs font-bold ${cov.color}`;
      covNNVal.title       = `Pipeline NN: ${fmt(pipeNN)} hs / Objetivo: ${fmt(targetNN)} hs = ${cov.subtext}`;
    } else {
      covNNVal.textContent = cov;
      covNNVal.className   = "text-xs font-bold text-slate-400";
    }
  }
  if (covBIVal) {
    const cov = fmtCoverage(pipeBI, targetBI);
    if (typeof cov === "object") {
      covBIVal.textContent = cov.text;
      covBIVal.className   = `text-xs font-bold ${cov.color}`;
      covBIVal.title       = `Pipeline BI: ${fmt(pipeBI)} hs / Objetivo: ${fmt(targetBI)} hs = ${cov.subtext}`;
    } else {
      covBIVal.textContent = cov;
      covBIVal.className   = "text-xs font-bold text-slate-400";
    }
  }
}

// Close on Escape (shared handler already covers config; add obj here)
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { closeObjectivos(); }
});

// ===========================================================================
// Tab: HISTORIAL DE OPORTUNIDADES PERDIDAS
// ===========================================================================

let allLostHistory   = [];
let lostHistoryLoaded = false;

async function loadLostHistoryTab() {
  const countEl = document.getElementById("lost-history-count");
  const tbody   = document.getElementById("lost-history-body");
  if (countEl) countEl.textContent = "Cargando...";
  if (tbody)   tbody.innerHTML = `<tr><td colspan="7" class="text-center py-8 text-slate-500">Cargando...</td></tr>`;

  try {
    const res  = await fetch(`${API_BASE}/crm/lost-history?tag_id=${globalTagId}`);
    if (!res.ok) throw new Error("lost-history fetch failed");
    const data = await res.json();

    allLostHistory    = data || [];
    lostHistoryLoaded = true;

    _populateLostHistoryFilters(allLostHistory);
    filterLostHistory();
  } catch (e) {
    if (countEl) countEl.textContent = "Error al cargar";
    if (tbody)   tbody.innerHTML = `<tr><td colspan="7" class="text-center py-8 text-red-400">Error al cargar datos</td></tr>`;
  }
}

function _populateLostHistoryFilters(opps) {
  // Year dropdown
  const yearSel   = document.getElementById("lost-history-year");
  const sellerSel = document.getElementById("lost-history-seller");
  const motivoSel = document.getElementById("lost-history-motivo");

  if (yearSel) {
    const currentYear = yearSel.value;
    const years = [...new Set(opps.map(o => o.year).filter(Boolean))].sort().reverse();
    yearSel.innerHTML = `<option value="">Todos los años</option>` +
      years.map(y => `<option value="${y}" ${y === currentYear ? "selected" : ""}>${y}</option>`).join("");
  }
  if (sellerSel) {
    const current = sellerSel.value;
    const sellers = [...new Set(opps.map(o => o.seller).filter(Boolean))].sort();
    sellerSel.innerHTML = `<option value="">Todos los vendedores</option>` +
      sellers.map(s => `<option value="${s}" ${s === current ? "selected" : ""}>${fixStr(s)}</option>`).join("");
  }
  if (motivoSel) {
    const current = motivoSel.value;
    const motivos = [...new Set(opps.map(o => o.motivo).filter(Boolean))].sort();
    motivoSel.innerHTML = `<option value="">Todos los motivos</option>` +
      motivos.map(m => `<option value="${m}" ${m === current ? "selected" : ""}>${fixStr(m)}</option>`).join("");
  }
}

function filterLostHistory() {
  const search    = (document.getElementById("lost-history-search")?.value   || "").toLowerCase().trim();
  const yearVal   =  document.getElementById("lost-history-year")?.value     || "";
  const sellerVal =  document.getElementById("lost-history-seller")?.value   || "";
  const motivoVal =  document.getElementById("lost-history-motivo")?.value   || "";

  const filtered = allLostHistory.filter(o => {
    if (yearVal   && o.year   !== yearVal)   return false;
    if (sellerVal && o.seller !== sellerVal) return false;
    if (motivoVal && o.motivo !== motivoVal) return false;
    if (search) {
      const haystack = `${o.name} ${o.client} ${o.motivo}`.toLowerCase();
      if (!haystack.includes(search)) return false;
    }
    return true;
  });

  const countEl = document.getElementById("lost-history-count");
  if (countEl) countEl.textContent = `${filtered.length} oportunidad${filtered.length !== 1 ? "es" : ""} perdidas`;

  renderLostHistoryTable(filtered);
}

function renderLostHistoryTable(opps) {
  const tbody = document.getElementById("lost-history-body");
  if (!tbody) return;

  const sorted = applyTableSort("lost-history-body", opps, {
    date:    o => o.date_closed || "",
    name:    o => (o.name    || "").toLowerCase(),
    client:  o => (o.client  || "").toLowerCase(),
    seller:  o => (o.seller  || "").toLowerCase(),
    motivo:  o => (o.motivo  || "").toLowerCase(),
    horas:   o => o.horas    ?? -1,
    revenue: o => o.revenue  ?? 0,
  });

  const thContent =
    makeSortTh("lost-history-body", "date",    "center", "Fecha cierre",  "whitespace-nowrap") +
    makeSortTh("lost-history-body", "name",    "left",   "Oportunidad") +
    makeSortTh("lost-history-body", "client",  "left",   "Cliente") +
    makeSortTh("lost-history-body", "seller",  "left",   "Vendedor",      "whitespace-nowrap") +
    makeSortTh("lost-history-body", "motivo",  "left",   "Motivo pérdida") +
    makeSortTh("lost-history-body", "horas",   "center", "Hs");
  writeThead("lost-history-thead", thContent);

  if (!sorted.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="text-center py-8 text-slate-500">No hay oportunidades que coincidan</td></tr>`;
    return;
  }

  const rows = sorted.map(o => {
    const dateCell = o.date_closed
      ? `<span class="text-slate-500 text-xs">${o.year} </span><span class="text-slate-300">${o.date_closed.slice(5).replace("-", "/")}</span>`
      : `<span class="text-slate-600 text-xs italic">Sin fecha</span>`;

    const motivoBadge = o.motivo && o.motivo !== "Sin definir"
      ? `<span class="px-1.5 py-0.5 rounded bg-red-900/40 text-red-300 text-xs">${fixStr(o.motivo)}</span>`
      : `<span class="text-slate-600 text-xs">Sin definir</span>`;

    return `
      <tr class="hover:bg-slate-700/30 transition-colors">
        <td class="py-1.5 pr-3 text-center whitespace-nowrap">${dateCell}</td>
        <td class="py-1.5 pr-3 text-slate-100">${fixStr(o.name)}</td>
        <td class="py-1.5 pr-3 text-slate-300 whitespace-nowrap">${fixStr(o.client) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-400 whitespace-nowrap">${fixStr(o.seller) || "—"}</td>
        <td class="py-1.5 pr-3">${motivoBadge}</td>
        <td class="py-1.5 text-center text-violet-300">${o.horas != null ? o.horas : "—"}</td>
      </tr>`;
  });

  const totalHoras = sorted.reduce((s, o) => s + (o.horas ?? 0), 0);
  const tfCls = "py-1.5 pr-3 text-slate-300 font-semibold border-t border-slate-600 text-xs";
  rows.push(`
    <tr class="bg-slate-800/60 text-xs">
      <td colspan="5" class="${tfCls}">Total (${sorted.length})</td>
      <td class="${tfCls} text-center text-violet-300">${totalHoras || "—"}</td>
    </tr>`);

  tbody.innerHTML = rows.join("");
}

// ===========================================================================
// Analytics: CONVERSIÓN DE LEADS
// ===========================================================================

let lastLeadConvData = null;
let leadConvTab      = "prospect";

async function fetchAndRenderLeadConversion() {
  const countEl = document.getElementById("analytics-lead-conv-count");
  if (countEl) countEl.textContent = "Cargando...";
  ["lc-total","lc-converted","lc-active","lc-lost"].forEach(id => setEl(id, "…"));

  try {
    const res = await fetch(`${API_BASE}/crm/lead-conversion?tag_id=${globalTagId}`);
    if (!res.ok) throw new Error();
    lastLeadConvData = await res.json();
    _renderLeadConvPanel();
  } catch {
    if (countEl) countEl.textContent = "Error al cargar";
  }
}

let _lcSortCol  = null;
let _lcSortAsc  = true;
let _lcAllRows  = [];
let _utmCollapsed = new Set(); // keys of collapsed nodes
let _utmAllData   = [];        // stored for toggle-all
let _utmCharts    = {};        // chart instances per campaign

function _filterLeadConvTable() {
  const search    = (document.getElementById("lc-search")?.value    || "").toLowerCase().trim();
  const fCampana  = document.getElementById("lc-f-campana")?.value  || "";
  const fMedio    = document.getElementById("lc-f-medio")?.value    || "";
  const fOrigen   = document.getElementById("lc-f-origen")?.value   || "";
  const fSeller   = document.getElementById("lc-f-seller")?.value   || "";
  const countEl   = document.getElementById("lc-row-count");

  const visible = _lcAllRows.filter(r => {
    if (fCampana && r.campana !== fCampana) return false;
    if (fMedio   && r.medio   !== fMedio)   return false;
    if (fOrigen  && r.origen  !== fOrigen)  return false;
    if (fSeller  && r.seller  !== fSeller)  return false;
    if (search) {
      const hay = Object.values(r).map(v => String(v||"").toLowerCase()).join(" ");
      if (!hay.includes(search)) return false;
    }
    return true;
  });

  if (countEl) countEl.textContent = `${visible.length} registro${visible.length !== 1 ? "s" : ""}`;
  _renderLeadConvRows(visible);
}

function _clearLeadConvFilters() {
  ["lc-search","lc-f-campana","lc-f-medio","lc-f-origen","lc-f-seller"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = "";
  });
  _filterLeadConvTable();
}

function _populateLeadConvFilters(rows) {
  const uniq = key => [...new Set(rows.map(r => r[key]).filter(Boolean))].sort();
  const fill = (id, values, label) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    const cur = sel.value;
    sel.innerHTML = `<option value="">${label}</option>` +
      values.map(v => `<option value="${v}" ${v===cur?"selected":""}>${fixStr(v)}</option>`).join("");
  };
  fill("lc-f-campana", uniq("campana"), "Todas las campañas");
  fill("lc-f-medio",   uniq("medio"),   "Todos los medios");
  fill("lc-f-origen",  uniq("origen"),  "Todos los orígenes");
  fill("lc-f-seller",  uniq("seller"),  "Todos los vendedores");
}

function _sortLeadConvBy(col) {
  if (_lcSortCol === col) { _lcSortAsc = !_lcSortAsc; }
  else { _lcSortCol = col; _lcSortAsc = true; }

  _lcAllRows.sort((a, b) => {
    const va = String(a[col] ?? "").toLowerCase();
    const vb = String(b[col] ?? "").toLowerCase();
    return _lcSortAsc ? va.localeCompare(vb) : vb.localeCompare(va);
  });

  // Re-apply search filter after sort
  _filterLeadConvTable();
}

function _renderLeadConvPanel() {
  const d = lastLeadConvData;
  if (!d) return;

  // KPI card
  setEl("analytics-lead-conv-any", `${d.rate_any_conv}%`);
  setEl("analytics-lead-conv-adv", `${d.rate_adv_opp}%`);
  // reset search on new data load
  const searchEl = document.getElementById("lc-search");
  if (searchEl) searchEl.value = "";
  _lcSortCol = null; _lcSortAsc = true;

  const countEl = document.getElementById("analytics-lead-conv-count");
  if (countEl) countEl.textContent =
    `${d.total} leads (${d.total_companies} empresas únicas) · ` +
    `${d.any_conv_companies} emp. convertidas (${d.rate_any_conv}%) · ` +
    `${d.adv_opp_companies} a oportunidad (${d.rate_adv_opp}%) · ` +
    `${d.won_companies} ganadas (${d.rate_won}%)`;

  setEl("lc-total",            d.total);
  setEl("lc-total-companies",  d.total_companies);
  setEl("lc-still-lead",        d.still_lead);
  setEl("lc-still-lead-co",    d.still_lead_companies);
  setEl("lc-lost-lead",        d.lost_lead);
  setEl("lc-lost-lead-co",     d.lost_lead_companies);
  setEl("lc-any-conv-co",      d.any_conv_companies);
  setEl("lc-rate-any",         `${d.rate_any_conv}%`);
  setEl("lc-adv-opp-co",       d.adv_opp_companies);
  setEl("lc-rate-adv",         `${d.rate_adv_opp}%`);
  setEl("lc-won-co",           d.won_companies);
  setEl("lc-rate-won",         `${d.rate_won}%`);
  setEl("lc-lost-opp-co",      d.lost_opp_companies);
  setEl("lc-rate-lost-opp",    `${d.rate_lost_opp}%`);

  // Leads por año
  _renderLeadsPerYearChart(d.leads_per_year || []);

  // Origen de marketing breakdown
  const origenSection = document.getElementById("lc-origen-section");
  const origenList    = document.getElementById("lc-origen-list");
  const origenData    = d.origen_summary || [];
  if (origenSection) origenSection.classList.toggle("hidden", !origenData.length);
  if (origenList && origenData.length) {
    const maxCount = origenData[0]?.count || 1;
    origenList.innerHTML = origenData.map(o => {
      const barPct = Math.round((o.count / maxCount) * 100);
      return `<div class="flex items-center gap-2 bg-slate-800/60 rounded-lg px-3 py-1.5 border border-slate-700/50" style="min-width:140px">
        <div class="flex-1 min-w-0">
          <p class="text-slate-200 text-xs font-medium truncate" title="${fixStr(o.origen)}">${fixStr(o.origen)}</p>
          <div class="flex items-center gap-1.5 mt-0.5">
            <div class="flex-1 bg-slate-700 rounded-full h-1">
              <div class="bg-indigo-500 h-1 rounded-full" style="width:${barPct}%"></div>
            </div>
          </div>
        </div>
        <div class="text-right flex-shrink-0">
          <p class="text-indigo-300 text-sm font-bold">${o.count}</p>
          <p class="text-slate-500 text-xs">${o.pct}%</p>
        </div>
      </div>`;
    }).join("");
  }

  // UTM hierarchy tree
  _renderUtmTree(d.utm_hierarchy || []);

  _renderLeadConvTable(leadConvTab);
}

function _renderUtmTree(hierarchy) {
  const section = document.getElementById("lc-utm-section");
  const tree    = document.getElementById("lc-utm-tree");
  if (!section || !tree) return;
  section.classList.toggle("hidden", !hierarchy.length);
  if (!hierarchy.length) { _renderUtmCharts([]); return; }

  _utmAllData = hierarchy;
  const totalAll = hierarchy.reduce((s, ca) => s + ca.count, 0);
  const maxCount = hierarchy[0]?.count || 1;

  tree.innerHTML = hierarchy.map((ca, ci) => {
    const caKey  = `ca:${ci}`;
    const caBar  = Math.round((ca.count / maxCount) * 100);
    const caPct  = totalAll > 0 ? ((ca.count / totalAll)*100).toFixed(1) : 0;
    const caOpen = !_utmCollapsed.has(caKey);

    const mediosHtml = ca.medios.map((me, mi) => {
      const meKey  = `me:${ci}:${mi}`;
      const meBar  = Math.round((me.count / ca.count) * 100);
      const mePct  = ca.count > 0 ? ((me.count / ca.count)*100).toFixed(1) : 0;
      const meOpen = !_utmCollapsed.has(meKey);

      const origensHtml = me.origenes.map(or => {
        const orPct = me.count > 0 ? ((or.count / me.count)*100).toFixed(1) : 0;
        const orBar = Math.round((or.count / me.count) * 100);
        return `<div class="flex items-center gap-2 py-0.5 pl-8">
          <span class="text-slate-600 text-xs select-none mr-1">└</span>
          <span class="text-slate-500 text-xs flex-1 truncate">${fixStr(or.origen)}</span>
          <div class="w-16 bg-slate-700/60 rounded-full h-1 flex-shrink-0">
            <div class="bg-slate-400 h-1 rounded-full" style="width:${orBar}%"></div>
          </div>
          <span class="text-slate-400 text-xs w-5 text-right">${or.count}</span>
          <span class="text-slate-600 text-xs w-8 text-right">${orPct}%</span>
        </div>`;
      }).join("");

      return `<div class="pl-4">
        <div class="flex items-center gap-2 py-0.5 cursor-pointer hover:bg-slate-700/20 rounded px-1"
             onclick="event.stopPropagation();_toggleUtmNode('${meKey}')">
          <span class="text-slate-500 text-xs select-none w-3">${meOpen ? "▼" : "▶"}</span>
          <span class="text-indigo-300 text-xs font-medium flex-1 truncate">${fixStr(me.medio)}</span>
          <div class="w-20 bg-slate-700/60 rounded-full h-1.5 flex-shrink-0">
            <div class="bg-indigo-400 h-1.5 rounded-full" style="width:${meBar}%"></div>
          </div>
          <span class="text-indigo-300 text-xs font-semibold w-5 text-right">${me.count}</span>
          <span class="text-slate-500 text-xs w-8 text-right">${mePct}%</span>
        </div>
        ${meOpen ? origensHtml : ""}
      </div>`;
    }).join("");

    return `<div class="card rounded-lg p-3">
      <div class="flex items-center gap-2 cursor-pointer hover:bg-slate-700/10 rounded px-1 py-0.5"
           onclick="_toggleUtmNode('${caKey}')">
        <span class="text-slate-400 text-xs select-none w-3">${caOpen ? "▼" : "▶"}</span>
        <span class="text-teal-400 text-xs font-bold flex-1 truncate">${fixStr(ca.campana)}</span>
        <div class="w-24 bg-slate-700 rounded-full h-2 flex-shrink-0">
          <div class="bg-teal-500 h-2 rounded-full" style="width:${caBar}%"></div>
        </div>
        <span class="text-teal-300 text-sm font-bold w-6 text-right">${ca.count}</span>
        <span class="text-teal-600 text-xs w-10 text-right">${caPct}%</span>
      </div>
      ${caOpen ? `<div class="mt-1">${mediosHtml}</div>` : ""}
    </div>`;
  }).join("");

  _renderUtmCharts(hierarchy);
}

function _renderLeadsPerYearChart(data) {
  const section = document.getElementById("lc-year-section");
  if (!section) return;
  section.classList.toggle("hidden", !data.length);
  if (!data.length) return;

  const ctx = document.getElementById("lc-year-chart");
  if (!ctx) return;
  if (charts["lc-year-chart"]) charts["lc-year-chart"].destroy();

  const max = Math.max(...data.map(d => d.count));

  charts["lc-year-chart"] = new Chart(ctx, {
    type: "bar",
    data: {
      labels: data.map(d => d.year),
      datasets: [{
        label: "Leads creados",
        data:  data.map(d => d.count),
        backgroundColor: data.map(d =>
          d.year === String(new Date().getFullYear()) ? "#6366f1" : "#334155"
        ),
        borderColor: data.map(d =>
          d.year === String(new Date().getFullYear()) ? "#818cf8" : "#475569"
        ),
        borderWidth: 1,
        borderRadius: 4,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: {
          label: c => ` ${c.parsed.y} lead${c.parsed.y !== 1 ? "s" : ""}`,
        }},
      },
      scales: {
        x: { ticks: { color: "#94a3b8", font: { size: 11 } }, grid: { color: "#1e293b" } },
        y: { ticks: { color: "#94a3b8", font: { size: 11 } }, grid: { color: "#1e293b33" },
             max: Math.ceil(max * 1.15) },
      },
    },
  });
}

function _toggleUtmNode(key) {
  if (_utmCollapsed.has(key)) _utmCollapsed.delete(key);
  else _utmCollapsed.add(key);
  _renderUtmTree(_utmAllData);
}

function _toggleAllUtm() {
  const btn = document.getElementById("lc-utm-toggle-all");
  const allKeys = [];
  _utmAllData.forEach((ca, ci) => {
    allKeys.push(`ca:${ci}`);
    ca.medios.forEach((_, mi) => allKeys.push(`me:${ci}:${mi}`));
  });
  const allCollapsed = allKeys.every(k => _utmCollapsed.has(k));
  if (allCollapsed) { _utmCollapsed.clear(); if (btn) btn.textContent = "Comprimir todo"; }
  else { allKeys.forEach(k => _utmCollapsed.add(k)); if (btn) btn.textContent = "Expandir todo"; }
  _renderUtmTree(_utmAllData);
}

function _renderUtmCharts(hierarchy) {
  const container = document.getElementById("lc-utm-charts");
  if (!container) return;

  // Destroy old chart instances
  Object.values(_utmCharts).forEach(c => { try { c.destroy(); } catch {} });
  _utmCharts = {};

  if (!hierarchy.length) { container.innerHTML = ""; return; }

  container.innerHTML = hierarchy.map((ca, ci) => `
    <div class="card rounded-xl p-4">
      <p class="text-xs font-semibold text-slate-400 uppercase tracking-wider mb-3">
        Campaña: <span class="text-teal-400">${fixStr(ca.campana)}</span>
        <span class="text-slate-600 ml-2">${ca.count} oportunidades</span>
      </p>
      <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div>
          <p class="text-xs text-slate-500 text-center mb-2">Por Medio</p>
          <div class="relative" style="height:180px"><canvas id="utm-chart-medio-${ci}"></canvas></div>
        </div>
        <div>
          <p class="text-xs text-slate-500 text-center mb-2">Por Origen</p>
          <div class="relative" style="height:180px"><canvas id="utm-chart-origen-${ci}"></canvas></div>
        </div>
      </div>
    </div>`).join("");

  // Render after DOM update
  requestAnimationFrame(() => {
    hierarchy.forEach((ca, ci) => {
      // Medium chart
      const medioLabels = ca.medios.map(m => fixStr(m.medio));
      const medioCounts = ca.medios.map(m => m.count);
      _utmCharts[`medio-${ci}`] = _makeUtmDoughnut(`utm-chart-medio-${ci}`, medioLabels, medioCounts);

      // Origin chart (all origins flattened for this campaign)
      const origenMap = {};
      ca.medios.forEach(me => me.origenes.forEach(or => {
        origenMap[or.origen] = (origenMap[or.origen] || 0) + or.count;
      }));
      const orLabels = Object.keys(origenMap).sort((a,b) => origenMap[b]-origenMap[a]);
      const orCounts = orLabels.map(k => origenMap[k]);
      _utmCharts[`origen-${ci}`] = _makeUtmDoughnut(`utm-chart-origen-${ci}`, orLabels, orCounts);
    });
  });
}

function _makeUtmDoughnut(canvasId, labels, counts) {
  const ctx = document.getElementById(canvasId);
  if (!ctx) return null;
  const total = counts.reduce((s,c) => s+c, 0);
  return new Chart(ctx, {
    type: "doughnut",
    data: {
      labels,
      datasets: [{ data: counts, backgroundColor: PALETTE, borderColor: "#1e293b", borderWidth: 2 }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { position: "right", labels: { color: "#94a3b8", font: { size: 10 }, padding: 8, boxWidth: 10 } },
        tooltip: { callbacks: { label: c => {
          const pct = total > 0 ? ((c.parsed/total)*100).toFixed(1) : 0;
          return ` ${c.label}: ${c.parsed} (${pct}%)`;
        }}},
      },
    },
  });
}

function setLeadConvTab(tab) {
  leadConvTab = tab;
  const tabColors = {
    "prospect":   "teal",
    "opp":        "indigo",
    "won":        "emerald",
    "lost-opp":   "red",
    "still-lead": "slate",
    "lost-lead":  "red",
  };
  ["prospect","opp","won","lost-opp","still-lead","lost-lead"].forEach(t => {
    const btn = document.getElementById(`lc-tab-${t}`);
    if (!btn) return;
    const c = tabColors[t] || "slate";
    btn.className = `px-3 py-1.5 text-xs font-medium rounded-lg transition-colors ${
      t === tab ? `bg-${c}-700 text-white` : "bg-slate-700 text-slate-300 hover:bg-slate-600"
    }`;
  });
  _renderLeadConvTable(tab);
}

function _thSort(col, label) {
  const arrow = _lcSortCol === col ? (_lcSortAsc ? " ▲" : " ▼") : "";
  return `<th class="text-left py-1.5 pr-3 font-medium cursor-pointer hover:text-slate-200 select-none whitespace-nowrap"
    onclick="_sortLeadConvBy('${col}')">${label}${arrow}</th>`;
}
function _thSortC(col, label) { // center-aligned
  const arrow = _lcSortCol === col ? (_lcSortAsc ? " ▲" : " ▼") : "";
  return `<th class="text-center py-1.5 pr-3 font-medium cursor-pointer hover:text-slate-200 select-none whitespace-nowrap"
    onclick="_sortLeadConvBy('${col}')">${label}${arrow}</th>`;
}

function _renderLeadConvRows(rows) {
  const tbody   = document.getElementById("lc-detail-body");
  const countEl = document.getElementById("lc-row-count");
  if (!tbody) return;
  const isConv  = _lcCurrentIsConv;
  const color   = _lcCurrentColor;
  if (countEl) countEl.textContent = `${rows.length} registro${rows.length !== 1 ? "s" : ""}`;

  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="text-center py-6 text-slate-500">${_lcCurrentEmpty}</td></tr>`;
    return;
  }

  if (isConv) {
    tbody.innerHTML = rows.map(r => `
      <tr class="hover:bg-slate-700/30 transition-colors text-xs">
        <td class="py-1.5 pr-3 text-${color}-300 font-medium">${fixStr(r.name)}</td>
        <td class="py-1.5 pr-3 text-slate-300">${fixStr(r.company) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-400">${fixStr(r.seller) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-400">${fixStr(r.stage) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-400">${fixStr(r.campana) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-400">${fixStr(r.medio) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-400">${fixStr(r.origen) || "—"}</td>
        <td class="py-1.5 pr-3 text-center text-slate-300">${r.probability != null ? Math.round(r.probability) + "%" : "—"}</td>
        <td class="py-1.5 pr-3 text-center text-slate-500">${r.create_date || "—"}</td>
        <td class="py-1.5 text-center text-${color}-400 font-medium">${r.convert_date || "—"}</td>
      </tr>`).join("");
  } else {
    tbody.innerHTML = rows.map(r => `
      <tr class="hover:bg-slate-700/30 transition-colors text-xs">
        <td class="py-1.5 pr-3 text-${color}-300">${fixStr(r.name)}</td>
        <td class="py-1.5 pr-3 text-slate-300">${fixStr(r.company) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-400">${fixStr(r.seller) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-400">${fixStr(r.origen) || "—"}</td>
        <td class="py-1.5 text-center text-slate-500">${r.create_date || "—"}</td>
      </tr>`).join("");
  }
}

let _lcCurrentIsConv = true;
let _lcCurrentColor  = "teal";
let _lcCurrentEmpty  = "Sin registros";

function _renderLeadConvTable(tab) {
  const thead = document.getElementById("lc-detail-thead");
  const tbody = document.getElementById("lc-detail-body");
  if (!thead || !tbody || !lastLeadConvData) return;

  // Reset search & sort on tab change
  const searchEl = document.getElementById("lc-search");
  if (searchEl) searchEl.value = "";
  _lcSortCol = null; _lcSortAsc = true;

  const tabConfig = {
    "prospect":   { list: "prospect_list",   color: "teal",    isConv: true,  empty: "Sin leads en prospecto" },
    "opp":        { list: "opp_list",        color: "indigo",  isConv: true,  empty: "Sin leads en oportunidad activa" },
    "won":        { list: "won_list",        color: "emerald", isConv: true,  empty: "Sin leads ganados" },
    "lost-opp":   { list: "lost_opp_list",   color: "red",     isConv: true,  empty: "Sin leads perdidos" },
    "still-lead": { list: "still_lead_list", color: "slate",   isConv: false, empty: "Sin leads activos" },
    "lost-lead":  { list: "lost_lead_list",  color: "red",     isConv: false, empty: "Sin leads perdidos sin conv." },
  };

  const cfg = tabConfig[tab];
  if (!cfg) return;

  _lcCurrentIsConv = cfg.isConv;
  _lcCurrentColor  = cfg.color;
  _lcCurrentEmpty  = cfg.empty;
  _lcAllRows       = [...(lastLeadConvData[cfg.list] || [])];
  _populateLeadConvFilters(_lcAllRows);
  _clearLeadConvFilters();

  // Build sortable header
  if (cfg.isConv) {
    thead.innerHTML = `<tr class="text-slate-400 text-xs uppercase tracking-wider border-b border-slate-700">
      ${_thSort("name",         "Nombre")}
      ${_thSort("company",      "Empresa")}
      ${_thSort("seller",       "Vendedor")}
      ${_thSort("stage",        "Etapa actual")}
      ${_thSort("campana",      "Campaña")}
      ${_thSort("medio",        "Medio")}
      ${_thSort("origen",       "Origen")}
      ${_thSortC("probability", "Prob.")}
      ${_thSortC("create_date", "Creado")}
      ${_thSortC("convert_date","Fecha conv.")}
    </tr>`;
  } else {
    thead.innerHTML = `<tr class="text-slate-400 text-xs uppercase tracking-wider border-b border-slate-700">
      ${_thSort("name",        "Lead")}
      ${_thSort("company",     "Empresa")}
      ${_thSort("seller",      "Vendedor")}
      ${_thSort("origen",      "Origen")}
      ${_thSortC("create_date","Creado")}
    </tr>`;
  }

  const countEl = document.getElementById("lc-row-count");
  if (countEl) countEl.textContent = `${_lcAllRows.length} registro${_lcAllRows.length !== 1 ? "s" : ""}`;
  _renderLeadConvRows(_lcAllRows);
}

// ===========================================================================
// Tab: MIS TAREAS — con drag-and-drop persistente
// ===========================================================================

let myTasksData      = [];   // all tasks in display order
let myClientPending  = new Set(); // task_keys marked as "depende cliente"
let myTasksLoaded    = false;
let _dragSrcIndex    = null;

async function _loadMyTasksUsers() {
  const sel = document.getElementById("my-tasks-user");
  if (!sel || sel.options.length > 1) return; // already populated
  try {
    const r = await fetch(`${API_BASE}/crm/my-tasks/users`);
    if (!r.ok) return;
    const users = await r.json();
    const current = sel.value;
    sel.innerHTML = `<option value="">Seleccioná un responsable...</option>` +
      users.map(u => `<option value="${u}" ${u === current ? "selected" : ""}>${fixStr(u)}</option>`).join("");
    // Pre-select Juan Manuel Melgarejo if present
    if (!current) {
      const jm = users.find(u => u.toLowerCase().includes("juan manuel"));
      if (jm) sel.value = jm;
    }
  } catch {}
}

async function loadMyTasksTab(force = false) {
  const countEl = document.getElementById("my-tasks-count");
  const tbody   = document.getElementById("my-tasks-body");

  await _loadMyTasksUsers();

  const sel      = document.getElementById("my-tasks-user");
  const odooUser = sel?.value || "";

  if (!odooUser) {
    if (countEl) countEl.textContent = "Seleccioná un responsable";
    if (tbody)   tbody.innerHTML = `<tr><td colspan="12" class="text-center py-8 text-slate-500">Seleccioná un responsable del dropdown</td></tr>`;
    _renderClientPending([]);
    return;
  }

  if (countEl) countEl.textContent = "Cargando...";
  if (tbody)   tbody.innerHTML = `<tr><td colspan="12" class="text-center py-8 text-slate-500">Cargando...</td></tr>`;

  try {
    const [tasksRes, pendingRes] = await Promise.all([
      fetch(`${API_BASE}/crm/my-tasks?odoo_user=${encodeURIComponent(odooUser)}&tag_id=${globalTagId}`),
      fetch(`/comercial/tablero-odoo/api/state/client-pending`),
    ]);
    if (!tasksRes.ok) throw new Error(await tasksRes.text());
    myTasksData     = await tasksRes.json();
    myClientPending = new Set(pendingRes.ok ? await pendingRes.json() : []);
    myTasksLoaded   = true;
    _renderMyTasks();
  } catch (e) {
    if (countEl) countEl.textContent = "Error al cargar";
    if (tbody)   tbody.innerHTML = `<tr><td colspan="12" class="text-center py-8 text-red-400">Error: ${e.message}</td></tr>`;
  }
}

let _myTasksSortDir = null; // null = manual order, "asc", "desc"

function _toggleMyTasksSort() {
  _myTasksSortDir = _myTasksSortDir === null ? "asc" : _myTasksSortDir === "asc" ? "desc" : null;
  const icon = document.getElementById("my-tasks-sort-icon");
  if (icon) icon.textContent = _myTasksSortDir === "asc" ? "↑" : _myTasksSortDir === "desc" ? "↓" : "⇅";
  _renderMyTasks();
}

function _renderMyTasks() {
  let active  = myTasksData.filter(t => !myClientPending.has(t.task_key));
  const pending = myTasksData.filter(t =>  myClientPending.has(t.task_key));

  if (_myTasksSortDir !== null) {
    active = [...active].sort((a, b) => {
      const da = a.days_until ?? Infinity;
      const db = b.days_until ?? Infinity;
      return _myTasksSortDir === "asc" ? da - db : db - da;
    });
  }
  const countEl = document.getElementById("my-tasks-count");

  const overdue = active.filter(t => t.days_until != null && t.days_until < 0).length;
  if (countEl) countEl.textContent =
    `${active.length} tarea${active.length !== 1 ? "s" : ""}` +
    (overdue ? ` · ${overdue} retrasada${overdue !== 1 ? "s" : ""}` : "") +
    (pending.length ? ` · ${pending.length} esperando cliente` : "");

  // ── Tabla activa ──────────────────────────────────────────────────────────
  const tbody = document.getElementById("my-tasks-body");
  if (tbody) {
    if (!active.length) {
      tbody.innerHTML = `<tr><td colspan="8" class="text-center py-6 text-slate-500">Sin tareas activas 🎉</td></tr>`;
    } else {
      tbody.innerHTML = active.map((t, i) => {
        const dateCls = actionBadgeBg(t.days_until);
        const dText   = t.days_until == null ? "" :
                        t.days_until < 0   ? `venc.${Math.abs(t.days_until)}d` :
                        t.days_until === 0 ? "hoy" : `${t.days_until}d`;
        const detail  = [fixStr(t.summary), fixStr(t.note)].filter(Boolean).join(" · ") || "";
        const rowCls  = t.days_until != null && t.days_until < 0 ? "bg-red-950/20" : "";
        const stats   = [
          fmtPriority(t.priority),
          t.probability != null ? `<span class="text-slate-300">${Math.round(t.probability)}%</span>` : "",
          t.horas ? `<span class="text-violet-300">${t.horas}h</span>` : "",
        ].filter(Boolean).join(" ");
        return `
          <tr class="hover:bg-slate-700/30 transition-colors ${rowCls}"
              draggable="true" data-key="${t.task_key}"
              ondragstart="_onTaskDragStart(event,'${t.task_key}')"
              ondragover="_onTaskDragOver(event)"
              ondragleave="_onTaskDragLeave(event)"
              ondrop="_onTaskDrop(event,'${t.task_key}')"
              ondragend="_onTaskDragEnd(event)">
            <td class="py-1.5 pr-2 text-center">
              <span class="drag-handle text-slate-600 select-none mr-1" title="Arrastrá">⠿</span><span class="text-slate-400 font-bold">${i + 1}</span>
            </td>
            <td class="py-1.5 pr-2">
              <span class="px-1.5 py-0.5 rounded-full text-xs ${dateCls} whitespace-nowrap">${t.date ?? "—"}</span>
              ${dText ? `<span class="text-xs text-slate-500 ml-1">${dText}</span>` : ""}
            </td>
            <td class="py-1.5 pr-2 text-slate-100 font-medium truncate max-w-0" title="${fixStr(t.opp)}">${fixStr(t.opp)}</td>
            <td class="py-1.5 pr-2 text-slate-400 truncate max-w-0" title="${fixStr(t.client)}">${fixStr(t.client)}</td>
            <td class="py-1.5 pr-2 truncate max-w-0">
              <span class="text-slate-400 block truncate" title="${fixStr(t.type)}">${fixStr(t.type)}</span>
              <span class="text-slate-600 block truncate text-xs" title="${fixStr(t.stage)}">${fixStr(t.stage)}</span>
            </td>
            <td class="py-1.5 pr-2 text-center text-xs">${stats || "—"}</td>
            <td class="py-1.5 pr-1 text-center">
              ${detail ? `<span class="text-slate-500 hover:text-slate-200 cursor-help text-sm" title="${detail}">ℹ</span>` : ""}
            </td>
            <td class="py-1.5 text-center">
              <button onclick="markClientPending('${t.task_key}')" title="Depende cliente"
                class="text-amber-400 hover:text-amber-300 text-base transition-colors">⏳</button>
            </td>
          </tr>`;
      }).join("");
    }
  }

  // ── Tabla pendientes cliente ──────────────────────────────────────────────
  _renderClientPending(pending);
}

function _renderClientPending(pending) {
  const section = document.getElementById("client-pending-section");
  const tbody   = document.getElementById("client-pending-body");
  const countEl = document.getElementById("client-pending-count");
  if (!section || !tbody) return;

  section.classList.toggle("hidden", pending.length === 0);
  if (countEl) countEl.textContent = `${pending.length} oportunidad${pending.length !== 1 ? "es" : ""} esperando respuesta del cliente`;

  if (!pending.length) { tbody.innerHTML = ""; return; }

  tbody.innerHTML = pending.map(t => {
    const dateCls = actionBadgeBg(t.days_until);
    const dText   = t.days_until == null ? "" :
                    t.days_until < 0   ? `venc.${Math.abs(t.days_until)}d` :
                    t.days_until === 0 ? "hoy" : `${t.days_until}d`;
    const detail  = [fixStr(t.summary), fixStr(t.note)].filter(Boolean).join(" · ") || "";
    const stats   = [
      fmtPriority(t.priority),
      t.probability != null ? `<span class="text-slate-300">${Math.round(t.probability)}%</span>` : "",
      t.horas ? `<span class="text-violet-300">${t.horas}h</span>` : "",
    ].filter(Boolean).join(" ");
    return `
      <tr class="hover:bg-slate-700/30 transition-colors bg-amber-950/10">
        <td class="py-1.5 pr-2 pl-3">
          <span class="px-1.5 py-0.5 rounded-full text-xs ${dateCls} whitespace-nowrap">${t.date ?? "—"}</span>
          ${dText ? `<span class="text-xs text-slate-500 ml-1">${dText}</span>` : ""}
        </td>
        <td class="py-1.5 pr-2 text-slate-100 font-medium truncate max-w-0" title="${fixStr(t.opp)}">${fixStr(t.opp)}</td>
        <td class="py-1.5 pr-2 text-slate-400 truncate max-w-0" title="${fixStr(t.client)}">${fixStr(t.client)}</td>
        <td class="py-1.5 pr-2 truncate max-w-0">
          <span class="text-slate-400 block truncate" title="${fixStr(t.type)}">${fixStr(t.type)}</span>
          <span class="text-slate-600 block truncate text-xs" title="${fixStr(t.stage)}">${fixStr(t.stage)}</span>
        </td>
        <td class="py-1.5 pr-2 text-center text-xs">${stats || "—"}</td>
        <td class="py-1.5 pr-1 text-center">
          ${detail ? `<span class="text-slate-500 hover:text-slate-200 cursor-help text-sm" title="${detail}">ℹ</span>` : ""}
        </td>
        <td class="py-1.5 text-center">
          <button onclick="unmarkClientPending('${t.task_key}')" title="Retomar"
            class="text-indigo-400 hover:text-indigo-300 text-base transition-colors">↩</button>
        </td>
      </tr>`;
  }).join("");
}

// ── Drag-and-drop handlers (use task_key, not index) ─────────────────────────
function _onTaskDragStart(e, key) {
  _dragSrcIndex = key;
  e.dataTransfer.effectAllowed = "move";
  e.currentTarget.classList.add("dragging");
}

function _onTaskDragOver(e) {
  e.preventDefault();
  e.dataTransfer.dropEffect = "move";
  e.currentTarget.classList.add("drag-over");
}

function _onTaskDragLeave(e) {
  e.currentTarget.classList.remove("drag-over");
}

function _onTaskDrop(e, dropKey) {
  e.preventDefault();
  e.currentTarget.classList.remove("drag-over");
  if (!_dragSrcIndex || _dragSrcIndex === dropKey) return;

  const srcIdx  = myTasksData.findIndex(t => t.task_key === _dragSrcIndex);
  const dropIdx = myTasksData.findIndex(t => t.task_key === dropKey);
  if (srcIdx === -1 || dropIdx === -1) return;

  const [moved] = myTasksData.splice(srcIdx, 1);
  myTasksData.splice(dropIdx, 0, moved);

  _renderMyTasks();
  _saveTaskOrder();
}

function _onTaskDragEnd(e) {
  e.currentTarget.classList.remove("dragging");
  document.querySelectorAll("#my-tasks-body tr").forEach(r => r.classList.remove("drag-over"));
  _dragSrcIndex = null;
}

// ── Depende cliente ───────────────────────────────────────────────────────────
async function markClientPending(taskKey) {
  myClientPending.add(taskKey);
  _renderMyTasks();
  try {
    await fetch(`/comercial/tablero-odoo/api/state/client-pending/add`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task_key: taskKey }),
    });
  } catch {}
}

async function unmarkClientPending(taskKey) {
  myClientPending.delete(taskKey);
  _renderMyTasks();
  try {
    await fetch(`/comercial/tablero-odoo/api/state/client-pending/remove`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task_key: taskKey }),
    });
  } catch {}
}

async function unmarkAllClientPending() {
  myClientPending.clear();
  _renderMyTasks();
  try {
    await fetch(`/comercial/tablero-odoo/api/state/client-pending/clear`, { method: "POST" });
  } catch {}
}

async function _saveTaskOrder() {
  try {
    await fetch(`/comercial/tablero-odoo/api/state/task-order`, {
      method:  "POST",
      headers: { "Content-Type": "application/json" },
      body:    JSON.stringify({ order: myTasksData.map(t => t.task_key) }),
    });
  } catch {}
}

// ===========================================================================
// KPI CARD DRAG (per-user layout)
// ===========================================================================

let _cardDragSrc = null;

function _initCardDrag() {
  const grid = document.getElementById("kpi-grid");
  if (!grid) return;
  grid.querySelectorAll(".draggable-card").forEach(card => {
    // Ensure card is not draggable by default — only via handle
    card.draggable = false;

    // Add drag handle if not already present
    if (!card.querySelector(".drag-handle")) {
      const handle = document.createElement("div");
      handle.className = "drag-handle absolute top-2 right-2 text-slate-600 hover:text-slate-400 cursor-grab active:cursor-grabbing select-none text-base leading-none z-10";
      handle.title = "Mover tarjeta";
      handle.innerHTML = "⠿";
      handle.style.cssText = "position:absolute;top:6px;right:8px;font-size:1rem;line-height:1;";
      card.style.position = "relative";
      card.appendChild(handle);

      handle.addEventListener("mousedown", () => { card.draggable = true; });
      handle.addEventListener("mouseleave", () => { if (!_cardDragSrc) card.draggable = false; });
    }

    card.addEventListener("dragstart", e => {
      _cardDragSrc = card;
      e.dataTransfer.effectAllowed = "move";
      setTimeout(() => card.classList.add("opacity-30"), 0);
    });
    card.addEventListener("dragend", () => {
      card.draggable = false;
      card.classList.remove("opacity-30");
      _cardDragSrc = null;
      grid.querySelectorAll(".draggable-card").forEach(c =>
        c.classList.remove("ring-2", "ring-indigo-500/60"));
    });
    card.addEventListener("dragover", e => {
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      if (_cardDragSrc && _cardDragSrc !== card)
        card.classList.add("ring-2", "ring-indigo-500/60");
    });
    card.addEventListener("dragleave", () =>
      card.classList.remove("ring-2", "ring-indigo-500/60"));
    card.addEventListener("drop", e => {
      e.preventDefault();
      card.classList.remove("ring-2", "ring-indigo-500/60");
      if (!_cardDragSrc || _cardDragSrc === card) return;
      const cards = [...grid.querySelectorAll(".draggable-card")];
      const srcIdx  = cards.indexOf(_cardDragSrc);
      const dropIdx = cards.indexOf(card);
      if (srcIdx < dropIdx) {
        grid.insertBefore(_cardDragSrc, card.nextSibling);
      } else {
        grid.insertBefore(_cardDragSrc, card);
      }
      _saveCardLayout();
    });
  });
}

async function _saveCardLayout() {
  const grid = document.getElementById("kpi-grid");
  if (!grid) return;
  const order = [...grid.querySelectorAll(".draggable-card")].map(c => c.id);
  try {
    await fetch("/comercial/tablero-odoo/api/state/layout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ card_order: order }),
    });
  } catch {}
}

async function _loadCardLayout() {
  try {
    const res = await fetch("/comercial/tablero-odoo/api/state/layout");
    if (!res.ok) return;
    const data = await res.json();
    const order = data.card_order || [];
    if (!order.length) return;
    const grid = document.getElementById("kpi-grid");
    if (!grid) return;
    const orderSet = new Set(order);
    // Append cards in saved order
    order.forEach(id => {
      const card = document.getElementById(id);
      if (card) grid.appendChild(card);
    });
    // Append any new cards not in the saved order (e.g. newly added cards)
    grid.querySelectorAll(".draggable-card").forEach(card => {
      if (!orderSet.has(card.id)) grid.appendChild(card);
    });
  } catch {}
}

// ===========================================================================
// TAB: DETALLE OPORTUNIDADES (Etapas 0–8)
// ===========================================================================

let detalleLoaded  = false;
let allDetalleOpps = [];

async function loadDetalleTab() {
  const countEl = document.getElementById("detalle-count");
  const tbody   = document.getElementById("detalle-body");
  if (countEl) countEl.textContent = "Cargando...";
  if (tbody) tbody.innerHTML = `<tr><td colspan="13" class="text-center py-8 text-slate-500">Cargando...</td></tr>`;

  try {
    // Load all stages 0-8
    const stagesRes = await fetch(`${API_BASE}/crm/stages`);
    const stages    = stagesRes.ok ? await stagesRes.json() : [];
    const stageIds  = stages
      .filter(s => /^[0-8]/.test((s.name || "").trim()))
      .map(s => s.id);

    const params = new URLSearchParams({ tag_id: globalTagId });
    if (stageIds.length) params.set("stage_ids", stageIds.join(","));
    const res = await fetch(`${API_BASE}/crm/relevamiento?${params}`);
    if (!res.ok) throw new Error();
    const data = await res.json();
    allDetalleOpps = data.opportunities || [];
    detalleLoaded  = true;
    _populateDetalleFilters(allDetalleOpps, stages.filter(s => /^[0-8]/.test((s.name || "").trim())));
    filterDetalleOpps();
  } catch {
    if (countEl) countEl.textContent = "Error al cargar";
    if (tbody) tbody.innerHTML = `<tr><td colspan="13" class="text-center py-8 text-red-400">Error al cargar datos</td></tr>`;
  }
}

function _populateDetalleFilters(opps, stages) {
  const stageSel  = document.getElementById("detalle-stage-select");
  const sellerSel = document.getElementById("detalle-seller-select");
  if (stageSel) {
    stageSel.innerHTML = `<option value="">Todas las etapas</option>` +
      stages.map(s => `<option value="${fixStr(s.name)}">${fixStr(s.name)}</option>`).join("");
  }
  if (sellerSel) {
    const sellers = [...new Set(opps.map(o => o.seller).filter(Boolean))].sort();
    sellerSel.innerHTML = `<option value="">Todos los vendedores</option>` +
      sellers.map(s => `<option value="${s}">${fixStr(s)}</option>`).join("");
  }
}

let _detalleCrossFilter = null; // nombre exacto de opp para filtro cruzado

function navigateToDetalle(oppName) {
  _detalleCrossFilter = oppName;
  switchTab("detalle");
  // Show banner
  const banner = document.getElementById("detalle-cross-banner");
  const label  = document.getElementById("detalle-cross-label");
  if (banner) banner.classList.remove("hidden");
  if (label)  label.textContent = oppName;
  filterDetalleOpps();
}

function clearDetalleCrossFilter() {
  _detalleCrossFilter = null;
  const banner = document.getElementById("detalle-cross-banner");
  if (banner) banner.classList.add("hidden");
  const search = document.getElementById("detalle-search");
  if (search) search.value = "";
  filterDetalleOpps();
}

function filterDetalleOpps() {
  const search    = (document.getElementById("detalle-search")?.value  || "").toLowerCase().trim();
  const stageVal  = document.getElementById("detalle-stage-select")?.value  || "";
  const sellerVal = document.getElementById("detalle-seller-select")?.value || "";

  const filtered = allDetalleOpps.filter(o => {
    if (_detalleCrossFilter && o.name !== _detalleCrossFilter) return false;
    if (stageVal  && fixStr(o.stage)  !== stageVal)  return false;
    if (sellerVal && o.seller !== sellerVal) return false;
    if (search) {
      const hay = `${o.name} ${o.client} ${o.seller}`.toLowerCase();
      if (!hay.includes(search)) return false;
    }
    return true;
  });

  const countEl = document.getElementById("detalle-count");
  if (countEl) countEl.textContent = `${filtered.length} oportunidad${filtered.length !== 1 ? "es" : ""}`;
  renderTable(filtered, true, "detalle-body", "detalle-thead");
  _initDetalleColumnResize();
}

function _initDetalleColumnResize() {
  const table = document.getElementById("detalle-body")?.closest("table");
  if (!table) return;
  const ths = table.querySelectorAll("thead th");
  ths.forEach(th => {
    // Avoid duplicate resize handles
    if (th.querySelector(".col-resize-handle")) return;
    th.style.position = "relative";
    const grip = document.createElement("span");
    grip.className = "col-resize-handle";
    grip.style.cssText = "position:absolute;right:0;top:0;bottom:0;width:5px;cursor:col-resize;user-select:none;z-index:1;";
    th.appendChild(grip);

    let startX, startW;
    grip.addEventListener("mousedown", e => {
      e.preventDefault();
      startX = e.pageX;
      startW = th.offsetWidth;
      const onMove = mv => {
        th.style.width = Math.max(40, startW + mv.pageX - startX) + "px";
        th.style.minWidth = th.style.width;
      };
      const onUp = () => {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
      };
      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
    });
  });
}

// ---------------------------------------------------------------------------
// Init — register sort callbacks + kick off first load
// ---------------------------------------------------------------------------

registerTableSort("detalle-body",    filterDetalleOpps);
registerTableSort("leads-body",         filterLeads);
registerTableSort("lost-history-body",  filterLostHistory);
registerTableSort("relevamiento-body",  applyFilters);
registerTableSort("prospects-body",     filterProspects);
registerTableSort("suspended-body",     () => filterSuspendedPanel());
registerTableSort("active-opps-body",   filterActiveOpps);
registerTableSort("licencias-body",     filterLicenciasOpps);
registerTableSort("activities-body",    filterActivities);
registerTableSort("clientes-body",      filterClientes);

// ── Perfil de licenciamiento por cliente ─────────────────────────────────────

let _licProfiles     = [];
let _licProfileLoaded = false;
let _licProfileEyeFilter = null;  // client name to filter to (from 👁 in opps table)
let _licArchivedOpen = false;

async function loadLicProfiles() {
  const countEl = document.getElementById("lic-profile-count");
  const tbody   = document.getElementById("lic-profile-body");
  if (_licProfileLoaded) { filterLicProfile(); return; }
  if (countEl) countEl.textContent = "Cargando...";
  try {
    const res = await fetch(`${API_BASE}/crm/license-profiles`, {
      headers: { "Accept": "application/json" }
    });
    if (!res.ok) throw new Error();
    const data = await res.json();
    _licProfiles     = data.profiles || [];
    _licProfileLoaded = true;
    _populateLicProfileFilters(_licProfiles);
    filterLicProfile();
  } catch {
    if (countEl) countEl.textContent = "Error al cargar";
    if (tbody) tbody.innerHTML = `<tr><td colspan="9" class="text-center py-8 text-red-400">Error al cargar perfiles</td></tr>`;
  }
}

function _populateLicProfileFilters(profiles) {
  const active = profiles.filter(p => !p.archived);
  const segSel = document.getElementById("lic-profile-segmento");
  const parSel = document.getElementById("lic-profile-partner");
  const arqSel = document.getElementById("lic-profile-arquitectura");
  if (segSel) {
    const segs = [...new Set(active.map(p => p.segmento).filter(Boolean))].sort();
    segSel.innerHTML = `<option value="">Todos los segmentos</option>` +
      segs.map(s => `<option value="${s}">${fixStr(s)}</option>`).join("");
  }
  if (parSel) {
    const pars = [...new Set(active.map(p => p.partner_lic).filter(Boolean))].sort();
    parSel.innerHTML = `<option value="">Todos los partners</option>` +
      pars.map(s => `<option value="${s}">${fixStr(s)}</option>`).join("");
  }
  if (arqSel) {
    const arqs = [...new Set(active.flatMap(p => p.arquitectura || []).filter(Boolean))].sort();
    arqSel.innerHTML = `<option value="">Todas las arquitecturas</option>` +
      arqs.map(a => `<option value="${a}">${fixStr(a)}</option>`).join("");
  }
}

function filterLicProfile() {
  const search  = (document.getElementById("lic-profile-search")?.value  || "").toLowerCase().trim();
  const segVal  =  document.getElementById("lic-profile-segmento")?.value || "";
  const parVal  =  document.getElementById("lic-profile-partner")?.value  || "";
  const arqVal  =  document.getElementById("lic-profile-arquitectura")?.value || "";
  const vencVal =  document.getElementById("lic-profile-vencimiento")?.value || "";
  const today   = new Date(); today.setHours(0,0,0,0);

  const active   = _licProfiles.filter(p => !p.archived);
  const archived = _licProfiles.filter(p => p.archived);

  let filtered = active;
  if (_licProfileEyeFilter !== null)
    filtered = filtered.filter(p => p.name === _licProfileEyeFilter);
  if (search)  filtered = filtered.filter(p => fixStr(p.name).toLowerCase().includes(search));
  if (segVal)  filtered = filtered.filter(p => p.segmento === segVal);
  if (parVal)  filtered = filtered.filter(p => p.partner_lic === parVal);
  if (arqVal)  filtered = filtered.filter(p => (p.arquitectura || []).includes(arqVal));
  if (vencVal) {
    filtered = filtered.filter(p => {
      if (!p.vencimiento) return false;
      const d = new Date(p.vencimiento);
      const diff = Math.floor((d - today) / 86400000);
      if (vencVal === "vencido") return diff < 0;
      return diff >= 0 && diff <= parseInt(vencVal);
    });
  }

  const countEl = document.getElementById("lic-profile-count");
  if (countEl) countEl.textContent = `${filtered.length} cuenta${filtered.length !== 1 ? "s" : ""}`;

  _renderLicProfileTable(filtered, "lic-profile-body", "lic-profile-thead", false);
  _renderLicProfileTable(archived, "lic-archived-body", "lic-archived-thead", true);

  const arcCount = document.getElementById("lic-archived-count");
  if (arcCount) arcCount.textContent = archived.length;
}

function _fmtMonto(v) {
  if (v == null || v === 0) return "—";
  return `USD ${Number(v).toLocaleString("es-AR")}`;
}

function _fmtVencimiento(v) {
  if (!v) return "—";
  const d = new Date(v + "T00:00:00");
  const today = new Date(); today.setHours(0,0,0,0);
  const diff = Math.floor((d - today) / 86400000);
  const fmt = d.toLocaleDateString("es-AR", { day: "2-digit", month: "2-digit", year: "numeric" });
  if (diff < 0)   return `<span class="text-red-400">${fmt} (venc.)</span>`;
  if (diff <= 30) return `<span class="text-amber-400">${fmt} (${diff}d)</span>`;
  if (diff <= 60) return `<span class="text-yellow-300">${fmt} (${diff}d)</span>`;
  return `<span class="text-slate-300">${fmt}</span>`;
}

function _renderLicProfileTable(profiles, tbodyId, theadId, isArchived) {
  const tbody = document.getElementById(tbodyId);
  if (!tbody) return;

  if (isArchived) {
    writeThead(theadId,
      `<th class="text-left py-1.5 pr-3 font-medium" style="min-width:140px">Cliente</th>` +
      `<th class="text-left py-1.5 pr-3 font-medium" style="min-width:100px">Segmento</th>` +
      `<th class="text-left py-1.5 pr-3 font-medium" style="min-width:130px">Partner Licencia</th>` +
      `<th class="text-left py-1.5 pr-3 font-medium" style="min-width:160px">AE SAP</th>` +
      `<th class="text-left py-1.5 pr-3 font-medium" style="min-width:140px">Arquitectura</th>` +
      `<th class="text-right py-1.5 pr-3 font-medium" style="min-width:110px">Monto</th>` +
      `<th class="text-center py-1.5 pr-3 font-medium" style="min-width:110px">Vencimiento</th>` +
      `<th class="text-left py-1.5 pr-3 font-medium" style="min-width:120px">Tipo Contrato</th>` +
      `<th class="text-center py-1.5 font-medium" style="min-width:80px">Restaurar</th>`
    );
    if (!profiles.length) {
      tbody.innerHTML = `<tr><td colspan="9" class="text-center py-4 text-slate-600 italic">SIN RESULTADOS — Ningún cliente está actualmente sin prioridad.</td></tr>`;
      return;
    }
    tbody.innerHTML = profiles.map(p => {
      const arqChips = (p.arquitectura || []).map(a =>
        `<span class="px-1 py-0.5 rounded bg-sky-500/20 text-sky-300 mr-0.5 whitespace-nowrap">${fixStr(a)}</span>`
      ).join("") || "—";
      return `
      <tr class="hover:bg-slate-700/30 transition-colors opacity-60">
        <td class="py-1.5 pr-3 text-slate-100 font-medium max-w-xs" title="${fixStr(p.name)}">${fixStr(p.name)}</td>
        <td class="py-1.5 pr-3 text-slate-400 whitespace-nowrap">${fixStr(p.segmento) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-300 max-w-xs truncate" title="${fixStr(p.partner_lic) || ''}">${fixStr(p.partner_lic) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-400 max-w-xs truncate" title="${fixStr(p.ae_sap) || ''}">${fixStr(p.ae_sap) || "—"}</td>
        <td class="py-1.5 pr-3">${arqChips}</td>
        <td class="py-1.5 pr-3 text-right text-slate-300 whitespace-nowrap">${_fmtMonto(p.monto)}</td>
        <td class="py-1.5 pr-3 text-center whitespace-nowrap">${_fmtVencimiento(p.vencimiento)}</td>
        <td class="py-1.5 pr-3 text-slate-400 max-w-xs truncate" title="${fixStr(p.tipo_contrato) || ''}">${fixStr(p.tipo_contrato) || "—"}</td>
        <td class="py-1.5 text-center whitespace-nowrap">
          <button onclick="setLicProfileArchived(${p.id}, false)" title="Restaurar a tabla principal" class="text-indigo-400 hover:text-indigo-200 transition-colors text-sm">↺</button>
        </td>
      </tr>`;
    }).join("");
    return;
  }

  writeThead(theadId,
    `<th class="text-left py-1.5 pr-3 font-medium" style="min-width:140px">Cliente</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium" style="min-width:100px">Segmento</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium" style="min-width:130px">Partner Licencia</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium" style="min-width:160px">AE SAP</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium" style="min-width:140px">Arquitectura</th>` +
    `<th class="text-right py-1.5 pr-3 font-medium" style="min-width:110px">Monto</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium" style="min-width:110px">Vencimiento</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium" style="min-width:120px">Tipo Contrato</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium" style="min-width:80px">Opp. Lic.</th>` +
    `<th class="text-center py-1.5 font-medium" style="min-width:70px">Acción</th>`
  );

  if (!profiles.length) {
    tbody.innerHTML = `<tr><td colspan="10" class="text-center py-8 text-slate-500">Sin resultados</td></tr>`;
    return;
  }

  tbody.innerHTML = profiles.map(p => {
    const arqChips = (p.arquitectura || []).map(a =>
      `<span class="px-1 py-0.5 rounded bg-sky-500/20 text-sky-300 mr-0.5 whitespace-nowrap">${fixStr(a)}</span>`
    ).join("") || "—";
    const oppLicBadge = p.has_opp_lic
      ? `<span class="px-1.5 py-0.5 rounded text-xs bg-emerald-900/50 text-emerald-400 font-medium">Sí</span>`
      : `<span class="text-slate-600 text-xs">—</span>`;
    return `
      <tr class="hover:bg-slate-700/30 transition-colors">
        <td class="py-1.5 pr-3 text-slate-100 font-medium max-w-xs" title="${fixStr(p.name)}">${fixStr(p.name)}</td>
        <td class="py-1.5 pr-3 text-slate-400 whitespace-nowrap">${fixStr(p.segmento) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-300 max-w-xs truncate" title="${fixStr(p.partner_lic) || ''}">${fixStr(p.partner_lic) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-400 max-w-xs truncate" title="${fixStr(p.ae_sap) || ''}">${fixStr(p.ae_sap) || "—"}</td>
        <td class="py-1.5 pr-3">${arqChips}</td>
        <td class="py-1.5 pr-3 text-right text-slate-300 whitespace-nowrap">${_fmtMonto(p.monto)}</td>
        <td class="py-1.5 pr-3 text-center whitespace-nowrap">${_fmtVencimiento(p.vencimiento)}</td>
        <td class="py-1.5 pr-3 text-slate-400 max-w-xs truncate" title="${fixStr(p.tipo_contrato) || ''}">${fixStr(p.tipo_contrato) || "—"}</td>
        <td class="py-1.5 pr-3 text-center whitespace-nowrap">${oppLicBadge}</td>
        <td class="py-1.5 text-center whitespace-nowrap">
          <button onclick="setLicProfileArchived(${p.id}, true)" title="Mover a Sin prioridad" class="text-slate-400 hover:text-amber-400 transition-colors">🗄</button>
        </td>
      </tr>`;
  }).join("");
}

async function setLicProfileArchived(partnerId, archived) {
  try {
    const res = await fetch(`${API_BASE}/crm/license-profiles/archive`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ partner_id: partnerId, archived }),
    });
    if (!res.ok) throw new Error(`archive failed: ${res.status}`);
    _licProfileLoaded = false;
    loadLicProfiles();
  } catch (e) {
    console.error("Error al archivar perfil", e);
  }
}

function toggleLicArchived() {
  _licArchivedOpen = !_licArchivedOpen;
  document.getElementById("lic-archived-section")?.classList.toggle("hidden", !_licArchivedOpen);
  const chev = document.getElementById("lic-archived-chevron");
  if (chev) chev.textContent = _licArchivedOpen ? "▼" : "▶";
}

function clearLicProfileFilters() {
  ["lic-profile-search","lic-profile-segmento","lic-profile-partner","lic-profile-arquitectura","lic-profile-vencimiento"]
    .forEach(id => { const el = document.getElementById(id); if (el) el.value = ""; });
  _licProfileEyeFilter = null;
  document.getElementById("lic-profile-eye-filter-badge")?.classList.add("hidden");
  filterLicProfile();
}

function clearLicProfileEyeFilter() {
  _licProfileEyeFilter = null;
  document.getElementById("lic-profile-eye-filter-badge")?.classList.add("hidden");
  filterLicProfile();
}

function setLicProfileEyeFilter(clientName) {
  _licProfileEyeFilter = clientName || null;
  const badge = document.getElementById("lic-profile-eye-filter-badge");
  if (badge) {
    badge.classList.toggle("hidden", !clientName);
    const lbl = badge.querySelector(".lic-eye-label");
    if (lbl) lbl.textContent = clientName || "";
  }
  // Navigate to clientes tab > perfilamiento sub-tab
  switchTab("clientes");
  switchClientesSubTab("perfilamiento");
  if (!_licProfileLoaded) loadLicProfiles();
  else filterLicProfile();
}

// ── Sub-tab: Leads ────────────────────────────────────────────────────────────

let _leadsLoaded   = false;
let _leadsOffset   = 0;
const _leadsLimit  = 50;
let _leadsTotal    = 0;
let _leadsSearchTimer = null;

async function _leadsInit() {
  await _leadsLoadFacets();
  await _leadsLoad();
}

async function _leadsLoadFacets() {
  try {
    const res = await fetch(`${API_BASE}/crm/leads-table/facets`, {
      headers: { "Accept": "application/json" }
    });
    if (!res.ok) return;
    const data = await res.json();
    const stageSel    = document.getElementById("leads-filter-stage");
    const userSel     = document.getElementById("leads-filter-user");
    const campaignSel = document.getElementById("leads-filter-campaign");
    if (stageSel)    stageSel.innerHTML    = `<option value="">Todas las etapas</option>`    + data.stages.map(s    => `<option>${fixStr(s)}</option>`).join("");
    if (userSel)     userSel.innerHTML     = `<option value="">Todos los vendedores</option>` + data.users.map(u     => `<option>${fixStr(u)}</option>`).join("");
    if (campaignSel) campaignSel.innerHTML = `<option value="">Todas las campañas</option>`   + data.campaigns.map(c => `<option>${fixStr(c)}</option>`).join("");
  } catch {}
}

async function _leadsLoad() {
  const tbody   = document.getElementById("leads-tbody");
  const countEl = document.getElementById("leads-count");
  if (!tbody) return;
  tbody.innerHTML = `<tr><td colspan="10" class="py-8 text-center text-slate-500">Cargando...</td></tr>`;
  const search   = (document.getElementById("leads-search")?.value   || "").trim();
  const stage    =  document.getElementById("leads-filter-stage")?.value    || "";
  const user     =  document.getElementById("leads-filter-user")?.value     || "";
  const campaign =  document.getElementById("leads-filter-campaign")?.value || "";
  const prioChecked = [...(document.getElementById("sub-tab-leads")?.querySelectorAll(".leads-prio-chk:checked") || [])].map(c => c.value);
  const params   = new URLSearchParams({ offset: _leadsOffset, limit: _leadsLimit });
  if (search)           params.set("search",   search);
  if (stage)            params.set("stage",    stage);
  if (user)             params.set("user",     user);
  if (campaign)         params.set("campaign", campaign);
  if (prioChecked.length) params.set("priority", prioChecked.join(","));
  try {
    const res = await fetch(`${API_BASE}/crm/leads-table?${params}`, {
      headers: { "Accept": "application/json" }
    });
    if (!res.ok) throw new Error();
    const data = await res.json();
    _leadsTotal  = data.total;
    _leadsLoaded = true;
    if (countEl) countEl.textContent = `${_leadsTotal} leads`;
    _leadsRenderPagination();
    if (!data.leads.length) {
      tbody.innerHTML = `<tr><td colspan="10" class="py-8 text-center text-slate-500">Sin resultados</td></tr>`;
      return;
    }
    tbody.innerHTML = data.leads.map(l => {
      const tecChips = (l.tecnologia || []).slice(0, 3).map(t =>
        `<span class="px-1 py-0.5 rounded bg-slate-700 text-slate-300 mr-0.5 whitespace-nowrap">${fixStr(t)}</span>`
      ).join("") + (l.tecnologia?.length > 3 ? `<span class="text-slate-500">+${l.tecnologia.length - 3}</span>` : "");
      const prioColor = { "Muy alta": "bg-red-900/50 text-red-300", "Alta": "bg-amber-900/50 text-amber-300", "Media": "bg-yellow-900/50 text-yellow-300", "Normal": "bg-slate-700/30 text-slate-500" };
      const prioBadge = `<span class="px-1.5 py-0.5 rounded text-xs ${prioColor[l.priority] || "text-slate-500"} whitespace-nowrap">${l.priority || "—"}</span>`;
      const fmtDate = d => d ? d.slice(8,10) + "/" + d.slice(5,7) + "/" + d.slice(2,4) : "—";
      const actDate = l.prox_actividad ? fmtDate(l.prox_actividad) : "—";
      const actClass = l.prox_actividad && l.prox_actividad < new Date().toISOString().slice(0,10) ? "text-red-400" : "text-slate-400";
      return `<tr class="hover:bg-slate-700/30 transition-colors">
        <td class="py-1.5 pr-3 text-slate-100 font-medium max-w-xs truncate" title="${fixStr(l.name)}">${fixStr(l.name)}</td>
        <td class="py-1.5 pr-3 text-slate-300 max-w-xs truncate" title="${fixStr(l.empresa)}">${fixStr(l.empresa) || "—"}</td>
        <td class="py-1.5 pr-3 text-slate-400 max-w-xs truncate" title="${fixStr(l.contacto)}">${fixStr(l.contacto) || "—"}</td>
        <td class="py-1.5 pr-3"><span class="px-1.5 py-0.5 rounded text-xs bg-slate-700/60 text-slate-300 whitespace-nowrap">${fixStr(l.etapa) || "—"}</span></td>
        <td class="py-1.5 pr-3 text-center">${prioBadge}</td>
        <td class="py-1.5 pr-3">${tecChips || "—"}</td>
        <td class="py-1.5 text-center ${actClass} whitespace-nowrap">${actDate}</td>
      </tr>`;
    }).join("");
  } catch {
    if (tbody) tbody.innerHTML = `<tr><td colspan="10" class="py-8 text-center text-red-400">Error al cargar leads</td></tr>`;
  }
}

function _leadsRenderPagination() {
  const info = document.getElementById("leads-pagination-info");
  const prev = document.getElementById("leads-prev");
  const next = document.getElementById("leads-next");
  const from = _leadsOffset + 1;
  const to   = Math.min(_leadsOffset + _leadsLimit, _leadsTotal);
  if (info) info.textContent = `${from}–${to} de ${_leadsTotal}`;
  if (prev) prev.disabled = _leadsOffset === 0;
  if (next) next.disabled = _leadsOffset + _leadsLimit >= _leadsTotal;
}

function _leadsPrev() {
  if (_leadsOffset === 0) return;
  _leadsOffset = Math.max(0, _leadsOffset - _leadsLimit);
  _leadsLoad();
}

function _leadsNext() {
  if (_leadsOffset + _leadsLimit >= _leadsTotal) return;
  _leadsOffset += _leadsLimit;
  _leadsLoad();
}

function _leadsFilter() {
  _leadsOffset = 0;
  _leadsLoad();
}

function _leadsSearch() {
  clearTimeout(_leadsSearchTimer);
  _leadsSearchTimer = setTimeout(() => { _leadsOffset = 0; _leadsLoad(); }, 350);
}

function _leadsClearFilters() {
  ["leads-search","leads-filter-stage","leads-filter-user","leads-filter-campaign"]
    .forEach(id => { const el = document.getElementById(id); if (el) el.value = ""; });
  document.getElementById("sub-tab-leads")?.querySelectorAll(".leads-prio-chk").forEach(c => c.checked = false);
  _leadsOffset = 0;
  _leadsLoad();
}

// ── Tab: Análisis ─────────────────────────────────────────────────────────────

let _analisisBlockState     = { "analisis-b1": false, "analisis-b2": false, "analisis-b3": false, "analisis-b4": false };
let _ptCreatedExpandedMonth = null;
let _ptCreatedExpandedQ     = null;
let _ptProspExpandedQ       = null;
let _ptProspExpandedMonth   = null;
let _ptActiveDrill          = null;   // "created" | "prospectos" | null
let _ptView                 = "servicios"; // "servicios" | "licencias"
let _ptTipo                 = "all";      // "all" | "bi" | "nn"
let _analisisLoaded         = false;
let allProspectosByMonth    = [];
let _prospectosByMonthLoaded = false;
let _ptPieCreated           = null; // Chart.js instance
let _ptPieProsp             = null; // Chart.js instance

// ISO week helpers (Mon–Sun, always 7 days)
function _isoWeekMonday(dateStr) {
  const d = new Date(dateStr + "T00:00:00");
  const dow = d.getDay(); // 0=Dom
  const diff = dow === 0 ? -6 : 1 - dow;
  d.setDate(d.getDate() + diff);
  return d.toISOString().slice(0, 10);
}
function _isoWeekLabel(mondayStr) {
  const mon = new Date(mondayStr + "T00:00:00");
  const sun = new Date(mon); sun.setDate(sun.getDate() + 6);
  const f = d => `${String(d.getDate()).padStart(2,"0")}/${String(d.getMonth()+1).padStart(2,"0")}`;
  return `${f(mon)} – ${f(sun)}`;
}

// Apply both view filters (licencias/servicios + tipo oportunidad)
function _ptApplyView(data) {
  return (data || []).map(m => {
    const opps = (m.opportunities || []).filter(o => {
      // Licencias/Servicios filter
      const licOk = _ptView === "licencias" ? o.licencias === true : !o.licencias;
      if (!licOk) return false;
      // Tipo de Oportunidad filter
      if (_ptTipo === "bi") return (o.tipo_opp || "").toLowerCase().includes("base");
      if (_ptTipo === "nn") return (o.tipo_opp || "").toLowerCase().includes("new") ||
                                   (o.tipo_opp || "").toLowerCase().includes("nuevo");
      return true;
    });
    return { ...m, count: opps.length, opportunities: opps };
  }).filter(m => m.count > 0);
}

function _ptSetView(view) {
  _ptView = view;
  const active   = "px-3 py-1.5 rounded-md text-xs font-medium transition-colors dw-btn-primary";
  const inactive = "px-3 py-1.5 rounded-md text-xs font-medium transition-colors bg-transparent text-slate-400 hover:text-slate-200";
  document.getElementById("pt-view-btn-servicios")?.setAttribute("class", view === "servicios" ? active : inactive);
  document.getElementById("pt-view-btn-licencias")?.setAttribute("class", view === "licencias" ? active : inactive);
  _ptRefreshAll();
  // Re-apply after all renders in case something overwrote the cards
  setTimeout(() => { _ptUpdateProspCard(); _refreshActiveCard(); }, 0);
}

function _ptSetTipo(tipo) {
  _ptTipo = tipo;
  const active   = "px-3 py-1.5 rounded-md text-xs font-medium transition-colors dw-btn-primary";
  const inactive = "px-3 py-1.5 rounded-md text-xs font-medium transition-colors bg-transparent text-slate-400 hover:text-slate-200";
  document.getElementById("pt-tipo-btn-all")?.setAttribute("class", tipo === "all" ? active : inactive);
  document.getElementById("pt-tipo-btn-bi")?.setAttribute("class",  tipo === "bi"  ? active : inactive);
  document.getElementById("pt-tipo-btn-nn")?.setAttribute("class",  tipo === "nn"  ? active : inactive);
  _ptRefreshAll();
  setTimeout(() => { _ptUpdateProspCard(); _refreshActiveCard(); }, 0);
}

function _ptRefreshAll() {
  _ptRenderWeeklyKpis();
  _ptUpdateCreatedChartLabel();
  _ptUpdateProspCard();
  _refreshActiveCard();
  if (_ptActiveDrill === "created")     renderPtCreatedTable();
  if (_ptActiveDrill === "prospectos")  renderPtProspTable();
  _ptConvRefreshUI();
}

function _ptUpdateProspCard() {
  if (!allProspectosByMonth || !allProspectosByMonth.length) return;
  const isLic = _ptView === "licencias";
  const fmt = n => n.toLocaleString("es-AR");
  const fmtM = v => isLic ? `$${fmt(Math.round(v))}` : fmt(v);
  const filtered = _ptApplyView(allProspectosByMonth);
  const opps = filtered.flatMap(m => m.opportunities || []);
  const total = opps.length;
  const metric = opps.reduce((s, o) => s + (isLic ? (o.ingreso || 0) : (o.horas || 0)), 0);
  const r = v => Math.round(v * 10) / 10;
  setEl("kpi-prospects", fmt(total));
  setEl("kpi-prospects-hours", total ? `${fmtM(r(metric))} ${isLic ? "" : "hs"}`.trim() : "");
  if (_ptTipo !== "all") {
    const sp1 = document.getElementById("kpi-prospects-split");
    const sp2 = document.getElementById("kpi-prospects-hours-split");
    if (sp1) sp1.innerHTML = "";
    if (sp2) sp2.innerHTML = "";
  }

  // Aviso de prospectos sin tipo cargado (solo en filtro "Todos")
  const sinTipoEl = document.getElementById("kpi-prospects-sin-tipo");
  if (sinTipoEl) {
    if (_ptTipo === "all") {
      const allOpps = _ptApplyView(allProspectosByMonth).flatMap(m => m.opportunities || []);
      const sinTipo = allOpps.filter(o => !o.tipo_opp || o.tipo_opp === "Sin definir").length;
      if (sinTipo > 0) {
        sinTipoEl.className = "mt-2";
        sinTipoEl.innerHTML = `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs bg-amber-900/40 text-amber-400 border border-amber-700/40">⚠ ${sinTipo} sin tipo cargado</span>`;
      } else {
        sinTipoEl.className = "hidden";
        sinTipoEl.innerHTML = "";
      }
    } else {
      sinTipoEl.className = "hidden";
      sinTipoEl.innerHTML = "";
    }
  }
}

function _ptUpdateCreatedChartLabel() {
  const lbl = document.getElementById("pt-chart-created-label");
  if (lbl) lbl.textContent = _ptTipo === "bi" ? "por vendedor" : "por origen";
}

function _ptOpenCreatedChartFs() {
  const label = _ptTipo === "bi" ? "por vendedor" : "por origen";
  fsOpenChart(`Oportunidades creadas — ${label}`, "pt-pie-created", allOppByMonth, _ptChartMetricCreated, _ptChartPeriodCreated);
}

// Number formatter: dots for thousands (Argentine locale)
function fmtNum(n) {
  if (n == null || n === "") return "—";
  return Number(n).toLocaleString("es-AR");
}

// Horizontal bar chart helper — por origen, semana anterior, un solo dataset (opps o metric)
function _ptRenderCampaignBar(canvasId, data, chartRef, chartMetric, period) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return chartRef;

  const toMonday = d => { const c = new Date(d); c.setDate(c.getDate() - ((c.getDay() + 6) % 7)); c.setHours(0,0,0,0); return c; };
  const thisMonday = toMonday(new Date());
  const lastMonday = new Date(thisMonday); lastMonday.setDate(lastMonday.getDate() - 7);

  // Determinar rango según período (solo aplica a "created"; prosp siempre usa lastweek)
  const now  = new Date(); now.setHours(0,0,0,0);
  const year = now.getFullYear();
  const curQ = _ptCurrentQ();
  const qStartMm = { 1:"01", 2:"04", 3:"07", 4:"10" }[curQ];
  const qEndMm   = { 1:"04", 2:"07", 3:"10", 4:"01" }[curQ];
  const qStart = new Date(`${year}-${qStartMm}-01T00:00:00`);
  const qEnd   = curQ < 4 ? new Date(`${year}-${qEndMm}-01T00:00:00`) : new Date(`${year+1}-01-01T00:00:00`);
  const yrStart = new Date(`${year}-01-01T00:00:00`);
  const yrEnd   = new Date(`${year+1}-01-01T00:00:00`);

  const allOpps = _ptApplyView(data).flatMap(m => m.opportunities || []);
  const opps = allOpps.filter(o => {
    if (!o.entry_date) return false;
    const d = new Date(o.entry_date + "T00:00:00");
    if (period === "q")    return d >= qStart && d < qEnd;
    if (period === "year") return d >= yrStart && d < yrEnd;
    // default: lastweek
    return d >= lastMonday && d < thisMonday;
  });

  const groupByVendedor = _ptTipo === "bi";
  const map = {};
  opps.forEach(o => {
    const key = groupByVendedor ? (o.seller || "Sin vendedor") : (o.origen || "Sin origen");
    if (!map[key]) map[key] = { opps: 0, horas: 0, ingreso: 0 };
    map[key].opps++;
    map[key].horas   += (o.horas   || 0);
    map[key].ingreso += (o.ingreso || 0);
  });

  const showMetric = chartMetric === "metric";
  const isLic      = _ptView === "licencias";
  const labels     = Object.keys(map).sort((a,b) => map[b].opps - map[a].opps);
  const vals        = showMetric
    ? labels.map(l => isLic ? Math.round(map[l].ingreso) : Math.round(map[l].horas * 10) / 10)
    : labels.map(l => map[l].opps);
  const barColor   = showMetric ? "rgba(129,140,248,0.75)" : "rgba(34,211,238,0.75)";
  const metricLabel = isLic ? "Ingreso" : "Horas";
  const label       = showMetric ? metricLabel : "Opps.";

  if (chartRef) { try { chartRef.destroy(); } catch(e){} }

  if (!labels.length) {
    // Show placeholder text — don't destroy canvas
    canvas.style.display = "none";
    let msg = canvas.parentElement.querySelector(".pt-chart-empty");
    if (!msg) {
      msg = document.createElement("p");
      msg.className = "pt-chart-empty text-xs text-slate-400 py-4 text-center";
      canvas.parentElement.appendChild(msg);
    }
    msg.textContent = "Sin datos";
    return null;
  }
  // Remove placeholder if any
  canvas.style.display = "";
  canvas.parentElement.querySelector(".pt-chart-empty")?.remove();

  // Guardar opps por label para el drill
  const oppsByLabel = {};
  labels.forEach(l => {
    oppsByLabel[l] = opps.filter(o => {
      const key = groupByVendedor ? (o.seller || "Sin vendedor") : (o.origen || "Sin origen");
      return key === l;
    });
  });

  const chartInst = new Chart(canvas, {
    type: "bar",
    data: {
      labels,
      datasets: [{
        label,
        data: vals,
        backgroundColor: barColor,
        borderRadius: 3,
      }],
    },
    options: {
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      cursor: "pointer",
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: ctx => ` ${label}: ${isLic && showMetric ? "$" : ""}${fmtNum(ctx.parsed.x)}`
          }
        }
      },
      scales: {
        x: { ticks: { color: "#94a3b8", font: { size: 9 } }, grid: { color: "rgba(148,163,184,0.12)" } },
        y: { ticks: { color: "#475569", font: { size: 9 }, maxRotation: 0 }, grid: { display: false } },
      },
      onClick(evt, elements) {
        if (!elements.length) return;
        const idx    = elements[0].index;
        const lbl    = labels[idx];
        const subset = oppsByLabel[lbl] || [];
        _ptShowChartDrill(lbl, subset);
      },
    },
  });
  canvas.style.cursor = "pointer";
  return chartInst;
}

function _ptShowChartDrill(groupLabel, opps) {
  const isLic   = _ptView === "licencias";
  const lastCol = isLic ? "Ingreso" : "Hs";
  const rows = opps.map(o => {
    const dd  = o.date_deadline ? o.date_deadline.slice(0,7).split("-").reverse().join("/") : "—";
    const val = isLic ? (o.ingreso ? fmtNum(Math.round(o.ingreso)) : "—") : (o.horas || "—");
    return `<tr class="hover:bg-slate-700/20">
      <td class="py-1.5 pr-3 text-slate-100 text-xs">${fixStr(o.name || "")}</td>
      <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.client || o.partner || "")}</td>
      <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.seller || "")}</td>
      <td class="py-1.5 pr-3 text-slate-400 text-xs">${fixStr(o.stage || "")}</td>
      <td class="py-1.5 pr-3 text-center text-slate-400 text-xs">${dd}</td>
      <td class="py-1.5 text-center text-slate-300 text-xs">${val}</td>
    </tr>`;
  }).join("");

  // Mostrar tabla dentro del panel fullscreen, con botón ← Volver que recrea el gráfico
  const body    = document.getElementById("fs-body");
  const titleEl = document.getElementById("fs-title");
  if (!body) return;

  const prevTitle = titleEl ? titleEl.textContent : "";
  // Guardar params del gráfico para recrearlo al volver
  const chartParams = window._fsChartParams || null;

  if (titleEl) titleEl.textContent = `Oportunidades — ${groupLabel} (${opps.length})`;
  body.innerHTML = `
    <div class="mb-4">
      <button id="fs-drill-back" class="flex items-center gap-2 text-sm text-slate-400 hover:text-slate-200 transition-colors">
        ← Volver al gráfico
      </button>
    </div>
    <div class="overflow-x-auto">
      <table class="w-full text-xs">
        <thead>
          <tr class="text-slate-400 text-xs uppercase tracking-wider border-b border-slate-700">
            <th class="text-left py-2 pr-3 font-medium">Oportunidad</th>
            <th class="text-left py-2 pr-3 font-medium">Cliente</th>
            <th class="text-left py-2 pr-3 font-medium">Vendedor</th>
            <th class="text-left py-2 pr-3 font-medium">Etapa</th>
            <th class="text-center py-2 pr-3 font-medium">F. Cierre</th>
            <th class="text-center py-2 font-medium">${lastCol}</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-700/50">${rows || '<tr><td colspan="6" class="text-center py-6 text-slate-500">Sin oportunidades</td></tr>'}</tbody>
      </table>
    </div>`;

  document.getElementById("fs-drill-back")?.addEventListener("click", () => {
    if (titleEl) titleEl.textContent = prevTitle;
    if (chartParams && chartParams._origenFs) {
      // Volver al gráfico de origen
      fsOpen(chartParams._origenTitle || prevTitle, (bodyEl) => {
        bodyEl.innerHTML = `<div class="relative w-full" style="height:calc(100vh - 100px)"><canvas id="b3-origen-chart-fs"></canvas></div>`;
        _b3RenderOrigenChart("b3-origen-chart-fs");
      });
    } else if (chartParams) {
      fsOpenChart(prevTitle, null, chartParams.data, chartParams.metric, chartParams.period);
    }
  });
}

function _toggleAnalisisBlock(id) {
  _analisisBlockState[id] = !_analisisBlockState[id];
  const block = document.getElementById(id);
  const chev  = document.getElementById(`${id}-chevron`);
  if (block) block.classList.toggle("hidden", !_analisisBlockState[id]);
  if (chev)  chev.textContent = _analisisBlockState[id] ? "▼" : "▶";
  if (id === "analisis-b1" && _analisisBlockState[id]) loadAnalisisTab();
  if (id === "analisis-b2" && _analisisBlockState[id]) _b2PopulateCards();
  if (id === "analisis-b4" && _analisisBlockState[id]) _b4PopulateCards();
}

async function loadAnalisisTab() {
  _analisisLoaded = true;
  _gdRenderCalendar();
  _ptRenderWeeklyKpis();
  if (!_prospectosByMonthLoaded) {
    try {
      const res = await fetch(`${API_BASE}/crm/prospectos-by-month`, {
        headers: { "Accept": "application/json" }
      });
      if (res.ok) {
        allProspectosByMonth     = await res.json();
        _prospectosByMonthLoaded = true;
        _ptRenderWeeklyKpis();
        if (_ptActiveDrill === "prospectos") renderPtProspTable();
      }
    } catch { /* silently fail */ }
  }
}

// Per-card chart metric toggle: "opps" | "metric"
let _ptChartMetricCreated  = "opps";
let _ptChartMetricProsp    = "opps";
let _ptChartPeriodCreated  = "lastweek"; // "lastweek" | "q" | "year"
let _ptChartCreatedExpanded = false;

// ── Fullscreen modal ──────────────────────────────────────────────────────────
let _fsChartRef = null;

function fsOpen(title, renderFn) {
  const overlay = document.getElementById("fs-overlay");
  const body    = document.getElementById("fs-body");
  const titleEl = document.getElementById("fs-title");
  if (!overlay || !body) return;
  if (titleEl) titleEl.textContent = title;
  body.innerHTML = "";
  overlay.classList.remove("hidden");
  document.body.style.overflow = "hidden";
  renderFn(body);
}

function fsClose() {
  const overlay = document.getElementById("fs-overlay");
  if (overlay) overlay.classList.add("hidden");
  document.body.style.overflow = "";
  if (_fsChartRef) { try { _fsChartRef.destroy(); } catch(e){} _fsChartRef = null; }
}

function fsOpenChart(title, _unusedCanvasId, data, metric, period) {
  window._fsChartParams = { data, metric, period };
  fsOpen(title, body => {
    body.innerHTML = `<div class="relative w-full" style="height:calc(100vh - 100px)"><canvas id="fs-canvas"></canvas></div>`;
    _fsChartRef = _ptRenderCampaignBar("fs-canvas", data || [], null, metric, period);
  });
}

// ── Keyboard ESC to close fullscreen ─────────────────────────────────────────
document.addEventListener("keydown", e => { if (e.key === "Escape") fsClose(); });

function _ptSetChartPeriod(card, period) {
  if (card === "created") _ptChartPeriodCreated = period;
  const btnA = `px-2 py-0.5 rounded text-xs font-medium dw-btn-primary`;
  const btnI = `px-2 py-0.5 rounded text-xs font-medium bg-transparent text-slate-400 hover:text-slate-200`;
  ["lastweek","q","year"].forEach(p => {
    const b = document.getElementById(`pt-chart-created-period-${p}`);
    if (b) b.setAttribute("class", p === period ? btnA : btnI);
  });
  _ptPieCreated = _ptRenderCampaignBar("pt-pie-created", allOppByMonth || [], _ptPieCreated, _ptChartMetricCreated, _ptChartPeriodCreated);
}

function _ptSetChartMetric(card, val) {
  if (card === "created") _ptChartMetricCreated = val;
  else                    _ptChartMetricProsp   = val;
  const btnA = `px-2 py-0.5 rounded text-xs font-medium dw-btn-primary`;
  const btnI = `px-2 py-0.5 rounded text-xs font-medium bg-transparent text-slate-400 hover:text-slate-200`;
  const metricLabel = _ptView === "licencias" ? "Ingreso" : "Horas";
  if (card === "created") {
    const bOA = document.getElementById("pt-chart-created-btn-opps");
    const bMA = document.getElementById("pt-chart-created-btn-metric");
    if (bOA) bOA.setAttribute("class", val === "opps"   ? btnA : btnI);
    if (bMA) { bMA.setAttribute("class", val === "metric" ? btnA : btnI); bMA.textContent = metricLabel; }
    _ptPieCreated = _ptRenderCampaignBar("pt-pie-created", allOppByMonth || [], _ptPieCreated, _ptChartMetricCreated, _ptChartPeriodCreated);
  } else {
    const bOP = document.getElementById("pt-chart-prosp-btn-opps");
    const bMP = document.getElementById("pt-chart-prosp-btn-metric");
    if (bOP) bOP.setAttribute("class", val === "opps"   ? btnA : btnI);
    if (bMP) { bMP.setAttribute("class", val === "metric" ? btnA : btnI); bMP.textContent = metricLabel; }
    _ptPieProsp = _ptRenderCampaignBar("pt-pie-prosp", allProspectosByMonth || [], _ptPieProsp, _ptChartMetricProsp);
  }
}

function _ptComputeKpis(data) {
  const toMonday = d => { const c = new Date(d); c.setDate(c.getDate() - ((c.getDay() + 6) % 7)); c.setHours(0,0,0,0); return c; };
  const today      = new Date();
  const thisMonday = toMonday(today);
  const lastMonday = new Date(thisMonday); lastMonday.setDate(lastMonday.getDate() - 7);
  const year = today.getFullYear();
  const curQ = _ptCurrentQ();
  const qStartMm = { 1:"01", 2:"04", 3:"07", 4:"10" }[curQ];
  const qEndMm   = { 1:"04", 2:"07", 3:"10", 4:"01" }[curQ];
  const qStart = new Date(`${year}-${qStartMm}-01T00:00:00`);
  const qEnd   = curQ < 4 ? new Date(`${year}-${qEndMm}-01T00:00:00`) : new Date(`${year+1}-01-01T00:00:00`);

  let cntThis=0, mThis=0, cntLast=0, mLast=0, cntQ=0, mQ=0;
  _ptApplyView(data).forEach(m =>
    (m.opportunities || []).forEach(o => {
      const val = _ptView === "licencias" ? (o.ingreso || 0) : (o.horas || 0);
      const d   = new Date(o.entry_date + "T00:00:00");
      if (d >= thisMonday)     { cntThis++; mThis += val; }
      else if (d >= lastMonday){ cntLast++; mLast += val; }
      if (d >= qStart && d < qEnd) { cntQ++; mQ += val; }
    })
  );
  const r = v => Math.round(v * 10) / 10;
  return { cntThis, mThis:r(mThis), cntLast, mLast:r(mLast), cntQ, mQ:r(mQ) };
}

function _ptRenderWeeklyKpis() {
  const isLic   = _ptView === "licencias";
  const metaLbl = isLic ? "ing." : "hs";
  const fmtM    = v => isLic ? `$${fmtNum(Math.round(v))}` : fmtNum(v);
  const metricLabel = isLic ? "Ingreso" : "Horas";

  // Update all metric labels
  ["pt-created-kpi-label","pt-created-kpi-label2","pt-created-kpi-label3","pt-created-kpi-label4",
   "pt-prosp-kpi-label",  "pt-prosp-kpi-label2",  "pt-prosp-kpi-label3",  "pt-prosp-kpi-label4"]
    .forEach(id => { const el = document.getElementById(id); if (el) el.textContent = metaLbl; });
  // Update chart metric button labels
  const _bC = document.getElementById("pt-chart-created-btn-metric");
  const _bP = document.getElementById("pt-chart-prosp-btn-metric");
  if (_bC) _bC.textContent = metricLabel;
  if (_bP) _bP.textContent = metricLabel;

  // Created KPIs
  const c = _ptComputeKpis(allOppByMonth || []);
  setEl("pt-kpi-created-this-count", fmtNum(c.cntThis));
  setEl("pt-kpi-created-this-hs",    fmtM(c.mThis));
  setEl("pt-kpi-created-last-count", fmtNum(c.cntLast));
  setEl("pt-kpi-created-last-hs",    fmtM(c.mLast));

  // Prospectos KPIs
  const p = _ptComputeKpis(allProspectosByMonth || []);
  setEl("pt-kpi-prosp-last-count", fmtNum(p.cntLast));
  setEl("pt-kpi-prosp-last-hs",    fmtM(p.mLast));
  setEl("pt-kpi-prosp-q-count",    fmtNum(p.cntQ));
  setEl("pt-kpi-prosp-q-hs",       fmtM(p.mQ));
  const qLblEl = document.getElementById("pt-prosp-q-label");
  if (qLblEl) qLblEl.textContent = `Q${_ptCurrentQ()} ${new Date().getFullYear()}`;

  // Summary text (collapsed)
  const sumEl = document.getElementById("analisis-b1-summary");
  if (sumEl) sumEl.textContent =
    `Sem. ant.: ${fmtNum(c.cntLast)} opps / ${fmtM(c.mLast)} ${metaLbl} · ${fmtNum(p.cntLast)} prosp / ${fmtM(p.mLast)} ${metaLbl}`;

  // Campaign bar charts
  _ptUpdateCreatedChartLabel();
  _ptPieCreated = _ptRenderCampaignBar("pt-pie-created", allOppByMonth || [],       _ptPieCreated, _ptChartMetricCreated, _ptChartPeriodCreated);
  _ptPieProsp   = _ptRenderCampaignBar("pt-pie-prosp",   allProspectosByMonth || [], _ptPieProsp,   _ptChartMetricProsp);

  _ptRenderQComparativo();
}

function _ptCurrentQ() {
  const m = new Date().getMonth() + 1; // 1–12
  return m <= 3 ? 1 : m <= 6 ? 2 : m <= 9 ? 3 : 4;
}

function _ptRenderQComparativo() {
  const year  = new Date().getFullYear();
  const curQ  = _ptCurrentQ();
  const data  = _objLoad();
  const isLic = _ptView === "licencias";

  // Fechas límite del Q actual (por entry_date real, no por bucket ISO)
  const qStartMonth = { 1:"01", 2:"04", 3:"07", 4:"10" };
  const qEndMonth   = { 1:"04", 2:"07", 3:"10", 4:"01" };
  const qStartStr = `${year}-${qStartMonth[curQ]}-01`;
  const qEndStr   = curQ < 4 ? `${year}-${qEndMonth[curQ]}-01` : `${year+1}-01-01`;

  // Contar opps y sumar horas usando el bucket de mes (igual que el drill).
  // El backend usa la regla del jueves ISO para asignar el bucket.
  const allData = allOppByMonth || [];
  let oppsCurQ = 0, hsCurQ = 0;
  allData.forEach(monthData => {
    const [y] = (monthData.month || "").split("-").map(Number);
    if (y !== year) return;
    const mm = (monthData.month || "").slice(5, 7);
    const qOfBucket = mm <= "03" ? 1 : mm <= "06" ? 2 : mm <= "09" ? 3 : 4;
    if (qOfBucket !== curQ) return;
    (monthData.opportunities || []).forEach(o => {
      if (isLic ? !o.licencias : o.licencias) return;
      if (_ptTipo === "nn" && !((o.tipo_opp||"").toLowerCase().includes("new")||(o.tipo_opp||"").toLowerCase().includes("nuevo"))) return;
      if (_ptTipo === "bi" && !(o.tipo_opp||"").toLowerCase().includes("base")) return;
      const metric = isLic ? (o.ingreso || 0) : (o.horas || 0);
      oppsCurQ++;
      hsCurQ += metric;
    });
  });

  // Objetivo calculado según vista y tipo
  function _calcObjOppsQ(q) {
    const nextQ    = q < 4 ? q + 1 : 1;
    const nextYear = q < 4 ? year  : year + 1;
    if (isLic) {
      const avg  = _objEffectiveAvgLic();
      const conv = _objEffectiveConvLic();
      const odooY = (_licCierresOdooData.lic || {})[String(nextYear)] || {};
      const importe = odooY[`Q${nextQ}`] ?? null;
      if (importe == null || !avg || !conv) return null;
      return Math.ceil(importe / avg / (conv / 100));
    } else if (_ptTipo === "bi") {
      const avgBi  = _objEffectiveAvgHsBi();
      const convBi = _objEffectiveConvBi();
      let odooYBi = (_licCierresOdooData.bi || {})[String(nextYear)] || {};
      let hs = odooYBi[`Q${nextQ}`] ?? null;
      // Fallback: si no hay datos para el año siguiente, usar el Q actual del año en curso
      if (hs == null && nextYear !== year) {
        const curYearBi = (_licCierresOdooData.bi || {})[String(year)] || {};
        hs = curYearBi[`Q${q}`] ?? null;
      }
      if (hs == null || !avgBi || !convBi) return null;
      return Math.ceil(hs / avgBi / (convBi / 100));
    } else {
      // New Names (nn o all servicios)
      const avgHs  = _objEffectiveAvgHs();
      const convNn = _objEffectiveConvNn();
      const odooYNn = (_licCierresOdooData.nn || {})[String(nextYear)] || {};
      const hs = odooYNn[`Q${nextQ}`] ?? null;
      if (hs == null || !avgHs || !convNn) return null;
      return Math.ceil(hs / avgHs / (convNn / 100));
    }
  }

  const objCurQ = _calcObjOppsQ(curQ);

  // Objetivo de métrica a generar en Q = opps_objetivo × promedio_(hs o importe)
  function _objHsQ(q) {
    const oppsObj = _calcObjOppsQ(q);
    if (oppsObj == null) return null;
    if (isLic) {
      const avg = _objEffectiveAvgLic();
      return avg ? Math.round(oppsObj * avg) : null;
    } else if (_ptTipo === "bi") {
      const avg = _objEffectiveAvgHsBi();
      return avg ? Math.round(oppsObj * avg) : null;
    } else {
      const avg = _objEffectiveAvgHs();
      return avg ? Math.round(oppsObj * avg) : null;
    }
  }
  const objHsCurQ = _objHsQ(curQ);

  function badge(actual, objetivo, unit) {
    const u = unit || "opps";
    if (objetivo == null) return `<span class="text-slate-600 text-xs">${fmtNum(actual)} ${u} / sin objetivo</span>`;
    const pct    = actual / objetivo;
    const pctPct = Math.round(pct * 100);
    const color  = pct >= 1 ? "text-emerald-400" : pct >= 0.8 ? "text-yellow-400" : "text-red-400";
    const sign   = pct >= 1 ? " ✓" : "";
    return `<span class="${color} font-semibold text-xs">${fmtNum(actual)} / ${fmtNum(objetivo)} ${u} · ${pctPct}%${sign}</span>`;
  }

  // Ritmo lineal: proyección al cierre del Q asumiendo tasa constante
  const qStarts = { 1: [year,1,1], 2: [year,4,1], 3: [year,7,1], 4: [year,10,1] };
  const qEnds   = { 1: [year,4,1], 2: [year,7,1], 3: [year,10,1], 4: [year+1,1,1] };
  const qStart  = new Date(...qStarts[curQ]);
  const qEnd    = new Date(...qEnds[curQ]);
  const today   = new Date(); today.setHours(0,0,0,0);
  const totalDays   = (qEnd - qStart) / 86400000;
  const elapsedDays = Math.max(1, Math.min((today - qStart) / 86400000, totalDays));
  const pctElapsed  = elapsedDays / totalDays;

  let paceBadgeHtml = `<span class="text-slate-500 text-xs">sin objetivo</span>`;
  if (objCurQ != null && objCurQ > 0) {
    const projected   = oppsCurQ / pctElapsed;
    const pacePct     = Math.round(projected / objCurQ * 100);
    const daysLeft    = Math.round(totalDays - elapsedDays);
    const color       = pacePct >= 100 ? "text-emerald-400" : pacePct >= 75 ? "text-yellow-400" : "text-red-400";
    const sign        = pacePct >= 100 ? " ✓" : "";
    paceBadgeHtml = `<span class="${color} font-semibold text-xs">proy. ${fmtNum(Math.round(projected))} opps · ${pacePct}%${sign}</span><span class="text-slate-600 text-xs ml-1">(${daysLeft}d restantes)</span>`;
  }

  const labelEl    = document.getElementById("pt-obj-q-label");
  const qBadge     = document.getElementById("pt-obj-q-badge");
  const qHsBadge   = document.getElementById("pt-obj-q-hs-badge");
  const qPaceBadge = document.getElementById("pt-obj-q-pace-badge");

  if (labelEl)    labelEl.textContent   = `Q${curQ} ${year}`;
  if (qBadge)     qBadge.innerHTML     = badge(oppsCurQ, objCurQ, "opps");
  if (qPaceBadge) qPaceBadge.innerHTML = paceBadgeHtml;

  const metricLabel = isLic ? "Importe" : "Horas";
  const fmtMetric   = v => isLic ? `$${fmtNum(Math.round(v))}` : `${fmtNum(Math.round(v))} hs`;
  const el_qLbl  = document.getElementById("pt-obj-q-hs-label");
  if (el_qLbl)  el_qLbl.textContent  = metricLabel;

  function badgeMetric(actual, objetivo) {
    if (objetivo == null) return `<span class="text-slate-600 text-xs">${fmtMetric(actual)} / sin objetivo</span>`;
    const pct    = actual / objetivo;
    const pctPct = Math.round(pct * 100);
    const color  = pct >= 1 ? "text-emerald-400" : pct >= 0.8 ? "text-yellow-400" : "text-red-400";
    const sign   = pct >= 1 ? " ✓" : "";
    return `<span class="${color} font-semibold text-xs">${fmtMetric(actual)} / ${fmtMetric(objetivo)} · ${pctPct}%${sign}</span>`;
  }

  if (qHsBadge) qHsBadge.innerHTML = badgeMetric(hsCurQ, objHsCurQ);
}

function _ptToggleDrill(kind) {
  if (_ptActiveDrill === kind) {
    _ptActiveDrill = null;
    _ptCreatedExpandedQ     = null;
    _ptCreatedExpandedMonth = null;
    _ptProspExpandedQ       = null;
    _ptProspExpandedMonth   = null;
    document.getElementById("pt-drill-created")?.classList.add("hidden");
    document.getElementById("pt-drill-prospectos")?.classList.add("hidden");
    document.getElementById("pt-drill-conversion")?.classList.add("hidden");
    return;
  }
  _ptActiveDrill = kind;
  document.getElementById("pt-drill-created")?.classList.toggle("hidden",    kind !== "created");
  document.getElementById("pt-drill-prospectos")?.classList.toggle("hidden", kind !== "prospectos");
  document.getElementById("pt-drill-conversion")?.classList.toggle("hidden", kind !== "conversion");
  if (kind === "created")     _ptInitCreatedDrill();
  else if (kind === "prospectos") _ptInitProspDrill();
  else if (kind === "conversion") _ptLoadConversion();
}

// ── Agrupación por origen (gráfico de torta) ────────────────────────────────
let _ptOrigenChart      = null;
let _ptOrigenMetric     = "count"; // "count" | "horas"
let _ptOrigenSourceKind = null;    // "created" | "prospectos" | "active"

function _ptOrigenIsBI(kind) {
  if (kind === "active" || kind === "b2prospects") return _b2Tipo === "bi";
  return _ptTipo === "bi";
}

function _ptOrigenLabel(kind) {
  return _ptOrigenIsBI(kind) ? "Client Partner" : "Origen";
}

function _ptOpenOrigenChart(kind) {
  _ptOrigenSourceKind = kind;
  _ptOrigenMetric     = "count";
  const modal = document.getElementById("origen-chart-modal");
  if (!modal) return;
  modal.classList.remove("hidden");
  const isBI  = _ptOrigenIsBI(kind);
  const lbl   = isBI ? "client partner" : "origen";
  const names = { created: `Oportunidades creadas — por ${lbl}`, prospectos: `Prospectos — por ${lbl}`,
                  active: `Oportunidades activas — por ${lbl}`, b2prospects: `Prospectos pipeline — por ${lbl}` };
  const titleEl = document.getElementById("origen-chart-title");
  if (titleEl) titleEl.textContent = names[kind] || `Por ${lbl}`;
  // Rename Hs button label — keep it simple
  _ptSetOrigenMetric("count");
}

function _ptCloseOrigenChart() {
  document.getElementById("origen-chart-modal")?.classList.add("hidden");
  if (_ptOrigenChart) { _ptOrigenChart.destroy(); _ptOrigenChart = null; }
}

function _ptSetOrigenMetric(metric) {
  _ptOrigenMetric = metric;
  const activeClass   = "px-3 py-1 rounded text-xs font-medium dw-btn-primary";
  const inactiveClass = "px-3 py-1 rounded text-xs font-medium bg-transparent text-slate-400 hover:text-slate-200";
  document.getElementById("origen-chart-btn-count").className = metric === "count" ? activeClass : inactiveClass;
  document.getElementById("origen-chart-btn-horas").className = metric === "horas" ? activeClass : inactiveClass;
  _ptRenderOrigenChart();
}

function _ptGetOrigenOpps() {
  const kind = _ptOrigenSourceKind;
  if (kind === "active") {
    const stage  = document.getElementById("b2-active-stage")?.value  || "";
    const seller = document.getElementById("b2-active-seller")?.value || "";
    return _b2ApplyFilters((kpiDetailData || {}).active || []).filter(o =>
      (!stage  || o.stage  === stage) &&
      (!seller || o.seller === seller)
    );
  }
  if (kind === "b2prospects") {
    const seller = document.getElementById("b2-prospects-seller")?.value || "";
    const opps   = _b2ApplyFilters(_b2ProspectsData || []);
    return seller ? opps.filter(o => o.seller === seller) : opps;
  }
  const isCreated = kind === "created";
  const rawData   = isCreated ? (allOppByMonth || []) : (allProspectosByMonth || []);
  const year      = document.getElementById(isCreated ? "pt-created-year-select" : "pt-prosp-year-select")?.value || new Date().getFullYear().toString();
  const seller    = document.getElementById(isCreated ? "pt-created-seller-select" : "pt-prosp-seller-select")?.value || "";
  return _ptApplyView(rawData)
    .filter(d => d.month.startsWith(year))
    .flatMap(d => (d.opportunities || []).filter(o => !seller || o.seller === seller));
}

function _ptRenderOrigenChart() {
  const canvas = document.getElementById("origen-chart-canvas");
  if (!canvas) return;
  if (_ptOrigenChart) { _ptOrigenChart.destroy(); _ptOrigenChart = null; }

  const opps   = _ptGetOrigenOpps();
  const isBI   = _ptOrigenIsBI(_ptOrigenSourceKind);
  const byOrigen = {};
  for (const o of opps) {
    const key = isBI ? (o.seller || "Sin vendedor") : (o.origen || "Sin definir");
    if (!byOrigen[key]) byOrigen[key] = { count: 0, horas: 0 };
    byOrigen[key].count++;
    byOrigen[key].horas += o.horas || 0;
  }
  const labels = Object.keys(byOrigen).sort((a, b) => byOrigen[b][_ptOrigenMetric] - byOrigen[a][_ptOrigenMetric]);
  const vals   = labels.map(l => _ptOrigenMetric === "count" ? byOrigen[l].count : Math.round(byOrigen[l].horas * 10) / 10);
  const palette = ["rgba(52,211,153,0.8)","rgba(99,102,241,0.8)","rgba(251,146,60,0.8)","rgba(248,113,113,0.8)",
                   "rgba(250,204,21,0.8)","rgba(168,85,247,0.8)","rgba(45,212,191,0.8)","rgba(236,72,153,0.8)",
                   "rgba(96,165,250,0.8)","rgba(34,197,94,0.8)","rgba(239,68,68,0.8)","rgba(234,179,8,0.8)"];
  const colors = labels.map((_, i) => palette[i % palette.length]);

  _ptOrigenChart = new Chart(canvas.getContext("2d"), {
    type: "pie",
    data: { labels, datasets: [{ data: vals, backgroundColor: colors, borderColor: "#1e293b", borderWidth: 2 }] },
    options: {
      animation: false,
      responsive: true, maintainAspectRatio: true,
      plugins: {
        legend: { position: "right", labels: { color: "#cbd5e1", font: { size: 12 }, padding: 16, boxWidth: 14 } },
        tooltip: {
          callbacks: {
            label: ctx => {
              const val = ctx.raw;
              const total = vals.reduce((s, v) => s + v, 0);
              const pct   = total ? Math.round(val / total * 100) : 0;
              const suffix = _ptOrigenMetric === "count" ? ` opp${val !== 1 ? "s" : ""}` : " hs";
              return ` ${val}${suffix} (${pct}%)`;
            }
          }
        }
      }
    }
  });
}

// ── Conversión Prospecto → Inicial ──────────────────────────────────────────
let _ptConvData     = null;
let _ptConvTab      = "converted"; // "converted" | "not" | "total"
let _ptConvTagId    = 0;
let _ptConvYear     = new Date().getFullYear();

function _ptConvSetTab(tab) {
  _ptConvTab = tab;
  const active   = "px-3 py-1 rounded text-xs font-medium dw-btn-primary";
  const inactive = "px-3 py-1 rounded text-xs font-medium bg-transparent text-slate-400 hover:text-slate-200";
  ["converted","not","total"].forEach(t => {
    const el = document.getElementById(`pt-conv-tab-${t}`);
    if (el) el.className = t === tab ? active : inactive;
  });
  _ptConvRenderTable();
}

function _ptConvChangeYear() {
  const sel = document.getElementById("pt-conv-year-sel");
  if (sel) _ptConvYear = parseInt(sel.value);
  _ptConvData = null;
  _ptLoadConversion();
}

function _ptConvFilter(opps) {
  const isLic = _ptView === "licencias";
  return opps.filter(o => {
    const licOk = isLic ? o.licencias === true : !o.licencias;
    if (!licOk) return false;
    if (_ptTipo === "bi") return (o.tipo_opp || "").toLowerCase().includes("base");
    if (_ptTipo === "nn") return (o.tipo_opp || "").toLowerCase().includes("new") || (o.tipo_opp || "").toLowerCase().includes("name");
    return true;
  });
}

function _ptConvRenderTable() {
  if (!_ptConvData) return;
  const ftotal     = _ptConvFilter(_ptConvData.opps_total     || []);
  const fconverted = _ptConvFilter(_ptConvData.opps_converted || []);
  const freturned  = _ptConvFilter(_ptConvData.opps_returned_lead || []);

  // "no convertidos" = los que volvieron a lead (no los que siguen en stage 0)
  const opps = _ptConvTab === "converted" ? fconverted
             : _ptConvTab === "not"       ? freturned
             :                              [...ftotal, ...freturned];

  const tbody = document.getElementById("pt-conv-body");
  if (!tbody) return;
  if (!opps.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="text-center py-6 text-slate-500">Sin resultados</td></tr>`;
    return;
  }
  tbody.innerHTML = opps.map(o => {
    const isReturned = o.record_type === "lead";
    const isActive   = o.active !== false;
    const stageColor = isReturned ? "text-orange-400"
                     : !isActive  ? "text-red-400"
                     :              "text-slate-300";
    const stageLabel = isReturned ? "Volvió a lead" : fixStr(o.stage || "");
    return `<tr class="hover:bg-slate-700/20 transition-colors">
      <td class="py-1.5 pr-3 text-slate-100 text-xs">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.client || "")}</td>
      <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.seller || "")}</td>
      <td class="py-1.5 pr-3 ${stageColor} text-xs">${stageLabel}</td>
      <td class="py-1.5 text-center text-slate-400 text-xs">${o.create_date || "—"}</td>
    </tr>`;
  }).join("");
}

function _ptConvRefreshUI() {
  if (!_ptConvData) return;
  const data = _ptConvData;
  const ftotal     = _ptConvFilter(data.opps_total          || []);
  const fconverted = _ptConvFilter(data.opps_converted      || []);
  const freturned  = _ptConvFilter(data.opps_returned_lead  || []);
  const totalForPct = ftotal.length + freturned.length;
  const pct = totalForPct ? Math.round(fconverted.length / totalForPct * 100) : 0;

  const elPct    = document.getElementById("pt-conv-pct");
  const elDetail = document.getElementById("pt-conv-detail");
  const elYear   = document.getElementById("pt-conv-year");
  if (elPct)    elPct.textContent    = pct;
  if (elDetail) elDetail.textContent = `${fconverted.length} de ${totalForPct} opps`;
  if (elYear)   elYear.textContent   = `Año ${_ptConvYear}`;

  const setCount = (id, n) => { const el = document.getElementById(id); if (el) el.textContent = `(${n})`; };
  setCount("pt-conv-tab-converted-count", fconverted.length);
  setCount("pt-conv-tab-not-count",       freturned.length);
  setCount("pt-conv-tab-total-count",     totalForPct);

  _ptConvRenderTable();
}

async function _ptLoadConversion() {
  const year  = _ptConvYear;
  const tagId = _ptConvTagId || 0;

  // Poblar selector de año (años razonables)
  const yearSel = document.getElementById("pt-conv-year-sel");
  if (yearSel && !yearSel.options.length) {
    const curY = new Date().getFullYear();
    for (let y = curY; y >= curY - 3; y--) {
      const opt = document.createElement("option");
      opt.value = y; opt.textContent = y;
      if (y === year) opt.selected = true;
      yearSel.appendChild(opt);
    }
  }

  const res  = await fetch(`/comercial/tablero-odoo/api/crm/conversion-prospecto?tag_id=${tagId}&year=${year}`);
  const data = await res.json();
  _ptConvData = data;

  const ftotal     = _ptConvFilter(data.opps_total          || []);
  const fconverted = _ptConvFilter(data.opps_converted      || []);
  const freturned  = _ptConvFilter(data.opps_returned_lead  || []);
  const totalForPct = ftotal.length + freturned.length;
  const pct = totalForPct ? Math.round(fconverted.length / totalForPct * 100) : 0;

  // Actualizar card
  const elPct    = document.getElementById("pt-conv-pct");
  const elDetail = document.getElementById("pt-conv-detail");
  const elYear   = document.getElementById("pt-conv-year");
  if (elPct)    elPct.textContent    = pct;
  if (elDetail) elDetail.textContent = `${fconverted.length} de ${totalForPct} opps`;
  if (elYear)   elYear.textContent   = `Año ${year}`;

  // Badges de tabs
  const setCount = (id, n) => { const el = document.getElementById(id); if (el) el.textContent = `(${n})`; };
  setCount("pt-conv-tab-converted-count", fconverted.length);
  setCount("pt-conv-tab-not-count",       freturned.length);
  setCount("pt-conv-tab-total-count",     totalForPct);

  _ptConvRenderTable();
}

function _ptInitYearSel(selId, data) {
  const curY    = new Date().getFullYear().toString();
  const yearSel = document.getElementById(selId);
  if (!yearSel) return;
  const years = [...new Set((data || []).map(d => d.month.slice(0,4)))].sort().reverse();
  yearSel.innerHTML = (years.length ? years : [curY])
    .map(y => `<option value="${y}"${y === curY ? " selected" : ""}>${y}</option>`).join("");
}

function _ptInitSellerSel(selId, data, year) {
  const sel = document.getElementById(selId);
  if (!sel) return;
  const opps    = _ptApplyView(data).filter(m => m.month.startsWith(year)).flatMap(m => m.opportunities || []);
  const sellers = [...new Set(opps.map(o => o.seller).filter(Boolean))].sort();
  const cur     = sel.value;
  sel.innerHTML = `<option value="">Todos los vendedores</option>` +
    sellers.map(s => `<option value="${s}"${s === cur ? " selected" : ""}>${fixStr(s)}</option>`).join("");
}

// Shared month table renderer (ISO weeks, Mon–Sun)
function _ptFmtMetric(opps) {
  // Returns summed metric value (ingreso or horas) for a list of opps
  if (_ptView === "licencias") {
    const sum = opps.reduce((s,o) => s + (o.ingreso || 0), 0);
    return sum ? `$${Math.round(sum).toLocaleString("es-AR")}` : "—";
  }
  const sum = opps.reduce((s,o) => s + (o.horas || 0), 0);
  return sum || "—";
}

function _ptMetricColLabel() {
  return _ptView === "licencias" ? "Ingreso esp." : "Horas";
}

function _ptMonthTable(rawData, tbodyId, expandedKeyFn, toggleFn, detailFn, accentClass) {
  const tbody = document.getElementById(tbodyId);
  if (!tbody) return;
  const data = _ptApplyView(rawData).sort((a,b) => b.month.localeCompare(a.month));
  const rows = [];

  data.forEach(d => {
    const isExpanded = expandedKeyFn() === d.month;
    const metricVal  = _ptFmtMetric(d.opportunities || []);
    rows.push(`
      <tr class="hover:bg-slate-700/30 transition-colors cursor-pointer select-none"
          onclick="${toggleFn}('${d.month}')">
        <td class="py-1.5 pr-3 text-slate-200 font-medium capitalize">
          <span class="text-slate-500 mr-1 text-xs">${isExpanded ? "▼" : "▶"}</span>${fmtMonth(d.month)}
        </td>
        <td class="py-1.5 pr-3 text-center text-slate-200 font-semibold">${d.count}</td>
        <td class="py-1.5 text-center ${accentClass}">${metricVal}</td>
      </tr>`);

    if (isExpanded) {
      const [y, m] = d.month.split("-").map(Number);
      const lastDay  = new Date(y, m, 0);
      const firstMon = _isoWeekMonday(`${d.month}-01`);
      const allWeekMons = [];
      let cur = new Date(firstMon + "T00:00:00");
      while (cur <= lastDay) {
        allWeekMons.push(cur.toISOString().slice(0,10));
        cur.setDate(cur.getDate() + 7);
      }
      const byWeek = {};
      (d.opportunities || []).forEach(o => {
        const wm = _isoWeekMonday(o.entry_date);
        if (!byWeek[wm]) byWeek[wm] = [];
        byWeek[wm].push(o);
      });
      Object.keys(byWeek).forEach(wm => { if (!allWeekMons.includes(wm)) allWeekMons.push(wm); });
      allWeekMons.sort();

      allWeekMons.forEach(wm => {
        const opps       = byWeek[wm] || [];
        const weekMetric = _ptFmtMetric(opps);
        const label      = _isoWeekLabel(wm);
        const has        = opps.length > 0;
        rows.push(`
          <tr class="${has ? "cursor-pointer hover:bg-slate-800/60" : "opacity-40"} transition-colors bg-slate-800/40"
              ${has ? `onclick="event.stopPropagation(); ${detailFn}('${d.month}', '${wm}')"` : ""}>
            <td class="py-1 pl-7 pr-3 text-slate-400 text-xs">Sem. ${label}</td>
            <td class="py-1 pr-3 text-center ${has ? "text-slate-300" : "text-slate-600"} text-xs">${opps.length}</td>
            <td class="py-1 text-center ${has ? accentClass : "text-slate-600"} text-xs">${weekMetric}</td>
          </tr>`);
      });
    }
  });

  tbody.innerHTML = rows.length
    ? rows.join("")
    : `<tr><td colspan="3" class="text-center py-6 text-slate-500">Sin datos</td></tr>`;
  // Update column headers
  ["pt-created-month-col-metric", "pt-prosp-month-col-metric"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.textContent = _ptMetricColLabel();
  });
}

// Detail popup (pass weekMondayStr or null for full month)
function _ptDetailPopup(rawData, month, weekMonStr, detailId, titleId, bodyId) {
  const filtered = _ptApplyView(rawData);
  const entry    = filtered.find(d => d.month === month);
  if (!entry) return;
  let opps = entry.opportunities || [];
  if (weekMonStr !== null) opps = opps.filter(o => _isoWeekMonday(o.entry_date) === weekMonStr);
  opps = [...opps].sort((a,b) => a.entry_date.localeCompare(b.entry_date));
  const label = weekMonStr !== null ? `Sem. ${_isoWeekLabel(weekMonStr)} de ${fmtMonth(month)}` : fmtMonth(month);
  const detail = document.getElementById(detailId);
  const title  = document.getElementById(titleId);
  const tbody  = document.getElementById(bodyId);
  if (!detail || !tbody) return;
  if (title) title.textContent = `${label} — ${opps.length} oportunidad${opps.length !== 1 ? "es" : ""}`;
  const colLabel = _ptView === "licencias" ? "Ingreso esp." : "Horas";
  const theadRowId = bodyId === "pt-created-detail-body" ? "pt-created-detail-thead-row" : "pt-prosp-detail-thead-row";
  registerTableSort(theadRowId, () => _ptDetailPopup(rawData, month, weekMonStr, detailId, titleId, bodyId));
  const metricKey = _ptView === "licencias" ? "ingreso" : "horas";
  const thContent =
    makeSortTh(theadRowId, "entry_date",    "left",   "Fecha entrada") +
    makeSortTh(theadRowId, "name",          "left",   "Oportunidad") +
    makeSortTh(theadRowId, "client",        "left",   "Cliente") +
    makeSortTh(theadRowId, "seller",        "left",   "Vendedor") +
    makeSortTh(theadRowId, metricKey,       "center", colLabel) +
    makeSortTh(theadRowId, "origen",        "left",   "Origen") +
    makeSortTh(theadRowId, "last_response", "center", "Últ. Resp.") +
    makeSortTh(theadRowId, "status",        "left",   "Estado");
  writeThead(theadRowId, thContent);
  const sorted = applyTableSort(theadRowId, opps, SORT_KEYS_PT_DETAIL);
  tbody.innerHTML = sorted.length ? sorted.map(o => {
    const metricVal = _ptView === "licencias"
      ? (o.ingreso ? `$${fmtNum(Math.round(o.ingreso))}` : "—")
      : (o.horas ? fmtNum(o.horas) : "—");
    return `
    <tr class="hover:bg-slate-700/30 transition-colors">
      <td class="py-1.5 pr-3 text-slate-400">${o.entry_fmt}</td>
      <td class="py-1.5 pr-3 text-slate-100">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client) || "—"}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.seller) || "—"}</td>
      <td class="py-1.5 pr-3 text-center text-cyan-300">${metricVal}</td>
      <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.origen || "—")}</td>
      <td class="py-1.5 pr-3 text-center text-slate-400">${o.last_response || "—"}</td>
      <td class="py-1.5 ${statusColor(o.status)} font-medium">${fixStr(o.status)}</td>
    </tr>`;}).join("")
    : `<tr><td colspan="8" class="text-center py-4 text-slate-500">Sin oportunidades</td></tr>`;
  detail.classList.remove("hidden");
  detail.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

// ── Detalle semana: busca en TODOS los meses (cruza límites de mes) ──

function _ptShowWeekAcrossMonths(rawData, weekMon, seller, detailId, titleId, bodyId, colHsId) {
  const data = seller
    ? rawData.map(d => ({...d, opportunities: (d.opportunities||[]).filter(o => o.seller === seller)}))
    : rawData;
  const filtered = _ptApplyView(data);
  const opps = filtered
    .flatMap(m => m.opportunities || [])
    .filter(o => _isoWeekMonday(o.entry_date) === weekMon)
    .sort((a,b) => a.entry_date.localeCompare(b.entry_date));

  const detail = document.getElementById(detailId);
  const title  = document.getElementById(titleId);
  const tbody  = document.getElementById(bodyId);
  if (!detail || !tbody) return;

  if (title) title.textContent = `Sem. ${_isoWeekLabel(weekMon)} — ${opps.length} oportunidad${opps.length !== 1 ? "es" : ""}`;
  const colLabel2  = _ptView === "licencias" ? "Ingreso esp." : "Horas";
  const theadRowId2 = bodyId === "pt-created-detail-body" ? "pt-created-detail-thead-row" : "pt-prosp-detail-thead-row";
  registerTableSort(theadRowId2, () => _ptShowWeekAcrossMonths(rawData, weekMon, seller, detailId, titleId, bodyId, colHsId));
  const metricKey2 = _ptView === "licencias" ? "ingreso" : "horas";
  writeThead(theadRowId2,
    makeSortTh(theadRowId2, "entry_date",    "left",   "Fecha entrada") +
    makeSortTh(theadRowId2, "name",          "left",   "Oportunidad") +
    makeSortTh(theadRowId2, "client",        "left",   "Cliente") +
    makeSortTh(theadRowId2, "seller",        "left",   "Vendedor") +
    makeSortTh(theadRowId2, metricKey2,      "center", colLabel2) +
    makeSortTh(theadRowId2, "origen",        "left",   "Origen") +
    makeSortTh(theadRowId2, "last_response", "center", "Últ. Resp.") +
    makeSortTh(theadRowId2, "status",        "left",   "Estado")
  );
  const sorted2 = applyTableSort(theadRowId2, opps, SORT_KEYS_PT_DETAIL);
  tbody.innerHTML = sorted2.length ? sorted2.map(o => {
    const metricVal = _ptView === "licencias"
      ? (o.ingreso ? `$${fmtNum(Math.round(o.ingreso))}` : "—")
      : (o.horas ? fmtNum(o.horas) : "—");
    return `
    <tr class="hover:bg-slate-700/30 transition-colors">
      <td class="py-1.5 pr-3 text-slate-400">${o.entry_fmt}</td>
      <td class="py-1.5 pr-3 text-slate-100">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.client) || "—"}</td>
      <td class="py-1.5 pr-3 text-slate-300">${fixStr(o.seller) || "—"}</td>
      <td class="py-1.5 pr-3 text-center text-cyan-300">${metricVal}</td>
      <td class="py-1.5 pr-3 text-slate-400">${fixStr(o.origen || "—")}</td>
      <td class="py-1.5 pr-3 text-center text-slate-400">${o.last_response || "—"}</td>
      <td class="py-1.5 ${statusColor(o.status)} font-medium">${fixStr(o.status)}</td>
    </tr>`;}).join("")
    : `<tr><td colspan="8" class="text-center py-4 text-slate-500">Sin oportunidades</td></tr>`;

  detail.classList.remove("hidden");
  detail.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function _ptShowLastWeekDetail(kind) {
  const today      = new Date();
  const toMonday   = d => { const dd = new Date(d); dd.setDate(dd.getDate() - ((dd.getDay()+6)%7)); dd.setHours(0,0,0,0); return dd; };
  const lastMonday = toMonday(today); lastMonday.setDate(lastMonday.getDate() - 7);
  const lastMondayStr = lastMonday.toISOString().slice(0,10);
  const isCreated  = kind === "created";
  // Asegurar que el panel drill esté visible
  const drillEl = document.getElementById(isCreated ? "pt-drill-created" : "pt-drill-prospectos");
  if (drillEl?.classList.contains("hidden")) {
    _ptToggleDrill(isCreated ? "created" : "prospectos");
  }
  _ptShowWeekAcrossMonths(
    isCreated ? (allOppByMonth || []) : (allProspectosByMonth || []),
    lastMondayStr,
    document.getElementById(isCreated ? "pt-created-seller-select" : "pt-prosp-seller-select")?.value || "",
    isCreated ? "pt-created-detail"      : "pt-prosp-detail",
    isCreated ? "pt-created-detail-title": "pt-prosp-detail-title",
    isCreated ? "pt-created-detail-body" : "pt-prosp-detail-body",
    isCreated ? "pt-created-detail-col-hs":"pt-prosp-detail-col-hs"
  );
}

// ── Creadas drill ──

function _ptInitCreatedDrill() {
  _ptInitYearSel("pt-created-year-select", allOppByMonth);
  const year = document.getElementById("pt-created-year-select")?.value || new Date().getFullYear().toString();
  _ptInitSellerSel("pt-created-seller-select", allOppByMonth, year);
  renderPtCreatedTable();
}

function renderPtCreatedTable() {
  const yearSel   = document.getElementById("pt-created-year-select");
  const sellerSel = document.getElementById("pt-created-seller-select");
  const year      = yearSel?.value   || new Date().getFullYear().toString();
  const seller    = sellerSel?.value || "";
  _ptInitSellerSel("pt-created-seller-select", allOppByMonth, year);
  const allMonths = (allOppByMonth || []).filter(d => d.month.startsWith(year)).map(d => ({
    ...d,
    opportunities: (d.opportunities || []).filter(o => !seller || o.seller === seller)
  }));
  _ptQMonthTable(allMonths, year, "pt-created-month-body", "text-cyan-300");
  // Update column header
  const el = document.getElementById("pt-created-month-col-metric");
  if (el) el.textContent = _ptMetricColLabel();
}

function _ptQMonthTable(allMonths, year, tbodyId, accentClass) {
  const tbody = document.getElementById(tbodyId);
  if (!tbody) return;
  const rows = [];
  const viewData = _ptApplyView(allMonths);
  const qRanges = {
    1: ["01","02","03"],
    2: ["04","05","06"],
    3: ["07","08","09"],
    4: ["10","11","12"]
  };
  const allOppsTotal = viewData.flatMap(d => d.opportunities || []);
  rows.push(`
    <tr class="border-b border-slate-600/50">
      <td class="py-1.5 pr-3 text-slate-400 font-semibold text-xs uppercase tracking-wider">Total ${year}</td>
      <td class="py-1.5 pr-3 text-center text-slate-300 font-bold">${allOppsTotal.length}</td>
      <td class="py-1.5 text-center ${accentClass} font-bold">${_ptFmtMetric(allOppsTotal)}</td>
    </tr>`);
  [4,3,2,1].forEach(q => {
    const qMonths = viewData.filter(d => {
      const mm = d.month.slice(5,7);
      return qRanges[q].includes(mm);
    });
    const qOpps = qMonths.flatMap(d => d.opportunities || []);
    const qCount = qOpps.length;
    const qMetric = _ptFmtMetric(qOpps);
    const qExpanded = _ptCreatedExpandedQ === q;
    rows.push(`
      <tr class="hover:bg-slate-700/30 transition-colors cursor-pointer select-none bg-slate-800/20"
          onclick="_togglePtCreatedQ(${q})">
        <td class="py-1.5 pr-3 text-slate-200 font-semibold">
          <span class="text-slate-500 mr-1 text-xs">${qExpanded ? "▼" : "▶"}</span>Q${q} ${year}
        </td>
        <td class="py-1.5 pr-3 text-center text-slate-200 font-semibold">${qCount}</td>
        <td class="py-1.5 text-center ${accentClass} font-semibold">${qMetric}</td>
      </tr>`);
    if (qExpanded) {
      const sortedMonths = [...qMonths].sort((a,b) => b.month.localeCompare(a.month));
      sortedMonths.forEach(d => {
        const monthOpps = d.opportunities || [];
        const monthCount = monthOpps.length;
        const monthMetric = _ptFmtMetric(monthOpps);
        const monthExpanded = _ptCreatedExpandedMonth === d.month;
        rows.push(`
          <tr class="hover:bg-slate-700/30 transition-colors cursor-pointer select-none bg-slate-800/40"
              onclick="event.stopPropagation(); _togglePtCreatedMonth('${d.month}')">
            <td class="py-1.5 pl-6 pr-3 text-slate-300 font-medium capitalize">
              <span class="text-slate-500 mr-1 text-xs">${monthExpanded ? "▼" : "▶"}</span>${fmtMonth(d.month)}
            </td>
            <td class="py-1.5 pr-3 text-center text-slate-300">${monthCount}</td>
            <td class="py-1.5 text-center ${accentClass}">${monthMetric}</td>
          </tr>`);
        if (monthExpanded) {
          const [y, m] = d.month.split("-").map(Number);
          const lastDay  = new Date(y, m, 0);
          const firstMon = _isoWeekMonday(`${d.month}-01`);
          const allWeekMons = [];
          let cur = new Date(firstMon + "T00:00:00");
          while (cur <= lastDay) {
            allWeekMons.push(cur.toISOString().slice(0,10));
            cur.setDate(cur.getDate() + 7);
          }
          const byWeek = {};
          monthOpps.forEach(o => {
            const wm = _isoWeekMonday(o.entry_date);
            if (!byWeek[wm]) byWeek[wm] = [];
            byWeek[wm].push(o);
          });
          Object.keys(byWeek).forEach(wm => { if (!allWeekMons.includes(wm)) allWeekMons.push(wm); });
          allWeekMons.sort();
          allWeekMons.forEach(wm => {
            const opps       = byWeek[wm] || [];
            const weekMetric = _ptFmtMetric(opps);
            const label      = _isoWeekLabel(wm);
            const has        = opps.length > 0;
            rows.push(`
              <tr class="${has ? "cursor-pointer hover:bg-slate-800/60" : "opacity-40"} transition-colors bg-slate-800/60"
                  ${has ? `onclick="event.stopPropagation(); _showPtCreatedDetail('${d.month}', '${wm}')"` : ""}>
                <td class="py-1 pl-12 pr-3 text-slate-400 text-xs">Sem. ${label}</td>
                <td class="py-1 pr-3 text-center ${has ? "text-slate-300" : "text-slate-600"} text-xs">${opps.length}</td>
                <td class="py-1 text-center ${has ? accentClass : "text-slate-600"} text-xs">${weekMetric}</td>
              </tr>`);
          });
        }
      });
    }
  });
  tbody.innerHTML = rows.length
    ? rows.join("")
    : `<tr><td colspan="3" class="text-center py-6 text-slate-500">Sin datos</td></tr>`;
}

function _togglePtCreatedQ(q) {
  _ptCreatedExpandedQ     = _ptCreatedExpandedQ === q ? null : q;
  _ptCreatedExpandedMonth = null;
  document.getElementById("pt-created-detail")?.classList.add("hidden");
  renderPtCreatedTable();
}

function _togglePtCreatedMonth(month) {
  _ptCreatedExpandedMonth = _ptCreatedExpandedMonth === month ? null : month;
  document.getElementById("pt-created-detail")?.classList.add("hidden");
  renderPtCreatedTable();
}

function _showPtCreatedDetail(month, weekMon) {
  _ptShowWeekAcrossMonths(allOppByMonth || [], weekMon,
    document.getElementById("pt-created-seller-select")?.value || "",
    "pt-created-detail", "pt-created-detail-title", "pt-created-detail-body",
    "pt-created-detail-col-hs");
}

// ── Prospectos drill ──

function _ptInitProspDrill() {
  _ptInitYearSel("pt-prosp-year-select", allProspectosByMonth);
  const year = document.getElementById("pt-prosp-year-select")?.value || new Date().getFullYear().toString();
  _ptInitSellerSel("pt-prosp-seller-select", allProspectosByMonth, year);
  renderPtProspTable();
}

function renderPtProspTable() {
  const yearSel   = document.getElementById("pt-prosp-year-select");
  const sellerSel = document.getElementById("pt-prosp-seller-select");
  const year      = yearSel?.value   || new Date().getFullYear().toString();
  const seller    = sellerSel?.value || "";
  _ptInitSellerSel("pt-prosp-seller-select", allProspectosByMonth, year);
  const allMonths = (allProspectosByMonth || []).filter(d => d.month.startsWith(year)).map(d => ({
    ...d,
    opportunities: (d.opportunities || []).filter(o => !seller || o.seller === seller)
  }));
  _ptQMonthTableProsp(allMonths, year, "pt-prosp-month-body", "text-violet-300");
}

function _ptQMonthTableProsp(allMonths, year, tbodyId, accentClass) {
  const tbody = document.getElementById(tbodyId);
  if (!tbody) return;
  const rows = [];
  const viewData = _ptApplyView(allMonths);
  const qRanges = { 1:["01","02","03"], 2:["04","05","06"], 3:["07","08","09"], 4:["10","11","12"] };
  const allProspTotal = viewData.flatMap(d => d.opportunities || []);
  rows.push(`
    <tr class="border-b border-slate-600/50">
      <td class="py-1.5 pr-3 text-slate-400 font-semibold text-xs uppercase tracking-wider">Total ${year}</td>
      <td class="py-1.5 pr-3 text-center text-slate-300 font-bold">${allProspTotal.length}</td>
      <td class="py-1.5 text-center ${accentClass} font-bold">${_ptFmtMetric(allProspTotal)}</td>
    </tr>`);
  [4,3,2,1].forEach(q => {
    const qMonths = viewData.filter(d => qRanges[q].includes(d.month.slice(5,7)));
    const qOpps   = qMonths.flatMap(d => d.opportunities || []);
    const qCount  = qOpps.length;
    const qMetric = _ptFmtMetric(qOpps);
    const qExpanded = _ptProspExpandedQ === q;
    rows.push(`
      <tr class="hover:bg-slate-700/30 transition-colors cursor-pointer select-none bg-slate-800/20"
          onclick="_togglePtProspQ(${q})">
        <td class="py-1.5 pr-3 text-slate-200 font-semibold">
          <span class="text-slate-500 mr-1 text-xs">${qExpanded ? "▼" : "▶"}</span>Q${q} ${year}
        </td>
        <td class="py-1.5 pr-3 text-center text-slate-200 font-semibold">${qCount}</td>
        <td class="py-1.5 text-center ${accentClass} font-semibold">${qMetric}</td>
      </tr>`);
    if (qExpanded) {
      const sortedMonths = [...qMonths].sort((a,b) => b.month.localeCompare(a.month));
      sortedMonths.forEach(d => {
        const monthOpps    = d.opportunities || [];
        const monthCount   = monthOpps.length;
        const monthMetric  = _ptFmtMetric(monthOpps);
        const monthExpanded = _ptProspExpandedMonth === d.month;
        rows.push(`
          <tr class="hover:bg-slate-700/30 transition-colors cursor-pointer select-none bg-slate-800/40"
              onclick="event.stopPropagation(); _togglePtProspMonth('${d.month}')">
            <td class="py-1.5 pl-6 pr-3 text-slate-300 font-medium capitalize">
              <span class="text-slate-500 mr-1 text-xs">${monthExpanded ? "▼" : "▶"}</span>${fmtMonth(d.month)}
            </td>
            <td class="py-1.5 pr-3 text-center text-slate-300">${monthCount}</td>
            <td class="py-1.5 text-center ${accentClass}">${monthMetric}</td>
          </tr>`);
        if (monthExpanded) {
          const [y, m] = d.month.split("-").map(Number);
          const lastDay  = new Date(y, m, 0);
          const firstMon = _isoWeekMonday(`${d.month}-01`);
          const allWeekMons = [];
          let cur = new Date(firstMon + "T00:00:00");
          while (cur <= lastDay) { allWeekMons.push(cur.toISOString().slice(0,10)); cur.setDate(cur.getDate()+7); }
          const byWeek = {};
          monthOpps.forEach(o => { const wm = _isoWeekMonday(o.entry_date); if (!byWeek[wm]) byWeek[wm] = []; byWeek[wm].push(o); });
          Object.keys(byWeek).forEach(wm => { if (!allWeekMons.includes(wm)) allWeekMons.push(wm); });
          allWeekMons.sort();
          allWeekMons.forEach(wm => {
            const opps       = byWeek[wm] || [];
            const weekMetric = _ptFmtMetric(opps);
            const label      = _isoWeekLabel(wm);
            const has        = opps.length > 0;
            rows.push(`
              <tr class="${has ? "cursor-pointer hover:bg-slate-800/60" : "opacity-40"} transition-colors bg-slate-800/60"
                  ${has ? `onclick="event.stopPropagation(); _showPtProspDetail('${d.month}', '${wm}')"` : ""}>
                <td class="py-1 pl-12 pr-3 text-slate-400 text-xs">Sem. ${label}</td>
                <td class="py-1 pr-3 text-center ${has ? "text-slate-300" : "text-slate-600"} text-xs">${opps.length}</td>
                <td class="py-1 text-center ${has ? accentClass : "text-slate-600"} text-xs">${weekMetric}</td>
              </tr>`);
          });
        }
      });
    }
  });
  tbody.innerHTML = rows.length ? rows.join("") : `<tr><td colspan="3" class="text-center py-6 text-slate-500">Sin datos</td></tr>`;
}

function _togglePtProspQ(q) {
  _ptProspExpandedQ = _ptProspExpandedQ === q ? null : q;
  _ptProspExpandedMonth = null;
  document.getElementById("pt-prosp-detail")?.classList.add("hidden");
  renderPtProspTable();
}

function _togglePtProspMonth(month) {
  _ptProspExpandedMonth = _ptProspExpandedMonth === month ? null : month;
  document.getElementById("pt-prosp-detail")?.classList.add("hidden");
  renderPtProspTable();
}

function _showPtProspDetail(month, weekMon) {
  _ptShowWeekAcrossMonths(allProspectosByMonth || [], weekMon,
    document.getElementById("pt-prosp-seller-select")?.value || "",
    "pt-prosp-detail", "pt-prosp-detail-title", "pt-prosp-detail-body",
    "pt-prosp-detail-col-hs");
}

// ── Feedback por pestaña ─────────────────────────────────────────────────────

function _initTabFeedback() {
  document.querySelectorAll("[data-tab-feedback]").forEach(card => {
    const tab = card.dataset.tabFeedback;
    if (card.querySelector(".tab-feedback-widget")) return; // ya inyectado
    const widget = document.createElement("div");
    widget.className = "tab-feedback-widget border-t border-slate-700/50 mt-4 pt-3 flex items-center gap-3";
    widget.innerHTML = `
      <span class="text-slate-500 text-xs">¿Qué te pareció este reporte?</span>
      <button onclick="submitTabFeedback('${tab}','up',this)"
        class="text-lg hover:scale-110 transition-transform" title="Me fue útil">👍</button>
      <button onclick="submitTabFeedback('${tab}','down',this)"
        class="text-lg hover:scale-110 transition-transform" title="Necesita mejoras">👎</button>
      <span class="tab-feedback-msg text-xs text-slate-500 ml-1 hidden"></span>`;
    card.appendChild(widget);
  });
}

async function submitTabFeedback(tab, vote, btn) {
  const widget = btn.closest(".tab-feedback-widget");
  const msg    = widget?.querySelector(".tab-feedback-msg");
  try {
    const res = await fetch(`${API_BASE}/state/feedback`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify({ tab, vote }),
    });
    if (res.ok) {
      widget?.querySelectorAll("button").forEach(b => b.disabled = true);
      if (msg) { msg.textContent = vote === "up" ? "¡Gracias!" : "Anotamos tu feedback."; msg.classList.remove("hidden"); }
    }
  } catch (_) {
    if (msg) { msg.textContent = "Error al enviar."; msg.classList.remove("hidden"); }
  }
}

// ══════════════════════════════════════════════════════════════════
// BLOQUE 3: Salidas del pipeline
// ══════════════════════════════════════════════════════════════════

let _b3DrillType         = null;
let _b3DrillYear         = new Date().getFullYear();
let _b3DrillExpandedQ    = new Set();
let _b3DrillExpandedM    = new Set();
// ─────────────────────────────────────────────────────────────────────────────
// BLOQUE 2: Pipeline
// ─────────────────────────────────────────────────────────────────────────────
let _b2View           = "servicios";
let _b2Tipo           = "all";
let _b2ActivePanel    = null;
let _b2ProspectsData  = [];
let _b2ProspectsLoaded = false;

function _b2ApplyFilters(opps) {
  return (opps || []).filter(o => {
    const licOk = _b2View === "licencias" ? o.licencias === true : !o.licencias;
    if (!licOk) return false;
    if (_b2Tipo === "bi") return (o.tipo_opp || "").toLowerCase().includes("base");
    if (_b2Tipo === "nn") return (o.tipo_opp || "").toLowerCase().includes("new") ||
                                 (o.tipo_opp || "").toLowerCase().includes("nuevo");
    return true;
  });
}

function _b2SetView(view) {
  _b2View = view;
  const active   = "px-3 py-1.5 rounded-md text-xs font-medium transition-colors dw-btn-primary";
  const inactive = "px-3 py-1.5 rounded-md text-xs font-medium transition-colors bg-transparent text-slate-400 hover:text-slate-200";
  const bS = document.getElementById("b2-view-btn-servicios");
  const bL = document.getElementById("b2-view-btn-licencias");
  if (bS) bS.className = view === "servicios" ? active : inactive;
  if (bL) bL.className = view === "licencias" ? active : inactive;
  // Reset selector de vendedores del Target al cambiar vista
  const tgtSel = document.getElementById("b2-target-seller");
  if (tgtSel) tgtSel.innerHTML = `<option value="">Todos los vendedores</option>`;
  _b2PopulateCards();
  if (_b2ActivePanel) _b2RenderPanel(_b2ActivePanel);
}

function _b2SetTipo(tipo) {
  _b2Tipo = tipo;
  const active   = "px-3 py-1.5 rounded-md text-xs font-medium transition-colors dw-btn-primary";
  const inactive = "px-3 py-1.5 rounded-md text-xs font-medium transition-colors bg-transparent text-slate-400 hover:text-slate-200";
  ["all","bi","nn"].forEach(t => {
    const b = document.getElementById(`b2-tipo-btn-${t}`);
    if (b) b.className = t === tipo ? active : inactive;
  });
  // Mostrar card Target solo para Base Instalada
  const targetCard = document.getElementById("b2-card-target");
  if (targetCard) targetCard.classList.toggle("hidden", tipo !== "bi");
  // Si se sale de "bi" y el panel target estaba abierto, cerrarlo
  if (tipo !== "bi" && _b2ActivePanel === "target") {
    const panel = document.getElementById("b2-panel-target");
    if (panel) panel.classList.add("hidden");
    _b2ActivePanel = null;
    _b2ClearActiveCards();
  }
  _b2PopulateCards();
  if (_b2ActivePanel) _b2RenderPanel(_b2ActivePanel);
  // Si es Base Instalada y aún no tenemos forecast, cargar en background
  if (tipo === "bi" && !_fcData) {
    fetch(`${API_BASE}/crm/forecast`).then(r => r.ok ? r.json() : null).then(d => {
      if (d) { _fcData = d; _b2PopulateCards(); }
    }).catch(() => {});
  }
}

function _b2TogglePanel(panel) {
  if (_b2ActivePanel === panel) {
    // same card → close
    const el = document.getElementById(`b2-panel-${panel}`);
    if (el) el.classList.add("hidden");
    _b2ActivePanel = null;
    _b2ClearActiveCards();
    return;
  }
  // close previous
  if (_b2ActivePanel) {
    const prev = document.getElementById(`b2-panel-${_b2ActivePanel}`);
    if (prev) prev.classList.add("hidden");
  }
  _b2ActivePanel = panel;
  _b2SetActiveCard(panel);
  _b2RenderPanel(panel);
  const el = document.getElementById(`b2-panel-${panel}`);
  if (el) {
    el.classList.remove("hidden");
    el.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
}

function _b2SetActiveCard(type) {
  const colors = { active: "ring-yellow-400", prospects: "ring-slate-400", closing: "ring-cyan-400", hot: "ring-rose-400", stagnant: "ring-orange-400", temperatura: "ring-orange-300", target: "ring-violet-500" };
  ["active","prospects","closing","hot","stagnant","temperatura","target"].forEach(t => {
    const card = document.getElementById(`b2-card-${t}`);
    if (!card) return;
    if (t === type) {
      card.classList.add("ring-1", colors[t]);
    } else {
      card.classList.remove("ring-1", ...Object.values(colors));
    }
  });
}

function _b2ClearActiveCards() {
  const colors = ["ring-yellow-400","ring-slate-400","ring-cyan-400","ring-rose-400","ring-orange-400","ring-orange-300","ring-violet-500"];
  ["active","prospects","closing","hot","stagnant","temperatura","target"].forEach(t => {
    const card = document.getElementById(`b2-card-${t}`);
    if (card) card.classList.remove("ring-1", ...colors);
  });
}

function _b2PopulateCards() {
  const setEl = (id, v) => { const e = document.getElementById(id); if (e) e.textContent = v; };
  const fmt   = n => n != null ? fmtNum(n) : "—";

  function splitBadges(baseId, nn, bi, fmtFn) {
    const el = document.getElementById(baseId);
    if (!el) return;
    fmtFn = fmtFn || (v => fmtNum(v));
    const parts = [];
    if (nn != null && nn > 0) parts.push(`<span class="text-xs px-1.5 py-0.5 rounded bg-slate-700 text-slate-300">NN: ${fmtFn(nn)}</span>`);
    if (bi != null && bi > 0) parts.push(`<span class="text-xs px-1.5 py-0.5 rounded bg-slate-700 text-slate-300">BI: ${fmtFn(bi)}</span>`);
    el.innerHTML = parts.join("");
  }

  // ── Activas ──────────────────────────────────────────────────────────
  const isLicB2 = _b2View === "licencias";
  const activeOpps = _b2ApplyFilters((kpiDetailData || {}).active || []);
  const activeCount = activeOpps.length;
  const activeHours     = activeOpps.reduce((s, o) => s + (o.horas      || 0), 0);
  const activeRevenue   = activeOpps.reduce((s, o) => s + (o.ingreso    || 0), 0);
  const activeHoursPond = activeOpps.reduce((s, o) => s + (o.horas_pond || 0), 0);
  const countNN = arr => arr.filter(o => (o.tipo_opp||"").toLowerCase().includes("new")).length;
  const countBI = arr => arr.filter(o => (o.tipo_opp||"").toLowerCase().includes("base")).length;
  const horasNN     = arr => arr.filter(o => (o.tipo_opp||"").toLowerCase().includes("new")).reduce((s,o)=>s+(o.horas||0),0);
  const horasBI     = arr => arr.filter(o => (o.tipo_opp||"").toLowerCase().includes("base")).reduce((s,o)=>s+(o.horas||0),0);
  const horasPondNN = arr => arr.filter(o => (o.tipo_opp||"").toLowerCase().includes("new")).reduce((s,o)=>s+(o.horas_pond||0),0);
  const horasPondBI = arr => arr.filter(o => (o.tipo_opp||"").toLowerCase().includes("base")).reduce((s,o)=>s+(o.horas_pond||0),0);
  const ingresoNN   = arr => arr.filter(o => (o.tipo_opp||"").toLowerCase().includes("new")).reduce((s,o)=>s+(o.ingreso||0),0);
  const ingresoBI   = arr => arr.filter(o => (o.tipo_opp||"").toLowerCase().includes("base")).reduce((s,o)=>s+(o.ingreso||0),0);
  setEl("b2-kpi-active", fmt(activeCount));
  if (isLicB2) {
    setEl("b2-kpi-active-hours",      `$${fmt(Math.round(activeRevenue))}`);
    setEl("b2-kpi-active-hours-pond", "");
    if (_b2Tipo === "all") {
      splitBadges("b2-kpi-active-hours-split", ingresoNN(activeOpps), ingresoBI(activeOpps), v => `$${fmtNum(Math.round(v))}`);
    } else {
      const b = document.getElementById("b2-kpi-active-hours-split"); if (b) b.innerHTML = "";
    }
    const c = document.getElementById("b2-kpi-active-hours-pond-split"); if (c) c.innerHTML = "";
  } else {
    setEl("b2-kpi-active-hours",      activeHours     ? `${fmt(Math.round(activeHours     * 10)/10)} hs`      : "");
    setEl("b2-kpi-active-hours-pond", activeHoursPond ? `${fmt(Math.round(activeHoursPond * 10)/10)} hs pond.` : "");
    if (_b2Tipo === "all") {
      splitBadges("b2-kpi-active-split",            countNN(activeOpps), countBI(activeOpps));
      splitBadges("b2-kpi-active-hours-split",      horasNN(activeOpps),     horasBI(activeOpps),     v => `${fmtNum(Math.round(v*10)/10)} hs`);
      splitBadges("b2-kpi-active-hours-pond-split", horasPondNN(activeOpps), horasPondBI(activeOpps), v => `${fmtNum(Math.round(v*10)/10)} hs p.`);
    } else {
      const a = document.getElementById("b2-kpi-active-split");            if (a) a.innerHTML = "";
      const b = document.getElementById("b2-kpi-active-hours-split");      if (b) b.innerHTML = "";
      const c = document.getElementById("b2-kpi-active-hours-pond-split"); if (c) c.innerHTML = "";
    }
  }

  // ── Prospectos ─────────────────────────────────────────────────────────
  // If detail data loaded, use it (respects all filters). Otherwise fall back to summary totals.
  if (_b2ProspectsLoaded && _b2ProspectsData.length > 0) {
    const pFiltered = _b2ApplyFilters(_b2ProspectsData);
    const pCount   = pFiltered.length;
    const pHours   = pFiltered.reduce((s, o) => s + (o.horas    || 0), 0);
    const pRevenue = pFiltered.reduce((s, o) => s + (o.ingreso  || 0), 0);
    const pNN    = pFiltered.filter(o => (o.tipo_opp||"").toLowerCase().includes("new")).length;
    const pBI    = pFiltered.filter(o => (o.tipo_opp||"").toLowerCase().includes("base")).length;
    const pHNN   = pFiltered.filter(o => (o.tipo_opp||"").toLowerCase().includes("new")).reduce((s,o)=>s+(o.horas||0),0);
    const pHBI   = pFiltered.filter(o => (o.tipo_opp||"").toLowerCase().includes("base")).reduce((s,o)=>s+(o.horas||0),0);
    const pRNN   = pFiltered.filter(o => (o.tipo_opp||"").toLowerCase().includes("new")).reduce((s,o)=>s+(o.ingreso||0),0);
    const pRBI   = pFiltered.filter(o => (o.tipo_opp||"").toLowerCase().includes("base")).reduce((s,o)=>s+(o.ingreso||0),0);
    setEl("b2-kpi-prospects", fmt(pCount));
    if (isLicB2) {
      setEl("b2-kpi-prospects-hours", `$${fmt(Math.round(pRevenue))}`);
      if (_b2Tipo === "all") {
        splitBadges("b2-kpi-prospects-hours-split", pRNN, pRBI, v => `$${fmtNum(Math.round(v))}`);
      } else {
        const d = document.getElementById("b2-kpi-prospects-hours-split"); if (d) d.innerHTML = "";
      }
    } else {
      setEl("b2-kpi-prospects-hours", pHours ? `${fmt(Math.round(pHours * 10)/10)} hs` : "");
      if (_b2Tipo === "all") {
        splitBadges("b2-kpi-prospects-split",       pNN, pBI);
        splitBadges("b2-kpi-prospects-hours-split", pHNN, pHBI, v => `${fmtNum(Math.round(v*10)/10)} hs`);
      } else {
        const c = document.getElementById("b2-kpi-prospects-split");       if (c) c.innerHTML = "";
        const d = document.getElementById("b2-kpi-prospects-hours-split"); if (d) d.innerHTML = "";
      }
    }
  } else if (_b3SummaryData) {
    // Detail not yet loaded: show unfiltered summary totals
    const pCount = _b3SummaryData.prospects || 0;
    const pHours = _b3SummaryData.prospects_hours || 0;
    const pRevenue = _b3SummaryData.prospects_revenue || 0;
    const pNN    = _b3SummaryData.prospects_nn || 0;
    const pBI    = _b3SummaryData.prospects_bi || 0;
    const pHNN   = _b3SummaryData.prospects_hours_nn || 0;
    const pHBI   = _b3SummaryData.prospects_hours_bi || 0;
    setEl("b2-kpi-prospects", fmt(pCount));
    if (isLicB2) {
      setEl("b2-kpi-prospects-hours", `$${fmt(Math.round(pRevenue))}`);
      const d = document.getElementById("b2-kpi-prospects-hours-split"); if (d) d.innerHTML = "";
    } else {
      setEl("b2-kpi-prospects-hours", pHours ? `${fmt(Math.round(pHours * 10)/10)} hs` : "");
      if (_b2Tipo === "all") {
        splitBadges("b2-kpi-prospects-split",       pNN, pBI);
        splitBadges("b2-kpi-prospects-hours-split", pHNN, pHBI, v => `${fmtNum(Math.round(v*10)/10)} hs`);
      } else {
        const c = document.getElementById("b2-kpi-prospects-split");       if (c) c.innerHTML = "";
        const d = document.getElementById("b2-kpi-prospects-hours-split"); if (d) d.innerHTML = "";
      }
    }
  }

  // ── Próximas a cerrarse (en etapa "propuesta" + prob >= 75%) ─────────
  const closingOpps = activeOpps.filter(o => (o.stage || "").toLowerCase().includes("propuesta") && (o.probability || 0) >= 75);
  setEl("b2-kpi-closing", fmt(closingOpps.length));
  if (_b2Tipo === "all") {
    splitBadges("b2-kpi-closing-split", countNN(closingOpps), countBI(closingOpps));
  } else {
    const cl = document.getElementById("b2-kpi-closing-split"); if (cl) cl.innerHTML = "";
  }

  // ── Calientes ─────────────────────────────────────────────────────────
  const hotProb = activeOpps.filter(o => (o.probability || 0) > 50);
  const hotPrio = activeOpps.filter(o => parseInt(o.priority || "0") >= 1);
  const hotSet  = new Set();
  activeOpps.forEach((o, i) => { if ((o.probability||0) > 50 || parseInt(o.priority||"0") >= 1) hotSet.add(i); });
  setEl("b2-kpi-hot",      fmt(hotSet.size));
  setEl("b2-kpi-hot-prob", fmt(hotProb.length));
  setEl("b2-kpi-hot-prio", fmt(hotPrio.length));

  // ── Estancadas ────────────────────────────────────────────────────────
  if (lastAnalyticsData && lastAnalyticsData.stagnant) {
    const stag   = lastAnalyticsData.stagnant;
    const byStage = _b2ApplyFilters(stag.opportunities || []);
    const byResp  = _b2ApplyFilters(stag.by_response   || []);
    const stagnantSet = new Set();
    [...byStage, ...byResp].forEach((o, _, arr) => stagnantSet.add(o.name + o.client));
    setEl("b2-kpi-stagnant",      fmt(stagnantSet.size));
    setEl("b2-kpi-stagnant-resp",  fmt(byResp.length));
    setEl("b2-kpi-stagnant-stage", fmt(byStage.length));
  }

  // ── Temperatura ──────────────────────────────────────────────────────
  const tempCount = _b2ApplyFilters(_temperaturaData?.opportunities || []).length;
  setEl("b2-kpi-temperatura", fmt(tempCount));

  // ── Target (solo Base Instalada) ─────────────────────────────────────
  if (_b2Tipo === "bi") {
    const targetOpps = _b2GetTargetBiOpps();
    setEl("b2-kpi-target", fmt(targetOpps.length));
    const tRevenue = targetOpps.reduce((s, o) => s + (o.ingreso || 0), 0);
    setEl("b2-kpi-target-hours", tRevenue > 0 ? `$${fmtNum(Math.round(tRevenue))}` : "");
  }

  // ── Summary header ───────────────────────────────────────────────────
  const sumEl = document.getElementById("analisis-b2-summary");
  if (sumEl) sumEl.textContent = `${fmt(activeCount)} activas`;
}

function _b2RenderPanel(panel) {
  if (panel === "active")      _b2RenderActiveTable();
  if (panel === "prospects")   _b2LoadAndRenderProspects();
  if (panel === "closing")     _b2RenderClosingTable();
  if (panel === "hot")         _b2RenderHotTables();
  if (panel === "stagnant")    _b2RenderStagnantTables();
  if (panel === "temperatura") _b2LoadAndRenderTemperatura();
  if (panel === "target")      _b2LoadAndRenderTarget();
}

async function _b2LoadAndRenderTarget() {
  if (!_fcData) {
    const tbody = document.getElementById("b2-target-body");
    if (tbody) tbody.innerHTML = `<tr><td colspan="5" class="text-center py-6 text-slate-500">Cargando...</td></tr>`;
    try {
      const res = await fetch(`${API_BASE}/crm/forecast`);
      if (res.ok) { _fcData = await res.json(); }
    } catch(e) {}
  }
  _b2RenderTargetTable();
}

function _b2GetTargetBiOpps() {
  const src = _fcData?.opps || (kpiDetailData || {}).active || [];
  // Filtrar por etapa Target + respetar vista servicios/licencias
  return src.filter(o => {
    if (o.stage?.trim().toLowerCase() !== "target") return false;
    if (_b2View === "licencias") return o.licencias === true || o.tipo_filtro === "licencias";
    return o.licencias !== true && o.tipo_filtro !== "licencias";
  });
}

function _b2RenderTargetTable() {
  const tbody   = document.getElementById("b2-target-body");
  const countEl = document.getElementById("b2-target-count");
  if (!tbody) return;

  const allOpps = _b2GetTargetBiOpps();
  const isLic   = _b2View === "licencias";

  // Poblar selector de vendedores
  const selEl = document.getElementById("b2-target-seller");
  if (selEl && selEl.options.length <= 1) {
    const sellers = [...new Set(allOpps.map(o => o.seller).filter(Boolean))].sort();
    selEl.innerHTML = `<option value="">Todos los vendedores</option>` +
      sellers.map(s => `<option value="${s}">${s}</option>`).join("");
  }
  const sellerFilter = selEl?.value || "";
  const opps = sellerFilter ? allOpps.filter(o => o.seller === sellerFilter) : allOpps;

  const viewLabel = isLic ? "Licencias" : "Servicios";
  if (countEl) countEl.textContent = `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""} en etapa Target · ${viewLabel}`;

  const SORT_TARGET = {
    name:          o => (o.name   || "").toLowerCase(),
    client:        o => (o.client || "").toLowerCase(),
    seller:        o => (o.seller || "").toLowerCase(),
    deadline:      o => o.deadline      || "zzzz",
    next_activity: o => o.next_activity || "zzzz",
    horas:         o => o.horas   ?? -1,
    ingreso:       o => o.ingreso ?? -1,
  };
  registerTableSort("b2-target-thead-row", _b2RenderTargetTable);

  const metricCols = isLic
    ? makeSortTh("b2-target-thead-row", "ingreso", "right",  "Ingreso")
    : makeSortTh("b2-target-thead-row", "horas",   "center", "Hs");

  const thContent =
    makeSortTh("b2-target-thead-row", "name",          "left",   "Oportunidad") +
    makeSortTh("b2-target-thead-row", "client",        "left",   "Cliente") +
    makeSortTh("b2-target-thead-row", "seller",        "left",   "Vendedor") +
    makeSortTh("b2-target-thead-row", "deadline",      "center", "F. Cierre") +
    makeSortTh("b2-target-thead-row", "next_activity", "center", "Próx. Act.") +
    metricCols;
  writeThead("b2-target-thead-row", thContent);

  const colCount = 6;
  if (!opps.length) {
    tbody.innerHTML = `<tr><td colspan="${colCount}" class="text-center py-6 text-slate-500">Sin oportunidades en etapa Target · ${viewLabel}</td></tr>`;
    return;
  }

  const todayIso   = new Date().toISOString().slice(0, 10);
  const fmtIsoDate = iso => iso ? iso.slice(8,10)+"/"+iso.slice(5,7)+"/"+iso.slice(2,4) : "—";

  // Totales
  const totalHoras   = opps.reduce((s, o) => s + (o.horas   || 0), 0);
  const totalIngreso = opps.reduce((s, o) => s + (o.ingreso || 0), 0);

  const sorted = applyTableSort("b2-target-thead-row", opps, SORT_TARGET);
  const rows = sorted.map(o => {
    const na = o.next_activity || "";
    const naColor = na ? (na < todayIso ? "text-red-400" : "text-emerald-400") : "text-slate-600";
    const dl = o.deadline || "";
    const dlColor = dl ? (dl < todayIso ? "text-red-400" : "text-cyan-400") : "text-slate-500";
    const metricCell = isLic
      ? `<td class="py-1.5 text-right text-violet-300 font-medium text-xs whitespace-nowrap">${(o.ingreso || 0) > 0 ? "$" + fmtNum(Math.round(o.ingreso)) : "—"}</td>`
      : `<td class="py-1.5 text-center text-slate-300 text-xs">${o.horas || "—"}</td>`;
    return `<tr class="hover:bg-slate-700/30 transition-colors">
      <td class="py-1.5 pr-3 text-slate-100 font-medium text-xs truncate" style="max-width:200px" title="${fixStr(o.name)}">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-400 text-xs truncate" style="max-width:140px">${fixStr(o.client) || "—"}</td>
      <td class="py-1.5 pr-3 text-slate-400 text-xs whitespace-nowrap">${fixStr(o.seller) || "—"}</td>
      <td class="py-1.5 pr-3 text-center text-xs ${dlColor} font-semibold whitespace-nowrap">${fmtIsoDate(dl)}</td>
      <td class="py-1.5 pr-3 text-center text-xs ${naColor} whitespace-nowrap">${fmtIsoDate(na)}</td>
      ${metricCell}
    </tr>`;
  }).join("");

  // Fila de totales
  const totalCell = isLic
    ? `<td class="py-2 text-right text-violet-300 font-bold text-xs whitespace-nowrap">${totalIngreso > 0 ? "$" + fmtNum(Math.round(totalIngreso)) : "—"}</td>`
    : `<td class="py-2 text-center text-yellow-300 font-bold text-xs">${totalHoras > 0 ? fmtNum(totalHoras) + " hs" : "—"}</td>`;
  tbody.innerHTML = rows +
    `<tr class="border-t border-slate-600 bg-slate-800/40">
      <td colspan="5" class="py-2 pr-3 text-slate-400 text-xs font-semibold text-right">Total</td>
      ${totalCell}
    </tr>`;
}

async function _b2LoadAndRenderTemperatura() {
  if (!_temperaturaData) {
    const tbody = document.getElementById("b2-temperatura-body");
    if (tbody) tbody.innerHTML = `<tr><td colspan="8" class="text-center py-6 text-slate-500">Cargando...</td></tr>`;
    try {
      const res = await fetch(`${API_BASE}/crm/temperatura?tag_id=${globalTagId}`);
      if (res.ok) {
        const data = await res.json();
        _temperaturaData = data;
        setEl("b2-kpi-temperatura", (data.opportunities || []).length);
        setEl("kpi-temperatura-count", (data.opportunities || []).length);
      }
    } catch (e) { console.error("temperatura fetch error", e); }
  }
  _b2RenderTemperaturaTable();
}

function _b2RenderTemperaturaTable() {
  const tbody   = document.getElementById("b2-temperatura-body");
  const countEl = document.getElementById("b2-temperatura-count");

  const opps   = _b2ApplyFilters(_temperaturaData?.opportunities || []);
  if (countEl) countEl.textContent = `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""} con campos de calificación vacíos`;
  if (!tbody) return;

  if (!opps.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="text-center py-6 text-slate-500">Todas las oportunidades están completamente calificadas 🎉</td></tr>`;
    return;
  }

  const missingBadge = (field, missing) => missing.includes(field)
    ? `<span class="px-1 py-0.5 rounded bg-red-900/60 text-red-300" style="font-size:10px">Vacío</span>`
    : `<span class="text-slate-500">—</span>`;

  const todayIso = new Date().toISOString().slice(0, 10);
  tbody.innerHTML = opps.map(o => {
    const na = o.next_activity || "";
    const naFmt = na ? na.slice(8,10)+"/"+na.slice(5,7)+"/"+na.slice(2,4) : "—";
    const naColor = na ? (na < todayIso ? "text-red-400" : "text-emerald-400") : "text-slate-600";
    return `<tr class="hover:bg-slate-700/30 transition-colors">
      <td class="py-1.5 pr-2 text-slate-100 font-medium truncate" style="max-width:160px" title="${fixStr(o.name)}">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-2 text-slate-400 truncate" style="max-width:130px" title="${fixStr(o.client)}">${fixStr(o.client) || "—"}</td>
      <td class="py-1.5 pr-2 text-slate-400 whitespace-nowrap">${fixStr(o.seller) || "—"}</td>
      <td class="py-1.5 pr-2 text-slate-300 whitespace-nowrap">${fixStr(o.stage) || "—"}</td>
      <td class="py-1.5 pr-2 text-center text-xs ${naColor} whitespace-nowrap">${naFmt}</td>
      <td class="py-1.5 pr-2 text-center whitespace-nowrap">
        ${o.presupuesto ? `<span class="text-slate-300">${fixStr(o.presupuesto)}</span>` : missingBadge("¿Tiene Presupuesto?", o.missing)}
      </td>
      <td class="py-1.5 pr-2 text-center whitespace-nowrap">
        ${o.timing ? `<span class="text-slate-300">${fixStr(o.timing)}</span>` : missingBadge("Timing del Proyecto", o.missing)}
      </td>
      <td class="py-1.5 pr-2 text-center whitespace-nowrap">
        ${o.decisor ? `<span class="text-slate-300">${fixStr(o.decisor)}</span>` : missingBadge("Decisor", o.missing)}
      </td>
      <td class="py-1.5 text-center whitespace-nowrap">
        ${o.prioridad ? `<span class="text-slate-300">${fixStr(o.prioridad)}</span>` : missingBadge("Prioridad Cliente", o.missing)}
      </td>
    </tr>`;
  }).join("");
}

let _b2ActiveExpandedStages = new Set();

function _b2RenderActiveTable() {
  const allOpps = _b2ApplyFilters((kpiDetailData || {}).active || []);

  // populate dropdowns on first render
  const stageEl  = document.getElementById("b2-active-stage");
  const sellerEl = document.getElementById("b2-active-seller");
  if (stageEl && stageEl.options.length === 1) {
    const stages = [...new Set(allOpps.map(o => o.stage).filter(Boolean))].sort();
    stages.forEach(s => { const opt = document.createElement("option"); opt.value = s; opt.text = s; stageEl.appendChild(opt); });
  }
  if (sellerEl && sellerEl.options.length === 1) {
    const sellers = [...new Set(allOpps.map(o => o.seller).filter(Boolean))].sort();
    sellers.forEach(s => { const opt = document.createElement("option"); opt.value = s; opt.text = s; sellerEl.appendChild(opt); });
  }

  const stageFilter  = stageEl?.value  || "";
  const sellerFilter = sellerEl?.value || "";
  const filtered = allOpps.filter(o =>
    (!stageFilter  || o.stage  === stageFilter) &&
    (!sellerFilter || o.seller === sellerFilter)
  );

  const countEl = document.getElementById("b2-active-count");
  if (countEl) countEl.textContent = `${filtered.length} oportunidad${filtered.length !== 1 ? "es" : ""}`;

  // Group by stage
  const byStage = {};
  for (const o of filtered) {
    const s = o.stage || "Sin etapa";
    if (!byStage[s]) byStage[s] = [];
    byStage[s].push(o);
  }

  const thContent =
    `<th class="py-1.5 pr-2 w-5 font-medium"></th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Oportunidad</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Cliente</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Vendedor</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">F. Cierre</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Próx. Act.</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Últ. Resp.</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Prob.</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Hs</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Hs Pond.</th>` +
    `<th class="text-center py-1.5 font-medium">Ingreso</th>`;
  writeThead("b2-active-thead", thContent);

  const tbody = document.getElementById("b2-active-body");
  if (!tbody) return;
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="11" class="text-center py-6 text-slate-500">Sin resultados</td></tr>`;
    return;
  }

  const rows = [];
  for (const [stage, opps] of Object.entries(byStage).sort()) {
    const expanded   = _b2ActiveExpandedStages.has(stage);
    const stageHs    = opps.reduce((s, o) => s + (o.horas      || 0), 0);
    const stageHsPond= opps.reduce((s, o) => s + (o.horas_pond || 0), 0);
    rows.push(`
      <tr class="bg-slate-800/60 hover:bg-slate-700/40 cursor-pointer transition-colors"
          onclick="_b2ToggleActiveStage('${stage.replace(/'/g,"\\'")}')">
        <td class="py-2 pr-2 text-center text-slate-500 select-none text-xs">${expanded ? "▼" : "▶"}</td>
        <td colspan="3" class="py-2 pr-3 text-slate-100 font-bold text-xs uppercase tracking-wide">${fixStr(stage)}
          <span class="text-slate-500 font-normal ml-1">(${opps.length})</span></td>
        <td></td><td></td><td></td><td></td>
        <td class="py-2 text-center text-yellow-400 font-bold text-xs">${stageHs ? fmtNum(Math.round(stageHs*10)/10) : "—"}</td>
        <td class="py-2 text-center text-yellow-600 font-bold text-xs">${stageHsPond ? fmtNum(Math.round(stageHsPond*10)/10) : "—"}</td>
        <td></td>
      </tr>`);
    if (expanded) {
      for (const o of opps) {
        const dd = o.date_deadline ? o.date_deadline.slice(0,7).split("-").reverse().join("/") : "—";
        const lr = o.last_response || "—";
        rows.push(`
          <tr class="hover:bg-slate-700/20 transition-colors">
            <td class="py-1.5 pr-2"></td>
            <td class="py-1.5 pr-3 text-slate-100 text-xs pl-3">${fixStr(o.name)}</td>
            <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.client || "")}</td>
            <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.seller || "")}</td>
            <td class="py-1.5 pr-3 text-center text-slate-400 text-xs">${dd}</td>
            <td class="py-1.5 pr-3 text-center text-xs ${o.next_activity ? 'text-blue-300' : 'text-slate-600'} whitespace-nowrap">${o.next_activity ? o.next_activity.slice(8,10)+"/"+o.next_activity.slice(5,7)+"/"+o.next_activity.slice(2,4) : "—"}</td>
            <td class="py-1.5 pr-3 text-center text-slate-400 text-xs">${lr}</td>
            <td class="py-1.5 pr-3 text-center text-slate-300 text-xs">${o.probability != null ? o.probability + "%" : "—"}</td>
            <td class="py-1.5 pr-3 text-center text-slate-300 text-xs">${o.horas      || "—"}</td>
            <td class="py-1.5 pr-3 text-center text-yellow-600/80 text-xs">${o.horas_pond || "—"}</td>
            <td class="py-1.5 text-center text-slate-300 text-xs">${o.ingreso ? fmtNum(Math.round(o.ingreso)) : "—"}</td>
          </tr>`);
      }
    }
  }
  tbody.innerHTML = rows.join("");
}

function _b2ToggleActiveStage(stage) {
  if (_b2ActiveExpandedStages.has(stage)) _b2ActiveExpandedStages.delete(stage);
  else _b2ActiveExpandedStages.add(stage);
  _b2RenderActiveTable();
}

async function _b2LoadAndRenderProspects() {
  if (_b2ProspectsLoaded) { _b2RenderProspectsTable(); return; }
  const loadEl = document.getElementById("b2-prospects-loading");
  if (loadEl) loadEl.classList.remove("hidden");
  try {
    const data = await fetch(`${API_BASE}/crm/prospectos-detail?tag_id=${globalTagId}`, {
      headers: { "Accept": "application/json" }
    }).then(r => r.ok ? r.json() : []);
    _b2ProspectsData   = data || [];
    _b2ProspectsLoaded = true;
  } catch {}
  if (loadEl) loadEl.classList.add("hidden");
  _b2PopulateCards();
  _b2RenderProspectsTable();
}

function _b2RenderProspectsTable() {
  const opps = _b2ApplyFilters(_b2ProspectsData);
  const sellerFilter = document.getElementById("b2-prospects-seller")?.value || "";
  const searchVal = (document.getElementById("b2-prospects-search")?.value || "").toLowerCase().trim();
  let filtered = sellerFilter ? opps.filter(o => o.seller === sellerFilter) : opps;
  if (searchVal) filtered = filtered.filter(o =>
    (o.name   || "").toLowerCase().includes(searchVal) ||
    (o.client || "").toLowerCase().includes(searchVal)
  );

  const selEl = document.getElementById("b2-prospects-seller");
  if (selEl && selEl.options.length === 1) {
    const sellers = [...new Set(opps.map(o => o.seller).filter(Boolean))].sort();
    sellers.forEach(s => { const opt = document.createElement("option"); opt.value = s; opt.text = s; selEl.appendChild(opt); });
  }

  const countEl = document.getElementById("b2-prospects-count");
  if (countEl) countEl.textContent = `${filtered.length} prospecto${filtered.length !== 1 ? "s" : ""}`;

  const isLic = _b2View === "licencias";
  const isBI  = _b2Tipo === "bi";
  const SORT_B2P = {
    name:          o => (o.name   || "").toLowerCase(),
    client:        o => (o.client || "").toLowerCase(),
    seller:        o => (o.seller || "").toLowerCase(),
    origen:        o => (o.origen || "").toLowerCase(),
    month:         o => o.month || "zzzz",
    days_in_stage: o => o.days_in_stage ?? -1,
    next_activity: o => o.next_activity || "zzzz",
    date_deadline: o => o.date_deadline || "zzzz",
    last_response: o => o.last_response || "zzzz",
    horas:         o => o.horas   ?? -1,
    ingreso:       o => o.ingreso ?? -1,
  };
  registerTableSort("b2-prospects-thead-row", _b2RenderProspectsTable);
  const metricTh = isLic ? "ingreso" : "horas";
  const metricLbl = isLic ? "Ingreso" : "Hs";
  const thContent =
    makeSortTh("b2-prospects-thead-row", "name",          "left",   "Prospecto") +
    makeSortTh("b2-prospects-thead-row", "client",        "left",   "Cliente") +
    makeSortTh("b2-prospects-thead-row", "seller",        "left",   "Vendedor") +
    (!isBI ? makeSortTh("b2-prospects-thead-row", "origen", "left", "Origen") : "") +
    makeSortTh("b2-prospects-thead-row", "month",         "center", "F. Creación") +
    makeSortTh("b2-prospects-thead-row", "days_in_stage", "center", "En etapa") +
    makeSortTh("b2-prospects-thead-row", "next_activity", "center", "Próx. Act.") +
    makeSortTh("b2-prospects-thead-row", "date_deadline", "center", "F. Cierre") +
    makeSortTh("b2-prospects-thead-row", "last_response", "center", "Últ. Resp.") +
    makeSortTh("b2-prospects-thead-row", metricTh,        "center", metricLbl);
  writeThead("b2-prospects-thead-row", thContent);
  const sortedFiltered = applyTableSort("b2-prospects-thead-row", filtered, SORT_B2P);

  const tbody = document.getElementById("b2-prospects-body");
  if (!tbody) return;
  if (!filtered.length) {
    const cols = isBI ? 9 : 10;
    tbody.innerHTML = `<tr><td colspan="${cols}" class="text-center py-6 text-slate-500">Sin resultados</td></tr>`;
    return;
  }
  const todayIso = new Date().toISOString().slice(0,10);
  tbody.innerHTML = sortedFiltered.map(o => {
    const dd = o.date_deadline ? o.date_deadline.slice(0,7).split("-").reverse().join("/") : "—";
    let naIso = "";
    if (o.next_activity) {
      const [d2,m2,y2] = o.next_activity.split("/");
      if (d2 && m2 && y2) naIso = `${y2}-${m2}-${d2}`;
    }
    const na = o.next_activity || "—";
    const naColor = naIso
      ? (naIso < todayIso ? "text-red-400" : "text-emerald-400")
      : "text-slate-600";
    const days = o.days_no_response;
    let lrText = o.last_response || "—";
    let lrColor = "text-slate-400";
    if (o.last_response && days != null) {
      lrText = `${o.last_response} (${days}d)`;
      lrColor = days > 30 ? "text-red-400" : days > 14 ? "text-yellow-400" : "text-slate-300";
    }
    const dis = o.days_in_stage;
    const disText = dis != null ? `${dis}d` : "—";
    const disColor = dis != null
      ? (dis > 60 ? "text-red-400" : dis > 30 ? "text-yellow-400" : "text-slate-300")
      : "text-slate-600";
    const lastCol = isLic
      ? `<td class="py-1.5 text-center text-slate-300 text-xs">${o.ingreso ? fmtNum(Math.round(o.ingreso)) : "—"}</td>`
      : `<td class="py-1.5 text-center text-slate-300 text-xs">${o.horas || "—"}</td>`;
    return `<tr class="hover:bg-slate-700/20 transition-colors">
      <td class="py-1.5 pr-3 text-slate-100 text-xs">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.client || "")}</td>
      <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.seller || "")}</td>
      ${!isBI ? `<td class="py-1.5 pr-3 text-slate-400 text-xs">${fixStr(o.origen || "—")}</td>` : ""}
      <td class="py-1.5 pr-3 text-center text-slate-400 text-xs">${o.create_date || "—"}</td>
      <td class="py-1.5 pr-3 text-center ${disColor} text-xs">${disText}</td>
      <td class="py-1.5 pr-3 text-center ${naColor} text-xs">${na}</td>
      <td class="py-1.5 pr-3 text-center text-slate-400 text-xs">${dd}</td>
      <td class="py-1.5 pr-3 text-center ${lrColor} text-xs">${lrText}</td>
      ${lastCol}
    </tr>`;
  }).join("");
}

function _b2RenderClosingTable() {
  const opps = _b2ApplyFilters((kpiDetailData || {}).active || [])
    .filter(o => (o.stage || "").toLowerCase().includes("propuesta") && (o.probability || 0) >= 75)
    .sort((a, b) => (a.date_deadline || "9999") < (b.date_deadline || "9999") ? -1 : 1);

  const countEl = document.getElementById("b2-closing-count");
  if (countEl) countEl.textContent = `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""} en prop. formal ≥75%`;

  const thContent =
    `<th class="text-left py-1.5 pr-3 font-medium">Oportunidad</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Cliente</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Vendedor</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">F. Cierre</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Próx. Act.</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Últ. Resp.</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Prob.</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Hs</th>` +
    `<th class="text-center py-1.5 font-medium">Ingreso</th>`;
  writeThead("b2-closing-thead", thContent);

  const tbody = document.getElementById("b2-closing-body");
  if (!tbody) return;
  if (!opps.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="text-center py-6 text-slate-500">Sin resultados</td></tr>`;
    return;
  }
  const todayIso = new Date().toISOString().slice(0, 10);
  tbody.innerHTML = opps.map(o => {
    const dd = o.date_deadline ? o.date_deadline.slice(0,7).split("-").reverse().join("/") : "—";
    const na = o.next_activity || "";
    const naFmt = na ? na.slice(8,10)+"/"+na.slice(5,7)+"/"+na.slice(2,4) : "—";
    const naColor = na ? (na < todayIso ? "text-red-400" : "text-emerald-400") : "text-slate-600";
    return `<tr class="hover:bg-slate-700/20 transition-colors">
      <td class="py-1.5 pr-3 text-slate-100 text-xs">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.client || "")}</td>
      <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.seller || "")}</td>
      <td class="py-1.5 pr-3 text-center text-cyan-400 font-semibold text-xs">${dd}</td>
      <td class="py-1.5 pr-3 text-center text-xs ${naColor} whitespace-nowrap">${naFmt}</td>
      <td class="py-1.5 pr-3 text-center text-slate-400 text-xs">${o.last_response || "—"}</td>
      <td class="py-1.5 pr-3 text-center text-slate-300 text-xs">${o.probability != null ? o.probability + "%" : "—"}</td>
      <td class="py-1.5 pr-3 text-center text-slate-300 text-xs">${o.horas || "—"}</td>
      <td class="py-1.5 text-center text-slate-300 text-xs">${o.ingreso ? fmtNum(Math.round(o.ingreso)) : "—"}</td>
    </tr>`;
  }).join("");
}

function _b2RenderHotTables() {
  const opps   = _b2ApplyFilters((kpiDetailData || {}).active || []);
  const byProb = opps.filter(o => (o.probability || 0) > 50).sort((a,b) => (b.probability||0)-(a.probability||0));
  const byPrio = opps.filter(o => parseInt(o.priority || "0") >= 1).sort((a,b) => (b.horas||0)-(a.horas||0));

  const countEl1 = document.getElementById("b2-hot-prob-count");
  const countEl2 = document.getElementById("b2-hot-prio-count");
  if (countEl1) countEl1.textContent = `(${byProb.length})`;
  if (countEl2) countEl2.textContent = `(${byPrio.length})`;

  const hotCountEl = document.getElementById("b2-hot-count");
  if (hotCountEl) {
    const total = new Set([...byProb, ...byPrio].map(o => o.name + o.client)).size;
    hotCountEl.textContent = `${total} oportunidad${total !== 1 ? "es" : ""} caliente${total !== 1 ? "s" : ""}`;
  }

  const thContent =
    `<th class="text-left py-1.5 pr-3 font-medium">Oportunidad</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Cliente</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Vendedor</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Etapa</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Próx. Act.</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Prob.</th>` +
    `<th class="text-center py-1.5 font-medium">Hs</th>`;

  writeThead("b2-hot-prob-thead", thContent);
  writeThead("b2-hot-prio-thead", thContent);

  function renderRows(arr, tbodyId) {
    const tbody = document.getElementById(tbodyId);
    if (!tbody) return;
    if (!arr.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="text-center py-4 text-slate-500">Sin resultados</td></tr>`;
      return;
    }
    const todayIso = new Date().toISOString().slice(0, 10);
    tbody.innerHTML = arr.map(o => {
      const na = o.next_activity || "";
      const naFmt = na ? na.slice(8,10)+"/"+na.slice(5,7)+"/"+na.slice(2,4) : "—";
      const naColor = na ? (na < todayIso ? "text-red-400" : "text-emerald-400") : "text-slate-600";
      return `<tr class="hover:bg-slate-700/20 transition-colors">
        <td class="py-1.5 pr-3 text-slate-100 text-xs">${fixStr(o.name)}</td>
        <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.client || "")}</td>
        <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.seller || "")}</td>
        <td class="py-1.5 pr-3 text-slate-400 text-xs">${fixStr(o.stage || "")}</td>
        <td class="py-1.5 pr-3 text-center text-xs ${naColor} whitespace-nowrap">${naFmt}</td>
        <td class="py-1.5 pr-3 text-center text-rose-300 font-semibold text-xs">${o.probability != null ? Math.round(o.probability) + "%" : "—"}</td>
        <td class="py-1.5 text-center text-slate-300 text-xs">${o.horas || "—"}</td>
      </tr>`;
    }).join("");
  }
  renderRows(byProb, "b2-hot-prob-body");
  renderRows(byPrio, "b2-hot-prio-body");
}

let _b2RespThreshold  = 10;
let _b2StageThreshold = 21;

function _b2SetRespThreshold(val) {
  _b2RespThreshold = val;
  const active   = "px-2 py-1 rounded text-xs font-medium dw-btn-primary";
  const inactive = "px-2 py-1 rounded text-xs font-medium bg-transparent text-slate-400 hover:text-slate-200";
  [10, 15, 21].forEach(v => {
    const b = document.getElementById(`b2-resp-thr-${v}`);
    if (b) b.className = v === val ? active : inactive;
  });
  _b2RenderStagnantTables();
}

function _b2SetStageThreshold(val) {
  _b2StageThreshold = val;
  const active   = "px-2 py-1 rounded text-xs font-medium dw-btn-primary";
  const inactive = "px-2 py-1 rounded text-xs font-medium bg-transparent text-slate-400 hover:text-slate-200";
  [21, 30, 45].forEach(v => {
    const b = document.getElementById(`b2-stage-thr-${v}`);
    if (b) b.className = v === val ? active : inactive;
  });
  _b2RenderStagnantTables();
}

function _b2RenderStagnantTables() {
  const stag    = lastAnalyticsData && lastAnalyticsData.stagnant ? lastAnalyticsData.stagnant : {};
  console.log("[stagnant] data:", stag, "view:", _b2View, "tipo:", _b2Tipo,
    "by_response raw:", (stag.by_response||[]).length, "opportunities raw:", (stag.opportunities||[]).length);
  const allResp  = _b2ApplyFilters(stag.by_response   || []).filter(o => (o.days_no_response ?? 999) > _b2RespThreshold);
  const allStage = _b2ApplyFilters(stag.opportunities || []).filter(o => (o.days_stagnant ?? 0) > _b2StageThreshold);
  console.log("[stagnant] after filter:", allResp.length, "resp,", allStage.length, "stage");

  // Populate stage filter with union of stages from both sub-sections
  const stageSelect = document.getElementById("b2-stagnant-filter-stage");
  if (stageSelect) {
    const stages = [...new Set([...allResp, ...allStage].map(o => o.stage).filter(Boolean))].sort();
    const currentVal = stageSelect.value;
    stageSelect.innerHTML = `<option value="">Todas las etapas</option>` +
      stages.map(s => `<option value="${s}" ${s === currentVal ? "selected" : ""}>${s}</option>`).join("");
  }
  const filterStage = stageSelect?.value || "";
  const byResp  = filterStage ? allResp.filter(o => o.stage === filterStage)  : allResp;
  const byStage = filterStage ? allStage.filter(o => o.stage === filterStage) : allStage;

  const stagnantSet = new Set([...byResp, ...byStage].map(o => o.name + o.client));
  const countEl = document.getElementById("b2-stagnant-count");
  if (countEl) countEl.textContent = `${stagnantSet.size} oportunidad${stagnantSet.size !== 1 ? "es" : ""} estancada${stagnantSet.size !== 1 ? "s" : ""}`;

  const respCountEl  = document.getElementById("b2-stagnant-resp-count");
  const stageCountEl = document.getElementById("b2-stagnant-stage-count");
  if (respCountEl)  respCountEl.textContent  = `(${byResp.length})`;
  if (stageCountEl) stageCountEl.textContent = `(${byStage.length})`;

  const thResp =
    `<th class="text-left py-1.5 pr-3 font-medium">Oportunidad</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Cliente</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Vendedor</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Etapa</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Próx. Act.</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Últ. Resp.</th>` +
    `<th class="text-center py-1.5 font-medium">Días sin resp.</th>`;

  const thStage =
    `<th class="text-left py-1.5 pr-3 font-medium">Oportunidad</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Cliente</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Vendedor</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Etapa</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Próx. Act.</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Días estanc.</th>` +
    `<th class="text-center py-1.5 font-medium">Último movim.</th>`;

  writeThead("b2-stagnant-resp-thead",  thResp);
  writeThead("b2-stagnant-stage-thead", thStage);

  function renderResp(arr, tbodyId) {
    const tbody = document.getElementById(tbodyId);
    if (!tbody) return;
    if (!arr.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="text-center py-4 text-slate-500">Sin resultados</td></tr>`;
      return;
    }
    const todayIso = new Date().toISOString().slice(0, 10);
    tbody.innerHTML = arr.map(o => {
      const days    = o.days_no_response;
      const badgeCls = days == null ? "bg-orange-800/40 text-orange-300" :
                       days > 60   ? "bg-red-500/20 text-red-400" :
                       days > 30   ? "bg-orange-500/20 text-orange-400" : "bg-amber-500/20 text-amber-400";
      const daysText = days != null ? `${days}d` : "sin resp.";
      const na = o.next_activity || "";
      const naFmt = na ? na.slice(8,10)+"/"+na.slice(5,7)+"/"+na.slice(2,4) : "—";
      const naColor = na ? (na < todayIso ? "text-red-400" : "text-emerald-400") : "text-slate-600";
      return `<tr class="hover:bg-slate-700/20 transition-colors">
        <td class="py-1.5 pr-3 text-slate-100 text-xs">${fixStr(o.name)}</td>
        <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.client || "")}</td>
        <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.seller || "")}</td>
        <td class="py-1.5 pr-3 text-slate-400 text-xs">${fixStr(o.stage || "")}</td>
        <td class="py-1.5 pr-3 text-center text-xs ${naColor} whitespace-nowrap">${naFmt}</td>
        <td class="py-1.5 pr-3 text-center text-slate-400 text-xs">${o.last_response || "—"}</td>
        <td class="py-1.5 text-center text-xs"><span class="px-1.5 py-0.5 rounded-full ${badgeCls}">${daysText}</span></td>
      </tr>`;
    }).join("");
  }

  function renderStage(arr, tbodyId) {
    const tbody = document.getElementById(tbodyId);
    if (!tbody) return;
    if (!arr.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="text-center py-4 text-slate-500">Sin resultados</td></tr>`;
      return;
    }
    const todayIso = new Date().toISOString().slice(0, 10);
    tbody.innerHTML = arr.map(o => {
      const d = o.days_stagnant;
      const badgeCls = d > 90 ? "bg-red-500/20 text-red-400" :
                       d > 60 ? "bg-orange-500/20 text-orange-400" : "bg-amber-500/20 text-amber-400";
      const na = o.next_activity || "";
      const naFmt = na ? na.slice(8,10)+"/"+na.slice(5,7)+"/"+na.slice(2,4) : "—";
      const naColor = na ? (na < todayIso ? "text-red-400" : "text-emerald-400") : "text-slate-600";
      return `<tr class="hover:bg-slate-700/20 transition-colors">
        <td class="py-1.5 pr-3 text-slate-100 text-xs">${fixStr(o.name)}</td>
        <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.client || "")}</td>
        <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.seller || "")}</td>
        <td class="py-1.5 pr-3 text-slate-400 text-xs">${fixStr(o.stage || "")}</td>
        <td class="py-1.5 pr-3 text-center text-xs ${naColor} whitespace-nowrap">${naFmt}</td>
        <td class="py-1.5 pr-3 text-center text-xs"><span class="px-1.5 py-0.5 rounded-full ${badgeCls}">${d}d</span></td>
        <td class="py-1.5 text-center text-slate-400 text-xs">${o.last_move_date || "—"}</td>
      </tr>`;
    }).join("");
  }

  renderResp(byResp,   "b2-stagnant-resp-body");
  renderStage(byStage, "b2-stagnant-stage-body");
}

// ─────────────────────────────────────────────────────────────────────────────
let _b3MotivosMetric     = "count"; // "count" | "horas"
let _b3MotivoChart       = null;
let _b3SellerChart       = null;
let _b3SellerMetric      = "count"; // "count" | "horas"
let _b3View              = "servicios"; // "servicios" | "licencias"
let _b3Tipo              = "all";       // "all" | "bi" | "nn"
let _b3SuspendedData     = [];

function _b3ApplyFilters(opps) {
  return (opps || []).filter(o => {
    const licOk = _b3View === "licencias" ? o.licencias === true : !o.licencias;
    if (!licOk) return false;
    if (_b3Tipo === "bi") return (o.tipo_opp || "").toLowerCase().includes("base");
    if (_b3Tipo === "nn") return (o.tipo_opp || "").toLowerCase().includes("new") ||
                                 (o.tipo_opp || "").toLowerCase().includes("nuevo");
    return true;
  });
}

function _b3SetView(view) {
  _b3View = view;
  const active   = "px-3 py-1.5 rounded-md text-xs font-medium transition-colors dw-btn-primary";
  const inactive = "px-3 py-1.5 rounded-md text-xs font-medium transition-colors bg-transparent text-slate-400 hover:text-slate-200";
  const bS = document.getElementById("b3-view-btn-servicios");
  const bL = document.getElementById("b3-view-btn-licencias");
  if (bS) bS.setAttribute("class", view === "servicios" ? active : inactive);
  if (bL) bL.setAttribute("class", view === "licencias" ? active : inactive);
  _b3RefreshAll();
}

function _b3SetTipo(tipo) {
  _b3Tipo = tipo;
  const active   = "px-3 py-1.5 rounded-md text-xs font-medium transition-colors dw-btn-primary";
  const inactive = "px-3 py-1.5 rounded-md text-xs font-medium transition-colors bg-transparent text-slate-400 hover:text-slate-200";
  ["all","bi","nn"].forEach(t => {
    const b = document.getElementById(`b3-tipo-btn-${t}`);
    if (b) b.setAttribute("class", t === tipo ? active : inactive);
  });
  _b3RefreshAll();
}

function _b3RefreshAll() {
  _b3PopulateCards();
  // re-render open drill without toggling it closed
  if (_b3DrillType) {
    if (_b3DrillType === "lost") {
      _b3LostMotivoFilter = null;
      const allLost = _b3ApplyFilters((kpiDetailData || {}).lost || []);
      _b3PopulateSellerFilter(allLost);
      const opps = _b3GetLostFiltered();
      _b3RenderDrillBody(opps);
      _b3RenderMotivos(allLost);
      const setEl2 = (id, v) => { const e = document.getElementById(id); if (e) e.textContent = v; };
      setEl2("b3-drill-summary", `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""}`);
    } else {
      const opps = _b3ApplyFilters((kpiDetailData || {})[_b3DrillType] || []);
      if (_b3DrillType === "won") _b3WonOrigenFilter = null;
      _b3RenderDrillBody(opps);
      if (_b3DrillType === "won") _b3RenderWonOrigenChart();
      const setEl2 = (id, v) => { const e = document.getElementById(id); if (e) e.textContent = v; };
      setEl2("b3-drill-summary", `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""}`);
    }
  }
  _b3RenderSellerChart();
  // if suspended panel is open and data is loaded, re-filter
  const panel = document.getElementById("b3-suspended-panel");
  if (panel && !panel.classList.contains("hidden") && _b3SuspendedLoaded) {
    _b3FilterSuspended();
  }
}

function _b3PopulateCards() {
  if (!kpiDetailData && !_b3SummaryData) return;
  const fmt = n => n != null ? fmtNum(n) : "—";

  // Initialize year selector in toggles area on first call
  const yearSelToggle = document.getElementById("b3-drill-year-select");
  if (yearSelToggle && !yearSelToggle.options.length) {
    const curY = new Date().getFullYear();
    for (let y = curY; y >= curY - 5; y--) {
      const opt = document.createElement("option");
      opt.value = y; opt.textContent = y;
      if (y === _b3DrillYear) opt.selected = true;
      yearSelToggle.appendChild(opt);
    }
  }
  if (yearSelToggle) yearSelToggle.value = _b3DrillYear;

  function splitB3(baseId, nn, bi, fmtFn, total = null) {
    const el = document.getElementById(baseId);
    if (!el) return;
    fmtFn = fmtFn || (v => fmtNum(v));
    const parts = [];
    if (nn != null && nn > 0) parts.push(`<span class="text-xs px-1.5 py-0.5 rounded bg-slate-700 text-slate-300">NN: ${fmtFn(nn)}</span>`);
    if (bi != null && bi > 0) parts.push(`<span class="text-xs px-1.5 py-0.5 rounded bg-slate-700 text-slate-300">BI: ${fmtFn(bi)}</span>`);
    const otros = total != null ? total - (nn ?? 0) - (bi ?? 0) : 0;
    if (otros > 0) parts.push(`<span class="text-xs px-1.5 py-0.5 rounded bg-slate-600/60 text-slate-400">Sin clasif.: ${fmtFn(otros)}</span>`);
    el.innerHTML = parts.join("");
  }

  const d = kpiDetailData || {};
  const wonOpps  = _b3ApplyFilters(d.won  || []);
  const lostOpps = _b3ApplyFilters(d.lost || []);

  const wonCount  = wonOpps.length;
  const lostCount = lostOpps.length;
  const wonHours  = wonOpps.reduce((s, o) => s + (o.horas || 0), 0);
  const lostHours = lostOpps.reduce((s, o) => s + (o.horas || 0), 0);

  function countNN(arr) { return arr.filter(o => (o.tipo_opp||"").toLowerCase().includes("new")).length; }
  function countBI(arr) { return arr.filter(o => (o.tipo_opp||"").toLowerCase().includes("base")).length; }
  function horasNN(arr) { return arr.filter(o => (o.tipo_opp||"").toLowerCase().includes("new")).reduce((s,o)=>s+(o.horas||0),0); }
  function horasBI(arr) { return arr.filter(o => (o.tipo_opp||"").toLowerCase().includes("base")).reduce((s,o)=>s+(o.horas||0),0); }

  const setEl2 = (id, v) => { const e = document.getElementById(id); if (e) e.textContent = v; };

  // Ganadas
  setEl2("b3-kpi-won",       fmt(wonCount));
  setEl2("b3-kpi-won-hours", wonHours ? `${fmt(Math.round(wonHours * 10)/10)} hs` : "");
  if (_b3Tipo === "all") {
    splitB3("b3-kpi-won-split",       countNN(wonOpps),  countBI(wonOpps),  null,                                     wonCount);
    splitB3("b3-kpi-won-hours-split", horasNN(wonOpps),  horasBI(wonOpps),  v => `${fmtNum(Math.round(v*10)/10)} hs`, wonHours);
  } else {
    const ws = document.getElementById("b3-kpi-won-split"); if (ws) ws.innerHTML = "";
    const wh = document.getElementById("b3-kpi-won-hours-split"); if (wh) wh.innerHTML = "";
  }
  const hsLicWon = wonOpps.filter(o => o.licencias === true).reduce((s,o) => s + (o.horas||0), 0);
  _renderWonAnnualBadges(horasNN(wonOpps), horasBI(wonOpps), hsLicWon, _b3View, _b3Tipo, "b3-kpi-won-nn-badge", wonHours);

  // Perdidas
  setEl2("b3-kpi-lost",       fmt(lostCount));
  setEl2("b3-kpi-lost-hours", lostHours ? `${fmt(Math.round(lostHours * 10)/10)} hs` : "");
  if (_b3Tipo === "all") {
    splitB3("b3-kpi-lost-split",       countNN(lostOpps),  countBI(lostOpps),  null,                                     lostCount);
    splitB3("b3-kpi-lost-hours-split", horasNN(lostOpps),  horasBI(lostOpps),  v => `${fmtNum(Math.round(v*10)/10)} hs`, lostHours);
  } else {
    const ls = document.getElementById("b3-kpi-lost-split"); if (ls) ls.innerHTML = "";
    const lh = document.getElementById("b3-kpi-lost-hours-split"); if (lh) lh.innerHTML = "";
  }

  // Suspendidas — usa summary data (real count from backend) + _b3SuspendedData si ya cargó
  let suspCount = 0, suspHours = 0;
  if (_b3SuspendedData.length > 0) {
    // already loaded: filter by view/tipo
    const filtSusp = _b3SuspendedData.filter(o => {
      const licOk = _b3View === "licencias" ? o.licencias === true : !o.licencias;
      if (!licOk) return false;
      if (_b3Tipo === "bi") return (o.tipo_opp || "").toLowerCase().includes("base");
      if (_b3Tipo === "nn") return (o.tipo_opp || "").toLowerCase().includes("new") ||
                                   (o.tipo_opp || "").toLowerCase().includes("nuevo");
      return true;
    });
    suspCount = filtSusp.length;
    suspHours = filtSusp.reduce((s, o) => s + (o.horas || 0), 0);
  } else if (_b3SummaryData) {
    // fall back to summary: pick correct bucket
    if (_b3View === "licencias") {
      suspCount = _b3Tipo === "nn" ? (_b3SummaryData.suspended_nn || 0)
                : _b3Tipo === "bi" ? (_b3SummaryData.suspended_bi || 0)
                : (_b3SummaryData.suspended || 0);
      suspHours = _b3Tipo === "nn" ? (_b3SummaryData.suspended_hours_nn || 0)
                : _b3Tipo === "bi" ? (_b3SummaryData.suspended_hours_bi || 0)
                : (_b3SummaryData.suspended_hours || 0);
    } else {
      suspCount = _b3Tipo === "nn" ? (_b3SummaryData.suspended_nn || 0)
                : _b3Tipo === "bi" ? (_b3SummaryData.suspended_bi || 0)
                : (_b3SummaryData.suspended || 0);
      suspHours = _b3Tipo === "nn" ? (_b3SummaryData.suspended_hours_nn || 0)
                : _b3Tipo === "bi" ? (_b3SummaryData.suspended_hours_bi || 0)
                : (_b3SummaryData.suspended_hours || 0);
    }
  }
  setEl2("b3-kpi-suspended",       fmt(suspCount));
  setEl2("b3-kpi-suspended-hours", suspHours ? `${fmt(Math.round(suspHours * 10)/10)} hs` : "");

  // Suspendidas NN/BI split badges
  if (_b3Tipo === "all") {
    let suspNN = 0, suspBI = 0, suspHorasNN = 0, suspHorasBI = 0;
    if (_b3SuspendedData.length > 0) {
      const filtSuspAll = _b3SuspendedData.filter(o =>
        _b3View === "licencias" ? o.licencias === true : !o.licencias
      );
      suspNN       = filtSuspAll.filter(o => (o.tipo_opp||"").toLowerCase().includes("new")).length;
      suspBI       = filtSuspAll.filter(o => (o.tipo_opp||"").toLowerCase().includes("base")).length;
      suspHorasNN  = filtSuspAll.filter(o => (o.tipo_opp||"").toLowerCase().includes("new")).reduce((s,o)=>s+(o.horas||0),0);
      suspHorasBI  = filtSuspAll.filter(o => (o.tipo_opp||"").toLowerCase().includes("base")).reduce((s,o)=>s+(o.horas||0),0);
    } else if (_b3SummaryData) {
      suspNN      = _b3SummaryData.suspended_nn      || 0;
      suspBI      = _b3SummaryData.suspended_bi      || 0;
      suspHorasNN = _b3SummaryData.suspended_hours_nn || 0;
      suspHorasBI = _b3SummaryData.suspended_hours_bi || 0;
    }
    splitB3("b3-kpi-suspended-split",       suspNN, suspBI, null,                                     suspCount);
    splitB3("b3-kpi-suspended-hours-split", suspHorasNN, suspHorasBI, v => `${fmtNum(Math.round(v*10)/10)} hs`, suspHours);
  } else {
    const ss = document.getElementById("b3-kpi-suspended-split");       if (ss) ss.innerHTML = "";
    const sh = document.getElementById("b3-kpi-suspended-hours-split"); if (sh) sh.innerHTML = "";
  }

  // Conversión: sin susp = won/(won+lost)*100, con susp = won/(won+lost+susp)*100
  const convBase = wonCount + lostCount;
  const convWithSusp = convBase + suspCount;
  const convSin = convBase > 0 ? Math.round(wonCount / convBase * 1000) / 10 : null;
  const convCon = convWithSusp > 0 ? Math.round(wonCount / convWithSusp * 1000) / 10 : null;
  setEl2("b3-kpi-conv-sin", convSin != null ? `${convSin}%` : "—");
  setEl2("b3-kpi-conv-con", convCon != null ? `${convCon}%` : "—");

  // Update collapsed summary
  const sumEl = document.getElementById("analisis-b3-summary");
  if (sumEl) sumEl.textContent = `${fmtNum(wonCount)} gan · ${fmtNum(lostCount)} perd · ${fmtNum(suspCount)} susp · ${convSin != null ? convSin + '%' : '—'} conv.`;
}

// ── Helpers to highlight the active card ──────────────────────────
function _b3SetActiveCard(type) {
  ["won","lost"].forEach(t => {
    const card = document.getElementById(`b3-card-${t}`);
    if (!card) return;
    if (t === type) {
      card.classList.add("ring-1");
      card.classList.add(t === "won" ? "ring-emerald-400" : "ring-red-400");
    } else {
      card.classList.remove("ring-1","ring-emerald-400","ring-red-400");
    }
  });
}

function _b3ClearActiveCards() {
  ["won","lost"].forEach(t => {
    const card = document.getElementById(`b3-card-${t}`);
    if (card) card.classList.remove("ring-1","ring-emerald-400","ring-red-400");
  });
}

function _b3ToggleDrill(type) {
  if (!kpiDetailData) return;

  // If this type is already open → close it
  if (_b3DrillType === type) {
    _b3CloseDrill();
    return;
  }

  // Close suspended panel if open
  const suspPanelCheck = document.getElementById("b3-suspended-panel");
  if (suspPanelCheck && !suspPanelCheck.classList.contains("hidden")) {
    suspPanelCheck.classList.add("hidden");
    const sc = document.getElementById("b3-card-suspended");
    if (sc) { sc.classList.remove("ring-1","ring-amber-400"); }
  }

  // Otherwise open (replaces whatever was open)
  _b3DrillType = type;
  _b3DrillExpandedQ.clear();
  _b3DrillExpandedM.clear();

  const labels = { won: "Ganadas", lost: "Perdidas" };
  const opps   = _b3ApplyFilters(kpiDetailData[type] || []);

  const setEl2 = (id, v) => { const e = document.getElementById(id); if (e) e.textContent = v; };
  setEl2("b3-drill-title",   `${labels[type] || type} ${_b3DrillYear}`);
  setEl2("b3-drill-summary", `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""}`);

  // Sync year selector value
  const yearSel = document.getElementById("b3-drill-year-select");
  if (yearSel) yearSel.value = _b3DrillYear;

  // Motivos panel + seller filter (solo lost)
  const motivosWrap   = document.getElementById("b3-drill-motivos-wrap");
  const sellerWrap    = document.getElementById("b3-drill-seller-filter-wrap");
  const origenWrap    = document.getElementById("b3-drill-origen-wrap");
  if (motivosWrap) motivosWrap.classList.toggle("hidden", type !== "lost");
  if (sellerWrap)  sellerWrap.classList.toggle("hidden",  type !== "lost");
  if (origenWrap)  origenWrap.classList.toggle("hidden",  type !== "won");

  if (type === "lost") {
    _b3LostMotivoFilter = null;
    _b3PopulateSellerFilter(opps);
  }
  if (type === "won") {
    _b3WonOrigenFilter = null;
  }

  _b3SetActiveCard(type);
  _b3RenderDrillBody(opps);
  if (type === "lost") _b3RenderMotivos(opps);
  if (type === "won")  _b3RenderWonOrigenChart();

  const section = document.getElementById("b3-drill-section");
  if (section) {
    section.classList.remove("hidden");
    section.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
}

function _b3CloseDrill() {
  const section = document.getElementById("b3-drill-section");
  if (section) section.classList.add("hidden");
  _b3ClearActiveCards();
  _b3DrillType = null;
}

async function _b3ChangeDrillYear(year) {
  _b3DrillYear = parseInt(year);
  try {
    const data = await fetch(`${API_BASE}/crm/kpi-detail?tag_id=${globalTagId}&year=${_b3DrillYear}`)
      .then(r => r.ok ? r.json() : null);
    if (data) {
      kpiDetailData = { ...kpiDetailData, ...data, year: _b3DrillYear };
      _b3PopulateCards();
      if (_b3DrillType) {
        if (_b3DrillType === "lost") {
          _b3LostMotivoFilter = null;
          const allLost = _b3ApplyFilters(kpiDetailData.lost || []);
          _b3PopulateSellerFilter(allLost);
          const opps = _b3GetLostFiltered();
          _b3RenderDrillBody(opps);
          _b3RenderMotivos(allLost);
          const setEl2 = (id, v) => { const e = document.getElementById(id); if (e) e.textContent = v; };
          setEl2("b3-drill-summary", `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""}`);
        } else {
          const opps = _b3ApplyFilters(kpiDetailData[_b3DrillType] || []);
          if (_b3DrillType === "won") { _b3WonOrigenFilter = null; _b3RenderWonOrigenChart(); }
          _b3RenderDrillBody(opps);
          const setEl2 = (id, v) => { const e = document.getElementById(id); if (e) e.textContent = v; };
          setEl2("b3-drill-summary", `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""}`);
        }
      }
    }
  } catch (_) {}
}

function _b3RenderDrillBody(opps) {
  const tbody  = document.getElementById("b3-drill-body");
  const thead  = document.getElementById("b3-drill-thead");
  if (!tbody || !thead) return;

  const isLost   = _b3DrillType === "lost";
  const isWon    = _b3DrillType === "won";
  const isLic    = _b3View === "licencias";
  const metricLbl = isLic ? "Importe" : "Horas";
  const hColor   = _b3DrillType === "won" ? "text-emerald-400" : _b3DrillType === "lost" ? "text-red-400" : "text-amber-400";

  const fmtMetric = (o) => isLic
    ? (o.ingreso ? "$" + fmtNum(Math.round(o.ingreso)) : "—")
    : (o.horas   ? fmtNum(Math.round(o.horas * 10) / 10) : "—");
  const sumMetric = (arr) => isLic
    ? arr.reduce((s, o) => s + (o.ingreso || 0), 0)
    : arr.reduce((s, o) => s + (o.horas   || 0), 0);
  const fmtSum = (v) => isLic
    ? (v ? "$" + fmtNum(Math.round(v)) : "—")
    : (v ? fmtNum(Math.round(v * 10) / 10) : "—");

  const fmtDC = (dc) => dc ? dc.slice(8,10)+"/"+dc.slice(5,7)+"/"+dc.slice(2,4) : "—";

  // Headers
  const thContent =
    `<th class="py-1.5 pr-2 w-5 font-medium"></th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Q / Mes / Oportunidad</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Cliente</th>` +
    (isWon ? `<th class="text-left py-1.5 pr-3 font-medium">Vendedor</th>` : "") +
    (isWon ? `<th class="text-left py-1.5 pr-3 font-medium">Origen</th>` : "") +
    `<th class="text-center py-1.5 pr-3 font-medium">Cant.</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Fecha</th>` +
    `<th class="text-center py-1.5 font-medium">${metricLbl}</th>` +
    (isLost ? `<th class="text-left py-1.5 pl-3 font-medium">Motivo</th>` : "");
  writeThead("b3-drill-thead", thContent);

  // Group by Q → Month
  const byQ = {};
  for (const o of opps) {
    const m = o.month || "Sin fecha"; // "YYYY-MM"
    let q = "Sin fecha";
    if (m !== "Sin fecha") {
      const mo = parseInt(m.split("-")[1]);
      const yr = m.split("-")[0];
      q = `${yr}-Q${Math.ceil(mo / 3)}`;
    }
    if (!byQ[q]) byQ[q] = {};
    if (!byQ[q][m]) byQ[q][m] = [];
    byQ[q][m].push(o);
  }

  const qs = Object.keys(byQ).sort((a, b) => {
    if (a === "Sin fecha") return 1;
    if (b === "Sin fecha") return -1;
    return b.localeCompare(a);
  });

  const rows = [];
  let grandCount = 0, grandMetric = 0;

  for (const q of qs) {
    const months    = byQ[q];
    const qOpps     = Object.values(months).flat();
    const qCount    = qOpps.length;
    const qMetric   = sumMetric(qOpps);
    const qExpanded = _b3DrillExpandedQ.has(q);
    grandCount += qCount; grandMetric += qMetric;

    const qLabel = q === "Sin fecha" ? "Sin fecha" : (() => {
      const [yr, qt] = q.split("-");
      return `${qt} ${yr}`;
    })();

    rows.push(`
      <tr class="bg-slate-800/60 hover:bg-slate-700/40 cursor-pointer transition-colors"
          onclick="_b3ToggleQ('${q}')">
        <td class="py-2 pr-2 text-center text-slate-500 select-none text-xs">${qExpanded ? "▼" : "▶"}</td>
        <td class="py-2 pr-3 text-slate-100 font-bold text-xs uppercase tracking-wide">${qLabel}</td>
        <td class="py-2 pr-3 text-slate-500 text-xs"></td>
        ${isWon ? `<td class="py-2 pr-3 text-slate-500 text-xs"></td>` : ""}
        ${isWon ? `<td class="py-2 pr-3 text-slate-500 text-xs"></td>` : ""}
        <td class="py-2 pr-3 text-center ${hColor} font-bold text-xs">${fmtNum(qCount)}</td>
        <td class="py-2 pr-3 text-center text-slate-500 text-xs"></td>
        <td class="py-2 text-center ${hColor} font-bold text-xs">${fmtSum(qMetric)}</td>
        ${isLost ? `<td></td>` : ""}
      </tr>`);

    if (qExpanded) {
      const mKeys = Object.keys(months).sort((a, b) => {
        if (a === "Sin fecha") return 1;
        if (b === "Sin fecha") return -1;
        return b.localeCompare(a);
      });
      for (const m of mKeys) {
        const mOpps     = months[m];
        const mCount    = mOpps.length;
        const mMetric   = sumMetric(mOpps);
        const mExpanded = _b3DrillExpandedM.has(q + ":" + m);
        const mLabel    = m === "Sin fecha" ? "Sin fecha" : fmtMonthLabel(m);

        rows.push(`
          <tr class="bg-slate-800/30 hover:bg-slate-700/30 cursor-pointer transition-colors"
              onclick="_b3ToggleM('${q}', '${m}')">
            <td class="py-1.5 pr-2 text-center text-slate-500 select-none text-xs"></td>
            <td class="py-1.5 pr-3 text-slate-200 font-semibold text-xs pl-4">
              <span class="text-slate-500 mr-1">${mExpanded ? "▼" : "▶"}</span>${mLabel}
              <span class="text-slate-500 font-normal">(${mCount})</span>
            </td>
            <td class="py-1.5 pr-3 text-slate-500 text-xs"></td>
            ${isWon ? `<td class="py-1.5 pr-3 text-slate-500 text-xs"></td>` : ""}
            ${isWon ? `<td class="py-1.5 pr-3 text-slate-500 text-xs"></td>` : ""}
            <td class="py-1.5 pr-3 text-center ${hColor} font-semibold text-xs">${fmtNum(mCount)}</td>
            <td class="py-1.5 pr-3 text-center text-slate-500 text-xs"></td>
            <td class="py-1.5 text-center ${hColor} font-semibold text-xs">${fmtSum(mMetric)}</td>
            ${isLost ? `<td></td>` : ""}
          </tr>`);

        if (mExpanded) {
          for (const o of mOpps) {
            rows.push(`
              <tr class="hover:bg-slate-700/20 transition-colors">
                <td class="py-1.5 pr-2"></td>
                <td class="py-1.5 pr-3 text-slate-100 text-xs pl-8">${fixStr(o.name)}</td>
                <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.client || o.partner || "")}</td>
                ${isWon ? `<td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.seller || "")}</td>` : ""}
                ${isWon ? `<td class="py-1.5 pr-3 text-slate-400 text-xs">${fixStr(o.origen || "")}</td>` : ""}
                <td class="py-1.5 pr-3 text-center text-slate-400 text-xs">1</td>
                <td class="py-1.5 pr-3 text-center text-slate-400 text-xs whitespace-nowrap">${fmtDC(o.date_closed)}</td>
                <td class="py-1.5 text-center text-slate-300 text-xs">${fmtMetric(o)}</td>
                ${isLost ? `<td class="py-1.5 text-slate-400 text-xs pl-3">${fixStr(o.motivo) || "—"}</td>` : ""}
              </tr>`);
          }
        }
      }
    }
  }

  rows.push(`
    <tr class="bg-slate-800/60 text-xs border-t border-slate-600">
      <td colspan="2" class="py-1.5 pr-3 text-slate-300 font-semibold">Total (${grandCount})</td>
      <td></td>
      ${isWon ? `<td></td>` : ""}
      ${isWon ? `<td></td>` : ""}
      <td class="py-1.5 pr-3 text-center ${hColor} font-bold">${fmtNum(grandCount)}</td>
      <td></td>
      <td class="py-1.5 text-center ${hColor} font-bold">${fmtSum(grandMetric)}</td>
      ${isLost ? `<td></td>` : ""}
    </tr>`);

  tbody.innerHTML = rows.join("");
}

function _b3GetDrillOpps() {
  if (_b3DrillType === "lost") return _b3GetLostFiltered();
  if (_b3DrillType === "won")  return _b3GetWonFiltered();
  return _b3ApplyFilters((kpiDetailData || {})[_b3DrillType] || []);
}

function _b3ToggleQ(q) {
  if (_b3DrillExpandedQ.has(q)) _b3DrillExpandedQ.delete(q);
  else _b3DrillExpandedQ.add(q);
  _b3RenderDrillBody(_b3GetDrillOpps());
}

function _b3ToggleM(q, m) {
  const key = q + ":" + m;
  if (_b3DrillExpandedM.has(key)) _b3DrillExpandedM.delete(key);
  else _b3DrillExpandedM.add(key);
  _b3RenderDrillBody(_b3GetDrillOpps());
}

function _b3SetMotivosMetric(metric) {
  _b3MotivosMetric = metric;
  const btnC = document.getElementById("b3-motivos-btn-count");
  const btnH = document.getElementById("b3-motivos-btn-horas");
  const active   = "px-2 py-0.5 rounded text-xs font-medium dw-btn-primary";
  const inactive = "px-2 py-0.5 rounded text-xs font-medium bg-transparent text-slate-400 hover:text-slate-200";
  if (btnC) btnC.setAttribute("class", metric === "count" ? active : inactive);
  if (btnH) btnH.setAttribute("class", metric === "horas" ? active : inactive);
  _b3ApplyLostFilters();
}

let _b3LostMotivoFilter = null; // motivo seleccionado para filtrar tabla

function _b3PopulateSellerFilter(opps) {
  const sel = document.getElementById("b3-drill-seller-filter");
  if (!sel) return;
  const sellers = [...new Set(opps.map(o => o.seller || "Sin vendedor"))].sort();
  sel.innerHTML = `<option value="">Todos</option>` +
    sellers.map(s => `<option value="${s}">${fixStr(s)}</option>`).join("");
  sel.value = "";
}

function _b3GetLostFiltered() {
  if (!kpiDetailData) return [];
  let opps = _b3ApplyFilters(kpiDetailData.lost || []);
  const seller = document.getElementById("b3-drill-seller-filter")?.value || "";
  if (seller) opps = opps.filter(o => (o.seller || "Sin vendedor") === seller);
  if (_b3LostMotivoFilter) opps = opps.filter(o => (o.motivo || "Sin motivo") === _b3LostMotivoFilter);
  return opps;
}

function _b3ApplyLostFilters() {
  const opps = _b3GetLostFiltered();
  const setEl = (id, v) => { const e = document.getElementById(id); if (e) e.textContent = v; };
  setEl("b3-drill-summary", `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""}`);
  _b3RenderDrillBody(opps);
  // Actualizar motivos con el subconjunto filtrado solo por vendedor (no por motivo, para no ocultar barras)
  let oppsForMotivos = _b3ApplyFilters(kpiDetailData.lost || []);
  const seller = document.getElementById("b3-drill-seller-filter")?.value || "";
  if (seller) oppsForMotivos = oppsForMotivos.filter(o => (o.seller || "Sin vendedor") === seller);
  _b3RenderMotivos(oppsForMotivos);
}

function _b3ClearMotivoFilter() {
  _b3LostMotivoFilter = null;
  const hint = document.getElementById("b3-motivos-filter-hint");
  if (hint) hint.classList.add("hidden");
  _b3ApplyLostFilters();
}

// ── Gráfico origen ganadas (en el drill de ganadas) ───────────────
let _b3WonOrigenMetric = "count";
let _b3WonOrigenFilter = null;
let _b3WonOrigenChart  = null;

function _b3SetWonOrigenMetric(metric) {
  _b3WonOrigenMetric = metric;
  const active   = "px-2 py-0.5 rounded text-xs font-medium dw-btn-primary";
  const inactive = "px-2 py-0.5 rounded text-xs font-medium bg-transparent text-slate-400 hover:text-slate-200";
  document.getElementById("b3-won-origen-btn-count")?.setAttribute("class", metric === "count" ? active : inactive);
  document.getElementById("b3-won-origen-btn-horas")?.setAttribute("class", metric === "horas" ? active : inactive);
  _b3RenderWonOrigenChart();
}

function _b3RenderWonOrigenChart() {
  const canvas = document.getElementById("b3-won-origen-chart");
  if (!canvas || !kpiDetailData) return;

  const isBI = _b3Tipo === "bi";
  const titleEl = document.getElementById("b3-drill-origen-title");
  if (titleEl) titleEl.textContent = isBI ? "Por vendedor" : "Por origen";

  const wonOpps = _b3ApplyFilters(kpiDetailData.won || []);
  const map = {};
  wonOpps.forEach(o => {
    const key = isBI ? (o.seller || "Sin vendedor") : (o.origen || "Sin origen");
    if (!map[key]) map[key] = { count: 0, horas: 0, opps: [] };
    map[key].count++;
    map[key].horas += (o.horas || 0);
    map[key].opps.push(o);
  });

  const entries = Object.entries(map).sort((a, b) =>
    _b3WonOrigenMetric === "horas" ? b[1].horas - a[1].horas : b[1].count - a[1].count
  );
  const labels = entries.map(([k]) => fixStr(k));
  const vals   = _b3WonOrigenMetric === "horas"
    ? entries.map(([, v]) => Math.round(v.horas * 10) / 10)
    : entries.map(([, v]) => v.count);
  const oppsByLabel = {};
  entries.forEach(([k, v]) => { oppsByLabel[fixStr(k)] = v.opps; });

  if (_b3WonOrigenChart) { _b3WonOrigenChart.destroy(); _b3WonOrigenChart = null; }
  if (!vals.length) return;

  const palette = [
    "rgba(52,211,153,0.7)","rgba(99,102,241,0.7)","rgba(168,85,247,0.7)",
    "rgba(251,146,60,0.7)","rgba(96,165,250,0.7)","rgba(250,204,21,0.7)",
    "rgba(45,212,191,0.7)","rgba(248,113,113,0.7)","rgba(236,72,153,0.7)",
  ];
  const baseColors   = labels.map((_, i) => palette[i % palette.length]);
  const bgColors     = _b3WonOrigenFilter
    ? labels.map((lbl, i) => lbl === _b3WonOrigenFilter ? baseColors[i] : baseColors[i].replace("0.7","0.2"))
    : baseColors;
  const bdrColors    = baseColors.map(c => c.replace("0.7","1"));
  const bdrWidths    = labels.map(lbl => _b3WonOrigenFilter && lbl === _b3WonOrigenFilter ? 3 : 1);

  _b3WonOrigenChart = new Chart(canvas.getContext("2d"), {
    type: "bar",
    data: {
      labels,
      datasets: [{ data: vals, backgroundColor: bgColors,
        borderColor: bdrColors, borderWidth: bdrWidths, borderRadius: 3 }]
    },
    options: {
      animation: false,
      indexAxis: "y", responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { ticks: { color: "#94a3b8", font: { size: 10 } }, grid: { color: "#1e2433" } },
        y: { ticks: { color: "#cbd5e1", font: { size: 10 } }, grid: { display: false } }
      },
      onClick(evt, elements) {
        if (!elements.length) return;
        const lbl = labels[elements[0].index];
        if (_b3WonOrigenFilter === lbl) {
          _b3ClearWonOrigenFilter();
        } else {
          _b3WonOrigenFilter = lbl;
          document.getElementById("b3-won-origen-filter-hint")?.classList.remove("hidden");
          _b3ApplyWonFilters();
        }
      }
    }
  });
}

function _b3GetWonFiltered() {
  if (!kpiDetailData) return [];
  let opps = _b3ApplyFilters(kpiDetailData.won || []);
  if (!_b3WonOrigenFilter) return opps;
  const isBI = _b3Tipo === "bi";
  return opps.filter(o => {
    const key = isBI ? (o.seller || "Sin vendedor") : (o.origen || "Sin origen");
    return fixStr(key) === _b3WonOrigenFilter;
  });
}

function _b3ApplyWonFilters() {
  const opps = _b3GetWonFiltered();
  const setEl = (id, v) => { const e = document.getElementById(id); if (e) e.textContent = v; };
  setEl("b3-drill-summary", `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""}`);
  _b3RenderDrillBody(opps);
  _b3RenderWonOrigenChart();
}

function _b3ClearWonOrigenFilter() {
  _b3WonOrigenFilter = null;
  document.getElementById("b3-won-origen-filter-hint")?.classList.add("hidden");
  const opps = _b3ApplyFilters(kpiDetailData?.won || []);
  const setEl = (id, v) => { const e = document.getElementById(id); if (e) e.textContent = v; };
  setEl("b3-drill-summary", `${opps.length} oportunidad${opps.length !== 1 ? "es" : ""}`);
  _b3RenderDrillBody(opps);
  _b3RenderWonOrigenChart();
}

function _b3WonOrigenFullscreen() {
  if (!kpiDetailData) return;
  const isBI  = _b3Tipo === "bi";
  const label = isBI ? "Por vendedor" : "Por origen";
  const title = `Ganadas ${label} — ${_b3WonOrigenMetric === "horas" ? "Horas" : "Cantidad"}`;
  window._fsChartParams = { _wonOrigenFs: true, _wonOrigenTitle: title };
  fsOpen(title, (bodyEl) => {
    bodyEl.innerHTML = `<div class="relative w-full" style="height:calc(100vh - 100px)"><canvas id="b3-won-origen-chart-fs"></canvas></div>`;
    const savedMetric = _b3WonOrigenMetric;
    const savedChart  = _b3WonOrigenChart;
    _b3WonOrigenChart = null;
    const canvas = document.getElementById("b3-won-origen-chart-fs");
    // Render with same logic but different canvas
    if (canvas && kpiDetailData) {
      const wonOpps = _b3ApplyFilters(kpiDetailData.won || []);
      const isBI2 = _b3Tipo === "bi";
      const map = {};
      wonOpps.forEach(o => {
        const key = isBI2 ? (o.seller || "Sin vendedor") : (o.origen || "Sin origen");
        if (!map[key]) map[key] = { count: 0, horas: 0 };
        map[key].count++; map[key].horas += (o.horas || 0);
      });
      const entries = Object.entries(map).sort((a,b) =>
        savedMetric === "horas" ? b[1].horas - a[1].horas : b[1].count - a[1].count);
      const labels = entries.map(([k]) => fixStr(k));
      const vals   = savedMetric === "horas"
        ? entries.map(([,v]) => Math.round(v.horas*10)/10)
        : entries.map(([,v]) => v.count);
      const palette = ["rgba(52,211,153,0.7)","rgba(99,102,241,0.7)","rgba(168,85,247,0.7)","rgba(251,146,60,0.7)","rgba(96,165,250,0.7)","rgba(250,204,21,0.7)"];
      new Chart(canvas.getContext("2d"), {
        type: "bar",
        data: { labels, datasets: [{ data: vals,
          backgroundColor: labels.map((_,i) => palette[i%palette.length]),
          borderWidth:1, borderRadius:3 }] },
        options: { indexAxis:"y", responsive:true, maintainAspectRatio:false,
          plugins:{legend:{display:false}},
          scales:{x:{ticks:{color:"#94a3b8",font:{size:10}},grid:{color:"#1e2433"}},
                  y:{ticks:{color:"#cbd5e1",font:{size:10}},grid:{display:false}}} }
      });
    }
    _b3WonOrigenChart = savedChart;
  });
}

function _b3MotivosFullscreen() {
  let opps = _b3ApplyFilters(kpiDetailData?.lost || []);
  const seller = document.getElementById("b3-drill-seller-filter")?.value || "";
  if (seller) opps = opps.filter(o => (o.seller || "Sin vendedor") === seller);
  const title = `Motivos de pérdida — ${_b3MotivosMetric === "horas" ? "Horas" : "Cantidad"}`;
  window._fsChartParams = { _motivosFs: true, _motivosTitle: title, _motivosOpps: opps };
  fsOpen(title, (bodyEl) => {
    bodyEl.innerHTML = `<div class="relative w-full" style="height:calc(100vh - 100px)"><canvas id="b3-motivos-chart-fs"></canvas></div>`;
    _b3RenderMotivosCanvas("b3-motivos-chart-fs", opps);
  });
}

function _b3RenderMotivos(opps, canvasId) {
  _b3RenderMotivosCanvas(canvasId || "b3-motivos-chart", opps);
}

function _b3RenderMotivosCanvas(canvasId, opps) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;

  const map = {};
  opps.forEach(o => {
    const m = o.motivo || "Sin motivo";
    if (!map[m]) map[m] = { count: 0, horas: 0, opps: [] };
    map[m].count++;
    map[m].horas += (o.horas || 0);
    map[m].opps.push(o);
  });

  const entries = Object.entries(map).sort((a, b) => b[1].count - a[1].count);
  const labels  = entries.map(([k]) => fixStr(k));
  const vals    = _b3MotivosMetric === "horas"
    ? entries.map(([, v]) => Math.round(v.horas * 10) / 10)
    : entries.map(([, v]) => v.count);
  const oppsByMotivo = {};
  entries.forEach(([k, v]) => { oppsByMotivo[fixStr(k)] = v.opps; });

  // Solo destruir el chart principal
  if (canvasId === "b3-motivos-chart") {
    if (_b3MotivoChart) { _b3MotivoChart.destroy(); _b3MotivoChart = null; }
  }

  const borderWidths = labels.map(lbl =>
    _b3LostMotivoFilter && lbl === _b3LostMotivoFilter ? 3 : 1
  );
  const borderColors = labels.map(lbl =>
    _b3LostMotivoFilter && lbl === _b3LostMotivoFilter
      ? "rgba(248, 113, 113, 1)"
      : "rgba(248, 113, 113, 0.6)"
  );
  const bgColorsMot = _b3LostMotivoFilter
    ? labels.map(lbl => lbl === _b3LostMotivoFilter ? "rgba(248, 113, 113, 0.8)" : "rgba(248, 113, 113, 0.2)")
    : labels.map(() => "rgba(248, 113, 113, 0.7)");

  const chart = new Chart(canvas.getContext("2d"), {
    type: "bar",
    data: {
      labels,
      datasets: [{
        label: _b3MotivosMetric === "horas" ? "Horas" : "Cantidad",
        data:  vals,
        backgroundColor: bgColorsMot,
        borderColor: borderColors,
        borderWidth: borderWidths,
        borderRadius: 3,
      }]
    },
    options: {
      animation: false,
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { ticks: { color: "#94a3b8", font: { size: 10 } }, grid: { color: "#334155" } },
        y: { ticks: { color: "#cbd5e1", font: { size: 10 } }, grid: { display: false } }
      },
      onClick(evt, elements) {
        if (!elements.length || canvasId !== "b3-motivos-chart") return;
        const lbl = labels[elements[0].index];
        if (_b3LostMotivoFilter === lbl) {
          _b3ClearMotivoFilter();
        } else {
          _b3LostMotivoFilter = lbl;
          const hint = document.getElementById("b3-motivos-filter-hint");
          if (hint) hint.classList.remove("hidden");
          _b3ApplyLostFilters();
        }
      }
    }
  });

  if (canvasId === "b3-motivos-chart") _b3MotivoChart = chart;
}

// ── Suspendidas (toggle + carga lazy) ─────────────────────────────
let _b3SuspendedLoaded = false;

function _b3ToggleSuspended() {
  const panel = document.getElementById("b3-suspended-panel");
  if (!panel) return;
  const wasHidden = panel.classList.contains("hidden");

  // Close the won/lost drill if open
  if (wasHidden) _b3CloseDrill();

  panel.classList.toggle("hidden");

  // Highlight / unhighlight the suspended card
  const card = document.getElementById("b3-card-suspended");
  if (card) card.classList.toggle("ring-1", wasHidden);
  if (card) card.classList.toggle("ring-amber-400", wasHidden);

  if (wasHidden && !_b3SuspendedLoaded) {
    _b3LoadSuspended();
  }
}

async function _b3LoadSuspended() {
  const tbody = document.getElementById("b3-suspended-body");
  if (!tbody) return;
  if (!suspendedStageIds.length) {
    tbody.innerHTML = `<tr><td colspan="12" class="text-center py-4 text-slate-500">No se encontró etapa Suspendido</td></tr>`;
    return;
  }
  tbody.innerHTML = `<tr><td colspan="12" class="text-center py-4 text-slate-500">Cargando…</td></tr>`;
  try {
    const url  = `${API_BASE}/crm/relevamiento?stage_id=0&stage_ids=${suspendedStageIds.join(",")}&tag_id=${globalTagId}`;
    const res  = await fetch(url);
    if (!res.ok) throw new Error("fetch failed");
    const data = await res.json();
    _b3SuspendedData   = data.opportunities || [];
    _b3SuspendedLoaded = true;

    const sel = document.getElementById("b3-suspended-seller");
    if (sel) {
      const cur     = sel.value;
      const sellers = [...new Set(_b3SuspendedData.map(o => o.seller).filter(Boolean))].sort();
      sel.innerHTML = `<option value="">Todos los vendedores</option>` +
        sellers.map(s => `<option value="${s}" ${s === cur ? "selected" : ""}>${fixStr(s)}</option>`).join("");
    }
    // refresh the card count now that we have real data
    _b3PopulateCards();
    _b3FilterSuspended();
  } catch (_) {
    if (tbody) tbody.innerHTML = `<tr><td colspan="12" class="text-center py-4 text-red-400">Error al cargar</td></tr>`;
  }
}

function _b3FilterSuspended() {
  const seller = document.getElementById("b3-suspended-seller")?.value || "";
  let filtered = _b3SuspendedData.filter(o => {
    if (seller && o.seller !== seller) return false;
    const licOk = _b3View === "licencias" ? o.licencias === true : !o.licencias;
    if (!licOk) return false;
    if (_b3Tipo === "bi") return (o.tipo_opp || "").toLowerCase().includes("base");
    if (_b3Tipo === "nn") return (o.tipo_opp || "").toLowerCase().includes("new") ||
                                 (o.tipo_opp || "").toLowerCase().includes("nuevo");
    return true;
  });
  const countEl = document.getElementById("b3-suspended-count");
  if (countEl) countEl.textContent = `${filtered.length} oportunidad${filtered.length !== 1 ? "es" : ""} suspendida${filtered.length !== 1 ? "s" : ""}`;
  _b3RenderSuspendedTable(filtered);
}

function _b3RenderSuspendedTable(opps) {
  const tbody = document.getElementById("b3-suspended-body");
  const thContent =
    makeSortTh("b3-suspended-body", "name",          "left",   "Oportunidad") +
    makeSortTh("b3-suspended-body", "client",        "left",   "Cliente") +
    makeSortTh("b3-suspended-body", "seller",        "left",   "Vendedor") +
    `<th class="text-left py-1.5 pr-2 font-medium">Etiquetas</th>` +
    makeSortTh("b3-suspended-body", "horas",         "center", "Hs") +
    makeSortTh("b3-suspended-body", "pond_horas",    "center", "Hs Pond.") +
    makeSortTh("b3-suspended-body", "probability",   "center", "Prob.") +
    makeSortTh("b3-suspended-body", "next_action",   "center", "Próx. Acción") +
    makeSortTh("b3-suspended-body", "last_response", "center", "Últ. Resp.") +
    `<th class="text-center py-1.5 font-medium">Días resp.</th>`;
  writeThead("b3-suspended-thead", thContent);
  if (!tbody) return;
  if (!opps || opps.length === 0) {
    tbody.innerHTML = `<tr><td colspan="10" class="text-center py-8 text-slate-500">No hay oportunidades</td></tr>`;
    return;
  }
  const sorted = applyTableSort("b3-suspended-body", opps, SORT_KEYS);
  const rows = sorted.map(opp => {
    const name   = fixStr(opp.name);
    const client = fixStr(opp.client);
    const seller = fixStr(opp.seller);
    const tags   = (opp.tags || []).map(fixStr);
    const days   = opp.days_elapsed;
    const prob   = opp.probability != null ? `${Math.round(opp.probability)}%` : "—";
    const horas  = opp.horas != null && opp.horas !== false ? opp.horas : "—";
    const pondHs = (opp.horas != null && opp.horas !== false && opp.probability != null)
      ? Math.round(Number(opp.horas) * opp.probability / 100) : "—";
    const daysText   = days !== null && days !== undefined ? `${days}d` : "—";
    const badgeClass = daysBadgeBg(days);
    const tagBadges  = tags.length
      ? tags.map(t => `<span class="px-1.5 py-0.5 rounded-full text-xs bg-violet-500/20 text-violet-300 mr-0.5">${t}</span>`).join("")
      : `<span class="text-slate-600">—</span>`;
    const acts = opp.activities || [];
    const nextCell = acts.length
      ? acts.map(a => {
          const icon = a.type === "email" ? "✉" : a.type === "call" ? "📞" : "●";
          return `<span title="${fixStr(a.summary||"")}">${icon} ${a.date_deadline||""}</span>`;
        }).join("<br>")
      : "—";
    const lastResp = opp.last_response ? opp.last_response.slice(0,10) : "—";
    return `<tr class="hover:bg-slate-700/20 transition-colors">
      <td class="py-1.5 pr-2 text-slate-100 text-xs whitespace-nowrap">${name}</td>
      <td class="py-1.5 pr-2 text-slate-300 text-xs whitespace-nowrap">${client}</td>
      <td class="py-1.5 pr-2 text-slate-300 text-xs whitespace-nowrap">${seller}</td>
      <td class="py-1.5 pr-2 text-xs">${tagBadges}</td>
      <td class="py-1.5 pr-2 text-center text-slate-300 text-xs">${horas}</td>
      <td class="py-1.5 pr-2 text-center text-slate-300 text-xs">${pondHs}</td>
      <td class="py-1.5 pr-2 text-center text-slate-300 text-xs">${prob}</td>
      <td class="py-1.5 pr-2 text-center text-slate-400 text-xs">${nextCell}</td>
      <td class="py-1.5 pr-2 text-center text-slate-400 text-xs">${lastResp}</td>
      <td class="py-1.5 text-center text-xs"><span class="px-1.5 py-0.5 rounded-full ${badgeClass} text-xs">${daysText}</span></td>
    </tr>`;
  });
  tbody.innerHTML = rows.join("");
}

// ── Gráfico por vendedor (ganadas) ─────────────────────────────────
function _b3SetSellerMetric(metric) {
  _b3SellerMetric = metric;
  const active   = "px-2 py-0.5 rounded text-xs font-medium dw-btn-primary";
  const inactive = "px-2 py-0.5 rounded text-xs font-medium bg-transparent text-slate-400 hover:text-slate-200";
  const bC = document.getElementById("b3-seller-btn-count");
  const bH = document.getElementById("b3-seller-btn-horas");
  if (bC) bC.setAttribute("class", metric === "count" ? active : inactive);
  if (bH) bH.setAttribute("class", metric === "horas" ? active : inactive);
  _b3RenderSellerChart();
}

function _b3RenderSellerChart() {
  const canvas = document.getElementById("b3-seller-chart");
  if (!canvas || !kpiDetailData) return;

  const wonOpps = _b3ApplyFilters(kpiDetailData.won || []);
  const map = {};
  wonOpps.forEach(o => {
    const s = o.seller || "Sin vendedor";
    if (!map[s]) map[s] = { count: 0, horas: 0 };
    map[s].count++;
    map[s].horas += (o.horas || 0);
  });

  const entries = Object.entries(map).sort((a, b) =>
    _b3SellerMetric === "horas" ? b[1].horas - a[1].horas : b[1].count - a[1].count
  );
  const labels = entries.map(([k]) => fixStr(k));
  const vals   = _b3SellerMetric === "horas"
    ? entries.map(([, v]) => Math.round(v.horas * 10) / 10)
    : entries.map(([, v]) => v.count);

  if (_b3SellerChart) { _b3SellerChart.destroy(); _b3SellerChart = null; }

  if (!vals.length) return;

  const ctx = canvas.getContext("2d");
  _b3SellerChart = new Chart(ctx, {
    type: "bar",
    data: {
      labels,
      datasets: [{
        label: _b3SellerMetric === "horas" ? "Horas" : "Cantidad",
        data:  vals,
        backgroundColor: "rgba(52, 211, 153, 0.7)",
        borderColor:     "rgba(52, 211, 153, 1)",
        borderWidth: 1,
        borderRadius: 3,
      }]
    },
    options: {
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { ticks: { color: "#94a3b8", font: { size: 10 } }, grid: { color: "#1e2433" } },
        y: { ticks: { color: "#cbd5e1", font: { size: 10 } }, grid: { display: false } }
      }
    }
  });
}

// ── Ganadas por origen ────────────────────────────────────────────
let _b3OrigenMetric = "count"; // "count" | "horas"
let _b3OrigenChart  = null;

function _b3SetOrigenMetric(metric) {
  _b3OrigenMetric = metric;
  const active   = "px-2 py-0.5 rounded text-xs font-medium dw-btn-primary";
  const inactive = "px-2 py-0.5 rounded text-xs font-medium bg-transparent text-slate-400 hover:text-slate-200";
  const bC = document.getElementById("b3-origen-btn-count");
  const bH = document.getElementById("b3-origen-btn-horas");
  if (bC) bC.setAttribute("class", metric === "count" ? active : inactive);
  if (bH) bH.setAttribute("class", metric === "horas" ? active : inactive);
  _b3RenderOrigenChart();
}

function _b3RenderOrigenChart(canvasId) {
  const canvas = document.getElementById(canvasId || "b3-origen-chart");
  if (!canvas || !kpiDetailData) return;

  const isBI = _b3Tipo === "bi";

  // Actualizar título del card (solo para el canvas principal)
  if (!canvasId || canvasId === "b3-origen-chart") {
    const titleEl = document.getElementById("b3-origen-title");
    if (titleEl) titleEl.textContent = isBI ? "Por vendedor" : "Por origen";
  }

  const wonOpps = _b3ApplyFilters(kpiDetailData.won || []);
  const map = {};
  wonOpps.forEach(o => {
    const s = isBI ? (o.seller || "Sin vendedor") : (o.origen || "Sin origen");
    if (!map[s]) map[s] = { count: 0, horas: 0, opps: [] };
    map[s].count++;
    map[s].horas += (o.horas || 0);
    map[s].opps.push(o);
  });

  const entries = Object.entries(map).sort((a, b) =>
    _b3OrigenMetric === "horas" ? b[1].horas - a[1].horas : b[1].count - a[1].count
  );
  const labels = entries.map(([k]) => fixStr(k));
  const vals   = _b3OrigenMetric === "horas"
    ? entries.map(([, v]) => Math.round(v.horas * 10) / 10)
    : entries.map(([, v]) => v.count);
  const oppsByLabel = {};
  entries.forEach(([k, v]) => { oppsByLabel[fixStr(k)] = v.opps; });

  if (_b3OrigenChart && canvas.id === "b3-origen-chart") { _b3OrigenChart.destroy(); _b3OrigenChart = null; }

  if (!vals.length) return;

  const palette = [
    "rgba(99,102,241,0.75)","rgba(168,85,247,0.75)","rgba(236,72,153,0.75)",
    "rgba(251,146,60,0.75)","rgba(52,211,153,0.75)","rgba(96,165,250,0.75)",
    "rgba(250,204,21,0.75)","rgba(248,113,113,0.75)","rgba(45,212,191,0.75)",
  ];
  const bgColors = labels.map((_, i) => palette[i % palette.length]);
  const borderColors = bgColors.map(c => c.replace("0.75","1"));

  const chart = new Chart(canvas.getContext("2d"), {
    type: "bar",
    data: {
      labels,
      datasets: [{
        label: _b3OrigenMetric === "horas" ? "Horas" : "Cantidad",
        data:  vals,
        backgroundColor: bgColors,
        borderColor:     borderColors,
        borderWidth: 1,
        borderRadius: 3,
      }]
    },
    options: {
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { ticks: { color: "#94a3b8", font: { size: 10 } }, grid: { color: "#1e2433" } },
        y: { ticks: { color: "#cbd5e1", font: { size: 10 } }, grid: { display: false } }
      },
      onClick(evt, elements) {
        if (!elements.length) return;
        const lbl    = labels[elements[0].index];
        const subset = oppsByLabel[lbl] || [];
        _ptShowChartDrill(lbl, subset);
      }
    }
  });

  if (canvas.id === "b3-origen-chart") _b3OrigenChart = chart;
  return chart;
}

function _b3OrigenFullscreen() {
  if (!kpiDetailData) return;
  const isBI  = _b3Tipo === "bi";
  const label = isBI ? "Por vendedor" : "Por origen";
  const title = `Ganadas ${label} — ${_b3OrigenMetric === "horas" ? "Horas" : "Cantidad"}`;
  window._fsChartParams = { data: null, metric: _b3OrigenMetric, period: "origen", _origenFs: true, _origenTitle: title };
  fsOpen(title, (bodyEl) => {
    bodyEl.innerHTML = `<div class="relative w-full" style="height:calc(100vh - 100px)"><canvas id="b3-origen-chart-fs"></canvas></div>`;
    _b3RenderOrigenChart("b3-origen-chart-fs");
  });
}

// ── Called from refreshAll to populate Block 3 cards ──────────────
function _b3Refresh() {
  _b3PopulateCards();
  _b3RenderSellerChart();
  _b3RenderOrigenChart();
  // suspended data loads lazily on first click; if already loaded, refresh filter
  if (_b3SuspendedLoaded) _b3FilterSuspended();
}

// ── BLOQUE 4: Analíticas del pipeline ─────────────────────────────────────
let _b4ActivePanel = null;

function _b4PopulateCards() {
  if (!lastAnalyticsData) return;
  const data = lastAnalyticsData;

  const age = data.pipeline_age || {};
  const el = id => document.getElementById(id);
  if (el("b4-age"))          el("b4-age").textContent          = age.avg_days != null ? `${age.avg_days}d` : "—";
  if (el("b4-age-sub"))      el("b4-age-sub").textContent      = `${age.count || 0} oportunidades activas`;

  const stages = data.avg_time_per_stage || [];
  const withData = stages.filter(s => s.avg_days != null);
  const overallAvg = withData.length ? Math.round(withData.reduce((s, x) => s + x.avg_days, 0) / withData.length) : null;
  if (el("b4-stage-time"))     el("b4-stage-time").textContent     = overallAvg != null ? `${overallAvg}d` : "—";
  if (el("b4-stage-time-sub")) el("b4-stage-time-sub").textContent = withData.length ? `${withData.length} etapas con datos` : "sin datos";

  const convRates = (data.stage_conversion || []).filter(s => s.rate !== null).map(s => s.rate);
  const minRate = convRates.length ? Math.min(...convRates) : null;
  if (el("b4-conversion"))     el("b4-conversion").textContent     = minRate != null ? `${minRate}%` : "—";
  if (el("b4-conversion-sub")) el("b4-conversion-sub").textContent = minRate != null ? "tasa mínima (cuello de botella)" : "sin datos";

  const close = data.avg_close_time || {};
  if (el("b4-close"))     el("b4-close").textContent     = close.avg_days != null ? `${close.avg_days}d` : "—";
  if (el("b4-close-sub")) el("b4-close-sub").textContent = `${close.count || 0} oportunidades ganadas`;

  const sumEl = document.getElementById("analisis-b4-summary");
  if (sumEl) sumEl.textContent = age.avg_days != null ? `${age.avg_days}d edad · ${minRate != null ? minRate + "% conv. mín." : ""}` : "";

  if (_b4ActivePanel) _b4RenderPanel(_b4ActivePanel);
}

function _b4TogglePanel(panel) {
  ["age","stage-time","conversion","close"].forEach(p => {
    const el = document.getElementById(`b4-panel-${p}`);
    if (el) el.classList.add("hidden");
    const card = document.getElementById(`b4-card-${p}`);
    if (card) card.classList.remove("ring-1","ring-cyan-400","ring-violet-400","ring-emerald-400","ring-sky-400");
  });
  if (_b4ActivePanel === panel) { _b4ActivePanel = null; return; }
  _b4ActivePanel = panel;
  const panelEl = document.getElementById(`b4-panel-${panel}`);
  if (panelEl) panelEl.classList.remove("hidden");
  _b4RenderPanel(panel);
}

function _b4RenderPanel(panel) {
  if (!lastAnalyticsData) return;
  if (panel === "age")        _b4RenderAge(lastAnalyticsData.pipeline_age);
  if (panel === "stage-time") _b4RenderStageTime(lastAnalyticsData.avg_time_per_stage);
  if (panel === "conversion") _b4RenderConversion(lastAnalyticsData.stage_conversion);
  if (panel === "close")      _b4RenderClose(lastAnalyticsData.avg_close_time);
}

function _b4RenderAge(data) {
  if (!data) return;
  const countEl = document.getElementById("b4-age-count");
  if (countEl) countEl.textContent = `${data.count || 0} oportunidades · promedio ${data.avg_days}d`;
  writeThead("b4-age-thead",
    `<th class="text-left py-1.5 pr-3 font-medium">Oportunidad</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Cliente</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Vendedor</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Etapa</th>` +
    `<th class="text-center py-1.5 font-medium">Días abierta</th>`);
  const tbody = document.getElementById("b4-age-body");
  if (!tbody) return;
  const opps = (data.opportunities || []).slice().sort((a, b) => (b.age_days || 0) - (a.age_days || 0));
  tbody.innerHTML = opps.map(o => `
    <tr class="hover:bg-slate-700/20 transition-colors">
      <td class="py-1.5 pr-3 text-slate-100 text-xs">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.client || "")}</td>
      <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.seller || "")}</td>
      <td class="py-1.5 pr-3 text-slate-400 text-xs">${fixStr(o.stage || "")}</td>
      <td class="py-1.5 text-center font-semibold text-cyan-400 text-xs">${o.age_days != null ? o.age_days + "d" : "—"}</td>
    </tr>`).join("") || `<tr><td colspan="5" class="text-center py-6 text-slate-500">Sin datos</td></tr>`;
}

function _b4RenderStageTime(stages) {
  if (!stages) return;
  writeThead("b4-stage-time-thead",
    `<th class="text-left py-1.5 pr-3 font-medium">Etapa</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Opps con datos</th>` +
    `<th class="text-center py-1.5 font-medium">Días promedio</th>`);
  const tbody = document.getElementById("b4-stage-time-body");
  if (!tbody) return;
  const rows = (stages || []).filter(s => s.avg_days != null);
  tbody.innerHTML = rows.map(s => `
    <tr class="hover:bg-slate-700/20 transition-colors">
      <td class="py-1.5 pr-3 text-slate-100 text-xs">${fixStr(s.stage || "")}</td>
      <td class="py-1.5 pr-3 text-center text-slate-400 text-xs">${s.sample_count || "—"}</td>
      <td class="py-1.5 text-center font-semibold text-violet-400 text-xs">${s.avg_days}d</td>
    </tr>`).join("") || `<tr><td colspan="3" class="text-center py-6 text-slate-500">Sin datos</td></tr>`;
}

function _b4RenderConversion(stages) {
  if (!stages) return;
  writeThead("b4-conversion-thead",
    `<th class="text-left py-1.5 pr-3 font-medium">Etapa</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Entraron</th>` +
    `<th class="text-center py-1.5 pr-3 font-medium">Pasaron</th>` +
    `<th class="text-center py-1.5 font-medium">Conversión</th>`);
  const tbody = document.getElementById("b4-conversion-body");
  if (!tbody) return;
  tbody.innerHTML = (stages || []).map(s => {
    const isBottleneck = s.rate !== null && s.rate === Math.min(...(stages || []).filter(x => x.rate !== null).map(x => x.rate));
    return `<tr class="hover:bg-slate-700/20 transition-colors">
      <td class="py-1.5 pr-3 text-slate-100 text-xs">${fixStr(s.stage || "")}</td>
      <td class="py-1.5 pr-3 text-center text-slate-400 text-xs">${s.entered != null ? s.entered : "—"}</td>
      <td class="py-1.5 pr-3 text-center text-slate-400 text-xs">${s.advanced != null ? s.advanced : "—"}</td>
      <td class="py-1.5 text-center font-semibold text-xs ${isBottleneck ? "text-red-400" : "text-emerald-400"}">${s.rate != null ? s.rate + "%" : "—"}</td>
    </tr>`;
  }).join("") || `<tr><td colspan="4" class="text-center py-6 text-slate-500">Sin datos</td></tr>`;
}

function _b4RenderClose(data) {
  if (!data) return;
  const countEl = document.getElementById("b4-close-count");
  if (countEl) countEl.textContent = `${data.count || 0} oportunidades ganadas · promedio ${data.avg_days != null ? data.avg_days + "d" : "—"}`;
  writeThead("b4-close-thead",
    `<th class="text-left py-1.5 pr-3 font-medium">Oportunidad</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Cliente</th>` +
    `<th class="text-left py-1.5 pr-3 font-medium">Vendedor</th>` +
    `<th class="text-center py-1.5 font-medium">Días hasta cierre</th>`);
  const tbody = document.getElementById("b4-close-body");
  if (!tbody) return;
  const opps = (data.opportunities || []).slice().sort((a, b) => (b.days || 0) - (a.days || 0));
  tbody.innerHTML = opps.map(o => `
    <tr class="hover:bg-slate-700/20 transition-colors">
      <td class="py-1.5 pr-3 text-slate-100 text-xs">${fixStr(o.name)}</td>
      <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.client || "")}</td>
      <td class="py-1.5 pr-3 text-slate-300 text-xs">${fixStr(o.seller || "")}</td>
      <td class="py-1.5 text-center font-semibold text-sky-400 text-xs">${o.days != null ? o.days + "d" : "—"}</td>
    </tr>`).join("") || `<tr><td colspan="4" class="text-center py-6 text-slate-500">Sin datos</td></tr>`;
}

// ── Gestión mode ──────────────────────────────────────────────────────────────
function _applyGestionMode() {
  let mode = dashboardStorage.getItem("gestion_mode") || "nueva";
  if (mode === "vieja") { mode = "nueva"; dashboardStorage.setItem("gestion_mode", "nueva"); }

  // Always show the switcher button
  const switchBtn = document.getElementById("switch-mode-btn");
  if (switchBtn) switchBtn.classList.remove("hidden");

  // Hide tag filter bar for non-vieja modes
  const tagBar = document.querySelector(".flex.flex-wrap.items-center.gap-3.mb-6.p-3.card");
  if (tagBar) tagBar.classList.add("hidden");

  const keepTabs = mode === "operativa"
    ? new Set(["my-tasks", "detalle", "actividades"])
    : new Set(["objetivos", "gen-demanda", "analisis", "clientes", "forecast", "load-controls"]); // "nueva" (Gestión Comercial)

  const firstTab = mode === "operativa" ? "my-tasks" : "analisis";

  document.querySelectorAll("[id^='tab-btn-']").forEach(btn => {
    const name = btn.id.replace("tab-btn-", "");
    if (!keepTabs.has(name)) {
      btn.classList.add("hidden");
      btn.dataset.modeHidden = "1";
    }
  });

  // Reorder visible tab buttons to match desired order
  const tabNav = document.querySelector(".flex.gap-2.mb-6");
  if (tabNav && mode !== "operativa") {
    // Nueva: objetivos, gen-demanda, analisis, clientes, forecast
    const objetivosBtn  = document.getElementById("tab-btn-objetivos");
    const genDemandaBtn = document.getElementById("tab-btn-gen-demanda");
    const analisisBtn   = document.getElementById("tab-btn-analisis");
    const clientesBtn   = document.getElementById("tab-btn-clientes");
    const forecastBtn      = document.getElementById("tab-btn-forecast");
    const loadControlsBtn  = document.getElementById("tab-btn-load-controls");
    if (objetivosBtn && analisisBtn && clientesBtn) {
      tabNav.insertBefore(objetivosBtn, tabNav.firstChild);
      if (genDemandaBtn) { objetivosBtn.after(genDemandaBtn); genDemandaBtn.after(analisisBtn); }
      else               { objetivosBtn.after(analisisBtn); }
      analisisBtn.after(clientesBtn);
      if (forecastBtn) clientesBtn.after(forecastBtn);
      if (loadControlsBtn) (forecastBtn || clientesBtn).after(loadControlsBtn);
    }
  }

  switchTab(firstTab);
}

function openModeSelector() {
  const overlay = document.getElementById("mode-selector-overlay");
  if (overlay) overlay.classList.remove("hidden");
}

function closeModeSelector() {
  const overlay = document.getElementById("mode-selector-overlay");
  if (overlay) overlay.classList.add("hidden");
}

function switchMode(mode) {
  dashboardStorage.setItem("gestion_mode", mode);
  window.location.reload();
}

// ---------------------------------------------------------------------------
// Tab: OBJETIVOS
// ---------------------------------------------------------------------------

const _OBJ_LS_KEY = "obj_tab_data";
let _licCierresOdooData = { lic: {}, nn: {}, bi: {} }; // datos por tipo desde Odoo
let _objCalcAvgHs   = null; // calculado desde summary
let _objCalcConvNn  = null; // calculado desde summary (0–100)
let _objCalcAvgHsBi = null; // promedio hs/opp ganada BI
let _objCalcConvBi  = null; // tasa conversión BI (0–100)
let _objCalcAvgLic  = null; // promedio importe/opp licencias
let _objCalcConvLic = null; // tasa conversión opps con licencias (0–100)

function _objLoad() {
  try { return JSON.parse(dashboardStorage.getItem(_OBJ_LS_KEY) || "{}"); } catch { return {}; }
}

function _objSave(data) {
  dashboardStorage.setItem(_OBJ_LS_KEY, JSON.stringify(data));
}

function _objCurrentYear() {
  return new Date().getFullYear();
}

function _objYearNN()  { return document.getElementById("obj-year-cierres")?.value    || _objCurrentYear(); }
function _objYearBI()  { return document.getElementById("obj-year-bi-cierres")?.value || _objCurrentYear(); }
function _objYearLic() { return document.getElementById("obj-year-lic-cierres")?.value || _objCurrentYear(); }

function _objEffectiveAvgHs() {
  const d = _objLoad(); const k = `target_avg_hs_${_objYearNN()}`;
  return (d[k] != null && d[k] > 0) ? d[k] : _objCalcAvgHs;
}
function _objEffectiveConvNn() {
  const d = _objLoad(); const k = `target_conv_nn_${_objYearNN()}`;
  return (d[k] != null && d[k] > 0) ? d[k] : _objCalcConvNn;
}
function _objEffectiveAvgHsBi() {
  const d = _objLoad(); const k = `target_avg_hs_bi_${_objYearBI()}`;
  return (d[k] != null && d[k] > 0) ? d[k] : _objCalcAvgHsBi;
}
function _objEffectiveConvBi() {
  const d = _objLoad(); const k = `target_conv_bi_${_objYearBI()}`;
  return (d[k] != null && d[k] > 0) ? d[k] : _objCalcConvBi;
}
function _objEffectiveAvgLic() {
  const d = _objLoad(); const k = `target_avg_lic_${_objYearLic()}`;
  return (d[k] != null && d[k] > 0) ? d[k] : _objCalcAvgLic;
}
function _objEffectiveConvLic() {
  const d = _objLoad(); const k = `target_conv_lic_${_objYearLic()}`;
  return (d[k] != null && d[k] > 0) ? d[k] : _objCalcConvLic;
}

// Formato miles con puntos (AR): 1234567 → "1.234.567"
function _objFmtNum(val) {
  if (val == null || val === "") return "";
  return Math.round(val).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ".");
}
// Parse: "1.234.567" → 1234567
function _objParseNum(str) {
  if (!str && str !== 0) return null;
  const n = parseFloat(String(str).replace(/\./g, "").replace(",", "."));
  return isNaN(n) ? null : n;
}
// Formatea el input mientras se escribe
function _objFmtInput(input) {
  const raw = input.value.replace(/\./g, "").replace(/[^\d]/g, "");
  if (!raw) { input.value = ""; return; }
  input.value = parseInt(raw, 10).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ".");
}

function _objToggleSection(sec) {
  const body = document.getElementById(`obj-body-${sec}`);
  const chev = document.getElementById(`obj-chev-${sec}`);
  if (!body) return;
  const hidden = body.classList.toggle("hidden");
  if (chev) chev.textContent = hidden ? "▶" : "▼";
}

function _objPopulateYearSelects() {
  const cur = _objCurrentYear();
  const years = [cur - 1, cur, cur + 1, cur + 2];
  ["obj-year-cierres", "obj-year-bi-cierres", "obj-year-lic-cierres"].forEach(id => {
    const sel = document.getElementById(id);
    if (!sel) return;
    const prev = sel.value;
    sel.innerHTML = years.map(y => `<option value="${y}"${y == (prev || cur) ? " selected" : ""}>${y}</option>`).join("");
  });
}

function _objSaveField(input) {
  const data = _objLoad();
  const num = _objParseNum(input.value);
  if (num == null) delete data[input.dataset.objKey];
  else data[input.dataset.objKey] = num;
  _objSave(data);
  _objRenderAll();
}

function _objRenderCierresTable() {
  const year   = String(document.getElementById("obj-year-cierres")?.value || _objCurrentYear());
  const tbody  = document.getElementById("obj-cierres-tbody");
  if (!tbody) return;
  const avgHs  = _objEffectiveAvgHs();
  const odooYear = (_licCierresOdooData.nn || {})[year] || {};
  const planState = odooYear["_state"] || "";
  const stateBadge = planState === "approved"
    ? `<span class="text-xs text-emerald-500/80 font-medium">● Aprobado</span>`
    : planState === "draft"
    ? `<span class="text-xs text-amber-400/80 font-medium">● Borrador</span>`
    : `<span class="text-xs text-sky-500/70 font-medium">Odoo</span>`;

  let totalHs = 0;
  const rows = [1, 2, 3, 4].map(q => {
    const hs   = odooYear[`Q${q}`] ?? null;
    if (hs != null && hs > 0) totalHs += hs;
    const opps = (avgHs && hs != null && hs > 0) ? Math.ceil(hs / avgHs) : null;
    const hsDisplay = hs != null ? _objFmtNum(hs) : "—";
    const oppsCell = opps != null
      ? `<span class="text-violet-300 font-semibold">${opps} opps</span>`
      : `<span class="text-slate-600">—</span>`;
    return `<tr class="border-b border-slate-800">
      <td class="py-2.5 text-slate-300 font-semibold">Q${q}</td>
      <td class="py-2.5 text-center">
        <div class="flex items-center justify-center gap-1.5">
          <span class="w-28 inline-block rounded-lg px-3 py-1.5 text-sm text-center text-slate-100 bg-slate-800 border border-slate-700">${hsDisplay}</span>
          <span class="text-slate-500 text-xs">hs</span>
          ${stateBadge}
        </div>
      </td>
      <td class="py-2.5 text-center">${oppsCell}</td>
    </tr>`;
  });
  tbody.innerHTML = rows.join("");
  const totalEl = document.getElementById("obj-cierres-total");
  if (totalEl) totalEl.textContent = totalHs > 0 ? `· ${_objFmtNum(totalHs)} hs totales` : "";
}

function _objRenderOppsTable() {
  const yearCierres = parseInt(document.getElementById("obj-year-cierres")?.value || _objCurrentYear(), 10);
  const tbody = document.getElementById("obj-opps-tbody");
  if (!tbody) return;
  const data   = _objLoad();
  const avgHs  = _objEffectiveAvgHs();
  const convNn = _objEffectiveConvNn(); // porcentaje 0–100

  // Las 4 filas de opps son: Q4(año-1), Q1(año), Q2(año), Q3(año)
  // cada una apunta al cierre del Q siguiente: Q1(año), Q2(año), Q3(año), Q4(año)
  const oppsQuarters = [
    { label: `Q4 ${yearCierres - 1}`, refQ: 1, refYear: yearCierres },
    { label: `Q1 ${yearCierres}`,     refQ: 2, refYear: yearCierres },
    { label: `Q2 ${yearCierres}`,     refQ: 3, refYear: yearCierres },
    { label: `Q3 ${yearCierres}`,     refQ: 4, refYear: yearCierres },
  ];

  let totalOpps = 0;
  const rows2 = oppsQuarters.map(({ label, refQ, refYear }) => {
    const odooY  = (_licCierresOdooData.nn || {})[String(refYear)] || {};
    const refHs  = odooY[`Q${refQ}`] ?? null;
    const refLabel = `para cierres Q${refQ} ${refYear} (${refHs != null ? _objFmtNum(refHs) + " hs" : "sin objetivo"})`;

    let opps = null;
    if (refHs != null && refHs > 0 && avgHs && convNn) {
      opps = Math.ceil(refHs / avgHs / (convNn / 100));
    }
    if (opps != null) totalOpps += opps;
    const oppsCell = opps != null
      ? `<span class="text-emerald-400 font-semibold text-base">${opps} opps</span>`
      : `<span class="text-slate-600">—</span>`;

    return `<tr class="border-b border-slate-800">
      <td class="py-3 text-slate-300 font-semibold">${label}</td>
      <td class="py-3 text-center">${oppsCell}</td>
      <td class="py-3 text-center text-xs text-slate-500">${refLabel}</td>
    </tr>`;
  });
  tbody.innerHTML = rows2.join("");
  const totalOppsEl = document.getElementById("obj-opps-total");
  if (totalOppsEl) totalOppsEl.textContent = totalOpps > 0 ? `· ${totalOpps} opps totales` : "";
}

function _objSaveKpis() {
  const data = _objLoad();
  const yNN  = _objYearNN(); const yBI = _objYearBI(); const yLic = _objYearLic();
  const fields = [
    ["obj-target-avg-hs",     `target_avg_hs_${yNN}`],
    ["obj-target-conv-nn",    `target_conv_nn_${yNN}`],
    ["obj-target-avg-hs-bi",  `target_avg_hs_bi_${yBI}`],
    ["obj-target-conv-bi",    `target_conv_bi_${yBI}`],
    ["obj-target-avg-lic",    `target_avg_lic_${yLic}`],
    ["obj-target-conv-lic",   `target_conv_lic_${yLic}`],
  ];
  fields.forEach(([id, key]) => {
    const num = _objParseNum(document.getElementById(id)?.value);
    if (num != null) data[key] = num; else delete data[key];
  });
  _objSave(data);
  _objRenderAll();
}

function _objRenderSrv() { _objFillKpiInputs(); _objRenderCierresTable(); _objRenderOppsTable(); _objUpdateOdooHeaderTotal("nn", "obj-nn-total-target", "obj-year-cierres"); }
function _objRenderBi()  { _objFillKpiInputs(); _objRenderBiCierresTable(); _objRenderBiOppsTable(); _objUpdateOdooHeaderTotal("bi", "obj-bi-total-target", "obj-year-bi-cierres"); }
function _objRenderLic() { _objFillKpiInputs(); _objRenderLicCierresTable(); _objRenderLicOppsTable(); }

function _objRenderAll() {
  _objRenderCierresTable();
  _objRenderOppsTable();
  _objRenderBiCierresTable();
  _objRenderBiOppsTable();
  _objRenderLicCierresTable();
  _objRenderLicOppsTable();
  _objUpdateOdooHeaderTotal("nn", "obj-nn-total-target", "obj-year-cierres");
  _objUpdateOdooHeaderTotal("bi", "obj-bi-total-target", "obj-year-bi-cierres");
  _ptRenderQComparativo();
}

function _objFillKpiInputs() {
  const data = _objLoad();
  const yNN = _objYearNN(); const yBI = _objYearBI(); const yLic = _objYearLic();
  const fields = [
    ["obj-target-avg-hs",    `target_avg_hs_${yNN}`],
    ["obj-target-conv-nn",   `target_conv_nn_${yNN}`],
    ["obj-target-avg-hs-bi", `target_avg_hs_bi_${yBI}`],
    ["obj-target-conv-bi",   `target_conv_bi_${yBI}`],
    ["obj-target-avg-lic",   `target_avg_lic_${yLic}`],
    ["obj-target-conv-lic",  `target_conv_lic_${yLic}`],
  ];
  fields.forEach(([id, key]) => {
    const el = document.getElementById(id);
    if (el) el.value = data[key] != null ? _objFmtNum(data[key]) : "";
  });
  // obj-lic-total-target ahora es un span calculado desde Odoo — se actualiza en _objRenderLicCierresTable
}

function _objFillCalcKpis(summary) {
  if (!summary) return;
  const won       = summary.won       ?? 0;
  const wonHs     = summary.won_hours ?? 0;
  const wonNn     = summary.won_nn    ?? 0;
  const lostNn    = summary.lost_nn   ?? 0;
  const wonBi     = summary.won_bi    ?? 0;
  const wonHsBi   = summary.won_hours_bi ?? 0;
  const lostBi    = summary.lost_bi   ?? 0;
  const wonLic    = summary.won_lic   ?? 0;
  const wonLicRev = summary.won_lic_revenue ?? 0;
  const lostLic   = summary.lost_lic  ?? 0;

  _objCalcAvgHs   = won > 0               ? Math.round(wonHs / won) : null;
  _objCalcConvNn  = (wonNn + lostNn) > 0  ? Math.round(wonNn / (wonNn + lostNn) * 1000) / 10 : null;
  _objCalcAvgHsBi = wonBi > 0             ? Math.round(wonHsBi / wonBi) : null;
  _objCalcConvBi  = (wonBi + lostBi) > 0  ? Math.round(wonBi / (wonBi + lostBi) * 1000) / 10 : null;
  _objCalcAvgLic  = wonLic > 0            ? Math.round(wonLicRev / wonLic) : null;
  _objCalcConvLic = (wonLic + lostLic) > 0 ? Math.round(wonLic / (wonLic + lostLic) * 1000) / 10 : null;

  const setEl2 = (id, txt) => { const e = document.getElementById(id); if (e) e.textContent = txt; };
  setEl2("obj-calc-avg-hs",    _objCalcAvgHs   != null ? `${_objCalcAvgHs} hs`  : "Sin datos");
  setEl2("obj-calc-conv-nn",   _objCalcConvNn  != null ? `${_objCalcConvNn}%`   : "Sin datos");
  setEl2("obj-calc-avg-hs-bi", _objCalcAvgHsBi != null ? `${_objCalcAvgHsBi} hs` : "Sin datos");
  setEl2("obj-calc-conv-bi",   _objCalcConvBi  != null ? `${_objCalcConvBi}%`   : "Sin datos");
  setEl2("obj-calc-avg-lic",   _objCalcAvgLic  != null ? `$${_objFmtNum(_objCalcAvgLic)}` : "Sin datos");
  setEl2("obj-calc-conv-lic",  _objCalcConvLic != null ? `${_objCalcConvLic}%` : "Sin datos");
}

function _objRenderBiCierresTable() {
  const year   = String(document.getElementById("obj-year-bi-cierres")?.value || _objCurrentYear());
  const tbody  = document.getElementById("obj-bi-cierres-tbody");
  if (!tbody) return;
  const avgBi  = _objEffectiveAvgHsBi();
  const odooYear = (_licCierresOdooData.bi || {})[year] || {};
  const planState = odooYear["_state"] || "";
  const stateBadge = planState === "approved"
    ? `<span class="text-xs text-emerald-500/80 font-medium">● Aprobado</span>`
    : planState === "draft"
    ? `<span class="text-xs text-amber-400/80 font-medium">● Borrador</span>`
    : `<span class="text-xs text-sky-500/70 font-medium">Odoo</span>`;
  let totalHs = 0;
  tbody.innerHTML = [1, 2, 3, 4].map(q => {
    const hs   = odooYear[`Q${q}`] ?? null;
    if (hs != null && hs > 0) totalHs += hs;
    const opps = (avgBi && hs != null && hs > 0) ? Math.ceil(hs / avgBi) : null;
    const hsDisplay = hs != null ? _objFmtNum(hs) : "—";
    const oppsCell = opps != null
      ? `<span class="text-violet-300 font-semibold">${opps} opps</span>`
      : `<span class="text-slate-600">—</span>`;
    return `<tr class="border-b border-slate-800">
      <td class="py-2.5 text-slate-300 font-semibold">Q${q}</td>
      <td class="py-2.5 text-center">
        <div class="flex items-center justify-center gap-1.5">
          <span class="w-28 inline-block rounded-lg px-3 py-1.5 text-sm text-center text-slate-100 bg-slate-800 border border-slate-700">${hsDisplay}</span>
          <span class="text-slate-500 text-xs">hs</span>
          ${stateBadge}
        </div>
      </td>
      <td class="py-2.5 text-center">${oppsCell}</td>
    </tr>`;
  }).join("");
  const totalEl = document.getElementById("obj-bi-cierres-total");
  if (totalEl) totalEl.textContent = totalHs > 0 ? `· ${_objFmtNum(totalHs)} hs totales` : "";
}

function _objRenderBiOppsTable() {
  const yearCierres = parseInt(document.getElementById("obj-year-bi-cierres")?.value || _objCurrentYear(), 10);
  const tbody = document.getElementById("obj-bi-opps-tbody");
  if (!tbody) return;
  const data   = _objLoad();
  const avgBi  = _objEffectiveAvgHsBi();
  const convBi = _objEffectiveConvBi();
  const quarters = [
    { label: `Q4 ${yearCierres - 1}`, refQ: 1, refYear: yearCierres },
    { label: `Q1 ${yearCierres}`,     refQ: 2, refYear: yearCierres },
    { label: `Q2 ${yearCierres}`,     refQ: 3, refYear: yearCierres },
    { label: `Q3 ${yearCierres}`,     refQ: 4, refYear: yearCierres },
  ];
  let totalOpps = 0;
  tbody.innerHTML = quarters.map(({ label, refQ, refYear }) => {
    const odooY  = (_licCierresOdooData.bi || {})[String(refYear)] || {};
    const refHs  = odooY[`Q${refQ}`] ?? null;
    const refLabel = `para cierres Q${refQ} ${refYear} (${refHs != null ? _objFmtNum(refHs) + " hs" : "sin objetivo"})`;
    let opps = null;
    if (refHs != null && avgBi && convBi) opps = Math.ceil(refHs / avgBi / (convBi / 100));
    if (opps != null) totalOpps += opps;
    const oppsCell = opps != null
      ? `<span class="text-emerald-400 font-semibold text-base">${opps} opps</span>`
      : `<span class="text-slate-600">—</span>`;
    return `<tr class="border-b border-slate-800">
      <td class="py-3 text-slate-300 font-semibold">${label}</td>
      <td class="py-3 text-center">${oppsCell}</td>
      <td class="py-3 text-center text-xs text-slate-500">${refLabel}</td>
    </tr>`;
  }).join("");
  const totalEl = document.getElementById("obj-bi-opps-total");
  if (totalEl) totalEl.textContent = totalOpps > 0 ? `· ${totalOpps} opps totales` : "";
}

function _objRenderLicCierresTable() {
  const year   = parseInt(document.getElementById("obj-year-lic-cierres")?.value || _objCurrentYear(), 10);
  const tbody  = document.getElementById("obj-lic-cierres-tbody");
  if (!tbody) return;
  const avgLic = _objEffectiveAvgLic();
  const odooYear = (_licCierresOdooData.lic || {})[String(year)] || {};
  const planState = odooYear["_state"] || "";
  const stateBadge = planState === "approved"
    ? `<span class="text-xs text-emerald-500/80 font-medium">● Aprobado</span>`
    : planState === "draft"
    ? `<span class="text-xs text-amber-400/80 font-medium">● Borrador</span>`
    : `<span class="text-xs text-sky-500/70 font-medium">Odoo</span>`;
  let totalImp = 0;
  tbody.innerHTML = [1, 2, 3, 4].map(q => {
    const imp = odooYear[`Q${q}`] ?? null;
    if (imp != null && imp > 0) totalImp += imp;
    const opps = (avgLic && imp != null && imp > 0) ? Math.ceil(imp / avgLic) : null;
    const oppsCell = opps != null ? `<span class="text-violet-300 font-semibold">${opps} opps</span>` : `<span class="text-slate-600">—</span>`;
    const valDisplay = imp != null ? _objFmtNum(imp) : "—";
    return `<tr class="border-b border-slate-800">
      <td class="py-2.5 text-slate-300 font-semibold">Q${q}</td>
      <td class="py-2.5 text-center">
        <div class="flex items-center justify-center gap-1.5">
          <span class="text-slate-500 text-xs">$</span>
          <span class="w-32 inline-block rounded-lg px-3 py-1.5 text-sm text-center text-slate-100 bg-slate-800 border border-slate-700 select-all">${valDisplay}</span>
          ${stateBadge}
        </div>
      </td>
      <td class="py-2.5 text-center">${oppsCell}</td>
    </tr>`;
  }).join("");
  const totalEl = document.getElementById("obj-lic-cierres-total");
  if (totalEl) totalEl.textContent = totalImp > 0 ? `· $${_objFmtNum(totalImp)} totales` : "";
  const headerTotal = document.getElementById("obj-lic-total-target");
  if (headerTotal) headerTotal.textContent = totalImp > 0 ? _objFmtNum(totalImp) : "—";
}

function _objRenderLicOppsTable() {
  const yearCierres = parseInt(document.getElementById("obj-year-lic-cierres")?.value || _objCurrentYear(), 10);
  const tbody = document.getElementById("obj-lic-opps-tbody");
  if (!tbody) return;
  const data    = _objLoad();
  const avgLic  = _objEffectiveAvgLic();
  const convLic = _objEffectiveConvLic();
  const quarters = [
    { label: `Q4 ${yearCierres - 1}`, refQ: 1, refYear: yearCierres },
    { label: `Q1 ${yearCierres}`,     refQ: 2, refYear: yearCierres },
    { label: `Q2 ${yearCierres}`,     refQ: 3, refYear: yearCierres },
    { label: `Q3 ${yearCierres}`,     refQ: 4, refYear: yearCierres },
  ];
  let totalOpps = 0;
  tbody.innerHTML = quarters.map(({ label, refQ, refYear }) => {
    const odooY  = (_licCierresOdooData.lic || {})[String(refYear)] || {};
    const refImp = odooY[`Q${refQ}`] ?? null;
    const refLabel = `para cierres Q${refQ} ${refYear} (${refImp != null ? "$" + _objFmtNum(refImp) : "sin objetivo"})`;
    let opps = null;
    if (refImp != null && avgLic && convLic) opps = Math.ceil(refImp / avgLic / (convLic / 100));
    if (opps != null) totalOpps += opps;
    const importeEst = (opps != null && avgLic) ? Math.round(opps * avgLic) : null;
    const oppsCell    = opps != null ? `<span class="text-emerald-400 font-semibold text-base">${opps} opps</span>` : `<span class="text-slate-600">—</span>`;
    const importeCell = importeEst != null ? `<span class="text-violet-300 font-semibold">$${_objFmtNum(importeEst)}</span>` : `<span class="text-slate-600">—</span>`;
    return `<tr class="border-b border-slate-800">
      <td class="py-3 text-slate-300 font-semibold">${label}</td>
      <td class="py-3 text-center">${oppsCell}</td>
      <td class="py-3 text-center">${importeCell}</td>
      <td class="py-3 text-center text-xs text-slate-500">${refLabel}</td>
    </tr>`;
  }).join("");
  const totalEl = document.getElementById("obj-lic-opps-total");
  if (totalEl) totalEl.textContent = totalOpps > 0 ? `· ${totalOpps} opps totales` : "";
}

function loadObjetivosTab() {
  _objPopulateYearSelects();
  _objFillKpiInputs();
  const cached = _tagDataCache[globalTagId];
  if (cached?.summary) _objFillCalcKpis(cached.summary);
  _objRenderAll();
  // Colapsar todas las secciones por defecto
  ["srv", "bi", "lic"].forEach(sec => {
    const body = document.getElementById(`obj-body-${sec}`);
    const chev = document.getElementById(`obj-chev-${sec}`);
    if (body && !body.classList.contains("hidden")) {
      body.classList.add("hidden");
      if (chev) chev.textContent = "▶";
    }
  });
  // Fetch targets de Odoo para Cierres de Licencias
  _objLoadLicCierresOdoo();
}

async function _objLoadLicCierresOdoo() {
  try {
    const res = await fetch(`${API_BASE}/crm/lic-cierres-odoo`, {
      headers: { "Accept": "application/json" }
    });
    if (!res.ok) return;
    _licCierresOdooData = await res.json();
    _objRenderCierresTable();
    _objRenderOppsTable();
    _objRenderBiCierresTable();
    _objRenderBiOppsTable();
    _objRenderLicCierresTable();
    _objRenderLicOppsTable();
    _objUpdateOdooHeaderTotal("nn",  "obj-nn-total-target", "obj-year-cierres");
    _objUpdateOdooHeaderTotal("bi",  "obj-bi-total-target", "obj-year-bi-cierres");
    // Actualizar badges de ganadas en Gestión de Ventas
    renderObjectivosProgress();
    _b3PopulateCards();
    _ptRenderQComparativo();
  } catch {}
}

function _objUpdateOdooHeaderTotal(tipo, spanId, yearSelId) {
  const year  = String(document.getElementById(yearSelId)?.value || _objCurrentYear());
  const qData = (_licCierresOdooData[tipo] || {})[year] || {};
  const total = [1, 2, 3, 4].reduce((s, q) => s + (qData[`Q${q}`] || 0), 0);
  const el = document.getElementById(spanId);
  if (el) el.textContent = total > 0 ? _objFmtNum(total) : "—";
}

// ═══════════════════════════════════════════════════════════════════════════
// GENERACIÓN DE DEMANDA
// ═══════════════════════════════════════════════════════════════════════════
const _GD_LS_KEY = "gd_actions_v1";

function _gdLoad() {
  try { return JSON.parse(dashboardStorage.getItem(_GD_LS_KEY) || "[]"); } catch { return []; }
}

function _gdSave(data) {
  dashboardStorage.setItem(_GD_LS_KEY, JSON.stringify(data));
}

let _gdOdooCampaigns = [];

function _gdInit() {
  _gdRenderCalendar();
  _gdLoadCampaigns();
}

async function _gdLoadCampaigns() {
  const container = document.getElementById("gd-campaigns-container");
  if (!container) return;
  try {
    const res = await fetch(`${API_BASE}/crm/campaigns`, {
      headers: { "Accept": "application/json" }
    });
    if (!res.ok) throw new Error(res.status);
    const camps = await res.json();
    _gdOdooCampaigns = camps;
    _gdRenderCampaignsByYear();
    _gdRenderCalendar();
  } catch (e) {
    container.innerHTML = `<p class="text-center text-slate-500 text-xs py-4">Error al cargar campañas</p>`;
  }
}

const _gdYearOpen = {};

function _gdRenderCampaignsByYear() {
  const container = document.getElementById("gd-campaigns-container");
  const countEl   = document.getElementById("gd-campaigns-count");
  if (!container) return;
  const today = new Date().toISOString().slice(0, 10);
  const curYear = String(new Date().getFullYear());

  if (!_gdOdooCampaigns.length) {
    container.innerHTML = `<p class="text-center text-slate-500 text-xs py-4">Sin campañas registradas</p>`;
    if (countEl) countEl.textContent = "";
    return;
  }
  if (countEl) countEl.textContent = `${_gdOdooCampaigns.length} campañas`;

  // Agrupar por año de inicio
  const byYear = {};
  for (const c of _gdOdooCampaigns) {
    const y = c.fecha_inicio?.slice(0, 4) || "Sin año";
    (byYear[y] = byYear[y] || []).push(c);
  }
  const years = Object.keys(byYear).sort((a, b) => b.localeCompare(a));

  // Por defecto abrir solo el año actual
  for (const y of years) {
    if (!(y in _gdYearOpen)) _gdYearOpen[y] = (y === curYear);
  }

  const rowsHtml = (camps) => camps.map(c => {
    const activa = c.fecha_fin >= today && c.fecha_inicio <= today;
    return `<tr class="border-b border-slate-800/60 ${activa ? "" : "opacity-60"}">
      <td class="py-2 pr-4 text-slate-200">${c.name}</td>
      <td class="py-2 pr-4 text-center text-slate-400 whitespace-nowrap">${_gdFmtDate(c.fecha_inicio)}</td>
      <td class="py-2 pr-4 text-center text-slate-400 whitespace-nowrap">${_gdFmtDate(c.fecha_fin)}</td>
      <td class="py-2 text-slate-300">${c.responsable || "—"}</td>
    </tr>`;
  }).join("");

  container.innerHTML = years.map(y => {
    const open = _gdYearOpen[y];
    const camps = byYear[y];
    return `
    <div class="mb-2">
      <button onclick="_gdToggleCampaignYear('${y}')"
        class="w-full flex items-center gap-2 px-2 py-2 text-left hover:bg-slate-700/30 rounded transition-colors">
        <span id="gd-cy-chev-${y}" class="text-slate-500 text-xs select-none">${open ? "▼" : "▶"}</span>
        <span class="text-sm font-semibold text-slate-200">${y}</span>
        <span class="text-xs text-slate-500">${camps.length} campaña${camps.length !== 1 ? "s" : ""}</span>
      </button>
      <div id="gd-cy-body-${y}" class="${open ? "" : "hidden"} overflow-x-auto">
        <table class="w-full text-xs mt-1">
          <thead>
            <tr class="text-slate-400 text-xs uppercase tracking-wider border-b border-slate-700">
              <th class="text-left py-1.5 pr-4 font-medium">Campaña</th>
              <th class="text-center py-1.5 pr-4 font-medium">Inicio</th>
              <th class="text-center py-1.5 pr-4 font-medium">Fin</th>
              <th class="text-left py-1.5 font-medium">Responsable</th>
            </tr>
          </thead>
          <tbody>${rowsHtml(camps)}</tbody>
        </table>
      </div>
    </div>`;
  }).join("");
}

function _gdToggleCampaignYear(year) {
  _gdYearOpen[year] = !_gdYearOpen[year];
  const body = document.getElementById(`gd-cy-body-${year}`);
  const chev = document.getElementById(`gd-cy-chev-${year}`);
  if (body) body.classList.toggle("hidden", !_gdYearOpen[year]);
  if (chev) chev.textContent = _gdYearOpen[year] ? "▼" : "▶";
}

function _gdToggleCalSection() {
  const body = document.getElementById("gd-cal-body");
  const chev = document.getElementById("gd-cal-chevron");
  if (!body) return;
  const hidden = body.classList.toggle("hidden");
  if (chev) chev.textContent = hidden ? "▶" : "▼";
  if (!hidden) _gdRenderCalendar();
}

function _gdFmtDate(iso) {
  if (!iso) return "—";
  const [y, m, d] = iso.split("-");
  return `${d}/${m}/${y}`;
}

function _gdAddAction() {
  const nameEl     = document.getElementById("gd-input-name");
  const dateFromEl = document.getElementById("gd-input-date-from");
  const dateToEl   = document.getElementById("gd-input-date-to");
  const name       = (nameEl?.value || "").trim();
  const dateFrom   = dateFromEl?.value || "";
  const dateTo     = dateToEl?.value || "";
  if (!name || !dateFrom) { alert("Completá el nombre y la fecha desde."); return; }
  if (dateTo && dateTo < dateFrom) { alert("La fecha hasta no puede ser anterior a la fecha desde."); return; }

  const actions = _gdLoad();
  const today   = new Date().toISOString().slice(0, 10);
  const end     = dateTo || dateFrom;
  actions.push({ id: Date.now(), name, date_from: dateFrom, date_to: dateTo, active: end >= today });
  _gdSave(actions);

  nameEl.value = ""; dateFromEl.value = ""; if (dateToEl) dateToEl.value = "";
  _gdRenderTable();
  _gdRenderCalendar();
}

function _gdToggleActive(id) {
  const actions = _gdLoad().map(a => a.id === id ? { ...a, active: !a.active } : a);
  _gdSave(actions);
  _gdRenderTable();
  _gdRenderCalendar();
}

function _gdDelete(id) {
  _gdSave(_gdLoad().filter(a => a.id !== id));
  _gdRenderTable();
  _gdRenderCalendar();
}

function _gdRenderTable(editingId = null) {
  const actions = _gdLoad().sort((a, b) => (a.date_from || a.date) < (b.date_from || b.date) ? 1 : -1);
  const tbody   = document.getElementById("gd-table-body");
  const countEl = document.getElementById("gd-count");
  if (countEl) countEl.textContent = `${actions.length} acción${actions.length !== 1 ? "es" : ""}`;
  if (!tbody) return;
  if (!actions.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="text-center py-8 text-slate-500">Sin acciones registradas</td></tr>`;
    return;
  }

  // Agrupar por año de date_from
  const byYear = {};
  actions.forEach(a => {
    const y = (a.date_from || a.date || "").slice(0, 4) || "Sin año";
    if (!byYear[y]) byYear[y] = [];
    byYear[y].push(a);
  });
  const years = Object.keys(byYear).sort((a, b) => b - a);

  // Estado de colapso por año (persiste en sesión)
  if (!window._gdYearCollapsed) window._gdYearCollapsed = {};
  years.forEach(y => { if (window._gdYearCollapsed[y] === undefined) window._gdYearCollapsed[y] = true; });

  tbody.innerHTML = years.flatMap(year => {
    const collapsed = window._gdYearCollapsed[year];
    const chev = collapsed ? "▶" : "▼";
    const header = `<tr class="bg-slate-800/60 cursor-pointer hover:bg-slate-700/60 transition-colors"
        onclick="_gdToggleYear('${year}')">
      <td colspan="6" class="py-1.5 px-2 text-xs font-semibold text-slate-400 uppercase tracking-wider select-none">
        <span class="mr-2">${chev}</span>${year}
        <span class="ml-2 text-slate-600 font-normal">(${byYear[year].length})</span>
      </td>
    </tr>`;
    if (collapsed) return [header];
    const rows = byYear[year].map(a => {
    const from     = a.date_from || a.date || "";
    const to       = a.date_to   || "";
    const isActive = a.active;

    if (a.id === editingId) {
      return `<tr id="gd-edit-row-${a.id}" class="bg-slate-700/30">
        <td class="py-2 pr-2"><input id="gd-edit-name-${a.id}" type="text" value="${fixStr(a.name)}"
          class="w-full bg-slate-700 border border-slate-600 text-slate-100 text-xs rounded px-2 py-1 focus:outline-none focus:border-slate-400"/></td>
        <td class="py-2 pr-2"><input id="gd-edit-from-${a.id}" type="date" value="${from}"
          class="bg-slate-700 border border-slate-600 text-slate-100 text-xs rounded px-2 py-1 focus:outline-none focus:border-slate-400"/></td>
        <td class="py-2 pr-2"><input id="gd-edit-to-${a.id}" type="date" value="${to}"
          class="bg-slate-700 border border-slate-600 text-slate-100 text-xs rounded px-2 py-1 focus:outline-none focus:border-slate-400"/></td>
        <td class="py-2 pr-2 text-center text-slate-500 text-xs">—</td>
        <td class="py-2 text-center whitespace-nowrap">
          <button onclick="_gdSaveEdit(${a.id})"
            class="px-2 py-0.5 rounded text-xs text-emerald-400 hover:text-emerald-200 hover:bg-slate-700 mr-1">✓ Guardar</button>
          <button onclick="_gdRenderTable()"
            class="px-2 py-0.5 rounded text-xs text-slate-400 hover:text-slate-200 hover:bg-slate-700">✕</button>
        </td>
      </tr>`;
    }

    const badge = isActive
      ? `<span class="px-2 py-0.5 rounded-full text-xs bg-emerald-900/50 text-emerald-400">Vigente</span>`
      : `<span class="px-2 py-0.5 rounded-full text-xs bg-slate-700 text-slate-500">Inactiva</span>`;
    return `<tr class="hover:bg-slate-700/20 transition-colors">
      <td class="py-2 pr-4 text-slate-100">${fixStr(a.name)}</td>
      <td class="py-2 pr-4 text-center text-slate-400">${_gdFmtDate(from)}</td>
      <td class="py-2 pr-4 text-center text-slate-400">${_gdFmtDate(to)}</td>
      <td class="py-2 pr-4 text-center">${badge}</td>
      <td class="py-2 text-center whitespace-nowrap">
        <button onclick="_gdRenderTable(${a.id})" title="Editar"
          class="px-2 py-0.5 rounded text-xs text-slate-400 hover:text-slate-200 hover:bg-slate-700 mr-1">✎</button>
        <button onclick="_gdToggleActive(${a.id})" title="${isActive ? 'Marcar inactiva' : 'Marcar vigente'}"
          class="px-2 py-0.5 rounded text-xs text-slate-400 hover:text-slate-200 hover:bg-slate-700 mr-1">
          ${isActive ? "⏸" : "▶"}
        </button>
        <button onclick="_gdDelete(${a.id})" title="Eliminar"
          class="px-2 py-0.5 rounded text-xs text-red-500 hover:text-red-300 hover:bg-slate-700">✕</button>
      </td>
    </tr>`;
    });
    return [header, ...rows];
  }).join("");
}

function _gdToggleYear(year) {
  if (!window._gdYearCollapsed) window._gdYearCollapsed = {};
  window._gdYearCollapsed[year] = !window._gdYearCollapsed[year];
  _gdRenderTable();
}

function _gdSaveEdit(id) {
  const name     = document.getElementById(`gd-edit-name-${id}`)?.value.trim();
  const dateFrom = document.getElementById(`gd-edit-from-${id}`)?.value;
  const dateTo   = document.getElementById(`gd-edit-to-${id}`)?.value;
  if (!name || !dateFrom) { alert("El nombre y la fecha desde son obligatorios."); return; }
  if (dateTo && dateTo < dateFrom) { alert("La fecha hasta no puede ser anterior a la fecha desde."); return; }
  const today = new Date().toISOString().slice(0, 10);
  const end   = dateTo || dateFrom;
  const actions = _gdLoad().map(a => a.id === id
    ? { ...a, name, date_from: dateFrom, date_to: dateTo, active: end >= today }
    : a);
  _gdSave(actions);
  _gdRenderTable();
  _gdRenderCalendar();
}

function _gdRenderCalendar() {
  const calEl   = document.getElementById("gd-calendar");
  const yearSel = document.getElementById("gd-cal-year");
  if (!calEl) return;

  const curY = new Date().getFullYear();
  if (yearSel && !yearSel.options.length) {
    for (let y = curY + 1; y >= curY - 2; y--) {
      const opt = document.createElement("option");
      opt.value = y; opt.textContent = y;
      if (y === curY) opt.selected = true;
      yearSel.appendChild(opt);
    }
  }
  const year   = parseInt(yearSel?.value || curY);
  const camps  = _gdOdooCampaigns;
  const MONTHS = ["Ene","Feb","Mar","Abr","May","Jun","Jul","Ago","Sep","Oct","Nov","Dic"];

  calEl.innerHTML = MONTHS.map((mName, idx) => {
    const m      = String(idx + 1).padStart(2, "0");
    const mStart = `${year}-${m}-01`;
    const mEnd   = `${year}-${m}-31`;
    const active = camps.filter(c => c.fecha_inicio <= mEnd && c.fecha_fin >= mStart);
    const isNow  = (new Date().getFullYear() === year && new Date().getMonth() === idx);

    const items = active.length
      ? active.map(c => {
          const today = new Date().toISOString().slice(0, 10);
          const running = c.fecha_inicio <= today && c.fecha_fin >= today;
          const dot = running
            ? `<span class="inline-block w-1.5 h-1.5 rounded-full bg-emerald-400 mr-1 flex-shrink-0 mt-0.5"></span>`
            : `<span class="inline-block w-1.5 h-1.5 rounded-full bg-slate-500 mr-1 flex-shrink-0 mt-0.5"></span>`;
          return `<div class="flex items-start text-xs leading-tight">${dot}<span class="text-slate-300 truncate">${fixStr(c.name)}</span></div>`;
        }).join("")
      : `<div class="text-slate-600 text-xs">—</div>`;

    const border = isNow ? "border-2 border-cyan-500/50" : "border border-slate-700/50";
    const bg     = active.length ? "bg-slate-800/60" : "bg-slate-800/20";
    return `<div class="rounded-lg p-2 ${bg} ${border}">
      <div class="text-slate-400 text-xs font-semibold mb-1.5 ${isNow ? "text-cyan-400" : ""}">${mName}</div>
      <div class="space-y-0.5">${items}</div>
    </div>`;
  }).join("");
}

// Boot: verify auth first, then start the dashboard
initAuth().then(ok => {
  if (!ok) return; // redirected to /login
  _applyGestionMode();
  const promises = [loadStageOptions(), _loadObjectivos(), _loadCardLayout()];
  // Only load tag filter in vieja (full) mode
  const _gMode = dashboardStorage.getItem("gestion_mode") || "nueva";
  if (_gMode === "vieja") promises.unshift(loadGlobalTagFilter());
  Promise.all(promises)
    .then(() => {
      renderObjectivosProgress();
      _initCardDrag();
      _initTabFeedback();
      refreshAll();
    });
});



// ---------------------------------------------------------------------------
// Tab: FORECAST
// ---------------------------------------------------------------------------
let _fcData        = null;
let _fcSelViews    = new Set();   // "servicios" | "licencias" (vacío = todos)
let _fcTipo        = "all";       // "all" | "bi" | "nn"
let _fcMetric      = "horas";
let _fcWeight      = "total";
let _fcChartView   = "chart";
let _fcDateField   = "deadline";  // "deadline" | "ajustado"
let _fcSelSellers     = new Set();
let _fcSelStageGroups = new Set(); // "target" | "prospecto" | "oportunidad"
let _fcChart       = null;

async function _fcInit() {
  if (_fcData) { _fcRender(); return; }
  const content = document.getElementById("fc-content");
  if (content) content.innerHTML = `<div class="p-8 text-center text-slate-400 text-sm">Cargando datos...</div>`;
  try {
    const res = await fetch(`${API_BASE}/crm/forecast`, {
      headers: { "Accept": "application/json" }
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    _fcData = await res.json();
    _fcBuildFilterBtns();
    _fcRender();
  } catch (e) {
    if (content) content.innerHTML = `<div class="p-8 text-center text-red-400 text-sm">Error: ${e.message}</div>`;
  }
}

function _fcBuildFilterBtns() {
  if (!_fcData) return;
  _fcUpdateViewBtns();
  _fcRebuildSellerBtns();
  _fcRebuildStageBtns();
}

function _fcRebuildStageBtns() {
  const stageDiv = document.getElementById("fc-stage-btns");
  if (!stageDiv || !_fcData) return;

  const allStages = _fcData.stages || [];
  const prospectoStages  = allStages.filter(s => /^1/.test(s.trim()));
  const oportunidadStages = allStages.filter(s => /^[2-9]/.test(s.trim()));
  const hasTarget = allStages.some(s => s.trim().toLowerCase() === "target");

  // Grupos a mostrar según subtipo
  // BI: Target | Prospecto | Oportunidad
  // NN: Prospecto | Oportunidad
  // all/otros: Target | Prospecto | Oportunidad
  const showTarget = _fcTipo !== "nn" && hasTarget;

  const groups = [];
  if (showTarget) groups.push({ key: "target", label: "Target", hint: "" });
  const oppNames = oportunidadStages.map(s => s.replace(/^\d+[-.\s]*/,"").trim());
  const oppHint = oppNames.length > 1 ? `${oppNames[0]} → ${oppNames[oppNames.length-1]}`
                : oppNames.length === 1 ? oppNames[0] : "";
  groups.push({ key: "prospecto",   label: "Prospecto",   hint: "" });
  groups.push({ key: "oportunidad", label: "Oportunidad", hint: oppHint });

  stageDiv.innerHTML = groups.map(g => {
    const isActive = _fcSelStageGroups.has(g.key);
    const cls = isActive ? _fcActiveBtn : _fcInactiveBtn;
    const label = g.hint ? `${g.label} <span class="opacity-50 font-normal">(${g.hint})</span>` : g.label;
    return `<button data-group="${g.key}" onclick="_fcToggleStageGroup(this)"
      class="fc-stage-btn ${cls}">${label}</button>`;
  }).join("");
}

function _fcUpdateViewBtns() {
  const inactive = "px-2.5 py-1 rounded text-xs font-medium bg-transparent text-slate-400 hover:text-slate-200";
  const active   = "px-2.5 py-1 rounded text-xs font-medium dw-btn-primary";
  document.getElementById("fc-view-btn-servicios")?.setAttribute("class", _fcSelViews.has("servicios") ? active : inactive);
  document.getElementById("fc-view-btn-licencias")?.setAttribute("class", _fcSelViews.has("licencias") ? active : inactive);
  document.getElementById("fc-subtipo-btn-all")?.setAttribute("class", _fcTipo === "all" ? active : inactive);
  document.getElementById("fc-subtipo-btn-bi")?.setAttribute("class",  _fcTipo === "bi"  ? active : inactive);
  document.getElementById("fc-subtipo-btn-nn")?.setAttribute("class",  _fcTipo === "nn"  ? active : inactive);
}

function _fcRebuildSellerBtns() {
  const sellerDiv = document.getElementById("fc-seller-btns");
  if (!sellerDiv || !_fcData) return;
  // Opps que cumplen solo el filtro de view/tipo (no el de vendedor/etapa)
  const tipoFiltered = (_fcData.opps || []).filter(o => {
    if (!_fcIsAllowedStage(o.stage)) return false;
    return _fcMatchesTipo(o);
  });
  const availableSellers = [...new Set(tipoFiltered.map(o => o.seller).filter(Boolean))].sort();
  sellerDiv.innerHTML = availableSellers.map(s => {
    const isActive = _fcSelSellers.has(s);
    return `<button data-seller="${s}" onclick="_fcToggleSeller(this)"
      class="fc-seller-btn ${isActive ? _fcActiveBtn : _fcInactiveBtn}">${s}</button>`;
  }).join("");
  _fcSelSellers.forEach(s => { if (!availableSellers.includes(s)) _fcSelSellers.delete(s); });
}

function _fcMatchesTipo(o) {
  const isLic  = o.tipo_filtro === "licencias";
  const isServ = !isLic;

  // Si hay views seleccionadas, filtrar por ellas
  if (_fcSelViews.size > 0) {
    if (isLic  && !_fcSelViews.has("licencias")) return false;
    if (isServ && !_fcSelViews.has("servicios")) return false;
  }

  // Subtipo solo aplica a servicios
  if (isServ) {
    if (_fcTipo === "bi") return o.tipo_filtro === "base";
    if (_fcTipo === "nn") return o.tipo_filtro === "new";
  }

  return true;
}

const _fcActiveBtn  = "px-2.5 py-1 rounded text-xs font-medium dw-btn-primary border border-transparent";
const _fcInactiveBtn = "px-2.5 py-1 rounded text-xs font-medium bg-slate-800 border border-slate-700 text-slate-400 hover:text-slate-200 transition-colors";

function _fcSetView(view) {
  // Excluyente: si ya está activo lo deselecciona, si no reemplaza el anterior
  if (_fcSelViews.has(view)) { _fcSelViews.clear(); }
  else { _fcSelViews.clear(); _fcSelViews.add(view); }
  _fcTipo = "all";
  _fcSelSellers.clear();
  _fcSelStageGroups.clear();
  _fcAutoMetric();
  _fcUpdateViewBtns();
  _fcRebuildSellerBtns();
  _fcRebuildStageBtns();
  _fcRender();
  // Sincronizar Plan vs Real con el mismo filtro
  _fcRenderPvR();
}

function _fcSetTipo(tipo) {
  _fcTipo = tipo;
  _fcSelSellers.clear();
  _fcSelStageGroups.clear();
  _fcUpdateViewBtns();
  _fcRebuildSellerBtns();
  _fcRebuildStageBtns();
  _fcRender();
  _fcRenderPvR();
}

function _fcToggleSeller(btn) {
  const s = btn.dataset.seller;
  if (_fcSelSellers.has(s)) _fcSelSellers.delete(s); else _fcSelSellers.add(s);
  btn.className = _fcSelSellers.has(s) ? "fc-seller-btn " + _fcActiveBtn : "fc-seller-btn " + _fcInactiveBtn;
  _fcRender();
}

function _fcToggleStageGroup(btn) {
  const g = btn.dataset.group;
  if (_fcSelStageGroups.has(g)) _fcSelStageGroups.delete(g); else _fcSelStageGroups.add(g);
  btn.className = "fc-stage-btn " + (_fcSelStageGroups.has(g) ? _fcActiveBtn : _fcInactiveBtn);
  _fcRender();
}

function _fcAutoMetric() {
  // importe solo si exclusivamente licencias seleccionadas (y sin servicios)
  const onlyLic = _fcSelViews.size === 1 && _fcSelViews.has("licencias");
  if (onlyLic) {
    const hasIngreso = (_fcData?.opps || []).some(o =>
      o.tipo_filtro === "licencias" && _fcIsAllowedStage(o.stage) && (o.ingreso || 0) > 0
    );
    _fcMetric = hasIngreso ? "importe" : "horas";
  } else {
    _fcMetric = "horas";
  }
}

function _fcSetWeight(btn) {
  _fcWeight = btn.dataset.weight;
  document.querySelectorAll(".fc-weight-btn").forEach(b => {
    b.className = "fc-weight-btn px-2.5 py-1 rounded text-xs font-medium " +
      (b === btn ? "dw-btn-primary" : "bg-transparent text-slate-400 hover:text-slate-200");
  });
  _fcRender();
}

function _fcSetDate(btn) {
  _fcDateField = btn.dataset.date;
  document.querySelectorAll(".fc-date-btn").forEach(b => {
    b.className = "fc-date-btn px-2.5 py-1 rounded text-xs font-medium " +
      (b === btn ? "dw-btn-primary" : "bg-transparent text-slate-400 hover:text-slate-200");
  });
  _fcRender();
}


function _fcClearFilters() {
  _fcSelViews.clear();
  _fcTipo = "all";
  _fcSelSellers.clear();
  _fcSelStageGroups.clear();
  _fcAutoMetric();
  _fcUpdateViewBtns();
  _fcRebuildSellerBtns();
  _fcRebuildStageBtns();
  _fcRender();
}

function _fcGetDate(o) {
  if (_fcDateField === "ajustado") return o.cierre_ajust || o.deadline || "";
  return o.deadline || o.cierre_ajust || "";
}

function _fcIsAllowedStage(s) {
  if (!s) return false;
  const t = s.trim();
  return /^\d/.test(t) || t.toLowerCase() === "target";
}

function _fcStageGroup(s) {
  if (!s) return null;
  const t = s.trim();
  if (t.toLowerCase() === "target") return "target";
  if (/^1/.test(t)) return "prospecto";
  if (/^[2-9]/.test(t)) return "oportunidad";
  return null;
}

function _fcGetFiltered() {
  if (!_fcData) return [];
  return (_fcData.opps || []).filter(o => {
    if (!_fcIsAllowedStage(o.stage)) return false;
    if (!_fcMatchesTipo(o)) return false;
    if (_fcSelSellers.size && !_fcSelSellers.has(o.seller)) return false;
    if (_fcSelStageGroups.size && !_fcSelStageGroups.has(_fcStageGroup(o.stage))) return false;
    return true;
  });
}

function _fcVal(o) {
  const base = _fcMetric === "horas" ? (o.horas || 0) : (o.ingreso || 0);
  return _fcWeight === "pct" ? base * (o.probability / 100) : base;
}

function _fcFmt(v) {
  if (_fcMetric === "importe") return "$" + Math.round(v).toLocaleString("es-AR");
  return (Math.round(v * 10) / 10).toLocaleString("es-AR") + " hs";
}

function _fcRender() {
  const opps = _fcGetFiltered();

  // ── KPIs ─────────────────────────────────────────────────────────────────
  const totalVal   = opps.reduce((s, o) => s + _fcVal(o), 0);
  const withVal    = opps.filter(o => (_fcMetric === "horas" ? o.horas : o.ingreso) > 0).length;
  const avgProb    = opps.length ? Math.round(opps.reduce((s,o) => s + o.probability, 0) / opps.length) : 0;
  const metricLbl  = _fcWeight === "pct" ? (_fcMetric === "horas" ? "Hs ponderadas" : "$ ponderado") :
                                           (_fcMetric === "horas" ? "Horas totales" : "$ total");
  const kpiRow = document.getElementById("fc-kpi-row");
  if (kpiRow) kpiRow.innerHTML = [
    ["Oportunidades", opps.length],
    ["Con " + (_fcMetric === "horas" ? "horas" : "importe"), withVal + " / " + opps.length],
    [metricLbl, _fcFmt(totalVal)],
    ["Prob. promedio", avgProb + "%"],
  ].map(([label, val]) => `
    <div class="card rounded-xl px-4 py-3">
      <div class="text-xs text-slate-400 mb-1">${label}</div>
      <div class="text-xl font-bold text-slate-100">${val}</div>
    </div>`).join("");

  _fcRenderChart(opps);
  _fcRenderPvR();
}

function _fcRenderChart(opps) {
  const content = document.getElementById("fc-content");
  if (!content) return;

  // Group by month of the selected date field
  const byMonth = {};
  opps.forEach(o => {
    const d = _fcGetDate(o);
    if (!d) return;
    const m = d.slice(0, 7);
    byMonth[m] = (byMonth[m] || 0) + _fcVal(o);
  });

  const months = Object.keys(byMonth).sort();
  if (!months.length) {
    content.innerHTML = `<div class="p-8 text-center text-slate-400 text-sm">Sin datos con fecha de cierre</div>`;
    return;
  }

  const today = new Date();
  const todayStr = today.toISOString().slice(0, 7);

  const labels = months.map(m => {
    const [y, mo] = m.split("-");
    return new Date(+y, +mo - 1, 1).toLocaleString("es-AR", { month: "short", year: "2-digit" });
  });
  const values = months.map(m => Math.round(byMonth[m] * 10) / 10);
  const colors = months.map(m => m < todayStr ? "rgba(100,116,139,0.6)" : "rgba(99,102,241,0.75)");
  const borders = months.map(m => m < todayStr ? "rgba(100,116,139,0.8)" : "rgba(129,140,248,1)");

  content.innerHTML = `<div class="p-5">
    <div style="position:relative;height:320px;">
      <canvas id="fc-bar-canvas"></canvas>
    </div>
    <div id="fc-month-detail" class="mt-4"></div>
  </div>`;

  if (_fcChart) { try { _fcChart.destroy(); } catch(e){} _fcChart = null; }

  const ctx = document.getElementById("fc-bar-canvas")?.getContext("2d");
  if (!ctx) return;

  _fcChart = new Chart(ctx, {
    type: "bar",
    data: {
      labels,
      datasets: [{
        label: _fcWeight === "pct" ? "Ponderado" : "Total",
        data: values,
        backgroundColor: colors,
        borderColor: borders,
        borderWidth: 1.5,
        borderRadius: 4,
      }]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: ctx => {
              const v = ctx.parsed.y;
              return _fcMetric === "importe"
                ? " $" + Math.round(v).toLocaleString("es-AR")
                : " " + v.toLocaleString("es-AR") + " hs";
            }
          }
        }
      },
      scales: {
        x: { grid: { color: "rgba(100,116,139,0.15)" }, ticks: { color: "#94a3b8", font: { size: 11 } } },
        y: {
          grid: { color: "rgba(100,116,139,0.15)" },
          ticks: {
            color: "#94a3b8", font: { size: 11 },
            callback: v => _fcMetric === "importe" ? "$" + Math.round(v).toLocaleString("es-AR") : v + " hs"
          }
        }
      },
      onClick: (evt, els) => {
        if (!els.length) return;
        const m = months[els[0].index];
        const [y, mo] = m.split("-");
        const label = new Date(+y, +mo - 1, 1).toLocaleString("es-AR", { month: "long", year: "numeric" });
        const mOpps = opps.filter(o => (_fcGetDate(o) || "").startsWith(m));
        _fcShowMonthDetail(m, label, mOpps);
      }
    }
  });
}

let _fcDetailMonth        = null;
let _fcDetailFilterSellers = new Set();
let _fcDetailFilterStages  = new Set();
let _fcDetailOpps          = [];

function _fcShowMonthDetail(m, label, opps) {
  if (_fcDetailMonth === m) {
    _fcDetailMonth = null;
    _fcDetailFilterSellers.clear();
    _fcDetailFilterStages.clear();
    _fcDetailOpps = [];
    const el = document.getElementById("fc-month-detail");
    if (el) el.innerHTML = "";
    return;
  }
  _fcDetailMonth = m;
  _fcDetailFilterSellers.clear();
  _fcDetailFilterStages.clear();
  _fcDetailOpps = opps;
  _fcRenderMonthDetail(label, opps);
}

function _fcRenderMonthDetail(label, opps) {
  const el = document.getElementById("fc-month-detail");
  if (!el) return;

  const isLicMode = _fcSelViews.size === 1 && _fcSelViews.has("licencias");

  const sellers = [...new Set(opps.map(o => o.seller).filter(Boolean))].sort();
  const stages  = [...new Set(opps.map(o => o.stage).filter(Boolean))].sort();

  const filtered = opps.filter(o =>
    (!_fcDetailFilterSellers.size || _fcDetailFilterSellers.has(o.seller)) &&
    (!_fcDetailFilterStages.size  || _fcDetailFilterStages.has(o.stage))
  );
  const sorted = [...filtered].sort((a, b) => (_fcGetDate(a) || "").localeCompare(_fcGetDate(b) || ""));

  const sellerBtns = sellers.map(s =>
    `<button onclick="_fcDetailFilter('seller','${s.replace(/'/g,"\\'")}',this)"
      class="fc-dfs px-2 py-0.5 rounded text-xs font-medium transition-colors ${_fcDetailFilterSellers.has(s) ? "dw-btn-primary" : "bg-slate-700 text-slate-300 hover:bg-slate-600"}">${s}</button>`
  ).join("");

  const stageBtns = stages.map(s =>
    `<button onclick="_fcDetailFilter('stage','${s.replace(/'/g,"\\'")}',this)"
      class="fc-dfs px-2 py-0.5 rounded text-xs font-medium transition-colors ${_fcDetailFilterStages.has(s) ? "dw-btn-primary" : "bg-slate-700 text-slate-300 hover:bg-slate-600"}">${s}</button>`
  ).join("");

  let rows, totalRow;
  if (isLicMode) {
    const totalImporte = sorted.reduce((s, o) => s + (o.ingreso > 0 ? o.ingreso : 0), 0);
    rows = sorted.map(o => {
      const d = _fcGetDate(o);
      const importe = o.ingreso > 0 ? "$" + o.ingreso.toLocaleString("es-AR") : "—";
      return `<tr class="border-b border-slate-800/40 hover:bg-slate-800/20">
        <td class="pl-4 pr-3 py-1.5 text-slate-300 max-w-xs truncate">${o.name}</td>
        <td class="px-3 py-1.5 text-slate-400 whitespace-nowrap">${d ? d.split("-").reverse().join("/") : "—"}</td>
        <td class="px-3 py-1.5 text-slate-400">${o.seller}</td>
        <td class="px-3 py-1.5 text-slate-400">${o.stage}</td>
        <td class="px-4 py-1.5 text-right font-medium text-emerald-300">${importe}</td>
      </tr>`;
    }).join("");
    totalRow = `<tr class="border-t border-slate-600 bg-slate-800/40 font-semibold">
      <td class="pl-4 pr-3 py-2 text-slate-300" colspan="4">Total (${sorted.length} oportunidades)</td>
      <td class="px-4 py-2 text-right text-emerald-300">${totalImporte > 0 ? "$" + totalImporte.toLocaleString("es-AR") : "—"}</td>
    </tr>`;
  } else {
    const totalHoras = sorted.reduce((s, o) => s + (o.horas > 0 ? o.horas : 0), 0);
    const totalPond  = sorted.reduce((s, o) => {
      const p = o.horas > 0 ? Math.round(o.horas * o.probability / 100 * 10) / 10 : 0;
      return s + p;
    }, 0);
    rows = sorted.map(o => {
      const d = _fcGetDate(o);
      const hsPond = o.horas > 0 ? Math.round(o.horas * o.probability / 100 * 10) / 10 : 0;
      return `<tr class="border-b border-slate-800/40 hover:bg-slate-800/20">
        <td class="pl-4 pr-3 py-1.5 text-slate-300 max-w-xs truncate">${o.name}</td>
        <td class="px-3 py-1.5 text-slate-400 whitespace-nowrap">${d ? d.split("-").reverse().join("/") : "—"}</td>
        <td class="px-3 py-1.5 text-slate-400">${o.seller}</td>
        <td class="px-3 py-1.5 text-slate-400">${o.stage}</td>
        <td class="px-3 py-1.5 text-right font-medium text-slate-200">${o.horas > 0 ? o.horas.toLocaleString("es-AR") + " hs" : "—"}</td>
        <td class="px-4 py-1.5 text-right text-indigo-300">${hsPond > 0 ? hsPond.toLocaleString("es-AR") + " hs" : "—"}</td>
      </tr>`;
    }).join("");
    totalRow = `<tr class="border-t border-slate-600 bg-slate-800/40 font-semibold">
      <td class="pl-4 pr-3 py-2 text-slate-300" colspan="4">Total (${sorted.length} oportunidades)</td>
      <td class="px-3 py-2 text-right text-slate-200">${totalHoras > 0 ? totalHoras.toLocaleString("es-AR") + " hs" : "—"}</td>
      <td class="px-4 py-2 text-right text-indigo-300">${totalPond > 0 ? Math.round(totalPond * 10) / 10 + " hs" : "—"}</td>
    </tr>`;
  }

  const colCount = isLicMode ? 5 : 6;

  el.innerHTML = `<div class="border border-slate-700 rounded-xl overflow-hidden">
    <div class="flex items-center justify-between px-4 py-2.5 bg-slate-800/60 border-b border-slate-700">
      <span class="text-sm font-semibold text-slate-200 capitalize">${label} · ${filtered.length} oportunidades</span>
      <button onclick="_fcShowMonthDetail(_fcDetailMonth,'',[])" class="text-slate-500 hover:text-slate-300 text-lg leading-none">×</button>
    </div>
    ${sellers.length > 1 || stages.length > 1 ? `
    <div class="flex flex-wrap gap-3 px-4 py-2 bg-slate-800/30 border-b border-slate-700/50 text-xs">
      ${sellers.length > 1 ? `<div class="flex items-center gap-1.5"><span class="text-slate-500">Vendedor:</span>${sellerBtns}</div>` : ""}
      ${stages.length > 1  ? `<div class="flex items-center gap-1.5"><span class="text-slate-500">Etapa:</span>${stageBtns}</div>` : ""}
    </div>` : ""}
    <div class="overflow-x-auto">
      <table class="w-full text-xs">
        <thead class="bg-slate-800/40 border-b border-slate-700">
          <tr>
            <th class="pl-4 pr-3 py-2 text-left text-slate-500 font-medium">Oportunidad</th>
            <th class="px-3 py-2 text-left text-slate-500 font-medium">Fecha</th>
            <th class="px-3 py-2 text-left text-slate-500 font-medium">Vendedor</th>
            <th class="px-3 py-2 text-left text-slate-500 font-medium">Etapa</th>
            ${isLicMode
              ? `<th class="px-4 py-2 text-right text-slate-500 font-medium">Importe</th>`
              : `<th class="px-3 py-2 text-right text-slate-500 font-medium">Horas</th>
                 <th class="px-4 py-2 text-right text-slate-500 font-medium">Hs pond.</th>`}
          </tr>
        </thead>
        <tbody>
          ${rows || `<tr><td colspan="${colCount}" class="px-4 py-6 text-center text-slate-500">Sin resultados</td></tr>`}
          ${sorted.length > 0 ? totalRow : ""}
        </tbody>
      </table>
    </div>
  </div>`;
}

function _fcDetailFilter(type, val) {
  const set = type === "seller" ? _fcDetailFilterSellers : _fcDetailFilterStages;
  if (set.has(val)) set.delete(val); else set.add(val);
  const [y, mo] = _fcDetailMonth.split("-");
  const label = new Date(+y, +mo - 1, 1).toLocaleString("es-AR", { month: "long", year: "numeric" });
  _fcRenderMonthDetail(label, _fcDetailOpps);
}


function _fcRenderList(opps) {
  const content = document.getElementById("fc-content");
  if (!content) return;

  const sorted = [...opps].sort((a, b) => {
    const da = _fcGetDate(a), db = _fcGetDate(b);
    if (!da && !db) return 0;
    if (!da) return 1; if (!db) return -1;
    return da.localeCompare(db);
  });

  const todayStr = new Date().toISOString().slice(0, 10);
  let lastMonth = "", html = `<div class="overflow-x-auto"><table class="w-full text-xs">
    <thead class="bg-slate-800/60 border-b border-slate-700 sticky top-0">
      <tr>
        <th class="px-4 py-2.5 text-left text-slate-400">Oportunidad</th>
        <th class="px-3 py-2.5 text-left text-slate-400">Cliente</th>
        <th class="px-3 py-2.5 text-left text-slate-400">Vendedor</th>
        <th class="px-3 py-2.5 text-left text-slate-400">Etapa</th>
        <th class="px-3 py-2.5 text-right text-slate-400">Prob.</th>
        <th class="px-3 py-2.5 text-right text-slate-400">${_fcMetric === "horas" ? "Horas" : "Importe"}</th>
        ${_fcWeight === "pct" ? `<th class="px-3 py-2.5 text-right text-slate-400">Ponderado</th>` : ""}
        <th class="px-4 py-2.5 text-right text-slate-400">${_fcDateField === "ajustado" ? "Cierre ajustado" : "Cierre esp."}</th>
      </tr>
    </thead><tbody>`;

  sorted.forEach(o => {
    const d = _fcGetDate(o);
    const m = d ? d.slice(0, 7) : "__";
    if (m !== lastMonth) {
      lastMonth = m;
      const lbl = m === "__" ? "Sin fecha" : (() => {
        const [y, mo] = m.split("-");
        return new Date(+y, +mo - 1, 1).toLocaleString("es-AR", { month: "long", year: "numeric" });
      })();
      html += `<tr class="bg-slate-800/50 border-b border-slate-700">
        <td colspan="${_fcWeight === "pct" ? 8 : 7}" class="px-4 py-1.5 font-semibold text-slate-300 capitalize text-xs tracking-wide">${lbl}</td>
      </tr>`;
    }
    const base = _fcMetric === "horas" ? (o.horas || 0) : (o.ingreso || 0);
    const pond = base * (o.probability / 100);
    const pc   = o.probability >= 70 ? "text-green-400" : o.probability >= 40 ? "text-yellow-400" : "text-slate-400";
    const old  = d && d < todayStr ? "opacity-50" : "";
    html += `<tr class="border-b border-slate-800 hover:bg-slate-800/40 ${old}">
      <td class="px-4 py-2 text-slate-200 max-w-xs truncate">${o.name}</td>
      <td class="px-3 py-2 text-slate-400">${o.client}</td>
      <td class="px-3 py-2 text-slate-400">${o.seller}</td>
      <td class="px-3 py-2 text-slate-400">${o.stage}</td>
      <td class="px-3 py-2 text-right ${pc}">${o.probability}%</td>
      <td class="px-3 py-2 text-right text-slate-200">${base > 0 ? _fcFmt(base) : "—"}</td>
      ${_fcWeight === "pct" ? `<td class="px-3 py-2 text-right text-indigo-300">${base > 0 ? _fcFmt(pond) : "—"}</td>` : ""}
      <td class="px-4 py-2 text-right text-slate-400">${d ? d.split("-").reverse().join("/") : "—"}</td>
    </tr>`;
  });

  html += `</tbody></table></div>`;
  content.innerHTML = html;
}

// ── Plan vs Real ─────────────────────────────────────────────────────────────
let _pvrChart       = null;
let _pvrYear        = new Date().getFullYear();
let _pvrTipos       = new Set();
let _pvrSeller      = "";
let _pvrSelMonth    = null;   // mes seleccionado para detalle
let _pvrPlanOpps    = [];     // opps planificadas del render actual
let _pvrRealOpps    = [];     // opps ganadas del render actual

const _PVR_TIPOS = [
  { key: "licencias", label: "Licencias" },
  { key: "servicios", label: "Servicios" },
  { key: "base",      label: "Base Instalada" },
  { key: "new",       label: "New Names" },
];

function _fcRenderPvR() {
  const el = document.getElementById("fc-pvr");
  if (!el || !_fcData) return;

  const wonOpps   = _fcData.won_opps || [];
  const allOpps   = _fcData.opps     || [];

  // Años disponibles
  const years = [...new Set([
    ...allOpps.map(o => (o.deadline || o.cierre_ajust || "").slice(0, 4)).filter(y => y >= "2020"),
    ...wonOpps.map(o => (o.date_closed || "").slice(0, 4)).filter(y => y >= "2020"),
  ])].sort();

  if (!years.length) { el.innerHTML = ""; return; }
  if (!years.includes(String(_pvrYear))) _pvrYear = +years[years.length - 1];

  const yr = String(_pvrYear);

  // Helper: usa la misma lógica que el forecast (servicios/licencias + bi/nn)
  const _pvrMatchesTipo = o => _fcMatchesTipo(o);

  // Vendedores disponibles filtrados por tipo y año
  const sellers = [...new Set([
    ...allOpps.filter(o => (o.deadline||o.cierre_ajust||"").startsWith(yr) && _fcIsAllowedStage(o.stage)
        && _pvrMatchesTipo(o)).map(o => o.seller).filter(Boolean),
    ...wonOpps.filter(o => (o.date_closed||"").startsWith(yr)
        && _pvrMatchesTipo(o)).map(o => o.seller).filter(Boolean),
  ])].sort();

  // Fecha efectiva para plan (deadline con fallback a cierre_ajust)
  const pvrPlanDate = o => o.deadline || o.cierre_ajust || "";

  // Filtrar opps para el plan (todas las etapas, solo año y tipo)
  const planOpps = allOpps.filter(o => {
    const d = pvrPlanDate(o);
    if (!d.startsWith(yr)) return false;
    if (!_pvrMatchesTipo(o)) return false;
    if (_pvrSeller && o.seller !== _pvrSeller) return false;
    return true;
  });

  // Filtrar ganadas (stage is_won, no aplicar _fcIsAllowedStage)
  const realOpps = wonOpps.filter(o => {
    const d = o.date_closed || "";
    if (!d.startsWith(yr)) return false;
    if (!_pvrMatchesTipo(o)) return false;
    if (_pvrSeller && o.seller !== _pvrSeller) return false;
    return true;
  });

  // Guardar para detalle
  _pvrPlanOpps = planOpps;
  _pvrRealOpps = realOpps;

  // Determinar métrica: licencias → ingreso ($), servicios → horas
  const isLicView = _fcSelViews.size === 1 && _fcSelViews.has("licencias");
  const pvrMetric = o => isLicView ? (o.ingreso || 0) : (o.horas || 0);
  const pvrUnit   = isLicView ? "$" : "hs";
  const pvrTitle  = isLicView ? "Plan vs Real · Ingresos" : "Plan vs Real · Horas";

  // Agrupar por mes
  const planByMonth = {}, realByMonth = {};
  planOpps.forEach(o => { const m = pvrPlanDate(o).slice(5,7); planByMonth[m] = (planByMonth[m]||0) + pvrMetric(o); });
  realOpps.forEach(o => { const m = o.date_closed.slice(5,7); realByMonth[m] = (realByMonth[m]||0) + pvrMetric(o); });

  const allMonths = [...new Set([...Object.keys(planByMonth), ...Object.keys(realByMonth)])].sort();

  // ── Render HTML ──────────────────────────────────────────────────────────
  const yearBtns = years.map(y =>
    `<button onclick="_pvrSetYear(${y})" class="px-2.5 py-1 rounded text-xs font-medium transition-colors ${+y === _pvrYear ? "dw-btn-primary" : "bg-slate-700 text-slate-300 hover:bg-slate-600"}">${y}</button>`
  ).join("");

  // Los botones de tipo los heredamos del forecast (Servicios / Licencias + bi/nn)
  const tipoLabels = [];
  if (_fcSelViews.size) _fcSelViews.forEach(v => tipoLabels.push(v.charAt(0).toUpperCase() + v.slice(1)));
  else tipoLabels.push("Todos");
  if (_fcTipo === "bi") tipoLabels.push("Base Instalada");
  else if (_fcTipo === "nn") tipoLabels.push("New Names");
  const viewLabel = tipoLabels.join(" · ");

  const sellerBtns = sellers.map(s =>
    `<button onclick="_pvrToggleSeller('${s.replace(/'/g,"\\'")}',this)" class="px-2 py-0.5 rounded text-xs font-medium transition-colors ${_pvrSeller === s ? "dw-btn-primary" : "bg-slate-700 text-slate-300 hover:bg-slate-600"}">${s}</button>`
  ).join("");

  el.innerHTML = `
    <div class="px-5 py-3 border-b border-slate-700 space-y-2">
      <div class="flex items-center justify-between">
        <span class="text-sm font-semibold text-slate-200">${pvrTitle}</span>
        <div class="flex items-center gap-1.5">${yearBtns}</div>
      </div>
      <div class="flex flex-wrap gap-3 text-xs items-center">
        <span class="text-slate-500">Tipo: <span class="text-slate-300 font-medium">${viewLabel}</span></span>
        ${sellers.length > 1 ? `<div class="flex items-center gap-1.5"><span class="text-slate-500">Vendedor:</span>${sellerBtns}</div>` : ""}
      </div>
    </div>
    <div class="p-5">
      <div class="flex gap-4 text-xs text-slate-400 mb-3">
        <span class="flex items-center gap-1.5"><span class="inline-block w-3 h-3 rounded-sm bg-indigo-500/80"></span>Planificado</span>
        <span class="flex items-center gap-1.5"><span class="inline-block w-3 h-3 rounded-sm bg-emerald-500/80"></span>Ganado</span>
      </div>
      ${!allMonths.length
        ? `<div class="py-8 text-center text-slate-400 text-sm">Sin datos para ${yr}</div>`
        : `<div style="position:relative;height:280px;"><canvas id="pvr-canvas"></canvas></div>
           <div id="pvr-month-detail" class="mt-4"></div>`
      }
    </div>`;

  if (_pvrChart) { try { _pvrChart.destroy(); } catch(e){} _pvrChart = null; }
  if (!allMonths.length) return;

  const ctx = document.getElementById("pvr-canvas")?.getContext("2d");
  if (!ctx) return;

  const labels   = allMonths.map(m => new Date(+yr, +m - 1, 1).toLocaleString("es-AR", { month: "short" }));
  const planVals = allMonths.map(m => Math.round((planByMonth[m]||0) * 10) / 10);
  const realVals = allMonths.map(m => Math.round((realByMonth[m]||0) * 10) / 10);

  _pvrChart = new Chart(ctx, {
    type: "bar",
    data: {
      labels,
      datasets: [
        { label: "Planificado", data: planVals, backgroundColor: "rgba(99,102,241,0.7)",  borderColor: "rgba(129,140,248,1)", borderWidth: 1.5, borderRadius: 3 },
        { label: "Ganado",      data: realVals, backgroundColor: "rgba(16,185,129,0.7)",  borderColor: "rgba(52,211,153,1)",  borderWidth: 1.5, borderRadius: 3 },
      ]
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: { label: c => ` ${c.parsed.y.toLocaleString("es-AR")} ${pvrUnit}` } }
      },
      scales: {
        x: { grid: { color: "rgba(100,116,139,0.15)" }, ticks: { color: "#94a3b8", font: { size: 11 } } },
        y: { grid: { color: "rgba(100,116,139,0.15)" }, ticks: { color: "#94a3b8", font: { size: 11 }, callback: v => v + " " + pvrUnit } }
      },
      onClick: (evt, els) => {
        if (!els.length) return;
        const m = allMonths[els[0].index];
        _pvrToggleMonthDetail(m, String(_pvrYear));
      }
    }
  });
}

function _pvrToggleMonthDetail(m, yr) {
  const el = document.getElementById("pvr-month-detail");
  if (!el) return;
  const isLicView = _fcSelViews.size === 1 && _fcSelViews.has("licencias");
  if (_pvrSelMonth === m) {
    _pvrSelMonth = null;
    el.innerHTML = "";
    return;
  }
  _pvrSelMonth = m;

  const planRows = _pvrPlanOpps.filter(o => (o.deadline||o.cierre_ajust||"").slice(5,7) === m);
  const realRows = _pvrRealOpps.filter(o => (o.date_closed||"").slice(5,7) === m);
  const label = new Date(+yr, +m - 1, 1).toLocaleString("es-AR", { month: "long", year: "numeric" });

  const fmtMonthYear = d => {
    if (!d) return "—";
    const [y, m] = d.slice(0, 7).split("-");
    return new Date(+y, +m - 1, 1).toLocaleString("es-AR", { month: "short", year: "numeric" });
  };

  // IDs que aparecen en ambos lados (planificado y ganado)
  const matchedIds = new Set(
    planRows.map(o => o.id).filter(id => realRows.some(r => r.id === id))
  );

  const mkTable = (rows, dateField, emptyMsg, showPlanDate) => {
    if (!rows.length) return `<div class="px-4 py-3 text-xs text-slate-500">${emptyMsg}</div>`;
    return `<table class="w-full text-xs">
      <thead><tr class="border-b border-slate-700/60">
        <th class="pl-4 pr-3 py-1.5 text-left text-slate-500 font-medium">Oportunidad</th>
        <th class="px-3 py-1.5 text-left text-slate-500 font-medium">Fecha</th>
        ${showPlanDate ? `<th class="px-3 py-1.5 text-left text-slate-500 font-medium">Planificado</th>` : ""}
        <th class="px-3 py-1.5 text-left text-slate-500 font-medium">Vendedor</th>
        <th class="px-4 py-1.5 text-right text-slate-500 font-medium">${isLicView ? "Ingreso" : "Horas"}</th>
      </tr></thead><tbody>
      ${[...rows].sort((a,b) => (a[dateField]||"").localeCompare(b[dateField]||"")).map(o => {
        const matched = matchedIds.has(o.id);
        const rowCls  = matched ? "border-b border-emerald-700/40 bg-emerald-900/20 hover:bg-emerald-800/30" : "border-b border-slate-800/40 hover:bg-slate-800/20";
        const nameCls = matched ? "text-emerald-300 font-medium" : "text-slate-300";
        const val = isLicView
          ? ((o.ingreso||0) > 0 ? "$ " + (o.ingreso).toLocaleString("es-AR") : "—")
          : ((o.horas||0) > 0 ? (o.horas).toLocaleString("es-AR") + " hs" : "—");
        return `<tr class="${rowCls}" title="${matched ? "Esta oportunidad también aparece en el lado opuesto" : ""}">
          <td class="pl-4 pr-3 py-1.5 max-w-xs truncate ${nameCls}">${matched ? "✓ " : ""}${o.name}</td>
          <td class="px-3 py-1.5 text-slate-400 whitespace-nowrap">${fmtMonthYear(o[dateField])}</td>
          ${showPlanDate ? `<td class="px-3 py-1.5 text-slate-500 whitespace-nowrap">${fmtMonthYear(o.deadline)}</td>` : ""}
          <td class="px-3 py-1.5 text-slate-400">${o.seller}</td>
          <td class="px-4 py-1.5 text-right font-medium text-slate-200">${val}</td>
        </tr>`;
      }).join("")}
      </tbody></table>`;
  };

  el.innerHTML = `<div class="border border-slate-700 rounded-xl overflow-hidden">
    <div class="flex items-center justify-between px-4 py-2.5 bg-slate-800/60 border-b border-slate-700">
      <span class="text-sm font-semibold text-slate-200 capitalize">${label}</span>
      <button onclick="_pvrToggleMonthDetail(_pvrSelMonth,'${yr}')" class="text-slate-500 hover:text-slate-300 text-lg leading-none">×</button>
    </div>
    <div class="grid grid-cols-2 divide-x divide-slate-700/60">
      <div>
        <div class="px-4 py-2 bg-indigo-500/10 border-b border-slate-700/60">
          <span class="text-xs font-semibold text-indigo-300">Planificado · ${planRows.length} opps</span>
        </div>
        ${mkTable(planRows, "deadline", "Sin oportunidades planificadas", false)}
      </div>
      <div>
        <div class="px-4 py-2 bg-emerald-500/10 border-b border-slate-700/60">
          <span class="text-xs font-semibold text-emerald-300">Ganado · ${realRows.length} opps</span>
        </div>
        ${mkTable(realRows, "date_closed", "Sin oportunidades ganadas", true)}
      </div>
    </div>
  </div>`;
}

function _pvrSetYear(y)         { _pvrYear = y; _fcRenderPvR(); }
function _pvrToggleSeller(s)    { _pvrSeller = _pvrSeller === s ? "" : s; _fcRenderPvR(); }
function _pvrToggleTipo(key)    { _pvrTipos.has(key) ? _pvrTipos.delete(key) : _pvrTipos.add(key); _fcRenderPvR(); }

// ---------------------------------------------------------------------------
// Tab: CONTROLES DE CARGA
// ---------------------------------------------------------------------------

let _lcData        = null;
let _lcLoaded      = false;
let _lcSelSeller   = "";   // "" = todos

async function _lcLoad(force = false) {
  if (_lcLoaded && !force) return;
  _lcLoaded = true;
  _lcSetLoading();
  try {
    const res = await fetch(`${API_BASE}/crm/load-controls`);
    if (!res.ok) throw new Error(`Error ${res.status}`);
    const data = await res.json();
    _lcData = data;
    _lcBuildSellerBtns(data.sellers || []);
    _lcRender();
  } catch(e) {
    _lcLoaded = false;
    _lcSetError(String(e));
  }
}

function _lcBuildSellerBtns(sellers) {
  const el = document.getElementById("lc-seller-btns");
  if (!el) return;
  const all = [""].concat(sellers);
  el.innerHTML = all.map(s => {
    const label = s || "Todos";
    const active = _lcSelSeller === s;
    return `<button onclick="_lcSetSeller('${s.replace(/'/g,"\\'")}')"
      class="px-2.5 py-0.5 rounded text-xs font-medium transition-colors ${active ? "dw-btn-primary" : "bg-slate-700 text-slate-300 hover:bg-slate-600"}">${label}</button>`;
  }).join("");
}

function _lcSetSeller(s) {
  _lcSelSeller = s;
  _lcBuildSellerBtns((_lcData?.sellers) || []);
  _lcRender();
}

function _lcRender() {
  if (!_lcData) return;
  const today = _lcData.opps?.[0]?.today || new Date().toISOString().slice(0,10);
  // Solo etapas del tablero: 1-9 numeradas + Target
  const opps = (_lcData.opps || []).filter(o =>
    (o.stage_num >= 1 || o.stage.trim().toLowerCase() === "target") &&
    (!_lcSelSeller || o.seller === _lcSelSeller)
  );

  // 1. Servicios sin horas (excluye prospecto=etapa 1 y target)
  const noHoras = opps.filter(o =>
    o.tipo_filtro !== "licencias" &&
    !(o.horas > 0) &&
    o.stage_num > 1 &&
    o.stage.trim().toLowerCase() !== "target"
  );

  // 2. Licencias sin importe
  const noImporte = opps.filter(o => o.tipo_filtro === "licencias" && !(o.ingreso > 0));

  // 3. Sin clasificación servicios/licencias (sin tipo de oportunidad en absoluto)
  const noTipoLic = opps.filter(o => !o.tipo_opp);

  // 4. Sin clasificación new names / base instalada (servicios sin subtipo)
  const noTipoOpp = opps.filter(o => {
    if (o.licencias) return false;
    const t = (o.tipo_opp || "").toLowerCase();
    return !t.includes("base") && !t.includes("install") && !t.includes("new") && !t.includes("nombre") && !t.includes("name");
  });

  // 5. Sin fecha de cierre (ni ajustada)
  const noFecha = opps.filter(o => !o.deadline && !o.cierre_ajust);

  // 6. Sin última respuesta (excluye solo target)
  const noRespuesta = opps.filter(o =>
    !o.ultima_respuesta &&
    o.stage.trim().toLowerCase() !== "target"
  );

  // 7. Sin probabilidad (excluye prospecto=etapa 1 y target)
  const noProb = opps.filter(o =>
    o.stage_num > 1 &&
    o.stage.trim().toLowerCase() !== "target" &&
    !(o.probability > 0)
  );

  // 8. Fecha vencida: cierre original vencida sin ajustada, O fecha ajustada también vencida
  const vencida = opps.filter(o => {
    if (o.cierre_ajust) return o.cierre_ajust < today;
    return o.deadline && o.deadline < today;
  }).map(o => {
    const fecha = o.cierre_ajust || o.deadline;
    const dias = Math.floor((new Date(today) - new Date(fecha)) / 86400000);
    return { ...o, _fechaRef: fecha, _diasVenc: dias };
  }).sort((a, b) => b._diasVenc - a._diasVenc);

  // 9. Etapa avanzada (3+) con probabilidad baja (<30%)
  const etapaProb = opps.filter(o => o.stage_num >= 3 && o.probability < 30);

  // 10. Sin cliente
  const noCliente = opps.filter(o => !o.client);

  // 11. Fecha ajustada anterior a fecha de cierre original
  const fechaInv = opps.filter(o => o.deadline && o.cierre_ajust && o.cierre_ajust < o.deadline);

  // 12. Sin próxima tarea programada
  const noTarea = opps.filter(o => !o.next_activity);

  // 13. Probabilidad con decimales (indica cálculo automático, no manual)
  const conDecimales = opps.filter(o => o.probability > 0 && o.probability % 1 !== 0);

  // Sellers con al menos una oportunidad en algún control
  const sellersConProblema = new Set([
    ...noHoras, ...noImporte, ...noTipoLic, ...noTipoOpp, ...noFecha,
    ...noRespuesta, ...noProb, ...vencida, ...etapaProb, ...noCliente,
    ...fechaInv, ...noTarea, ...conDecimales,
  ].map(o => o.seller).filter(Boolean));
  _lcBuildSellerBtns((_lcData.sellers || []).filter(s => sellersConProblema.has(s)));

  _lcFillTable("lc-body-no-horas",     "lc-count-no-horas",     noHoras);
  _lcFillTable("lc-body-no-importe",   "lc-count-no-importe",   noImporte);
  _lcFillTable("lc-body-no-tipo-lic",  "lc-count-no-tipo-lic",  noTipoLic);
  _lcFillTable("lc-body-no-tipo-opp",  "lc-count-no-tipo-opp",  noTipoOpp);
  _lcFillTable("lc-body-no-fecha",     "lc-count-no-fecha",     noFecha);
  _lcFillTable("lc-body-no-respuesta", "lc-count-no-respuesta", noRespuesta);
  _lcFillTable("lc-body-no-prob",      "lc-count-no-prob",      noProb);
  _lcFillTableVencida(vencida);
  _lcFillTableEtapaProb(etapaProb);
  _lcFillTable("lc-body-no-cliente",   "lc-count-no-cliente",   noCliente,  3);
  _lcFillTableFechaInv(fechaInv);
  _lcFillTable("lc-body-no-tarea",     "lc-count-no-tarea",     noTarea);
  _lcFillTableDecimales(conDecimales);
}

function _lcFillTableDecimales(opps) {
  const countEl = document.getElementById("lc-count-decimales");
  if (countEl) {
    countEl.textContent = opps.length;
    countEl.className = `text-xs px-2 py-0.5 rounded-full ${opps.length > 0 ? "bg-red-900/50 text-red-300" : "bg-emerald-900/50 text-emerald-300"}`;
  }
  const tbody = document.getElementById("lc-body-decimales");
  if (!tbody) return;
  if (!opps.length) { tbody.innerHTML = _lcOkCell(5); return; }
  tbody.innerHTML = opps.map(o => `<tr class="border-b border-slate-800/40 hover:bg-slate-800/20">
    <td class="pl-4 pr-3 py-1.5 text-slate-300 max-w-xs truncate text-xs">${o.name}</td>
    <td class="px-3 py-1.5 text-slate-400 text-xs">${o.client || "—"}</td>
    <td class="px-3 py-1.5 text-slate-400 text-xs">${o.seller}</td>
    <td class="px-3 py-1.5 text-right text-amber-400 font-medium text-xs">${o.probability}%</td>
    <td class="px-3 py-1.5 text-slate-400 text-xs">${o.stage}</td>
  </tr>`).join("");
}

function _lcFillTableVencida(opps) {
  const countEl = document.getElementById("lc-count-vencida");
  if (countEl) {
    countEl.textContent = opps.length;
    countEl.className = `text-xs px-2 py-0.5 rounded-full ${opps.length > 0 ? "bg-red-900/50 text-red-300" : "bg-emerald-900/50 text-emerald-300"}`;
  }
  const tbody = document.getElementById("lc-body-vencida");
  if (!tbody) return;
  if (!opps.length) { tbody.innerHTML = _lcOkCell(5); return; }
  tbody.innerHTML = opps.map(o => {
    const fecha = o._fechaRef.split("-").reverse().join("/");
    return `<tr class="border-b border-slate-800/40 hover:bg-slate-800/20">
      <td class="pl-4 pr-3 py-1.5 text-slate-300 max-w-xs truncate text-xs">${o.name}</td>
      <td class="px-3 py-1.5 text-slate-400 text-xs">${o.seller}</td>
      <td class="px-3 py-1.5 text-slate-400 text-xs">${o.stage}</td>
      <td class="px-3 py-1.5 text-right text-slate-400 text-xs whitespace-nowrap">${fecha}</td>
      <td class="px-3 py-1.5 text-right text-red-400 font-medium text-xs">${o._diasVenc}d</td>
    </tr>`;
  }).join("");
}

function _lcFillTableEtapaProb(opps) {
  const countEl = document.getElementById("lc-count-etapa-prob");
  if (countEl) {
    countEl.textContent = opps.length;
    countEl.className = `text-xs px-2 py-0.5 rounded-full ${opps.length > 0 ? "bg-amber-900/50 text-amber-300" : "bg-emerald-900/50 text-emerald-300"}`;
  }
  const tbody = document.getElementById("lc-body-etapa-prob");
  if (!tbody) return;
  if (!opps.length) { tbody.innerHTML = _lcOkCell(4); return; }
  const sorted = [...opps].sort((a, b) => a.probability - b.probability);
  tbody.innerHTML = sorted.map(o =>
    `<tr class="border-b border-slate-800/40 hover:bg-slate-800/20">
      <td class="pl-4 pr-3 py-1.5 text-slate-300 max-w-xs truncate text-xs">${o.name}</td>
      <td class="px-3 py-1.5 text-slate-400 text-xs">${o.seller}</td>
      <td class="px-3 py-1.5 text-slate-400 text-xs">${o.stage}</td>
      <td class="px-3 py-1.5 text-right text-amber-400 font-medium text-xs">${o.probability}%</td>
    </tr>`
  ).join("");
}

function _lcFillTableFechaInv(opps) {
  const countEl = document.getElementById("lc-count-fecha-inv");
  if (countEl) {
    countEl.textContent = opps.length;
    countEl.className = `text-xs px-2 py-0.5 rounded-full ${opps.length > 0 ? "bg-red-900/50 text-red-300" : "bg-emerald-900/50 text-emerald-300"}`;
  }
  const tbody = document.getElementById("lc-body-fecha-inv");
  if (!tbody) return;
  if (!opps.length) { tbody.innerHTML = _lcOkCell(4); return; }
  tbody.innerHTML = opps.map(o =>
    `<tr class="border-b border-slate-800/40 hover:bg-slate-800/20">
      <td class="pl-4 pr-3 py-1.5 text-slate-300 max-w-xs truncate text-xs">${o.name}</td>
      <td class="px-3 py-1.5 text-slate-400 text-xs">${o.seller}</td>
      <td class="px-3 py-1.5 text-right text-slate-400 text-xs">${o.deadline.split("-").reverse().join("/")}</td>
      <td class="px-3 py-1.5 text-right text-red-400 text-xs">${o.cierre_ajust.split("-").reverse().join("/")}</td>
    </tr>`
  ).join("");
}

function _lcFillTableProspectoViejos(opps) {
  const countEl = document.getElementById("lc-count-prosp-viejos");
  if (countEl) {
    countEl.textContent = opps.length || "✓";
    countEl.className = `text-xs px-2 py-0.5 rounded-full ${opps.length > 0 ? "bg-amber-900/50 text-amber-300" : "bg-emerald-900/50 text-emerald-400 font-bold"}`;
  }
  const tbody = document.getElementById("lc-body-prosp-viejos");
  if (!tbody) return;
  if (!opps.length) { tbody.innerHTML = _lcOkCell(5); return; }
  tbody.innerHTML = opps.map(o =>
    `<tr class="border-b border-slate-800/40 hover:bg-slate-800/20">
      <td class="pl-4 pr-3 py-1.5 text-slate-300 max-w-xs truncate text-xs">${o.name}</td>
      <td class="px-3 py-1.5 text-slate-400 text-xs">${o.client}</td>
      <td class="px-3 py-1.5 text-slate-400 text-xs">${o.seller}</td>
      <td class="px-3 py-1.5 text-right text-slate-400 text-xs">${o.stage_since ? o.stage_since.split("-").reverse().join("/") : "—"}</td>
      <td class="px-3 py-1.5 text-right text-amber-400 font-medium text-xs">${o._dias}d</td>
    </tr>`
  ).join("");
}

const _lcOkCell = (cols) =>
  `<tr><td colspan="${cols}" class="px-4 py-8 text-center">
    <div class="flex flex-col items-center gap-2">
      <svg class="w-10 h-10 text-emerald-400" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" stroke="currentColor" stroke-width="1.5" class="text-emerald-800"/><path stroke-linecap="round" stroke-linejoin="round" d="M7.5 12.5l3 3 6-6"/></svg>
      <span class="text-emerald-400 text-xs font-medium">Todo en orden</span>
    </div>
  </td></tr>`;

function _lcFillTable(bodyId, countId, opps, cols = 4) {
  const countEl = document.getElementById(countId);
  if (countEl) {
    countEl.textContent = opps.length || "✓";
    countEl.className = `text-xs px-2 py-0.5 rounded-full ${opps.length > 0 ? "bg-red-900/50 text-red-300" : "bg-emerald-900/50 text-emerald-400 font-bold"}`;
  }
  const tbody = document.getElementById(bodyId);
  if (!tbody) return;
  if (!opps.length) {
    tbody.innerHTML = _lcOkCell(cols);
    return;
  }
  // cols=3: name, seller, stage | cols=4: name, client, seller, stage
  tbody.innerHTML = opps.map(o =>
    `<tr class="border-b border-slate-800/40 hover:bg-slate-800/20">
      <td class="pl-4 pr-3 py-1.5 text-slate-300 max-w-xs truncate text-xs">${o.name}</td>
      ${cols === 4 ? `<td class="px-3 py-1.5 text-slate-400 text-xs">${o.client}</td>` : ""}
      <td class="px-3 py-1.5 text-slate-400 text-xs">${o.seller}</td>
      <td class="px-3 py-1.5 text-slate-400 text-xs">${o.stage}</td>
    </tr>`
  ).join("");
}

const _lcAllBodies = [
  "lc-body-no-horas","lc-body-no-importe","lc-body-no-tipo-lic","lc-body-no-tipo-opp",
  "lc-body-no-fecha","lc-body-no-respuesta","lc-body-no-prob","lc-body-vencida",
  "lc-body-etapa-prob","lc-body-no-cliente","lc-body-fecha-inv","lc-body-no-tarea"
];

// ── Exportar PDF ────────────────────────────────────────────────────────────

function _lcOpenExportModal() {
  if (!_lcData) return;
  const today = _lcData.opps?.[0]?.today || new Date().toISOString().slice(0,10);
  const opps  = (_lcData.opps || []).filter(o =>
    o.stage_num >= 1 || o.stage.trim().toLowerCase() === "target"
  );

  // Sellers que tienen al menos 1 problema
  const _hasIssues = (seller) => {
    const f = o => o.seller === seller;
    const noHoras     = opps.filter(o => f(o) && o.tipo_filtro !== "licencias" && !(o.horas > 0) && o.stage_num > 1 && o.stage.trim().toLowerCase() !== "target");
    const noImporte   = opps.filter(o => f(o) && o.tipo_filtro === "licencias" && !(o.ingreso > 0));
    const noTipoLic   = opps.filter(o => f(o) && !o.tipo_opp);
    const noTipoOpp   = opps.filter(o => { if (!f(o) || o.licencias) return false; const t=(o.tipo_opp||"").toLowerCase(); return !t.includes("base")&&!t.includes("install")&&!t.includes("new")&&!t.includes("nombre")&&!t.includes("name"); });
    const noFecha     = opps.filter(o => f(o) && !o.deadline && !o.cierre_ajust);
    const noRespuesta  = opps.filter(o => f(o) && !o.ultima_respuesta && o.stage.trim().toLowerCase() !== "target");
    const noProb       = opps.filter(o => f(o) && o.stage_num > 1 && o.stage.trim().toLowerCase() !== "target" && !(o.probability > 0));
    const vencida      = opps.filter(o => { if (!f(o)) return false; if (o.cierre_ajust) return o.cierre_ajust < today; return o.deadline && o.deadline < today; });
    const etapaProb    = opps.filter(o => f(o) && o.stage_num >= 3 && o.probability < 30);
    const noCliente    = opps.filter(o => f(o) && !o.client);
    const fechaInv     = opps.filter(o => f(o) && o.deadline && o.cierre_ajust && o.cierre_ajust < o.deadline);
    const noTarea      = opps.filter(o => f(o) && !o.next_activity);
    const conDecimales = opps.filter(o => f(o) && o.probability > 0 && o.probability % 1 !== 0);
    return noHoras.length + noImporte.length + noTipoLic.length + noTipoOpp.length +
           noFecha.length + noRespuesta.length + noProb.length + vencida.length +
           etapaProb.length + noCliente.length + fechaInv.length + noTarea.length + conDecimales.length;
  };

  const sellers = (_lcData.sellers || []).filter(s => _hasIssues(s) > 0);
  const listEl  = document.getElementById("lc-export-seller-list");
  if (listEl) {
    listEl.innerHTML = sellers.length
      ? sellers.map(s => `
          <button onclick="_lcExportPdf('${s.replace(/'/g,"\\'")}'); _lcCloseExportModal();"
            class="w-full text-left px-3 py-2 rounded-lg text-xs font-medium bg-slate-700 text-slate-200 hover:bg-indigo-600 hover:text-white transition-colors flex items-center justify-between">
            <span>${s}</span>
            <span class="text-slate-400 text-xs">${_hasIssues(s)} problemas</span>
          </button>`).join("")
      : `<p class="text-xs text-emerald-400 text-center py-4">Todos los vendedores están al día ✓</p>`;
  }
  document.getElementById("lc-export-modal")?.classList.remove("hidden");
}

function _lcCloseExportModal() {
  document.getElementById("lc-export-modal")?.classList.add("hidden");
}

function _lcExportPdf(seller) {
  if (!_lcData) return;
  const today = _lcData.opps?.[0]?.today || new Date().toISOString().slice(0,10);
  const todayFmt = today.split("-").reverse().join("/");
  const opps  = (_lcData.opps || []).filter(o =>
    o.seller === seller &&
    (o.stage_num >= 1 || o.stage.trim().toLowerCase() === "target")
  );

  const f = o => o.seller === seller;
  const noHoras     = opps.filter(o => o.tipo_filtro !== "licencias" && !(o.horas > 0) && o.stage_num > 1 && o.stage.trim().toLowerCase() !== "target");
  const noImporte   = opps.filter(o => o.tipo_filtro === "licencias" && !(o.ingreso > 0));
  const noTipoLic   = opps.filter(o => !o.tipo_opp);
  const noTipoOpp   = opps.filter(o => { if (o.licencias) return false; const t=(o.tipo_opp||"").toLowerCase(); return !t.includes("base")&&!t.includes("install")&&!t.includes("new")&&!t.includes("nombre")&&!t.includes("name"); });
  const noFecha     = opps.filter(o => !o.deadline && !o.cierre_ajust);
  const noRespuesta  = opps.filter(o => !o.ultima_respuesta && o.stage.trim().toLowerCase() !== "target");
  const noProb       = opps.filter(o => o.stage_num > 1 && o.stage.trim().toLowerCase() !== "target" && !(o.probability > 0));
  const vencida     = opps.filter(o => { if (o.cierre_ajust) return o.cierre_ajust < today; return o.deadline && o.deadline < today; })
    .map(o => ({ ...o, _fecha: (o.cierre_ajust || o.deadline), _dias: Math.floor((new Date(today)-new Date(o.cierre_ajust||o.deadline))/86400000) }))
    .sort((a,b) => b._dias - a._dias);
  const etapaProb   = opps.filter(o => o.stage_num >= 3 && o.probability < 30).sort((a,b) => a.probability - b.probability);
  const noCliente   = opps.filter(o => !o.client);
  const fechaInv     = opps.filter(o => o.deadline && o.cierre_ajust && o.cierre_ajust < o.deadline);
  const noTarea      = opps.filter(o => !o.next_activity);
  const conDecimales = opps.filter(o => o.probability > 0 && o.probability % 1 !== 0);

  const section = (title, rows, cols, cellsFn) => {
    if (!rows.length) return `
      <div class="section ok">
        <div class="section-title">${title}</div>
        <p class="ok-msg">✓ Sin pendientes</p>
      </div>`;
    const header = cols.map(c => `<th>${c}</th>`).join("");
    const body   = rows.map(o => `<tr>${cellsFn(o)}</tr>`).join("");
    return `
      <div class="section">
        <div class="section-title">${title} <span class="badge">${rows.length}</span></div>
        <table><thead><tr>${header}</tr></thead><tbody>${body}</tbody></table>
      </div>`;
  };

  const fmt = d => d ? d.split("-").reverse().join("/") : "—";

  const html = `<!DOCTYPE html>
<html lang="es"><head><meta charset="UTF-8">
<title>Controles de Carga — ${seller}</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: Arial, sans-serif; font-size: 11px; color: #1e293b; padding: 24px; }
  h1 { font-size: 18px; font-weight: 700; color: #1e293b; margin-bottom: 2px; }
  .subtitle { font-size: 11px; color: #64748b; margin-bottom: 20px; }
  .section { margin-bottom: 18px; border: 1px solid #e2e8f0; border-radius: 6px; overflow: hidden; }
  .section-title { background: #f1f5f9; padding: 7px 12px; font-weight: 700; font-size: 11px; color: #334155; display: flex; align-items: center; gap: 8px; }
  .badge { background: #ef4444; color: white; border-radius: 10px; padding: 1px 7px; font-size: 10px; font-weight: 700; }
  .ok-msg { padding: 8px 12px; color: #16a34a; font-weight: 600; }
  .section.ok .section-title { background: #f0fdf4; color: #15803d; }
  table { width: 100%; border-collapse: collapse; }
  th { background: #f8fafc; padding: 5px 10px; text-align: left; color: #64748b; font-weight: 600; font-size: 10px; border-bottom: 1px solid #e2e8f0; }
  td { padding: 5px 10px; border-bottom: 1px solid #f1f5f9; color: #334155; }
  tr:last-child td { border-bottom: none; }
  tr:nth-child(even) td { background: #f8fafc; }
  .red { color: #dc2626; font-weight: 600; }
  .amber { color: #d97706; font-weight: 600; }
  @media print { body { padding: 12px; } }
</style></head><body>
<h1>Controles de Carga — ${seller}</h1>
<p class="subtitle">Generado el ${todayFmt} · Oportunidades activas con datos incompletos que requieren actualización en Odoo</p>

${section("Servicios sin horas cargadas", noHoras,
  ["Oportunidad","Cliente","Etapa"],
  o => `<td>${o.name}</td><td>${o.client}</td><td>${o.stage}</td>`)}

${section("Licencias sin importe cargado", noImporte,
  ["Oportunidad","Cliente","Etapa"],
  o => `<td>${o.name}</td><td>${o.client}</td><td>${o.stage}</td>`)}

${section("Sin clasificación Servicios / Licencias", noTipoLic,
  ["Oportunidad","Cliente","Etapa"],
  o => `<td>${o.name}</td><td>${o.client}</td><td>${o.stage}</td>`)}

${section("Sin clasificación New Names / Base Instalada", noTipoOpp,
  ["Oportunidad","Cliente","Etapa"],
  o => `<td>${o.name}</td><td>${o.client}</td><td>${o.stage}</td>`)}

${section("Sin fecha de cierre (ni ajustada)", noFecha,
  ["Oportunidad","Cliente","Etapa"],
  o => `<td>${o.name}</td><td>${o.client}</td><td>${o.stage}</td>`)}

${section("Sin última fecha de respuesta del cliente", noRespuesta,
  ["Oportunidad","Cliente","Etapa"],
  o => `<td>${o.name}</td><td>${o.client}</td><td>${o.stage}</td>`)}

${section("Sin probabilidad cargada (etapa inicial o superior)", noProb,
  ["Oportunidad","Cliente","Etapa"],
  o => `<td>${o.name}</td><td>${o.client}</td><td>${o.stage}</td>`)}

${section("Fecha de cierre vencida", vencida,
  ["Oportunidad","Cliente","Etapa","Fecha","Días venc."],
  o => `<td>${o.name}</td><td>${o.client}</td><td>${o.stage}</td><td>${fmt(o._fecha)}</td><td class="red">${o._dias}d</td>`)}

${section("Etapa avanzada con probabilidad baja (etapa 3+ y prob <30%)", etapaProb,
  ["Oportunidad","Cliente","Etapa","Prob."],
  o => `<td>${o.name}</td><td>${o.client}</td><td>${o.stage}</td><td class="amber">${o.probability}%</td>`)}

${section("Sin cliente asociado", noCliente,
  ["Oportunidad","Etapa"],
  o => `<td>${o.name}</td><td>${o.stage}</td>`)}

${section("Fecha ajustada anterior a fecha de cierre", fechaInv,
  ["Oportunidad","Cliente","Etapa","Cierre","Ajustada"],
  o => `<td>${o.name}</td><td>${o.client}</td><td>${o.stage}</td><td>${fmt(o.deadline)}</td><td class="red">${fmt(o.cierre_ajust)}</td>`)}

${section("Sin próxima tarea programada", noTarea,
  ["Oportunidad","Cliente","Etapa"],
  o => `<td>${o.name}</td><td>${o.client}</td><td>${o.stage}</td>`)}

${section("Probabilidad con decimales (calculada automáticamente)", conDecimales,
  ["Oportunidad","Cliente","Probabilidad","Etapa"],
  o => `<td>${o.name}</td><td>${o.client||"—"}</td><td class="amber">${o.probability}%</td><td>${o.stage}</td>`)}

</body></html>`;

  const win = window.open("", "_blank");
  win.document.write(html);
  win.document.close();
  win.focus();
  setTimeout(() => win.print(), 400);
}

function _lcSetLoading() {
  _lcAllBodies.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = `<tr><td colspan="5" class="px-4 py-6 text-center text-slate-500 text-xs">Cargando…</td></tr>`;
  });
}

function _lcSetError(msg) {
  _lcAllBodies.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = `<tr><td colspan="5" class="px-4 py-4 text-center text-red-400 text-xs">${msg}</td></tr>`;
  });
}
