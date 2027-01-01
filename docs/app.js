/* Stock Scanner dashboard: a static page that reads the JSON files the scheduled runs publish. */
(function () {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const isNum = (v) => v !== null && v !== undefined && v !== "" && !isNaN(v);
  const num = (v, d = 2) => (isNum(v) ? Number(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }) : "–");
  const pct = (v, d = 1, sign = true) => { if (!isNum(v)) return "–"; const t = Number(v).toFixed(d).replace(/^-(0(\.0+)?)$/, "$1"); return (sign && Number(t) > 0 ? "+" : "") + t + "%"; };      // no "-0.0%" or "+0.0%"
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
    leaders: ["🚀 Leaders", "Built for return: the smoothest, strongest uptrends among the 300 most traded stocks. No fixed target: they are held as long as the uptrend lasts, so a few big winners pay for many small losers."],
    steady: ["⭐ Steady", "Built for a high share of winners: calm, large companies in a long uptrend, bought after a small 3-8% dip. Small goal, wide stop, patience."],
    short: ["Short term", "Ideas for up to about a month: breakouts, post-earnings moves and bounces in healthy uptrends."],
    medium: ["Medium term", "Ideas for 1-6 months: momentum leaders and companies with rising estimates or insider buying."],
    long: ["Long term", "Ideas for 6+ months: quality companies at fair prices and steady defensive names."],
    etf: ["ETFs", "Stock ETFs ranked by their 12-month momentum (only funds above their 200-day average), then checked on what they hold: markets, sectors, fees, size and how healthy the stocks inside are. Similar funds are not picked twice; leveraged, inverse and income funds are left out (income funds have their own list)."],
    income: ["Income ETFs", "Covered-call, dividend, bond, utility and low-volatility funds: steadier and paying more income, but they usually lag in rising markets."],
    speculative: ["Speculative", "Penny stocks (under $5) that passed extra safety checks. High risk: small amounts only."],
    dip: ["Dip & Reversal", "Good stocks that fell hard, mostly because of the market rather than the company. Only act at the 'Buy signal' stage."],
    turnaround: ["Turnaround", "Stocks that crashed 40%+, stopped falling and just climbed back above their 200-day average on rising volume. A few big comebacks pay for many losses: small positions only."],
  };
  // lists that passed the weekly 10-year test come first; the others stay visible as experiments
  const PROVEN = ["leaders", "steady"];
  const DONE = ["target", "stop", "expired", "sold"];          // finished picks; "sold" = the uptrend ended (Leaders), with a gain or a loss
  const rides = (r) => !!r && r.exit_rule === "trend";          // plan: no target, hold as long as the uptrend lasts
  const tested = (k) => ((L10 && L10.lists) || (DATA && DATA.list_test) || {})[k] || null;
  const isProven = (r) => PROVEN.includes(r.tab);
  const groupHas = (list, r) => list === "all" || list === r.tab || (list === "proven" && isProven(r)) || (list === "experimental" && !isProven(r) && r.tab !== "etf");
  function testText(k) {
    const t = tested(k);
    if (!t || !isNum(t.win_rate)) return "";
    const w = Math.round(t.win_rate * 100), pl = t.plan;
    const ha = t.hold_all, ride = pl && pl.trend;
    return `<b>10-year test:</b> ${num(t.picks, 0)} picks, <b>${w}% winners</b> (average ${pct(t.avg_win_pct, 0)} when right, ${pct(t.avg_loss_pct, 0)} when wrong), <b>${pct(t.avg_pct)} per pick</b>${ride ? "" : `, ${pct(t.vs_market_pct)} vs the market`}.`
      + (ride && ha ? ` Holding all of them made <b>${pct(ha.per_year_pct, 0)} a year</b> (S&amp;P 500 ${pct(ha.sp500_pct, 0)}), with a worst drop of ${pct(ha.worst_drop_pct, 0)}.` : "")
      + (ride ? ` Plan: no target; sell when a week closes below the ${pl.trend}-day average.` : pl ? ` Plan: sell at ${pct(pl.goal * 100, 0)}, stop at -${num(pl.stop * 100, 0)}%, up to ${Math.round(pl.days / 21)} months.` : "")
      + (t.random ? ` Randomly chosen large stocks with the same plan: ${Math.round(t.random.win_rate * 100)}% winners, ${pct(t.random.avg_pct)} per pick${ride && isNum(t.random.per_year_pct) ? `, ${pct(t.random.per_year_pct, 0)} a year` : ""}.` : "")
      + (t.status === "mixed" ? " <b>Mixed result: it made money, but a simple S&amp;P 500 fund did better over the same days.</b>" : "")
      + (t.status === "lagging" ? " <b>This list has lagged the market, so it is an experiment: watch it, don't rely on it.</b>" : "");
  }
  // 5 sections; each has one or more pages shown as a sub-menu
  const GROUPS = [
    ["today", "Today", [["today", "Today"]]],
    ["dash", "Dashboard", [["dash", "Dashboard"]]],
    ["picks", "Picks", [["picks", "Running picks"], ["done", "Finished picks"]]],
    ["portfolio", "Portfolio", [["mine", "My portfolio"], ["app", "App's test portfolio"]]],
    ["market", "Market", [["market", "Overview"], ["decade", "10 years"], ["themes", "Themes"], ["history", "History"]]],
    ["more", "More", [["track", "Track record"], ["analyze", "Analyze a stock"], ["admin", "⚙ Admin"]]],
  ];
  const PAGES = GROUPS.flatMap(([, , subs]) => subs);
  const groupOf = (p) => (GROUPS.find(([, , subs]) => subs.some(([k]) => k === p)) || GROUPS[0])[0];
  const LAST = {};   // last page used in each section
  let DATA = null, TRACK = null, PF = null, REPORTS = null, WATCH = null, EVH = null, HEALTH = null, MHIST = null, THEMES = null, REASONS = null, UPDATES = null, L10 = null;
  let HF = { type: "", q: "", pat: "" };
  let page = "today";
  function go(p) {
    page = p; LAST[groupOf(p)] = p; save(); render(); window.scrollTo(0, 0);
  }
  // long explanations sit behind a small "how this works" link
  const info = (body, label = "How this works") => `<details class="info"><summary>ⓘ ${label}</summary><div>${body}</div></details>`;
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
    const m = modal(`<h3>Connect the page to your GitHub</h3>
      <p class="small">The Add / Sell buttons, "Analyze a stock" and the Admin panel work by starting jobs in your GitHub repository
      <b>${esc(REPO)}</b>. For that the page needs a GitHub token limited to this one repository. It is saved only in this browser
      (do this once on each device). Your API keys are never shown or sent by this page.</p>
      <ol class="small"><li>On github.com: your photo (top right) → <b>Settings</b> → <b>Developer settings</b> (bottom left).</li>
      <li><b>Personal access tokens</b> → <b>Fine-grained tokens</b> → <b>Generate new token</b>.</li>
      <li>Name: <i>stock scanner buttons</i>. Expiration: 1 year.</li>
      <li>Repository access: <b>Only select repositories</b> → <b>${esc(REPO.split("/")[1])}</b>.</li>
      <li>Permissions → Repository permissions → <b>Actions: Read and write</b> and <b>Contents: Read and write</b>. Nothing else.
        <span class="muted">(Contents is only needed for the Admin schedule settings.)</span></li>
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
      <div class="two"><label>Target<input id="f_tg" type="number" step="any" value="${r.target ?? ""}" placeholder="${rides(r) ? "none: let it run" : ""}"></label>
      <label>${rides(r) ? "200-day average" : "Stop-loss"}<input id="f_st" type="number" step="any" value="${r.stop ?? ""}"></label></div>
      <label class="chk"><input id="f_ae" type="checkbox"> ${rides(r) ? "Sell automatically when its uptrend ends (a week closes below the 200-day average)" : "Sell automatically at the target or stop"}</label>` : ""}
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

  async function gh(path, opts = {}) {
    const headers = { Accept: "application/vnd.github+json", ...(opts.body ? { "Content-Type": "application/json" } : {}) };
    if (getToken()) headers.Authorization = "Bearer " + getToken();
    const r = await fetch(`https://api.github.com/repos/${REPO}${path}`, { ...opts, headers });
    if (!r.ok && r.status !== 204) throw new Error("GitHub said " + r.status + (r.status === 403 || r.status === 404 ? " (check the token's permissions)" : ""));
    return r.status === 204 ? null : r.json();
  }
  const runWorkflow = (file, inputs = {}) => gh(`/actions/workflows/${file}/dispatches`, { method: "POST", body: JSON.stringify({ ref: "main", inputs }) });

  // ------------------------------------------------------------------ analyze a stock
  let AN = { list: null, cur: null, data: null, waiting: null, msg: "" };

  async function loadAnalysisIndex() {
    try { const r = await fetch("data/analysis/index.json?t=" + Date.now()); AN.list = r.ok ? await r.json() : []; } catch (e) { AN.list = []; }
  }
  async function openAnalysis(sym) {
    AN.cur = sym; AN.data = null; render();
    try { const r = await fetch(`data/analysis/${encodeURIComponent(sym)}.json?t=` + Date.now()); AN.data = r.ok ? await r.json() : { ok: false, error: "Not found." }; }
    catch (e) { AN.data = { ok: false, error: e.message }; }
    if (page === "analyze") render();
  }
  async function startAnalysis(raw) {
    const sym = raw.trim().toUpperCase();
    if (!/^[A-Z0-9.\-^=]{1,15}$/.test(sym)) { AN.msg = "Please type a valid ticker, e.g. IONQ, SHOP.TO or QQQ."; render(); return; }
    if (!getToken()) { setupDialog(() => startAnalysis(raw)); return; }
    try { await runWorkflow("analyze.yml", { symbol: sym }); } catch (e) { AN.msg = "✗ " + e.message; render(); return; }
    const started = new Date();
    AN.waiting = sym; AN.msg = ""; render();
    for (let i = 0; i < 30 && AN.waiting === sym; i++) {          // poll ~7 minutes
      await new Promise((ok) => setTimeout(ok, 15000));
      await loadAnalysisIndex();
      const hit = (AN.list || []).find((x) => (x.symbol === sym || x.symbol.startsWith(sym + ".") || x.symbol === sym.replace(".", "-")) &&
        new Date(x.generated_et.replace(" ET", "").replace(" ", "T") + "-05:00") >= new Date(started.getTime() - 120000));
      if (hit) { AN.waiting = null; openAnalysis(hit.symbol); return; }
      if (page === "analyze") render();
    }
    if (AN.waiting === sym) { AN.waiting = null; AN.msg = "Still working or it failed. Check ⚙ Admin → Recent runs, then reload this page."; render(); }
  }

  function sparkSvg(ch) {
    const v = (ch && ch.close) || [];
    if (v.length < 2) return "";
    const w = 600, ht = 110, mn = Math.min(...v), mx = Math.max(...v), rg = mx - mn || 1;
    const pts = v.map((y, i) => `${((i / (v.length - 1)) * w).toFixed(1)},${(ht - 6 - ((y - mn) / rg) * (ht - 12)).toFixed(1)}`).join(" ");
    const col = v[v.length - 1] >= v[0] ? "var(--good)" : "var(--bad)";
    return `<svg viewBox="0 0 ${w} ${ht}" width="100%" height="${ht}" preserveAspectRatio="none" role="img" aria-label="price over the last 6 months"><polyline fill="none" stroke="${col}" stroke-width="2" points="${pts}"/></svg>
      <div class="legend">${esc(fmtDate(ch.dates[0]))} → ${esc(fmtDate(ch.dates[ch.dates.length - 1]))} · low ${price(mn)} · high ${price(mx)}</div>`;
  }

  function analysisView(a) {
    if (!a) return `<div class="card muted">Loading…</div>`;
    if (!a.ok) return `<div class="card">${esc(a.error || "No result.")}</div>`;
    const c = a.currency === "CAD" ? "C$" : "US$";
    const vc = a.verdict === "Buy candidate" ? "good" : a.verdict === "Watch" ? "warn" : "bad";
    const HZ = { short: "Short term (up to ~1 month)", medium: "Medium term (1-6 months)", long: "Long term (6+ months)" };
    let h = `<div class="card"><div class="ph"><div><a class="sym" href="${yahoo(a.symbol)}" target="_blank" rel="noopener">${esc(a.symbol)}</a> <span class="badge ${vc}">${esc(a.verdict)}</span>
      <div class="nm">${esc(a.name || "")}${a.sector ? " · " + esc(a.sector) : ""}${a.is_etf ? " · ETF" : ""}</div></div>
      <div class="when">Price<br><b>${c}${price(a.price)}</b><br><span class="muted">${esc(a.generated_et)}</span></div></div>
      <p>${esc(a.verdict_text)} ${a.best_reason ? esc(a.best_reason) : ""}</p>${sparkSvg(a.chart)}
      ${(a.warnings || []).length ? `<ul class="warns">${a.warnings.map((w) => `<li>⚠ ${esc(w)}</li>`).join("")}</ul>` : ""}
      <div class="acts"><button class="btn sm" id="an-add">+ Add to my portfolio</button></div></div>`;
    if (a.etf) h += `<div class="card"><h3>What this fund holds</h3>${etfSummary(a.etf)}${etfDetails(a.etf)}</div>`;
    h += `<h2>Plan by time horizon</h2><div class="tbl"><table><thead><tr><th class="l">Horizon</th><th class="l">Best fitting strategy</th><th class="l">Fit</th><th>Entry</th><th>Target</th><th>Stop</th><th>Confidence</th></tr></thead><tbody>${(a.plans || []).map((p) => `<tr>
      <td class="l">${esc(HZ[p.horizon])}</td><td class="l">${esc(p.strategy_label)}</td>
      <td class="l"><span class="badge ${p.fit === "good" ? "good" : p.fit === "ok" ? "warn" : ""}">${p.fit === "good" ? "good setup" : p.fit === "ok" ? "possible" : "weak"}</span></td>
      <td>${c}${price(p.entry)}</td><td class="up">${c}${price(p.target)} <span class="nm">${pct(p.upside_pct, 0)}</span></td><td class="down">${c}${price(p.stop)} <span class="nm">${pct(p.downside_pct, 0)}</span></td><td>${p.confidence}%</td></tr>`).join("")}</tbody></table></div>`;
    const bm = a.big_moves;
    if (bm && (bm.rows || []).length) h += `<h2>Biggest moves in the past year, and why</h2><p class="intro">${esc(bm.summary || "")} A normal day for this stock moves about ${num(bm.typical_daily_move_pct, 1)}%.</p>
      <div class="tbl"><table><thead><tr><th class="l">Date</th><th>Move</th><th>Market that day</th><th class="l">Cause</th><th>Next week</th><th>Next month</th></tr></thead><tbody>${bm.rows.map((x) => `<tr><td class="l" data-sort="${esc(x.date)}">${esc(fmtDate(x.date))}</td><td class="${cls(x.move_pct)}"><b>${pct(x.move_pct)}</b></td><td class="${cls(x.market_pct)}">${pct(x.market_pct)}</td>
        <td class="l wrap">${esc(x.causes.join(", "))}${(x.headlines || []).map((n) => `<div class="nm">${n.url ? `<a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.title)}</a>` : esc(n.title)}</div>`).join("")}</td>
        <td class="${cls(x.next5_pct)}">${pct(x.next5_pct)}</td><td class="${cls(x.next20_pct)}">${pct(x.next20_pct)}</td></tr>`).join("")}</tbody></table></div>`;
    const atg = themeTag(a.symbol);
    if (atg) h += `<div class="card small">Themes: ${atg}${themesOf(a.symbol).map((t) => `<p class="muted">${esc(t.note)}</p>`).join("")}</div>`;
    const ahb = historyBlock(a.symbol, (a.history && a.history.rule_notes) || []);
    if (ahb) h += `<h2>What history says</h2>${ahb}`;
    h += `<div class="grid"><div class="card"><h3>What we found</h3><dl class="find">${(a.findings || []).map((f) => `<dt>${esc(f.title)}</dt><dd>${esc(f.text)}</dd>`).join("")}</dl></div>
      <div class="card"><h3>Scores</h3><div class="bars">${Object.entries(a.factor_scores || {}).map(([k, v]) => `<div><span>${esc(k.replace("_", " "))} ${v}</span><div class="bar"><i style="width:${v}%"></i></div></div>`).join("")}</div>
      ${a.dip ? `<h3>Dip check</h3><p class="small">Fell ${pct(a.dip.drop_pct)}; about ${a.dip.external_share}% explained by the market/sector/global moves. ${esc(a.dip.cause_label)}. Stage: <b>${esc(a.dip.stage)}</b>.</p>` : ""}
      ${(a.headlines || []).length ? `<h3>Recent news</h3><ul class="small">${a.headlines.map((n) => `<li>${n.url ? `<a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.title)}</a>` : esc(n.title)}</li>`).join("")}</ul>` : ""}</div></div>
`;
    return h;
  }

  function analyzePage() {
    if (AN.list === null) { loadAnalysisIndex().then(() => { if (page === "analyze") render(); }); }
    let h = `<p class="intro">Any US or Canadian stock or ETF: trend, valuation, business quality, news, insiders, risks and a plan with entry, target and stop. Takes 2-4 minutes. (You can also use the search box at the top of every page.)</p>
      <div class="filters"><label>Ticker<input id="an-sym" type="search" placeholder="e.g. IONQ, SHOP.TO, QQQ" autocapitalize="characters"></label>
      <button class="btn" id="an-go" ${AN.waiting ? "disabled" : ""}>${AN.waiting ? "Analyzing " + esc(AN.waiting) + "…" : "Analyze"}</button></div>`;
    if (AN.waiting) h += `<p class="small">⏳ Working on <b>${esc(AN.waiting)}</b>. You can stay on this tab; the result opens by itself (usually 2-4 minutes).</p>`;
    if (AN.msg) h += `<p class="small down">${esc(AN.msg)}</p>`;
    const list = AN.list || [];
    if (list.length) h += `<div class="chips" style="margin:10px 0">${list.slice(0, 20).map((x) => `<button class="chip" data-an="${esc(x.symbol)}" aria-pressed="${x.symbol === AN.cur}">${esc(x.symbol)} <span>${esc(x.verdict || "")}</span></button>`).join("")}</div>`;
    if (AN.cur) h += analysisView(AN.data);
    else if (!list.length) h += `<div class="card muted">No analyses yet. Try one above.</div>`;
    return h;
  }

  // ------------------------------------------------------------------ admin
  let ADM = { settings: null, sha: null, runs: null, msg: "", loading: false };
  const DAY_NAMES = [["mon", "Mon"], ["tue", "Tue"], ["wed", "Wed"], ["thu", "Thu"], ["fri", "Fri"]];
  const WATCH_NAMES = [["pre_market", "Pre-market (~8 AM ET)"], ["midday", "Midday (~12-1 PM)"], ["after_close", "After the close (~4:15-5:15 PM)"], ["after_hours", "After-hours (~6:30-7:30 PM)"]];

  async function adminLoad() {
    ADM.loading = true;
    try {
      if (getToken()) {
        const f = await gh("/contents/config/settings.json?ref=main");
        ADM.sha = f.sha;
        ADM.settings = JSON.parse(decodeURIComponent(escape(atob(f.content.replace(/\n/g, "")))));
      } else {
        const r = await fetch("data/settings.json?t=" + Date.now());
        ADM.settings = r.ok ? await r.json() : null;
      }
    } catch (e) { ADM.msg = "Could not read settings: " + e.message; }
    try { ADM.runs = (await gh("/actions/runs?per_page=15")).workflow_runs; } catch (e) { ADM.runs = []; }
    ADM.loading = false;
    if (page === "admin") render();
  }

  async function adminSave() {
    const st = {
      paused: $("#ad-pause").checked,
      scan_days: DAY_NAMES.map(([k]) => k).filter((k) => $("#ad-d-" + k).checked),
      scan_session: ($('input[name="ad-sess"]:checked') || {}).value || "after_close",
      watch_sessions: WATCH_NAMES.map(([k]) => k).filter((k) => $("#ad-w-" + k).checked),
      live_quotes: $("#ad-live") ? $("#ad-live").checked : true,
    };
    if (!getToken()) { setupDialog(); return; }
    ADM.msg = "Saving…"; render();
    try {
      const body = { message: "Update schedule settings from the dashboard", content: btoa(unescape(encodeURIComponent(JSON.stringify(st, null, 2) + "\n"))), sha: ADM.sha, branch: "main" };
      const r = await gh("/contents/config/settings.json", { method: "PUT", body: JSON.stringify(body) });
      ADM.sha = r.content.sha; ADM.settings = st; ADM.msg = "✓ Saved. The new schedule applies from the next scheduled time.";
    } catch (e) { ADM.msg = "✗ " + e.message + ". The token needs Contents: Read and write (see Connect)."; }
    render();
  }

  async function adminRun(file, inputs, label) {
    if (!getToken()) { setupDialog(); return; }
    ADM.msg = "Starting " + label + "…"; render();
    try { await runWorkflow(file, inputs); ADM.msg = "✓ " + label + " started. It appears under Recent runs in a few seconds."; setTimeout(adminLoad, 6000); }
    catch (e) { ADM.msg = "✗ " + e.message; }
    render();
  }

  function healthHtml() {
    if (!HEALTH || !HEALTH.checks) return `<div class="card muted">The system health check appears after the next scan or price check.</div>`;
    const ic = { ok: "✅", warn: "⚠️", fail: "❌" };
    const c = HEALTH.counts || {};
    const rows = HEALTH.checks.slice().sort((a, b) => ({ fail: 0, warn: 1, ok: 2 }[a.status] - { fail: 0, warn: 1, ok: 2 }[b.status]));
    return `<h2>System health</h2><p class="intro">After every scan and price check the app tests each feature against what it should produce. Checked ${esc(HEALTH.checked)}: <b>${c.ok || 0} ✅ working</b>, <b>${c.warn || 0} ⚠️ worth a look</b>, <b>${c.fail || 0} ❌ not working</b>.</p>
      <div class="tbl"><table><thead><tr><th class="l">Area</th><th class="l">Check</th><th class="l">Status</th><th class="l">Detail</th></tr></thead><tbody>${rows.map((x) => `<tr><td class="l">${esc(x.area)}</td><td class="l">${esc(x.check)}</td><td class="l">${ic[x.status]}</td><td class="l wrap">${esc(x.detail)}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function adminPage() {
    if (!ADM.settings && !ADM.loading) adminLoad();
    const st = ADM.settings || { paused: false, scan_days: ["mon", "thu"], scan_session: "after_close", watch_sessions: WATCH_NAMES.map(([k]) => k) };
    const icon = (r) => (r.status !== "completed" ? "⏳" : r.conclusion === "success" ? "✅" : r.conclusion === "skipped" ? "➖" : "❌");
    let h = `<p class="intro">Control the scanner from here. Changes are saved to your GitHub repository. API keys are not managed here: they stay private in GitHub → Settings → Secrets and variables → Actions.</p>
      <div class="card"><h3>Connection</h3><p class="small">${getToken() ? "✅ This browser is connected to <b>" + esc(REPO) + "</b>." : "❌ Not connected on this device."}
      <button class="btn sm ghost" id="ad-conn">${getToken() ? "Change token" : "Connect"}</button></p></div>
      ${ADM.msg ? `<div class="card note">${esc(ADM.msg)}</div>` : ""}
      <div class="grid"><div class="card"><h3>Run now</h3>
        <div class="runbtns"><button class="btn" data-run="scan">▶ Full market scan</button><span class="small muted">All ~15,000 stocks and ETFs. About 20-60 minutes.</span>
        <button class="btn ghost" data-run="watch">▶ Price check now</button><span class="small muted">Updates prices, picks, portfolios and the Today summary. About 3 minutes.</span>
        <button class="btn ghost" data-run="learn">▶ 10-year learning now</button><span class="small muted">Runs by itself every Saturday. Replays every list on 10 years of prices. About 30 minutes.</span>
        <button class="btn ghost" data-run="backtest">▶ Full scan + re-run history test</button><span class="small muted">Rebuilds the 6-year test that the learning starts from.</span>
        <button class="btn ghost" data-run="publish">▶ Republish the page</button><span class="small muted">Only if the page looks out of date.</span></div></div>
      <div class="card"><h3>Schedule</h3>
        <label class="chk big"><input type="checkbox" id="ad-pause" ${st.paused ? "checked" : ""}> <b>Pause all automatic runs</b></label>
        <p class="small"><b>Full market scan on:</b></p><div class="daygrid">${DAY_NAMES.map(([k, l]) => `<label class="chk"><input type="checkbox" id="ad-d-${k}" ${st.scan_days.includes(k) ? "checked" : ""}> ${l}</label>`).join("")}</div>
        <p class="small"><b>Scan time:</b></p><div class="radios"><label class="chk"><input type="radio" name="ad-sess" value="pre_market" ${st.scan_session === "pre_market" ? "checked" : ""}> Before the open (~7:45-8:45 AM ET)</label>
        <label class="chk"><input type="radio" name="ad-sess" value="after_close" ${st.scan_session !== "pre_market" ? "checked" : ""}> After the close (~5:15 PM ET)</label></div>
        <p class="small"><b>Daily price checks (Mon-Fri):</b></p>${WATCH_NAMES.map(([k, l]) => `<label class="chk"><input type="checkbox" id="ad-w-${k}" ${st.watch_sessions.includes(k) ? "checked" : ""}> ${l}</label>`).join("")}
        <p class="small"><b>Near-live prices:</b></p><label class="chk"><input type="checkbox" id="ad-live" ${st.live_quotes !== false ? "checked" : ""}> Refresh prices every ~15 minutes on weekdays, 7 AM - 8 PM ET</label>
        <div class="mbtns"><button class="btn" id="ad-save">Save schedule</button></div>
        <p class="small muted">GitHub can start scheduled runs up to ~30-60 minutes late when it is busy.</p></div></div>
      ${healthHtml()}
      <h2>Recent runs</h2>`;
    const runs = ADM.runs;
    if (runs === null) h += `<div class="card muted">Loading…</div>`;
    else h += `<div class="tbl"><table><thead><tr><th class="l">Job</th><th class="l">Started</th><th class="l">How</th><th class="l">Result</th><th></th></tr></thead><tbody>${runs.filter((r) => r.name !== "Tests").map((r) => `<tr><td class="l">${esc(r.name)}</td><td class="l">${esc(new Date(r.created_at).toLocaleString())}</td><td class="l">${r.event === "schedule" ? "scheduled" : r.event === "workflow_dispatch" ? "manual" : esc(r.event)}</td><td class="l">${icon(r)} ${esc(r.status === "completed" ? r.conclusion : r.status)}</td><td><a href="${esc(r.html_url)}" target="_blank" rel="noopener">log</a></td></tr>`).join("")}</tbody></table></div>
      <button class="btn sm ghost" id="ad-refresh">Refresh</button>`;
    return h;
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
        <div><span>Target</span><b class="up">${rides(r) ? "let it run" : c + price(r.target)}</b><i class="up">${rides(r) ? "" : pct(r.upside_pct, 0)}</i></div>
        <div><span>${rides(r) ? "Trend line" : "Stop"}</span><b class="down">${c}${price(r.stop)}</b><i class="down">${pct(r.downside_pct ?? ((r.stop / r.entry - 1) * 100), 0)}</i></div>
      </div>
      <div class="meta"><span title="Estimated chance of reaching the target before the stop">Confidence <b>${r.confidence}%</b></span>
        <span>Hold <b>${esc(r.hold || "")}</b></span>${r.sector && r.sector !== "Unknown" && r.sector !== "ETF" ? `<span>${esc(r.sector)}</span>` : ""}</div>
      ${r.etf ? etfSummary(r.etf) : ""}
      ${warns.length ? `<div class="warn-t">⚠ ${esc(warns[0])}${warns.length > 1 ? ` <span class="muted">+${warns.length - 1} more</span>` : ""}</div>` : ""}
      <div class="acts"><button class="btn sm" data-buy="${key}">+ Add to my portfolio</button><button class="btn sm ghost" data-more="${key}">Details</button></div>
      <div class="more" id="more-${key.replace(":", "-")}" hidden>${details(r, dip)}</div>
    </article>`;
  }

  function etfSummary(x) {
    const mk = (x.markets || []).slice(0, 3).map((m) => esc(m.name) + (m.weight < 100 ? " " + m.weight + "%" : "")).join(" · ");
    const top = (x.top_holdings || []).slice(0, 4).map((h) => `<span class="hchip">${esc(h.symbol)} <i>${num(h.weight, 1)}%</i></span>`).join("");
    const lt = x.lookthrough;
    return `<div class="etfbox"><div><span>Gives you</span><b>${mk || "–"}</b>${(x.sectors || []).length ? ` <span class="muted small">· mostly ${esc(x.sectors[0].name)} ${num(x.sectors[0].weight, 0)}%</span>` : ""}</div>
      ${top ? `<div class="hchips">${top}</div>` : `<div class="muted small">Holdings list not available for this fund.</div>`}
      <div class="small muted">${isNum(x.expense_ratio) ? "Fee " + num(x.expense_ratio * 100, 2) + "%/yr" : ""}${isNum(x.net_assets) ? " · size " + bigMoney(x.net_assets) : ""}${lt ? ` · <b class="${lt.uptrend_pct >= 60 ? "up" : lt.uptrend_pct < 40 ? "down" : ""}">${lt.uptrend_pct}%</b> of holdings in uptrend` : ""}</div></div>`;
  }
  function bigMoney(v) { return v >= 1e9 ? "$" + num(v / 1e9, 1) + "B" : v >= 1e6 ? "$" + num(v / 1e6, 0) + "M" : "$" + num(v, 0); }

  function etfDetails(x) {
    let h = "";
    if ((x.top_holdings || []).length) h += `<p class="small"><b>Top holdings</b>${isNum(x.top10_weight) ? ` <span class="muted">(top 10 = ${num(x.top10_weight, 0)}% of the fund)</span>` : ""}</p>
      <table class="mini">${x.top_holdings.map((h) => `<tr><td class="l">${esc(h.symbol)}</td><td class="l wrap muted">${esc(h.name)}</td><td>${num(h.weight, 1)}%</td></tr>`).join("")}</table>`;
    if ((x.sectors || []).length) h += `<p class="small"><b>Sectors</b></p><div class="bars">${x.sectors.map((s) => `<div><span>${esc(s.name)} ${num(s.weight, 0)}%</span><div class="bar"><i style="width:${s.weight}%"></i></div></div>`).join("")}</div>`;
    const ac = x.asset_classes || {};
    if (Object.keys(ac).length) h += `<p class="small"><b>Asset mix:</b> ${Object.entries(ac).map(([k, v]) => esc(k) + " " + num(v, 0) + "%").join(" · ")}</p>`;
    const lt = x.lookthrough;
    if (lt) h += `<p class="small"><b>Health of what's inside</b> (${lt.coverage_pct}% of the fund checked by the scanner): ${lt.uptrend_pct}% in uptrends, ${pct(lt.rs_3m_pct)} vs market over 3 months.</p>`;
    if (x.family) h += `<p class="small muted">${esc(x.family)}${x.category ? " · " + esc(x.category) : ""}</p>`;
    return h;
  }

  function updateBox(u) {
    if (!u) return "";
    return `<div class="advice ${u.level === "warn" ? "bad" : u.level === "watch" ? "warn" : u.level === "good" ? "good" : ""}"><b>Latest update</b> <span class="muted small">${esc(fmtDate(u.time || UPDATES.as_of))} ${esc(String(u.time || "").slice(11))}</span><br>${esc(u.text)}
      ${(u.news || []).length ? `<ul class="small">${u.news.map((n) => `<li>${n.url ? `<a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.title)}</a>` : esc(n.title)} <span class="muted">${esc(fmtDate(n.date))}</span></li>`).join("")}</ul>` : ""}</div>`;
  }
  function details(r, dip) {
    const kv = (k, v) => (v === null || v === undefined || v === "" || v === "–" ? "" : `<div><span>${k}</span>${v}</div>`);
    let h = updateBox(r.update) + `<p class="reason">${esc(r.reason || "")}</p>`;
    if (r.etf) h += etfDetails(r.etf);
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

  // Picks: one table of every pick still running (all scans) + this scan's dip watch-list,
  // with sorting and filters. Current prices come from the latest daily check.
  const F_DEFAULT = { v: 2, list: "proven", sort: "new", q: "", date: "", pmin: "", pmax: "", cmin: "", umin: "", done: false };
  let F = { ...F_DEFAULT };

  function allPicks() {
    const latest = {};
    for (const [tab, rows] of Object.entries(DATA.tabs || {})) for (const r of rows) latest[tab + "|" + r.symbol] = r;
    const quotes = (WATCH && WATCH.quotes) || {};
    const out = [], seen = new Set();
    for (const p of (TRACK && TRACK.picks) || []) {
      const k = p.tab + "|" + p.symbol;
      if (seen.has(k + "|" + p.date)) continue;
      seen.add(k + "|" + p.date);
      const L = latest[k] && pickedOn(latest[k]) === p.date ? latest[k] : (p.status === "open" ? latest[k] : null);
      const q = quotes[p.symbol] || {};
      const open = p.status === "open";
      if (p.status === "skipped") { if (L) L._listed = true; continue; }          // opened past its target or stop: never bought
      const buy = isNum(p.fill_price) ? p.fill_price : p.entry;                     // results count from the next opening price
      const now = open ? (isNum(q.price) ? q.price : isNum(p.last_price) ? p.last_price : buy) : p.exit_price;
      const waiting = open && (p.exit_rule === "plan" || rides(p)) && !isNum(p.fill_price);          // picked after the close: bought at the next opening price
      // tested lists: goal and stop are a % of the price paid, so until the purchase they follow the current price
      const mv = waiting && !rides(p) && ["steady", "etf", "turnaround"].includes(p.tab) && isNum(now) && p.entry > 0 ? now / p.entry : 1;
      const keep = (REASONS && REASONS[p.id]) || {};
      out.push({ ...keep, ...(L || {}), id: p.id, exit_rule: p.exit_rule, symbol: p.symbol, name: (L && L.name) || p.name || keep.name, tab: p.tab, picked: p.date, entry: buy * mv, listed: p.entry, filled: isNum(p.fill_price) ? p.fill_date : null, target: isNum(p.target) ? p.target * mv : null,
        stop: rides(p) ? (isNum(p.stop_now) ? p.stop_now : p.stop) : p.stop * mv, stopNow: !rides(p) && isNum(p.stop_now) && p.stop_now > p.stop + 1e-6 ? p.stop_now : null, halfTaken: p.half_taken === "yes", confidence: isNum(p.confidence) ? p.confidence : L && L.confidence, strategy: p.strategy, status: p.status,
        now, nowTime: open ? q.time || p.last_checked : p.exit_date, session: open ? q.session : "",
        waiting, chg: !waiting && isNum(now) && buy ? (now / buy - 1) * 100 : null, excess: p.excess_pct,
        upside: buy && isNum(p.target) ? (p.target / buy - 1) * 100 : null, downside: buy ? (p.stop / buy - 1) * 100 : null,
        until: holdUntil(p.date, p.hold_days), score: isNum(p.score) ? p.score : L && L.score, progress: !waiting && isNum(now) && p.target > p.stop ? (100 * (now - p.stop)) / (p.target - p.stop) : null,
        reason: (L && L.reason) || keep.reason || "", inLatest: !!L, update: UPDATES && UPDATES.updates ? UPDATES.updates[p.id] : null,
        high: waiting ? null : open && isNum(now) ? Math.max(isNum(p.high_since) ? p.high_since : now, now) : p.high_since, high_date: p.high_date,
        low: waiting ? null : open && isNum(now) ? Math.min(isNum(p.low_since) ? p.low_since : now, now) : p.low_since, low_date: p.low_date });
      if (L) L._listed = true;
    }
    for (const [tab, rows] of Object.entries(DATA.tabs || {})) for (const r of rows) {
      if (r._listed) continue;                 // e.g. dip candidates still at Watch / Setting up
      const q = quotes[r.symbol] || {};
      const now = isNum(q.price) ? q.price : r.price;
      out.push({ ...r, tab, picked: pickedOn(r), status: tab === "dip" ? (r.stage || "watch") : "open", now, nowTime: q.time, session: q.session,
        chg: isNum(now) && r.entry ? (now / r.entry - 1) * 100 : null, upside: r.upside_pct, downside: r.entry ? (r.stop / r.entry - 1) * 100 : null,
        until: holdUntil(pickedOn(r), r.hold_days), progress: isNum(now) && isNum(r.target) && r.target > r.stop ? (100 * (now - r.stop)) / (r.target - r.stop) : null, inLatest: true });
    }
    return out;
  }
  function holdUntil(d, days) {
    if (!d || !isNum(days)) return "";
    const t = new Date(String(d).slice(0, 10) + "T12:00:00");
    t.setDate(t.getDate() + Math.round(days * 1.45));
    return t.toISOString().slice(0, 10);
  }

  const SORTS = { new: ["Newest first", (a, b) => (b.picked || "").localeCompare(a.picked || "") || PROVEN.includes(b.tab) - PROVEN.includes(a.tab) || (PROVEN.includes(a.tab) && PROVEN.indexOf(a.tab) - PROVEN.indexOf(b.tab)) || (b.confidence || 0) - (a.confidence || 0) || (b.score || 0) - (a.score || 0)],
    old: ["Oldest first", (a, b) => (a.picked || "").localeCompare(b.picked || "")],
    conf: ["Highest confidence", (a, b) => (b.confidence || 0) - (a.confidence || 0)],
    up: ["Biggest upside to target", (a, b) => (b.upside || 0) - (a.upside || 0)],
    best: ["Best since picked", (a, b) => (b.chg ?? -1e9) - (a.chg ?? -1e9)],
    worst: ["Worst since picked", (a, b) => (a.chg ?? 1e9) - (b.chg ?? 1e9)],
    plo: ["Price: low to high", (a, b) => (a.now || 0) - (b.now || 0)],
    phi: ["Price: high to low", (a, b) => (b.now || 0) - (a.now || 0)] };

  function filtered() {
    const n = (v) => (v === "" || v === null ? null : Number(v));
    return allPicks().filter((r) => {
      if (!groupHas(F.list, r)) return false;
      if (!(r.status === "open" || r.tab === "dip")) return false;
      if (F.date && r.picked !== F.date) return false;
      if (F.q && !(r.symbol + " " + (r.name || "")).toLowerCase().includes(F.q.toLowerCase())) return false;
      if (n(F.pmin) !== null && !(r.now >= n(F.pmin))) return false;
      if (n(F.pmax) !== null && !(r.now <= n(F.pmax))) return false;
      if (n(F.cmin) !== null && !(r.confidence >= n(F.cmin))) return false;
      if (n(F.umin) !== null && !(r.upside >= n(F.umin))) return false;
      return true;
    }).sort(SORTS[F.sort][1]);
  }

  function statusCell(r) {
    if (r.tab === "dip" && r.status !== "open" && !DONE.includes(r.status)) return `<span class="badge ${r.status === "Buy signal" ? "good" : r.status === "Setting up" ? "warn" : ""}">${esc(r.status)}</span>`;
    if (r.status === "target") return `<span class="badge good">✅ target hit</span>`;
    if (r.status === "stop") return `<span class="badge bad">❌ stopped</span>`;
    if (r.status === "expired") return `<span class="badge">⏱ time up</span>`;
    if (r.status === "sold") return `<span class="badge ${r.chg > 0 ? "good" : "bad"}">${r.chg > 0 ? "✅" : "❌"} trend ended</span>`;
    if (r.waiting) return `<span class="badge" title="Picked after the close: bought at the next opening price. Target and stop are then set from that price.">⏳ next open</span>`;
    const u = r.update, um = u && u.level !== "ok" ? `<span class="badge ${u.level === "warn" ? "bad" : u.level === "good" ? "good" : "warn"}" title="${esc(u.text)}">${u.level === "warn" ? "⚠ check" : u.level === "good" ? "near target" : "watch"}</span> ` : "";
    if (rides(r)) {
      const above = isNum(r.now) && r.stop > 0 ? (r.now / r.stop - 1) * 100 : null;
      return um + (isNum(above) ? `<span class="badge ${above > 0 ? "good" : "bad"}" title="Held as long as the uptrend lasts: sold after a week that closes below the 200-day average (${price(r.stop)})">${above > 0 ? "↗ uptrend" : "⚠ below its line"}</span>` : "");
    }
    return um + (isNum(r.progress) ? `<div class="bar" title="${num(r.progress, 0)}% of the way from stop to target"><i style="width:${Math.max(0, Math.min(100, r.progress))}%"></i></div><div class="nm">until ${esc(fmtDate(r.until))}</div>` : "");
  }

  function picksPage() {
    const all = allPicks();
    const count = (k) => all.filter((r) => groupHas(k, r) && (r.status === "open" || r.tab === "dip")).length;
    const chip = ([k, l]) => `<button class="chip" data-pt="${k}" aria-pressed="${k === F.list}">${l} <span>${count(k)}</span></button>`;
    const exp = Object.keys(PICK_TABS).filter((k) => !PROVEN.includes(k) && k !== "etf"), inExp = F.list === "experimental" || F.list === "all" || exp.includes(F.list);
    const chips = [["proven", "Proven lists"], ...PROVEN.concat("etf").map((k) => [k, PICK_TABS[k][0]])].map(chip).join("") + `<button class="chip ghosty" data-pt="experimental" aria-pressed="${inExp}">🧪 Experimental <span>${count("experimental")}</span></button>`;
    const chips2 = inExp ? `<div class="chips sub2">${[["experimental", "All experimental"], ...exp.map((k) => [k, PICK_TABS[k][0]]), ["all", "Every pick"]].map(chip).join("")}</div>` : "";
    const rows = filtered();
    const byDate = {};
    all.filter((r) => groupHas(F.list, r) && (r.status === "open" || r.tab === "dip") && r.picked)
      .forEach((r) => (byDate[r.picked] = (byDate[r.picked] || 0) + 1));
    const dates = Object.keys(byDate).sort().reverse();
    const mp = (DATA.market || {}).momentum_paused;
    const grp = { proven: "Lists that passed the 10-year test. Everything else is an experiment.", experimental: "These older lists win less than half the time and lag the market in the 10-year test. They stay here so the app can keep measuring them; they are not recommendations.", all: "Every pick still running, from all lists." };
    const noneYet = ["proven", "steady", "leaders"].includes(F.list) && !all.some((r) => r.tab === "steady" || r.tab === "leaders");
    let h = `<div class="chips">${chips}</div>${chips2}${noneYet ? `<div class="card note good small">⭐ <b>Steady and Leaders are new.</b> Their first picks appear with the next scan${DATA.list_test ? " that finds a match" : ""}.</div>` : ""}${mp && (F.list === "medium" || F.list === "experimental") ? `<div class="card note small">⏸ <b>12-month momentum picks are paused</b> while the S&amp;P 500 is below its 200-day average: over 10 years they lagged the market by about 2% per pick in that situation. They come back automatically when it recovers.</div>` : ""}
      <div class="filters">
        <label>Picked on<select id="f-date"><option value="">All dates</option>${dates.map((d) => `<option value="${esc(d)}" ${d === F.date ? "selected" : ""}>${esc(fmtDate(d))} (${byDate[d]})</option>`).join("")}${F.date && !byDate[F.date] ? `<option value="${esc(F.date)}" selected>${esc(fmtDate(F.date))} (0)</option>` : ""}</select></label>
        <label>Sort<select id="f-sort">${Object.entries(SORTS).map(([k, v]) => `<option value="${k}" ${k === F.sort ? "selected" : ""}>${v[0]}</option>`).join("")}</select></label>
        <label>Search<input id="f-q" type="search" placeholder="Ticker or name" value="${esc(F.q)}"></label>
        <details class="more-f" ${F.pmin || F.pmax || F.cmin || F.umin ? "open" : ""}><summary>More filters${[F.pmin, F.pmax, F.cmin, F.umin].filter((x) => x !== "").length ? " •" : ""}</summary><div class="filters">
        <label>Price from<input id="f-pmin" type="number" min="0" step="any" value="${esc(F.pmin)}"></label>
        <label>to<input id="f-pmax" type="number" min="0" step="any" value="${esc(F.pmax)}"></label>
        <label>Min confidence %<input id="f-cmin" type="number" min="0" max="100" value="${esc(F.cmin)}"></label>
        <label>Min upside %<input id="f-umin" type="number" step="any" value="${esc(F.umin)}"></label>
        <button class="btn sm ghost" id="f-reset">Reset</button></div></details>
      </div>
      <p class="intro">${grp[F.list] || esc(PICK_TABS[F.list][1])} Tap a ticker for its full page. Prices as of ${esc(WATCH && WATCH.as_of ? fmtDate(WATCH.as_of) + " " + WATCH.as_of.slice(11) : "the latest close")}.</p>${(() => { const ks = (F.list === "proven" ? PROVEN : [F.list]).filter((k) => testText(k)); return ks.length ? `<div class="small tested ${(tested(ks[0]) || {}).status || ""}">${ks.map((k) => `<div>${F.list === "proven" ? `<b>${esc(PICK_TABS[k][0])}</b> · ` : ""}${testText(k)}</div>`).join("")}</div>` : ""; })()}`;
    if (!rows.length) return h + `<div class="card muted">No picks match these filters.</div>`;
    h += `<div class="tbl"><table class="picks"><thead><tr><th class="l">Picked</th><th class="l">Stock</th><th title="Opening price of the first trading day after the pick: what you could really have paid">Bought at</th><th>Price now</th><th>Since bought</th><th>High since picked</th><th>Low since picked</th><th>Target</th><th>Stop</th><th title="Share of similar picks that ended as winners in the 10-year test">Chance to win</th><th class="l">Status</th><th></th></tr></thead><tbody>`;
    rows.forEach((r, i) => {
      const key = "p:" + i, c = cur(r);
      ROWS[key] = r;
      h += `<tr class="prow" data-row="${key}">
        <td class="l" data-l="Picked" data-sort="${esc(r.picked || "")}">${esc(fmtDate(r.picked))}<div class="nm">${esc((PICK_TABS[r.tab] || [r.tab])[0])}</div></td>
        <td class="l stock" data-sort="${esc(r.symbol)}"><a class="sym" href="${yahoo(r.symbol)}" target="_blank" rel="noopener">${esc(r.symbol)}</a><div class="nm">${esc(r.name || "")}</div></td>
        <td data-l="Bought at">${r.waiting ? "next open" : c + price(r.entry)}<div class="nm">${r.waiting ? "" : r.filled ? "open " + esc(fmtDate(r.filled).replace(/, \d{4}$/, "")) : r.tab === "dip" && r.status !== "open" ? "not bought" : "next open"}</div></td>
        <td data-l="Price now">${c}${price(r.now)}<div class="nm">${esc(r.session && r.session !== "regular" ? r.session : "")}</div></td>
        <td data-l="Since bought" class="${cls(r.chg)}"><b>${pct(r.chg)}</b>${r.waiting ? '<div class="nm">not bought yet</div>' : isNum(r.excess) ? `<div class="nm">${pct(r.excess)} vs mkt</div>` : ""}</td>
        <td data-l="High since picked" data-sort="${isNum(r.high) && r.entry ? ((r.high / r.entry - 1) * 100).toFixed(2) : ""}">${isNum(r.high) ? `${c}${price(r.high)}<div class="nm up">${pct((r.high / r.entry - 1) * 100)}${r.high_date ? " · " + esc(fmtDate(r.high_date).replace(/, \d{4}$/, "")) : ""}</div>` : "–"}</td>
        <td data-l="Low since picked" data-sort="${isNum(r.low) && r.entry ? ((r.low / r.entry - 1) * 100).toFixed(2) : ""}">${isNum(r.low) ? `${c}${price(r.low)}<div class="nm down">${pct((r.low / r.entry - 1) * 100)}${r.low_date ? " · " + esc(fmtDate(r.low_date).replace(/, \d{4}$/, "")) : ""}</div>` : "–"}</td>
        <td data-l="Target" class="up" data-sort="${isNum(r.upside) ? r.upside : 1e6}">${rides(r) ? `let it run<div class="nm">no fixed target</div>` : `${c}${price(r.target)}<div class="nm up">${pct(r.upside, 0)}</div>`}</td>
        <td data-l="Stop" class="down">${rides(r) ? `<span title="200-day average. Sold after a week that closes below it.">${c}${price(r.stop)}</span><div class="nm">trend line</div>` : r.stopNow ? `<span title="The stop was raised after the price went up (break-even, then trailing). Original stop ${c}${price(r.stop)}.">${c}${price(r.stopNow)} ↑</span><div class="nm">raised${r.stopNow >= r.entry ? (r.stopNow > r.entry * 1.001 ? ", locks in " + pct((r.stopNow / r.entry - 1) * 100, 0) : ", at break-even") : ""}</div>` : `${c}${price(r.stop)}<div class="nm down">${pct(r.downside, 0)}</div>`}${r.halfTaken ? `<div class="nm up">half sold at target</div>` : ""}</td>
        <td data-l="Chance to win" title="${r.exit_rule === "old" ? "Older pick: an earlier estimate, before the 10-year test existed" : "Share of similar picks that ended as winners in the 10-year test"}">${isNum(r.confidence) ? r.confidence + "%" : "–"}${r.exit_rule === "old" && r.confidence ? '<div class="nm">old estimate</div>' : isProven(r) && tested(r.tab) && isNum(tested(r.tab).avg_win_pct) ? `<div class="nm">avg win ${pct(tested(r.tab).avg_win_pct, 0)}</div>` : ""}</td>
        <td class="l" data-l="Status" data-sort="${isNum(r.progress) ? r.progress.toFixed(1) : -1}">${statusCell(r)}</td>
        <td class="act">${r.status === "open" || r.tab === "dip" ? `<button class="btn sm" data-buy="${key}">+ Add</button>` : ""}</td></tr>
        <tr class="pdetail" id="d-${i}" hidden><td colspan="12">${details(r, r.tab === "dip")}</td></tr>`;
    });
    return h + `</tbody></table></div><p class="muted small">${rows.length} picks shown.</p>`;
  }

  // ------------------------------------------------------------------ finished picks
  const OUTCOMES = {
    hit_target: ["✅", "Hit target", "good"], gained: ["📈", "Gained", "good"], flat: ["➖", "No real movement", ""],
    small_loss: ["📉", "Small loss", "warn"], big_loss: ["❌", "Big loss", "bad"] };
  const outcomeOf = (p) => (p.status === "target" ? "hit_target" : !isNum(p.return_pct) ? "flat" : p.return_pct > 2 ? "gained" : p.return_pct >= -2 ? "flat" : p.return_pct >= -8 ? "small_loss" : "big_loss");
  let DF = { list: "all", sort: "new", period: "all" };
  let TR_MISS = "month";

  function summarySentence(c, total) {
    if (!total) return "";
    const good = (c.hit_target || 0) + (c.gained || 0);
    const parts = [`<b>${good}</b> did what we hoped (${c.hit_target || 0} hit target, ${c.gained || 0} gained)`];
    if (c.flat) parts.push(`<b>${c.flat}</b> barely moved`);
    if (c.small_loss) parts.push(`<b>${c.small_loss}</b> small loss`);
    if (c.big_loss) parts.push(`<b>${c.big_loss}</b> big loss`);
    return `<b>${total}</b> picks finished: ` + parts.join(", ") + ".";
  }

  function donePage() {
    const days = { week: 7, month: 31, quarter: 92, all: 1e5 }[DF.period];
    const cutoff = new Date(Date.now() - days * 864e5).toISOString().slice(0, 10);
    const fin = ((TRACK && TRACK.picks) || []).filter((p) => DONE.includes(p.status) && (p.exit_date || p.date) >= cutoff);
    const skip = ((TRACK && TRACK.picks) || []).filter((p) => p.status === "skipped").length;
    const counts = (rows) => rows.reduce((a, p) => ((a[outcomeOf(p)] = (a[outcomeOf(p)] || 0) + 1), a), {});
    const per = [["week", "Last 7 days"], ["month", "Last month"], ["quarter", "Last 3 months"], ["all", "All time"]];
    let h = `<p class="intro">Picks that reached their target, hit their stop or ran out of time: the honest scorecard the app learns from. Results count from the opening price of the next trading day, the price you could really have paid.${skip ? ` ${skip} pick${skip === 1 ? " was" : "s were"} never bought because the price had already jumped past the target or stop at the open.` : ""}</p>
      <div class="chips">${per.map(([k, l]) => `<button class="chip" data-per="${k}" aria-pressed="${k === DF.period}">${l}</button>`).join("")}</div>`;
    if (!fin.length) return h + `<div class="card muted">No picks have finished ${DF.period === "all" ? "yet" : "in this period"}. Short-term picks usually finish within 1-4 weeks of being picked; the first ones are due around mid-January.</div>`;
    const c = counts(fin);
    h += `<div class="card summary"><p class="big">${summarySentence(c, fin.length)}</p>
      <div class="ostats">${Object.entries(OUTCOMES).map(([k, [ic, l, cl]]) => `<div class="o ${cl}"><b>${c[k] || 0}</b><span>${ic} ${l}</span></div>`).join("")}</div>
      <p class="small muted">Average return ${pct(fin.reduce((a, p) => a + (p.return_pct || 0), 0) / fin.length)} per pick; ${pct(fin.filter((p) => isNum(p.excess_pct)).reduce((a, p) => a + p.excess_pct, 0) / Math.max(1, fin.filter((p) => isNum(p.excess_pct)).length))} vs the market over the same days.</p></div>`;
    const byTab = {};
    fin.forEach((p) => (byTab[p.tab] = byTab[p.tab] || []).push(p));
    h += `<div class="grid">${Object.entries(byTab).map(([t, rows]) => `<div class="card"><h3>${esc((PICK_TABS[t] || [t])[0])}</h3><p class="small">${summarySentence(counts(rows), rows.length)}</p></div>`).join("")}</div>`;
    const listed = fin.filter((p) => DF.list === "all" || p.tab === DF.list).sort(DF.sort === "new" ? (a, b) => (b.exit_date || "").localeCompare(a.exit_date || "")
      : DF.sort === "best" ? (a, b) => (b.return_pct || 0) - (a.return_pct || 0) : (a, b) => (a.return_pct || 0) - (b.return_pct || 0));
    h += `<div class="filters"><label>Show<select id="df-list"><option value="all">All lists</option>${Object.entries(PICK_TABS).map(([k, v]) => `<option value="${k}" ${k === DF.list ? "selected" : ""}>${v[0]}</option>`).join("")}</select></label>
      <label>Sort<select id="df-sort">${[["new", "Most recently finished"], ["best", "Best return"], ["worst", "Worst return"]].map(([k, l]) => `<option value="${k}" ${k === DF.sort ? "selected" : ""}>${l}</option>`).join("")}</select></label></div>`;
    h += `<div class="tbl"><table class="picks"><thead><tr><th class="l">Picked</th><th class="l">Stock</th><th>Bought at</th><th>Exit price</th><th>Return</th><th>vs market</th><th>High while running</th><th>Low while running</th><th class="l">Finished</th><th class="l">Result</th></tr></thead><tbody>${listed.map((p) => {
      const o = OUTCOMES[outcomeOf(p)];
      return `<tr class="prow"><td class="l" data-l="Picked" data-sort="${esc(p.date || "")}">${esc(fmtDate(p.date))}<div class="nm">${esc((PICK_TABS[p.tab] || [p.tab])[0])}</div></td>
        <td class="l stock"><a class="sym" href="${yahoo(p.symbol)}" target="_blank" rel="noopener">${esc(p.symbol)}</a><div class="nm">${esc(p.name || "")}</div></td>
        <td data-l="Bought at">${price(p.fill_price ?? p.entry)}</td><td data-l="Exit price">${price(p.exit_price)}</td>
        <td data-l="Return" class="${cls(p.return_pct)}"><b>${pct(p.return_pct)}</b></td><td data-l="vs market" class="${cls(p.excess_pct)}">${pct(p.excess_pct)}</td>
        <td data-l="High while running">${isNum(p.high_since) ? `${price(p.high_since)}<div class="nm up">${pct((p.high_since / (p.fill_price ?? p.entry) - 1) * 100)}</div>` : "–"}</td>
        <td data-l="Low while running">${isNum(p.low_since) ? `${price(p.low_since)}<div class="nm down">${pct((p.low_since / (p.fill_price ?? p.entry) - 1) * 100)}</div>` : "–"}</td>
        <td class="l" data-l="Finished" data-sort="${esc(p.exit_date || "")}">${esc(fmtDate(p.exit_date))}<div class="nm">${p.days_held ? p.days_held + " trading days" : ""}</div></td>
        <td class="l" data-l="Result" data-sort="${esc(p.return_pct ?? "")}"><span class="badge ${o[2]}">${o[0]} ${o[1]}</span></td></tr>`;
    }).join("")}</tbody></table></div>`;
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

  function tiles(g, source) {
    const cashLeft = PF && PF.summary ? (source === "auto" ? PF.summary.cash_auto : PF.summary.cash_manual) : null;
    return `<div class="stats">
      ${isNum(cashLeft) ? `<div class="stat"><div class="l">Cash available</div><div class="v">${cad(cashLeft)}</div><div class="l">of C$100,000 pretend money${source === "auto" ? " (20 positions of C$5,000)" : ""}</div></div>` : ""}
      <div class="stat"><div class="l">Value now</div><div class="v">${cad(g.val)}</div><div class="l">invested ${cad(g.cost)}</div></div>
      <div class="stat"><div class="l">Gain / loss</div><div class="v ${cls(g.val - g.cost)}">${cadSigned(g.val - g.cost)}</div><div class="l ${cls(g.val - g.cost)}">${g.cost ? pct(((g.val / g.cost) - 1) * 100, 2) : "–"}</div></div>
      <div class="stat"><div class="l">Today</div><div class="v ${cls(g.day)}">${cadSigned(g.day)}</div></div>
      <div class="stat"><div class="l">Closed trades</div><div class="v">${g.sells.length}</div><div class="l ${cls(g.realized)}">${g.sells.length ? "realized " + cadSigned(g.realized) : "none yet"}</div></div>
    </div>`;
  }

  function daysHeld(t) {
    if (!t) return "";
    const d = Math.floor((Date.now() - new Date(String(t).slice(0, 10) + "T12:00:00")) / 864e5);
    return d <= 0 ? "today" : d === 1 ? "1 day ago" : d + " days ago";
  }
  function holdingsTable(hs, mine) {
    if (!hs.length) return `<div class="card muted">${mine ? "Nothing here yet. Use “+ Add to my portfolio” on any pick, or the button above to add any stock." : "No open test trades right now."}</div>`;
    return `<div class="tbl"><table class="hold"><thead><tr><th class="l">Stock</th><th class="l">Bought on</th><th>Buy price</th><th>Now</th><th>Today</th><th>Gain / loss</th>${mine ? "" : "<th>Plan</th>"}<th></th></tr></thead><tbody>${hs.map((r) => `<tr>
      <td class="l"><a class="sym" href="${yahoo(r.symbol)}" target="_blank" rel="noopener">${esc(r.symbol)}</a><div class="nm">${num(r.qty, 2)} shares</div></td>
      <td class="l" data-l="Bought on" data-sort="${esc(r.buy_time || "")}">${esc(fmtDate(r.buy_time))}<div class="nm">${daysHeld(r.buy_time)}</div></td>
      <td data-l="Buy price">${cur(r)}${price(r.buy_price)}<div class="nm">${cad(r.cost_cad)}</div></td>
      <td data-l="Now">${cur(r)}${price(r.price)}<div class="nm">${esc(r.session === "regular" ? "" : r.session || "")}${isNum(r.ext_move_pct) && r.session !== "regular" ? " " + pct(r.ext_move_pct) : ""}</div></td>
      <td data-l="Today" class="${cls(r.day_change_pct)}">${pct(r.day_change_pct)}</td>
      <td data-l="Gain / loss" class="${cls(r.pnl_cad)}">${cadSigned(r.pnl_cad)}<div class="nm ${cls(r.pnl_pct)}">${pct(r.pnl_pct)}${isNum(r.excess_pct) ? " · " + pct(r.excess_pct) + " vs index" : ""}</div></td>
      ${mine ? "" : `<td data-l="Plan">${rides(r) ? `<span class="badge ${isNum(r.price) && r.price < r.stop ? "bad" : "good"}" title="Held as long as the uptrend lasts: sold after a week that closes below the 200-day average (${price(r.stop)})">${isNum(r.price) && r.price < r.stop ? "⚠ below its line" : "↗ let it run"}</span>` : isNum(r.progress_pct) ? `<div class="bar" title="${num(r.progress_pct, 0)}% of the way from stop to target"><i style="width:${Math.max(0, Math.min(100, r.progress_pct))}%"></i></div>` : ""}</td>`}
      <td>${mine ? `<button class="btn sm ghost" data-sell="${esc(r.symbol)}" data-cur="${esc(r.currency)}">Sell</button>` : ""}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function tradeLog(trades) {
    if (!trades.length) return "";
    return `<details class="card"><summary><b>Trade history</b> (${trades.length})</summary><div class="tbl flat"><table><thead><tr><th class="l">Date</th><th class="l">Action</th><th class="l">Stock</th><th>Price</th><th>Amount</th><th>Gain / loss</th><th class="l">Why</th></tr></thead><tbody>${trades.slice().reverse().slice(0, 200).map((t) => `<tr><td class="l">${esc(fmtDate(t.time))}</td><td class="l">${esc(t.action === "BUY" ? "Bought" : "Sold")}</td><td class="l">${esc(t.symbol)}</td><td>${price(t.price)} ${esc(t.currency)}</td><td>${cad(t.value_cad)}</td><td class="${cls(t.pnl_cad)}">${isNum(t.pnl_cad) ? cadSigned(t.pnl_cad) + " (" + pct(t.pnl_pct) + ")" : ""}</td><td class="l wrap">${esc(t.reason || "")}</td></tr>`).join("")}</tbody></table></div></details>`;
  }

  function minePage() {
    if (!PF) return `<div class="card muted">No portfolio yet.</div>`;
    const g = group("manual");
    let h = `<p class="intro">Stocks <b>you</b> chose, with C$100,000 of pretend money at real prices.</p>${info("Nothing is bought here unless you add it. The app's own test trades use a separate pot. Every trade you make is also kept in a permanent log, so it can never be lost.")}`;
    h += tiles(g, "manual") + `<div class="toolbar"><button class="btn sm" id="addany">+ Add a stock</button><button class="btn sm ghost" id="tsetup">Button setup</button></div>`;
    h += holdingsTable(g.hs, true);
    const ords = PF.orders || [];
    if (ords.length) h += `<h2>Waiting to buy (limit orders)</h2><div class="tbl"><table><thead><tr><th class="l">Stock</th><th>Buy at or below</th><th>Amount</th><th class="l">Expires</th><th></th></tr></thead><tbody>${ords.map((o) => `<tr><td class="l">${esc(o.symbol)}</td><td>${price(o.limit)}</td><td>${cad(o.amount_cad)}</td><td class="l">${esc(fmtDate(o.expires))}</td><td><button class="btn sm ghost" data-cancel="${esc(o.symbol)}">Cancel</button></td></tr>`).join("")}</tbody></table></div>`;
    h += tradeLog(g.trades);
    return h;
  }

  function appPage() {
    if (!PF) return `<div class="card muted">No test portfolio yet.</div>`;
    const A = L10 && L10.account;
    const g = group("auto");
    let h = `<p class="intro">The app's own test trades, <b>not your money</b>.</p>${info("To test itself honestly, the app pretends to buy C$5,000 of its own picks. It now buys only from the lists that passed the 10-year test, a few each week: up to 15 Leaders and 5 Steady picks. Leaders have no fixed target: they are held as long as their uptrend lasts. Steady picks are sold at +5%, at -20% or after 12 months. Older positions from the lagging lists are sold step by step to make room. " + (A && A.portfolio && A.sp500 ? `In the 10-year replay an account run this way earned about ${num(A.portfolio.per_year_pct, 0)}% a year with ${num(A.portfolio.won * 100, 0)}% winning trades and a worst drop of ${num(-A.portfolio.worst_drop_pct, 0)}% (S&P 500: ${num(A.sp500.per_year_pct, 0)}% a year, worst drop ${num(-A.sp500.worst_drop_pct, 0)}%). See More → Track record.` : ""))}`;
    h += tiles(g, "auto") + holdingsTable(g.hs, false) + tradeLog(g.trades);
    return h;
  }

  // ------------------------------------------------------------------ today
  const SECTION_TITLES = { alerts: "⚠ Alerts", portfolio: "Portfolios", gainers: "▲ Up today", losers: "▼ Down today", trades: "Trades", picks: "Picks", market: "Market" };

  function report(r, open) {
    const sec = r.sections || {};
    const head = (sec.headline || [])[0];
    let h = `<details class="card report" ${open ? "open" : ""}><summary><b>${esc(fmtDate(r.time))}</b> ${esc((r.time || "").slice(11))} · ${esc(r.session)}${head ? `<div class="small">${esc(head)}</div>` : ""}</summary>`;
    for (const k of ["alerts", "portfolio", "gainers", "losers", "trades", "picks", "market"]) {
      const items = sec[k] || [];
      if (!items.length) continue;
      h += `<h3>${SECTION_TITLES[k]}</h3><ul>${items.map((t) => `<li class="${k === "gainers" ? "up" : k === "losers" ? "down" : ""}">${esc(t)}</li>`).join("")}</ul>`;
    }
    return h + `</details>`;
  }

  function todayPage() {
    const mine = group("manual"), app = group("auto"), m = DATA.market || {};
    const spy0 = (m.rows || []).find((r) => r.symbol === "SPY");
    const spyq = WATCH && WATCH.quotes && WATCH.quotes.SPY;
    const spy = spyq && isNum(spyq.change_pct) ? { chg_1d: spyq.change_pct } : spy0;
    let h = `<div class="stats">
      <div class="stat"><div class="l">My portfolio (gain/loss)</div><div class="v ${cls(mine.val - mine.cost)}">${cadSigned(mine.val - mine.cost)}</div><div class="l">today ${cadSigned(mine.day)}</div></div>
      <div class="stat"><div class="l">App's test portfolio (gain/loss)</div><div class="v ${cls(app.val - app.cost)}">${cadSigned(app.val - app.cost)}</div><div class="l">today ${cadSigned(app.day)}</div></div>
      <div class="stat"><div class="l">S&amp;P 500 today</div><div class="v ${cls(spy && spy.chg_1d)}">${spy ? pct(spy.chg_1d) : "–"}</div></div>
      <div class="stat"><div class="l">Market risk</div><div class="v">${num(m.risk_score, 0)}<small>/100</small></div><div class="l">${esc(m.risk_level || "")}</div></div>
      ${m.sentiment && isNum(m.sentiment.score) ? `<div class="stat"><div class="l">Fear vs greed</div><div class="v">${m.sentiment.score}<small>/100</small></div><div class="l">${esc(m.sentiment.label)}</div></div>` : ""}</div>`;
    const reps = (REPORTS || []).slice().reverse();
    const alerts = reps.length ? ((reps[0].sections || {}).alerts || []) : [];
    if (alerts.length) h += `<div class="card note"><h3>⚠ Alerts</h3><ul>${alerts.map((t) => `<li>${esc(t)}</li>`).join("")}</ul></div>`;
    // top ideas from the latest scan
    const cand = allPicks().filter((r) => r.inLatest && r.status === "open" && isProven(r) && isNum(r.confidence)).sort((a, b) => (b.score || 0) - (a.score || 0));
    const ideas = PROVEN.flatMap((k) => cand.filter((r) => r.tab === k).slice(0, 5));
    if (ideas.length) {
      h += `<div class="card"><div class="ch"><h3>Top picks now</h3><button class="btn sm ghost" data-go="picks">All picks →</button></div>
        <div class="tbl flat"><table class="ideas mcards"><thead><tr><th class="l">Stock</th><th class="l">List</th><th>Price</th><th>Target</th><th>Chance to win</th><th></th></tr></thead><tbody>${ideas.map((r, i) => {
          const key = "t:" + i; ROWS[key] = r;
          const px = isNum(r.now) ? r.now : isNum(r.price) ? r.price : r.entry;
          return `<tr><td class="l c-main"><a class="sym" href="${yahoo(r.symbol)}">${esc(r.symbol)}</a><div class="nm">${esc(r.name || "")}</div></td><td class="l small" data-l="List">${esc((PICK_TABS[r.tab] || [r.tab])[0])}</td><td data-l="Price">${cur(r)}${price(px)}</td><td class="up" data-l="Target">${rides(r) ? "let it run" : `${cur(r)}${price(r.target)} <span class="nm">${pct(r.upside, 0)}</span>`}</td><td data-l="Chance to win">${r.confidence}%${tested(r.tab) && isNum(tested(r.tab).avg_win_pct) ? `<div class="nm">avg win ${pct(tested(r.tab).avg_win_pct, 0)}</div>` : ""}</td><td class="act"><button class="btn sm" data-buy="${key}">+ Add</button></td></tr>`;
        }).join("")}</tbody></table></div><p class="small muted">Only from the lists that passed the 10-year test. "Chance to win" is how many similar picks ended as winners in that test. Leaders win less often, but their winners are much bigger. From the scan on ${esc(fmtDate(DATA.generated_et))}. Tap a ticker for the full story.</p></div>`;
    }
    h += themeSummaryHtml();
    if (!reps.length) return h + `<div class="card muted">The first daily summary appears after the next check (weekdays: pre-market, midday, after the close and after-hours).</div>`;
    h += `<h2>Latest check</h2>` + report(reps[0], false);
    if (reps.length > 1) h += `<details class="card"><summary><b>Earlier checks</b> (${Math.min(29, reps.length - 1)})</summary>${reps.slice(1, 30).map((r) => report(r, false)).join("")}</details>`;
    return h;
  }


  // ------------------------------------------------------------------ theme radar
  const TH_BADGE = { Emerging: "warn", Hot: "good", Rebounding: "warn", Cooling: "", Weak: "bad", Quiet: "" };
  const TH_ICON = { Emerging: "🌱", Hot: "🔥", Rebounding: "↗", Cooling: "🧊", Weak: "▼", Quiet: "·" };
  function themesOf(sym) {
    if (!THEMES) return [];
    const names = (THEMES.symbol_themes || {})[sym] || [];
    return (THEMES.themes || []).filter((t) => names.includes(t.theme));
  }
  function themeTag(sym) {
    return themesOf(sym).map((t) => `<span class="badge ${TH_BADGE[t.status] || ""}" title="${esc(t.note)}">${TH_ICON[t.status] || ""} ${esc(t.theme)}: ${esc(t.status)}</span>`).join(" ");
  }
  function themeSummaryHtml() {
    if (!THEMES || !(THEMES.themes || []).length) return "";
    const by = (st) => THEMES.themes.filter((t) => t.status === st);
    const row = (st, label) => by(st).length ? `<div class="trow"><span class="tl">${TH_ICON[st]} ${label}</span>${by(st).map((t) => `<span class="badge ${TH_BADGE[st]}" title="${esc(t.note)}">${esc(t.theme)}</span>`).join(" ")}</div>` : "";
    return `<div class="card"><div class="ch"><h3>Themes right now</h3><button class="btn sm ghost" data-go="themes">Theme radar →</button></div>
      ${row("Hot", "Leading")}${row("Emerging", "Starting to move")}${row("Rebounding", "Bouncing in a downtrend")}${row("Cooling", "Losing steam")}</div>`;
  }
  function themesPage() { return themeRadarHtml(true) || `<div class="card muted">The theme radar appears after the next price check.</div>`; }
  function themeRadarHtml(full) {
    if (!THEMES || !(THEMES.themes || []).length) return "";
    const T = THEMES.themes, test = THEMES.test || {}, bs = test.by_status || {};
    const show = full ? T : T.filter((t) => t.status === "Hot" || t.status === "Emerging");
    const rb = bs.Rebounding;
    if (!show.length) return "";
    let h = `<h2>Theme radar</h2><p class="intro">${T.length} investment themes, ranked by how their stocks are doing vs the S&amp;P 500 and how much the news talks about them. Updated ${esc(fmtDate(THEMES.updated))}.</p>`;
    if (full && bs.Hot) h += info(`<b>How it works:</b> each theme is a basket of its best-known stocks. 🔥 Hot = beating the market over 3 months with most stocks in uptrends. 🌱 Emerging = starting to beat the market and speeding up. ↗ Rebounding = a jump inside a downtrend. 🧊 Cooling = was leading, now lagging. News buzz = theme headlines per week lately vs before.<br><br><b>How reliable is it?</b> Tested on weekly data since ${esc(test.from || "2020")}: themes marked <b>🔥 Hot</b> beat the S&amp;P 500 by ${pct(bs.Hot.next20_vs_spy_pct)} on average over the next month, ${pct(bs.Hot.edge_vs_base_pct)} more than an average theme, better in ${esc(bs.Hot.years_better_than_base)} years. <b>🌱 Emerging</b> (just starting to move) had ${Math.abs(bs.Emerging ? bs.Emerging.edge_vs_base_pct : 0) < 0.5 ? "no real edge" : pct(bs.Emerging.edge_vs_base_pct) + " vs an average theme"}: an early heads-up, not a buy signal.${rb ? ` <b>↗ Rebounding</b> (a jump inside a downtrend): ${pct(rb.edge_vs_base_pct)} vs an average theme, beat the market ${rb.beat_spy_pct}% of the time.` : ""} ${esc(test.note || "")}`, "How it works and how reliable it is");
    h += `<div class="tbl"><table class="mcards"><thead><tr><th class="l">Theme</th><th class="l">Status</th><th>vs S&amp;P 1 month</th><th>vs S&amp;P 3 months</th><th>Stocks in uptrend</th><th class="l">News buzz</th><th class="l">Stocks</th></tr></thead><tbody>${show.map((t) => `<tr>
      <td class="l c-main" style="min-width:170px;max-width:250px"><b>${esc(t.theme)}</b><div class="nm wrap">${esc(t.note)}</div></td>
      <td class="l" data-l="Status"><span class="badge ${TH_BADGE[t.status] || ""}">${TH_ICON[t.status] || ""} ${esc(t.status)}</span>${t.since ? `<div class="nm wrap" style="max-width:170px">since ${esc(fmtDate(t.since.date))}: ${pct(t.since.basket_pct)} vs S&amp;P ${pct(t.since.spy_pct)}</div>` : ""}</td>
      <td class="${cls(t.rs_1m_pct)}" data-l="vs S&amp;P 1 month">${pct(t.rs_1m_pct)}</td><td class="${cls(t.rs_3m_pct)}" data-l="vs S&amp;P 3 months">${pct(t.rs_3m_pct)}</td><td data-l="In uptrend">${t.breadth_pct}%</td>
      <td class="l small c-wide" data-l="News buzz" style="max-width:190px">${t.buzz && t.buzz.level ? `${esc(t.buzz.level)} <span class="muted">(${isNum(t.buzz.per_week_recent) ? `~${num(t.buzz.per_week_recent, 0)}/week lately vs ~${num(t.buzz.per_week_before, 0)} before` : `${t.buzz.recent_14d} in 2 wks vs ${t.buzz.before_42d} in prior 6`})</span>${(t.buzz.examples || []).slice(0, 1).map((n) => `<div class="nm wrap">${n.url ? `<a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.title)}</a>` : esc(n.title)}</div>`).join("")}` : "–"}</td>
      <td class="l small wrap c-wide" data-l="Stocks" style="max-width:190px">${(t.members || []).map((m) => `<a class="sym" href="${yahoo(m.symbol)}">${esc(m.symbol)}</a> <span class="${cls(m.ret_1m_pct)}">${pct(m.ret_1m_pct, 0)}</span>`).join(", ")}</td></tr>`).join("")}</tbody></table></div>`;
    if (!full) h += `<p class="small muted">Full radar with all ${T.length} themes in the Market tab.</p>`;
    return h;
  }

  function recentEventsHtml() {
    let h = "";
    if (EVH && (EVH.days || []).length) {
      h += `<h2>Big market days in the last 2 years</h2><p class="intro">Every S&amp;P 500 day that moved more than ${num(EVH.threshold_pct, 1)}% in the last ~2 years (a normal day moves ${num(EVH.normal_abs_move_pct, 1)}%), the news that day (Fed, government, tariffs, CEOs, wars, data…), and what happened next. ${esc(EVH.source || "")}</p>`;
      const ls = EVH.lessons || [];
      if (ls.length) h += `<div class="card"><h3>Lessons: how the market reacted to each kind of news</h3><div class="tbl flat"><table><thead><tr><th class="l">Kind of news</th><th class="l">Move</th><th>Times</th><th>Average move</th><th>Reversed within a week</th><th>4 weeks later</th></tr></thead><tbody>${ls.map((l) => `<tr><td class="l">${esc(l.cause)}</td><td class="l ${l.direction === "up" ? "up" : "down"}">${l.direction === "up" ? "▲ rally" : "▼ sell-off"}</td><td>${l.count}</td><td class="${cls(l.avg_move_pct)}">${pct(l.avg_move_pct)}</td><td>${l.with_5d ? `${l.reversed_5d} of ${l.with_5d}` : "–"}</td><td class="${cls(l.avg_next20_pct)}">${pct(l.avg_next20_pct)}</td></tr>`).join("")}</tbody></table></div>
        <p class="small muted">"Reversed within a week" = over the next 5 trading days the market gave back at least half of the move. "4 weeks later" = average S&amp;P 500 change over the following 20 trading days.</p></div>`;
      if ((EVH.scheduled || []).length) h += `<div class="card"><h3>Scheduled events</h3><table class="mini">${EVH.scheduled.map((e) => `<tr><td class="l">${esc(e.event)}</td><td>${e.count} days</td><td>average move ±${num(e.avg_abs_move_pct, 2)}%</td><td class="muted">normal day ±${num(e.normal_abs_move_pct, 2)}%</td></tr>`).join("")}</table></div>`;
      h += `<details class="card"><summary><b>All big market days</b> (${EVH.days.length})</summary><div class="tbl flat"><table><thead><tr><th class="l">Date</th><th>S&amp;P 500</th><th class="l">Cause (from headlines)</th><th class="l">Sectors</th><th>Next week</th><th>Next month</th></tr></thead><tbody>${EVH.days.map((d) => `<tr class="prow" data-ev="${esc(d.date)}"><td class="l" data-sort="${esc(d.date)}">${esc(fmtDate(d.date))}</td><td class="${cls(d.move_pct)}"><b>${pct(d.move_pct)}</b></td><td class="l wrap">${esc(d.causes.join(", "))}${(d.headlines || []).length ? `<div class="nm">${esc(d.headlines[0].title)}</div>` : ""}</td><td class="l wrap small">best: ${(d.best_sectors || []).map((x) => `<span class="${cls(x.pct)}">${esc(x.sector)} ${pct(x.pct)}</span>`).join(", ")}<br>worst: ${(d.worst_sectors || []).map((x) => `<span class="${cls(x.pct)}">${esc(x.sector)} ${pct(x.pct)}</span>`).join(", ")}</td><td class="${cls(d.next5_pct)}">${pct(d.next5_pct)}</td><td class="${cls(d.next20_pct)}">${pct(d.next20_pct)}</td></tr>
        <tr class="pdetail" id="ev-${esc(d.date)}" hidden><td colspan="6"><ul class="small">${(d.headlines || []).map((x) => `<li>${x.url ? `<a href="${esc(x.url)}" target="_blank" rel="noopener">${esc(x.title)}</a>` : esc(x.title)} <span class="muted">${esc(x.source || "")}</span></li>`).join("") || "<li>No headlines found for this day.</li>"}</ul></td></tr>`).join("")}</tbody></table></div><p class="small muted">Tap a day to see its headlines.</p></details>`;
    }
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
    const sn = m.sentiment;
    if (sn && isNum(sn.score)) {
      const col = sn.score < 25 ? "var(--bad)" : sn.score < 45 ? "var(--warn)" : sn.score <= 55 ? "var(--muted)" : sn.score <= 75 ? "var(--good)" : "var(--good)";
      h += `<div class="card"><h3>Market sentiment: fear vs greed</h3>
        <div class="fg"><div class="fgbar"><i style="left:${sn.score}%;background:${col}"></i></div><div class="fglab"><span>Extreme fear</span><span>Neutral</span><span>Extreme greed</span></div></div>
        <p><b style="font-size:20px">${sn.score}</b>/100 · <b>${esc(sn.label)}</b>. ${esc(sn.note)}${isNum(sn.news_tone) ? ` News tone across the candidates: ${sn.news_tone > 0.15 ? "positive" : sn.news_tone < -0.15 ? "negative" : "neutral"}.` : ""}</p>
        <details><summary class="small">What goes into it</summary><table class="mini">${Object.entries(sn.components || {}).map(([k, v]) => `<tr><td class="l">${esc(k)}</td><td><div class="bar" style="min-width:110px"><i style="width:${v}%"></i></div></td><td>${v}</td></tr>`).join("")}</table>
        <p class="small muted">0 = extreme fear, 100 = extreme greed. Short-term picks are tilted against the crowd at the extremes (more careful in extreme greed, favouring oversold bounces in extreme fear).</p></details></div>`;
    }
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
    h += themeSummaryHtml();
    const sect = (m.sectors && m.sectors.sectors) || [];
    if (sect.length) h += `<h2>Sector ranking</h2><div class="tbl"><table><thead><tr><th class="l">Sector</th><th>1 month</th><th>3 months</th><th>6 months</th></tr></thead><tbody>${sect.filter((r) => r.market === "US").map((r) => `<tr><td class="l">${r.rank}. ${esc(r.sector)}${(m.sectors.favored || []).includes(r.sector) ? ' <span class="badge">favored now</span>' : ""}</td><td class="${cls(r.ret_1m)}">${pct(r.ret_1m)}</td><td class="${cls(r.ret_3m)}">${pct(r.ret_3m)}</td><td class="${cls(r.ret_6m)}">${pct(r.ret_6m)}</td></tr>`).join("")}</tbody></table></div>`;
    const src = DATA.sources || {};
    if (Object.keys(src).length) {
      const icon = { working: "✅ working", rejected: "⚠️ rejected / limit", missing: "❌ not set", unused: "➖ not used" };
      h += `<details class="card"><summary><b>Data sources &amp; API keys</b></summary><table class="mini">${Object.entries(src).map(([k, v]) => `<tr><td class="l">${esc(k)}</td><td class="l">${icon[v.state] || esc(v.state)}</td><td class="l wrap muted">${esc(v.used_for)}</td></tr>`).join("")}</table></details>`;
    }
    return h;
  }


  // ------------------------------------------------------------------ 5-year history
  const CHECK_BADGE = { confirmed: ["good", "✓ confirmed by prices"], weak: ["warn", "~ weak in prices"], partly: ["warn", "~ partly confirmed"],
    "not confirmed": ["bad", "✗ prices disagree"] };
  function checkBadge(c) { const b = CHECK_BADGE[c] || ["", c || "no data"]; return `<span class="badge ${b[0]}">${esc(b[1])}</span>`; }
  function techLine(t) {
    if (!t || !Object.keys(t).length) return "–";
    const out = [];
    if (isNum(t.rsi14)) out.push(`RSI ${num(t.rsi14, 0)}`);
    if (isNum(t.dist_sma200)) out.push(`${pct(t.dist_sma200, 0)} vs 200-day avg`);
    if (isNum(t.ret63)) out.push(`${pct(t.ret63, 0)} in prior 3 months`);
    if (isNum(t.dist_52w_high)) out.push(`${pct(t.dist_52w_high, 0)} from 52-week high`);
    if (isNum(t.vol_surge)) out.push(`volume ${num(t.vol_surge, 1)}× normal`);
    return out.join(" · ");
  }
  function playbookFor(cause) {
    return ((MHIST && MHIST.playbooks) || []).filter((p) => p.type === cause && p.scope === "market")[0];
  }
  function historyFor(sym) {
    if (!MHIST) return { cases: [], events: [] };
    const base = sym.split(".")[0];
    const isIt = (s) => s === sym || s === base;
    return {
      cases: (MHIST.cases || []).filter((c) => isIt(c.symbol) && c.check !== "not confirmed"),
      events: (MHIST.events || []).filter((e) => e.check !== "not confirmed" && [e.proxy, ...(e.hit || []), ...(e.helped || [])].some(isIt)),
    };
  }
  function historyBlock(sym, notes) {
    const hh = historyFor(sym);
    let h = "";
    if ((notes || []).length) h += `<ul class="small">${notes.map((n) => `<li>📜 ${esc(n)}</li>`).join("")}</ul>`;
    hh.cases.forEach((c) => {
      h += `<div class="card"><b>${esc(fmtDate(c.start))} → ${esc(fmtDate(c.end))}: ${esc(c.pattern)}</b> ${checkBadge(c.check)}
        <p class="small">${esc(c.headline)} <span class="muted">(measured: ${esc(c.pattern_measured || "")}, ${pct(c.total_pct, 0)} overall, best ${pct(c.peak_gain_pct, 0)}, worst ${pct(c.worst_pct, 0)})</span></p>
        <dl class="find small"><dt>Business</dt><dd>${esc(c.fundamentals)}</dd><dt>Chart</dt><dd>${esc(c.technicals)}</dd><dt>Mood</dt><dd>${esc(c.sentiment)}</dd><dt>World</dt><dd>${esc(c.global || "")}</dd>
        <dt>Warning signs</dt><dd>${esc(c.warning_signs)}</dd><dt>Lesson</dt><dd><b>${esc(c.lesson)}</b></dd></dl></div>`;
    });
    if (hh.events.length) h += `<ul class="small">${hh.events.map((e) => {
      const re = (e.reactions || []).find((x) => x.symbol === sym || x.symbol === sym.split(".")[0]);
      const mv = re ? re.move_pct : (e.proxy === sym ? e.move_pct : null);
      return `<li><b>${esc(fmtDate(e.date))}</b> ${esc(e.title)}${isNum(mv) ? ` — this stock <span class="${cls(mv)}">${pct(mv)}</span>` : ""}. <span class="muted">${esc(e.lesson)}</span></li>`;
    }).join("")}</ul>`;
    return h;
  }
  function historyPage() {
    const H = MHIST;
    if (!H || !(H.events || []).length) return `<div class="card muted">The 5-year history appears after the next full scan.</div>`;
    const st = H.stats || {};
    let h = `<h2>5 years of market history, checked against real prices</h2>
      <p class="intro">What moved markets and stocks from 2021 to 2026, why, what happened next and the lesson, each checked against real prices.</p>
      ${info(`Covers Fed speeches, inflation reports, tariffs, wars, bank failures, CEO comments, AI news, manias and crashes. Each story explains the business, chart, mood and world picture, then what followed (bounced, kept falling, rose then reversed…). ${esc(H.source || "")}`)}
      <div class="stats"><div class="stat"><div class="l">Market events</div><div class="v">${st.events_confirmed || 0}<small>/${st.events || 0}</small></div><div class="l">confirmed by prices</div></div>
      <div class="stat"><div class="l">Stock stories</div><div class="v">${st.cases_confirmed || 0}<small>/${st.cases || 0}</small></div><div class="l">confirmed (${st.cases_partly || 0} partly)</div></div>
      <div class="stat"><div class="l">Rules tested</div><div class="v">${st.rules_tested || 0}</div><div class="l">on ${st.rule_universe || 0} stocks × 5 years</div></div>
      <div class="stat"><div class="l">Rules used in ranking</div><div class="v">${st.rules_active || 0}</div><div class="l">passed the test</div></div></div>`;
    // today vs history
    const recent = ((EVH && EVH.days) || []).slice(0, 6).filter((d) => (d.causes || []).length);
    const seen = new Set(), today = [];
    const pbText = (c, up) => {
      const all = (H.playbooks || []).filter((p) => p.type === c && (up ? p.n_up : p.n_down));
      const p = all.find((x) => x.scope === "market") || all[0];
      if (!p) return null;
      const who = p.scope === "market" ? "" : " (single stocks)";
      return up ? `${p.n_up} similar jump(s)${who} in the last 5 years, median ${pct(p.up_median_move_pct)}; ${p.up_reversed_1m_pct}% were fully given back within a month${isNum(p.up_after60_median_pct) ? `, median ${pct(p.up_after60_median_pct)} three months later` : ""}.`
        : `${p.n_down} similar drop(s)${who} in the last 5 years, median ${pct(p.down_median_move_pct)}; ${p.down_bounced_1m_pct}% fully recovered within a month${isNum(p.down_median_days_to_recover) ? ` (median ${p.down_median_days_to_recover} trading days)` : ""}, ${p.down_stayed_down_3m_pct}% were still lower 3 months later.`;
    };
    recent.forEach((d) => d.causes.forEach((c) => { const k = c + (d.move_pct > 0); const t = pbText(c, d.move_pct > 0); if (t && !seen.has(k)) { seen.add(k); today.push([d, c, t]); } }));
    if (today.length) h += `<div class="card note"><h3>Recent market moves vs. history</h3><ul>${today.map(([d, c, t]) => `<li><b>${esc(fmtDate(d.date))}</b>: S&amp;P 500 <span class="${cls(d.move_pct)}">${pct(d.move_pct)}</span> on <b>${esc(c)}</b> news. ${esc(t)}</li>`).join("")}</ul></div>`;
    // playbooks
    const pbs = H.playbooks || [];
    if (pbs.length) h += `<div class="card"><h3>Playbook: what usually happened after each kind of news</h3><div class="tbl flat"><table><thead><tr><th class="l">Kind of news</th><th class="l">Hit</th><th>Times</th><th>Typical move</th><th>Recovered in a month</th><th>Days to recover</th><th>Still down 3 months later</th><th>Jumps given back in a month</th></tr></thead><tbody>${pbs.map((p) => `<tr><td class="l">${esc(p.type)}</td><td class="l">${p.scope === "market" ? "whole market / sector" : "single stock"}</td><td>${p.n}</td>
      <td>${p.n_down ? `<span class="down">${pct(p.down_median_move_pct)}</span>` : ""}${p.n_down && p.n_up ? " / " : ""}${p.n_up ? `<span class="up">${pct(p.up_median_move_pct)}</span>` : ""}</td>
      <td>${p.n_down ? p.down_bounced_1m_pct + "%" : "–"}</td><td>${isNum(p.down_median_days_to_recover) ? p.down_median_days_to_recover : "–"}</td><td>${p.n_down ? p.down_stayed_down_3m_pct + "%" : "–"}</td><td>${p.n_up ? p.up_reversed_1m_pct + "%" : "–"}</td></tr>`).join("")}</tbody></table></div>
      <p class="small muted">Only events the prices confirmed are counted. "Recovered" = back to the price before the news. Small samples: treat as tendencies, not certainties.</p></div>`;
    h += recentEventsHtml();
    // pattern lessons
    const pl = H.pattern_lessons || [];
    if (pl.length) h += `<div class="card"><h3>What the chart looked like at the turning points (measured)</h3><ul>${pl.map((p) => `<li>${esc(p.text)} <span class="muted">Examples: ${p.examples.map(esc).join(", ")}.${isNum(p.next_60d_median_pct) ? ` Next 60 days after the story ended: ${pct(p.next_60d_median_pct)} (median).` : ""}</span></li>`).join("")}</ul></div>`;
    // rules
    const rules = H.rules || [];
    if (rules.length) h += `<div class="card"><h3>Lessons turned into rules, tested on 5 years of prices</h3><p class="small">Each rule came from the stories below. The app tested it on every liquid stock, every week since 2021: did stocks matching the rule do better or worse than the average stock over the next 60 days? Only rules that held up year after year change the ranking (by a small, capped amount); risky patterns add a caution note to the pick.</p>
      <div class="tbl flat"><table><thead><tr><th class="l">Rule</th><th>Examples</th><th>vs average stock (60 days)</th><th>Same direction</th><th>Fell 30%+ in 60 days</th><th class="l">Used?</th></tr></thead><tbody>${rules.map((r) => `<tr><td class="l wrap">${esc(r.label)}<div class="nm">from: ${(r.from_cases || []).map(esc).join(", ")}</div></td><td>${r.n}</td>
        <td class="${cls(r.excess_60d_pct)}">${isNum(r.excess_60d_pct) ? pct(r.excess_60d_pct) : "–"}</td><td>${isNum(r.years_tested) ? `${r.years_same_direction} of ${r.years_tested} years` : "–"}</td>
        <td>${isNum(r.blowup_rate_pct) ? `${num(r.blowup_rate_pct, 0)}% <span class="muted">(all: ${num(r.blowup_rate_all_pct, 0)}%)</span>` : "–"}</td>
        <td class="l">${r.active ? `<span class="badge ${r.tilt < 0 ? "bad" : "good"}">${r.tilt < 0 ? "yes: lowers score" : "yes: raises score"}</span>` : `<span class="badge">info only</span>`}</td></tr>`).join("")}</tbody></table></div>
      <p class="small muted">The test only includes stocks that still trade today, so rules that buy beaten-down or hot stocks look better than they really were. That is why "raise the score" rules need stronger proof.</p></div>`;
    // events
    const types = [...new Set((H.events || []).map((e) => e.type))].sort();
    const q = HF.q.trim().toLowerCase();
    const evs = (H.events || []).filter((e) => (!HF.type || e.type === HF.type) && (!q || (e.title + " " + e.what + " " + [e.proxy, ...(e.hit || []), ...(e.helped || [])].join(" ")).toLowerCase().includes(q)));
    h += `<h2>Market events</h2><div class="filters"><select id="h-type"><option value="">All kinds of news</option>${types.map((t) => `<option ${HF.type === t ? "selected" : ""}>${esc(t)}</option>`).join("")}</select>
      <input id="h-q" type="search" placeholder="Search (e.g. tariff, NVDA, Powell)" value="${esc(HF.q)}"></div>
      <div class="tbl"><table><thead><tr><th class="l">Date</th><th class="l">What happened</th><th class="l">Kind</th><th>Move</th><th class="l">Then</th><th>1 month later</th><th>3 months later</th><th class="l">Check</th></tr></thead><tbody>${evs.map((e, i) => `<tr class="prow" data-ev="h${i}"><td class="l" data-sort="${esc(e.date)}">${esc(fmtDate(e.date))}</td><td class="l wrap"><b>${esc(e.title)}</b><div class="nm">${esc(e.proxy)}</div></td><td class="l small">${esc(e.type)}</td>
        <td class="${cls(e.move_pct)}"><b>${isNum(e.move_pct) ? pct(e.move_pct) : "–"}</b></td><td class="l small wrap">${esc(e.pattern_measured || "")}</td><td class="${cls(e.after20_pct)}">${isNum(e.after20_pct) ? pct(e.after20_pct) : "–"}</td><td class="${cls(e.after60_pct)}">${isNum(e.after60_pct) ? pct(e.after60_pct) : "–"}</td><td class="l">${checkBadge(e.check)}</td></tr>
        <tr class="pdetail" id="ev-h${i}" hidden><td colspan="8"><dl class="find small"><dt>What happened</dt><dd>${esc(e.what)}</dd><dt>Why</dt><dd>${esc(e.why)}</dd><dt>Mood</dt><dd>${esc(e.sentiment)}</dd><dt>World</dt><dd>${esc(e.global || "")}</dd>
          ${(e.reactions || []).length ? `<dt>Who moved (2 days)</dt><dd>${e.reactions.map((r) => `<a class="sym" href="${yahoo(r.symbol)}">${esc(r.symbol)}</a> <span class="${cls(r.move_pct)}">${pct(r.move_pct)}</span>${r.as_expected ? "" : ' <span class="muted">(not as expected)</span>'}`).join(", ")}${isNum(e.market_2day_pct) ? ` <span class="muted">· S&amp;P 500 ${pct(e.market_2day_pct)}</span>` : ""}</dd>` : ""}
          ${isNum(e.days_to_recover) ? `<dt>Recovery</dt><dd>back to the pre-news price after ${e.days_to_recover} trading days (worst point ${pct(e.worst_after_pct)})</dd>` : ""}
          <dt>Lesson</dt><dd><b>${esc(e.lesson)}</b></dd></dl></td></tr>`).join("")}</tbody></table></div><p class="small muted">Tap a row for the full story. Tap a heading to sort.</p>`;
    // cases
    const pats = [...new Set((H.cases || []).map((c) => c.pattern))].sort();
    const cs = (H.cases || []).filter((c) => (!HF.pat || c.pattern === HF.pat) && (!q || (c.symbol + " " + c.name + " " + c.headline).toLowerCase().includes(q)));
    h += `<h2>Stock stories: risers, fallers, reversals and comebacks</h2><div class="filters"><select id="h-pat"><option value="">All patterns</option>${pats.map((t) => `<option ${HF.pat === t ? "selected" : ""}>${esc(t)}</option>`).join("")}</select></div>
      <div class="tbl"><table><thead><tr><th class="l">Stock</th><th class="l">Period</th><th class="l">Pattern</th><th>Overall</th><th>Best point</th><th>Worst point</th><th>60 days after</th><th class="l">Check</th></tr></thead><tbody>${cs.map((c, i) => `<tr class="prow" data-ev="c${i}"><td class="l"><a class="sym" href="${yahoo(c.symbol)}">${esc(c.symbol)}</a><div class="nm">${esc(c.name)}</div></td><td class="l small" data-sort="${esc(c.start)}">${esc(fmtDate(c.start))} → ${esc(fmtDate(c.end))}</td><td class="l small">${esc(c.pattern)}</td>
        <td class="${cls(c.total_pct)}"><b>${isNum(c.total_pct) ? pct(c.total_pct, 0) : "–"}</b></td><td class="up">${isNum(c.peak_gain_pct) ? pct(c.peak_gain_pct, 0) : "–"}</td><td class="down">${isNum(c.worst_pct) ? pct(c.worst_pct, 0) : "–"}</td><td class="${cls(c.after_end_60d_pct)}">${isNum(c.after_end_60d_pct) ? pct(c.after_end_60d_pct, 0) : "–"}</td><td class="l">${checkBadge(c.check)}</td></tr>
        <tr class="pdetail" id="ev-c${i}" hidden><td colspan="8"><p><b>${esc(c.headline)}</b></p><dl class="find small"><dt>Business (fundamentals)</dt><dd>${esc(c.fundamentals)}</dd><dt>Chart (technicals)</dt><dd>${esc(c.technicals)}</dd>
          <dt>Measured at the start</dt><dd>${techLine(c.tech_start)}</dd><dt>Measured at the turn (${esc(fmtDate(c.turn_date || ""))})</dt><dd>${techLine(c.tech_turn)}</dd>
          <dt>Mood (sentiment)</dt><dd>${esc(c.sentiment)}</dd><dt>World / economy</dt><dd>${esc(c.global || "")}</dd><dt>Key events</dt><dd>${(c.catalysts || []).map(esc).join("<br>")}</dd>
          <dt>Warning signs</dt><dd>${esc(c.warning_signs)}</dd><dt>Lesson</dt><dd><b>${esc(c.lesson)}</b></dd></dl>
          <p class="small muted">Measured path: ${esc(c.pattern_measured || "")}; peak ${esc(fmtDate(c.peak_date || ""))}, low ${esc(fmtDate(c.low_date || ""))}.</p></td></tr>`).join("")}</tbody></table></div>`;
    return h;
  }

  // ------------------------------------------------------------------ track record
  function statTable(title, obj) {
    const rows = Object.entries(obj || {});
    if (!rows.length) return "";
    return `<div class="card"><h3>${esc(title)}</h3><table class="mini"><tr><th class="l"></th><th>Picks</th><th>Hit target</th><th>Avg return</th></tr>${rows.map(([k, v]) => `<tr><td class="l">${esc(k.replace(/_/g, " "))}</td><td>${v.n}</td><td>${pct(v.hit_rate * 100, 0, false)}</td><td class="${cls(v.avg_return)}">${pct(v.avg_return)}</td></tr>`).join("")}</table></div>`;
  }

  // returns by confidence band: running picks at the near-live price, finished picks at their exit
  function confidenceTable() {
    let all = [];
    try { all = allPicks().filter((r) => isNum(r.confidence) && isNum(r.chg) && (r.status === "open" || DONE.includes(r.status))); } catch (e) { return ""; }
    if (!all.length) return "";
    const fin = ((TRACK && TRACK.picks) || []).filter((p) => DONE.includes(p.status) && isNum(p.confidence));
    const bands = [["Under 40%", 0, 40], ["40-44%", 40, 45], ["45-49%", 45, 50], ["50-59%", 50, 60], ["60-79%", 60, 80], ["80% and up", 80, 101]];
    const med = (a) => { const b = a.slice().sort((x, y) => x - y); return b.length ? (b.length % 2 ? b[(b.length - 1) / 2] : (b[b.length / 2 - 1] + b[b.length / 2]) / 2) : null; };
    const rows = bands.map(([l, lo, hi]) => {
      const g = all.filter((r) => r.confidence >= lo && r.confidence < hi), f = fin.filter((p) => p.confidence >= lo && p.confidence < hi);
      const rets = g.map((r) => r.chg), ex = g.filter((r) => isNum(r.excess)).map((r) => r.excess);
      return { l, n: g.length, avg: rets.length ? rets.reduce((a, b) => a + b, 0) / rets.length : null, med: med(rets),
        prof: rets.length ? (100 * rets.filter((x) => x > 0).length) / rets.length : null, ex: ex.length ? ex.reduce((a, b) => a + b, 0) / ex.length : null,
        nf: f.length, hit: f.length ? (100 * f.filter((p) => p.status === "target").length) / f.length : null };
    }).filter((r) => r.n);
    return `<h2>Returns by confidence</h2><p class="intro">Does a higher confidence really mean better results? Every pick so far, grouped by the confidence it was given. Running picks use the near-live price.</p>
      ${info("From January 2027 the number is the share of similar picks that ended as winners in the 10-year test (before that it was an estimate that proved unreliable). If it works, higher bands should show more picks in profit. Small groups (under ~30 picks) are mostly noise.")}
      <div class="tbl"><table class="mcards"><thead><tr><th class="l">Confidence</th><th>Picks</th><th>Avg return</th><th>Median</th><th>In profit</th><th>vs market</th><th>Finished</th><th>Hit target</th></tr></thead><tbody>${rows.map((r) => `<tr>
        <td class="l c-main"><b>${esc(r.l)}</b></td><td data-l="Picks">${r.n}</td><td data-l="Avg return" class="${cls(r.avg)}">${pct(r.avg)}</td><td data-l="Median" class="${cls(r.med)}">${pct(r.med)}</td>
        <td data-l="In profit">${isNum(r.prof) ? num(r.prof, 0) + "%" : "–"}</td><td data-l="vs market" class="${cls(r.ex)}">${isNum(r.ex) ? pct(r.ex) : "–"}</td>
        <td data-l="Finished">${r.nf}</td><td data-l="Hit target">${isNum(r.hit) ? num(r.hit, 0) + "%" : "–"}</td></tr>`).join("")}</tbody></table></div>`;
  }

  // report card of every list from the weekly 10-year test
  function reportCards() {
    const L = (L10 && L10.lists) || null;
    if (!L) return "";
    const order = ["steady", "leaders", "etf", "oversold_bounce", "post_earnings_drift", "momentum_breakout", "momentum_12_1", "low_vol_defensive", "dip", "turnaround", "speculative"].filter((k) => L[k] && isNum(L[k].win_rate));
    const B = { proven: ["good", "✓ proven"], lagging: ["bad", "lagging"], mixed: ["warn", "mixed"] };
    const live = (k) => { const a = ((TRACK && TRACK.picks) || []).filter((p) => p.tab === k && DONE.includes(p.status)); return a.length ? `${a.filter((p) => p.return_pct > 0).length} of ${a.length}` : "–"; };
    return `<h2>10-year report card</h2><p class="intro">Every weekend the app replays each list week by week on ${num(L10.stocks, 0)} stocks since 2017: only what was known that evening, bought at the next day's open, 0.2% costs. Lists that lag are marked as experiments and the test portfolio ignores them. Updated ${esc(fmtDate(L10.updated))}.</p>
      <div class="tbl"><table class="mcards"><thead><tr><th class="l">List</th><th class="l">Verdict</th><th>Picks tested</th><th>Winners</th><th>When right</th><th>When wrong</th><th>Per pick</th><th>vs market</th><th>Per year</th><th>Worst year</th></tr></thead><tbody>${order.map((k) => { const t = L[k], b = B[t.status] || ["", "–"]; return `<tr>
        <td class="l c-main"><b>${esc(PICK_TABS[k] ? PICK_TABS[k][0] : t.label)}</b><div class="nm">${t.plan ? `${t.plan.trend ? "no target, held while the uptrend lasts" : `sell at ${pct(t.plan.goal * 100, 0)} / -${num(t.plan.stop * 100, 0)}%, up to 12 months`}${t.random ? `</div><div class="nm">random stocks: ${num(t.random.win_rate * 100, 0)}% winners, ${pct(t.random.avg_pct)} per pick` : ""}` : t.tab && PICK_TABS[t.tab] && !PICK_TABS[k] ? "part of " + esc(PICK_TABS[t.tab][0]) : ""}</div></td>
        <td class="l" data-l="Verdict"><span class="badge ${b[0]}">${b[1]}</span></td><td data-l="Picks tested">${num(t.picks, 0)}</td><td data-l="Winners" data-sort="${t.win_rate}"><b>${num(t.win_rate * 100, 0)}%</b></td>
        <td data-l="When right" class="up">${pct(t.avg_win_pct, 0)}</td><td data-l="When wrong" class="down">${pct(t.avg_loss_pct, 0)}</td><td data-l="Per pick" class="${cls(t.avg_pct)}">${pct(t.avg_pct)}</td>
        <td data-l="vs market" class="${cls(t.vs_market_pct)}">${pct(t.vs_market_pct)}</td><td data-l="Per year" class="${t.hold_all ? cls(t.hold_all.per_year_pct) : ""}">${t.hold_all ? `<b>${pct(t.hold_all.per_year_pct, 0)}</b>` : "–"}</td><td data-l="Worst year">${t.worst_year ? `${num(t.worst_year.win_rate * 100, 0)}%<div class="nm">${t.worst_year.year}</div>` : "–"}</td></tr>`; }).join("")}</tbody></table></div>
      ${info(`<b>How to read it.</b> A high share of winners is not the same as a high return. Leaders lose more often than they win, but the average winner makes about three times what a loser costs. Steady wins small and often, and its rare losers cost about four winners each. "vs market" compares each pick with the S&amp;P 500 (or TSX) over the same days. "Per year" is what holding every pick of a list in equal parts would have made${L.leaders && L.leaders.hold_all ? ` (S&amp;P 500: ${pct(L.leaders.hold_all.sp500_pct, 0)})` : ""}. <b>Bad times come in clusters:</b> in the worst months to buy (${L.steady && L.steady.worst_month ? esc(L.steady.worst_month.month) + `: only ${num(L.steady.worst_month.win_rate * 100, 0)}% winners` : "early 2020"}) many picks failed together.${L.steady && L.steady.random ? ` <b>Is it skill or the plan?</b> Mostly the plan: a small goal with a wide stop is reached often by almost any large stock. Randomly chosen ones win ${num(L.steady.random.win_rate * 100, 0)}% of the time with the Steady plan, the app's choices ${num(L.steady.win_rate * 100, 0)}%; per pick that is ${pct(L.steady.random.avg_pct)} against ${pct(L.steady.avg_pct)}.` : ""} ${esc(L10.limits || "")}`)}`;
  }

  // 10 years of whole accounts that follow the app's rules (weekly learning), next to simply holding the S&P 500
  function accountTable() {
    const A = L10 && L10.account;
    if (!A || !A.portfolio || !A.sp500) return "";
    const sl = A.slots || {}, worst = (v) => Object.entries(v.by_year || {}).sort((a, b) => a[1] - b[1])[0] || ["", null];
    const rows = [["portfolio", "The app's test portfolio", `${sl.leaders} Leaders + ${sl.steady} Steady`], ["steady_only", "Only Steady picks", "most winners, small gains"], ["leaders_only", "Only Leaders picks", "fewer winners, much bigger gains"],
      ["random", "Random large stocks", "no choice at all, same rules as Leaders"], ["sp500", "S&amp;P 500 fund", "simply bought and held"]].filter(([k]) => A[k]);
    const y22 = (k) => (A[k].by_year || {})["2022"];
    return `<h2>What a whole account would have made</h2><p class="intro">The app's rules replayed day by day since 2017: 20 places of equal size, a few purchases a week, 0.2% costs. Each figure is the average of ${A.draws || "several"} replays, because one single replay is partly luck.</p>
      <div class="tbl"><table class="mcards"><thead><tr><th class="l">Account</th><th>Per year</th><th>Worst drop</th><th>Worst year</th><th>Trades won</th></tr></thead><tbody>${rows.map(([k, n, sub]) => { const v = A[k], w = worst(v); return `<tr>
        <td class="l c-main"><b>${n}</b><div class="nm">${sub}</div></td><td data-l="Per year" class="${cls(v.per_year_pct)}"><b>${pct(v.per_year_pct)}</b></td><td data-l="Worst drop" class="down">${pct(v.worst_drop_pct, 0)}</td>
        <td data-l="Worst year" class="${cls(w[1])}">${pct(w[1], 0)}<div class="nm">${esc(w[0])}</div></td><td data-l="Trades won">${isNum(v.won) ? num(v.won * 100, 0) + "%" : "–"}</td></tr>`; }).join("")}</tbody></table></div>
      ${A.portfolio.quarter ? `<p class="small">In a typical quarter the app's portfolio made <b>${pct(A.portfolio.quarter.typical_pct)}</b> (S&amp;P 500 ${pct(A.sp500.quarter.typical_pct)}). <b>${num(A.portfolio.quarter.over_10 * 100, 0)}%</b> of the quarters made 10% or more, <b>${num(A.portfolio.quarter.negative * 100, 0)}%</b> lost money.</p>` : ""}
      ${info(`<b>What this means.</b> In this test the app's portfolio made ${pct(A.portfolio.per_year_pct)} a year, the S&amp;P 500 ${pct(A.sp500.per_year_pct)}. Being right often is not the same as earning the most: Steady wins most often but earns the least, because every winner is sold at a small gain. Most of the money comes from a few Leaders that were held for months, and from a few very good years${A.portfolio.by_year && A.sp500.by_year ? `: it was ahead of the S&amp;P 500 in ${Object.keys(A.portfolio.by_year).filter((y) => A.portfolio.by_year[y] > A.sp500.by_year[y]).length} of ${Object.keys(A.portfolio.by_year).length} years` : ""}. ${A.random ? `Randomly chosen large stocks with the Leaders rule made ${pct(A.random.per_year_pct)}. ` : ""}${isNum(y22("portfolio")) && isNum(y22("sp500")) ? `In the bad year 2022 the app's portfolio made ${pct(y22("portfolio"), 0)}, the S&amp;P 500 ${pct(y22("sp500"), 0)}. ` : ""}Nobody can promise that the next 10 years look like the last.`)}`;
  }

  function decadePage() {
    const M = (L10 && L10.market) || null;
    if (!M) return `<div class="card muted">The 10-year review appears after the first weekly learning run.</div>`;
    const ys = Object.keys(M.sp500_by_year || {}), S = { XLB: "Materials", XLC: "Communication", XLE: "Energy", XLF: "Financials", XLI: "Industrials", XLK: "Technology", XLP: "Staples", XLRE: "Real estate", XLU: "Utilities", XLV: "Healthcare", XLY: "Consumer cyclical" };
    const sec = (y) => Object.entries(M.sectors_by_year || {}).map(([k, v]) => [S[k] || k, v[y]]).filter((x) => isNum(x[1])).sort((a, b) => b[1] - a[1]);
    const up = M.sp500_up_share || {}, up3 = Math.round((up["3m"] || 0) * 100);
    let h = `<p class="intro">What 10 years of the market teach: how often it rises, how bad the drops get, and which sectors led. The app re-learns this every weekend from ${num(L10.stock_weeks, 0)} weekly snapshots of ${num(L10.stocks, 0)} US and Canadian stocks.</p>
      <div class="stats dstats"><div class="stat"><div class="l">S&amp;P 500 per year</div><div class="v up">${pct(M.sp500_per_year_pct)}</div><div class="sub">since 2017, dividends included</div></div>
      <div class="stat"><div class="l">S&amp;P 500 higher after</div><div class="v">${up3}%</div><div class="sub">of 3-month periods (${Math.round((up["1m"] || 0) * 100)}% of months, ${Math.round((up["12m"] || 0) * 100)}% of years)</div></div>
      <div class="stat"><div class="l">An ordinary stock</div><div class="v">${isNum(M.ordinary_stock_up_3m) ? num(M.ordinary_stock_up_3m * 100, 0) + "%" : "–"}</div><div class="sub">higher after 3 months: single stocks are close to a coin flip</div></div>
      <div class="stat"><div class="l">Drops of 10% or more</div><div class="v">${(M.drops || []).length}</div><div class="sub">about one every ${num(ys.length / Math.max(1, (M.drops || []).length), 0)}-${num(ys.length / Math.max(1, (M.drops || []).length) + 1, 0)} years</div></div></div>
      <div class="dgrid pfg"><div class="card dcard wide"><div class="dct"><b>S&amp;P 500, every year</b></div>${hbars(ys.map((y) => ({ label: y, v: M.sp500_by_year[y], text: pct(M.sp500_by_year[y]), tip: `${y}: S&P 500 ${pct(M.sp500_by_year[y])}\nNasdaq 100 ${pct((M.nasdaq_by_year || {})[y])} · TSX 60 ${pct((M.tsx_by_year || {})[y])}\naverage big stock ${pct((M.equal_weight_by_year || {})[y])}` })))}</div>
      <div class="card dcard"><div class="dct"><b>Big drops and how long they took</b></div>${(M.drops || []).map((d) => `<p class="small"><b class="down">${pct(d.drop_pct, 0)}</b> from ${esc(fmtDate(d.from))} to ${esc(fmtDate(d.low))}<br><span class="muted">${d.recovered ? "back at the old high on " + esc(fmtDate(d.recovered)) : "not back at the old high yet"}</span></p>`).join("")}</div></div>
      <div class="tbl"><table class="mcards"><thead><tr><th class="l">Year</th><th>S&amp;P 500</th><th>Nasdaq 100</th><th>TSX 60</th><th>Average big stock</th><th class="l">Best sector</th><th class="l">Worst sector</th></tr></thead><tbody>${ys.slice().reverse().map((y) => { const a = sec(y); return `<tr><td class="l c-main"><b>${y}</b></td>${[["S&amp;P 500", M.sp500_by_year], ["Nasdaq 100", M.nasdaq_by_year], ["TSX 60", M.tsx_by_year], ["Average big stock", M.equal_weight_by_year]].map(([l, v]) => `<td data-l="${l}" class="${cls((v || {})[y])}">${pct((v || {})[y])}</td>`).join("")}<td class="l" data-l="Best sector">${a.length ? `${esc(a[0][0])} <span class="${cls(a[0][1])}">${pct(a[0][1], 0)}</span>` : "–"}</td><td class="l" data-l="Worst sector">${a.length ? `${esc(a[a.length - 1][0])} <span class="${cls(a[a.length - 1][1])}">${pct(a[a.length - 1][1], 0)}</span>` : "–"}</td></tr>`; }).join("")}</tbody></table></div>`;
    return h + reportCards() + accountTable();
  }

  function trackPage() {
    const s = (TRACK && TRACK.summary) || {}, o = s.overall || {}, on = s.open_now || {};
    let h = `<p class="intro">Every pick is followed until it reaches its target, its stop or its time limit, and compared with the market over the same days.</p><div class="stats">
      <div class="stat"><div class="l">Picks being followed</div><div class="v">${s.n_open ?? 0}</div><div class="l">${isNum(on.avg_return) ? "avg so far " + pct(on.avg_return) : ""}</div></div>
      <div class="stat"><div class="l">Finished picks</div><div class="v">${s.n_closed ?? 0}</div></div>
      <div class="stat"><div class="l">Reached target</div><div class="v">${isNum(o.hit_rate) ? pct(o.hit_rate * 100, 0, false) : "–"}</div></div>
      <div class="stat"><div class="l">Compared with the market</div><div class="v ${cls(o.avg_excess)}">${isNum(o.avg_excess) ? pct(o.avg_excess) : "–"}</div><div class="l">average, finished picks</div></div></div>`;
    if (!s.n_closed) h += `<div class="card muted">No picks have finished yet. Short-term picks usually finish within 1-4 weeks.</div>`;
    h += reportCards() + accountTable() + confidenceTable();
    h += `<div class="grid">${statTable("By strategy", s.by_strategy)}${statTable("By list", s.by_tab)}${statTable("By market mood", s.by_regime)}</div>`;
    const L = DATA.learning || {};
    const w = L.weights || {}, reg = (DATA.market || {}).regime;
    if (w.strategy && w.strategy[reg]) {
      const sw = Object.entries(w.strategy[reg]).sort((a, b) => b[1] - a[1]);
      const hr = (w.hit_rate || {})[reg] || {};
      h += `<h2>What the app has learned</h2><div class="grid"><div class="card"><h3>Trust in each strategy right now</h3><p class="small muted">Market mood: <b>${esc(String(reg).replace("_", " / "))} volatility</b>. 1.0 = neutral; higher = picked more often.</p>
        <table class="mini">${sw.map(([k, v]) => `<tr><td class="l">${esc(k.replace(/_/g, " "))}</td><td><div class="bar" style="min-width:90px"><i style="width:${Math.min(100, (v / 1.8) * 100)}%"></i></div></td><td>${num(v, 2)}</td><td class="muted">${isNum(hr[k]) ? pct(hr[k] * 100, 0, false) + " success" : ""}</td></tr>`).join("")}</table></div>
        <div class="card"><h3>How it learns</h3><ul class="small">
          <li><b>Every weekend it replays all lists on 10 years of the whole market</b> (see the report card above): success rates, the Steady goal and the verdict on each list are updated, and lists that lag lose their place.</li>
          <li>Every pick, finished or still running, updates how much each strategy is trusted, separately for each market mood (rising, falling or sideways; calm or volatile). Recent results count more.</li>
          <li>A success model (${L.model ? `trained on ${num(L.model.n, 0)} examples${L.model.n_market ? `, ${num(L.model.n_market, 0)} of them from the whole market in the last 12 months` : ""}; accuracy score ${num(L.model.auc, 2)} where 0.5 = guessing` : "not trained yet"}) re-ranks candidates only once it proves better than guessing on data it never saw. ${L.model && L.model.auc < 0.55 ? "<b>Right now it does not, so it is switched off and has no influence.</b>" : ""}</li>
          <li>Strategy trust also uses what each strategy would have earned across the whole market recently, not only the app's own picks.</li>
          <li>Targets of the older lists adjust once at least 30 picks have had their full time.${Object.keys(w.reward_r || {}).length ? " Current target distances (× the risk): " + Object.entries(w.reward_r).map(([k, v]) => esc((PICK_TABS[k] || [k])[0]) + " " + num(v, 2)).join(", ") + "." : ""}</li>
          <li>It started from a ${L.backtest ? L.backtest.years + "-year" : ""} historical test so it did not begin from guesses.</li></ul>
          ${w.updated ? `<p class="small muted">Last updated ${esc(fmtDate(w.updated))}.</p>` : ""}</div></div>`;
    }
    const MK = (DATA.learning || {}).market || {};
    if (MK.missed || MK.factors) {
      const per = TR_MISS;
      const mw = (MK.missed || {})[per];
      const KIND = { picked: "✅ picked in time", picked_late: "⏰ picked late", news_jump: "📰 one-day news jump", no_setup: "↘ no setup yet", ranked_out: "🔢 ranked just outside", illiquid: "💧 too small / illiquid", data: "– not enough data" };
      h += `<h2>Learning from the whole market</h2>${info(`Besides its own picks, every scan the app studies ${num(MK.n_samples || 0, 0)} real examples from all liquid stocks over the last 12 months: what each stock looked like and what happened next. The success model and the strategy trust are trained on these too, with recent months counting more.`)}`;
      if (mw) {
        const k = mw.kinds || {};
        h += `<div class="card"><h3>Biggest gainers: did we catch them?</h3><p class="small muted">The period buttons also switch the fallers list below.</p><div class="chips">${[["week", "Last week"], ["month", "Last month"], ["quarter", "Last 3 months"]].map(([key, l]) => `<button class="chip" data-miss="${key}" aria-pressed="${key === per}">${l}</button>`).join("")}</div>
          <p class="small">Top ${mw.rows.length} gainers since ${esc(fmtDate(mw.since))}: <b>${k.picked || 0}</b> picked in time, <b>${k.picked_late || 0}</b> picked late (after most of the rise), <b>${k.news_jump || 0}</b> jumped on one surprise news day, <b>${k.no_setup || 0}</b> had no setup before rising, <b>${k.ranked_out || 0}</b> ranked just outside the list${k.illiquid ? `, <b>${k.illiquid}</b> too small to trade safely` : ""}.</p>
          <div class="tbl flat"><table><thead><tr><th class="l">Stock</th><th>Gain</th><th class="l">Picked?</th><th class="l">Why / why not</th></tr></thead><tbody>${mw.rows.map((r) => `<tr><td class="l"><a class="sym" href="${yahoo(r.symbol)}" target="_blank" rel="noopener">${esc(r.symbol)}</a><div class="nm">${esc(r.name || "")}</div></td><td class="up">${pct(r.gain_pct)}${isNum(r.gain_after_pick_pct) ? `<div class="nm">since pick: <span class="${cls(r.gain_after_pick_pct)}">${pct(r.gain_after_pick_pct)}</span></div>` : ""}</td><td class="l">${KIND[r.kind] || esc(r.kind)}</td><td class="l wrap">${esc(r.reason)}</td></tr>`).join("")}</tbody></table></div></div>`;
      }
      const lw = (MK.losers || {})[per];
      if (lw) {
        const k = lw.kinds || {};
        const LK = { picked: "❌ picked", avoided_downtrend: "✅ avoided (downtrend)", avoided_overheated: "✅ avoided (overheated)", news_drop: "📰 one-day news shock", market: "🌧 market-wide fall", no_warning: "⚠ no warning sign" };
        const avoided = (k.avoided_downtrend || 0) + (k.avoided_overheated || 0) + (k.news_drop || 0) + (k.market || 0) + (k.no_warning || 0);
        h += `<div class="card"><h3>Biggest fallers: did we avoid them?</h3>
          <p class="small">Top ${lw.rows.length} fallers since ${esc(fmtDate(lw.since))} among tradable stocks (market ${pct(lw.market_pct)}): <b>${avoided}</b> were not picked, <b>${k.picked || 0}</b> were picked${k.picked ? " (these count against the strategy that chose them)" : ""}. Of the ones not picked: ${k.avoided_downtrend || 0} were already falling, ${k.avoided_overheated || 0} were overheated, ${k.news_drop || 0} fell on one news day, ${k.market || 0} fell with the market, ${k.no_warning || 0} gave no warning.</p>
          <div class="tbl flat"><table class="mcards"><thead><tr><th class="l">Stock</th><th>Change</th><th class="l">Picked?</th><th class="l">Why it fell / why we skipped it</th></tr></thead><tbody>${lw.rows.map((r) => `<tr><td class="l c-main"><a class="sym" href="${yahoo(r.symbol)}">${esc(r.symbol)}</a><div class="nm">${esc(r.name || "")}</div></td><td class="down" data-l="Change">${pct(r.change_pct)}${isNum(r.loss_since_pick_pct) ? `<div class="nm">since pick: ${pct(r.loss_since_pick_pct)}</div>` : ""}</td><td class="l" data-l="Picked?">${LK[r.kind] || esc(r.kind)}</td><td class="l wrap c-wide" data-l="Why">${esc(r.reason)}</td></tr>`).join("")}</tbody></table></div></div>`;
      }
      const tr = (MK.factors || {}).traits || [];
      if (tr.length) h += `<div class="card"><h3>What is working in the market now</h3><p class="small muted">${esc(MK.factors.note)}</p><table class="mini"><tr><th class="l">Trait</th><th>Last 3 months</th><th>Last 12 months</th></tr>${tr.map((t) => `<tr><td class="l">${esc(t.trait)}</td><td class="${cls(t.ic_3m)}">${t.ic_3m > 0 ? "+" : ""}${num(t.ic_3m, 3)}</td><td class="${cls(t.ic_12m)}">${t.ic_12m > 0 ? "+" : ""}${num(t.ic_12m, 3)}</td></tr>`).join("")}</table></div>`;
    }
    const picks = (TRACK && TRACK.picks) || [];
    if (picks.length) h += `<h2>All picks</h2><div class="tbl"><table><thead><tr><th class="l">Picked</th><th class="l">Stock</th><th class="l">List</th><th>Entry</th><th>Now / exit</th><th>Return</th><th>vs market</th><th class="l">Status</th></tr></thead><tbody>${picks.slice(0, 300).map((p) => `<tr><td class="l">${esc(fmtDate(p.date))}</td><td class="l"><a class="sym" href="${yahoo(p.symbol)}" target="_blank" rel="noopener">${esc(p.symbol)}</a></td><td class="l">${esc((PICK_TABS[p.tab] || [p.tab])[0])}</td><td>${price(p.fill_price ?? p.entry)}</td><td>${price(p.last_price)}</td><td class="${cls(p.return_pct)}">${pct(p.return_pct)}</td><td class="${cls(p.excess_pct)}">${pct(p.excess_pct)}</td><td class="l">${p.status === "target" ? "✅ target" : p.status === "stop" ? "❌ stopped" : p.status === "expired" ? "⏱ time up" : "open"}</td></tr>`).join("")}</tbody></table></div>`;
    const bt = DATA.learning && DATA.learning.backtest;
    if (bt && bt.by_strategy) h += `<details class="card"><summary><b>Historical test</b> (${bt.n_trades} simulated trades, ${bt.years} years)</summary><p class="small muted">${esc(bt.note)}</p><table class="mini"><tr><th class="l">Strategy</th><th>Trades</th><th>Hit target</th><th>Avg return</th></tr>${Object.entries(bt.by_strategy).map(([k, v]) => `<tr><td class="l">${esc(k.replace(/_/g, " "))}</td><td>${v.n}</td><td>${pct(v.target_rate * 100, 0, false)}</td><td class="${cls(v.avg_return_pct)}">${pct(v.avg_return_pct)}</td></tr>`).join("")}</table></details>`;
    return h;
  }

  // ------------------------------------------------------------------ near-live prices
  // A GitHub job refreshes prices every ~15 minutes in market hours and publishes them to the "live" branch.
  // The page re-reads that file every minute and updates prices in place (no page reload needed).
  let LIVE = null;
  const LIVE_URL = `https://raw.githubusercontent.com/${REPO}/live/quotes.json`;
  async function refreshLive() {
    let j = null;
    try { const r = await fetch(LIVE_URL + "?t=" + Math.floor(Date.now() / 60000)); if (r.ok) j = await r.json(); } catch (e) { /* offline */ }
    if (!j || !j.quotes) return;
    const newer = !WATCH || !WATCH.as_of || String(j.as_of) > String(WATCH.as_of);
    if (!newer || (LIVE && LIVE.as_of === j.as_of)) return;
    LIVE = j;
    WATCH = { ...(WATCH || {}), as_of: j.as_of, quotes: { ...((WATCH && WATCH.quotes) || {}), ...j.quotes } };
    applyLiveToPortfolio();
    liveLabel();
    if (!["today", "dash", "picks", "mine", "app"].includes(page)) return;
    const m = $("#modal");
    if ((m && !m.hidden) || (document.activeElement && ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName))) return;
    const open = $$("tr.pdetail:not([hidden]), .more:not([hidden])").map((e) => e.id);
    const det = $$("details[open]").map((d, i) => i);
    render();
    open.forEach((id) => { const e = document.getElementById(id); if (e) e.hidden = false; });
    $$("details").forEach((d, i) => { if (det.includes(i)) d.open = true; });
  }
  // portfolio rows carry the price of the last full price check: re-value them at the live price
  function applyLiveToPortfolio() {
    const hs = (PF && PF.summary && PF.summary.holdings) || [];
    const q = (WATCH && WATCH.quotes) || {};
    const fx = q["CAD=X"] && q["CAD=X"].price ? q["CAD=X"].price : null;
    hs.forEach((h) => {
      const x = q[h.symbol];
      if (!x || !isNum(x.price) || !isNum(h.qty)) return;
      const rate = h.currency === "USD" ? (fx || (h.value_cad && h.price ? h.value_cad / (h.qty * h.price) : 1)) : 1;
      h.price = x.price; h.session = x.session;
      h.value_cad = h.qty * x.price * rate;
      h.pnl_cad = h.value_cad - (h.cost_cad || 0);
      h.pnl_pct = h.buy_price ? (x.price / h.buy_price - 1) * 100 : h.pnl_pct;
      if (isNum(x.change_pct)) h.day_change_pct = x.change_pct;
    });
  }
  function liveLabel() {
    const el = $("#livep");
    if (el && LIVE) el.innerHTML = `<span class="dot"></span>Live prices ${esc(LIVE.as_of.slice(11))}`;
  }

  // ------------------------------------------------------------------ dashboard (charts built from the data already loaded)
  const DASH = { per: "all", pf: "both", idx: "chg_21d", sec: "ret_1m" };
  const DLINES = {};
  const dchips = (key, opts) => `<div class="seg" role="group">${opts.map(([v, l]) => `<button class="chip" data-dash="${key}:${v}" aria-pressed="${DASH[key] === v}">${l}</button>`).join("")}</div>`;
  const tview = (head, rows) => rows.length ? `<details class="tview"><summary>Show as table</summary><div class="tbl flat"><table><thead><tr>${head.map((h, i) => `<th class="${i ? "" : "l"}">${h}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c, i) => `<td class="${i ? "" : "l"}">${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div></details>` : "";
  function niceTicks(mn, mx, k = 4) {
    const raw = (mx - mn) / k || 1, st = Math.pow(10, Math.floor(Math.log10(raw))), e = raw / st;
    const step = st * (e >= 7.5 ? 10 : e >= 3.5 ? 5 : e >= 1.5 ? 2 : 1), out = [];
    for (let v = Math.ceil(mn / step) * step; v <= mx + 1e-9; v += step) out.push(+v.toFixed(8));
    return out;
  }
  // horizontal bars; negatives grow left from a zero line. rows: {label, sub, v, text, tip, color}
  function hbars(rows, o = {}) {
    if (!rows.length) return `<p class="muted small">No data yet.</p>`;
    const vals = rows.map((r) => r.v).filter(isNum);
    const lo = Math.min(0, ...vals, o.min ?? 0), hi = Math.max(0, ...vals, o.max ?? 0), span = hi - lo || 1;
    const z = ((o.zero ?? 0) - lo) / span * 100;
    return `<div class="hb">${rows.map((r) => {
      const base = o.zero ?? 0, w = isNum(r.v) ? (Math.abs(r.v - base) / span) * 100 : 0, neg = r.v < base;
      const col = r.color || (neg ? "var(--bad)" : "var(--good)");
      return `<div class="hbr" data-tip="${esc(r.tip || r.label + ": " + r.text)}"><span class="hbl">${esc(r.label)}${r.sub ? `<i>${esc(r.sub)}</i>` : ""}</span><span class="hbt">${lo < base && hi > base ? `<b class="z" style="left:${z.toFixed(2)}%"></b>` : ""}<b class="hbb${neg ? " neg" : ""}" style="left:${(neg ? z - w : z).toFixed(2)}%;width:${Math.max(w, 0.6).toFixed(2)}%;background:${col}"></b></span><span class="hbv">${esc(r.text)}</span></div>`;
    }).join("")}</div>`;
  }
  // one shared y-axis; series: [{name, color, v:[...]}]; crosshair + tooltip via DLINES[id]
  function lineChart(id, labels, series, o = {}) {
    const n = labels.length;
    if (n < 2) return `<p class="muted small">Not enough data yet.</p>`;
    const W = 760, H = o.h || 250, L = 46, R = o.r ?? 112, T = 12, B = 26;
    const all = series.flatMap((s) => s.v.filter(isNum)).concat(isNum(o.ref) ? [o.ref] : []);
    let mn = Math.min(...all), mx = Math.max(...all);
    const pad = (mx - mn) * 0.08 || 1; mn -= pad; mx += pad;
    const x = (i) => L + (i / (n - 1)) * (W - L - R), y = (v) => T + (1 - (v - mn) / (mx - mn)) * (H - T - B);
    const fmt = o.fmt || ((v) => num(v, 1));
    let s = `<svg class="dchart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(o.aria || "line chart")}">`;
    for (const t of niceTicks(mn, mx)) s += `<line x1="${L}" x2="${W - R}" y1="${y(t).toFixed(1)}" y2="${y(t).toFixed(1)}" class="gl"/><text x="${L - 6}" y="${(y(t) + 4).toFixed(1)}" class="cl" text-anchor="end">${esc(fmt(t))}</text>`;
    if (isNum(o.ref)) s += `<line x1="${L}" x2="${W - R}" y1="${y(o.ref).toFixed(1)}" y2="${y(o.ref).toFixed(1)}" class="rl"/>${o.refLabel ? `<text x="${L + 4}" y="${(y(o.ref) - 5).toFixed(1)}" class="cl">${esc(o.refLabel)}</text>` : ""}`;
    let lastX = -1e9;
    (o.xticks || []).forEach(([i, t]) => { if (x(i) - lastX < 58) return; lastX = x(i); s += `<text x="${x(i).toFixed(1)}" y="${H - 7}" class="cl" text-anchor="middle">${esc(t)}</text>`; });
    const ends = [];
    series.forEach((se) => {
      const pts = se.v.map((v, i) => (isNum(v) ? `${x(i).toFixed(1)},${y(v).toFixed(1)}` : null)).filter(Boolean).join(" ");
      s += `<polyline fill="none" stroke="${se.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" points="${pts}"/>`;
      let li = se.v.length - 1; while (li > 0 && !isNum(se.v[li])) li--;
      if (isNum(se.v[li])) { ends.push({ y: y(se.v[li]), t: `${se.name} ${fmt(se.v[li])}`, c: se.color, x: x(li) }); }
    });
    if (o.endLabels !== false) {
      ends.sort((a, b) => a.y - b.y);
      for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 14) ends[i].y = ends[i - 1].y + 14;
      ends.forEach((e) => (s += `<text x="${(W - R + 8).toFixed(1)}" y="${(e.y + 4).toFixed(1)}" class="el">${esc(e.t)}</text>`));
    }
    s += `<line class="xh" x1="0" x2="0" y1="${T}" y2="${H - B}" visibility="hidden"/>`;
    series.forEach((se, k) => (s += `<circle class="xd" data-k="${k}" r="4" fill="${se.color}" visibility="hidden"/>`));
    s += `<rect class="hit" data-line="${id}" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent"/></svg>`;
    DLINES[id] = { labels, series, n, W, L, R, x, y, fmt };
    return s + (series.length > 1 ? `<div class="legend">${series.map((se) => `<b style="background:${se.color}"></b>${esc(se.name)}`).join(" ")}</div>` : "");
  }
  // returns since pick, in 5% buckets (ends collect everything beyond ±30%)
  function histogram(vals) {
    const edges = []; for (let e = -30; e <= 30; e += 5) edges.push(e);
    const bins = [{ lo: -Infinity, hi: -30 }].concat(edges.slice(0, -1).map((e, i) => ({ lo: e, hi: edges[i + 1] })), [{ lo: 30, hi: Infinity }]);
    bins.forEach((b) => (b.c = vals.filter((v) => v >= b.lo && v < b.hi).length));
    const W = 760, H = 210, L = 34, R = 8, T = 10, B = 30, mx = Math.max(1, ...bins.map((b) => b.c));
    const bw = (W - L - R) / bins.length, y = (c) => T + (1 - c / mx) * (H - T - B);
    let s = `<svg class="dchart" viewBox="0 0 ${W} ${H}" role="img" aria-label="how many running picks are up or down by how much">`;
    for (const t of niceTicks(0, mx, 3)) s += `<line x1="${L}" x2="${W - R}" y1="${y(t).toFixed(1)}" y2="${y(t).toFixed(1)}" class="gl"/><text x="${L - 6}" y="${(y(t) + 4).toFixed(1)}" class="cl" text-anchor="end">${t}</text>`;
    bins.forEach((b, i) => {
      const lab = !isFinite(b.lo) ? `below ${b.hi}%` : !isFinite(b.hi) ? `above +${b.lo}%` : `${b.lo > 0 ? "+" : ""}${b.lo}% to ${b.hi > 0 ? "+" : ""}${b.hi}%`;
      const x0 = L + i * bw + 1, h = H - B - y(b.c);
      const tip = `${lab}: ${b.c} pick${b.c === 1 ? "" : "s"}`;
      s += `<g data-tip="${esc(tip)}"><rect x="${(L + i * bw).toFixed(1)}" y="${T}" width="${bw.toFixed(1)}" height="${H - T - B}" fill="transparent"/>`;
      if (b.c) s += `<path d="M${x0.toFixed(1)},${H - B} v${-(h - 4).toFixed(1)} q0,-4 4,-4 h${(bw - 10).toFixed(1)} q4,0 4,4 v${(h - 4).toFixed(1)} z" fill="${b.hi <= 0 ? "var(--bad)" : "var(--good)"}"/>`;
      s += `</g>`;
      if (!isFinite(b.lo) || !isFinite(b.hi) || b.lo % 10 === 0) s += `<text x="${(L + i * bw + bw / 2).toFixed(1)}" y="${H - 10}" class="cl" text-anchor="middle">${!isFinite(b.lo) ? "&lt;-30" : !isFinite(b.hi) ? "&gt;+30" : (b.lo > 0 ? "+" : "") + b.lo}</text>`;
    });
    s += `<line x1="${L + 7 * bw}" x2="${L + 7 * bw}" y1="${T}" y2="${H - B}" class="rl"/>`;
    return s + `</svg><div class="legend">Return since picked, in % (each bar is a 5% range)</div>`;
  }

  // test-portfolio value as a growth index: the second C$100k pot (added later) is not counted as a gain
  function equitySeries() {
    const eh = ((PF && PF.equity_history) || []).slice();
    const each = (PF && PF.start_cash_each) || 100000;
    const sm = PF && PF.summary;
    if (sm && WATCH && WATCH.as_of && eh.length && String(WATCH.as_of) > String(eh[eh.length - 1].time)) {
      const q = WATCH.quotes || {};
      const tot = (sm.cash_cad || 0) + (sm.holdings || []).reduce((a, h) => a + (h.value_cad || 0), 0);
      if (tot > 0 && q.SPY && q["XIU.TO"]) eh.push({ time: WATCH.as_of, total_cad: tot, spy: q.SPY.price, xiu: q["XIU.TO"].price, live: true });
    }
    let idx = 100;
    return eh.map((e, i) => {
      if (i) {
        const p = eh[i - 1]; let t = e.total_cad;
        if (t - p.total_cad > each * 0.5) t -= each;
        if (p.total_cad > 0) idx *= t / p.total_cad;
      }
      return { t: e.time, pf: idx, spy: e.spy, xiu: e.xiu, live: e.live };
    });
  }
  function dashHoldings() {
    const hs = (PF && PF.summary && PF.summary.holdings) || [];
    return hs.filter((h) => DASH.pf === "both" || (DASH.pf === "mine" ? h.source !== "auto" : h.source === "auto"));
  }

  function dashPage() {
    const m = DATA.market || {}, sent = m.sentiment || {}, sm = (PF && PF.summary) || {};
    const LISTS = Object.fromEntries(Object.entries(PICK_TABS).map(([k, v]) => [k, v[0]]));
    // ---- portfolio growth
    let eq = equitySeries();
    if (DASH.per !== "all" && eq.length) {
      const last = new Date(eq[eq.length - 1].t.slice(0, 10) + "T12:00:00");
      last.setDate(last.getDate() - (DASH.per === "1w" ? 7 : 14));
      const cut = last.toISOString().slice(0, 10);
      const k = eq.findIndex((e) => e.t.slice(0, 10) >= cut);
      eq = eq.slice(Math.max(0, k - 1));
    }
    const rb = (key) => { const b = eq.length ? eq[0][key] : null; return eq.map((e) => (isNum(e[key]) && b ? (e[key] / b - 1) * 100 : null)); };
    const sPf = rb("pf"), sSpy = rb("spy"), sXiu = rb("xiu");
    const xt = []; let prevD = "";
    eq.forEach((e, i) => { const d = e.t.slice(0, 10); if (d !== prevD) { xt.push([i, fmtDate(d).replace(/, \d{4}$/, "")]); prevD = d; } });
    const eqChart = lineChart("eq", eq.map((e) => (e.live ? "Now (live) " : fmtDate(e.t.slice(0, 10)) + " " + e.t.slice(11))), [
      { name: "Test portfolio", color: "var(--s1)", v: sPf }, { name: "S&P 500", color: "var(--s2)", v: sSpy }, { name: "TSX 60", color: "var(--s3)", v: sXiu }],
      { xticks: xt, ref: 0, fmt: (v) => pct(v, 1), aria: "test portfolio growth compared with the S&P 500 and TSX" });
    const lastOf = (a) => { for (let i = a.length - 1; i >= 0; i--) if (isNum(a[i])) return a[i]; return null; };
    const pfRet = lastOf(sPf), spyRet = lastOf(sSpy), xiuRet = lastOf(sXiu);

    // ---- holdings
    const hs = dashHoldings();
    const cash = DASH.pf === "both" ? sm.cash_cad : DASH.pf === "mine" ? sm.cash_manual : sm.cash_auto;
    const invested = hs.reduce((a, h) => a + (h.value_cad || 0), 0);
    const total = invested + (cash || 0);
    const pnl = hs.reduce((a, h) => a + (h.pnl_cad || 0), 0);
    const hsSorted = hs.slice().sort((a, b) => (b.pnl_pct || 0) - (a.pnl_pct || 0));
    const holdBars = hbars(hsSorted.map((h) => ({ label: h.symbol, sub: h.source === "auto" ? (LISTS[h.tab] || h.tab || "") : "mine", v: h.pnl_pct, text: pct(h.pnl_pct),
      tip: `${h.symbol}: ${pct(h.pnl_pct)} (${cadSigned(h.pnl_cad)})\nbought ${fmtDate(h.buy_time)} at ${price(h.buy_price)}\nnow ${price(h.price)} · today ${pct(h.day_change_pct)}` })));
    const byList = {};
    hs.forEach((h) => { const k = h.source === "auto" ? (LISTS[h.tab] || h.tab || "Other") : "Added by you"; byList[k] = (byList[k] || 0) + (h.value_cad || 0); });
    if (cash > 0) byList.Cash = cash;
    const alloc = Object.entries(byList).sort((a, b) => b[1] - a[1]);
    const allocBars = hbars(alloc.map(([k, v]) => ({ label: k, v: (v / (total || 1)) * 100, text: `${num((v / (total || 1)) * 100, 0)}%`, color: k === "Cash" ? "var(--muted)" : "var(--s1)",
      tip: `${k}: ${cad(v)} (${num((v / (total || 1)) * 100, 1)}% of the money)` })));

    // ---- picks
    const picks = allPicks().filter((r) => r.status === "open" && isNum(r.chg) && r.chg > -100);
    const inProfit = picks.filter((r) => r.chg > 0).length;
    const avg = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : null);
    const med = (a) => { if (!a.length) return null; const s = a.slice().sort((x, y) => x - y), k = s.length >> 1; return s.length % 2 ? s[k] : (s[k - 1] + s[k]) / 2; };
    const chgs = picks.map((r) => r.chg);
    const byTab = {};
    picks.forEach((r) => (byTab[r.tab] = byTab[r.tab] || []).push(r.chg));
    const tabRows = Object.entries(byTab).map(([k, a]) => ({ k, n: a.length, avg: avg(a), med: med(a), win: a.filter((v) => v > 0).length / a.length * 100 })).sort((a, b) => b.avg - a.avg);
    const tabBars = hbars(tabRows.map((t) => ({ label: LISTS[t.k] || t.k, sub: `${t.n} picks`, v: t.avg, text: pct(t.avg),
      tip: `${LISTS[t.k] || t.k}: average ${pct(t.avg)}, middle pick ${pct(t.med)}\n${num(t.win, 0)}% of ${t.n} picks are in profit` })));
    const tsum = (TRACK && TRACK.summary) || {}, ov = tsum.overall || {}, oc = tsum.outcomes || {};
    const OUT = [["hit_target", "✓ Hit target", "var(--good)"], ["gained", "↗ Gained (time ran out)", "var(--good)"], ["flat", "→ No real movement", "var(--muted)"], ["small_loss", "↘ Small loss (up to 8%)", "var(--warn)"], ["big_loss", "✗ Big loss (over 8%)", "var(--bad)"]];
    const ocN = Object.values(oc).reduce((a, b) => a + b, 0), ocTot = ocN || 1;
    const known = OUT.map((o) => o[0]);
    const outRows = OUT.filter((o) => oc[o[0]]).map(([k, l, c]) => ({ label: l, v: oc[k] / ocTot * 100, text: `${oc[k]}`, color: c, tip: `${l}: ${oc[k]} of ${ocTot} finished picks (${num(oc[k] / ocTot * 100, 0)}%)` }))
      .concat(Object.entries(oc).filter(([k]) => !known.includes(k)).map(([k, v]) => ({ label: k.replace(/_/g, " "), v: v / ocTot * 100, text: `${v}`, color: "var(--muted)" })));

    // ---- market
    const STOCKIDX = ["SPY", "QQQ", "IWM", "^GSPTSE", "^STOXX50E", "^GDAXI", "^FTSE", "^N225", "^HSI", "000001.SS"];
    const OTHER = { "DX-Y.NYB": "US dollar", "CAD=X": "US$ vs C$", "CL=F": "Oil (WTI)", "GC=F": "Gold", "HG=F": "Copper", "NG=F": "Natural gas", TLT: "Long US bonds (TLT)", HYG: "High-yield bonds (HYG)" };
    const mrow = (r, name) => ({ label: name || r.name.replace(/ \((?!TLT|HYG).+\)$/, ""), sub: r.above_200d ? "above 200-day avg" : "below 200-day avg", v: r[DASH.idx], text: pct(r[DASH.idx]),
      tip: `${name || r.name}: 1 day ${pct(r.chg_1d)} · 1 week ${pct(r.chg_5d)} · 1 month ${pct(r.chg_21d)}` });
    const rowsBy = Object.fromEntries((m.rows || []).filter((r) => isNum(r[DASH.idx])).map((r) => [r.symbol, r]));
    const idxBars = hbars(STOCKIDX.filter((k) => rowsBy[k]).map((k) => mrow(rowsBy[k])));
    const othBars = hbars(Object.keys(OTHER).filter((k) => rowsBy[k]).map((k) => mrow(rowsBy[k], OTHER[k])));
    const secs = ((m.sectors && m.sectors.sectors) || []).filter((r) => isNum(r[DASH.sec]));
    const secBars = (mk) => hbars(secs.filter((r) => r.market === mk).sort((a, b) => b[DASH.sec] - a[DASH.sec]).map((r) => ({ label: r.sector, sub: r.above_200dma ? "" : "below 200-day", v: r[DASH.sec], text: pct(r[DASH.sec]),
      tip: `${r.sector} (${r.etf}): 1 month ${pct(r.ret_1m)} · 3 months ${pct(r.ret_3m)} · 6 months ${pct(r.ret_6m)}` })));
    const br = m.breadth || {};
    const bh = (br.pct_above_50dma_history || []).slice();
    while (bh.length && !bh[bh.length - 1]) bh.pop();
    const bLab = bh.map((_, i) => (i === bh.length - 1 ? "latest scan" : `${bh.length - 1 - i} trading days before`));
    const breadthChart = lineChart("br", bLab, [{ name: "Stocks above 50-day avg", color: "var(--s1)", v: bh.map((v) => v * 100) }],
      { h: 200, r: 16, ref: 50, refLabel: "half of all stocks", fmt: (v) => num(v, 0) + "%", endLabels: false, xticks: [[0, `${bh.length} days ago`], [bh.length - 1, "latest"]], aria: "share of stocks above their 50-day average" });
    const sc = sent.components || {};
    const sentBars = hbars(Object.entries(sc).map(([k, v]) => ({ label: k.replace(/ \(.+\)$/, ""), sub: (k.match(/\((.+)\)/) || [])[1] || "", v, text: `${v}`, color: v >= 50 ? "var(--s1)" : "var(--s2)",
      tip: `${k}: ${v} of 100 (${v >= 55 ? "greed" : v <= 45 ? "fear" : "neutral"})` })), { zero: 50, min: 0, max: 100 });
    const th = (THEMES && THEMES.themes) || [];
    const themeBars = hbars(th.filter((t) => isNum(t.rs_1m_pct)).sort((a, b) => b.rs_1m_pct - a.rs_1m_pct).map((t) => ({ label: t.theme, sub: t.status, v: t.rs_1m_pct, text: pct(t.rs_1m_pct),
      tip: `${t.theme}: ${t.status}\n1 month vs market ${pct(t.rs_1m_pct)} · 3 months ${pct(t.rs_3m_pct)}\n${isNum(t.breadth_pct) ? t.breadth_pct + "% of its stocks rising" : ""}` })));

    const tile = (l, v, s, c = "") => `<div class="stat"><div class="l">${l}</div><div class="v ${c}">${v}</div>${s ? `<div class="sub">${s}</div>` : ""}</div>`;
    const rc = m.risk_level === "high" ? "down" : m.risk_level === "elevated" ? "" : "up";
    const asOf = WATCH && WATCH.as_of ? `prices ${esc(fmtDate(WATCH.as_of))} ${esc(String(WATCH.as_of).slice(11))}` : "";
    const sect = (t, sub) => `<h2 class="dh">${t}${sub ? ` <span class="sub">${sub}</span>` : ""}</h2>`;
    const card = (t, body, extra = "", c = "") => `<div class="card dcard ${c}"><div class="dct"><b>${t}</b>${extra}</div>${body}</div>`;

    return `<p class="intro">A one-page summary of the market, the two portfolios and all picks, in charts. Hover over (or tap) any bar or line to see the numbers. ${asOf ? `<span class="muted">Using ${asOf}.</span>` : ""}</p>
      <div class="stats dstats">
        ${tile("Test portfolio", pct(pfRet), `S&amp;P 500 ${pct(spyRet)} · TSX ${pct(xiuRet)} <span class="muted">(${DASH.per === "all" ? "since start" : DASH.per === "1w" ? "last week" : "last 2 weeks"})</span>`, cls(pfRet))}
        ${tile("Money in both portfolios", cad((sm.cash_cad || 0) + (sm.holdings || []).reduce((a, h) => a + (h.value_cad || 0), 0)), `${(sm.holdings || []).length} holdings · cash ${cad(sm.cash_cad)}`)}
        ${tile("Running picks in profit", picks.length ? num(inProfit / picks.length * 100, 0) + "%" : "–", `${inProfit} of ${picks.length} · average ${pct(avg(chgs))}`, cls(avg(chgs)))}
        ${tile("Finished picks: winners", isNum(ov.win_rate) ? num(ov.win_rate * 100, 0) + "%" : "–", `${ov.n || 0} finished · average ${pct(ov.avg_return)}`, cls(ov.avg_return))}
        ${tile("Market risk", `${esc(m.risk_level || "–")} <small>${isNum(m.risk_score) ? num(m.risk_score, 0) + "/100" : ""}</small>`, `${esc((m.trend || "") + " trend")} · VIX ${num(m.vix, 1)}`, rc)}
        ${tile("Fear &amp; greed", `${isNum(sent.score) ? sent.score : "–"} <small>${esc(sent.label || "")}</small>`, `breadth: ${isNum(br.pct_above_50dma) ? num(br.pct_above_50dma * 100, 0) + "%" : "–"} of stocks above 50-day avg`)}
      </div>

      ${sect("Portfolio")}
      <div class="filters dfil"><span class="sub">Show:</span>${dchips("pf", [["both", "Both portfolios"], ["mine", "My portfolio"], ["app", "App's test portfolio"]])}</div>
      <div class="dgrid pfg">
        ${card("Growth of the portfolios vs the market", eqChart + `<p class="muted small">Both portfolios together, as % gain since the first day shown. The second C$100,000 pot (added Dec 21) is not counted as a gain. The S&amp;P 500 is in US$, the TSX in C$. This chart is always both portfolios.</p>` +
          tview(["Time", "Portfolio", "S&amp;P 500", "TSX 60"], eq.map((e, i) => [esc(e.live ? "Now (live)" : e.t), pct(sPf[i], 2), pct(sSpy[i], 2), pct(sXiu[i], 2)]).reverse()), dchips("per", [["1w", "1 week"], ["2w", "2 weeks"], ["all", "All"]]), "wide")}
        ${card(`Gain or loss of each holding <span class="sub">${hs.length} holdings · ${cadSigned(pnl)}</span>`, holdBars, "", "tall")}
        ${card(`Where the money is <span class="sub">${cad(total)}</span>`, allocBars + tview(["Part", "Value", "Share"], alloc.map(([k, v]) => [esc(k), cad(v), num((v / (total || 1)) * 100, 1) + "%"])), "", "wide")}
      </div>
      <div class="tbl"><table class="mcards"><thead><tr><th class="l">Holding</th><th class="l">Portfolio</th><th class="l">Bought on</th><th>Value</th><th>Gain C$</th><th>Gain %</th><th>Today</th><th>vs market</th></tr></thead><tbody>${hsSorted.map((h) => `<tr>
        <td class="l" data-l="Holding"><a class="sym" href="#" data-an="${esc(h.symbol)}">${esc(h.symbol)}</a></td>
        <td class="l" data-l="Portfolio">${h.source === "auto" ? "App · " + esc(LISTS[h.tab] || h.tab || "") : "Mine"}</td>
        <td class="l" data-l="Bought on" data-sort="${esc(h.buy_time || "")}">${esc(fmtDate(h.buy_time))}</td>
        <td data-l="Value" data-sort="${h.value_cad || 0}">${cad(h.value_cad)}</td>
        <td data-l="Gain C$" class="${cls(h.pnl_cad)}" data-sort="${h.pnl_cad || 0}">${cadSigned(h.pnl_cad)}</td>
        <td data-l="Gain %" class="${cls(h.pnl_pct)}" data-sort="${h.pnl_pct || 0}"><b>${pct(h.pnl_pct)}</b></td>
        <td data-l="Today" class="${cls(h.day_change_pct)}" data-sort="${h.day_change_pct || 0}">${pct(h.day_change_pct)}</td>
        <td data-l="vs market" class="${cls(h.excess_pct)}" data-sort="${h.excess_pct ?? ""}">${pct(h.excess_pct)}</td></tr>`).join("")}</tbody></table></div>

      ${sect("Picks", `${picks.length} running · ${ov.n || 0} finished`)}
      <div class="dgrid">
        ${card("How the running picks are doing", histogram(chgs) + `<p class="muted small">Middle pick ${pct(med(chgs))} · average ${pct(avg(chgs))} · best ${pct(Math.max(...chgs))} · worst ${pct(Math.min(...chgs))}</p>`)}
        ${card("Average return by list (running picks)", tabBars + tview(["List", "Picks", "Average", "Middle pick", "In profit"], tabRows.map((t) => [esc(LISTS[t.k] || t.k), t.n, `<span class="${cls(t.avg)}">${pct(t.avg)}</span>`, `<span class="${cls(t.med)}">${pct(t.med)}</span>`, num(t.win, 0) + "%"])))}
        ${card(`How finished picks ended <span class="sub">${ocN} picks</span>`, hbars(outRows) + `<p class="muted small">Bar length = share of all finished picks; the number is how many.</p>`)}
      </div>

      ${sect("Market", m.as_of ? "as of " + esc(fmtDate(m.as_of)) : "")}
      <div class="dgrid">
        ${card("Stock markets", idxBars, dchips("idx", [["chg_1d", "1 day"], ["chg_5d", "1 week"], ["chg_21d", "1 month"]]))}
        ${card("Commodities, dollar &amp; bonds", othBars + `<p class="muted small">Same period as the stock markets card.</p>`)}
        ${card("Market mood: fear &amp; greed parts", sentBars + `<p class="muted small">50 = neutral. Right of the line (blue) = greed, left (orange) = fear. Overall: <b>${isNum(sent.score) ? sent.score : "–"} ${esc(sent.label || "")}</b>.</p>`)}
      </div>
      <div class="dgrid">
        ${card("How many stocks are rising (breadth)", breadthChart + `<p class="muted small">Share of ${num(br.n, 0)} US &amp; Canadian stocks above their 50-day average. Above 50% = most stocks are in uptrends. Now ${isNum(br.pct_above_50dma) ? num(br.pct_above_50dma * 100, 0) + "%" : "–"}; ${num(br.new_highs, 0)} new highs vs ${num(br.new_lows, 0)} new lows.</p>`)}
        ${card("US sectors", secBars("US"), dchips("sec", [["ret_1m", "1 month"], ["ret_3m", "3 months"], ["ret_6m", "6 months"]]))}
        ${card("Canadian sectors", secBars("CA") + `<p class="muted small">Same period as US sectors.</p>`)}
      </div>
      ${th.length ? `<div class="dgrid one">${card("Themes: how they did vs the market (last month)", themeBars + `<p class="muted small">The small text under each name is its status on the theme radar (Market → Themes).</p>`)}</div>` : ""}
      <div class="tbl"><table class="mcards"><thead><tr><th class="l">Sector</th><th class="l">Market</th><th>1 month</th><th>3 months</th><th>6 months</th><th class="l">200-day avg</th></tr></thead><tbody>${secs.slice().sort((a, b) => b.ret_3m - a.ret_3m).map((r) => `<tr>
        <td class="l" data-l="Sector"><b>${esc(r.sector)}</b> <span class="muted small">${esc(r.etf)}</span></td><td class="l" data-l="Market">${r.market === "CA" ? "Canada" : "US"}</td>
        <td data-l="1 month" class="${cls(r.ret_1m)}" data-sort="${r.ret_1m}">${pct(r.ret_1m)}</td><td data-l="3 months" class="${cls(r.ret_3m)}" data-sort="${r.ret_3m}">${pct(r.ret_3m)}</td>
        <td data-l="6 months" class="${cls(r.ret_6m)}" data-sort="${r.ret_6m}">${pct(r.ret_6m)}</td><td class="l" data-l="200-day avg">${r.above_200dma ? "above ✓" : "below ✗"}</td></tr>`).join("")}</tbody></table></div>`;
  }

  // tooltip + crosshair for every dashboard chart (one listener for the whole page)
  function setupTips() {
    const tip = document.createElement("div");
    tip.id = "tip"; tip.hidden = true; document.body.appendChild(tip);
    const place = (e) => {
      const w = tip.offsetWidth, h = tip.offsetHeight;
      let x = e.clientX + 14, y = e.clientY + 14;
      if (x + w > innerWidth - 8) x = e.clientX - w - 14;
      if (y + h > innerHeight - 8) y = e.clientY - h - 14;
      tip.style.left = Math.max(4, x) + "px"; tip.style.top = Math.max(4, y) + "px";
    };
    const hideLine = (svg) => { if (!svg) return; $$(".xh,.xd", svg).forEach((el) => el.setAttribute("visibility", "hidden")); };
    let lastSvg = null;
    const onMove = (e) => {
      const hit = e.target.closest && e.target.closest("rect.hit[data-line]");
      if (hit) {
        const d = DLINES[hit.dataset.line], svg = hit.ownerSVGElement;
        if (!d) return;
        const bb = svg.getBoundingClientRect(), sx = ((e.clientX - bb.left) / bb.width) * d.W;
        const i = Math.max(0, Math.min(d.n - 1, Math.round(((sx - d.L) / (d.W - d.L - d.R)) * (d.n - 1))));
        const xh = $(".xh", svg); xh.setAttribute("x1", d.x(i)); xh.setAttribute("x2", d.x(i)); xh.setAttribute("visibility", "visible");
        d.series.forEach((se, k) => { const c = $(`.xd[data-k="${k}"]`, svg), v = se.v[i]; if (!isNum(v)) { c.setAttribute("visibility", "hidden"); return; } c.setAttribute("cx", d.x(i)); c.setAttribute("cy", d.y(v)); c.setAttribute("visibility", "visible"); });
        tip.innerHTML = `<b>${esc(d.labels[i])}</b>` + d.series.map((se) => `<div><i style="background:${se.color}"></i>${esc(se.name)} <b>${isNum(se.v[i]) ? esc(d.fmt(se.v[i])) : "–"}</b></div>`).join("");
        tip.hidden = false; place(e); lastSvg = svg; return;
      }
      if (lastSvg) { hideLine(lastSvg); lastSvg = null; }
      const t = e.target.closest && e.target.closest("[data-tip]");
      if (t && $("#main").contains(t)) { tip.textContent = t.dataset.tip; tip.hidden = false; place(e); } else tip.hidden = true;
    };
    document.addEventListener("pointermove", onMove);
    document.addEventListener("pointerdown", onMove);
    document.addEventListener("scroll", () => { tip.hidden = true; }, { passive: true });
  }

  // ------------------------------------------------------------------ shell
  function render() {
    const fn = { dash: dashPage, analyze: analyzePage, admin: adminPage, today: todayPage, picks: picksPage, done: donePage, mine: minePage, app: appPage, market: marketPage, decade: decadePage, themes: themesPage, history: historyPage, track: trackPage }[page] || todayPage;
    const grp = GROUPS.find((g) => g[0] === groupOf(page));
    const sub = grp[2].length > 1 ? `<div class="subnav" role="tablist">${grp[2].map(([k, l]) => `<button role="tab" data-go="${k}" aria-selected="${k === page}">${l}</button>`).join("")}</div>` : "";
    $("#main").innerHTML = sub + fn();
    $$("#tabs button").forEach((b) => b.setAttribute("aria-selected", b.dataset.g === grp[0] ? "true" : "false"));
    $$("[data-go]").forEach((b) => (b.onclick = (e) => { e.preventDefault(); go(b.dataset.go); }));
    $$("[data-pt]").forEach((b) => {
      b.onclick = () => { F.list = b.dataset.pt; save(); render(); };
      if (b.dataset.pt === F.list && page === "picks" && b.scrollIntoView) b.scrollIntoView({ block: "nearest", inline: "center" });
    });
    const bind = (id, key, ev = "change") => { const el = $(id); if (el) el.addEventListener(ev, () => { F[key] = el.type === "checkbox" ? el.checked : el.value; save(); render(); const again = $(id); if (again && ev === "input") { again.focus(); again.setSelectionRange && again.type === "search" && again.setSelectionRange(again.value.length, again.value.length); } }); };
    bind("#f-sort", "sort"); bind("#f-date", "date"); bind("#f-q", "q", "input"); bind("#f-pmin", "pmin"); bind("#f-pmax", "pmax"); bind("#f-cmin", "cmin"); bind("#f-umin", "umin"); bind("#f-done", "done");
    $$("[data-dash]").forEach((b) => (b.onclick = () => { const [k, v] = b.dataset.dash.split(":"); DASH[k] = v; render(); }));
    $$("[data-per]").forEach((b) => (b.onclick = () => { DF.period = b.dataset.per; render(); }));
    $$("tr[data-ev]").forEach((tr) => (tr.onclick = () => { const d = document.getElementById("ev-" + tr.dataset.ev); if (d) d.hidden = !d.hidden; }));
    $$("[data-miss]").forEach((b) => (b.onclick = () => { TR_MISS = b.dataset.miss; render(); }));
    const hbind = (id, key, ev) => { const el = $(id); if (el) el.addEventListener(ev, () => { HF[key] = el.value; render(); const again = $(id); if (again && ev === "input") { again.focus(); again.setSelectionRange && again.setSelectionRange(again.value.length, again.value.length); } }); };
    hbind("#h-type", "type", "change"); hbind("#h-pat", "pat", "change"); hbind("#h-q", "q", "input");
    const dl = $("#df-list"); if (dl) dl.onchange = () => { DF.list = dl.value; render(); };
    const ds = $("#df-sort"); if (ds) ds.onchange = () => { DF.sort = ds.value; render(); };
    const rs = $("#f-reset"); if (rs) rs.onclick = () => { F = { ...F_DEFAULT }; save(); render(); };
    $$("tr.prow[data-row]").forEach((tr) => (tr.onclick = (e) => {
      if (e.target.closest("a") || e.target.closest("button")) return;
      const d = $("#d-" + tr.dataset.row.split(":")[1]);
      if (d) d.hidden = !d.hidden;
    }));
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
    makeSortable();
    const ango = $("#an-go"), ansym = $("#an-sym");
    if (ango) { ango.onclick = () => startAnalysis(ansym.value); ansym.onkeydown = (e) => { if (e.key === "Enter") startAnalysis(ansym.value); }; }
    $$("[data-an]").forEach((b) => (b.onclick = () => openAnalysis(b.dataset.an)));
    const anadd = $("#an-add"); if (anadd && AN.data) anadd.onclick = () => { const p = (AN.data.plans || [])[0] || {}; tradeDialog("buy", { symbol: AN.data.symbol, name: AN.data.name, currency: AN.data.currency, entry: AN.data.price, target: p.target, stop: p.stop }); };
    const adc = $("#ad-conn"); if (adc) adc.onclick = () => setupDialog(() => { ADM.settings = null; render(); });
    const ads = $("#ad-save"); if (ads) ads.onclick = adminSave;
    const adr = $("#ad-refresh"); if (adr) adr.onclick = () => { ADM.runs = null; render(); adminLoad(); };
    $$("[data-run]").forEach((b) => (b.onclick = () => {
      const k = b.dataset.run;
      if (k === "scan") adminRun("scan.yml", { force_backtest: "false" }, "Full market scan");
      if (k === "learn") adminRun("learn.yml", {}, "10-year learning");
      if (k === "backtest") adminRun("scan.yml", { force_backtest: "true" }, "Full scan + history test");
      if (k === "watch") adminRun("watch.yml", {}, "Price check");
      if (k === "publish") adminRun("deploy.yml", {}, "Republish");
    }));
    const t = $("#tsetup"); if (t) t.onclick = () => setupDialog();
  }
  // ------------------------------------------------------------------ in-app stock page
  let BENCHDATA = null;
  const DETAIL_CACHE = {};
  async function getJSON(url) { try { const r = await fetch(url + "?t=" + Math.floor(Date.now() / 60000)); return r.ok ? await r.json() : null; } catch (e) { return null; } }

  function contextFor(sym) {
    const ctx = { sym };
    for (const [tab, rows] of Object.entries(DATA.tabs || {})) for (const r of rows) if (r.symbol === sym && !ctx.row) ctx.row = { ...r, tab };
    let picks = [];
    try { picks = allPicks().filter((p) => p.symbol === sym); } catch (e) { /* ignore */ }
    ctx.pick = picks.find((p) => p.status === "open" && p.tab !== "dip") || picks.find((p) => p.status === "open") || picks[0] || null;
    const hold = ((PF && PF.summary && PF.summary.holdings) || []).filter((h) => h.symbol === sym);
    ctx.mine = hold.find((h) => h.source !== "auto") || null;
    ctx.app = hold.find((h) => h.source === "auto") || null;
    if (AN.data && AN.data.symbol === sym) ctx.analysis = AN.data;
    return ctx;
  }

  function seriesAt(ser, date) {          // first close on/after date
    if (!ser) return null;
    const i = ser.dates.findIndex((d) => d >= date);
    return i < 0 ? null : ser.close[i];
  }
  const last = (ser) => (ser && ser.close.length ? ser.close[ser.close.length - 1] : null);

  // same rule as the app's test portfolio: break-even after +1R, then 1.5R below the highest price after +2R
  function trailFor(entry, stop0, high) {
    if (!isNum(entry) || !isNum(stop0) || !isNum(high) || entry <= stop0) return [stop0, null];
    const R = entry - stop0;
    let st = stop0, note = null;
    if (high >= entry + R) { st = Math.max(st, entry); note = "break-even: the price has been 1× the risk above entry"; }
    if (high >= entry + 2 * R && high - 1.5 * R > st) { st = high - 1.5 * R; note = "trailing: 1.5× the risk below the highest price since entry"; }
    return [st, note];
  }
  function highSince(det, d) {
    if (!det || !d) return null;
    const v = det.close.filter((_, i) => det.dates[i] >= d);
    return v.length ? Math.max(...v) : null;
  }

  function livePx(sym, det) {
    const q = WATCH && WATCH.quotes && WATCH.quotes[sym];
    const dlast = det ? last(det) : null, dday = det ? String(det.updated || "").slice(0, 10) : "";
    if (q && isNum(q.price) && (!dday || String(q.time || "").slice(0, 10) >= dday))
      return { price: q.price, when: `${fmtDate(q.time)} ${String(q.time || "").slice(11)}${q.session && q.session !== "regular" ? " · " + q.session : ""}` };
    return { price: dlast, when: det ? `${fmtDate(det.updated)} close` : "" };
  }
  // a Dip & Reversal stock that has not reached "Buy signal" yet is a watch-list idea, not a buy
  function dipStage(ctx) {
    const p = ctx.pick;
    if (p && DONE.includes(p.status)) return null;
    return (ctx.row && ctx.row.tab === "dip" && ctx.row.stage) || (p && p.tab === "dip" && p.status !== "open" ? p.status : null);
  }
  function advice(ctx, det) {
    const p = ctx.pick, t = (det && det.tech) || {};
    const lp = livePx(ctx.sym, det).price, now = isNum(lp) ? lp : p && p.now;
    const own = ctx.mine || ctx.app;
    const entry = own ? own.buy_price : p && p.entry, target = (p && p.target) || (own && own.target), stop = (p && p.stop) || (own && own.stop);
    if (p && DONE.includes(p.status)) return ["", "This pick is finished (" + ({ target: "reached its target", stop: "hit its stop", expired: "its holding period ended", sold: "sold because its uptrend ended" }[p.status]) + "). It is no longer an active idea."];
    if ((rides(p) || rides(own)) && isNum(now)) {                 // Leaders: no target, hold as long as the uptrend lasts
      const line = isNum(stop) ? stop : t.sma200, above = isNum(line) && line > 0 ? (now / line - 1) * 100 : null, gain = isNum(entry) ? (now / entry - 1) * 100 : null;
      const lead = own && isNum(gain) ? `You are ${gain >= 0 ? "up" : "down"} ${pct(Math.abs(gain), 1, false)} since buying. ` : "";
      const rule = `Sell only when a week closes below the 200-day average${isNum(line) ? ` (now ${price(line)})` : ""}.`;
      if (above !== null && above < 0) return ["warn", `${lead}The price is below its 200-day average (${price(line)}): the uptrend is breaking. If the week closes below that line, the plan says sell at the next open.`];
      if (p && p.waiting && !own) return ["good", `Picked after the last close, so it is bought at the next market open. No fixed target: hold as long as the uptrend lasts. ${rule}`];
      return ["good", `${lead}${own ? "Hold" : "Its uptrend is intact"}${above !== null ? `: the price is ${pct(above, 0, false)} above its 200-day average` : ""}. ${rule} Be patient with winners: in the 10-year test they were held for about 11 months, and a few big ones made most of the money.`];
    }
    if (isNum(now) && isNum(entry) && (!isNum(target) || !isNum(stop))) {
      const chg = (now / entry - 1) * 100, up = t.dist_sma50 > 0 && t.dist_sma200 > 0, down = t.dist_sma50 < 0 && t.dist_sma200 < 0;
      const lead = own ? `You are ${chg >= 0 ? "up" : "down"} ${pct(Math.abs(chg), 1, false)} since buying.` : "";
      if (up) return ["good", `${lead} Hold: the uptrend is intact (above its 50- and 200-day averages)${isNum(t.sma50) ? `. A close below the 50-day average (~${price(t.sma50)}) would be a first warning sign` : ""}.`];
      if (down) return ["warn", `${lead} The trend is down (below its 50- and 200-day averages). Review whether you still want to hold; consider setting a stop${isNum(t.support20) ? ` below recent support (~${price(t.support20)})` : ""}.`];
      return ["", `${lead} Mixed trend: ${t.dist_sma200 > 0 ? "long-term uptrend with a short-term dip" : "trying to recover"}. Holding is reasonable; watch the 200-day average${isNum(t.sma200) ? ` (~${price(t.sma200)})` : ""}.`];
    }
    if (!isNum(now) || !isNum(entry) || !isNum(target) || !isNum(stop)) return ["", "No active plan for this stock."];
    const R = entry - stop, gainR = R > 0 ? (now - entry) / R : 0, chg = (now / entry - 1) * 100;
    const today = new Date().toISOString().slice(0, 10);
    const tb = p && p.tab, patient = (own && own.exit_rule === "plan") || tb === "steady" || tb === "leaders";
    if (p && p.waiting && !own) {
      const g = (target / entry - 1) * 100, l = (1 - stop / entry) * 100;
      return ["good", `Picked after the last close, so it is bought at the next market open. Measure the plan from the price you pay: sell at ${pct(g, 0)}, stop at -${num(l, 0)}%${patient ? ", and be patient: most picks need days to a few months" : ""}.`];
    }
    if (patient && now < target && now > stop) {
      const late = p && p.until && p.until < today;
      if (late) return ["warn", "The plan's 12 months are over without reaching the goal. Sell and use the money for a new pick."];
      if (!own && now > entry * 1.05) return ["warn", `The price is already ${pct(chg)} above the buying price, so much of the plan's gain is gone. Look for a fresher pick.`];
      if (!own && Math.abs(chg) <= 3) return ["good", `Still buyable: the price is close to the plan's buying price (${price(entry)}). Sell at ${price(target)}, stop at ${price(stop)}, and be patient: most picks need days to a few months.`];
      return [chg >= 0 ? "good" : "", `Hold (${pct(chg)} so far). The tested plan is simple: sell at ${price(target)}, at ${price(stop)}, or after 12 months. ${chg < -5 ? "Dips like this are normal: selling early turned many later winners into losses in the 10-year test." : "No need to act before that."}`];
    }
    if (now >= target) return ["good", `Target reached (${price(target)}): the plan says sell${own ? ` and take the ${pct(chg)} gain` : ""}.`];
    if (now >= target * 0.98) return ["good", `Almost at the target (${price(target)}, ${pct(chg)} so far). The plan says sell there.`];
    if (now <= stop * 1.02) return ["bad", `Close to the stop-loss (${price(stop)}). Be ready to sell if it gets there. That is what the stop is for.`];
    if (p && p.until && p.until < today) return ["warn", "The planned holding period has ended without reaching the target. Reassess or exit."];
    if (isNum(t.dist_sma50) && t.dist_sma50 < 0 && now < entry && p && /momentum|breakout|earnings/.test(p.strategy || ""))
      return ["warn", "The upward trend is weakening (price fell below its 50-day average and below the entry). The plan stays the same: sell at the target or the stop. Tighter stops did not help in the 10-year test."];
    if (gainR >= 1) return ["good", `Working well (${pct(chg)}). Hold until the target (${price(target)}) or the stop (${price(stop)}).`];
    const stage = dipStage(ctx);
    if (!own && stage && stage !== "Buy signal")
      return ["warn", `Watch only for now: this dip has not confirmed a turn yet (stage: ${stage}). Being a little above the planned entry is not enough: wait for the "Buy signal" stage (a strong up day on heavy volume, back above its short-term averages) before buying. Planned entry ${price(entry)}, stop ${price(stop)}. The stage is re-checked at every morning scan.`];
    if (!own && p && p.status === "open") {
      if (now <= entry * 1.03 && now >= stop * 1.05) return ["good", `Buy zone: the price (${price(now)}) is still close to the suggested entry (${price(entry)}). The plan still works: target ${price(target)}, stop ${price(stop)}.`];
      if (now > entry * 1.05) return ["warn", `The price has already run up ${pct(chg)} since it was picked. Buying now gives less upside and more risk. Consider waiting for a pullback towards ${price(entry)}.`];
    }
    return ["", `Hold. The trade is within its plan: ${pct(chg)} so far, ${num(Math.max(0, Math.min(100, (100 * (now - stop)) / (target - stop))), 0)}% of the way from stop to target.`];
  }

  function chartSvg(det, lines, pickDate, markLabel) {
    const d = det.dates, c = det.close, n = c.length;
    const sma = c.map((_, i) => (i >= 49 ? c.slice(i - 49, i + 1).reduce((a, b) => a + b, 0) / 50 : null));
    const vals = c.concat(lines.map((l) => l.v)).filter(isNum);
    const mn = Math.min(...vals), mx = Math.max(...vals), pad = (mx - mn) * 0.06 || 1;
    const W = 640, H = 250, L = 4, R = 96, T = 8, B = 22;
    const x = (i) => L + (i / (n - 1)) * (W - L - R), y = (v) => T + (1 - (v - (mn - pad)) / (mx - mn + 2 * pad)) * (H - T - B);
    const path = (arr) => arr.map((v, i) => (v === null ? null : `${x(i).toFixed(1)},${y(v).toFixed(1)}`)).filter(Boolean).join(" ");
    let svg = `<svg viewBox="0 0 ${W} ${H}" width="100%" class="chart" role="img" aria-label="price chart with entry, target and stop">`;
    const pi = pickDate ? d.findIndex((v) => v >= pickDate) : -1;
    if (pi >= 0) svg += `<rect x="${x(pi)}" y="${T}" width="${x(n - 1) - x(pi)}" height="${H - T - B}" fill="var(--accent)" opacity=".06"/><line x1="${x(pi)}" x2="${x(pi)}" y1="${T}" y2="${H - B}" stroke="var(--muted)" stroke-dasharray="3 3"/><text x="${x(pi) - 3}" y="${T + 10}" class="cl" text-anchor="end">${esc(markLabel || "picked")}</text>`;
    const lab = lines.filter((l) => isNum(l.v)).map((l) => ({ ...l, ly: y(l.v) + 4 })).sort((a, b) => a.ly - b.ly);
    for (let i = 1; i < lab.length; i++) if (lab[i].ly - lab[i - 1].ly < 12) lab[i].ly = lab[i - 1].ly + 12;
    const over = lab.length ? lab[lab.length - 1].ly - (H - B) : 0;
    if (over > 0) lab.forEach((l) => (l.ly -= over));
    for (const l of lab) svg += `<line x1="${L}" x2="${W - R}" y1="${y(l.v)}" y2="${y(l.v)}" stroke="${l.c}" stroke-dasharray="${l.dash || "6 4"}" stroke-width="1.3"/><text x="${W - R + 4}" y="${l.ly}" class="cl" style="fill:${l.c}">${l.t} ${price(l.v)}</text>`;
    svg += `<polyline fill="none" stroke="var(--muted)" stroke-width="1.2" stroke-dasharray="2 3" points="${path(sma)}"/>`;
    svg += `<polyline fill="none" stroke="var(--ink)" stroke-width="1.8" points="${path(c)}"/>`;
    svg += `<circle cx="${x(n - 1)}" cy="${y(c[n - 1])}" r="3.5" fill="var(--accent)"/>`;
    svg += `<text x="${L}" y="${H - 6}" class="cl">${esc(fmtDate(d[0]))}</text><text x="${W - R}" y="${H - 6}" class="cl" text-anchor="end">${esc(fmtDate(d[n - 1]))}</text></svg>`;
    return svg + `<div class="legend"><b style="background:var(--ink)"></b>price <b style="background:var(--muted)"></b>50-day average ${lines.filter((l) => isNum(l.v)).map((l) => `<b style="background:${l.c}"></b>${esc(l.t)}`).join(" ")}</div>`;
  }

  function moveExplain(ctx, det) {
    const out = [];
    if (!det) return out;
    const sym = ctx.sym, p = ctx.pick, now = last(det);
    const bench = BENCHDATA && BENCHDATA.series[det.bench];
    const sector = (ctx.row && ctx.row.sector) || (ctx.analysis && ctx.analysis.sector);
    const etfOf = BENCHDATA ? Object.entries(BENCHDATA.sectors).find(([e, nm]) => nm === sector && (isCad(sym) ? e.endsWith(".TO") : !e.endsWith(".TO"))) : null;
    const sect = etfOf ? BENCHDATA.series[etfOf[0]] : null;
    const beta = isNum(det.tech.beta_mkt) ? det.tech.beta_mkt : 1;
    const window = (from, label) => {
      const s0 = seriesAt(det, from), b0 = seriesAt(bench, from), x0 = seriesAt(sect, from);
      if (!isNum(s0) || !isNum(now)) return;
      const sr = (now / s0 - 1) * 100, br = isNum(b0) ? (last(bench) / b0 - 1) * 100 : null, xr = isNum(x0) ? (last(sect) / x0 - 1) * 100 : null;
      let t = `<b>${label}:</b> ${esc(sym)} ${pct(sr)}`;
      if (isNum(br)) t += `; the market (${esc(det.bench)}) ${pct(br)}`;
      if (isNum(xr)) t += `; its sector (${esc(etfOf[0])}) ${pct(xr)}`;
      if (isNum(br)) {
        const own = sr - beta * br;
        t += `. With its usual sensitivity to the market (beta ${num(beta, 1)}), about <b>${pct(beta * br)}</b> is explained by the market and <b class="${cls(own)}">${pct(own)}</b> is specific to ${esc(sym)}` +
          (Math.abs(own) < 2 ? " (it is mostly just moving with the market)." : own > 0 ? " (buyers favour this stock: company news, earnings or demand)." : " (selling specific to this stock: check the news below).");
      }
      out.push(t);
    };
    const own = ctx.mine || ctx.app;
    if (own && own.buy_time) window(own.buy_time.slice(0, 10), `Since you bought it (${fmtDate(own.buy_time)})`);
    else if (p && p.picked) window(p.picked, `Since it was picked (${fmtDate(p.picked)})`);
    if (det.dates.length > 6) window(det.dates[det.dates.length - 6], "Last 5 trading days");
    return out;
  }

  function techText(t) {
    if (!t) return [];
    const o = [];
    const trend = t.dist_sma50 > 0 && t.dist_sma200 > 0 ? "Uptrend: above both its 50-day and 200-day averages." : t.dist_sma50 < 0 && t.dist_sma200 < 0 ? "Downtrend: below both its 50-day and 200-day averages." : t.dist_sma200 > 0 ? "Long-term uptrend, short-term pullback (above the 200-day, below the 50-day average)." : "Below its 200-day average (long-term trend down), trying to recover.";
    o.push(trend);
    if (isNum(t.rsi14)) o.push(`RSI ${num(t.rsi14, 0)}: ${t.rsi14 > 70 ? "overbought (ran up fast, pullbacks are common)" : t.rsi14 < 30 ? "oversold (sold off hard, bounces are common)" : "neutral"}.`);
    if (isNum(t.adx)) o.push(`Trend strength (ADX) ${num(t.adx, 0)}: ${t.adx > 25 ? "strong" : "weak"}${isNum(t.di_diff) ? (t.di_diff > 0 ? ", pointing up" : ", pointing down") : ""}.`);
    if (isNum(t.vol_surge)) o.push(`Volume today ${num(t.vol_surge, 1)}× normal${t.vol_surge > 1.5 ? " (unusually heavy: big players active)" : ""}.`);
    if (isNum(t.rs63)) o.push(`${pct(t.rs63 * 100)} vs the market over 3 months (${t.rs63 > 0 ? "outperforming" : "underperforming"}).`);
    if (isNum(t.dist_52w_high)) o.push(`${pct(t.dist_52w_high * 100)} from its 52-week high, ${pct(t.dist_52w_low * 100)} above its 52-week low.`);
    if (isNum(t.support20)) o.push(`Recent support near ${price(t.support20)}${isNum(t.resist60) ? `, resistance near ${price(t.resist60)}` : ""}.`);
    return o;
  }

  function fundText(r) {
    if (!r) return [];
    const f = r.fund || {}, o = [];
    const add = (cond, t) => { if (cond) o.push(t); };
    add(isNum(r.pe), `P/E ${num(r.pe, 1)}${isNum(r.fwd_pe) ? `, forward P/E ${num(r.fwd_pe, 1)}` : ""}${isNum(f.peg) ? `, PEG ${num(f.peg, 1)}` : ""}.`);
    add(isNum(f.rev_growth) || isNum(f.eps_growth), `Growth: revenue ${pct((f.rev_growth || 0) * 100, 0)}${isNum(f.eps_growth) ? `, earnings ${pct(f.eps_growth * 100, 0)}` : ""}.`);
    add(isNum(f.net_margin) || isNum(f.roe), `Profitability: net margin ${isNum(f.net_margin) ? pct(f.net_margin * 100, 0, false) : "–"}, return on equity ${isNum(f.roe) ? pct(f.roe * 100, 0, false) : "–"}.`);
    add(isNum(f.debt_to_equity), `Debt/equity ${num(f.debt_to_equity, 2)}${f.debt_to_equity > 2 ? " (high)" : f.debt_to_equity < 0.5 ? " (low)" : ""}.`);
    add(isNum(r.piotroski) || isNum(r.altman_z), `Quality scores: Piotroski ${isNum(r.piotroski) ? num(r.piotroski, 0) + "/9" : "–"}, Altman Z ${isNum(r.altman_z) ? num(r.altman_z, 1) + (r.altman_z < 1.8 ? " (distress zone)" : r.altman_z > 3 ? " (safe)" : "") : "–"}.`);
    add(isNum(f.target_mean) && isNum(r.price), `Analysts' average target ${price(f.target_mean)} (${pct((f.target_mean / r.price - 1) * 100, 0)})${isNum(f.n_analysts) ? ` from ${num(f.n_analysts, 0)} analysts` : ""}.`);
    add(isNum(f.last_surprise), `Last earnings ${f.last_surprise > 0 ? "beat" : "missed"} estimates by ${pct(Math.abs(f.last_surprise) * 100, 0, false)}.`);
    add(isNum(f.inst_pct) || isNum(f.insider_buys), `Ownership: institutions ${isNum(f.inst_pct) ? pct(f.inst_pct * 100, 0, false) : "–"}${f.insider_buys ? `; ${f.insider_buys} insider(s) bought in the last 90 days` : ""}.`);
    add(isNum(f.short_pct_float) && f.short_pct_float > 0.1, `Short interest ${pct(f.short_pct_float * 100, 0, false)} of the float.`);
    add(r.next_earnings, `Next earnings around ${fmtDate(r.next_earnings)}.`);
    return o;
  }

  async function openStock(sym) {
    const ctx = contextFor(sym);
    const m = modal(`<div class="sheet-h"><b>${esc(sym)}</b><button class="btn sm ghost" data-close>✕ Close</button></div><p class="muted">Loading…</p>`);
    m.querySelector(".mbox").classList.add("sheet");
    if (!BENCHDATA) BENCHDATA = await getJSON("data/details/_bench.json");
    const det = DETAIL_CACHE[sym] || (DETAIL_CACHE[sym] = await getJSON(`data/details/${encodeURIComponent(sym)}.json`));
    const r = ctx.row || {}, p = ctx.pick, own = ctx.mine || ctx.app, an = ctx.analysis;
    const c = isCad(sym) ? "C$" : "US$";
    const lp = livePx(sym, det);
    const now = isNum(lp.price) ? lp.price : (p && p.now) || r.price;
    const stage = dipStage(ctx), watchOnly = !own && stage && stage !== "Buy signal";
    const flagged = (p && p.picked) || r.picked_on;
    const entry = own ? own.buy_price : (p && p.entry) || r.entry;
    const target = (p && p.target) || r.target || (own && own.target), stop = (p && p.stop) || r.stop || (own && own.stop);
    let [acls, atext] = advice(ctx, det);
    const since = own ? (own.buy_time || "").slice(0, 10) : p && p.picked;
    const [trail, tnote] = trailFor(entry, own && own.stop0 ? own.stop0 : stop, highSince(det, since));
    const showTrail = own && own.stop_note && own.exit_rule !== "plan" && isNum(trail) && isNum(stop) && trail > stop * 1.0005 && !(p && DONE.includes(p.status));
    if (showTrail) atext += ` Suggested stop now: ${price(trail)} (raised from ${price(stop)}; ${tnote}). A stop that only moves up locks in gains.`;
    if (own && own.stop_note && own.stop0 && isNum(own.stop) && own.stop > own.stop0) atext += ` The app already raised this position's stop to ${price(own.stop)} (${own.stop_note}).`;
    let h = `<div class="sheet-h"><div><span class="sym">${esc(sym)}</span> <span class="nm" style="display:inline">${esc(r.name || (p && p.name) || (an && an.name) || "")}</span>
        <div class="nm">${esc(r.sector || "")}${watchOnly ? ` · Dip &amp; Reversal <b>watch list</b> since ${esc(fmtDate(flagged))} <span class="badge ${stage === "Setting up" ? "warn" : ""}">${esc(stage)}</span>` : p ? " · " + esc((PICK_TABS[p.tab] || [p.tab])[0]) + " pick from " + esc(fmtDate(p.picked)) : ""}${own ? " · in " + (ctx.mine ? "your portfolio" : "the app's test portfolio") : ""}</div></div>
        <button class="btn sm ghost" data-close>✕</button></div>
      <div class="levels"><div><span>Price now</span><b>${c}${price(now)}</b>${lp.when ? `<i class="muted">${esc(lp.when)}</i>` : ""}</div>
        <div><span>${own ? "Bought at" : watchOnly ? "Planned entry (not bought)" : p && p.waiting ? "Bought at next open, about" : p && p.filled ? "Buying price (next open)" : "Price when picked"}</span><b>${c}${price(entry)}</b>${isNum(now) && isNum(entry) ? `<i class="${cls(now - entry)}">${pct((now / entry - 1) * 100)}${watchOnly ? " vs plan" : ""}</i>` : ""}</div>
        ${rides(p) || rides(own) ? `<div><span>Target</span><b class="up">let it run</b><span style="margin-top:4px">Sell if a week closes below</span><b class="down">${price(stop)}</b><i class="muted">200-day average</i></div>` : isNum(target) || isNum(stop) ? `<div><span>Target</span><b class="up">${price(target)}</b>${isNum(target) && isNum(now) ? `<i class="up">${pct((target / now - 1) * 100, 0)} from here</i>` : ""}<span style="margin-top:4px">Stop</span><b class="down">${price(stop)}</b></div>` : `<div><span>Target / stop</span><b class="muted">none set</b></div>`}</div>
      <div class="advice ${acls}"><b>What to do now:</b> ${esc(atext)}</div>${updateBox(p && p.update)}`;
    const lines = [{ v: entry, c: "var(--accent)", t: "entry" }, { v: target, c: "var(--good)", t: "target" }, { v: stop, c: "var(--bad)", t: rides(p) || rides(own) ? "trend line" : "stop" }];
    if (showTrail) lines.push({ v: trail, c: "var(--warn)", t: "new stop", dash: "2 3" });
    let cdet = det;
    const lq = WATCH && WATCH.quotes && WATCH.quotes[sym], lday = lq && String(lq.time || "").slice(0, 10);
    if (det && lq && isNum(lq.price) && lday && lday > det.dates[det.dates.length - 1]) cdet = { ...det, dates: det.dates.concat([lday]), close: det.close.concat([lq.price]) };
    h += det ? chartSvg(cdet, lines, (p && p.picked) || (watchOnly ? flagged : null), watchOnly ? "flagged" : "picked")
      : `<p class="muted small">Chart data for this stock appears after the next daily check.</p>`;
    const why = r.reason || (p && p.reason) || (p && REASONS && REASONS[p.id] && REASONS[p.id].reason) || (an && an.verdict_text);
    if (why || p) h += `<h3>${watchOnly ? "Why it is on the watch list" : "Why it was picked"}</h3><p>${esc(why || "This pick's detailed reasons are no longer stored. Run a fresh analysis below.")}</p>`;
    else if (ctx.mine) h += `<h3>Why it is here</h3><p>You added it to your portfolio yourself on ${esc(fmtDate(ctx.mine.buy_time))}. It is not on the scanner's current lists; tap "Run a fresh full analysis" for the scanner's view.</p>`;
    if (r.strategy_label || (p && p.strategy)) h += `<p class="small muted">Strategy: ${esc(r.strategy_label || String(p.strategy).replace(/_/g, " "))}${isNum((p && p.confidence) || r.confidence) ? ` · chance to win ${(p && p.confidence) || r.confidence}% (${p && p.exit_rule === "old" ? "an older estimate, before the 10-year test" : "10-year test"})` : ""}${r.hold ? ` · planned hold ${esc(r.hold)}` : ""}${p && p.until ? ` (until ${esc(fmtDate(p.until))})` : ""}</p>`;
    if ((r.warnings || []).length) h += `<ul class="warns">${r.warnings.map((w) => `<li>⚠ ${esc(w)}</li>`).join("")}</ul>`;
    if (isNum(r.sector_rank) || isNum(r.trend_fit)) h += `<p class="small muted">${isNum(r.sector_rank) ? `Sector strength: ${r.sector_rank >= 0.75 ? "one of the strongest" : r.sector_rank <= 0.25 ? "one of the weakest" : "middle of the pack"} (${esc(r.sector_etf || "")}, ${num(r.sector_rank * 100, 0)}/100). ` : ""}${isNum(r.trend_fit) ? `Fit with what is working in the market now: ${num(r.trend_fit * 100, 0)}/100.` : ""}</p>`;
    const tt0 = themeTag(sym);
    if (tt0) h += `<p class="small">Themes: ${tt0}</p>${themesOf(sym).map((t) => `<p class="small muted">${esc(t.note)}</p>`).join("")}`;
    const mv = moveExplain(ctx, det);
    if (mv.length) h += `<h3>What moved it</h3><ul class="small">${mv.map((t) => `<li>${t}</li>`).join("")}</ul>`;
    const tt = techText(det && det.tech);
    if (tt.length) h += `<h3>Technical picture now</h3><ul class="small">${tt.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>`;
    const ft = fundText(r.price ? r : null);
    if (ft.length) h += `<h3>Company numbers</h3><ul class="small">${ft.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>`;
    if (r.etf) h += `<h3>What this fund holds</h3>${etfSummary(r.etf)}${etfDetails(r.etf)}`;
    const hb = historyBlock(sym, r.history_notes || (an && an.history && an.history.rule_notes) || []);
    if (hb) h += `<h3>What history says</h3>${hb}`;
    const news = r.headlines || (an && an.headlines) || [];
    if (news.length) h += `<h3>Recent news</h3><ul class="small">${news.map((n) => `<li>${n.url ? `<a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.title)}</a>` : esc(n.title)} <span class="muted">${esc(fmtDate(n.date))}</span></li>`).join("")}</ul>`;
    h += `<div class="mbtns">${p && p.status === "open" || !p ? `<button class="btn" id="st-add">+ Add to my portfolio</button>` : ""}<button class="btn ghost" id="st-an">Run a fresh full analysis</button>
      <a class="btn ghost" href="${yahoo(sym)}" target="_blank" rel="noopener">View on Yahoo Finance ↗</a></div>
      <p class="muted small">Not financial advice. "What to do now" applies the pick's own plan (entry, target, stop, holding period) to today's price.</p>`;
    const box = m.querySelector(".mbox");
    box.innerHTML = h;
    box.scrollTop = 0;
    $$("[data-close]", m).forEach((b) => (b.onclick = closeModal));
    const ad = $("#st-add", m); if (ad) ad.onclick = () => tradeDialog("buy", { symbol: sym, name: r.name, entry: now, target, stop, strategy_label: r.strategy_label });
    const ra = $("#st-an", m); if (ra) ra.onclick = () => { closeModal(); go("analyze"); startAnalysis(sym); };
  }
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a.sym");
    if (!a || e.metaKey || e.ctrlKey || a.closest(".sheet")) return;
    const sym = a.textContent.trim();
    if (!/^[A-Z0-9.\-]{1,15}$/.test(sym)) return;
    e.preventDefault();
    e.stopPropagation();
    openStock(sym);
  }, true);

  // ------------------------------------------------------------------ click-to-sort on every table heading
  const TSORT = {};   // remembered per table: { col, dir }
  function cellValue(td) {
    if (!td) return null;
    if (td.dataset.sort !== undefined) { const n = Number(td.dataset.sort); return isNaN(n) ? td.dataset.sort.toLowerCase() : n; }
    const t = td.textContent.trim();
    if (!t || t === "–") return null;
    if (/^[A-Z][a-z]{2} \d{1,2}, \d{4}/.test(t)) { const d = Date.parse(t.slice(0, 12)); if (!isNaN(d)) return d; }
    const m = t.replace(/,/g, "").match(/[-+]?\d+(\.\d+)?/);
    if (m && /^[^A-Za-z]*[-+]?(C\$|US\$|\$)?[-+]?\d/.test(t.replace(/,/g, ""))) {
      const v = parseFloat(m[0]);
      return /^\s*-\s*(C\$|US\$|\$)/.test(t) ? -Math.abs(v) : v;     // "-C$21" is negative
    }
    return t.toLowerCase();
  }
  function sortTable(table, col, dir) {
    const tb = table.tBodies[0];
    if (!tb) return;
    // keep a detail row (hidden expandable row) attached to the row above it
    const groups = [];
    for (const tr of Array.from(tb.rows)) {
      if ((tr.classList.contains("pdetail") || tr.classList.contains("detail")) && groups.length) groups[groups.length - 1].push(tr);
      else groups.push([tr]);
    }
    groups.sort((a, b) => {
      const x = cellValue(a[0].cells[col]), y = cellValue(b[0].cells[col]);
      if (x === null && y === null) return 0;
      if (x === null) return 1;
      if (y === null) return -1;
      const r = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
      return dir === "asc" ? r : -r;
    });
    groups.forEach((g) => g.forEach((tr) => tb.appendChild(tr)));
    Array.from(table.tHead.rows[0].cells).forEach((th, i) => th.setAttribute("aria-sort", i === col ? (dir === "asc" ? "ascending" : "descending") : "none"));
  }
  function makeSortable() {
    $$("#main table").forEach((table, ti) => {
      if (!table.tHead || !table.tBodies[0]) return;
      const key = page + ":" + ti;
      Array.from(table.tHead.rows[0].cells).forEach((th, i) => {
        if (!th.textContent.trim()) return;
        th.classList.add("sortable");
        th.title = "Click to sort";
        th.onclick = () => {
          const cur = TSORT[key];
          const dir = cur && cur.col === i ? (cur.dir === "asc" ? "desc" : "asc") : (i === 0 ? "desc" : "desc");
          TSORT[key] = { col: i, dir };
          sortTable(table, i, dir);
        };
      });
      if (TSORT[key]) sortTable(table, TSORT[key].col, TSORT[key].dir);
    });
  }

  function save() { try { localStorage.setItem("page", page); localStorage.setItem("pickFilters", JSON.stringify(F)); } catch (e) { /* ignore */ } }

  function header() {
    const m = DATA.market || {};
    $("#meta").innerHTML = `Picks from the scan on <b>${esc(fmtDate(DATA.generated_et))}</b>` +
      (DATA.market_refreshed_et ? ` · last full check ${esc(fmtDate(DATA.market_refreshed_et))} ${esc(DATA.market_refreshed_et.slice(11))}` : "");
    const rc = m.risk_level === "high" ? "bad" : m.risk_level === "elevated" ? "warn" : "good";
    $("#pills").innerHTML = `<span class="pill live" id="livep" title="Prices refresh about every 15 minutes on weekdays, 7 AM - 8 PM ET"></span><span class="pill ${rc}" title="${esc(m.banner || "")}">Market risk: ${esc(m.risk_level || "–")}</span>`;
    if (m.risk_level === "high") { $("#banner").hidden = false; $("#banner").textContent = "⚠ " + (m.banner || "Market risk is high."); }
    $("#disclaimer").textContent = DATA.disclaimer;
    $("#tabs").innerHTML = GROUPS.map(([k, l]) => `<button role="tab" data-g="${k}">${l}</button>`).join("");
    $$("#tabs button").forEach((b) => (b.onclick = () => { const g = GROUPS.find((x) => x[0] === b.dataset.g); go(LAST[g[0]] || g[2][0][0]); }));
    const hs = $("#hsearch");
    if (hs) hs.onsubmit = (e) => { e.preventDefault(); const v = $("#hs").value.trim(); if (!v) return; $("#hs").value = ""; $("#hs").blur(); go("analyze"); startAnalysis(v); };
  }

  async function load() {
    try {
      const bust = "?t=" + Date.now();
      const res = await Promise.all(["latest", "track_record", "portfolio", "daily_reports", "watch", "event_history", "health", "market_history", "themes", "pick_reasons", "pick_updates", "learning10"].map((f) => fetch(`data/${f}.json` + bust)));
      if (!res[0].ok) throw new Error("latest.json " + res[0].status);
      DATA = await res[0].json();
      [TRACK, PF, REPORTS, WATCH, EVH, HEALTH, MHIST, THEMES, REASONS, UPDATES, L10] = await Promise.all(res.slice(1).map((r) => (r.ok ? r.json().catch(() => null) : null)));
    } catch (e) {
      $("#main").innerHTML = `<div class="card">No results yet. They appear after the first scan runs.<br><span class="muted small">${esc(e.message)}</span></div>`;
      $("#meta").textContent = "";
      return;
    }
    try {
      const p = localStorage.getItem("page");
      if (p && PAGES.some(([k]) => k === p)) { page = p; LAST[groupOf(p)] = p; }
      const f = JSON.parse(localStorage.getItem("pickFilters") || "null");
      if (f && typeof f === "object" && f.v === F_DEFAULT.v) F = { ...F_DEFAULT, ...f };
    } catch (e) { /* ignore */ }
    header();
    setupTips();
    render();
    refreshLive();
    setInterval(refreshLive, 60000);
  }
  load();
})();
