/* Stock Scanner dashboard: a static page that reads the JSON files the scheduled runs publish. */
(function () {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const isNum = (v) => v !== null && v !== undefined && v !== "" && !isNaN(v);
  const num = (v, d = 2) => (isNum(v) ? Number(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }) : "–");
  const pct = (v, d = 1, sign = true) => (isNum(v) ? (sign && v > 0 ? "+" : "") + Number(v).toFixed(d) + "%" : "–");
  const cls = (v) => (isNum(v) ? (v > 0 ? "up" : v < 0 ? "down" : "") : "");
  const price = (v) => (isNum(v) ? (v >= 1 ? num(v, 2) : num(v, 4)) : "–");
  const isCad = (s) => /\.(TO|V)$/.test(s || "");
  const cur = (r) => (r.currency === "CAD" || isCad(r.symbol) ? "C$" : "US$");
  const cad = (v) => (isNum(v) ? (v < 0 ? "-" : "") + "C$" + num(Math.abs(v), 0) : "–");
  const cadSigned = (v) => (isNum(v) ? (v > 0 ? "+" : v < 0 ? "-" : "") + "C$" + num(Math.abs(v), 0) : "–");
  const yahoo = (s) => "https://finance.yahoo.com/quote/" + encodeURIComponent(s);
  const fmtDate = (d) => {
    if (!d) return "";
    const t = new Date(String(d).slice(0, 10) + "T12:00:00");
    return isNaN(t) ? String(d) : t.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  };

  const PICK_TABS = {
    short: ["Short term", "Ideas for up to about a month: breakouts, post-earnings moves and bounces in healthy uptrends."],
    medium: ["Medium term", "Ideas for 1-6 months: momentum leaders and companies with rising estimates or insider buying."],
    long: ["Long term", "Ideas for 6+ months: quality companies at fair prices and steady defensive names."],
    etf: ["ETFs", "Funds with the best trend and risk profile. Leveraged, inverse and cash-like funds are left out."],
    speculative: ["Speculative", "Penny stocks (under $5) that passed extra safety checks. High risk: small amounts only."],
    dip: ["Dip & Reversal", "Good stocks that fell hard, mostly because of the market rather than the company. Only act at the 'Buy signal' stage."],
  };
  const PAGES = [
    ["today", "Today"], ["picks", "Picks"], ["mine", "My Portfolio"], ["app", "App's Test Portfolio"], ["market", "Market"], ["track", "Track Record"],
  ];
  let DATA = null, TRACK = null, PF = null, REPORTS = null;
  let page = "today", pickTab = "short";
  const ROWS = {};   // rows by key for buttons

  // ------------------------------------------------------------------ trading buttons (GitHub workflow)
  const REPO = (() => {
    const gh = location.hostname.endsWith(".github.io");
    return (gh ? location.hostname.split(".")[0] : "techgorb") + "/" + (gh ? location.pathname.split("/")[1] || "Stock-Scanner" : "Stock-Scanner");
  })();
  const getToken = () => { try { return localStorage.getItem("gh_trade_token") || ""; } catch (e) { return ""; } };
  const setToken = (t) => { try { t ? localStorage.setItem("gh_trade_token", t) : localStorage.removeItem("gh_trade_token"); } catch (e) { /* ignore */ } };

  function modal(html) {
    let m = $("#modal");
    if (!m) { m = document.createElement("div"); m.id = "modal"; document.body.appendChild(m); }
    m.innerHTML = `<div class="mback"></div><div class="mbox" role="dialog" aria-modal="true">${html}</div>`;
    m.hidden = false;
    $(".mback", m).onclick = closeModal;
    $$("[data-close]", m).forEach((b) => (b.onclick = closeModal));
    return m;
  }
  function closeModal() { const m = $("#modal"); if (m) m.hidden = true; }

  function setupDialog(after) {
    const has = !!getToken();
    const m = modal(`<h3>Connect the Add / Sell buttons</h3>
      <p class="small">The buttons record pretend trades in your GitHub repository. They need a GitHub token that can only start
      workflows in <b>${esc(REPO)}</b>. It is saved only in this browser. Do this once on each device.</p>
      <ol class="small"><li>On github.com: your photo (top right) → <b>Settings</b> → <b>Developer settings</b> (bottom left).</li>
      <li><b>Personal access tokens</b> → <b>Fine-grained tokens</b> → <b>Generate new token</b>.</li>
      <li>Name: <i>stock scanner buttons</i>. Expiration: 1 year.</li>
      <li>Repository access: <b>Only select repositories</b> → <b>${esc(REPO.split("/")[1])}</b>.</li>
      <li>Permissions → Repository permissions → <b>Actions: Read and write</b>. Nothing else.</li>
      <li><b>Generate token</b>, copy it and paste it here:</li></ol>
      <input id="tok" type="password" placeholder="github_pat_..." autocomplete="off" value="${has ? "••••••••" : ""}">
      <div class="mbtns"><button class="btn" id="tsave">Save &amp; test</button>${has ? '<button class="btn ghost" id="tdel">Remove</button>' : ""}<button class="btn ghost" data-close>Close</button></div>
      <p id="tmsg" class="small"></p>`);
    $("#tsave", m).onclick = async () => {
      const v = $("#tok", m).value.trim();
      if (v && !v.startsWith("••")) setToken(v);
      const msg = $("#tmsg", m);
      msg.textContent = "Testing…";
      try {
        const r = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/paper.yml`, { headers: { Authorization: "Bearer " + getToken(), Accept: "application/vnd.github+json" } });
        if (!r.ok) throw new Error("GitHub said " + r.status);
        msg.innerHTML = '<span class="up">✓ Connected.</span>';
        if (after) setTimeout(after, 500);
      } catch (e) { msg.innerHTML = `<span class="down">✗ Could not connect (${esc(e.message)}). Check the token and its Actions permission.</span>`; }
    };
    const del = $("#tdel", m);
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
      if (r.status !== 204) throw new Error("GitHub said " + r.status);
      msgEl.innerHTML = '<span class="up">✓ Sent. My Portfolio updates in about 2 minutes (reload the page).</span>';
    } catch (e) { msgEl.innerHTML = `<span class="down">✗ ${esc(e.message)}</span>`; }
  }

  function tradeDialog(kind, r) {
    if (!getToken()) { setupDialog(() => tradeDialog(kind, r)); return; }
    const buy = kind === "buy";
    const c = r.symbol ? cur(r) : "the stock's currency";
    const m = modal(`<h3>${buy ? "Add to my portfolio" : "Sell from my portfolio"}${r.symbol ? ": " + esc(r.symbol) : ""}</h3>
      ${r.name ? `<p class="muted small">${esc(r.name)}</p>` : ""}
      <label>Ticker<input id="f_sym" value="${esc(r.symbol || "")}" placeholder="e.g. AAPL or SHOP.TO"></label>
      <label>Amount in C$ ${buy ? "" : "(leave empty to sell all)"}<input id="f_amt" type="number" min="1" step="any" value="${buy ? 5000 : ""}"></label>
      <label>Price per share in ${c} <span class="muted">(empty = live market price)</span><input id="f_px" type="number" min="0" step="any" value="${buy && r.entry ? r.entry : ""}"></label>
      ${buy ? `<div class="radios"><label><input type="radio" name="ot" value="now" checked> Add now at this price</label>
      <label><input type="radio" name="ot" value="limit"> Buy only if the price drops to this (waits up to 30 days)</label></div>
      <div class="two"><label>Target<input id="f_tg" type="number" step="any" value="${r.target ?? ""}"></label>
      <label>Stop-loss<input id="f_st" type="number" step="any" value="${r.stop ?? ""}"></label></div>
      <label class="chk"><input id="f_ae" type="checkbox"> Sell automatically at the target or stop</label>` : ""}
      <div class="mbtns"><button class="btn" id="f_go">${buy ? "Add to my portfolio" : "Sell"}</button><button class="btn ghost" data-close>Cancel</button></div>
      <p id="f_msg" class="small"></p><p class="muted small">Pretend money only. No real order is placed.</p>`);
    $("#f_go", m).onclick = () => {
      const v = (id) => ($(id, m) ? $(id, m).value.trim() : "");
      const sym = v("#f_sym").toUpperCase();
      if (!/^[A-Z0-9.\-^=]{1,15}$/.test(sym)) { $("#f_msg", m).textContent = "Please enter a valid ticker."; return; }
      const inputs = { action: kind, symbol: sym, amount_cad: v("#f_amt"), price: v("#f_px") };
      if (buy) Object.assign(inputs, { order_type: ($('input[name="ot"]:checked', m) || {}).value || "now", target: v("#f_tg"), stop: v("#f_st"),
        auto_exit: $("#f_ae", m).checked ? "true" : "false", note: (r.strategy_label ? r.strategy_label + " pick" : "added by you").slice(0, 80) });
      dispatchTrade(inputs, $("#f_msg", m));
    };
  }

  // ------------------------------------------------------------------ picks
  function pickedOn(r) { return r.picked_on || (DATA.generated_et || "").slice(0, 10); }

  function pickCard(r, tab, i) {
    const c = cur(r), key = tab + ":" + i;
    ROWS[key] = r;
    const dip = tab === "dip";
    const warns = r.warnings || [];
    const stage = dip ? `<span class="badge ${r.stage === "Buy signal" ? "good" : r.stage === "Setting up" ? "warn" : ""}">${esc(r.stage)}</span>` : "";
    return `<article class="pick">
      <div class="ph"><div><a class="sym" href="${yahoo(r.symbol)}" target="_blank" rel="noopener">${esc(r.symbol)}</a> ${stage}
        <div class="nm">${esc(r.name || "")}</div></div>
        <div class="when">Picked<br><b>${esc(fmtDate(pickedOn(r)))}</b></div></div>
      <div class="levels">
        <div><span>Price</span><b>${c}${price(r.price)}</b></div>
        <div><span>Target</span><b class="up">${c}${price(r.target)}</b><i class="up">${pct(r.upside_pct, 0)}</i></div>
        <div><span>Stop</span><b class="down">${c}${price(r.stop)}</b><i class="down">${pct(r.downside_pct ?? ((r.stop / r.entry - 1) * 100), 0)}</i></div>
      </div>
      <div class="meta"><span title="Estimated chance of reaching the target before the stop">Confidence <b>${r.confidence}%</b></span>
        <span>Hold <b>${esc(r.hold || "")}</b></span>${r.sector && r.sector !== "Unknown" && r.sector !== "ETF" ? `<span>${esc(r.sector)}</span>` : ""}</div>
      ${warns.length ? `<div class="warn-t">⚠ ${esc(warns[0])}${warns.length > 1 ? ` <span class="muted">+${warns.length - 1} more</span>` : ""}</div>` : ""}
      <div class="acts"><button class="btn sm" data-buy="${key}">+ Add to my portfolio</button><button class="btn sm ghost" data-more="${key}">Details</button></div>
      <div class="more" id="more-${key.replace(":", "-")}" hidden>${details(r, dip)}</div>
    </article>`;
  }

  function details(r, dip) {
    const kv = (k, v) => (v === null || v === undefined || v === "" || v === "–" ? "" : `<div><span>${k}</span>${v}</div>`);
    let h = `<p class="reason">${esc(r.reason || "")}</p>`;
    if ((r.warnings || []).length > 1) h += `<ul class="warns">${r.warnings.map((w) => `<li>⚠ ${esc(w)}</li>`).join("")}</ul>`;
    if (dip) {
      h += decompBar(r) + `<div class="kv">` + kv("2nd target", cur(r) + price(r.target2)) + kv("RSI", num(r.rsi14, 0)) + `</div>`;
      h += `<div class="checks">${Object.entries(r.checks || {}).map(([k, v]) => `<span>${v ? "✅" : "❌"} ${esc(k.replace(/_/g, " "))}</span>`).join("")}</div>`;
      if ((r.headlines || []).length) h += `<p class="small"><b>Recent news</b></p><ul class="small">${r.headlines.map((n) => `<li>${n.url ? `<a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.title)}</a>` : esc(n.title)}</li>`).join("")}</ul>`;
      return h;
    }
    h += `<div class="kv">` + kv("Strategy", esc(r.strategy_label || "")) + kv("Reward / risk", num(r.risk_reward, 1)) +
      kv("Suggested size", num(r.position_size_pct, 1) + "% of account") + kv("Next earnings", esc(fmtDate(r.next_earnings))) +
      kv("P/E", num(r.pe, 1)) + kv("Piotroski (0-9)", num(r.piotroski, 0)) + kv("Altman Z", num(r.altman_z, 1)) +
      kv("RSI", num(r.rsi14, 0)) + kv("3-month return", pct(r.ret_3m_pct)) + kv("Daily $ volume", "$" + num(r.dollar_volume_m, 0) + "M") + `</div>`;
    const fs = r.factor_scores || {};
    if (Object.keys(fs).length) h += `<div class="bars">${Object.entries(fs).map(([k, v]) => `<div><span>${esc(k.replace("_", " "))}</span><div class="bar"><i style="width:${v}%"></i></div></div>`).join("")}</div>`;
    return h;
  }

  function decompBar(r) {
    const parts = [["Market", r.drop_market_pct, "var(--accent)"], ["Sector", r.drop_sector_pct, "#8a63d2"], ["Global", r.drop_factors_pct, "var(--warn)"], ["Company", r.drop_company_pct, "var(--bad)"]];
    const tot = parts.reduce((a, p) => a + Math.max(0, -(p[1] || 0)), 0) || 1;
    return `<p class="small">Fell ${pct(r.drop_pct)} — what caused it:</p><div class="decomp">${parts.map((p) => `<i style="width:${(100 * Math.max(0, -(p[1] || 0))) / tot}%;background:${p[2]}"></i>`).join("")}</div>
      <div class="legend">${parts.map((p) => `<b style="background:${p[2]}"></b>${p[0]} ${pct(p[1])}`).join("")}</div>`;
  }

  function picksPage() {
    const chips = Object.entries(PICK_TABS).map(([k, v]) => `<button class="chip" data-pt="${k}" aria-pressed="${k === pickTab}">${v[0]} <span>${(DATA.tabs[k] || []).length}</span></button>`).join("");
    const rows = DATA.tabs[pickTab] || [];
    let h = `<div class="chips">${chips}</div><p class="intro">${esc(PICK_TABS[pickTab][1])} From the full scan on <b>${esc(fmtDate(DATA.generated_et))}</b>.</p>`;
    h += rows.length ? `<div class="cards">${rows.map((r, i) => pickCard(r, pickTab, i)).join("")}</div>`
      : `<div class="card muted">No picks passed all the checks this time. That is normal in weak or risky markets.</div>`;
    return h;
  }

  // ------------------------------------------------------------------ portfolios
  function group(source) {
    const hs = ((PF && PF.summary && PF.summary.holdings) || []).filter((h) => (source === "auto") === (h.source === "auto"));
    const cost = hs.reduce((a, h) => a + (h.cost_cad || 0), 0);
    const val = hs.reduce((a, h) => a + (h.value_cad || 0), 0);
    const day = hs.reduce((a, h) => a + (isNum(h.day_change_pct) ? (h.value_cad * h.day_change_pct) / (100 + h.day_change_pct) : 0), 0);
    const trades = ((PF && PF.trades) || []).filter((t) => (source === "auto") === (t.source === "auto"));
    const sells = trades.filter((t) => t.action === "SELL");
    return { hs, cost, val, day, trades, realized: sells.reduce((a, t) => a + (t.pnl_cad || 0), 0), sells };
  }

  function tiles(g) {
    return `<div class="stats">
      <div class="stat"><div class="l">Value now</div><div class="v">${cad(g.val)}</div><div class="l">invested ${cad(g.cost)}</div></div>
      <div class="stat"><div class="l">Gain / loss</div><div class="v ${cls(g.val - g.cost)}">${cadSigned(g.val - g.cost)}</div><div class="l ${cls(g.val - g.cost)}">${g.cost ? pct(((g.val / g.cost) - 1) * 100, 2) : "–"}</div></div>
      <div class="stat"><div class="l">Today</div><div class="v ${cls(g.day)}">${cadSigned(g.day)}</div></div>
      <div class="stat"><div class="l">Closed trades</div><div class="v">${g.sells.length}</div><div class="l ${cls(g.realized)}">${g.sells.length ? "realized " + cadSigned(g.realized) : "none yet"}</div></div>
    </div>`;
  }

  function holdingsTable(hs, mine) {
    if (!hs.length) return `<div class="card muted">${mine ? "Nothing here yet. Use “+ Add to my portfolio” on any pick, or the button above to add any stock." : "No open test trades right now."}</div>`;
    return `<div class="tbl"><table class="hold"><thead><tr><th class="l">Stock</th><th>Bought</th><th>Now</th><th>Today</th><th>Gain / loss</th>${mine ? "" : "<th>Stop → Target</th>"}<th></th></tr></thead><tbody>${hs.map((r) => `<tr>
      <td class="l"><a class="sym" href="${yahoo(r.symbol)}" target="_blank" rel="noopener">${esc(r.symbol)}</a><div class="nm">${num(r.qty, 2)} sh · ${esc(fmtDate(r.buy_time))}</div></td>
      <td data-l="Bought">${cur(r)}${price(r.buy_price)}<div class="nm">${cad(r.cost_cad)}</div></td>
      <td data-l="Now">${cur(r)}${price(r.price)}<div class="nm">${esc(r.session === "regular" ? "" : r.session || "")}${isNum(r.ext_move_pct) && r.session !== "regular" ? " " + pct(r.ext_move_pct) : ""}</div></td>
      <td data-l="Today" class="${cls(r.day_change_pct)}">${pct(r.day_change_pct)}</td>
      <td data-l="Gain / loss" class="${cls(r.pnl_cad)}">${cadSigned(r.pnl_cad)}<div class="nm ${cls(r.pnl_pct)}">${pct(r.pnl_pct)}${isNum(r.excess_pct) ? " · " + pct(r.excess_pct) + " vs index" : ""}</div></td>
      ${mine ? "" : `<td data-l="Stop → Target">${isNum(r.progress_pct) ? `<div class="bar" title="${num(r.progress_pct, 0)}% of the way from stop to target"><i style="width:${Math.max(0, Math.min(100, r.progress_pct))}%"></i></div>` : ""}</td>`}
      <td>${mine ? `<button class="btn sm ghost" data-sell="${esc(r.symbol)}" data-cur="${esc(r.currency)}">Sell</button>` : ""}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function tradeLog(trades) {
    if (!trades.length) return "";
    return `<details class="card"><summary><b>Trade history</b> (${trades.length})</summary><div class="tbl flat"><table><thead><tr><th class="l">Date</th><th class="l">Action</th><th class="l">Stock</th><th>Price</th><th>Amount</th><th>Gain / loss</th><th class="l">Why</th></tr></thead><tbody>${trades.slice().reverse().slice(0, 200).map((t) => `<tr><td class="l">${esc(fmtDate(t.time))}</td><td class="l">${esc(t.action === "BUY" ? "Bought" : "Sold")}</td><td class="l">${esc(t.symbol)}</td><td>${price(t.price)} ${esc(t.currency)}</td><td>${cad(t.value_cad)}</td><td class="${cls(t.pnl_cad)}">${isNum(t.pnl_cad) ? cadSigned(t.pnl_cad) + " (" + pct(t.pnl_pct) + ")" : ""}</td><td class="l wrap">${esc(t.reason || "")}</td></tr>`).join("")}</tbody></table></div></details>`;
  }

  function minePage() {
    if (!PF) return `<div class="card muted">No portfolio yet.</div>`;
    const g = group("manual");
    let h = `<p class="intro">Stocks <b>you</b> chose to track, with pretend money at real prices (in C$). Nothing is bought here unless you add it.</p>`;
    h += tiles(g) + `<div class="toolbar"><button class="btn sm" id="addany">+ Add a stock</button><button class="btn sm ghost" id="tsetup">Button setup</button></div>`;
    h += holdingsTable(g.hs, true);
    const ords = PF.orders || [];
    if (ords.length) h += `<h2>Waiting to buy (limit orders)</h2><div class="tbl"><table><thead><tr><th class="l">Stock</th><th>Buy at or below</th><th>Amount</th><th class="l">Expires</th><th></th></tr></thead><tbody>${ords.map((o) => `<tr><td class="l">${esc(o.symbol)}</td><td>${price(o.limit)}</td><td>${cad(o.amount_cad)}</td><td class="l">${esc(fmtDate(o.expires))}</td><td><button class="btn sm ghost" data-cancel="${esc(o.symbol)}">Cancel</button></td></tr>`).join("")}</tbody></table></div>`;
    h += tradeLog(g.trades);
    return h;
  }

  function appPage() {
    if (!PF) return `<div class="card muted">No test portfolio yet.</div>`;
    const g = group("auto");
    let h = `<p class="intro">This is <b>not your money</b> and not your choices. To test itself honestly, the app pretends to buy C$5,000 of its own top picks after each full scan and sells them at the target, the stop or the time limit. If this portfolio does well over time, the picks are worth trusting.</p>`;
    h += tiles(g) + holdingsTable(g.hs, false) + tradeLog(g.trades);
    return h;
  }

  // ------------------------------------------------------------------ today
  const SECTION_TITLES = { alerts: "⚠ Alerts", portfolio: "Portfolios", gainers: "▲ Up today", losers: "▼ Down today", trades: "Trades", picks: "Picks", market: "Market" };

  function report(r, open) {
    const sec = r.sections || {};
    let h = `<details class="card report" ${open ? "open" : ""}><summary><b>${esc(fmtDate(r.time))}</b> ${esc((r.time || "").slice(11))} · ${esc(r.session)}</summary>`;
    for (const k of ["alerts", "portfolio", "gainers", "losers", "trades", "picks", "market"]) {
      const items = sec[k] || [];
      if (!items.length) continue;
      h += `<h3>${SECTION_TITLES[k]}</h3><ul>${items.map((t) => `<li class="${k === "gainers" ? "up" : k === "losers" ? "down" : ""}">${esc(t)}</li>`).join("")}</ul>`;
    }
    return h + `</details>`;
  }

  function todayPage() {
    const mine = group("manual"), app = group("auto"), m = DATA.market || {};
    const spy = (m.rows || []).find((r) => r.symbol === "SPY");
    let h = `<div class="stats">
      <div class="stat"><div class="l">My portfolio (gain/loss)</div><div class="v ${cls(mine.val - mine.cost)}">${cadSigned(mine.val - mine.cost)}</div><div class="l">today ${cadSigned(mine.day)}</div></div>
      <div class="stat"><div class="l">App's test portfolio (gain/loss)</div><div class="v ${cls(app.val - app.cost)}">${cadSigned(app.val - app.cost)}</div><div class="l">today ${cadSigned(app.day)}</div></div>
      <div class="stat"><div class="l">S&amp;P 500 today</div><div class="v ${cls(spy && spy.chg_1d)}">${spy ? pct(spy.chg_1d) : "–"}</div></div>
      <div class="stat"><div class="l">Market risk</div><div class="v">${num(m.risk_score, 0)}<small>/100</small></div><div class="l">${esc(m.risk_level || "")}</div></div></div>`;
    const reps = (REPORTS || []).slice().reverse();
    if (!reps.length) return h + `<div class="card muted">The first daily summary appears after the next check (weekdays: pre-market, midday, after the close and after-hours).</div>`;
    h += `<h2>Latest check</h2>` + report(reps[0], true);
    if (reps.length > 1) h += `<h2>Earlier checks</h2>` + reps.slice(1, 30).map((r) => report(r, false)).join("");
    return h;
  }

  // ------------------------------------------------------------------ market
  function marketPage() {
    const m = DATA.market || {}, b = m.breadth || {};
    let h = `<div class="stats">
      <div class="stat"><div class="l">Risk score</div><div class="v">${num(m.risk_score, 0)}<small>/100</small></div><div class="l">${esc(m.risk_level)}</div></div>
      <div class="stat"><div class="l">Market trend</div><div class="v">${esc(m.trend || "–")}</div><div class="l">${esc(m.volatility)} volatility</div></div>
      <div class="stat"><div class="l">VIX (fear index)</div><div class="v">${num(m.vix, 1)}</div></div>
      <div class="stat"><div class="l">Stocks in uptrend</div><div class="v">${pct((b.pct_above_50dma || 0) * 100, 0, false)}</div><div class="l">above 50-day average</div></div></div>`;
    if (m.banner) h += `<div class="card note">${esc(m.banner)}</div>`;
    if ((m.panic_etfs || []).length) h += `<div class="card note good">Market-wide panic is easing: historically a good time to buy broad ETFs (${m.panic_etfs.map((e) => esc(e.symbol)).join(", ")}).</div>`;
    if ((m.events || []).length) h += `<div class="card"><h3>Coming up</h3><ul>${m.events.map((e) => `<li>${esc(fmtDate(e.date))} — ${esc(e.event)}</li>`).join("")}</ul></div>`;
    const groups = { "US & Canada": ["SPY", "QQQ", "IWM", "^GSPTSE", "^VIX"], "Asia & Europe": ["^HSI", "000001.SS", "^N225", "^GDAXI", "^FTSE", "^STOXX50E"],
      "Currencies": ["DX-Y.NYB", "CAD=X", "CNY=X", "JPY=X"], "Commodities": ["CL=F", "GC=F", "HG=F", "NG=F"], "Rates & credit": ["DGS10", "DGS2", "T10Y2Y", "BAMLH0A0HYM2"] };
    const bySym = Object.fromEntries((m.rows || []).map((r) => [r.symbol, r]));
    h += `<div class="grid">` + Object.entries(groups).map(([g, syms]) => {
      const rows = syms.map((s) => bySym[s]).filter(Boolean);
      if (!rows.length) return "";
      const rates = g === "Rates & credit";
      return `<div class="card"><h3>${g}</h3><table class="mini">${rows.map((r) => `<tr><td class="l">${esc(r.name.replace(" (FRED)", ""))}</td><td>${num(r.last, 2)}</td><td class="${cls(r.chg_1d)}">${rates ? (r.chg_1d > 0 ? "+" : "") + num(r.chg_1d, 2) : pct(r.chg_1d)}</td></tr>`).join("")}</table></div>`;
    }).join("") + `</div>`;
    const sect = (m.sectors && m.sectors.sectors) || [];
    if (sect.length) h += `<h2>Sector ranking</h2><div class="tbl"><table><thead><tr><th class="l">Sector</th><th>1 month</th><th>3 months</th><th>6 months</th></tr></thead><tbody>${sect.filter((r) => r.market === "US").map((r) => `<tr><td class="l">${r.rank}. ${esc(r.sector)}${(m.sectors.favored || []).includes(r.sector) ? ' <span class="badge">favored now</span>' : ""}</td><td class="${cls(r.ret_1m)}">${pct(r.ret_1m)}</td><td class="${cls(r.ret_3m)}">${pct(r.ret_3m)}</td><td class="${cls(r.ret_6m)}">${pct(r.ret_6m)}</td></tr>`).join("")}</tbody></table></div>`;
    const src = DATA.sources || {};
    if (Object.keys(src).length) {
      const icon = { working: "✅ working", rejected: "⚠️ rejected / limit", missing: "❌ not set", unused: "➖ not used" };
      h += `<details class="card"><summary><b>Data sources &amp; API keys</b></summary><table class="mini">${Object.entries(src).map(([k, v]) => `<tr><td class="l">${esc(k)}</td><td class="l">${icon[v.state] || esc(v.state)}</td><td class="l wrap muted">${esc(v.used_for)}</td></tr>`).join("")}</table></details>`;
    }
    return h;
  }

  // ------------------------------------------------------------------ track record
  function statTable(title, obj) {
    const rows = Object.entries(obj || {});
    if (!rows.length) return "";
    return `<div class="card"><h3>${esc(title)}</h3><table class="mini"><tr><th class="l"></th><th>Picks</th><th>Hit target</th><th>Avg return</th></tr>${rows.map(([k, v]) => `<tr><td class="l">${esc(k.replace(/_/g, " "))}</td><td>${v.n}</td><td>${pct(v.hit_rate * 100, 0, false)}</td><td class="${cls(v.avg_return)}">${pct(v.avg_return)}</td></tr>`).join("")}</table></div>`;
  }

  function trackPage() {
    const s = (TRACK && TRACK.summary) || {}, o = s.overall || {}, on = s.open_now || {};
    let h = `<p class="intro">Every pick is followed until it reaches its target, its stop or its time limit, and compared with the market over the same days.</p><div class="stats">
      <div class="stat"><div class="l">Picks being followed</div><div class="v">${s.n_open ?? 0}</div><div class="l">${isNum(on.avg_return) ? "avg so far " + pct(on.avg_return) : ""}</div></div>
      <div class="stat"><div class="l">Finished picks</div><div class="v">${s.n_closed ?? 0}</div></div>
      <div class="stat"><div class="l">Reached target</div><div class="v">${isNum(o.hit_rate) ? pct(o.hit_rate * 100, 0, false) : "–"}</div></div>
      <div class="stat"><div class="l">Beat the market</div><div class="v ${cls(o.avg_excess)}">${isNum(o.avg_excess) ? pct(o.avg_excess) : "–"}</div><div class="l">average, finished picks</div></div></div>`;
    if (!s.n_closed) h += `<div class="card muted">No picks have finished yet. Short-term picks usually finish within 1-4 weeks.</div>`;
    h += `<div class="grid">${statTable("By strategy", s.by_strategy)}${statTable("By list", s.by_tab)}${statTable("By market mood", s.by_regime)}</div>`;
    const picks = (TRACK && TRACK.picks) || [];
    if (picks.length) h += `<h2>All picks</h2><div class="tbl"><table><thead><tr><th class="l">Picked</th><th class="l">Stock</th><th class="l">List</th><th>Entry</th><th>Now / exit</th><th>Return</th><th>vs market</th><th class="l">Status</th></tr></thead><tbody>${picks.slice(0, 300).map((p) => `<tr><td class="l">${esc(fmtDate(p.date))}</td><td class="l"><a href="${yahoo(p.symbol)}" target="_blank" rel="noopener">${esc(p.symbol)}</a></td><td class="l">${esc((PICK_TABS[p.tab] || [p.tab])[0])}</td><td>${price(p.entry)}</td><td>${price(p.last_price)}</td><td class="${cls(p.return_pct)}">${pct(p.return_pct)}</td><td class="${cls(p.excess_pct)}">${pct(p.excess_pct)}</td><td class="l">${p.status === "target" ? "✅ target" : p.status === "stop" ? "❌ stopped" : p.status === "expired" ? "⏱ time up" : "open"}</td></tr>`).join("")}</tbody></table></div>`;
    const bt = DATA.learning && DATA.learning.backtest;
    if (bt && bt.by_strategy) h += `<details class="card"><summary><b>Historical test</b> (${bt.n_trades} simulated trades, ${bt.years} years)</summary><p class="small muted">${esc(bt.note)}</p><table class="mini"><tr><th class="l">Strategy</th><th>Trades</th><th>Hit target</th><th>Avg return</th></tr>${Object.entries(bt.by_strategy).map(([k, v]) => `<tr><td class="l">${esc(k.replace(/_/g, " "))}</td><td>${v.n}</td><td>${pct(v.target_rate * 100, 0, false)}</td><td class="${cls(v.avg_return_pct)}">${pct(v.avg_return_pct)}</td></tr>`).join("")}</table></details>`;
    return h;
  }

  // ------------------------------------------------------------------ shell
  function render() {
    const fn = { today: todayPage, picks: picksPage, mine: minePage, app: appPage, market: marketPage, track: trackPage }[page];
    $("#main").innerHTML = fn();
    $$("#tabs button").forEach((b) => {
      b.setAttribute("aria-selected", b.dataset.p === page ? "true" : "false");
      if (b.dataset.p === page && b.scrollIntoView) b.scrollIntoView({ block: "nearest", inline: "center" });
    });
    $$("[data-pt]").forEach((b) => {
      b.onclick = () => { pickTab = b.dataset.pt; save(); render(); };
      if (b.dataset.pt === pickTab && page === "picks" && b.scrollIntoView) b.scrollIntoView({ block: "nearest", inline: "center" });
    });
    $$("[data-buy]").forEach((b) => (b.onclick = () => tradeDialog("buy", ROWS[b.dataset.buy])));
    $$("[data-more]").forEach((b) => (b.onclick = () => {
      const d = $("#more-" + b.dataset.more.replace(":", "-"));
      d.hidden = !d.hidden;
      b.textContent = d.hidden ? "Details" : "Hide";
    }));
    $$("[data-sell]").forEach((b) => (b.onclick = () => tradeDialog("sell", { symbol: b.dataset.sell, currency: b.dataset.cur })));
    $$("[data-cancel]").forEach((b) => (b.onclick = () => {
      const m = modal(`<h3>Cancel the order for ${esc(b.dataset.cancel)}?</h3><div class="mbtns"><button class="btn" id="c_go">Cancel order</button><button class="btn ghost" data-close>Keep it</button></div><p id="c_msg" class="small"></p>`);
      $("#c_go", m).onclick = () => dispatchTrade({ action: "cancel", symbol: b.dataset.cancel }, $("#c_msg", m));
    }));
    const a = $("#addany"); if (a) a.onclick = () => tradeDialog("buy", {});
    const t = $("#tsetup"); if (t) t.onclick = () => setupDialog();
  }
  function save() { try { localStorage.setItem("page", page); localStorage.setItem("pickTab", pickTab); } catch (e) { /* ignore */ } }

  function header() {
    const m = DATA.market || {};
    $("#meta").innerHTML = `Picks from the scan on <b>${esc(fmtDate(DATA.generated_et))}</b>` +
      (DATA.market_refreshed_et ? ` · prices checked ${esc(fmtDate(DATA.market_refreshed_et))} ${esc(DATA.market_refreshed_et.slice(11))}` : "");
    const rc = m.risk_level === "high" ? "bad" : m.risk_level === "elevated" ? "warn" : "good";
    $("#pills").innerHTML = `<span class="pill ${rc}" title="${esc(m.banner || "")}">Market risk: ${esc(m.risk_level || "–")}</span>`;
    if (m.risk_level === "high") { $("#banner").hidden = false; $("#banner").textContent = "⚠ " + (m.banner || "Market risk is high."); }
    $("#disclaimer").textContent = DATA.disclaimer;
    $("#tabs").innerHTML = PAGES.map(([k, l]) => `<button role="tab" data-p="${k}">${l}</button>`).join("");
    $$("#tabs button").forEach((b) => (b.onclick = () => { page = b.dataset.p; save(); render(); window.scrollTo(0, 0); }));
  }

  async function load() {
    try {
      const bust = "?t=" + Date.now();
      const res = await Promise.all(["latest", "track_record", "portfolio", "daily_reports"].map((f) => fetch(`data/${f}.json` + bust)));
      if (!res[0].ok) throw new Error("latest.json " + res[0].status);
      DATA = await res[0].json();
      [TRACK, PF, REPORTS] = await Promise.all(res.slice(1).map((r) => (r.ok ? r.json() : null)));
    } catch (e) {
      $("#main").innerHTML = `<div class="card">No results yet. They appear after the first scan runs.<br><span class="muted small">${esc(e.message)}</span></div>`;
      $("#meta").textContent = "";
      return;
    }
    try {
      const p = localStorage.getItem("page"), t = localStorage.getItem("pickTab");
      if (p && PAGES.some(([k]) => k === p)) page = p;
      if (t && PICK_TABS[t]) pickTab = t;
    } catch (e) { /* ignore */ }
    header();
    render();
  }
  load();
})();
