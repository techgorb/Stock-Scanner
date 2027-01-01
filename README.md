# Stock Scanner

A free, automatic stock and ETF scanner for the **US and Canadian markets**. You don't type in any tickers.
Every weekday it scans about 15,000 listings, picks the strongest ideas, and shows them on a web page that works
on your phone and your computer.

For each pick you get the **entry price, target (exit) price, stop-loss, estimated upside %, risk/reward,
a confidence score, a suggested holding period, a suggested position size, and a short plain-English reason**.
It also **learns every weekend from 10 years of the whole market**: every list is replayed week by week on ~4,600
stocks, lists that lag are demoted to "experimental", and every live pick is tracked until it ends.

| List | 10-year test (2017-2026, bought at the next open, costs included) |
|---|---|
| 🚀 **Leaders** (built for return) – the smoothest strong uptrends among the 300 most traded stocks. No fixed target: held as long as the uptrend lasts, sold after a week that closes below the 200-day average | **+13.5% per pick**; 46% won, the average winner made +46%, the average loser -15%. Holding all of them: about 21% a year |
| ⭐ **Steady** (built for a high share of winners) – calm, large companies in a long uptrend after a 3-8% dip. Sell at +5%, stop -20%, up to 12 months | **about 9 of 10 picks won**, +2.3% per pick; the rare loser costs about 19% |
| ETFs | about 2 of 3 won, but a simple S&P 500 fund did better |
| 🧪 Experimental – the older lists (breakouts, after-earnings jumps, dips, turnarounds, penny stocks...) | 36-44% won, behind the market |

An account holding 15 Leaders + 5 Steady picks (the app's own test portfolio) would have made about **19% a year** with a worst
drop of about 33% (S&P 500: 14% a year, worst drop 34%; randomly chosen large stocks with the Leaders rule: 9%). Only Steady: 10%.
Most of the money came from a few big winners that were held for months (Palantir, Sea, Moderna, Tesla, Nvidia), so selling
winners early destroys the result. It is a bumpy ride: single years ranged from about -10% to +70%, about half of them were
behind the S&P 500, and most of the extra return came in 2020, 2024 and 2025.

Is that skill or luck? Every list is compared with randomly chosen large stocks that follow the same plan, and accounts are
replayed 30 times in random order. Only stocks that are still listed today are known, which flatters every test a little, and
the next 10 years can be different. Nobody can promise a fixed return per quarter.

> ⚠️ **Not financial advice.** This is an educational research tool. Targets, stops and confidence scores are
> estimates based on historical data and can be wrong. Do your own research and never risk money you can't
> afford to lose.

---

## How it runs (nothing to install)

* **Full market scan** (all ~15,000 US + Canadian listings): **every weekday before the open** (change it in the Admin tab); market holidays are skipped.
* **10-year learning** (`learn.yml`): every Saturday, about 30 minutes.
* **Daily watch**, every weekday at **pre-market (~8 AM), midday, after the close (~4:30 PM) and after-hours
  (~7:30 PM)**: checks every open pick and the paper portfolio at real prices (including pre-market and
  after-hours moves), evaluates targets/stops, refreshes the global risk dashboard and writes a plain-English
  summary of what changed, what gained and what lost.
* The results, the history of every pick and what the scanner has learned are saved back into this
  repository (the `data/` folder), so nothing depends on any one computer.
* **GitHub Pages** publishes the dashboard. Open it from any device:
  `https://<your-github-username>.github.io/<repository-name>/`
  (for this repository: **https://techgorb.github.io/Stock-Scanner/**)

---

## One-time setup (about 10 minutes)

### 1. Get the free API keys (optional but recommended)

The scanner works without keys, but with fewer details (marked "Limited data mode" on the page).

| Secret name | Where to get it (free) | What it adds |
|---|---|---|
| `FINNHUB_API_KEY` | finnhub.io → Sign up → Dashboard → API key | news, insider buying, earnings dates, analyst ratings |
| `FMP_API_KEY` | financialmodelingprep.com → Sign up → Dashboard | Piotroski / Altman scores, analyst price targets |
| `ALPHAVANTAGE_API_KEY` | alphavantage.co → "Get free API key" | backup earnings calendar |
| `FRED_API_KEY` | fred.stlouisfed.org → My Account → API Keys | interest rates and credit spreads (works without a key too, slower) |
| `SEC_USER_AGENT` | no sign-up: type your name and email, e.g. `Jane Smith jane@example.com` | SEC filings (insider Form 4s, company financials). The SEC requires a contact; it is stored as a secret, never in the code. |

### 2. Add the keys as GitHub Secrets

1. Open the repository on github.com.
2. Click **Settings** (top menu of the repository).
3. In the left menu click **Secrets and variables → Actions**.
4. Click **New repository secret**.
5. In **Name** type the secret name exactly (for example `FINNHUB_API_KEY`), paste the key in **Secret**, click **Add secret**.
6. Repeat for each key you have.

Secrets are encrypted. They never appear in the code, the logs or the web page.

### 3. Turn on the web page (GitHub Pages)

1. **Settings → Pages** (left menu).
2. Under **Build and deployment → Source**, choose **GitHub Actions**.

### 4. Run it the first time

1. Click the **Actions** tab at the top of the repository.
2. If GitHub asks, click **"I understand my workflows, go ahead and enable them"**.
3. In the left list click **Full market scan** (or open `https://github.com/techgorb/Stock-Scanner/actions/workflows/scan.yml`).
4. Click **Run workflow** (right side) → **Run workflow**.
5. The first run takes about 30-60 minutes (it downloads two years of prices for every stock and runs a
   6-year backtest). Later runs take about 10-20 minutes.
6. When it shows a green tick, open **https://techgorb.github.io/Stock-Scanner/**.

From then on it runs by itself every weekday. You can press **Run workflow** any time for a fresh scan.

---

## Paper trading (pretend money, real prices)

There are two separate pots of **C$100,000** pretend cash: yours, and the app's own test portfolio. The test portfolio
buys only from the proven lists, **C$5,000** each, up to 5 Leaders and 2 Steady picks a week (15 + 5 places), and sells
Steady picks at +5%, -20% or after 12 months, Leaders when their uptrend ends. US stocks are converted to C$ at the real exchange rate; stock splits
are applied automatically.

**To make your own paper trade from the web page** (one-time setup per browser/phone):
1. On github.com click your photo (top right) → **Settings** → **Developer settings** (bottom of the left menu)
   → **Personal access tokens** → **Fine-grained tokens** → **Generate new token**.
2. Name it `stock scanner buttons`, expiration 1 year, **Repository access: Only select repositories → Stock-Scanner**.
3. **Permissions → Repository permissions → Actions: Read and write** and **Contents: Read and write**
   (Contents is only used by the Admin schedule settings). Nothing else. Click **Generate token** and copy it.
4. On the dashboard, open **Paper portfolio → Trading setup**, paste the token, click **Save & test**.

Then use **+ Add** next to any pick (or **+ Add any stock**) and **Sell** next to a holding. You can set the C$
amount, your own price, a limit order ("buy only when the price drops to this"), target/stop, and whether to sell
automatically at the target/stop. The portfolio updates about 1-2 minutes later. The token is stored only in that
browser and can only start workflows in this one repository.

You can also trade without the page: open `https://github.com/techgorb/Stock-Scanner/actions/workflows/paper.yml`
→ **Run workflow**, fill in the form, click the green button.

---

## Reading the dashboard

| Tab | What it shows |
|---|---|
| **Today** | Plain-English summary of each daily check: market moves, gains and losses, trades, alerts |
| **Picks** | A sortable, filterable table of every pick still running (from all scans): date picked, price then, price now, % since picked, target, stop, confidence, end of holding period. Proven lists first (Steady, Leaders), then ETFs and the experimental lists. Tap a row for details, **+ Add** to track it |
| **Finished Picks** | Picks that reached their target, hit their stop or ran out of time, with a plain summary (e.g. "10 finished: 7 did what we hoped, 2 barely moved, 1 big loss") per period and per list |
| **My Portfolio** | Only the stocks **you** add (pretend money, real prices, in C$) |
| **App's Test Portfolio** | The app's own pretend trades: it buys C$5,000 of its proven picks, a few each week, to test itself honestly. Not your money or your choices |
| **Analyze a Stock** | Type any ticker (e.g. IONQ, SHOP.TO, QQQ): the app runs its full analysis and gives a verdict (Buy candidate / Watch / Avoid), a plan per time horizon with entry, target and stop, and plain-English findings. Takes 2-4 minutes |
| **Market** | Risk score, trend, world markets, currencies, commodities, rates, sector ranking, upcoming events, data-source status |
| **Track Record** | Every pick followed to its target, stop or time limit, compared with the market; what the app has learned |
| **⚙ Admin** | Run a full scan or price check now, choose the scan days and time, switch daily checks on/off, pause everything, see recent runs. API keys are NOT managed here; they stay in GitHub Secrets |

* **Bought at** – results count from the opening price of the next trading day, the price you could really have paid.
  On the tested lists (Steady, Leaders, ETFs, Turnaround) target and stop are set from that price; on the others a pick
  that opens past its target or stop is never counted as bought.
* **Target** – where to consider taking profit. **Stop** – where to exit if wrong.
* **R/R** – reward ÷ risk. 2.0 means the target is twice as far as the stop.
* **Chance to win** – the share of similar picks that ended as winners in the 10-year test, in the current kind of
  market. It is the same for all picks of a list, because nothing tested could tell the winners from the losers inside a list.
* **Size** – suggested % of your account so that hitting the stop costs about 1% of your account. Smaller
  when market risk is high.
* **⚠ warnings** – earnings coming up, accounting red flags (Beneish M-score), dilution, crowding, sensitivity
  to an overnight shock, etc.
* A red **banner** at the top means market risk is elevated or there was a big overnight move.

---

## How it works (for the curious)

1. **Universe** – all US listings (nasdaqtrader.com) + TSX and TSX Venture (tsx.com). Warrants, rights,
   units, preferreds, test issues, SPACs/shells, closed-end funds and leveraged ETFs are removed.
2. **Pass 1 (everything)** – two years of daily prices in bulk; liquidity filter; technical indicators
   (20/50/200-day averages, ADX, RSI, MACD, rate of change, volume surges, OBV and accumulation/distribution,
   support/resistance, breakouts, 52-week range, ATR, relative strength vs. index and sector).
3. **Global risk layer** – S&P 500, TSX, VIX and its term structure, Hang Seng, Shanghai, FXI, Nikkei, DAX,
   FTSE, Euro Stoxx, dollar, yuan, yen, Canadian dollar, oil, gold, copper, natural gas, 10y/2y yields,
   high-yield credit spreads (FRED), geopolitical risk index, Fed/CPI/jobs calendar → market **regime**
   (bull/bear/sideways × low/high volatility) and a **risk score**. Each stock's sensitivity (beta) to the
   market, its sector, China, oil, the dollar, rates and copper is measured; after a shock, exposed names are
   demoted.
4. **Breadth & sectors** – % of stocks above their 50/200-day averages, advance/decline, new highs/lows,
   ranking of 11 US sectors and TSX sector ETFs, business-cycle phase.
5. **Pass 2 (top ~350 candidates)** – fundamentals (P/E, forward P/E, PEG, P/B, EV/EBITDA, growth, margins,
   ROE, debt, current ratio, free cash flow, **Piotroski F-score, Altman Z, Beneish M-score**, share dilution,
   analyst targets and estimate revisions), news sentiment and drop-cause labels, insider buying (Finnhub or
   SEC Form 4), short volume (FINRA), put/call ratios, earnings dates, and **smart money** (13F-based
   institutional holder changes, mutual-fund holders, insider buying, quiet accumulation footprints,
   crowding warnings).
6. **Proven lists** (`proven.py`) – Steady and Leaders, chosen from every liquid stock with at least a year of history
   by rules that passed the 10-year test. **Experimental strategies** – momentum breakout, post-earnings drift, oversold
   bounce, 12-1 month momentum, estimate revisions + insider buying, quality + value, low volatility, dips, turnarounds.
7. **Portfolio sanity** – max 3 picks per sector per tab, no two highly correlated picks, liquidity checks,
   volatility-based position size.
8. **Learning** – every Saturday `learn10.py` replays all lists on 10+ years of prices of every US and Canadian stock
   with the same code as the live scan (next-day open, costs, no peeking) and writes `data/learning10.json`: success
   rates per market mood, the Steady goal (the biggest one ~9 of 10 picks reached), whether Leaders still beat the S&P 500
   and random stocks, 10 years of whole accounts, and each list's verdict. Live picks
   are stored in `data/picks_history.csv` and scored every day; published picks are never removed. Limits: only stocks
   still listed today are known (flatters results a little), and news / fundamentals cannot be tested this way.

### Data sources (all free)
Yahoo Finance (via `yfinance`), Nasdaq Trader, TSX, SEC EDGAR, FRED, FINRA, Finnhub, Financial Modeling Prep,
Alpha Vantage, Caldara-Iacoviello Geopolitical Risk index. If a source is down or a key is missing, the
scanner skips it and continues.

### Running it on your own computer (optional)
```bash
pip install -r requirements.txt
export FINNHUB_API_KEY=...   # optional, same names as the GitHub secrets
python -m scanner.run         # writes data/latest.json
python -m http.server -d docs # then copy data/*.json to docs/data/ to view locally
```
Quick test on a small sample: `MAX_TICKERS=500 python -m scanner.run --skip-backtest`.

### Repository layout
```
scanner/      Python code (universe, prices, indicators, macro, breadth, fundamentals, events,
              proven, strategies, dip, portfolio, learning, learn10, backtest, run)
docs/         the dashboard (static HTML/CSS/JS)
data/         results written by the scheduled runs (latest.json, track_record.json,
              picks_history.csv, weights.json, backtest_summary.json)
.github/workflows/scan.yml   the schedule, the commit-back step and the Pages deployment
```
