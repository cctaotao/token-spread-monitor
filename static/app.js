(() => {
  "use strict";

  const EXCHANGES = ["Binance", "OKX", "Bybit", "Gate.io", "Bitget"];
  const CHAINS = [
    { id: "ethereum", label: "ETH" },
    { id: "bsc", label: "BSC" },
    { id: "base", label: "Base" },
    { id: "arbitrum", label: "ARB" },
    { id: "solana", label: "SOL" },
  ];
  const MODE_LABEL = { "dex-cex": "DEX↔CEX", "cex-cex": "CEX↔CEX", "dex-move": "DEX异动" };

  const state = {
    snapshot: null,
    mode: "all",
    minSpread: 3,
    minLiq: 50000,
    minVol: 50000,
    search: "",
    hideCollision: true,
    hideSpread: 100,
    exchanges: new Set(EXCHANGES),
    chains: new Set(CHAINS.map((c) => c.id)),
    config: null,
    defaults: null,
    sortKey: "spread_pct",
    sortDir: "desc",
    selectedId: null,
    refreshMs: 30000,
    timer: null,
  };

  const $ = (id) => document.getElementById(id);

  function fmtMoney(n) {
    if (n == null || Number.isNaN(n)) return "—";
    const v = Number(n);
    const abs = Math.abs(v);
    const sign = v < 0 ? "-" : "";
    if (abs >= 1e9) return sign + "$" + (abs / 1e9).toFixed(2) + "B";
    if (abs >= 1e6) return sign + "$" + (abs / 1e6).toFixed(2) + "M";
    if (abs >= 1e3) return sign + "$" + (abs / 1e3).toFixed(1) + "K";
    return sign + "$" + abs.toFixed(0);
  }

  function fmtPrice(n) {
    if (n == null || Number.isNaN(n)) return "—";
    const v = Number(n);
    const abs = Math.abs(v);
    if (abs >= 1000) return v.toLocaleString("en-US", { maximumFractionDigits: 2 });
    if (abs >= 1) return v.toFixed(4);
    if (abs >= 0.01) return v.toFixed(6);
    if (abs >= 0.0001) return v.toFixed(8);
    return v.toPrecision(4);
  }

  function fmtPct(n, digits = 2) {
    if (n == null || Number.isNaN(n)) return "—";
    const v = Number(n);
    const sign = v > 0 ? "+" : "";
    return sign + v.toFixed(digits) + "%";
  }

  function pctClass(n) {
    if (n == null || Number.isNaN(n)) return "";
    return Number(n) >= 0 ? "up" : "dn";
  }

  function spreadClass(n) {
    if (n == null) return "";
    if (n >= 50) return "hot";
    if (n >= 10) return "mid";
    return "";
  }

  function tagClass(tag) {
    if (tag.includes("同名") || tag.includes("砸盘") || tag.includes("高危")) return "risk";
    if (tag.includes("核对合约")) return "warn";
    if (tag.includes("高波动")) return "lp";
    if (tag.includes("DEX") || tag.includes("CEX")) return "mode";
    return "";
  }

  function venueInvolves(row, selectedEx, selectedChains) {
    const venues = [row.buy, row.sell, ...(row.venues || [])].filter(Boolean);
    const exHit = venues.some((v) => v.venue_type === "cex" && selectedEx.has(v.exchange || v.venue));
    const chainHit = venues.some((v) => v.venue_type === "dex" && selectedChains.has(v.chain));
    const hasDex = venues.some((v) => v.venue_type === "dex") || !!row.dex;
    const hasCex = venues.some((v) => v.venue_type === "cex");
    if (row.mode === "cex-cex") return exHit;
    if (row.mode === "dex-move") return !hasDex || chainHit;
    // dex-cex: both legs should pass the corresponding filter
    return (hasCex ? exHit : true) && (hasDex ? chainHit : true);
  }

  function passesVolume(row) {
    const minVol = state.minVol;
    const minLiq = state.minLiq;
    if (row.mode === "cex-cex") {
      const vols = (row.venues || []).map((v) => v.volume_24h || 0);
      const minV = vols.length ? Math.min(...vols) : row.min_venue_volume || 0;
      return minV >= minVol;
    }
    if (row.liquidity_usd != null && row.liquidity_usd < minLiq) return false;
    if (row.mode === "dex-cex") {
      if ((row.volume_24h || 0) < minVol) return false;
      const cexVols = (row.venues || []).filter((v) => v.venue_type === "cex").map((v) => v.volume_24h || 0);
      if (cexVols.length && Math.max(...cexVols) < minVol) return false;
    }
    return true;
  }

  function filteredRows() {
    const snap = state.snapshot;
    if (!snap || !Array.isArray(snap.rows)) return [];
    const q = state.search.trim().toLowerCase();
    return snap.rows.filter((row) => {
      if (state.mode !== "all" && row.mode !== state.mode) return false;
      if (row.mode !== "dex-move") {
        if (row.spread_pct == null || row.spread_pct < state.minSpread) return false;
      }
      if (state.hideCollision && (row.spread_pct || 0) > state.hideSpread) return false;
      if (!passesVolume(row)) return false;
      if (!venueInvolves(row, state.exchanges, state.chains)) return false;
      if (q) {
        const blob = [
          row.symbol, row.pair,
          row.token_address, row.dex && row.dex.pool,
          row.buy && row.buy.venue, row.sell && row.sell.venue,
        ].filter(Boolean).join(" ").toLowerCase();
        if (!blob.includes(q)) return false;
      }
      return true;
    });
  }

  function sortRows(rows) {
    const key = state.sortKey;
    const dir = state.sortDir === "asc" ? 1 : -1;
    const val = (r) => {
      if (key === "buy") return r.buy ? r.buy.price : -Infinity;
      if (key === "sell") return r.sell ? r.sell.price : -Infinity;
      if (key === "mode") return r.mode || "";
      if (key === "symbol") return r.symbol || "";
      if (key === "tags") return (r.tags || []).length;
      const v = r[key];
      return v == null ? -Infinity : v;
    };
    return [...rows].sort((a, b) => {
      const va = val(a);
      const vb = val(b);
      if (typeof va === "string" || typeof vb === "string") {
        return dir * String(va).localeCompare(String(vb), "zh");
      }
      return dir * (va - vb);
    });
  }

  function renderStatus() {
    const snap = state.snapshot || { exchanges: [], chains: [] };
    const exBox = $("exStatus");
    const chBox = $("chainStatus");
    exBox.innerHTML = (snap.exchanges || []).map((ex) => {
      const disabled = !ex.connected && String(ex.error || "").includes("设置中关闭");
      const cls = ex.connected ? "on" : (disabled ? "off muted" : "off");
      let count = ex.connected ? `${ex.symbol_count || 0} 个交易对` : (ex.error || "未连接");
      if (disabled) count = "已关闭";
      else if (!ex.connected && count.length > 12) count = "地区限制";
      return `<div class="badge-status ${cls}" title="${escapeAttr(ex.endpoint || ex.error || "")}">
        <span class="dot"></span><b>${escapeHtml(ex.name)}</b>
        <span class="count">${escapeHtml(count)}${ex.latency_ms != null && ex.connected ? " · " + ex.latency_ms + "ms" : ""}</span>
      </div>`;
    }).join("");
    chBox.innerHTML = (snap.chains || []).map((c) => {
      const disabled = !c.connected && String(c.error || "").includes("设置中关闭");
      const cls = c.connected ? "on" : (disabled ? "off muted" : "off");
      const count = disabled ? "已关闭" : (c.connected ? `${c.pool_count || 0} 个池` : (c.error || "未连接"));
      return `<div class="badge-status ${cls}" title="${escapeAttr((c.sources || []).join(", "))}">
        <span class="dot"></span><b>${escapeHtml(c.label)}</b>
        <span class="count">${escapeHtml(String(count))}</span>
      </div>`;
    }).join("");
  }

  function renderLive() {
    const pill = $("livePill");
    const label = $("liveLabel");
    const snap = state.snapshot;
    if (!snap) {
      pill.className = "live-pill busy";
      label.textContent = "正在连接…";
      return;
    }
    if (snap.scanning && !snap.ready) {
      pill.className = "live-pill busy";
      label.textContent = "首次扫描中…";
    } else if (snap.scanning) {
      pill.className = "live-pill busy";
      label.textContent = "正在刷新…";
    } else if (snap.ready) {
      pill.className = "live-pill ok";
      label.textContent = "实时数据已就绪";
    } else {
      pill.className = "live-pill err";
      label.textContent = snap.message || "等待数据";
    }
    $("scanTime").textContent = snap.scanned_at || "—";
  }

  function renderKpis(rows) {
    const opps = rows.filter((r) => r.mode !== "dex-move" && (r.spread_pct || 0) >= state.minSpread);
    const dex = opps.filter((r) => r.mode === "dex-cex");
    const cex = opps.filter((r) => r.mode === "cex-cex");
    const alerts = rows.filter((r) =>
      r.mode === "dex-move" ||
      (r.tags || []).some((t) => t.includes("砸盘") || t.includes("高波动") || t.includes("同名"))
    );
    const spreads = opps.map((r) => r.spread_pct).filter((n) => n != null);
    const max = spreads.length ? Math.max(...spreads) : 0;
    const maxRow = opps.find((r) => r.spread_pct === max);
    $("kpiOpps").textContent = String(opps.length);
    $("kpiMax").textContent = spreads.length ? max.toFixed(2) + "%" : "—";
    $("kpiMaxSub").textContent = maxRow ? `${maxRow.symbol} · ${MODE_LABEL[maxRow.mode] || maxRow.mode}` : "按当前筛选计算";
    $("kpiDexCex").textContent = String(dex.length);
    $("kpiCexCex").textContent = String(cex.length);
    $("kpiAlerts").textContent = String(alerts.length);
  }

  function venueCell(v) {
    if (!v) return `<div class="venue"><span class="name" style="color:var(--text-mute)">无对照盘口</span></div>`;
    return `<div class="venue"><span class="name">${escapeHtml(v.venue)}</span><span class="px">${fmtPrice(v.price)}</span></div>`;
  }

  function renderTable() {
    const body = $("gridBody");
    const rows = sortRows(filteredRows());
    $("rowCount").textContent = state.snapshot && state.snapshot.ready
      ? `共 ${rows.length} 条结果（阈值 ${state.minSpread}%）`
      : "等待扫描结果…";

    document.querySelectorAll("thead th[data-sort]").forEach((th) => {
      th.classList.remove("sort-asc", "sort-desc");
      if (th.dataset.sort === state.sortKey) th.classList.add(state.sortDir === "asc" ? "sort-asc" : "sort-desc");
    });

    if (!rows.length) {
      const msg = (state.snapshot && state.snapshot.ready)
        ? "当前筛选条件下没有命中记录，可尝试降低价差阈值或取消隐藏同名风险。"
        : "正在拉取实时行情，首次扫描约需数秒…";
      body.innerHTML = `<tr class="empty"><td colspan="9">${msg}</td></tr>`;
      return;
    }

    body.innerHTML = rows.map((r) => {
      const active = r.id === state.selectedId ? "active" : "";
      const chg5 = r.change_5m;
      const chg1 = r.change_1h;
      const turn = r.vol_tvl_5m != null ? (r.vol_tvl_5m * 100).toFixed(1) + "% TVL / 5m" : (r.turnover_24h != null ? (r.turnover_24h).toFixed(2) + "× TVL / 24h" : "");
      const liq = r.liquidity_usd != null
        ? `<div class="liq">${fmtMoney(r.liquidity_usd)}<div class="sub">Vol ${fmtMoney(r.volume_24h)}</div></div>`
        : `<div class="liq">${fmtMoney(r.volume_24h)}<div class="sub">跨所 24h 成交额合计</div></div>`;
      const tags = (r.tags || []).map((t) => `<span class="tag ${tagClass(t)}">${escapeHtml(t)}</span>`).join("");
      const spread = r.spread_pct == null
        ? `<span class="spread" style="color:var(--text-mute)">—</span>`
        : `<span class="spread ${spreadClass(r.spread_pct)}">${r.spread_pct.toFixed(2)}%</span>`;
      return `<tr class="${active}" data-id="${escapeAttr(r.id)}">
        <td><div class="token"><span class="sym">${escapeHtml(r.symbol)}</span><span class="pair">${escapeHtml(r.pair)}</span></div></td>
        <td><span class="mode-chip ${r.mode}">${escapeHtml(MODE_LABEL[r.mode] || r.mode)}</span></td>
        <td class="num">${spread}</td>
        <td>${venueCell(r.buy)}</td>
        <td>${venueCell(r.sell)}</td>
        <td>${liq}</td>
        <td><div class="chg">
          <span class="${pctClass(chg5)}">5m ${fmtPct(chg5)}</span>
          · <span class="${pctClass(chg1)}">1h ${fmtPct(chg1)}</span>
          ${turn ? `<div class="sub">${escapeHtml(turn)}</div>` : ""}
        </div></td>
        <td><div class="tags">${tags}</div></td>
        <td class="act"><button type="button" class="link-btn" data-open="${escapeAttr(r.id)}">详情</button></td>
      </tr>`;
    }).join("");
  }

  function findRow(id) {
    return ((state.snapshot && state.snapshot.rows) || []).find((r) => r.id === id);
  }

  function openDrawer(id) {
    const row = findRow(id);
    if (!row) return;
    closeSettings();
    state.selectedId = id;
    const drawer = $("drawer");
    const backdrop = $("backdrop");
    $("drawerKicker").textContent = MODE_LABEL[row.mode] || row.mode;
    $("drawerTitle").textContent = `${row.symbol}  ·  ${row.pair}`;
    const buy = row.buy;
    const sell = row.sell;
    const math = (buy && sell && row.spread_pct != null)
      ? `( ${fmtPrice(sell.price)} − ${fmtPrice(buy.price)} ) / ${fmtPrice(buy.price)} × 100 = ${row.spread_pct.toFixed(4)}%`
      : "暂无跨市场对照价差";
    const venueRows = (row.venues || []).map((v) => {
      const kind = v.venue_type === "dex" ? "DEX" : "CEX";
      const link = v.url ? `<a class="icon-link" href="${escapeAttr(v.url)}" target="_blank" rel="noopener">打开</a>` : "";
      return `<tr>
        <td>${escapeHtml(v.venue)} <span style="color:var(--text-mute);font-size:11px">${kind}</span></td>
        <td class="mono">${fmtPrice(v.price)}</td>
        <td class="mono">${fmtMoney(v.volume_24h)}</td>
        <td>${link}</td>
      </tr>`;
    }).join("");
    const dex = row.dex;
    const contract = row.token_address || (dex && dex.token_address) || "";
    const pool = dex && dex.pool ? dex.pool : "";
    const links = [];
    if (buy && buy.url) links.push(`<a class="icon-link" href="${escapeAttr(buy.url)}" target="_blank" rel="noopener">买入端 ${escapeHtml(buy.venue)}</a>`);
    if (sell && sell.url) links.push(`<a class="icon-link" href="${escapeAttr(sell.url)}" target="_blank" rel="noopener">卖出端 ${escapeHtml(sell.venue)}</a>`);
    if (dex && dex.url_dexscreener) links.push(`<a class="icon-link" href="${escapeAttr(dex.url_dexscreener)}" target="_blank" rel="noopener">DexScreener</a>`);
    if (dex && dex.url_geckoterminal) links.push(`<a class="icon-link" href="${escapeAttr(dex.url_geckoterminal)}" target="_blank" rel="noopener">GeckoTerminal</a>`);
    const tags = (row.tags || []).map((t) => `<span class="tag ${tagClass(t)}">${escapeHtml(t)}</span>`).join(" ");

    $("drawerBody").innerHTML = `
      <div class="hero-spread">
        <div class="big">${row.spread_pct == null ? "—" : row.spread_pct.toFixed(2) + "%"}</div>
        <div class="math">${escapeHtml(math)}</div>
        <div style="margin-top:8px" class="tags">${tags}</div>
      </div>
      <dl class="dl">
        <dt>买入端</dt><dd>${buy ? `${escapeHtml(buy.venue)} @ ${fmtPrice(buy.price)}` : "—"}</dd>
        <dt>卖出端</dt><dd>${sell ? `${escapeHtml(sell.venue)} @ ${fmtPrice(sell.price)}` : "—"}</dd>
        <dt>流动性</dt><dd>${fmtMoney(row.liquidity_usd)}</dd>
        <dt>24h 成交量</dt><dd>${fmtMoney(row.volume_24h)}</dd>
        <dt>5m / 1h</dt><dd><span class="${pctClass(row.change_5m)}">${fmtPct(row.change_5m)}</span> · <span class="${pctClass(row.change_1h)}">${fmtPct(row.change_1h)}</span></dd>
        <dt>换手率</dt><dd>${row.vol_tvl_5m != null ? (row.vol_tvl_5m * 100).toFixed(2) + "% TVL / 5m" : "—"} ${row.turnover_24h != null ? " · " + row.turnover_24h.toFixed(2) + "× / 24h" : ""}</dd>
      </dl>
      ${dex ? `
        <div class="section-title">链上池子</div>
        <dl class="dl">
          <dt>链 / DEX</dt><dd>${escapeHtml(dex.chain_label)} · ${escapeHtml(dex.dex)}</dd>
          <dt>池子</dt><dd class="mono">${escapeHtml(dex.name || "")}</dd>
        </dl>
        ${contract ? `<div class="section-title">代币合约</div><div class="addr">${escapeHtml(contract)}</div>` : ""}
        ${pool ? `<div class="section-title">池子地址</div><div class="addr">${escapeHtml(pool)}</div>` : ""}
      ` : ""}
      <div class="section-title">各市场报价</div>
      <table class="venue-table">
        <thead><tr><th>市场</th><th>价格</th><th>24h 量</th><th></th></tr></thead>
        <tbody>${venueRows || "<tr><td colspan='4'>暂无</td></tr>"}</tbody>
      </table>
      <div class="drawer-links">${links.join("")}</div>
      <div class="note">${escapeHtml(row.note || "价差仅供扫描参考，下单前请核对深度、滑点、手续费与充提状态。")}</div>
    `;
    drawer.hidden = false;
    backdrop.hidden = false;
    renderTable();
    document.body.dataset.drawer = "open";
  }

  function closeDrawer() {
    $("drawer").hidden = true;
    $("backdrop").hidden = true;
    state.selectedId = null;
    document.body.dataset.drawer = "";
    renderTable();
  }

  function escapeHtml(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }
  function escapeAttr(s) { return escapeHtml(s); }

  async function fetchSnapshot() {
    try {
      const res = await fetch("/api/snapshot", { cache: "no-store" });
      if (!res.ok) throw new Error("HTTP " + res.status);
      state.snapshot = await res.json();
      renderAll();
      if (state.snapshot && state.snapshot.ready) {
        document.body.dataset.ready = "true";
      }
      return state.snapshot;
    } catch (err) {
      $("livePill").className = "live-pill err";
      $("liveLabel").textContent = "无法连接后端: " + err.message;
      return null;
    }
  }

  async function triggerRefresh() {
    const btn = $("btnRefresh");
    btn.disabled = true;
    try {
      await fetch("/api/refresh", { method: "POST" });
      // Poll until scanning finishes or timeout
      const start = Date.now();
      while (Date.now() - start < 45000) {
        const snap = await fetchSnapshot();
        if (snap && !snap.scanning && snap.ready) break;
        await new Promise((r) => setTimeout(r, 800));
      }
    } finally {
      btn.disabled = false;
    }
  }

  function renderAll() {
    renderLive();
    renderStatus();
    const rows = filteredRows();
    renderKpis(rows);
    renderTable();
  }

  function buildChecks() {
    const exRow = document.querySelector("#exChecks .check-row");
    exRow.innerHTML = EXCHANGES.map((n) =>
      `<label><input type="checkbox" data-ex="${n}" checked /> ${n}</label>`
    ).join("");
    const chRow = document.querySelector("#chainChecks .check-row");
    chRow.innerHTML = CHAINS.map((c) =>
      `<label><input type="checkbox" data-chain="${c.id}" checked /> ${c.label}</label>`
    ).join("");
    const cfgEx = $("cfgExChecks");
    if (cfgEx) {
      cfgEx.innerHTML = EXCHANGES.map((n) =>
        `<label><input type="checkbox" data-ex="${n}" checked /> ${n}</label>`
      ).join("");
    }
    const cfgCh = $("cfgChainChecks");
    if (cfgCh) {
      cfgCh.innerHTML = CHAINS.map((c) =>
        `<label><input type="checkbox" data-chain="${c.id}" checked /> ${c.label}</label>`
      ).join("");
    }
  }


  const CFG_FIELDS = [
    ["cfgMinLiq", "min_liquidity_usd"],
    ["cfgMinVol", "min_volume_usd"],
    ["cfgScanSpread", "scan_min_spread_pct"],
    ["cfgDisplaySpread", "display_min_spread_pct"],
    ["cfgDump5m", "dump_5m_pct"],
    ["cfgDump1h", "dump_1h_pct"],
    ["cfgDump24h", "dump_24h_pct"],
    ["cfgExtremeSpread", "extreme_spread_pct"],
    ["cfgHideSpread", "hide_spread_pct"],
    ["cfgTurnover5m", "high_turnover_5m"],
    ["cfgTurnover1h", "high_turnover_1h"],
    ["cfgMove5m", "high_move_5m_pct"],
    ["cfgMove1h", "high_move_1h_pct"],
    ["cfgRefresh", "refresh_interval_sec"],
  ];

  let toastTimer = null;
  function showToast(message, kind) {
    const el = $("toast");
    el.hidden = false;
    el.className = "toast " + (kind || "ok");
    el.textContent = message;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 3600);
  }

  function clearFieldErrors() {
    document.querySelectorAll("#settingsForm input.invalid").forEach((el) => el.classList.remove("invalid"));
    document.querySelectorAll("#settingsForm .field-error").forEach((el) => el.remove());
  }

  function showFieldErrors(errors) {
    clearFieldErrors();
    const nameToId = Object.fromEntries(CFG_FIELDS.map(([id, name]) => [name, id]));
    nameToId.enabled_exchanges = "cfgExChecks";
    nameToId.enabled_chains = "cfgChainChecks";
    Object.entries(errors || {}).forEach(([key, msg]) => {
      const id = nameToId[key];
      const input = id ? $(id) : null;
      const host = input ? (input.closest(".field") || input.parentElement) : null;
      if (input && input.tagName === "INPUT") input.classList.add("invalid");
      if (host) {
        const err = document.createElement("div");
        err.className = "field-error";
        err.textContent = msg;
        host.appendChild(err);
      }
    });
  }

  function fillSettingsForm(cfg) {
    if (!cfg) return;
    CFG_FIELDS.forEach(([id, key]) => {
      const el = $(id);
      if (el) el.value = cfg[key];
    });
    document.querySelectorAll("#cfgExChecks input").forEach((el) => {
      el.checked = (cfg.enabled_exchanges || []).includes(el.dataset.ex);
    });
    document.querySelectorAll("#cfgChainChecks input").forEach((el) => {
      el.checked = (cfg.enabled_chains || []).includes(el.dataset.chain);
    });
    clearFieldErrors();
  }

  function readSettingsForm() {
    const cfg = {};
    CFG_FIELDS.forEach(([id, key]) => {
      cfg[key] = Number($(id).value);
    });
    cfg.enabled_exchanges = [...document.querySelectorAll("#cfgExChecks input:checked")].map((i) => i.dataset.ex);
    cfg.enabled_chains = [...document.querySelectorAll("#cfgChainChecks input:checked")].map((i) => i.dataset.chain);
    return cfg;
  }

  function syncFilterBar(cfg) {
    if (!cfg) return;
    state.minSpread = Number(cfg.display_min_spread_pct) || 0;
    state.minLiq = Number(cfg.min_liquidity_usd) || 0;
    state.minVol = Number(cfg.min_volume_usd) || 0;
    state.hideSpread = Number(cfg.hide_spread_pct) || 100;
    state.exchanges = new Set(cfg.enabled_exchanges || EXCHANGES);
    state.chains = new Set(cfg.enabled_chains || CHAINS.map((c) => c.id));
    if ($("minSpread")) $("minSpread").value = String(state.minSpread);
    if ($("minLiq")) $("minLiq").value = String(state.minLiq);
    if ($("minVol")) $("minVol").value = String(state.minVol);
    const hideLabel = $("hideCollisionLabel");
    if (hideLabel) hideLabel.textContent = "隐藏同名风险(>" + state.hideSpread + "%)";
    document.querySelectorAll("#exChecks input").forEach((el) => {
      el.checked = state.exchanges.has(el.dataset.ex);
    });
    document.querySelectorAll("#chainChecks input").forEach((el) => {
      el.checked = state.chains.has(el.dataset.chain);
    });
  }

  function applyLoadedConfig(payload) {
    const cfg = payload && payload.config;
    if (!cfg) return;
    state.config = cfg;
    state.defaults = payload.defaults || state.defaults;
    fillSettingsForm(cfg);
    syncFilterBar(cfg);
    if (payload.warnings && payload.warnings.length) {
      showToast(payload.warnings.join(" "), "err");
    }
  }

  async function loadConfig() {
    try {
      const res = await fetch("/api/config", { cache: "no-store" });
      const data = await res.json();
      applyLoadedConfig(data);
      return data;
    } catch (err) {
      showToast("无法读取设置: " + err.message, "err");
      return null;
    }
  }

  function openSettings() {
    closeDrawer();
    fillSettingsForm(state.config);
    $("settingsDrawer").hidden = false;
    $("backdrop").hidden = false;
    document.body.dataset.drawer = "open";
  }

  function closeSettings() {
    $("settingsDrawer").hidden = true;
    if ($("drawer").hidden) {
      $("backdrop").hidden = true;
      document.body.dataset.drawer = "";
    }
    clearFieldErrors();
  }

  function closeOverlays() {
    closeSettings();
    closeDrawer();
  }

  async function saveSettings() {
    const btn = $("btnSaveSettings");
    btn.disabled = true;
    clearFieldErrors();
    try {
      const res = await fetch("/api/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(readSettingsForm()),
      });
      const data = await res.json();
      if (!res.ok || data.ok === false) {
        showFieldErrors(data.errors || {});
        showToast(data.message || "设置未保存，请检查输入", "err");
        return;
      }
      applyLoadedConfig(data);
      const extra = (data.warnings && data.warnings.length) ? " " + data.warnings.join(" ") : "";
      showToast((data.message || "设置已保存") + extra, data.warnings && data.warnings.length ? "err" : "ok");
      closeSettings();
      await triggerRefresh();
    } catch (err) {
      showToast("保存失败: " + err.message, "err");
    } finally {
      btn.disabled = false;
    }
  }

  async function restoreDefaults() {
    const btn = $("btnRestore");
    btn.disabled = true;
    clearFieldErrors();
    try {
      const res = await fetch("/api/config/reset", { method: "POST" });
      const data = await res.json();
      if (!res.ok || data.ok === false) {
        showToast(data.message || "恢复默认失败", "err");
        return;
      }
      applyLoadedConfig(data);
      showToast(data.message || "已恢复默认设置", "ok");
      closeSettings();
      await triggerRefresh();
    } catch (err) {
      showToast("恢复默认失败: " + err.message, "err");
    } finally {
      btn.disabled = false;
    }
  }

  function bind() {
    buildChecks();
    $("modeTabs").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-mode]");
      if (!btn) return;
      state.mode = btn.dataset.mode;
      $("modeTabs").querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === btn));
      renderAll();
    });
    $("minSpread").addEventListener("input", (e) => {
      state.minSpread = Number(e.target.value) || 0;
      renderAll();
    });
    $("minLiq").addEventListener("input", (e) => {
      state.minLiq = Number(e.target.value) || 0;
      renderAll();
    });
    $("minVol").addEventListener("input", (e) => {
      state.minVol = Number(e.target.value) || 0;
      renderAll();
    });
    $("tokenSearch").addEventListener("input", (e) => {
      state.search = e.target.value || "";
      renderAll();
    });
    $("hideCollision").addEventListener("change", (e) => {
      state.hideCollision = !!e.target.checked;
      renderAll();
    });
    document.querySelector("#exChecks").addEventListener("change", () => {
      state.exchanges = new Set(
        [...document.querySelectorAll("#exChecks input:checked")].map((i) => i.dataset.ex)
      );
      renderAll();
    });
    document.querySelector("#chainChecks").addEventListener("change", () => {
      state.chains = new Set(
        [...document.querySelectorAll("#chainChecks input:checked")].map((i) => i.dataset.chain)
      );
      renderAll();
    });
    document.querySelector("#grid thead").addEventListener("click", (e) => {
      const th = e.target.closest("th[data-sort]");
      if (!th) return;
      const key = th.dataset.sort;
      if (state.sortKey === key) state.sortDir = state.sortDir === "desc" ? "asc" : "desc";
      else { state.sortKey = key; state.sortDir = key === "symbol" || key === "mode" ? "asc" : "desc"; }
      renderTable();
    });
    $("gridBody").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-open]");
      const tr = e.target.closest("tr[data-id]");
      const id = (btn && btn.dataset.open) || (tr && tr.dataset.id);
      if (id) openDrawer(id);
    });
    $("drawerClose").addEventListener("click", closeDrawer);
    $("backdrop").addEventListener("click", closeOverlays);
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeOverlays(); });
    $("btnRefresh").addEventListener("click", triggerRefresh);
    $("btnSettings").addEventListener("click", openSettings);
    $("settingsClose").addEventListener("click", closeSettings);
    $("btnSaveSettings").addEventListener("click", saveSettings);
    $("btnRestore").addEventListener("click", restoreDefaults);
    $("refreshInterval").addEventListener("change", (e) => {
      state.refreshMs = Number(e.target.value) * 1000;
      setupTimer();
    });
  }

  function setupTimer() {
    if (state.timer) clearInterval(state.timer);
    if (!state.refreshMs) return;
    state.timer = setInterval(fetchSnapshot, state.refreshMs);
  }

  async function boot() {
    bind();
    await loadConfig();
    setupTimer();
    await fetchSnapshot();
    // If first snapshot isn't ready yet, poll tightly until it is.
    const start = Date.now();
    while (Date.now() - start < 60000) {
      if (state.snapshot && state.snapshot.ready && !state.snapshot.scanning) break;
      await new Promise((r) => setTimeout(r, 700));
      await fetchSnapshot();
    }
  }

  boot();
})();
