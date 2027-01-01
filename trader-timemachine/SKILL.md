---
name: trader-timemachine
description: >-
  Time Machine. Replays every possible outcome of a trade before you risk a
  dollar: 10,000 simulated sessions plus every past time the setup fired.
  Takes the plan from trader-exit (entry, stop, target), rebuilds the rest of
  the day 10,000 times from the stock's own 5-minute bars over the last 60
  days, and re-runs the same rule on every past session. Prints the odds of
  target first, stop first, or neither by the close, where the price sits at
  the close, the average R, the history, and one honest verdict, then hands
  off to /trader-budget. Use when the user says "run the time machine",
  "replay this trade", "what are the odds", "simulate this trade", "monte
  carlo", "backtest this setup", "how often does this hit the target", "is
  this a coin flip", or after /trader-exit writes a plan, before
  /trader-budget.
argument-hint: "[path to plan.json, or TICKER]"
---

# trader-timemachine

The Time Machine sits between the plan and the money. trader-exit has set
the entry, the stop and the target. Before anything is sized or sent, this
skill asks one question: if today plays out like the stock's own last 60
days, how often does this plan hit the target first, the stop first, or
neither? It answers with 10,000 replays and with the real record of the same
rule on every past session. It is a simulation built from the stock's own
recent bars, not a prediction. Day trading loses most people money, and a
good-looking replay does not change that.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run                    # trader/plan.json, 10,000 replays, seed 19
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --write            # also save trader/timemachine.json
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --until 15:55      # end each replay at your flat-by time
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --json
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --symbol TSLA --date 2026-10-19 \
    --entry 364.18 --stop 358.32 --target 370.04 --entry-time "10:15 AM"
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" chart --from           # ASCII fan chart of the saved run
```

Other flags: `--replays N`, `--seed N` (default 19), `--window N` (default 2
bars), `--offline FILE` (a saved Yahoo chart JSON, `.json` or `.json.gz`),
`--now "2026-10-19 10:15"` (New York time) to pin the clock,
`--cost 0.02` (round-trip commission + slippage, dollars a share),
`--vol-scale off|auto|1.3` (match the replays to today's volatility).

## What it reads and writes

| file | what |
| --- | --- |
| `trader/plan.json` | the plan from trader-exit: symbol, date, entry, entry_time / entry_bar, stop, stop_rule, target, target_r, opening range |
| Yahoo chart API | one request: 60 days of 5-minute bars (`range=60d&interval=5m`), free and unofficial, can lag |
| `trader/timemachine.json` | with `--write`: `{plan, mc, history}` plus the verdict. `mc` holds the odds, percentiles, the fan-chart bands, 160 sample paths and a 24-bin histogram of the close |

## How it works

1. **The pool.** It keeps only FULL sessions before the plan's date: all 78
   five-minute bars, 9:30 to 4:00 New York time. Half days, gaps and today
   are left out. Every bar becomes four ratios to the bar before it:
   open, high, low and close over the previous close.
2. **One replay.** Start at the entry price. For each bar left in the day,
   pick a past bar from the same time of day (plus or minus 2 bars) at
   random, and scale it to the current price. Bar by bar, it checks the stop
   first, then the target. A bar that touches both counts as the stop.
3. **10,000 replays** give four odds. Target first. Stop first. Neither,
   which means the trade was still open at `--until` (default 4:00 PM, the
   close, or 1:00 PM on an NYSE early-close day). Green, which means target
   first or above the entry at `--until`.
   R is +1 at a 1R target, -1 at the stop, and otherwise the distance from
   the entry at `--until` divided by the risk. A gap through the stop still
   counts as -1R here. A real fill can be worse.
4. **The history.** The plan's own rule (the same opening range, stop rule
   and target R) runs again on every one of those past sessions. That is
   what really happened, not a simulation.
5. **The verdict** is one line from the numbers. It looks only at the
   replays that hit one side, and asks how often the target came first. A
   bigger target needs to win less often to break even: 1 in (1 + R). That
   is 50 % at 1R, 33 % at 2R, 25 % at 3R. Less than 5 points from break-even:
   "Close to a coin flip" at 1R, "Close to break-even" at any other R. 5 to
   15 points: "Leans toward the target" or "Leans toward the stop". 15 or
   more: "Strongly toward" one of them. So a 2R plan with target first
   24.1 % and stop first 50.5 % is close to break-even (it needs 33 % of
   the 74.6 % that hit a side, and got 32 %), not a loser.
6. **Below the verdict**, when it applies: a line when more than 40 % of the
   replays hit neither (the price at `--until` decides those), and the
   average R when its sign goes against the lean. Those can only point the
   other way because of the replays that hit neither.

**The seed.** The draws come from Python's `random.Random(seed)`, seed 19 by
default. Same plan, same data, same seed: the same numbers, on any machine.
Say the seed with every result so the user can repeat it.

**5-minute bars only.** Yahoo keeps 60 days of 5-min bars but only about 7
days of 1-min bars, too few sessions for a fair pool. It refuses, in one
plain line, when there are fewer than 20 full sessions, when the entry bar is
not in the data (wrong date, not closed yet, a future day), or when the plan
does not make sense (a stop above a buy's entry, an entry off the 5-minute
grid). A live in-progress bar is never used.

**Margin of error.** The history is a handful of real trades (33 in the
reel), so its rate is uncertain. The report gives the 95 % interval (Wilson)
for the target's share of the trades that hit a side: in the reel, 13 of 28
is 46 %, but the true rate could be anywhere from 29.5 % to 64.2 %. Under 30
such trades it says to treat the history as a hint, not as evidence. Always
pass the interval on with the number.

**Costs.** Every trade pays commission and slippage, win or lose. `--cost`
(default 0.02 a share, round trip) is turned into R and taken off the
average: "Average R after costs". On a tight stop the cost is a bigger
share of the risk, so it matters most there. Raise it for thin stocks or
fast markets.

**Today's volatility.** The pool is built from usual days. The report says
how much today has moved by the entry against the same bars of the pool
(1.20x in the reel). Outside 0.75x to 1.33x it suggests `--vol-scale auto`,
which stretches (or calms) every drawn bar by that ratio, kept between 0.5
and 2.5. The default is `off`, so the reel's numbers stay the same; in the
reel, `auto` moves target first to 37.3 % and stop first to 33.8 %.

## Backtest across many stocks (`backtest.py`)

The Time Machine replays ONE plan on ONE stock. `backtest.py` asks the
question to settle first: when the rule fires on ~100 stocks over a long
stretch, does it make money after costs, and does it hold on data the rule
was never judged on?

```bash
python3 "${CLAUDE_SKILL_DIR}/backtest.py" daily                 # the scanner's 5 daily setups, 5 years
python3 "${CLAUDE_SKILL_DIR}/backtest.py" daily --horizon 5     # hold 5 sessions (5, 10 or 20)
python3 "${CLAUDE_SKILL_DIR}/backtest.py" orb                   # opening-range breakouts, 60 days
python3 "${CLAUDE_SKILL_DIR}/backtest.py" orb --target 2 --write
```

- **daily**: the scanner's own `find_setups`, as of every past close on the
  63 closes the live scan sees. Buy the next open, sell the close 10
  sessions later, 0.10 % costs. One open trade per stock and setup. The
  baseline is buying EVERY day of the same stocks: a setup matters only if
  it beats that. Also split by the market's trend and by relative strength.
- **orb**: the pack's ORB rule (15-minute range, midpoint stop, 1R, out at
  3:55 PM, 0.02 a share costs), with the volume, VWAP and market filters.
- **Two periods.** The dates are split into the first two thirds and the
  last third. EDGE means the 95 % interval beats the baseline in BOTH.
  ONLY EARLIER or ONLY RECENT means it held in one part: not reliable.
- Downloads are cached for the day in `trader/cache`, 4 at a time.

What it found on Nov 27 2026 (105 large US stocks), so the user hears it
plainly: **no setup showed an edge in both periods.** Daily: the 20-day
breakout and the 20-day average reclaim did no better than buying any day;
the bull flag beat it only in the last third; oversold and oversold bounce
only in the first two thirds. ORB: every version lost money after costs
(about -0.07R a trade, 47 % winners at 1R), and the volume filter made it
worse, not better. Run it again before relying on any of this.

Say the limits with every result: the list is today's big stocks
(survivorship bias flatters the past), the data is free and unofficial,
overlapping trades make the intervals optimistic, and only 60 days of
5-minute bars exist for free. A past edge is not a promise. Not financial
advice.

## Multi-layer analysis on any asset (`layers.py`)

17 layers a trader would check (structure, several timeframes, Ichimoku,
moving averages, volume, price action, RSI, MACD, ADX, CCI, macro, the
correlation with a benchmark, VIX sentiment, relative strength, 60-day
levels with Fibonacci zones, smart-money breaks of structure, seasonality),
each written as an exact rule that votes +1, -1 or 0 as of a close, on 65
assets: 40 stocks, 8 indices, 6 currencies, 6 commodities, 5 cryptos. The
rules are in the docstring of `layers.py`.

```bash
python3 "${CLAUDE_SKILL_DIR}/layers.py" backtest --write-model   # 10 years, 10-session horizon (~40 s)
python3 "${CLAUDE_SKILL_DIR}/layers.py" backtest --classes crypto --horizon 5
python3 "${CLAUDE_SKILL_DIR}/layers.py" now BTC-USD GC=F AAPL ^GSPC EURUSD=X
```

`backtest` measures, by asset class, how each layer's vote relates to the
next move (IC and t-statistic, in the first two thirds of the dates and in
the last third separately), which layers repeat each other, the return by
share of bullish layers (including "90 % or more agree"), and a score whose
weights are learned on the first two thirds only and tested on the last
third. `now` shows today's layers, that score, how often the price was
higher in that score's quintile out of sample (a measured frequency with its
95 % interval, not a guess), a plan (entry at the close, stop 1.5 ATR,
target 3 ATR) and a verdict: CONFIRM only in the top quintile of a class
whose score held up out of sample, REJECT in the bottom quintile, WAIT
otherwise.

What it found (Nov 2026, Aug 2017 to Nov 2026, out of sample from Oct 2023):

- **Crypto**: trend and momentum layers worked in both periods (Ichimoku,
  RSI, ADX, CCI, volume, correlation with bitcoin; IC about 0.08 to 0.13).
  More bullish layers came before bigger average moves, and the learned score
  held up out of sample (top quintile +2.8 % in 10 days, bottom -1.4 %). The
  gain is in the size of the moves: the price was higher only about half the
  time in every quintile.
- **Indices**: the opposite. The more layers were bullish, the WORSE the next
  10 days (+0.48 % under 30 % bullish down to -0.39 % at 90 % or more, the
  same order out of sample): indices tended to revert.
- **Stocks, currencies, commodities**: no layer held up in both periods;
  no score was validated.
- **The "90 % of layers agree" rule** fired rarely (295 times in 150,000
  days) and only helped in crypto. In indices and commodities it came before
  losses.
- Many layers repeat each other (RSI ~ timeframes 0.81, Ichimoku ~
  timeframes 0.75, CCI ~ SMC 0.75...): counting them separately overstates
  the agreement.

Say with every result: these are measured relations, not promises; the list
is today's assets (survivors), the data is free and unofficial, and futures
are continuous contracts with roll jumps. Layers that cannot be tested with
free history (news, on-chain data, the fear and greed index) are not here:
show them as context, not as evidence. Not financial advice.

## Crypto dashboard (`dashboard.py`)

The layers held up out of sample only in crypto, so the dashboard covers
the 14 cryptos in `layers.py` and nothing else.

```bash
python3 "${CLAUDE_SKILL_DIR}/dashboard.py"                  # ~10 s with a warm cache
python3 "${CLAUDE_SKILL_DIR}/dashboard.py" --risk 0.5 --max-open 3
```

It writes `trader/dashboard.html` (a full page), `trader/dashboard-fragment.html`
(the same without `<html>`/`<head>`, to paste inside another page) and
`trader/dashboard.json` (every number, to read back and explain). The page
is plain HTML and CSS, with no scripts and no external files; it follows
the reader's light or dark mode and fits a phone.

Each run re-learns the weights on the first two thirds of the dates and
re-tests the exact trade it proposes on the last third: a signal when the
score is in the top quintile, entry at the next open, stop 1.5 ATR, target
3 ATR (1:2), out after 10 sessions, at most 3 positions at once (strongest
score first). The cap matters: cryptos fall together, and without it the
worst run of the same rule was -54R instead of -20R.

Measured Nov 2026, Oct 2023 to Nov 2026: 284 trades (~92 a year), 47 %
winners, +0.17R a trade (95 % interval +0.02 to +0.32: thin), profit factor
1.34, worst run -19.7R. The same exits entered on any day: +0.03R. Buying
bitcoin and holding over the same stretch: +109 %, with a -53 % drop. The
plan risks less, and earns less.

**Automatic updates.** `.github/workflows/panel.yml` rebuilds it every 4
hours on GitHub (00:15 UTC, right after the daily crypto close, then every 4
hours) and force-pushes a static site (`--site`: index.html, dashboard.json,
robots.txt that blocks search engines) to the `panel` branch, served by
GitHub Pages (Settings, Pages, branch `panel`, folder root). The page
carries noindex and reloads itself every hour. To embed it in another site,
use an iframe with `sandbox` so the panel cannot run anything there. The
latest numbers can be read without running anything:
`gh api "repos/<owner>/day-trader-skill/contents/dashboard.json?ref=panel" -H "Accept: application/vnd.github.raw"`.
GitHub pauses scheduled workflows in a public repository after 60 days
without activity; re-enable it in the Actions tab if that happens.

When the user asks about entries, run it, read `trader/dashboard.json` and
explain: the verdict, the slot (inside the cap or not), the measured
probability with its interval, the plan and the size at their risk. Say
when there is no signal. Not financial advice.

## Monthly stock factors (`factors.py`)

Stocks are ranked against each other once a month, not timed one by one
like crypto. `factors.py backtest` reads today's ~1,000 most traded US
common stocks, and each month takes the 500 most traded at THAT date
(price $5 or more), so the universe is chosen with what was known then.

```bash
python3 "${CLAUDE_SKILL_DIR}/factors.py" backtest                 # ~2 minutes with a cold cache
python3 "${CLAUDE_SKILL_DIR}/factors.py" backtest --top 300 --pool 600
```

Phase 1 factors, from prices only: 12-1 month momentum, 1-month reversal,
low volatility, distance to the 52-week high, and the 200-day trend. For
each: the monthly rank correlation with next month's return (IC) and its
t-statistic across months, in the first two thirds and the last third, and
the top fifth minus the bottom fifth. Weights come only from factors with
t >= 2 in the first two thirds. If none qualifies there is no score and the
report says so instead of pretending to pick stocks.

What it found (Nov 2026, Nov 2017 to Oct 2026, out of sample from Nov
2023): **no price factor worked** in the 500 most traded US stocks. Every
IC was between -0.05 and +0.02 with t under 2 in both periods. The S&P 500
did +16.9 % a year out of sample; buying the whole universe equally did
+15.9 %. A test plants a factor in synthetic stocks and checks that the
backtest finds it, so the empty result is not a blind spot.

Phase 2 is `fundamentals.py`: the company's own numbers from SEC EDGAR,
point in time (each value used only from the day it was filed; cash flow
quarters derived from year-to-date figures; prices un-adjusted for splits
to get each day's market value).

```bash
SEC_USER_AGENT="Name email" python3 "${CLAUDE_SKILL_DIR}/fundamentals.py" backtest   # ~5 minutes
```

SEC requires a User-Agent with a real name and email. Ask the user which to
use, pass it only in SEC_USER_AGENT (or `sec_user_agent` in the git-ignored
trader/config.json), and never write it into the repository.

What it found (Nov 2026, same months and universe as phase 1): **none of
the 9 fundamental factors worked** either: gross profitability, ROE,
revenue growth, earnings surprise, earnings and free-cash-flow yield, low
leverage, low accruals, low asset growth. The closest, gross profitability
(t 1.9 in the first two thirds), was flat out of sample. Gross profit is
tagged by only about a third of these companies (banks and many service
firms do not report it); the others cover 50 to 91 %. Insider buying (Form
4) is tested separately below.

## Insider trades (`insiders.py`)

The SEC's quarterly Insider Transactions Data Sets hold every Form 4. The
study keeps open-market purchases and sales (sales under a 10b5-1 plan are
left out of the sale signals; trades worth over $5 billion are dropped as
typos) and dates each event by its FILING day, the day the public can know.

```bash
SEC_USER_AGENT="Name email" python3 "${CLAUDE_SKILL_DIR}/insiders.py" backtest   # ~4 minutes the first time
python3 "${CLAUDE_SKILL_DIR}/insiders.py" backtest --horizon 60
```

Entry at the next open; excess over every liquid stock over the same days
at 5, 20 and 60 sessions, after 0.10 % (large, $10M+ a day) or 0.30 %
(small, $1M to $10M) costs; t over filing dates; the verdict rules of
`techniques.py`.

What it found (Nov 2026, filings 2017 to Q1 2026, 255,556 events, prices
for 2,696 of 4,000 stocks):

- **Open-market purchases by insiders of LARGE stocks: WORKS.** +0.52 %
  over the market in 20 sessions (t 3.9) and +1.13 % in 60 (t 4.1), after
  costs. Not every year: negative in 2017, 2019 and 2020, positive in every
  year from 2021. Purchases by non-executive directors were close (+0.65 %
  in 20 sessions, t 4.1) but less consistent across years.
- Purchases of $100k or more, by the CEO or CFO, in clusters of 3 insiders,
  or after a 15 % drop: no edge on their own.
- Small stocks: nothing. A third of the stocks with insider trades have no
  price on Yahoo any more (delisted), so small stocks are the most biased.
- Large voluntary sales and clusters of sellers were not bearish: the stocks
  did slightly BETTER than the market after them (insiders tend to sell
  after a rise, and the rise went on).

Say with every result: survivorship bias, overlapping 60-session windows
make the t-statistics somewhat optimistic, 8 signals x 3 groups x 3
horizons were tested, and an edge that fades for years can come back or
not. Not financial advice.

**Do sales come before BIGGER moves? (`insider_moves.py`).** Sales did not
come before a fall; this asks whether the stock moves more than usual
afterwards (useful for position size or stop distance, not direction).
Same events, per horizon: volatility after the entry over volatility in the
60 sessions before the filing, against the same ratio for every liquid
stock on the same days; and the share of events beyond +/-2 standard
deviations, against the market's share. Signals: any voluntary sale, sales
of $1M or more, 3+ sellers in 30 days, plan-only sales (control) and
purchases (control). It runs on GitHub with the `SEC_USER_AGENT` secret
(workflow "Investigación (ventas de directivos)", on demand; results on the
`research-insiders` branch).

```bash
SEC_USER_AGENT="Name email" python3 "${CLAUDE_SKILL_DIR}/insider_moves.py" backtest
```

What it found (Jan 2027, filings 2017 to Q1 2026, 389,450 events, prices
for 2,748 of 4,000 stocks): **no, the opposite.** After voluntary sales the
stocks moved LESS than usual: volatility over the next 20 sessions was
3.6 % lower (t -24 over all stocks; sales of $1M or more -3.8 %, 3+ sellers
-4.4 %), lower in every year, and big falls (below -2 standard deviations)
were 0.7 points rarer than for the market. At 60 sessions the difference is
gone. Purchases showed the same (-6 %), so most of it is the calendar:
insiders may trade only in the window after earnings, when the 60 sessions
before include the earnings jump and the next 20 usually do not. Plan-only
sales (the control, whose dates are set months earlier) moved about as
usual (-1.4 %). Sales do not warn of bigger moves; they are shown as context
only.

**Watching it going forward (`insider_panel.py`).** Every SEC business day
the scheduled workflow reads the daily form index, the Form 4s of today's
1,000 most traded stocks (refreshed weekly) and keeps the open-market
purchases: one event per stock and filing day, entered at the next open,
and judged at 20 and 60 sessions against SPY over the same days, minus
0.10 %. The log (`insider-log.json`) lives on the `panel` branch next to the
page `acciones.html`; market holidays are skipped. The workflow needs the
repository secret `SEC_USER_AGENT` (Settings, Secrets and variables,
Actions); without it the page is written from the log with a note. The
page also shows the S&P 500's trend (SPY against its 50- and 200-day
averages), its return this year and over 12 months, its worst drop and the
VIX; a "Compras y ventas juntas" section (last 90 days, from the same Form 4s: voluntary sales apart
from 10b5-1 plan sales, stated as context, not a signal; sales are kept 120 days in the log); the purchases that stand out ($1M or more, several insiders, the CEO
or CFO: highlighted for attention, NOT because they did better in the
backtest, they did not); and the cumulative forward record at 20 and 60
sessions as a curve. To read
the latest without running anything:
`gh api "repos/<owner>/day-trader-skill/contents/insider-log.json?ref=panel" -H "Accept: application/vnd.github.raw"`.

## Insider purchases by company size (`midcaps.py`)

Same Form 4 purchases, split by point-in-time market value (shares
outstanding from SEC XBRL x price): small $300M-2B, mid $2-10B, large over
$10B, costs 0.30 / 0.20 / 0.10 %. Excess over all liquid stocks and over
MDY (the mid-cap ETF), at 20 and 60 sessions, 2017 to 2026.

Survivorship is handled, not ignored. Purchases are kept by issuer CIK, so
companies Yahoo no longer prices still count (sized with the Form 4
price): 35 % of events. For each one the SEC submissions history says why
it disappeared: still reporting, acquired (merger proxy, tender offer or
8-K item 2.01), failed (8-K item 1.03 bankruptcy or 3.01 delisting) or
unknown. Three readings: the stocks with prices only; *realistic* (a
missing company counts as the market unless it ended within 90 days of
the purchase: +15 % if acquired, -30 % if failed or unknown); and
*pessimistic* (every missing one -30 %).

Result (60 sessions, any purchase): small +1.17 % (t 3.2, realistic
+0.79), **mid +0.60 % (t 1.8, realistic +0.43): no edge**, large +1.51 %
(t 4.5, realistic +1.20, weak: years disagree). Most missing companies
were acquired (mid: 1,315 acquired, 33 failed of 2,398) and very few ended
within 90 days of the purchase, so the realistic reading is close to the
priced one; the pessimistic one (mid -7.5 %) is a bound, not an estimate.
CEO/CFO purchases in mid caps did WORSE (-1.8 %, t -3.1) but only in
2017-2020; clusters of 3 insiders: nothing. Insider buying is not a
mid-cap method.

## Piotroski F-score and quality + value by size (`midquality.py`)

Mid caps, step 2. Universe built to include the companies that later
disappeared: every SEC filer with $200 million of assets or more at a year
end, 2015 to 2025 (SEC XBRL frames): 7,016 companies, 3,465 of them without
Yahoo prices. Each month end, point in time, the nine-point F-score
(Piotroski 2000) and book-to-market; a score needs every input, so banks
and insurers drop out (about 270 scored mid caps a month). Companies
without prices stay in their band (size from the 10-K public float) and
count as the band average, except in the month they ended: +15 % if
acquired, -30 % if failed or unknown (realistic); -30 % for every end
(pessimistic). Monthly rebalancing, equal weight, costs x turnover.

Hypotheses written before the results, excess per month over the average
scored company of the band (2018 to 2026, 108 months):

| portfolio | small | mid | large |
|---|---|---|---|
| F-score 8-9 | -0.34 (t -1.2) | -0.18 (t -1.0) | -0.07 (t -0.5) |
| cheap third, F 7-9 | -0.73 (t -2.5) | -0.22 (t -1.1) | -0.26 (t -1.1) |
| cheap: F 7-9 minus F 0-3 | +0.06 | +0.06 | -0.06 |
| quality + value top fifth | -0.32 (t -1.3) | +0.03 (t 0.1) | -0.37 (t -1.9) |

Every verdict: NO EDGE, in sample and out of sample alike, and the
realistic and pessimistic readings agree (few scored companies end in a
given month). Against MDY, the mid-cap F 8-9 portfolio made +0.05 % a
month. The classic accounting screens, published in 2000 and 2013, no
longer separate winners from losers in US stocks of any size since 2018.

## Short interest by size (`midshort.py`)

Mid caps, step 3. FINRA's consolidated short interest (api.finra.org,
public, no key): every exchange-listed stock twice a month, 213 dates from
January 2018, each known 12 days after settlement. Shares outstanding from
SEC, point in time. Symbols Yahoo no longer prices are matched to a
company by the issuer CIK of their Form 4s (4,313 of them) and handled as
in `midquality.py`. About 720 mid caps a month; monthly rebalancing, the
top or bottom tenth of each measure, costs x turnover.

Hypotheses written before the results (excess per month over the band
average, realistic; the "high" portfolios were expected to do worse):

| portfolio | small | mid | large |
|---|---|---|---|
| most shorted (median 14.5 % of shares in mid) | +0.42 (t 0.7) | +0.20 (t 0.5) | -0.05 (t -0.2) |
| most days to cover | -0.27 (t -1.0) | -0.30 (t -1.6) | -0.32 (t -2.6), weak |
| biggest rise in short interest | +0.16 | +0.14 | -0.15 |
| least shorted | -0.48 | -0.33 | -0.17 |

No verdict passes. The most shorted mid caps did NOT do worse (2020's
squeezes: +3.25 % a month that year), and the least shorted did not do
better. The only lead is days to cover in large stocks, weak, and selling
short would also pay a borrow fee that is not counted here. As a filter
for purchases (avoid the most shorted), there is no support either.

## Crypto funding-rate carry (`funding.py`)

Long the coin on spot, short its perpetual future: price moves cancel and
the position collects the funding the perpetual pays (or pays it when the
rate is negative). Data: Binance's public archive (data.binance.vision),
every funding payment and the daily spot and perpetual closes, January 2020
to last month, 13 liquid coins. Capital = 2 x notional (1x margin on the
short), taker fees 0.30 % per round trip. Rules written before the results;
cash earns 0. Paper research, no orders.

| rule | yield a year | worst drop | months up | 2020-21 | 2022-23 | 2024-26 | out of sample |
|---|---|---|---|---|---|---|---|
| always BTC + ETH | 6.4 % | -0.8 % | 93 % | 11-19 % | 1-4 % | 1-6 % | 2.5 % |
| switch (in above 10 % a year, out below 0) | 5.6 % | -0.8 % | 65 % | 11-18 % | 0-3 % | 0-6 % | 1.1 % |
| top 3 by funding, weekly | 5.0 % | -1.3 % | 43 % | 10-23 % | -0.3-0.7 % | -0.2-3 % | 0.2 % |

The carry is real and very steady (93 % of months positive, worst drop under
1 %), but it was large only in the 2020-21 bull market; since 2022 it earns
1-6 % a year on capital, below US T-bills and well below CETES for a peso
investor, before exchange-failure risk (FTX, 2022), liquidation risk and
taxes. Chasing the highest funding (top 3) did worse than simply holding
BTC and ETH. Worth watching as a signal: when BTC and ETH funding stays far
above 10 % a year (bull markets), the carry pays; otherwise cash wins.

## Commodities and a base layer in pesos (`baselayer.py`)

Everything in Mexican pesos, monthly, 0.30 % per trade, total-return ETF
prices (they include the cost of rolling futures, which "continuous"
futures prices hide), March 2009 to November 2026. CETES: the 28-day
yield of the first auction of each month from Banxico's SIE API (series
SF43936, free token in BANXICO_TOKEN; 6.2 % a year on average). Without a
token, an approximation from Banxico's target rate minus 0.10 points (a
table in the module), which gave the same results to within 0.01 points a
month. Hypotheses written before the results.

Base layer (excess over CETES; the aim was to beat CETES with a worst drop
under 20 %):

| portfolio | a year | worst drop | beat CETES over 12 months | verdict |
|---|---|---|---|---|
| CETES (Banxico) | 6.2 % | 0 | - | - |
| permanent (25 % CETES, SPY, IEF, GLD) | 9.5 % | -15 % | 65 % | no edge (t 1.7) |
| dual momentum (SPY / EFA / EEM / NAFTRAC or CETES) | 10.6 % | -24 % | 68 % | no edge (t 1.6) |
| trend_4 (SPY, IEF, GLD, DBC above their 10-month average, else CETES) | 8.3 % | -9.5 % | 63 % | no edge (t 1.2) |
| inverse volatility (SPY, EFA, IEF, GLD, DBC) | 10.0 % | -22 % | 68 % | no edge (t 1.8) |
| SPY held in pesos (reference) | 17.6 % | -26 % | 83 % | works (t 3.6) |
| NAFTRAC (reference) | 10.0 % | -28 % | 52 % | no edge |

All four rules earned 2-4 points a year over CETES, none passed the
verdict, and in the last third of the months only trend_4 stayed ahead.
trend_4 had the smallest worst drop (-9.5 %, worst 12 months -4.5 %): the
gentlest step up from CETES. Simply holding the S&P 500 in pesos did best
(the peso's falls in crises cushioned it: in the 24 months the S&P 500 fell
more than 5 % in dollars, it fell 3.5 % in pesos).

Commodities (GLD, SLV, USO, UNG, DBA, DBB, CPER, DBC):
- Holding the basket earned 3.5 % a year in pesos with a -47 % worst drop,
  below CETES. USO lost 95 % and UNG 99.8 % at their worst (roll costs).
- The 10-month trend rule halved the worst drop (-20 %) and doubled the
  return (6.9 %), about CETES; not significant against holding (t 1.4).
  It turned USO from -2.3 % to +8.0 % a year and DBC from 4.8 % to 8.6 %,
  but made gold worse (12.6 % to 8.6 %).
- Top-3 momentum: no better than the basket.
- Gold in the S&P 500's bad months: +1.6 % in dollars (up 62 % of the
  time, t 1.2) and +6.4 % in pesos. A real cushion for a peso investor.
- COT (CFTC public API): speculators at a 3-year extreme LONG, nothing
  next month; at an extreme SHORT, the market kept falling, -1.5 % vs
  usual (t -2.6, 76 episodes): a lead, opposite to the contrarian idea.

`now` in the output gives this month's dual-momentum and trend_4 choice.

**The page (`base_panel.py`, `base.html`).** The scheduled panel workflow
rebuilds it once a month, on the first run after a month closes (base.json
keeps the month it was built for; Yahoo failing leaves last month's page):
this month's trend_4 and dual-momentum decision, each asset against its
10-month average and its 12 months in pesos, and every rule's record since
2009 against CETES. `notify.py` sends one Telegram message ("CAPA BASE")
only when a decision changes, with what it was before, and the daily
summary adds a line. No JavaScript (the Xatue iframe blocks it); linked
from the crypto and insider pages.

## Every classic technical signal, year by year (`techniques.py`)

49 signals a chart reader uses, each an exact rule with a direction (BUY or
SELL): moving-average and MACD crosses, RSI, stochastic, Williams %R, CCI,
Bollinger, Donchian and 52-week breakouts, ADX, Parabolic SAR, Ichimoku,
volume spikes, gaps, candlesticks (engulfing, hammer, shooting star, NR7),
Fibonacci pullbacks. Tested on ~1,000 liquid US stocks over 10 years.

```bash
python3 "${CLAUDE_SKILL_DIR}/techniques.py" backtest            # ~2 minutes with a warm cache
python3 "${CLAUDE_SKILL_DIR}/techniques.py" backtest --horizon 20
```

Each event's return (next open to 1, 5, 10 or 20 sessions later) is taken
against the average of ALL the stocks over the same days, so a rising
market gives no credit, and 0.10 % costs come off. Events of the same day
are averaged first and the t-statistic is over dates. The verdict is strict
because 49 signals are tested at once: WORKS needs |t| >= 3, the same sign
in both halves of the years and in 70 % of the years.

What it found (Nov 2026, Dec 2017 to Oct 2026, 980 stocks): **none of the
49 signals works**, at any horizon. Four BUY signals were REVERSED at 10
sessions (pullback to the 50-day average in an uptrend, Williams %R leaving
-80, crossing above the Ichimoku cloud, MACD crossing its signal line): the
stocks did slightly WORSE than the market after them (-0.2 % after costs).
The only one leaning right was a big-volume up day (+0.28 %, t 2.3, WEAK),
which is what one in 49 would show by chance. Before costs most edges are
under 0.1 %.

## Market climate and company context (`context.py`)

Ten market states and eight company or market splits, all written down in
the code BEFORE any result was seen, with the usual strict reading (|t| >= 3
and the same sign in both halves of the years).

```bash
python3 "${CLAUDE_SKILL_DIR}/context.py" climate                  # ~20 s with a warm cache
SEC_USER_AGENT="Name email" python3 "${CLAUDE_SKILL_DIR}/context.py" insiders   # ~50 min cold (SEC numbers)
```

`climate`: VIX over 30, under 13, a 50 % spike, VIX over the 3-month VIX;
bond fear (MOVE in its top fifth); credit stress (high yield losing to
Treasuries); oil +20 %, gold +8 %, dollar +3 % in 20 sessions; the S&P 500
10 % under its high. Daily Yahoo data over 20 years (range=max returns
MONTHLY bars, which `layers.bars_from_chart` now refuses). `insiders`:
purchases of large stocks split by revenue growth, the last earnings
surprise, debt, profit, cheapness, the 12-month trend, the S&P 500 trend
and the VIX.

What it found (Nov 2026, 2007 to 2026 for the climate, 18,017 insider
purchases for the splits): **no state and no split passed.**

- After VIX over 30 the S&P 500 did +1.7 % in 20 sessions against +0.8 % on
  all days (+5.4 % against +2.5 % in 60): the "fear overshoots" direction,
  but only 16 separate episodes and t under 1.
- The crypto strategy did worse on signals taken during a VIX spike
  (-0.03R over 30 trades), a dollar surge (-0.17R, 15) or an oil shock
  (+0.09R, 29) against about +0.28R otherwise: too few trades to act on.
- Insider purchases did better with the S&P 500 over its 200-day average
  (+0.44 points in 20 sessions, +1.04 in 60, the same sign in both halves)
  and when revenue was growing (+0.48 in 20), but with t under 2. Debt,
  profit, earnings surprise, cheapness and the VIX made no difference.

These are leads to keep in the forward record, not filters to apply.

## What the annual reports say (`textsignals.py`)

The 10-Ks of the 300 most traded companies since 2015 (about 3,000
reports, ~12 minutes the first time, then cached per company), reduced to
numbers fixed before any result: similarity with the previous 10-K on
content words ("Lazy Prices"), tone and uncertainty (a reduced finance word
list), and demand, innovation, supply-risk and geopolitical phrases with
their change from the year before. Each month a stock carries its latest
10-K filed by then. Same monthly test as `fundamentals.py`.

```bash
SEC_USER_AGENT="Name email" python3 "${CLAUDE_SKILL_DIR}/textsignals.py" backtest
```

What it found (Nov 2026, 3,020 reports, Nov 2017 to Oct 2026): **no text
factor passed.** Text similarity (the "Lazy Prices" effect) was flat in
these large stocks. The closest: a POSITIVE tone came before slightly WORSE
months in both periods (IC -0.02 and -0.05, t -1.7 and -2.2), the opposite
of the hypothesis; talk of demand leaned the right way (IC +0.02 and +0.03,
t near 1). Whole-universe returns here (+30 % a year out of sample) show how
much today's most traded stocks flatter the past: survivorship bias.

The top-minus-bottom fifth used to break ties by the next return, which
inflated the spread of factors with many equal values (most reports never
say "record demand"). Fixed, with a test; the ICs and verdicts were not
affected.

## Policy, geopolitics and news (`macro.py`)

Daily indices of narratives, read with a one-day lag (they are published
late): Baker, Bloom and Davis's policy uncertainty (EPU), Caldara and
Iacoviello's geopolitical risk with its acts and threats (GPR, an .xls read
with xlrd when installed), GDELT's share of world news on tariffs, war,
sanctions, inflation and recession and the tone of news on the economy, the
yield curve (10-year against 3-month, from Yahoo; FRED never answers from
here) and inflation expectations (TIP against IEF). 14 states, written down
before any result.

```bash
python3 "${CLAUDE_SKILL_DIR}/macro.py" backtest --no-gdelt
SEC_USER_AGENT="Name email" python3 "${CLAUDE_SKILL_DIR}/macro.py" backtest --insiders --geo
```

GDELT asks for one request a minute and, from a shared address, often
refuses for longer; a theme that keeps failing is skipped with a note.

What it found (Nov 2026, 2007 to 2026, without GDELT): **no state passed**
for the S&P 500, bitcoin or the crypto strategy. For insider purchases,
counting by filing day said "worse at 60 sessions" under high policy
uncertainty and high geopolitical risk, in both halves of the years; but
these states come in few long episodes, so the days are not independent.
Counted by EPISODE: under high geopolitical risk the purchases did worse in
7 of 8 episodes (a lead worth watching); under high policy uncertainty and
inflation fear, mixed. Companies that talk more about geopolitics in their
10-K did not do worse in high-risk months (15 months, IC -0.03, t -0.9).

When a state lasts weeks, judge it by episodes, not by days.

The insider page (`acciones.html`) shows today's geopolitical risk (GPR
30-day average, its place in the last 3 years, spikes of threats or acts)
and warns when it is high; every logged purchase carries `gpr_high` for its
filing day, and the forward record is split by it, so the 7-of-8 lead is
checked on new data. The panel workflow installs xlrd for the .xls.

`.github/workflows/research.yml` reruns `macro.py backtest --insiders` from
GitHub's servers (where GDELT answers) on the 2nd of every month and on
demand, and force-pushes `macro-report.txt`, `macro.json` and the log to the
`research` branch. Read it with
`gh api "repos/<owner>/day-trader-skill/contents/macro-report.txt?ref=research" -H "Accept: application/vnd.github.raw"`.

## Dividend capture for a Mexican resident (`dividends.py`)

Buy a large dividend payer at the close before its ex-dividend date, hold 20 days, sell. Costs for a
persona fisica: commission 0.25 % + IVA per trade; dividend tax 10 % on BMV shares, 20 % on US shares
through the SIC (10 % US withholding with W-8BEN + 10 % ISR); 10 % on the price gain. 30 BMV and 56 US
large payers, 10 years of Yahoo data, extraordinary dividends left out.

- On paper (price unchanged) most Mexican payers beat CETES and most US ones lose: a US payment must
  be 0.73 % of the price just to pay the round trip and the tax; most pay 0.2-0.7 % a quarter.
- In reality the price falls on the ex-date: 1.10 times the dividend in the US, 0.70 in Mexico.
  US: -0.68 % per trade against SPY (t -6.9, 2,221 trades), at every dividend size: it loses.
  Mexico, all sizes: +0.20 % (t 0.8), no edge; payments under 1 % of the price lose.
- Mexico, payments of 2 % of the price or more: +1.64 % per trade against NAFTRAC (t 3.3, 102 trades),
  both halves (+1.58 %, +1.74 %), 9 of 10 years positive, not one company (without OMA +1.36 %, t 2.5);
  the price drops on Yahoo's ex-date, not the day before. With the capital in 4 parts and the rest in
  CETES: 12.7 % a year against CETES 8.0 % (2017-2025), worst year +4.7 %, behind CETES in 2022 and 2024.
  Worst single trade -11.8 %. Survivors only, no bid-ask spread: treat it as a paper candidate.

Timing (when the price moves; every dividend inside a window added back, so quarterly payers are fair):
- Mexico, 2 % or more: flat from 90 trading days before the ex-date (the announcement at the April
  assembly is not priced in ahead), +1.2 % against NAFTRAC on the ex-date (the price falls about 65 %
  of the dividend) and +1.4 % more over the next 15 days. Robust windows: in -1 out +5 (+0.95 %, t 3.4),
  in -20 out +20 (+2.49 %, t 3.4), both halves, all years. Held 7 to 40 days the rule makes 11-13 % a
  year; 7 days has the smallest worst trade (-7.9 %) and worst year (+7.4 %).
- Mexico, under 1 %: the price runs up 3 % in the 90 days before the ex-date and stalls after; selling
  before it (in -20, out -2, no dividend tax) +0.87 % net, t 1.9: weak.
- US, all sizes: nothing beats costs (best +0.20 %, t 0.8). With Nasdaq dates (14 companies, 480
  dividends; about 20 days announcement to ex-date and 20 ex-date to payment): the stock gains +0.78 %
  between the announcement and the ex-date against +0.23 % for the same window away from any dividend,
  about half a point, less than the 0.58 % round trip. Nothing at the payment date. Many announce with
  earnings, so the announcement day mixes both. The high-yield US groups fall before the ex-date
  because a falling price raises the yield that sorts them, not because of the dividend.
- Mexico has no public announcement dates (the BMV notices load by script) and pays about on the
  ex-date, so its calendar runs 90 days back instead.

**Live, on paper (`dividend_panel.py`, dividendos.html on the panel, once a day).** The Mexican
rule held 7 days (20 followed too). A seasonal calendar: each company's ex-dates of the last 3 years
moved to the coming year give a window (Yahoo has no announced dates; the exact one is in the BMV
notice); notify.py sends a heads-up 21 days before a window whose usual payment is 2 % of the price or
more. A paper ledger that starts on its first run and never fills the past: a qualifying ex-date is
recorded at the close before it, closed 7 and 20 days later after costs and taxes, against NAFTRAC
and CETES; each opening and closing is a Telegram message. The ledger lives in dividendos.json on
the panel branch.

`python3 dividends.py --days 20 --html dividendos.html` prints the tables and writes the Spanish page;
Nasdaq dates need api.nasdaq.com (skipped without it).

## Mexican mutual funds: returns, portfolios and fees (`funds.py`, `fund_panel.py`)

Five Spanish pages (plus one per fund) on the panel, rebuilt once a month (from day 10, when the operators have published
the previous month's documents; retried weekly while a source fails) and redrawn on every run:

- **fondos.html, returns.** Every .MX mutual-fund series Yahoo Finance lists for GBM, BBVA, Banorte,
  Santander, Actinver, Sura, Scotia, Valmex and Monex (found by each operator's ticker prefixes). One
  row per fund (the series with the longest history, skipping series with a one-day jump of 25 % or
  more): 3-month annualized, 12-month, 3- and 5-year yearly returns, worst drop, volatility. Grouped by
  how the price moves: debt (volatility under 2.5 %), mixed (2.5 to 8 %), dollar (correlation with
  USD/MXN above 0.5) and equity.
- **carteras.html, official portfolios.** GBM and Sura monthly portfolio PDFs, Valmex's monthly page per
  fund and BBVA's fact sheets (top 10 only). A portfolio is used only if its lines add up to 100 % (BBVA:
  the sheet's own top-10 total). Composition by the document's section titles (Valmex's codes take the
  title GBM and Sura give the same code), one level of look-through into same-operator funds (labeled as a
  calculation), and pairs of funds that share 50 % or more of their named positions.
- **comisiones.html, fees against ETFs.** Total yearly fee per series from each fund's DICI (GBM, Sura;
  representative series as the DICI marks it) and Valmex's monthly Razones financieras; ETF costs from
  Vanguard México (its GraphQL product list) and iShares/BlackRock México (product screener); other
  issuers stay "no encontrado". Which series a persona física gets: Sura's DICI header per series, the GBM
  service guide rule (series BO), Valmex's FI series. The cumulative difference on $100,000 is labeled as
  a calculation (fee x years, minus buying and selling the ETFs once at 0.25 % + IVA, GBM's guide).

- **perfiles.html, risk 1 to 5 and example profiles (`fund_risk.py`).** Level by price (the higher of
  1-year volatility, cuts 1 / 3 / 8 / 16 %, and the 5-year worst drop, cuts 1 / 5 / 15 / 35 %), +1 when the
  4 largest single stocks or FIBRAs weigh over 50 %, at least 3 for a fund that moves with USD/MXN, and
  the official market-risk rating printed in the DICI or Valmex's ratios (CNBV 1 to 7, put on this scale
  by a correspondence shown on the page) when it says more risk. Each fund with 60 % or more in ETFs is
  compared with the same ETFs bought and held in pesos (Yahoo prices: the SIC listing, the listings
  Vanguard publishes or the single ETF Yahoo finds for the ticker; net of buying and selling once), against
  the fund's persona física series when Yahoo lists it. Three example profiles (low, medium, high) on fixed
  weights by level: a calculation with each level's median returns, and a paper record from the first
  build that is never filled backwards. A fondos.json without risk levels is rebuilt on the next run.
- **fichas.html and one ficha per fund (`fund_cards.py`).** A page per fund (`ficha-<operator>-<fund>.html`,
  every fund with prices or a portfolio), linked from every fund table: returns of its longest series and of
  each series (with the DICI fee when the series name matches) against CETES; risk level 1 to 5 and why,
  the official rating as printed and which example profiles take it; five risk types computed on the last
  portfolio (interest rates: fixed-rate government bonds and their average years to maturity read from the
  YYMMDD series, floating rate, CETES and repos; credit: company, bank, state and paraestatal debt and the
  ratings printed; shares; the dollar: positions in another currency by code or section title, plus the
  price's 2-year correlation with USD/MXN; concentration); composition and the 10 largest positions with the
  document link and date; fees; similar portfolios. Positions are classified by the document's "tipo de
  valor" code; BBVA's fact sheets, without codes, by issuer prefix (BONOS, UDIBONO, CETES, BONDES), UMS,
  "Reporto" and "Fondo ..." descriptions, issuers the other documents list as shares or ETFs, and
  descriptions that start with "Acciones" or "Bonos" (their own kind); the rest stays "Sin clasificar". A
  fund without a portfolio says why (operator not read, Valmex 403, chart only, no portfolio by that name).
  perfiles.html adds what each example profile holds: every fund of a level with the same weight, funds of
  the same operator opened one level, as a share of the part with a known portfolio (shown).
- **Matching a portfolio to its prices.** Yahoo names a series "FUND SERIES" or by the fund's legal name
  ("Gbm 118, S.A. de C.V., ..."). A legal name belongs to the longest fund name from the operators'
  documents that starts the symbol and leaves a series code of 5 characters or less; nothing is matched by
  a similar name. Each series keeps the resolved name in fondos.json ("fund"; a file without it is rebuilt
  on the next run). carteras.html lists the portfolios with no returns row and what the search found:
  series without prices, no series with that name, or a key Yahoo gives to another fund's series. In December
  2026 none of the 10 had prices: GBM FMSKIN, GMP, GMP+, GWPYSR, Sura SUR-FIB and BBVA BBVANSH, BBVARVE,
  BBVARVG are listed without prices, GBMMOD and B+EDUCA are not listed, and BBVARVE.MX is series E of BBVARV
  (its daily returns match BBVARV's other series, correlation 1.00 over 2 years).

Only what the documents say is shown; nothing is estimated. Each source that fails (a timeout, a site
that refuses automated requests with 403) is listed at the top of the pages and keeps last month's data;
no other identity is tried. Banorte, Santander, Actinver, Scotia and Monex portfolios are not read for
that reason. Needs `pdftotext` (poppler-utils). The data lives in fondos.json on the panel branch.
Education, not advice.

## Decision summary and confidence tests (`summary_panel.py`, `confidence.py`)

Two pages and a journal, rebuilt every 4 hours after the other pages (step "Decision summary" in `panel.yml`).

- **confidence.py -> confidence.json.** Three tests on data the panel already publishes, nothing new fitted:
  - *Luck test*: probabilistic Sharpe (allows for skew and fat tails), the deflated Sharpe for the 4 base
    rules tried together, and the years of data needed to tell the edge from luck at 95 % ((1.96 / Sharpe)^2).
  - *Block Monte Carlo*: 10,000 paths of 12-month blocks of the real history, the same blocks for the rule
    and for CETES; chance of ending above CETES at 1, 3, 5 and 10 years and the 5 % worst drop.
  - *Shuffle*: the crypto strategy's out-of-sample trades in 10,000 random orders (expected bad run) and one
    year of trades resampled (chance of a losing year).
  - Fund profiles rebuilt from monthly Yahoo prices of every fund in the paper record's risk groups (equal
    weight, a group counts from 3 funds, moves over 25 % in a month dropped as price errors, from 2018) against
    CETES of the same months. Prices are fetched again only when fondos.json is rebuilt.
  - Insider purchases, live log: mean excess at 20 sessions and the purchases needed to see the study's +0.52 %.
- Results on 2026-12-15 (calculation): SPY in pesos needs 5 of 17.7 years and beats CETES in 83 % of 1-year
  paths; the base rules need 20 to 42 years (none passed its out-of-sample test); crypto has 2.9 of 4.6 years,
  real worst run -23.1R (worse than 97 % of random orders, losses cluster), 1 in 100 orders reaches -26.1R (about
  -13 % of capital at 0.5 % a trade); fund profiles 2018-02 to 2026-11: Bajo 5.8 %, Medio 5.3 %, Alto 4.7 % a year
  against CETES 8.0 %; over the last 3 years 7.4 / 8.4 / 10.4 % against CETES 9.0 % (the 12-month CETES figure
  is not the right comparison for a 3-year return).
- **summary_panel.py -> resumen.html, confianza.html, journal.json.** The summary: environment (CETES, USD/MXN,
  SPY, VIX, geopolitical risk, bitcoin), what each rule says today with its test, years with data / needed and
  chance of beating CETES, the profiles against CETES of the same months, what changed in the week, coming dates
  (Banxico from its official yearly PDF calendar, the Fed from federalreserve.gov, dividend windows) and a
  checklist. Times in Mexico City (UTC-6).
- **Decision journal.** Once per Mexico City day: the base rules' mixes, SPY, the crypto verdicts and the prices
  to score them. Each day is scored 1 and 3 months later in pesos against CETES of the same days (CETES accrues
  rate x days / 365, calculation); crypto confirmations at 10 days against all coins. A day with a missing
  price is not stored. It starts on its first run and is never filled backwards.
- A source that fails keeps the previous data and is listed on the page; the calendars refresh once a month.

## Risk-parity fund profiles (`riskparity.py`)

Run by confidence.py; shown on perfiles.html and confianza.html. Hypothesis written before any result: at the
same volatility as each fixed profile, a risk-parity mix of the 4 fund categories (Deuda, Mixto / deuda larga,
Dólar/internacional, Renta variable; all the paper record's funds in each, equal parts) has a higher return and
a smaller worst drop, with t >= 2 on the monthly difference. Every month, with only the 36 months before it:
equal-risk-contribution weights, then the share of that mix (the rest in Deuda) whose volatility matches the
fixed profile over those months; no leverage; applied to the next month.

Result, 2021-02 to 2026-11, 70 months (calculation): average weights Deuda 75 %, Mixto 11 %, Dólar 8 %, Renta
variable 6 %. Bajo 6.11 % a year against 6.25 % fixed (t -0.43); Medio and Alto cannot reach their volatility
without leverage, so both are the plain risk-parity mix: 6.02 % a year, worst drop -0.3 %, against 5.82 % / -2.3 %
(Medio) and 5.65 % / -9.8 % (Alto) fixed (t 0.39 and 0.20). Much less risk for the same return, but no edge
proven, and CETES did 8.47 % a year over the same months: no profile beat it.

## Look-ahead check (`lookahead.py`)

Once a month, in the panel run (lookahead.json, shown on confianza.html): does any rule use data it could not
have had on the day it decided? Each calculation is run again with the data CUT at an earlier date and compared
with the full-data answer for that date (the idea of freqtrade's lookahead analysis, reimplemented):
the 17 crypto layers on sampled days (coin and context prices deleted after the day), the learned weights and
thresholds with the out-of-sample rows deleted, the crypto trades re-run on cut data, the base rules' decision
at the close of a month against the "next month" decision of a study cut there, the risk-parity mix for the next
month, and the insider log's entry after the filing day. A check that differs is listed with the day and the
values and leaves a warning on the run page; nothing is corrected silently. Planted leaks (a centred 50-day
average, next month's momentum) are caught in the tests. First run, 2026-12-16: 0 differences in all six.

## Savings plan with inflation and contributions (`plan_panel.py`)

`plan.html`: what $1,000 a month (rising with inflation, so the same in pesos of today) or $100,000 once became
or could become, in pesos of today, for CETES, the S&P 500 in pesos, NAFTRAC, the base rules (base.json, from
2009) and the fund profiles (confidence.json, from 2018). Inflation is the INPC general index from Banxico's
SIE API (series SP1, BANXICO_TOKEN), read at most once a month and kept in plan.json.

- What really happened: starting 1, 3, 5, 10 and 15 years ago, month by month, to the last month.
- What could happen in 1, 3, 5 and 10 years: 10,000 paths of 12-month blocks, the same blocks for every option
  and for inflation; median, 1 in 10 worst and best, chance of ending with less purchasing power than what was
  put in, chance of beating CETES.
- Results scale with the amount. Taxes are not counted; the history starts in March 2009, after the 2008 drop,
  which flatters stocks.
- 2026-12-16 (calculation): inflation 3.9 % in 12 months, 4.3 % a year since 2009. $1,000 a month for the last
  10 years: CETES $142,382, S&P 500 in pesos $198,477, NAFTRAC $156,992 of today, for $120,000 put in.

## Odds of a move (`odds.py`)

`probabilidades.html`: for the 14 coins (in dollars) and the S&P 500 in pesos (SPY x USD/MXN), NAFTRAC, the dollar
in pesos and gold in pesos (GLD x USD/MXN), from 10 years of daily Yahoo prices, rebuilt once a Mexico City day
(odds.json keeps the forecast record):

- How often it went up after 1 week, 1 month, 3 months and 1 year, with a 95 % interval that counts only
  non-overlapping windows, and the median change.
- How far it can move: the 8-in-10 range for 1 week, 1 month and 3 months, scaled to today's volatility (EWMA,
  lambda 0.94, known at each close). Checked out of sample: ranges built on the first two thirds of the history,
  share of the last third that landed inside.
- What it touches first within 91 days: the high at +L % or the low at -L % (crypto 10/20/30 %, the rest 3/5/10 %),
  a day that reaches both counted apart, median days to the touch.
- Whether a signal changes the odds of going up in 1 and 3 months: above the 200-day average, up over 12 months.
  Needs |z| >= 3 (sample size = non-overlapping windows) and the same sign in both halves. The crypto panel's
  score quintiles (out of sample) are shown next to it.
- A record: each day's 1-month range per asset; the page shows how many landed inside once 20 have matured.

First run (2026-12-16, calculation): none of the 72 signal tests changes the odds (largest |z| 1.6). The 1-month
range landed inside 79 % of the time out of sample on average (3 points from the 80 % target per asset; 10 points
without the volatility scaling). At 1 year, 5 of 18 assets went up in more than 6 periods in 10 (S&P 500 in pesos
81 %, interval 46 to 95 % with 8 independent years). Bitcoin at 1 month: 55 % (46 to 63 %). The size of a move can
be estimated; its direction could not.

## Reading aids on every page (`ux.py`)

Every page goes through `ux.finish()` before it is written (no JavaScript; the pages run in a sandboxed iframe).

- Best of each comparison: the page builders mark which columns compare and which way wins (highest return,
  smallest drop, lowest volatility or fee) with invisible HTML comments in the headers. The best cell of each
  column (or row, in the plan tables) turns green and bold; cells below CETES of the same period get a light red
  background, against the table's CETES row or column, or the "profile / CETES" pair in the same cell. A cell
  below CETES is never marked best; CETES itself is marked when it beats everything. Rows with doubtful prices
  (jumps over 25 % in a day) do not compete. More than 3 ties (many funds at "0 %") mark nothing. Each marked
  table says what the colours mean and that it is not a recommendation. Only the printed numbers are compared.
- The fund return tables (fondos.html) have a CETES row: 12, 36 and 60 months to the last closed month, from
  the monthly CETES rates in base.json.
- Glossary: about 60 terms and abbreviations (CETES, volatility, worst drop, Sharpe, ETF, SIC, FIBRA, reporto,
  BONDES, DICI, series, R, ATR, RSI...) link to `glosario.html#term`, with the definition in the link's title, so it
  shows on mouse-over like an Excel comment and opens the glossary on a phone. Every table header is linked, and
  the first appearance elsewhere on the page; never inside a link, a `<summary>`, a chart or the title. The
  definitions that describe this panel's own rules are taken from the code (categories, base rules, stop).
  `summary_panel.py` writes `glosario.html` on each run (or `python3 ux.py --site DIR`).

## Alerts by Telegram and email (`notify.py`)

Runs at the end of every scheduled panel build. Each thing is sent once:
a coin that ENTERS the CONFIRM verdict inside the position cap (not again
while it stays there), an insider purchase of $1M or more or by two or more
insiders (marked "in observation", with the geopolitical warning when that
day's risk was high), a daily summary on the first run after 00:00 UTC, and
a failure notice when the build breaks. The first run records what is
already there without sending it. The state (`alerts-state.json`) lives on
the `panel` branch.

Recipients and credentials are repository secrets only:
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_IDS` (comma-separated), `SMTP_HOST`,
`SMTP_PORT` (465 SSL, else STARTTLS), `SMTP_USER`, `SMTP_PASSWORD`,
`ALERT_EMAILS` (comma-separated, sent as Bcc), `ALERT_FROM` (optional). A
channel without its secrets is skipped, and a failed send never fails the
panel. `.github/workflows/alerts-test.yml` sends one test message by hand.
`python3 notify.py --site site --state s.json --dry-run` prints instead.

Reliability:
- Every send is logged ("Sent ... to Telegram (2 chats)"), without the secrets. A run with no channel
  configured, or a send that fails, leaves a warning on the GitHub run page; the hand test
  (`--test`) fails the run instead, naming the missing secrets.
- `--partial funds,summary`: the steps marked continue-on-error do not stop the panel, so the failure
  notice never fires for them. The step "Partial failure notice" says which part failed, at most once a
  Mexico City day per part (remembered in `alerts-state.json`).
- `watchdog.yml` runs every 2 hours. GitHub skips scheduled runs when it is busy (in December 2026 the
  panel, set for every 4 hours, went up to 11 hours without one), so when the published panel is more than
  5 hours old and no panel run is queued or running, the watchdog starts one (workflow_dispatch). It sends
  the Telegram / email notice only when the panel is more than 10 hours old, that is, when a restart did not
  help.
- The panel runs at minute 37, away from the top of the hour, when GitHub delays scheduled runs most.
- Pages and the daily summary show Mexico City time (UTC-6); the daily crypto candle closes at 18:00 there.
- Late data: when a coin's last bar is older than the last finished crypto day (yesterday in UTC), the
  crypto page, the decision summary and the daily Telegram summary say so, and whether Yahoo listed that day
  with no close ("vela vacía") or has not published it.
- Empty crypto candle rebuilt from Yahoo's hours: when Yahoo lists a finished crypto day with no close (it
  happened for all 14 coins on 23 Dec 2026, and the day stayed empty while the next one was filled), the
  dashboard rebuilds that day from Yahoo's own 1-hour bars, only if all 24 hours are there: open of the
  first hour, highest high, lowest low, close of the last hour. Hourly volume adds up to far less than the
  daily figure, so it is scaled by the median daily / hourly ratio of the days both cover (a calculation).
  The crypto page, the decision summary and the Telegram summary say which day was rebuilt; a day with
  missing hours stays out and is reported as late data.

## Steps

1. Make sure `trader/plan.json` is today's plan from `/trader-exit`. If there
   is none, run that first, or pass the plan as flags.
2. Run `timemachine.py run --write`. Add `--until 15:55` when the plan has a
   flat-by time, so "neither" means still open at the time you would get out.
3. Tell the user, in this order: the four odds, the median and the 5 to 95
   range of the price at the close, the average R, the history line, then the
   verdict line and any line under it exactly as printed. Say the seed.
4. If the verdict is a coin flip or close to break-even, say so plainly. Do
   not dress it up. If the history and the replays disagree, say that too.
5. Say once that this is built from the last 60 days and is not a prediction.
   Earnings, news and halts can do things those 60 days never did. Check
   `/trader-news` for the stock before going on.
6. If the user still wants the trade, hand off to `/trader-budget` to size it.

## Example: the reel

TSLA, Monday 2026-10-19. The 15-minute opening range is 354.47 to 362.18.
The 10:10 bar closes above it: entry 364.18 at 10:15 AM (bar 8), stop 358.32
(the range midpoint, rounded down), target 370.04 (1R, risk 5.86 a share).

```
10,000 replays of the rest of the session, 10:15 AM to 4:00 PM (69 five-minute bars), seed 19.
  target first   29.4 %
  stop first     25.5 %
  neither        45.1 %   still open at 4:00 PM
  green          51.7 %   target first, or above the entry at 4:00 PM
  Price at 4:00 PM: median 364.36, 90 % of replays between 355.54 and 373.54.
  Average R: +0.034
History: the same rule on each of those 59 real sessions fired 33 times:
13 target, 15 stop, 5 neither. Average R -0.062.
Close to a coin flip: target first 29.4 % vs stop first 25.5 %.
45.1 % of the replays hit neither by 4:00 PM; the price at 4:00 PM decides those.
```

At 1R the target has to come first in half of the replays that hit one
side. It did in 53.6 %. The replays came out close to a coin flip, and the
real history was slightly worse than even. That is the honest answer for this setup, and it is what
the user should hear before `/trader-budget` sizes 8 shares.

## Rules

- Every number comes from the run. Never round a coin flip up into an edge.
- The verdict line and the lines under it are printed by the tool. Repeat
  them, do not rewrite them. Never judge a 2R or 3R plan by target first vs
  stop first alone: the verdict already weighs the target's R.
- Simulated odds are not predictions and not promises. Say it once, plainly.
- Free Yahoo data is unofficial and can lag. Bars are 5-minute bars, checked
  bar by bar, never tick by tick and never real time.
- Always say the seed, so any run can be repeated.
- One plan per run. A changed entry, stop, target or date is a new run.

## What it never does

It never places an order, never sizes a position, never changes the plan,
and never calls a result a sure thing. It never prints a P&L or a profit.
It never uses a bar that has not closed yet, and never mixes today's bars
into the pool.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
