# **Grid Trading Bot — Paper Trading on OKX Prices**

Author: [PARVAUX]

Date: 18 April 2026 (checked and corrected in December 2026: see [Corrections](#corrections-december-2026))

Tech Stack: Python, ccxt, OKX API

A grid bot that follows live OKX prices and keeps its books on paper (no orders are sent), a backtester that runs the same grid logic on past prices, and a study of how that grid did over every 30-, 60- and 90-day window since 2023. Live trading was taken out of this version ([section 6](#6-live-trading-not-in-this-version)).

# **IMPORTANT LEGAL DISCLAIMER AND RISK DISCLOSURE**

**1. GENERAL DISCLAIMER**

The content, signals, data, and software provided herein (collectively, the "System") are for informational, educational, and research purposes only. The Creator and associated contributors (the "Authors") are not registered financial advisors, broker-dealers, or investment professionals. Nothing in this System constitutes personalized investment advice, a recommendation to buy, sell, or hold any security or cryptocurrency, or a solicitation of any offer to buy or sell any financial instruments.

**2. NO FIDUCIARY DUTY**

You acknowledge that no fiduciary relationship exists between you and the Authors. All investment decisions are made solely by you at your own discretion and risk. You agree to consult with a qualified, licensed financial advisor or tax professional before making any financial decisions based on the outputs of this System.

**3. RISK OF LOSS (CRYPTOCURRENCY)**

Trading in cryptocurrency markets, particularly **Bitcoin (BTC)**, involves a high degree of risk and may not be suitable for all investors.

* **Volatility Risk:** Bitcoin is extremely volatile and can experience 50%+ drawdowns within weeks. You may sustain a total loss of your initial invested capital.

* **Grid Trading Risk:** Grid trading strategies profit from sideways/ranging markets. During strong directional trends, grid bots will accumulate losing positions (buying into a crash or selling into a rally). Historical backtests do not guarantee future performance.

* **Regulatory Risk:** Cryptocurrency regulations vary by jurisdiction and may change without notice, potentially affecting your ability to trade, hold, or withdraw BTC.

* **Custodial Risk:** Digital assets may be lost due to exchange failures, hacking incidents, or loss of private keys.

* **Leverage Risk:** If leverage is used, losses are amplified proportionally. A leveraged grid bot can be liquidated during extreme market moves.

**4. HYPOTHETICAL PERFORMANCE DISCLOSURE**

The results presented in this project, including backtests and historical simulations, are hypothetical. Hypothetical or simulated performance results have certain inherent limitations. Unlike an actual performance record, simulated results do not represent actual trading. Also, since the trades have not actually been executed, the results may have under- or over-compensated for the impact, if any, of certain market factors, such as lack of liquidity. No representation is being made that any account will or is likely to achieve profits or losses similar to those shown. Past performance is not necessarily indicative of future results.

**5. ALGORITHMIC AND TECHNICAL RISKS**

The System relies on real-time price data from OKX via the ccxt library and third-party APIs.

The bot relies on external API data which may be delayed, inaccurate, or unavailable. The Authors do not guarantee the accuracy, timeliness, or completeness of the data.

Network outages, exchange downtime, or API rate limits may cause the bot to miss trades or behave unexpectedly.



**6. LIMITATION OF LIABILITY**

**IN NO EVENT SHALL THE AUTHORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SYSTEM, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.**


**7. "AS-IS" SOFTWARE WARRANTY**

**THIS SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE, AND NON-INFRINGEMENT.**

**BY USING THIS SOFTWARE, YOU AGREE TO ASSUME ALL RISKS ASSOCIATED WITH YOUR INVESTMENT DECISIONS AND HARDWARE USAGE, RELEASING THE AUTHOR (PARVAUX) FROM ANY LIABILITY REGARDING YOUR FINANCIAL OUTCOMES OR SYSTEM INTEGRITY.**


=============================================================================

## **1. What is Grid Trading?**

Grid trading profits from **price oscillation within a defined range**. Instead of predicting direction, it systematically buys low and sells high across a grid of price levels.

```
$77,000 ─── SELL
$76,000 ─── SELL
$75,000 ─── SELL
$74,000 ─── ← current price
$73,000 ─── BUY
$72,000 ─── BUY
$71,000 ─── BUY
$70,000 ─── BUY
```

**How it works:**
1. Define a price range and number of grid levels
2. Buy orders placed below current price, sell orders above (the level nearest the current price carries no order)
3. Price drops to a buy level → bot buys, places sell one level up
4. Price rises to a sell level → bot sells, places buy one level down
5. Each buy→sell cycle = profit (grid spread minus fees)

What is sold above the starting price has to be owned first: the bot buys that inventory at the starting price. A grid therefore starts partly in the coin and partly in USDT.

## **2. Backtest Results**

The bot's suggested grid (10 grids, ±5% around the price at the start, geometric spacing, 0.1% fee, stop at a 10% drawdown) was run on BTC/USDT over every 30-, 60- and 90-day window that starts at midnight UTC and fits between 2023-01-01 and 2026-12-27 (the last 30-day window starts on 2026-11-28). The prices are 419,616 five-minute candles from OKX. Each window starts fresh, with the grid centred on its own first price.

Two words used below. A *candle* is the summary of five minutes of trading: the price it opened at, its high, its low and the price it closed at. *Drawdown* is the fall from the best value reached so far.

| | 30 days | 60 days | 90 days |
|---|---|---|---|
| Windows | 1,428 | 1,398 | 1,368 |
| Grid: median (the middle result) | +1.8% | +1.6% | -2.2% |
| Grid: average | -0.4% | -0.6% | -1.2% |
| Buy & hold: median | +1.7% | +4.1% | +6.3% |
| Buy & hold: average | +3.0% | +6.7% | +10.6% |
| Windows in which the grid did better than buy & hold | 52% | 42% | 41% |
| Windows that lost money: grid / buy & hold | 35% / 44% | 44% / 43% | 53% / 40% |
| Grid: lowest and highest result | -10.1% / +11.9% | -10.1% / +16.0% | -10.1% / +19.9% |
| Buy & hold: lowest and highest result | -43.5% / +58.7% | -49.6% / +74.8% | -47.7% / +84.1% |
| Windows ended early by the 10% drawdown stop | 30% | 44% | 54% |

The same windows by what the price did over them:

| Window | Over the window, the price | Windows | Grid: median | Buy & hold: median | Grid did better | Ended by the stop |
|--------|----------------------------|---------|--------------|--------------------|-----------------|-------------------|
| 30 days | rose more than 5% | 572 | +2.8% | +13.4% | 4% | 9% |
| 30 days | stayed within 5% | 467 | +3.4% | -0.2% | 84% | 13% |
| 30 days | fell more than 5% | 389 | -8.6% | -11.7% | 86% | 84% |
| 60 days | rose more than 5% | 683 | +3.4% | +22.4% | 6% | 12% |
| 60 days | stayed within 5% | 272 | +2.3% | -1.0% | 56% | 43% |
| 60 days | fell more than 5% | 443 | -8.0% | -15.2% | 90% | 95% |
| 90 days | rose more than 5% | 710 | +3.1% | +26.7% | 5% | 23% |
| 90 days | stayed within 5% | 183 | -4.5% | +0.4% | 43% | 61% |
| 90 days | fell more than 5% | 475 | -6.8% | -16.3% | 94% | 98% |

![Every 30-day window: the grid's result against buying and holding](results/grid_vs_hold.png)

**The drawdown stop.** The stop caps the loss at about 10% below the best value reached, and it ends many windows early. The same grid without it:

| | 30 days | 60 days | 90 days |
|---|---|---|---|
| Grid without the stop: median | +2.4% | +3.0% | +3.1% |
| Grid without the stop: average | -0.3% | -0.3% | +0.0% |
| Did better than buy & hold | 60% | 54% | 52% |
| Lost money | 27% | 29% | 31% |
| Lowest and highest result | -42.7% / +11.9% | -47.7% / +17.5% | -44.4% / +22.0% |
| Of the windows the stop ended, those that ended higher than they would have without it | 47% | 47% | 41% |

**What these numbers rest on.**

- Neighbouring windows share most of their days, so the windows are not independent results: the period holds 48 thirty-day stretches end to end, 24 of sixty days and 16 of ninety.
- A candle gives only four prices. Orders are taken to fill at their own level as the price passes it, and the stop to sell at the price where its limit is reached. That is what a bot looking at the price every 5 seconds gets, unless the fall is faster than that. At the other extreme, with the stop selling at the low of the candle in which its limit is passed, the lowest result is -17.4%, the grid did better than buy & hold in 49% / 39% / 39% of the windows, and its averages are -0.7% / -1.1% / -1.8% (30 / 60 / 90 days).
- Buy & hold is the change in the price over the window, with no fee.
- The settings are the ones the bot suggests. The earlier version of this page called them its best configuration after looking at windows that ended in April 2026, and those days are part of this period.

`python evaluate.py` produces these numbers and the figure in [`results/`](results/).

## **3. Prerequisites**

**a. Python 3.11+**

**b. The libraries in `requirements.txt`** (ccxt for the prices; numpy and matplotlib for the window study)
```bash
pip install -r requirements.txt
```

No OKX account is needed: the bot only reads public prices.

## **4. Quick Start**

```bash
# Clone the repo
git clone https://github.com/Guannings/gridbot.git
cd gridbot

# Install dependencies
pip install -r requirements.txt

# Run the bot (paper trading)
python grid_bot.py
```

The interactive setup will walk you through: pair selection, grid range, number of grids, spacing mode, investment amount, and safety settings. After setup, you can **run a backtest with your exact config** before starting — pick any period (30, 90, 180, 365 days) to see how your settings would have performed historically. That run uses the range you have just chosen from today's price, which was not known at the time; a grid started then would have been set around the price of that day. The backtester says so when the price at the start of the period was outside your range.

## **5. Backtesting**

```bash
# Single backtest with defaults (the last 30 days)
python backtest.py --days 30

# Custom backtest
python backtest.py --grids 10 --range-pct 5 --geometric --days 60

# A window that ends on a given day, so that the run can be repeated
python backtest.py --grids 10 --range-pct 5 --geometric --days 30 --end 2026-04-14

# Without the bot's 10% drawdown stop
python backtest.py --days 30 --max-drawdown 0

# Parameter sweep — every combination on the same window, highest return first
python backtest.py --sweep --days 30

# Test on ETH
python backtest.py --symbol ETH/USDT --sweep --days 30

# Every 30-, 60- and 90-day window since 2023 (section 2)
python evaluate.py
```

The backtester runs the same grid code as the bot (`grid_engine.py`). When no range is given, the grid is centred on the price at the start of the window. The setting at the top of a sweep was picked by looking at those same days.

## **6. Live Trading: Not in This Version**

The bot runs on paper only. The earlier version could send real limit orders to OKX, but it kept its books from the prices it saw and never read back what the exchange had actually filled, so its books and the account could drift apart. That part was taken out in December 2026.

Before real orders can come back, the bot has to:

1. buy its starting inventory on the exchange (the earlier version only booked that purchase on paper);
2. take its fills from the exchange's own record of each order, not from the price passing a level;
3. read the account's balances back and stop when they disagree with its books;
4. reload its state after a restart, instead of laying a second grid over orders still resting;
5. be tried on OKX demo trading first.

API keys set in the environment are not used.

## **7. Running 24/7**

```bash
# Using tmux (recommended)
tmux new -s gridbot
python grid_bot.py
# Ctrl+B, D to detach
# tmux attach -t gridbot to come back
```

## **8. Dashboard**

Open `grid_bot_dashboard.html` in a browser and load `grid_bot_state.json` to see live metrics. Supports auto-refresh on Chrome/Edge.

## **9. Features**

| Feature | Description |
|---------|-------------|
| Paper trading | The only mode — simulates with real OKX prices |
| Geometric spacing | Percentage-based grid levels — better for crypto |
| Backtester | Same grid code as the bot, high/low candle simulation, parameter sweep |
| Window study | Every 30-, 60- and 90-day window since 2023 (`evaluate.py`) |
| Max drawdown stop | Auto-stops if portfolio drops X% from peak |
| Stop-loss | Hard price floor — sells everything and exits |
| Take-profit | Hard price ceiling — sells everything and exits |
| Fee check | Warns when two levels are closer together than the fees of a buy and a sell |
| Config persistence | Saves to config.json |
| Graceful shutdown | Ctrl+C saves the state and prints a summary |

## **10. Regime Detection — Why We Don't Have It**

We tested 3 approaches to auto-adjust the grid when price trends out of range. All were backtested across 90, 180, and 365-day periods on BTC/USDT. All performed worse than a static grid.

**Approaches tested:**

| Approach | Mechanism | Result |
|----------|-----------|--------|
| Full rebalance | Sell all crypto, recenter grid around current price | -15% vs +1% static (90d) |
| Upward-only rebalance | Same as above but only shift upward | -15% vs +3% static (365d) |
| Trailing grid | Shift one level at a time (drop bottom, add top) | -20% vs +1% static (90d) |

**Detection used:** ATR (14-period) + Bollinger Band width (20-period) on 1h candles to classify RANGING vs TRENDING.

**Why they all failed:** BTC dropped from ~$116K to ~$60K over the past 6 months. Any dynamic adjustment that moved the grid upward during rallies bought crypto at high prices. When the crash came, those positions got destroyed. The static grid's "do nothing when out of range" behavior accidentally protected capital by avoiding buys at the top.

**Takeaway:** Grid bots are fundamentally a ranging strategy. The grid going idle when price leaves the range is a feature, not a bug. Manual range adjustment when price stabilizes at a new level is safer than algorithmic auto-adjustment.

> The code for these experiments is not in this repository, so the figures in this section cannot be reproduced from it. Its "static" figures came from the earlier backtester, before the corrections listed at the end of this page.

## **11. Project Structure**

```
gridbot/
├── grid_engine.py           # The grid itself: levels, orders, fills, stops (used by everything below)
├── grid_bot.py              # Main bot (paper trading on live prices)
├── backtest.py              # Backtester with parameter sweep
├── evaluate.py              # The grid over every 30-, 60- and 90-day window
├── results/                 # What evaluate.py wrote: windows.csv, summary.json, grid_vs_hold.png
├── legacy/backtest_published.py  # The backtester as it was before December 2026, kept to run the old table again
├── tests/                   # Tests (made-up prices and a made-up exchange; nothing is downloaded)
├── grid_bot_dashboard.html  # Browser dashboard
├── requirements.txt         # Python dependencies
├── config.json              # Saved settings (auto-created, gitignored)
└── grid_bot_state.json      # Live state for dashboard (auto-created, gitignored)
```

## **12. Running the Tests**

```bash
pip install pytest
python -m pytest
```

# **Corrections, December 2026**

**The results table.** Section 2 used to show three windows, with the line "Annualized: ~57% APR in choppy markets. Grid consistently outperforms buy & hold." When those runs were made is not recorded. Their buy-and-hold figures are matched most closely by windows ending on the morning of 15 April 2026 (UTC), and that moment was used to run them again:

| Window | Printed in April 2026 | Published code, run again | New engine, range set from the whole window, no stop | New engine, range set from the starting price, no stop | The same with the 10% stop | Buy & hold |
|--------|-----------------------|---------------------------|------------------------------------------------------|--------------------------------------------------------|----------------------------|------------|
| 30 days | +4.6% | +4.7% | +5.1% | +3.4% | +3.4% | +0.9% |
| 60 days | +16.1% | +13.9% | +14.1% | +14.2% | +14.2% | +7.8% |
| 90 days | -4.3% | -3.5% | -2.1% | -21.5% | -9.7% (stopped) | -22.8% |

- At that moment the published code gives +4.7% for the 30-day window, as printed. For the 60- and 90-day windows it gives +13.9% and -3.5%, not the +16.1% and -4.3% that were printed.
- The published backtester centred the grid on the midpoint between the lowest and the highest price of the whole window, which is only known once the window is over. For the 90-day window that range (74,680 to 82,541) lay entirely below the price the window started at (96,249), so the grid began without coins and bought only once the price had fallen into it. Centred on the price at the start, the same window ends at -21.5% without the stop and at -9.7% with it.
- "~57% APR" is about twelve times a 30-day result of +4.7%. The backtester no longer prints an annualised figure.

**The grid logic.** The bot and the backtester each had their own copy of the grid logic, and the two differed. Both now run `grid_engine.py`. What changed on the way:

- A grid of N cells used to place N + 1 orders with money for N of them at most, and the unit bought for the level just above the starting price could be left without a sell order for good. There is now one unit per cell, and the level nearest the starting price carries no order. A unit is a little smaller than before, so that the fees of all N purchases fit.
- Paper fills are booked at the price of the level the order rested on. They used to be booked at whatever price the bot saw when it noticed, which is better than a resting order gets.
- Orders that rested between two looks at the price are filled before the stops are checked.
- The backtester starts at the first candle's opening price (it used its close), and inside a candle the stop sells at the price where its limit is reached.

**Live trading** was taken out: see section 6.

**Smaller things.** The backtester includes the bot's drawdown stop (`--max-drawdown 0` leaves it out), takes `--end` so a run can be repeated, and says when two levels are closer together than the fees. The pointer to `SESSION.md`, a file that is not in the repository, is gone. The dashboard card that showed the total profit and loss is no longer labelled "Unrealized". The packages are pinned in `requirements.txt`, which needs Python 3.11 or later.

The December 2026 corrections and the tests were written with Claude Code.
