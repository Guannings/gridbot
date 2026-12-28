"""
The grid itself: its price lines, its cells, and what happens when the price moves.

Both the bot (grid_bot.py) and the backtester (backtest.py) run on this one module, so a
backtest tests the logic the bot runs.

How the grid is kept
--------------------
A grid with N cells has N + 1 price lines. A cell is the gap between two neighbouring
lines, and it is always in one of two states:

    EMPTY    nothing held; a buy order rests on the cell's lower line
    FILLED   one unit held; a sell order rests on the cell's upper line

A buy fills when the price trades at or below its line and turns the cell FILLED. A sell
fills when the price trades at or above its line and turns the cell EMPTY again. One
buy followed by one sell in the same cell is one completed cycle.

Orders fill at the price of their own line, as resting limit orders do, not at whatever
price the bot happened to see when it noticed.

At the start, cells above the price are FILLED (their unit is bought at the starting
price) and cells below it are EMPTY. The one cell the price sits in is FILLED when the
price is nearer its lower line and EMPTY when it is nearer its upper line, so that the
line closest to the price carries no order. There are therefore exactly N units, one per
cell, and the money is split N ways, with room left for the buying fees.
"""
from dataclasses import dataclass
from typing import Optional


def build_grid_levels(lower: float, upper: float, num_grids: int, geometric: bool) -> list[float]:
    """The N + 1 price lines: equal ratios between them (geometric) or equal steps (linear)."""
    if geometric:
        ratio = (upper / lower) ** (1.0 / num_grids)
        return [round(lower * (ratio ** i), 2) for i in range(num_grids + 1)]
    step = (upper - lower) / num_grids
    return [round(lower + i * step, 2) for i in range(num_grids + 1)]


def smallest_step_pct(levels: list[float]) -> float:
    """The narrowest gap between two neighbouring lines, as a percentage of the lower one."""
    return min((high - low) / low for low, high in zip(levels, levels[1:])) * 100


def break_even_step_pct(fee_rate: float) -> float:
    """The gap at which a cycle earns nothing: buy fee and sell fee eat the whole step."""
    return ((1 + fee_rate) / (1 - fee_rate) - 1) * 100


@dataclass
class Cell:
    lower: float  # the buy rests here while the cell is EMPTY
    upper: float  # the sell rests here while the cell is FILLED
    filled: bool = False
    amount: float = 0.0  # coins held while FILLED
    cost: float = 0.0  # what they cost, buying fee included
    unfunded: bool = False  # its buy came due and there was no money for it


@dataclass
class Fill:
    side: str  # "buy" or "sell"
    cell: int  # which cell, counted from the bottom
    price: float
    amount: float  # coins
    value: float  # amount x price, before the fee
    fee: float
    profit: Optional[float] = None  # for a sell: what the cycle earned after both fees
    reason: str = "grid"  # "start" (opening inventory), "grid", or "stop" (everything sold)


class Grid:
    """A grid and its books. No exchange, no clock, no printing: prices in, fills out."""

    def __init__(self, lower_price: float, upper_price: float, num_grids: int, geometric: bool,
                 total_investment: float, fee_rate: float = 0.001, max_drawdown_pct: float = 0.0,
                 stop_loss_price: float = 0.0, take_profit_price: float = 0.0):
        if num_grids < 1:
            raise ValueError("a grid needs at least one cell")
        if not 0 < lower_price < upper_price:
            raise ValueError("the lower price has to be above zero and below the upper price")
        if total_investment <= 0:
            raise ValueError("the investment has to be above zero")
        if not 0 <= fee_rate < 1:
            raise ValueError("the fee rate is a share of the trade, between 0 and 1")
        self.levels = build_grid_levels(lower_price, upper_price, num_grids, geometric)
        if self.levels[0] <= 0:
            raise ValueError("the lines are kept in cents, and the lowest one rounds to nothing at this price")
        if any(high <= low for low, high in zip(self.levels, self.levels[1:])):
            raise ValueError("the lines are closer together than one cent; use fewer cells or a wider range")
        self.cells = [Cell(lower=low, upper=high) for low, high in zip(self.levels, self.levels[1:])]
        self.fee_rate = fee_rate
        self.total_investment = total_investment
        # One unit per cell. Buying a unit costs the unit plus its fee, and all N have to fit.
        self.unit = total_investment / (num_grids * (1 + fee_rate))
        self.max_drawdown_pct = max_drawdown_pct
        self.stop_loss_price = stop_loss_price
        self.take_profit_price = take_profit_price

        self.usdt = total_investment
        self.coins = 0.0
        self.fees_paid = 0.0
        self.profit = 0.0  # earned by completed cycles, after fees
        self.cycles = 0
        self.unfunded_buys = 0  # buys that should have filled but there was no money for
        self.peak = total_investment
        self.started = False
        self.stopped_reason = ""
        # Between these two prices no resting order can fill (the highest buy and the lowest sell).
        self._highest_buy = float("-inf")
        self._lowest_sell = float("inf")

    # ------------------------------------------------------------------ reading the books

    def equity(self, price: float) -> float:
        return self.usdt + self.coins * price

    def drawdown_pct(self, price: float) -> float:
        return (self.peak - self.equity(price)) / self.peak * 100 if self.peak > 0 else 0.0

    def open_buys(self) -> list[float]:
        return [] if self.stopped_reason else [cell.lower for cell in self.cells if not cell.filled]

    def open_sells(self) -> list[float]:
        return [] if self.stopped_reason else [cell.upper for cell in self.cells if cell.filled]

    def _mark_nearest_orders(self):
        self._highest_buy = max(self.open_buys(), default=float("-inf"))
        self._lowest_sell = min(self.open_sells(), default=float("inf"))

    def nearest_buy(self) -> Optional[float]:
        """The highest line a buy rests on, if any."""
        return self._highest_buy if self._highest_buy > float("-inf") else None

    def nearest_sell(self) -> Optional[float]:
        """The lowest line a sell rests on, if any."""
        return self._lowest_sell if self._lowest_sell < float("inf") else None

    def price_at_drawdown_limit(self) -> Optional[float]:
        """The price at which the books, as they stand, are worth exactly the drawdown limit below the peak."""
        if self.max_drawdown_pct <= 0 or self.coins <= 0 or self.stopped_reason:
            return None
        return (self.peak * (1 - self.max_drawdown_pct / 100) - self.usdt) / self.coins

    # ------------------------------------------------------------------------- trading

    def _buy(self, index: int, price: float, reason: str) -> Optional[Fill]:
        cell = self.cells[index]
        fee = self.unit * self.fee_rate
        if self.usdt < (self.unit + fee) * (1 - 1e-9):  # short by more than rounding can explain
            if not cell.unfunded:  # counted once, however long the price stays below the line
                cell.unfunded = True
                self.unfunded_buys += 1
            return None
        cell.unfunded = False
        amount = self.unit / price
        self.usdt -= self.unit + fee
        self.coins += amount
        self.fees_paid += fee
        cell.filled, cell.amount, cell.cost = True, amount, self.unit + fee
        return Fill("buy", index, price, amount, self.unit, fee, None, reason)

    def _sell(self, index: int, price: float, reason: str) -> Fill:
        cell = self.cells[index]
        value = cell.amount * price
        fee = value * self.fee_rate
        profit = value - fee - cell.cost
        self.usdt += value - fee
        self.coins -= cell.amount
        self.fees_paid += fee
        fill = Fill("sell", index, price, cell.amount, value, fee, profit, reason)
        if not any(other.filled for other in self.cells if other is not cell):
            self.coins = 0.0  # nothing is held any more; do not keep a rounding crumb
        if reason == "grid":
            self.profit += profit
            self.cycles += 1
        cell.filled, cell.amount, cell.cost = False, 0.0, 0.0
        return fill

    def start(self, price: float, allow_outside: bool = False) -> list[Fill]:
        """Open the grid at this price: buy the units of the cells that start FILLED.

        The bot does not start with the price outside the grid. A backtest may want to see what
        would have happened anyway (allow_outside): below the grid every cell starts FILLED,
        above it every cell starts EMPTY.
        """
        if self.started:
            raise RuntimeError("this grid has already been started")
        if not allow_outside and not self.levels[0] <= price <= self.levels[-1]:
            raise ValueError(f"the price {price:,.2f} is outside the grid "
                             f"({self.levels[0]:,.2f} to {self.levels[-1]:,.2f})")
        self.started = True
        fills = []
        for index, cell in enumerate(self.cells):
            if cell.lower >= price:
                filled = True  # the whole cell is above the price
            elif cell.upper <= price:
                filled = False  # the whole cell is below it
            else:
                filled = price - cell.lower < cell.upper - price  # nearer its lower line
            if filled:
                fill = self._buy(index, price, "start")
                if fill:
                    fills.append(fill)
        self._mark_nearest_orders()
        return fills

    def _stop_reason(self, price: float) -> str:
        if self.stop_loss_price > 0 and price <= self.stop_loss_price:
            return f"STOP-LOSS triggered at ${price:,.2f} (limit: ${self.stop_loss_price:,.2f})"
        if self.take_profit_price > 0 and price >= self.take_profit_price:
            return f"TAKE-PROFIT triggered at ${price:,.2f} (limit: ${self.take_profit_price:,.2f})"
        equity = self.equity(price)
        if equity > self.peak:
            self.peak = equity
        if self.max_drawdown_pct > 0 and self.drawdown_pct(price) >= self.max_drawdown_pct - 1e-9:
            return (f"MAX DRAWDOWN triggered: {self.drawdown_pct(price):.1f}% "
                    f"(limit: {self.max_drawdown_pct:.1f}%) | "
                    f"Peak: ${self.peak:,.2f} -> Current: ${equity:,.2f}")
        return ""

    def on_price(self, price: float) -> list[Fill]:
        """The price is now here. Returns what filled, in the order it filled."""
        if not self.started:
            raise RuntimeError("start the grid before feeding it prices")
        if self.stopped_reason:
            return []
        # Orders that were resting between the last price and this one have filled on the way
        # here, each at its own line. Only then is the stop looked at, on the books as they now are.
        fills = []
        if price <= self._highest_buy or price >= self._lowest_sell:
            for index, cell in enumerate(self.cells):
                if cell.filled and price >= cell.upper:
                    fills.append(self._sell(index, cell.upper, "grid"))
                elif not cell.filled and price <= cell.lower:
                    fill = self._buy(index, cell.lower, "grid")
                    if fill:
                        fills.append(fill)
            # One call fills buys (the price fell) or sells (it rose), never both. A falling price
            # meets the highest buy first, a rising one the lowest sell.
            fills.sort(key=lambda fill: -fill.price if fill.side == "buy" else fill.price)
            self._mark_nearest_orders()
        reason = self._stop_reason(price)
        if reason:
            fills += [self._sell(index, price, "stop") for index, cell in enumerate(self.cells) if cell.filled]
            self.stopped_reason = reason
            self._mark_nearest_orders()
        return fills

    # ------------------------------------------------------------- for the dashboard file

    def lines(self) -> list[dict]:
        """One entry per price line, in the shape grid_bot_state.json has always had."""
        entries = []
        for index, price in enumerate(self.levels):
            cell_above = self.cells[index] if index < len(self.cells) else None
            cell_below = self.cells[index - 1] if index > 0 else None
            live = not self.stopped_reason
            entries.append({
                "price": price,
                "has_buy_order": bool(live and cell_above and not cell_above.filled),
                "has_sell_order": bool(live and cell_below and cell_below.filled),
                "holding_crypto": bool(cell_above and cell_above.filled),
            })
        return entries
