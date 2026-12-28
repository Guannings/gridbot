"""
Grid Trading Bot — Paper Trading
================================
A spot grid trading bot for OKX. It follows real-time prices from OKX via ccxt and keeps
a paper ledger: no orders are sent and no account is needed.

How it works:
1. You define a price range (upper/lower) and number of grids
2. The bot divides the range into grid levels (linear or geometric spacing)
3. At each grid level BELOW current price -> BUY order
4. At each grid level ABOVE current price -> SELL order
   (the level nearest the current price carries no order)
5. When price reaches a grid level:
   - a BUY fills at that level, and a sell is placed one level up
   - a SELL fills at that level, and a buy is placed one level down
6. Each completed buy->sell cycle = profit (the grid spread minus fees)

The grid itself lives in grid_engine.py, the same code the backtester runs.

Safety features:
- Max drawdown auto-stop
- Hard stop-loss price
- Take-profit price

Live trading is not available in this version. The earlier version sent real limit orders
but kept its books from the prices it polled, not from what the exchange had filled.
Before real orders can come back the bot has to:
  1. buy its starting inventory on the exchange (it only ever booked that purchase on paper),
  2. take its fills from the exchange's own records of each order, not from the price passing a level,
  3. read the account's balances back and stop when they disagree with its books,
  4. reload its state after a restart instead of laying a second grid over the orders still resting,
  5. be tried on OKX demo trading first.

Config:
- Interactive setup on first run, saved to config.json

Usage:
    python grid_bot.py

Author: Built with Claude for learning purposes
"""

import ccxt
import time
import json
import os
import signal
import sys
from datetime import datetime
from dataclasses import dataclass, asdict
from typing import Optional

from grid_engine import Fill, Grid, break_even_step_pct, build_grid_levels, smallest_step_pct


# ─────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────

CONFIG_FILE = "config.json"


@dataclass
class GridConfig:
    """All the knobs you can turn."""

    # Which pair to trade
    symbol: str = "BTC/USDT"

    # Grid boundaries
    upper_price: float = 75000.0
    lower_price: float = 65000.0
    num_grids: int = 10

    # Grid spacing mode
    geometric: bool = True

    # How much USDT to allocate
    total_investment: float = 753.0

    # Exchange fee (OKX spot is 0.1% maker/taker for basic tier)
    fee_rate: float = 0.001

    # How often to check price (seconds)
    poll_interval: int = 5

    # ── Live trading (not available in this version; kept so that old config files still load) ──
    live: bool = False
    api_key: str = ""
    api_secret: str = ""
    passphrase: str = ""

    # ── Safety features ──
    max_drawdown_pct: float = 10.0
    stop_loss_price: float = 0.0
    take_profit_price: float = 0.0

    # Output files
    log_file: str = "grid_bot_log.json"
    state_file: str = "grid_bot_state.json"


def save_config(config: GridConfig):
    """Save config to config.json (excluding API keys)."""
    d = asdict(config)
    d.pop("api_key", None)
    d.pop("api_secret", None)
    d.pop("passphrase", None)
    with open(CONFIG_FILE, "w") as f:
        json.dump(d, f, indent=2)
    print(f"  Config saved to {CONFIG_FILE}")


def load_config() -> Optional[GridConfig]:
    """Load config from config.json if it exists."""
    if not os.path.exists(CONFIG_FILE):
        return None
    try:
        with open(CONFIG_FILE, "r") as f:
            d = json.load(f)
        d["live"] = False  # whatever the file says
        return GridConfig(**d)
    except (json.JSONDecodeError, TypeError) as e:
        print(f"  Warning: could not load {CONFIG_FILE}: {e}")
        return None


# ─────────────────────────────────────────────
# Data structures
# ─────────────────────────────────────────────

@dataclass
class Trade:
    timestamp: str
    side: str
    price: float  # the grid level the order rested on (for the opening buys and for a stop: the price they were made at)
    actual_price: float  # the price it filled at
    amount: float
    cost: float
    fee: float
    grid_level: int


# ─────────────────────────────────────────────
# The Bot
# ─────────────────────────────────────────────

class GridBot:
    def __init__(self, config: GridConfig, exchange=None):
        self.config = config
        self.is_live = False  # paper only; see the note on live trading at the top of the file
        self.exchange = exchange or ccxt.okx({"enableRateLimit": True})  # public prices only, no keys

        self.grid = Grid(
            config.lower_price, config.upper_price, config.num_grids, config.geometric,
            config.total_investment, config.fee_rate, config.max_drawdown_pct,
            config.stop_loss_price, config.take_profit_price,
        )
        self.grid_step = (config.upper_price - config.lower_price) / config.num_grids
        self.grid_ratio = (config.upper_price / config.lower_price) ** (1.0 / config.num_grids) if config.geometric else None
        self.usdt_per_grid = self.grid.unit

        self.trades: list[Trade] = []
        self.last_price: Optional[float] = None
        self.start_time = datetime.now().isoformat()
        self.running = False

    # ── What the books say (kept under the names the rest of the file has always used) ──

    @property
    def usdt_balance(self) -> float:
        return self.grid.usdt

    @property
    def crypto_balance(self) -> float:
        return self.grid.coins

    @property
    def total_fees_paid(self) -> float:
        return self.grid.fees_paid

    @property
    def total_profit(self) -> float:
        return self.grid.profit

    @property
    def num_completed_cycles(self) -> int:
        return self.grid.cycles

    @property
    def peak_portfolio_value(self) -> float:
        return self.grid.peak

    @property
    def stopped_reason(self) -> str:
        return self.grid.stopped_reason

    def get_current_price(self) -> float:
        ticker = self.exchange.fetch_ticker(self.config.symbol)
        return ticker["last"]

    # ── Recording and announcing what filled ──

    def _record(self, fill: Fill):
        level_index = fill.cell if fill.side == "buy" else fill.cell + 1
        # An opening buy and a stop's sale are market trades: they did not rest on any level.
        level_price = self.grid.levels[level_index] if fill.reason == "grid" else fill.price
        self.trades.append(Trade(
            timestamp=datetime.now().isoformat(), side=fill.side,
            price=level_price, actual_price=fill.price,
            amount=fill.amount, cost=fill.value, fee=fill.fee, grid_level=level_index,
        ))
        if fill.reason == "start":
            return  # announced line by line in initialize_grid
        if fill.reason == "stop":
            print(f"  [SAFETY] Sold {fill.amount:.6f} @ ${fill.price:,.2f} | Fee: ${fill.fee:,.2f}")
        elif fill.side == "buy":
            print(f"\n  BUY  @ grid ${fill.price:,.2f}")
            print(f"     Amount: {fill.amount:.6f} | Cost: ${fill.value:,.2f} | Fee: ${fill.fee:,.2f}")
        else:
            print(f"\n  SELL @ grid ${fill.price:,.2f}")
            print(f"     Amount: {fill.amount:.6f} | Revenue: ${fill.value:,.2f} | Fee: ${fill.fee:,.2f}")
            print(f"     Grid Profit: ${fill.profit:,.2f} | Total Profit: ${self.total_profit:,.2f}")

    # ── Grid initialization ──

    def initialize_grid(self, current_price: float):
        spacing_mode = "GEOMETRIC" if self.config.geometric else "LINEAR"

        print(f"\n{'='*60}")
        print(f"  GRID BOT INITIALIZATION (PAPER TRADING)")
        print(f"{'='*60}")
        print(f"  Symbol:         {self.config.symbol}")
        print(f"  Current Price:  ${current_price:,.2f}")
        print(f"  Grid Range:     ${self.config.lower_price:,.2f} -- ${self.config.upper_price:,.2f}")
        if self.config.geometric:
            print(f"  Grid Ratio:     {self.grid_ratio:.6f} ({(self.grid_ratio - 1) * 100:.3f}% per level)")
        else:
            print(f"  Grid Step:      ${self.grid_step:,.2f}")
        print(f"  Spacing:        {spacing_mode}")
        print(f"  Num Grids:      {self.config.num_grids}")
        print(f"  Investment:     ${self.config.total_investment:,.2f} USDT")
        print(f"  Per Grid:       ${self.usdt_per_grid:,.2f} USDT (plus its buying fee)")
        print(f"  Fee Rate:       {self.config.fee_rate * 100:.2f}%")
        if self.config.stop_loss_price > 0:
            print(f"  Stop Loss:      ${self.config.stop_loss_price:,.2f}")
        if self.config.take_profit_price > 0:
            print(f"  Take Profit:    ${self.config.take_profit_price:,.2f}")
        print(f"  Max Drawdown:   {self.config.max_drawdown_pct:.1f}%")
        print(f"{'='*60}\n")

        fills = self.grid.start(current_price)
        for fill in fills:
            self._record(fill)
        bought = {fill.cell + 1: fill for fill in fills}  # by the level its sell rests on
        for i, line in enumerate(self.grid.lines()):
            if line["has_sell_order"]:
                fill = bought[i]
                print(f"  SELL Grid {i:2d} | ${line['price']:>10,.2f} | SELL order (bought {fill.amount:.6f} @ ${current_price:,.2f})")
            elif line["has_buy_order"]:
                print(f"  BUY  Grid {i:2d} | ${line['price']:>10,.2f} | BUY order placed")
            else:
                print(f"  ---- Grid {i:2d} | ${line['price']:>10,.2f} | no order (nearest the current price, or the top of the range)")

        self.last_price = current_price
        self._print_status(current_price)
        self._save_state()

    def check_and_execute(self, current_price: float) -> bool:
        """Feed one price to the grid. Returns True when a stop has ended the run."""
        for fill in self.grid.on_price(current_price):
            self._record(fill)
        self.last_price = current_price
        if self.stopped_reason:
            print(f"\n  {'!'*50}")
            print(f"  {self.stopped_reason}")
            print(f"  {'!'*50}")
            print(f"  [SAFETY] Sold all. USDT balance: ${self.usdt_balance:,.2f}")
            return True
        return False

    def _print_status(self, current_price: float):
        crypto_value = self.crypto_balance * current_price
        total_value = self.usdt_balance + crypto_value
        total_pnl = total_value - self.config.total_investment
        drawdown_pct = max(self.grid.drawdown_pct(current_price), 0.0)

        active_buys = len(self.grid.open_buys())
        active_sells = len(self.grid.open_sells())
        spacing_tag = "geo" if self.config.geometric else "lin"

        print(f"\n  +-------------------------------------------+")
        print(f"  |  STATUS [PAPER] @ {datetime.now().strftime('%H:%M:%S')}  ({spacing_tag})       |")
        print(f"  +-------------------------------------------+")
        print(f"  |  Price:    ${current_price:>12,.2f}              |")
        print(f"  |  USDT:     ${self.usdt_balance:>12,.2f}              |")
        print(f"  |  Crypto:    {self.crypto_balance:>12.6f}              |")
        print(f"  |  Value:    ${crypto_value:>12,.2f}              |")
        print(f"  |  Total:    ${total_value:>12,.2f}              |")
        print(f"  |  P&L:      ${total_pnl:>+12,.2f}              |")
        print(f"  |  Profit:   ${self.total_profit:>+12,.2f}              |")
        print(f"  |  Fees:     ${self.total_fees_paid:>12,.2f}              |")
        print(f"  |  Cycles:    {self.num_completed_cycles:>12d}              |")
        print(f"  |  Buys:      {active_buys:>12d}              |")
        print(f"  |  Sells:     {active_sells:>12d}              |")
        print(f"  |  Drawdown:  {drawdown_pct:>11.1f}%              |")
        print(f"  +-------------------------------------------+")

    def _save_state(self):
        state = {
            "config": {
                k: v for k, v in asdict(self.config).items()
                if k not in ("api_key", "api_secret", "passphrase")
            },
            "grid_levels": self.grid.lines(),
            "trades": [asdict(t) for t in self.trades[-100:]],
            "usdt_balance": self.usdt_balance,
            "crypto_balance": self.crypto_balance,
            "total_fees_paid": self.total_fees_paid,
            "total_profit": self.total_profit,
            "num_completed_cycles": self.num_completed_cycles,
            "start_time": self.start_time,
            "last_price": self.last_price,
            "last_update": datetime.now().isoformat(),
            "total_value": self.usdt_balance + (self.crypto_balance * (self.last_price or 0)),
            "mode": "paper",
            "geometric": self.config.geometric,
            "peak_portfolio_value": self.peak_portfolio_value,
            "stopped_reason": self.stopped_reason,
            "stop_loss_price": self.config.stop_loss_price,
            "take_profit_price": self.config.take_profit_price,
            "max_drawdown_pct": self.config.max_drawdown_pct,
        }
        with open(self.config.state_file, "w") as f:
            json.dump(state, f, indent=2)

    def _shutdown(self, current_price: float):
        self.running = False
        self._print_status(current_price)
        self._save_state()
        print(f"\n  State saved to {self.config.state_file}")
        print(f"  Mode: PAPER")
        print(f"  Total trades: {len(self.trades)}")
        print(f"  Completed cycles: {self.num_completed_cycles}")
        print(f"  Total profit: ${self.total_profit:,.2f}")
        print(f"  Total fees: ${self.total_fees_paid:,.2f}")
        if self.grid.unfunded_buys:
            print(f"  Buys that came due without the USDT to pay for them: {self.grid.unfunded_buys}")
        if self.stopped_reason:
            print(f"  Stop reason: {self.stopped_reason}")

    def run(self):
        print(f"\n  Grid Bot starting (Paper mode)...")
        print(f"  Fetching {self.config.symbol} price from OKX...\n")

        try:
            current_price = self.get_current_price()
        except Exception as e:
            print(f"  Failed to fetch price: {e}")
            print("  Make sure you have internet connection and ccxt installed.")
            return

        if current_price < self.config.lower_price or current_price > self.config.upper_price:
            print(f"  WARNING: Current price ${current_price:,.2f} is OUTSIDE your grid range!")
            print(f"  Grid range: ${self.config.lower_price:,.2f} -- ${self.config.upper_price:,.2f}")
            return

        if self.config.stop_loss_price > 0 and current_price <= self.config.stop_loss_price:
            print(f"  Current price already at/below stop-loss. Not starting.")
            return
        if self.config.take_profit_price > 0 and current_price >= self.config.take_profit_price:
            print(f"  Current price already at/above take-profit. Not starting.")
            return

        self.initialize_grid(current_price)
        self.running = True

        def signal_handler(signum, frame):
            print(f"\n\n  Bot stopped by signal ({signum}).")
            self._shutdown(self.last_price or current_price)
            sys.exit(0)

        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)

        print(f"\n  Polling every {self.config.poll_interval}s... (Ctrl+C to stop)\n")

        tick_count = 0
        try:
            while self.running:
                time.sleep(self.config.poll_interval)
                tick_count += 1

                try:
                    current_price = self.get_current_price()
                except Exception as e:
                    print(f"  Price fetch error: {e}. Retrying...")
                    continue

                if self.check_and_execute(current_price):
                    self._shutdown(current_price)
                    return

                if tick_count % 12 == 0:
                    self._print_status(current_price)
                else:
                    crypto_val = self.crypto_balance * current_price
                    total_val = self.usdt_balance + crypto_val
                    pnl = total_val - self.config.total_investment
                    print(f"  [{datetime.now().strftime('%H:%M:%S')}] "
                          f"${current_price:>10,.2f} | "
                          f"P&L: ${pnl:>+8,.2f} | "
                          f"Cycles: {self.num_completed_cycles} [P]", end="\r")

                self._save_state()

        except KeyboardInterrupt:
            print(f"\n\n  Bot stopped by user.")
            self._shutdown(current_price)


# ─────────────────────────────────────────────
# Interactive Setup
# ─────────────────────────────────────────────

def warn_if_steps_do_not_cover_fees(lower: float, upper: float, num_grids: int, geometric: bool, fee_rate: float) -> bool:
    """Say so when the levels are so close that a buy and a sell cost more in fees than the step earns."""
    step = smallest_step_pct(build_grid_levels(lower, upper, num_grids, geometric))
    needed = break_even_step_pct(fee_rate)
    if step <= needed:
        print(f"\n  WARNING: the narrowest gap between two levels is {step:.3f}%. Buying and selling costs {needed:.3f}% in fees,")
        print(f"  so a cycle across a gap that narrow loses money. Use fewer grids or a wider range.")
        return True
    return False


def interactive_setup() -> GridConfig:
    print("\n" + "="*60)
    print("  GRID TRADING BOT -- Setup")
    print("="*60)

    existing = load_config()
    if existing:
        print(f"\n  Found existing config in {CONFIG_FILE}")
        print(f"  Symbol: {existing.symbol} | Range: ${existing.lower_price:,.2f}-${existing.upper_price:,.2f}")
        print(f"  Grids: {existing.num_grids} | Geometric: {existing.geometric} | Investment: ${existing.total_investment:,.2f}")
        if existing.stop_loss_price > 0:
            print(f"  Stop Loss: ${existing.stop_loss_price:,.2f}")
        if existing.take_profit_price > 0:
            print(f"  Take Profit: ${existing.take_profit_price:,.2f}")
        print(f"  Max Drawdown: {existing.max_drawdown_pct}%")
        use_existing = input(f"\n  Use this config? [Y/n]: ").strip().lower()
        if use_existing != "n":
            warn_if_steps_do_not_cover_fees(existing.lower_price, existing.upper_price, existing.num_grids,
                                            existing.geometric, existing.fee_rate)
            existing = _setup_live_mode(existing)
            return existing

    print("\n  Which pair do you want to trade?")
    print("  1) BTC/USDT")
    print("  2) ETH/USDT")
    choice = input("\n  Enter 1 or 2 [1]: ").strip() or "1"
    symbol = "BTC/USDT" if choice == "1" else "ETH/USDT"

    print(f"\n  Fetching {symbol} price from OKX...")
    exchange = ccxt.okx({"enableRateLimit": True})
    ticker = exchange.fetch_ticker(symbol)
    current_price = ticker["last"]
    print(f"  Current price: ${current_price:,.2f}")

    if symbol == "BTC/USDT":
        default_lower = round(current_price * 0.95 / 1000) * 1000
        default_upper = round(current_price * 1.05 / 1000) * 1000
    else:
        default_lower = round(current_price * 0.95 / 50) * 50
        default_upper = round(current_price * 1.05 / 50) * 50

    print(f"\n  Set your grid range (suggested: +/-5% from current price)")
    lower = input(f"  Lower price [{default_lower:,.0f}]: ").strip()
    lower = float(lower) if lower else default_lower
    upper = input(f"  Upper price [{default_upper:,.0f}]: ").strip()
    upper = float(upper) if upper else default_upper

    num_grids = input(f"\n  Num grids [10]: ").strip()
    num_grids = int(num_grids) if num_grids else 10

    print(f"\n  Grid spacing mode:")
    print(f"  Geometric is usually better for crypto.")
    geo_input = input(f"  Use geometric spacing? [Y/n]: ").strip().lower()
    geometric = geo_input != "n"

    investment = input(f"\n  Investment USDT [753]: ").strip()
    investment = float(investment) if investment else 753.0

    interval = input(f"\n  Poll interval seconds [5]: ").strip()
    interval = int(interval) if interval else 5

    print(f"\n  --- Safety Settings ---")
    max_dd = input(f"  Max drawdown % (0 = no drawdown stop) [10]: ").strip()
    max_dd = float(max_dd) if max_dd else 10.0

    stop_loss = input(f"  Stop-loss price (0=disabled) [0]: ").strip()
    stop_loss = float(stop_loss) if stop_loss else 0.0

    take_profit = input(f"  Take-profit price (0=disabled) [0]: ").strip()
    take_profit = float(take_profit) if take_profit else 0.0

    grid_prices = build_grid_levels(lower, upper, num_grids, geometric)
    spacing_label = "geometric" if geometric else "linear"

    print(f"\n  {'_'*50}")
    print(f"  Summary:")
    print(f"  Symbol: {symbol} | Range: ${lower:,.2f}-${upper:,.2f} | {spacing_label}")
    print(f"  Grids: {num_grids} | Investment: ${investment:,.2f} | Per grid: ${investment / (num_grids * 1.001):,.2f} plus its buying fee")
    if max_dd: print(f"  Max drawdown: {max_dd}%")
    if stop_loss > 0: print(f"  Stop-loss: ${stop_loss:,.2f}")
    if take_profit > 0: print(f"  Take-profit: ${take_profit:,.2f}")

    print(f"\n  Grid levels ({spacing_label}):")
    for idx, gp in enumerate(grid_prices):
        if idx > 0:
            diff = gp - grid_prices[idx - 1]
            pct = diff / grid_prices[idx - 1] * 100
            print(f"    {idx:2d}  ${gp:>10,.2f}  (+${diff:,.2f} / +{pct:.2f}%)")
        else:
            print(f"    {idx:2d}  ${gp:>10,.2f}")

    try:
        Grid(lower, upper, num_grids, geometric, investment, 0.001, max_dd, stop_loss, take_profit)
    except ValueError as e:
        print(f"\n  These settings do not make a grid: {e}.")
        print(f"  Nothing was saved. Start again with other settings.")
        exit(1)

    warn_if_steps_do_not_cover_fees(lower, upper, num_grids, geometric, 0.001)

    # Optional backtest before starting
    bt_input = input(f"\n  Run a backtest with these settings first? [Y/n]: ").strip().lower()
    if bt_input != "n":
        bt_days = input(f"  Backtest period in days (e.g. 30, 90, 180, 365) [30]: ").strip()
        bt_days = int(bt_days) if bt_days else 30
        try:
            from backtest import BacktestConfig, run_backtest, print_results
            bt_cfg = BacktestConfig(
                symbol=symbol, days=bt_days, num_grids=num_grids,
                total_investment=investment, fee_rate=0.001,
                upper_price=upper, lower_price=lower,
                geometric=geometric, max_drawdown_pct=max_dd,
                stop_loss_price=stop_loss, take_profit_price=take_profit,
            )
            results = run_backtest(bt_cfg)
            print_results(results)
            print(f"  The range above was set from today's price, which was not known {bt_days} days ago.")
            print(f"  A grid started then would have been set around the price of that day.")
        except Exception as e:
            print(f"  Backtest error: {e}")
            print(f"  Skipping backtest, continuing to bot setup...")

    confirm = input(f"\n  Start bot? [Y/n]: ").strip().lower()
    if confirm == "n":
        print("  Cancelled.")
        exit(0)

    config = GridConfig(
        symbol=symbol, upper_price=upper, lower_price=lower,
        num_grids=num_grids, geometric=geometric,
        total_investment=investment, poll_interval=interval,
        max_drawdown_pct=max_dd, stop_loss_price=stop_loss,
        take_profit_price=take_profit,
    )
    save_config(config)
    config = _setup_live_mode(config)
    return config


def _setup_live_mode(config: GridConfig) -> GridConfig:
    """Live trading was taken out of this version. API keys in the environment are not used; their values are never read."""
    config.live = False
    config.api_key = config.api_secret = config.passphrase = ""
    if any(name in os.environ for name in ("OKX_API_KEY", "OKX_API_SECRET", "OKX_PASSPHRASE")):
        print(f"\n  OKX API keys are set in the environment. They are not used:")
        print(f"  live trading was taken out of this version. Running in paper mode.")
    return config


def main():
    config = interactive_setup()
    try:
        bot = GridBot(config)
    except ValueError as e:
        print(f"\n  The saved settings do not make a grid: {e}.")
        print(f"  Delete {CONFIG_FILE} or answer 'n' to 'Use this config?' and set it up again.")
        return 1
    bot.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
