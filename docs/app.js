/* Stock Scanner dashboard: static page that reads data/latest.json and data/track_record.json */
(function () {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (v, d = 2) => (v === null || v === undefined || isNaN(v) ? "–" : Number(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }));
  const pct = (v, d = 1, sign = true) => (v === null || v === undefined || isNaN(v) ? "–" : (sign && v > 0 ? "+" : "") + Number(v).toFixed(d) + "%");
  const cls = (v) => (v > 0 ? "up" : v < 0 ? "down" : "");
  const price = (v) => (v === null || v === undefined ? "–" : v >= 100 ? num(v, 2) : v >= 1 ? num(v, 2) : num(v, 4));
  const cur = (r) => (r.country === "CA" || /\.(TO|V)$/.test(r.symbol) ? "C$" : "$");
  const yahoo = (s) => "https://finance.yahoo.com/quote/" + encodeURIComponent(s);

  const TAB_INFO = {
    today: ["Today", "Plain-English summary of each check (pre-market, midday, after the close, after-hours): what changed, what gained, what lost, trades made and alerts."],
    portfolio: ["Paper portfolio", "Pretend-money portfolio in Canadian dollars at real prices (including pre-market and after-hours for US stocks). The app buys C$5,000 of its top picks after each full scan and sells at target, stop or time limit. You can add your own paper trades (see README)."],
    short: ["Short term", "Trades meant to last up to about a month: breakouts, post-earnings drift and oversold bounces in healthy uptrends."],
    medium: ["Medium term", "Ideas for 1-6 months: 12-month momentum leaders and companies with rising analyst estimates or insider buying."],
    long: ["Long term", "Positions for 6+ months: quality companies at reasonable prices and low-volatility defensive names."],
    etf: ["ETFs", "Exchange-traded funds with the strongest trend and risk profile. Leveraged/inverse and cash-like funds are excluded."],
    speculative: ["Speculative", "Penny stocks (under $5) that passed stricter safety filters: liquidity, no SPACs/shells, dilution and bankruptcy-risk checks. High risk: use small positions only."],
    dip: ["Dip & Reversal", "Good stocks that fell hard. Each drop is split into market, sector, global-factor and company-specific parts. Buy only at the 'Buy signal' stage; avoid company-specific drops."],
    risk: ["Market Risk", "Global risk dashboard: regime, volatility, credit, overnight moves in Asia/Europe, currencies, commodities, breadth and sector rotation."],
    track: ["Track Record", "Every past pick is tracked until it hits its target, its stop, or its time limit. Use these hit rates to judge how much to trust the scanner."],
  };
  const ORDER = ["today", "portfolio", "short", "medium", "long", "etf", "speculative", "dip", "risk", "track"];
  let DATA = null, TRACK = null, PF = null, REPORTS = null, current = "today";

  // ---------------------------------------------------------------- paper trading from the page
  // The page is static, so a trade is sent to GitHub ("Paper trade" workflow) with the user's own
  // fine-grained token, which is stored only in this browser (localStorage).
  const REPO = (() => {
    const owner = location.hostname.endsWith(".github.io") ? location.hostname.split(".")[0] : "techgorb";
    const repo = location.hostname.endsWith(".github.io") ? (location.pathname.split("/")[1] || "Stock-Scanner") : "Stock-Scanner";
    return owner + "/" + repo;
  })();
  const getToken = () => { try { return localStorage.getItem("gh_trade_token") || ""; } catch (e) { return ""; } };
  const setToken = (t) => { try { t ? localStorage.setItem("gh_trade_token", t) : localStorage.removeItem("gh_trade_token"); } catch (e) { /* ignore */ } };
  let PICKROWS = {};

  function modal(html) {
    let m = $("#modal");
    if (!m) { m = document.createElement("div"); m.id = "modal"; document.body.appendChild(m); }
    m.innerHTML = `<div class="mback"></div><div class="mbox" role="dialog" aria-modal="true">${html}</div>`;
    m.hidden = false;
    m.querySelector(".mback").onclick = closeModal;
    m.querySelectorAll("[data-close]").forEach((b) => (b.onclick = closeModal));
    return m;
  }
  function closeModal() { const m = $("#modal"); if (m) m.hidden = true; }

  function setupDialog(after) {
    const has = !!getToken();
    const m = modal(`<h3>Connect trading buttons</h3>
      <p class="small">The buttons send pretend trades to your GitHub repository. They need a GitHub token that can only start
      workflows in <b>${esc(REPO)}</b>. It is saved only in this browser.</p>
      <ol class="small"><li>On github.com click your photo (top right) → <b>Settings</b> → <b>Developer settings</b> (bottom of the left menu).</li>
      <li><b>Personal access tokens</b> → <b>Fine-grained tokens</b> → <b>Generate new token</b>.</li>
      <li>Name: <i>stock scanner buttons</i>. Expiration: 1 year.</li>
      <li>Repository access: <b>Only select repositories</b> → choose <b>${esc(REPO.split("/")[1])}</b>.</li>
      <li>Permissions → Repository permissions → <b>Actions</b>: <b>Read and write</b>. Nothing else.</li>
      <li><b>Generate token</b>, copy it, paste it below.</li></ol>
      <input id="tok" type="password" placeholder="github_pat_..." autocomplete="off" value="${has ? "••••••••" : ""}">
      <div class="mbtns"><button class="btn" id="tsave">Save &amp; test</button>${has ? '<button class="btn ghost" id="tdel">Remove</button>' : ""}<button class="btn ghost" data-close>Close</button></div>
      <p id="tmsg" class="small"></p>`);
    m.querySelector("#tsave").onclick = async () => {
      const v = m.querySelector("#tok").value.trim();
      if (v && !v.startsWith("••")) setToken(v);
      const msg = m.querySelector("#tmsg");
      msg.textContent = "Testing…";
      try {
        const r = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/paper.yml`, { headers: { Authorization: "Bearer " + getToken(), Accept: "application/vnd.github+json" } });
        if (!r.ok) throw new Error("GitHub said " + r.status);
        msg.innerHTML = '<span class="up">✓ Connected. You can use the + Add and Sell buttons now.</span>';
        if (after) setTimeout(after, 600);
      } catch (e) { msg.innerHTML = `<span class="down">✗ Could not connect (${esc(e.message)}). Check the token and its Actions permission.</span>`; }
    };
    const del = m.querySelector("#tdel");
    if (del) del.onclick = () => { setToken(""); closeModal(); };
  }

  async function dispatchTrade(inputs, msgEl) {
    if (!getToken()) { setupDialog(); return; }
    msgEl.textContent = "Sending…";
    try {
      const r = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/paper.yml/dispatches`, {
        method: "POST", headers: { Authorization: "Bearer " + getToken(), Accept: "application/vnd.github+json", "Content-Type": "application/json" },
        body: JSON.stringify({ ref: "main", inputs }),
      });
      if (r.status !== 204) throw new Error("GitHub said " + r.status + " " + (await r.text()).slice(0, 120));
      msgEl.innerHTML = '<span class="up">✓ Sent. The Paper portfolio tab updates in about 1-2 minutes (reload the page).</span>';
      try { const p = JSON.parse(localStorage.getItem("pending_trades") || "[]"); p.push({ ...inputs, t: Date.now() }); localStorage.setItem("pending_trades", JSON.stringify(p.slice(-20))); } catch (e) { /* ignore */ }
    } catch (e) { msgEl.innerHTML = `<span class="down">✗ ${esc(e.message)}</span>`; }
  }

  function tradeDialog(kind, r) {
    if (!getToken()) { setupDialog(() => tradeDialog(kind, r)); return; }
    const c = r.currency === "CAD" || /\.(TO|V)$/.test(r.symbol) ? "C$" : "US$";
    const buy = kind === "buy";
    const m = modal(`<h3>${buy ? "Add to paper portfolio" : "Sell from paper portfolio"}: ${esc(r.symbol)}</h3>
      ${r.name ? `<p class="muted small">${esc(r.name)}</p>` : ""}
      <label>Symbol<input id="f_sym" value="${esc(r.symbol || "")}" ${r.symbol ? "" : 'placeholder="e.g. AAPL or SHOP.TO"'}></label>
      <label>Amount in C$ ${buy ? "" : "(empty = sell everything)"}<input id="f_amt" type="number" min="1" step="any" value="${buy ? 5000 : ""}"></label>
      <label>Price per share in ${c} (empty = live market price)<input id="f_px" type="number" min="0" step="any" value="${buy && r.entry ? r.entry : ""}"></label>
      ${buy ? `<div class="radios"><label><input type="radio" name="ot" value="now" checked> Add now at this price</label>
      <label><input type="radio" name="ot" value="limit"> Buy only when the price drops to this (limit order, 30 days)</label></div>
      <label>Target<input id="f_tg" type="number" step="any" value="${r.target ?? ""}"></label>
      <label>Stop-loss<input id="f_st" type="number" step="any" value="${r.stop ?? ""}"></label>
      <label class="chk"><input id="f_ae" type="checkbox"> Sell automatically when target or stop is reached</label>` : ""}
      <div class="mbtns"><button class="btn" id="f_go">${buy ? "Add to portfolio" : "Sell"}</button><button class="btn ghost" data-close>Cancel</button></div>
      <p id="f_msg" class="small"></p><p class="muted small">Pretend money only. No real order is placed anywhere.</p>`);
    m.querySelector("#f_go").onclick = () => {
      const v = (id) => (m.querySelector(id) ? m.querySelector(id).value.trim() : "");
      const sym = v("#f_sym").toUpperCase();
      if (!/^[A-Z0-9.\-^=]{1,15}$/.test(sym)) { m.querySelector("#f_msg").textContent = "Please enter a valid ticker."; return; }
      const inputs = { action: kind, symbol: sym, amount_cad: v("#f_amt"), price: v("#f_px") };
      if (buy) Object.assign(inputs, { order_type: (m.querySelector('input[name="ot"]:checked') || {}).value || "now", target: v("#f_tg"), stop: v("#f_st"),
        auto_exit: m.querySelector("#f_ae").checked ? "true" : "false", note: (r.strategy_label ? r.strategy_label + " pick" : "added from dashboard").slice(0, 80) });
      dispatchTrade(inputs, m.querySelector("#f_msg"));
    };
  }

  function confBar(c) {
    return `<span class="conf"><span class="b"><i style="width:${c}%"></i></span>${c}%</span>`;
  }

  function pickTable(rows, tab) {
    PICKROWS[tab] = rows || [];
    if (!rows || !rows.length) return `<div class="card muted">No picks passed all filters in this run. That is normal in weak or risky markets.</div>`;
    const dipTab = tab === "dip";
    const head = `<tr><th class="l">Stock</th><th>Price</th><th>Entry</th><th>Target</th><th>Stop</th><th>Upside</th><th>R/R</th><th>Confidence</th>${dipTab ? "<th>Stage</th>" : "<th>Hold</th>"}<th>Size</th><th class="l">Why</th></tr>`;
    const body = rows.map((r, i) => {
      const c = cur(r);
      const warn = (r.warnings || []).map((w) => `<span class="warn-t">⚠ ${esc(w)}</span>`).join("");
      const stage = dipTab ? `<td data-l="Stage"><span class="stage ${r.stage === "Buy signal" ? "buy" : r.stage === "Setting up" ? "set" : ""}">${esc(r.stage)}</span></td>` : `<td data-l="Hold">${esc(r.hold)}</td>`;
      const tag = dipTab ? `<span class="tag">${esc(r.cause_label)}</span>` : `<span class="tag">${esc(r.strategy_label || r.strategy)}</span>`;
      return `<tr class="pick" data-i="${i}">
        <td><a class="sym" href="${yahoo(r.symbol)}" target="_blank" rel="noopener">${esc(r.symbol)}</a><span class="nm">${esc(r.name || "")}</span>${r.sector && r.sector !== "Unknown" ? `<span class="tag">${esc(r.sector)}</span>` : ""}</td>
        <td data-l="Price">${c}${price(r.price)}</td>
        <td data-l="Entry">${c}${price(r.entry)}</td>
        <td data-l="Target" class="up">${c}${price(r.target)}</td>
        <td data-l="Stop" class="down">${c}${price(r.stop)}</td>
        <td data-l="Upside" class="up">${pct(r.upside_pct)}</td>
        <td data-l="Risk/Reward">${num(r.risk_reward, 1)}</td>
        <td data-l="Confidence">${confBar(r.confidence)}</td>
        ${stage}
        <td data-l="Position size">${num(r.position_size_pct, 1)}%<br><button class="btn sm" data-buy="${tab}:${i}">+ Add</button></td>
        <td class="reason">${tag} ${esc(r.reason || "")}${warn}</td></tr>
        <tr class="detail" data-d="${i}" hidden><td colspan="11">${detail(r, tab)}</td></tr>`;
    }).join("");
    return `<div class="tbl"><table class="picks"><thead>${head}</thead><tbody>${body}</tbody></table></div>
      <p class="muted small">Tap a row for details. Confidence = estimated chance the target is reached before the stop, learned from past results. Size = suggested % of your account so that hitting the stop loses about 1% of it.</p>`;
  }

  function detail(r, tab) {
    const kv = (k, v) => (v === null || v === undefined || v === "" ? "" : `<div><span>${k}:</span> ${v}</div>`);
    let h = `<div class="kv">`;
    if (tab === "dip") {
      h += kv("Total drop", pct(r.drop_pct)) + kv("Market part", pct(r.drop_market_pct)) + kv("Sector part", pct(r.drop_sector_pct)) +
        kv("Global factors", pct(r.drop_factors_pct)) + kv("Company-specific", pct(r.drop_company_pct)) + kv("2nd target (pre-drop)", cur(r) + price(r.target2)) +
        kv("RSI", num(r.rsi14, 0)) + kv("Drop in ATRs", num(r.drop_atr, 1));
      h += `</div><div style="margin-top:8px">` + decompBar(r) + `</div><div class="kv" style="margin-top:8px">`;
      for (const [k, v] of Object.entries(r.checks || {})) h += `<div>${v ? "✅" : "❌"} ${esc(k.replace(/_/g, " "))}</div>`;
      h += `</div>`;
      if (r.headlines && r.headlines.length) h += `<div style="margin-top:8px"><b>Recent news</b><ul>${r.headlines.map((n) => `<li>${n.url ? `<a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.title)}</a>` : esc(n.title)} <span class="muted small">${esc(n.date || "")}</span></li>`).join("")}</ul></div>`;
      return h;
    }
    const fs = r.factor_scores || {};
    h += kv("Strategy", esc(r.strategy_label)) + kv("Holding period", esc(r.hold)) + kv("Downside to stop", pct(r.downside_pct)) +
      kv("Score", num(r.score, 0)) + kv("P/E", num(r.pe, 1)) + kv("Forward P/E", num(r.fwd_pe, 1)) + kv("Piotroski F", num(r.piotroski, 0)) +
      kv("Altman Z", num(r.altman_z, 1)) + kv("RSI(14)", num(r.rsi14, 0)) + kv("3-month return", pct(r.ret_3m_pct)) +
      kv("Avg $ volume", "$" + num(r.dollar_volume_m, 1) + "M") + kv("Next earnings", esc(r.next_earnings || "")) +
      kv("Market beta", num(r.beta_mkt, 2)) + kv("China beta", num(r.beta_china, 2)) + kv("Exchange", esc(r.exchange || ""));
    h += `</div><div class="kv" style="margin-top:10px">`;
    for (const [k, v] of Object.entries(fs)) h += `<div><span>${esc(k.replace("_", " "))}</span><div class="bar"><i style="width:${v}%"></i></div></div>`;
    return h + `</div>`;
  }

  function decompBar(r) {
    const parts = [["Market", r.drop_market_pct, "var(--accent)"], ["Sector", r.drop_sector_pct, "#8a63d2"], ["Global", r.drop_factors_pct, "var(--warn)"], ["Company", r.drop_company_pct, "var(--bad)"]];
    const tot = parts.reduce((a, p) => a + Math.max(0, -(p[1] || 0)), 0) || 1;
    return `<div class="decomp">${parts.map((p) => `<i title="${p[0]} ${pct(p[1])}" style="width:${(100 * Math.max(0, -(p[1] || 0))) / tot}%;background:${p[2]}"></i>`).join("")}</div>
      <div class="legend">${parts.map((p) => `<b style="background:${p[2]}"></b>${p[0]} ${pct(p[1])}`).join("")}</div>`;
  }

  function riskTab() {
    const m = DATA.market || {};
    const b = m.breadth || {};
    const lvl = m.risk_level;
    let h = `<div class="stats">
      <div class="stat"><div class="l">Risk score (0-100)</div><div class="gauge ${lvl === "high" ? "down" : lvl === "elevated" ? "" : "up"}">${num(m.risk_score, 0)}</div><div class="l">${esc(lvl)}</div></div>
      <div class="stat"><div class="l">Market regime</div><div class="v">${esc((m.trend || "").toUpperCase())}</div><div class="l">${esc(m.volatility)} volatility</div></div>
      <div class="stat"><div class="l">VIX</div><div class="v">${num(m.vix, 1)}</div><div class="l">VIX/VIX3M ${num(m.vix_term_ratio, 2)} ${m.vix_term_ratio > 1 ? "(stress)" : ""}</div></div>
      <div class="stat"><div class="l">Stocks above 50-day avg</div><div class="v">${pct((b.pct_above_50dma || 0) * 100, 0, false)}</div><div class="l">above 200-day: ${pct((b.pct_above_200dma || 0) * 100, 0, false)}</div></div>
      <div class="stat"><div class="l">Advancers / decliners</div><div class="v">${b.advancers ?? "–"} / ${b.decliners ?? "–"}</div><div class="l">new highs ${b.new_highs ?? "–"} · lows ${b.new_lows ?? "–"}</div></div>
      <div class="stat"><div class="l">Business cycle</div><div class="v">${esc(m.sectors?.cycle_phase || "–")}</div><div class="l">favors ${esc((m.sectors?.favored || []).slice(0, 3).join(", "))}</div></div>
      ${m.gpr ? `<div class="stat"><div class="l">Geopolitical risk index</div><div class="v">${num(m.gpr.value, 0)}</div><div class="l">higher than ${pct(m.gpr.pct_rank_1y * 100, 0, false)} of last year</div></div>` : ""}
    </div>`;
    if (m.panic_etfs && m.panic_etfs.length) h += `<div class="card"><h3>🟢 Market-wide panic: broad ETF opportunity</h3><p>VIX spiked above 30 and is now falling while fewer than 25% of stocks are above their 50-day average. Historically a good time to scale into broad ETFs.</p><p>${m.panic_etfs.map((e) => `<b>${esc(e.symbol)}</b> ${price(e.close)} (stop ${price(e.stop)}, target ${price(e.target)})`).join(" · ")}</p></div>`;
    h += `<div class="grid"><div class="card"><h3>Risk components</h3>${Object.entries(m.components || {}).map(([k, v]) => `<div style="margin:6px 0"><div class="small">${esc(k.replace(/_/g, " "))} <span class="muted">${num(v * 100, 0)}</span></div><div class="bar"><i style="width:${v * 100}%;background:${v > 0.6 ? "var(--bad)" : v > 0.35 ? "var(--warn)" : "var(--good)"}"></i></div></div>`).join("")}</div>`;
    h += `<div class="card"><h3>Upcoming events</h3>${(m.events || []).length ? `<ul>${m.events.map((e) => `<li>${esc(e.date)} — ${esc(e.event)}</li>`).join("")}</ul>` : `<p class="muted">No major scheduled events in the next 3 weeks.</p>`}
      <p class="muted small">Short-term trades are discounted right before FOMC, CPI and jobs reports.</p>
      ${Object.keys(m.shocks || {}).length ? `<h3>Overnight shocks</h3><ul>${Object.entries(m.shocks).map(([k, v]) => `<li>${esc(k)}: ${k === "rates" ? num(v, 2) + " pt" : pct(v * 100)}</li>`).join("")}</ul><p class="muted small">Stocks with high sensitivity to these moves were demoted and given tighter stops.</p>` : ""}</div></div>`;
    const src = DATA.sources || {};
    if (Object.keys(src).length) {
      const icon = { working: "✅ working", rejected: "⚠️ key rejected / limit reached", missing: "❌ not set", unused: "➖ not needed this run" };
      h += `<h2>Data sources &amp; API keys</h2><div class="tbl"><table><thead><tr><th class="l">Source</th><th class="l">Status</th><th>OK calls</th><th>Failed</th><th class="l">Used for</th></tr></thead><tbody>${Object.entries(src).map(([k, v]) => `<tr><td class="l">${esc(k)}</td><td class="l">${icon[v.state] || esc(v.state)}${v.note ? `<span class="warn-t">${esc(v.note)}</span>` : ""}</td><td>${v.ok_calls ?? ""}</td><td>${v.failed_calls ?? ""}</td><td class="l" style="white-space:normal">${esc(v.used_for)}</td></tr>`).join("")}</tbody></table></div>`;
    }
    h += `<h2>Global markets</h2><div class="tbl"><table><thead><tr><th class="l">Market</th><th>Last</th><th>1 day</th><th>5 days</th><th>1 month</th><th>Above 200d</th></tr></thead><tbody>${(m.rows || []).map((r) => {
      const isF = /FRED/.test(r.name);
      const f = (v) => (isF ? `<span class="${cls(v)}">${v > 0 ? "+" : ""}${num(v, 2)}</span>` : `<span class="${cls(v)}">${pct(v)}</span>`);
      return `<tr><td class="l">${esc(r.name)}</td><td>${num(r.last, 2)}</td><td>${f(r.chg_1d)}</td><td>${f(r.chg_5d)}</td><td>${f(r.chg_21d)}</td><td>${r.above_200d === null || r.above_200d === undefined ? "" : r.above_200d ? "✅" : "❌"}</td></tr>`;
    }).join("")}</tbody></table></div>`;
    h += `<h2>Sector rotation</h2><div class="tbl"><table><thead><tr><th class="l">Sector</th><th>Mkt</th><th>Rank</th><th>1 month</th><th>3 months</th><th>6 months</th><th>Above 200d</th></tr></thead><tbody>${(m.sectors?.sectors || []).map((r) => `<tr><td class="l">${esc(r.sector)} <span class="muted small">${esc(r.etf)}</span>${(m.sectors.favored || []).includes(r.sector) ? ' <span class="tag">cycle favored</span>' : ""}</td><td>${r.market}</td><td>${r.rank}</td><td class="${cls(r.ret_1m)}">${pct(r.ret_1m)}</td><td class="${cls(r.ret_3m)}">${pct(r.ret_3m)}</td><td class="${cls(r.ret_6m)}">${pct(r.ret_6m)}</td><td>${r.above_200dma ? "✅" : "❌"}</td></tr>`).join("")}</tbody></table></div>`;
    return h;
  }

  function statTable(title, obj) {
    const rows = Object.entries(obj || {});
    if (!rows.length) return "";
    return `<div class="card"><h3>${esc(title)}</h3><div class="tbl" style="border:0"><table><thead><tr><th class="l">Group</th><th>Picks</th><th>Target hit</th><th>Profitable</th><th>Avg return</th><th>vs index</th></tr></thead><tbody>${rows.map(([k, v]) => `<tr><td class="l">${esc(k.replace(/_/g, " "))}</td><td>${v.n}</td><td>${pct(v.hit_rate * 100, 0, false)}</td><td>${pct(v.win_rate * 100, 0, false)}</td><td class="${cls(v.avg_return)}">${pct(v.avg_return)}</td><td class="${cls(v.avg_excess)}">${pct(v.avg_excess)}</td></tr>`).join("")}</tbody></table></div></div>`;
  }

  function trackTab() {
    const t = TRACK || {};
    const s = t.summary || {};
    const o = s.overall || {};
    const L = DATA.learning || {};
    let h = `<div class="stats">
      <div class="stat"><div class="l">Open picks being tracked</div><div class="v">${s.n_open ?? 0}</div></div>
      <div class="stat"><div class="l">Closed picks</div><div class="v">${s.n_closed ?? 0}</div></div>
      <div class="stat"><div class="l">Target hit rate</div><div class="v">${o.hit_rate !== undefined ? pct(o.hit_rate * 100, 0, false) : "–"}</div></div>
      <div class="stat"><div class="l">Profitable picks</div><div class="v">${o.win_rate !== undefined ? pct(o.win_rate * 100, 0, false) : "–"}</div></div>
      <div class="stat"><div class="l">Average return / vs index</div><div class="v">${pct(o.avg_return)}</div><div class="l">${pct(o.avg_excess)} vs SPY/TSX</div></div>
      <div class="stat"><div class="l">Success model</div><div class="v">${L.model ? "AUC " + num(L.model.auc, 2) : "–"}</div><div class="l">${L.model ? L.model.n + " samples, trained " + esc(L.model.trained) : "trains after the first backtest"}</div></div>
    </div>`;
    if (s.open_now) h += `<h2>Open picks today</h2><div class="stats">
      <div class="stat"><div class="l">Open picks marked to market</div><div class="v">${s.open_now.n}</div></div>
      <div class="stat"><div class="l">Average gain so far</div><div class="v ${cls(s.open_now.avg_return)}">${pct(s.open_now.avg_return)}</div></div>
      <div class="stat"><div class="l">vs the market, same days</div><div class="v ${cls(s.open_now.avg_excess)}">${pct(s.open_now.avg_excess)}</div></div>
      <div class="stat"><div class="l">Beating the market</div><div class="v">${s.open_now.beating_market !== null ? pct(s.open_now.beating_market * 100, 0, false) : "–"}</div><div class="l">in profit: ${pct(s.open_now.in_profit * 100, 0, false)}</div></div></div>`;
    if (!s.n_closed) h += `<div class="card muted">No picks have closed yet. Short-term picks usually resolve within 1-4 weeks; this tab fills in automatically. Until then, the backtest below shows how each strategy did historically.</div>`;
    h += `<div class="grid">${statTable("By strategy", s.by_strategy)}${statTable("By tab", s.by_tab)}${statTable("By market regime", s.by_regime)}${statTable("Dip & Reversal by drop cause", s.by_cause_label)}</div>`;
    const bt = L.backtest;
    if (bt && bt.by_strategy) {
      h += `<h2>Historical backtest (bootstrap)</h2><p class="intro">${esc(bt.note)} ${bt.n_trades} simulated trades on ${bt.n_symbols} liquid symbols over ${bt.years} years, run ${esc(bt.run_date)}.</p>
      <div class="tbl"><table><thead><tr><th class="l">Strategy</th><th>Trades</th><th>Target hit</th><th>Stopped</th><th>Profitable</th><th>Avg return</th></tr></thead><tbody>${Object.entries(bt.by_strategy).map(([k, v]) => `<tr><td class="l">${esc(k.replace(/_/g, " "))}</td><td>${v.n}</td><td>${pct(v.target_rate * 100, 0, false)}</td><td>${pct(v.stop_rate * 100, 0, false)}</td><td>${pct(v.win_rate * 100, 0, false)}</td><td class="${cls(v.avg_return_pct)}">${pct(v.avg_return_pct)}</td></tr>`).join("")}</tbody></table></div>`;
    }
    const w = L.weights;
    if (w && w.strategy) {
      const regs = Object.keys(w.strategy), strats = Object.keys(w.strategy[regs[0]] || {});
      h += `<h2>What the scanner has learned</h2><p class="intro">Strategy weights per market regime (1.0 = neutral; higher = trusted more). Current regime: <b>${esc(DATA.market.regime)}</b>.</p>
      <div class="tbl"><table><thead><tr><th class="l">Strategy</th>${regs.map((r) => `<th>${esc(r.replace("_", " "))}</th>`).join("")}</tr></thead><tbody>${strats.map((s2) => `<tr><td class="l">${esc(s2.replace(/_/g, " "))}</td>${regs.map((r) => `<td${r === DATA.market.regime ? ' style="font-weight:700"' : ""}>${num(w.strategy[r][s2], 2)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
    }
    const picks = t.picks || [];
    if (picks.length) {
      h += `<h2>Pick history</h2><div class="tbl"><table><thead><tr><th class="l">Date</th><th class="l">Symbol</th><th class="l">Tab</th><th class="l">Strategy</th><th>Entry</th><th>Target</th><th>Stop</th><th class="l">Status</th><th>Now / exit</th><th>Return</th><th>vs index</th><th>Stop→Target</th></tr></thead><tbody>${picks.slice(0, 300).map((p) => `<tr><td class="l">${esc(p.date)}</td><td class="l"><a href="${yahoo(p.symbol)}" target="_blank" rel="noopener">${esc(p.symbol)}</a></td><td class="l">${esc(p.tab)}</td><td class="l">${esc((p.strategy || "").replace(/_/g, " "))}</td><td>${price(p.entry)}</td><td>${price(p.target)}</td><td>${price(p.stop)}</td><td class="l ${p.status === "target" ? "up" : p.status === "stop" ? "down" : ""}">${esc(p.status === "target" ? "✅ target" : p.status === "stop" ? "❌ stopped" : p.status === "expired" ? "⏱ expired" : "open")}</td><td>${price(p.last_price)}</td><td class="${cls(p.return_pct)}">${pct(p.return_pct)}</td><td class="${cls(p.excess_pct)}">${pct(p.excess_pct)}</td><td>${p.progress_pct === null || p.progress_pct === undefined ? "" : `<div class="bar" title="${num(p.progress_pct, 0)}% of the way from stop to target"><i style="width:${Math.max(0, Math.min(100, p.progress_pct))}%"></i></div>`}</td></tr>`).join("")}</tbody></table></div>`;
    }
    return h;
  }

  const SECTION_TITLES = { headline: "", alerts: "⚠ Alerts", market: "Market", portfolio: "Portfolio", gainers: "▲ Gainers", losers: "▼ Losers", trades: "Paper trades", picks: "Picks" };

  function reportCard(r, open) {
    const sec = r.sections || {};
    let h = `<details class="card" ${open ? "open" : ""}><summary><b>${esc(r.time)}</b> · ${esc(r.session)} — ${esc((sec.headline || [""])[0].replace(/^.*?\)\.\s*/, ""))}</summary>`;
    for (const k of ["alerts", "market", "portfolio", "gainers", "losers", "trades", "picks"]) {
      const items = sec[k] || [];
      if (!items.length) continue;
      const c = k === "gainers" ? "up" : k === "losers" ? "down" : k === "alerts" ? "warn-t" : "";
      h += `<h3>${SECTION_TITLES[k]}</h3><ul>${items.map((t) => `<li class="${c}">${esc(t)}</li>`).join("")}</ul>`;
    }
    return h + `</details>`;
  }

  function todayTab() {
    const reps = (REPORTS || []).slice().reverse();
    if (!reps.length) return `<div class="card muted">The first daily summary appears after the next "Daily watch" run (weekdays: pre-market, midday, after the close and after-hours).</div>`;
    let h = "";
    const pfs = PF && PF.summary;
    if (pfs) h += `<div class="stats"><div class="stat"><div class="l">Paper portfolio</div><div class="v">C$${num(pfs.total_cad, 0)}</div><div class="l ${cls(pfs.total_return_pct)}">${pct(pfs.total_return_pct, 2)} since start</div></div>
      <div class="stat"><div class="l">Open gain / loss</div><div class="v ${cls(pfs.open_pnl_cad)}">C$${num(pfs.open_pnl_cad, 0)}</div></div>
      <div class="stat"><div class="l">Realized gain / loss</div><div class="v ${cls(pfs.realized_pnl_cad)}">C$${num(pfs.realized_pnl_cad, 0)}</div><div class="l">${pfs.winning_trades}/${pfs.closed_trades} trades won</div></div>
      <div class="stat"><div class="l">Risk score</div><div class="v">${num(DATA.market.risk_score, 0)}</div><div class="l">${esc(DATA.market.risk_level)}</div></div></div>`;
    h += reportCard(reps[0], true);
    if (reps.length > 1) h += `<h2>Earlier checks</h2>` + reps.slice(1, 40).map((r) => reportCard(r, false)).join("");
    return h;
  }

  function sparkline(hist) {
    const v = (hist || []).map((x) => x.total_cad).filter((x) => x);
    if (v.length < 2) return "";
    const w = 600, ht = 120, mn = Math.min(...v), mx = Math.max(...v), rg = mx - mn || 1;
    const pts = v.map((y, i) => `${(i / (v.length - 1)) * w},${ht - 8 - ((y - mn) / rg) * (ht - 16)}`).join(" ");
    return `<div class="card"><h3>Portfolio value (C$)</h3><svg viewBox="0 0 ${w} ${ht}" width="100%" height="${ht}" preserveAspectRatio="none" role="img" aria-label="portfolio value over time"><polyline fill="none" stroke="var(--accent)" stroke-width="2" points="${pts}"/></svg><div class="legend">low C$${num(mn, 0)} · high C$${num(mx, 0)}</div></div>`;
  }

  function portfolioTab() {
    if (!PF) return `<div class="card muted">No paper portfolio yet.</div>`;
    const s = PF.summary || {};
    let h = `<div class="stats">
      <div class="stat"><div class="l">Total value</div><div class="v">C$${num(s.total_cad, 0)}</div><div class="l ${cls(s.total_return_pct)}">${pct(s.total_return_pct, 2)} since start (C$${num(PF.start_cash, 0)})</div></div>
      <div class="stat"><div class="l">Cash</div><div class="v">C$${num(s.cash_cad, 0)}</div></div>
      <div class="stat"><div class="l">Invested</div><div class="v">C$${num(s.invested_cad, 0)}</div><div class="l">USD/CAD ${num(s.usd_cad, 4)}</div></div>
      <div class="stat"><div class="l">Open gain / loss</div><div class="v ${cls(s.open_pnl_cad)}">C$${num(s.open_pnl_cad, 0)}</div></div>
      <div class="stat"><div class="l">Closed trades</div><div class="v">${s.closed_trades ?? 0}</div><div class="l">won ${s.winning_trades ?? 0}, realized C$${num(s.realized_pnl_cad, 0)}</div></div>
    </div><p class="muted small">Prices as of ${esc(s.as_of || "")}. <button class="btn sm" id="addany">+ Add any stock</button> <button class="btn sm ghost" id="tsetup2">Trading setup</button></p>`;
    h += sparkline(PF.equity_history);
    const rows = s.holdings || PF.positions || [];
    h += `<h2>Holdings</h2><div class="tbl"><table class="picks"><thead><tr><th class="l">Stock</th><th>Qty</th><th>Bought at</th><th>Now</th><th>Today</th><th>Pre/after-hours</th><th>Value C$</th><th>Gain/loss</th><th>vs index</th><th>Stop→Target</th><th class="l">Why</th></tr></thead><tbody>${rows.map((r) => `<tr class="pick">
      <td><a class="sym" href="${yahoo(r.symbol)}" target="_blank" rel="noopener">${esc(r.symbol)}</a><span class="nm">${esc(r.source === "manual" ? "your paper trade" : (r.tab || "") + " pick")} · ${esc((r.buy_time || "").slice(0, 10))}</span></td>
      <td data-l="Qty">${num(r.qty, 2)}</td><td data-l="Bought at">${r.currency === "CAD" ? "C$" : "$"}${price(r.buy_price)}</td>
      <td data-l="Now">${r.currency === "CAD" ? "C$" : "$"}${price(r.price)} <span class="muted small">${esc(r.session || "")}</span></td>
      <td data-l="Today" class="${cls(r.day_change_pct)}">${pct(r.day_change_pct)}</td>
      <td data-l="Pre/after-hours" class="${cls(r.ext_move_pct)}">${r.ext_move_pct === undefined || r.ext_move_pct === null ? "–" : pct(r.ext_move_pct)}</td>
      <td data-l="Value">C$${num(r.value_cad, 0)}</td>
      <td data-l="Gain/loss" class="${cls(r.pnl_cad)}">C$${num(r.pnl_cad, 0)} (${pct(r.pnl_pct)})</td>
      <td data-l="vs index" class="${cls(r.excess_pct)}">${pct(r.excess_pct)}</td>
      <td data-l="Stop→Target">${r.progress_pct === undefined || r.progress_pct === null ? "hold" : `<div class="bar" title="${num(r.progress_pct, 0)}%"><i style="width:${Math.max(0, Math.min(100, r.progress_pct))}%"></i></div>`}</td>
      <td class="reason">${esc(r.reason || "")}<br><button class="btn sm ghost" data-sell="${esc(r.symbol)}" data-cur="${esc(r.currency)}">Sell</button></td></tr>`).join("")}</tbody></table></div>`;
    const ords = PF.orders || [];
    if (ords.length) h += `<h2>Waiting limit orders</h2><div class="tbl"><table><thead><tr><th class="l">Symbol</th><th>Buy at or below</th><th>Amount C$</th><th class="l">Placed</th><th class="l">Expires</th><th></th></tr></thead><tbody>${ords.map((o) => `<tr><td class="l">${esc(o.symbol)}</td><td>${price(o.limit)}</td><td>${num(o.amount_cad, 0)}</td><td class="l">${esc(o.placed)}</td><td class="l">${esc(o.expires)}</td><td><button class="btn sm ghost" data-cancel="${esc(o.symbol)}">Cancel</button></td></tr>`).join("")}</tbody></table></div>`;
    const tr = (PF.trades || []).slice().reverse();
    if (tr.length) h += `<h2>Trade log</h2><div class="tbl"><table><thead><tr><th class="l">Time</th><th class="l">Action</th><th class="l">Symbol</th><th>Qty</th><th>Price</th><th>Value C$</th><th>Gain/loss</th><th class="l">Reason</th></tr></thead><tbody>${tr.slice(0, 200).map((t) => `<tr><td class="l">${esc(t.time)}</td><td class="l ${t.action === "BUY" ? "" : cls(t.pnl_cad)}">${esc(t.action)}</td><td class="l">${esc(t.symbol)}</td><td>${num(t.qty, 2)}</td><td>${price(t.price)} ${esc(t.currency)}</td><td>${num(t.value_cad, 0)}</td><td class="${cls(t.pnl_cad)}">${t.pnl_cad === undefined ? "" : "C$" + num(t.pnl_cad, 0) + " (" + pct(t.pnl_pct) + ")"}</td><td class="l" style="white-space:normal;min-width:260px">${esc(t.reason || "")}</td></tr>`).join("")}</tbody></table></div>`;
    return h;
  }

  function render() {
    const info = TAB_INFO[current];
    let h = `<p class="intro">${esc(info[1])}</p>`;
    if (current === "today") h += todayTab();
    else if (current === "portfolio") h += portfolioTab();
    else if (current === "risk") h += riskTab();
    else if (current === "track") h += trackTab();
    else h += pickTable(DATA.tabs[current], current);
    $("#main").innerHTML = h;
    document.querySelectorAll("[data-buy]").forEach((b) => b.addEventListener("click", (e) => {
      e.stopPropagation();
      const [t, i] = b.dataset.buy.split(":");
      tradeDialog("buy", PICKROWS[t][+i]);
    }));
    document.querySelectorAll("[data-sell]").forEach((b) => b.addEventListener("click", (e) => {
      e.stopPropagation();
      tradeDialog("sell", { symbol: b.dataset.sell, currency: b.dataset.cur });
    }));
    document.querySelectorAll("[data-cancel]").forEach((b) => b.addEventListener("click", (e) => {
      e.stopPropagation();
      const m = modal(`<h3>Cancel limit order for ${esc(b.dataset.cancel)}?</h3><div class="mbtns"><button class="btn" id="c_go">Cancel order</button><button class="btn ghost" data-close>Keep it</button></div><p id="c_msg" class="small"></p>`);
      m.querySelector("#c_go").onclick = () => dispatchTrade({ action: "cancel", symbol: b.dataset.cancel }, m.querySelector("#c_msg"));
    }));
    const ts2 = $("#tsetup2");
    if (ts2) ts2.onclick = () => setupDialog();
    const addAny = $("#addany");
    if (addAny) addAny.onclick = () => tradeDialog("buy", { symbol: "" });
    document.querySelectorAll("tr.pick").forEach((tr) => tr.addEventListener("click", (e) => {
      if (e.target.closest("a") || e.target.closest("button")) return;
      const d = $(`tr.detail[data-d="${tr.dataset.i}"]`);
      if (d) d.hidden = !d.hidden;
    }));
    document.querySelectorAll("#tabs button").forEach((b) => {
      b.setAttribute("aria-selected", b.dataset.t === current ? "true" : "false");
      if (b.dataset.t === current && b.scrollIntoView) b.scrollIntoView({ block: "nearest", inline: "center" });
    });
    try { localStorage.setItem("tab", current); } catch (e) { /* ignore */ }
  }

  function header() {
    const m = DATA.market;
    $("#meta").textContent = `Full scan ${DATA.generated_et}${DATA.market_refreshed_et ? " · prices/risk " + DATA.market_refreshed_et : ""} · ${DATA.universe.total.toLocaleString()} symbols scanned · ${DATA.universe.liquid.toLocaleString()} liquid`;
    const rc = m.risk_level === "high" ? "bad" : m.risk_level === "elevated" ? "warn" : "good";
    const tc = m.trend === "bull" ? "good" : m.trend === "bear" ? "bad" : "";
    const missing = Object.entries(DATA.keys_present || {}).filter(([, v]) => !v).map(([k]) => k);
    $("#pills").innerHTML = `<span class="pill ${tc}">Regime: ${esc(m.trend)} / ${esc(m.volatility)} vol</span><span class="pill ${rc}">Risk ${num(m.risk_score, 0)}/100</span>${m.vix ? `<span class="pill">VIX ${num(m.vix, 1)}</span>` : ""}${missing.length ? `<span class="pill warn" title="Missing: ${esc(missing.join(", "))}">Limited data mode</span>` : ""}`;
    if (m.banner) { $("#banner").hidden = false; $("#banner").textContent = "⚠ " + m.banner; }
    $("#disclaimer").textContent = DATA.disclaimer;
    $("#tabs").innerHTML = ORDER.map((t) => {
      const n = DATA.tabs[t] ? `<span class="n">${DATA.tabs[t].length}</span>` : "";
      return `<button role="tab" data-t="${t}">${esc(TAB_INFO[t][0])}${n}</button>`;
    }).join("");
    document.querySelectorAll("#tabs button").forEach((b) => b.addEventListener("click", () => { current = b.dataset.t; render(); }));
  }

  async function load() {
    try {
      const bust = "?t=" + Date.now();
      const [a, b, c, d] = await Promise.all(["latest", "track_record", "portfolio", "daily_reports"].map((f) => fetch(`data/${f}.json` + bust)));
      if (!a.ok) throw new Error("latest.json " + a.status);
      DATA = await a.json();
      TRACK = b.ok ? await b.json() : null;
      PF = c.ok ? await c.json() : null;
      REPORTS = d.ok ? await d.json() : null;
    } catch (e) {
      $("#main").innerHTML = `<div class="card">No scan results yet. Run the "Daily scan" workflow once (see README), then reload this page.<br><span class="muted small">${esc(e.message)}</span></div>`;
      $("#meta").textContent = "";
      return;
    }
    try { const t = localStorage.getItem("tab"); if (t && ORDER.includes(t)) current = t; } catch (e) { /* ignore */ }
    header();
    render();
  }
  load();
})();
