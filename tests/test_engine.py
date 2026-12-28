"""
The grid's books, checked on cases small enough to work out by hand, and on a long random
price path where the things that must always hold are checked at every step.

The by-hand grid: 100 to 110 in five cells (lines at 100, 102, 104, 106, 108, 110), USDT 1,000.
"""
import math
import random

import pytest

from grid_engine import Grid, break_even_step_pct, build_grid_levels, smallest_step_pct


def five_cells(fee_rate=0.0, **settings):
    return Grid(100, 110, 5, geometric=False, total_investment=1000, fee_rate=fee_rate, **settings)


# --------------------------------------------------------------------------- the lines

def test_linear_lines_are_equal_steps_and_geometric_lines_equal_ratios():
    assert build_grid_levels(100, 110, 5, geometric=False) == [100, 102, 104, 106, 108, 110]
    lines = build_grid_levels(100, 400, 2, geometric=True)
    assert lines == [100, 200, 400]
    lines = build_grid_levels(65000, 75000, 10, geometric=True)
    assert len(lines) == 11 and lines[0] == 65000 and lines[-1] == 75000
    ratios = [b / a for a, b in zip(lines, lines[1:])]
    assert max(ratios) - min(ratios) < 1e-6  # the same percentage step everywhere, to the cent
    assert ratios[0] == pytest.approx((75000 / 65000) ** 0.1, abs=1e-6)


def test_the_smallest_step_and_the_step_that_only_pays_the_fees():
    assert smallest_step_pct([100, 102, 104, 106, 108, 110]) == pytest.approx(2 / 108 * 100)  # the top gap is the narrowest in percent
    # buy at 100 and pay 0.1%, sell at 100.2002 and pay 0.1%: nothing is left
    assert break_even_step_pct(0.001) == pytest.approx(0.2002, abs=1e-4)
    cost, back = 100 * 1.001, 100 * (1 + break_even_step_pct(0.001) / 100) * 0.999
    assert back == pytest.approx(cost)


# ------------------------------------------------------------------ how a grid starts

def test_starting_in_the_middle_of_a_cell_leaves_it_empty():
    """At 105, exactly between 104 and 106: the two cells above are bought, three buys wait below."""
    grid = five_cells()
    fills = grid.start(105)
    assert [(f.side, f.cell, f.price, f.reason) for f in fills] == [("buy", 3, 105, "start"), ("buy", 4, 105, "start")]
    assert grid.unit == 200 and all(f.value == 200 for f in fills)
    assert grid.usdt == pytest.approx(600) and grid.coins == pytest.approx(400 / 105)
    assert grid.open_buys() == [100, 102, 104] and grid.open_sells() == [108, 110]  # nothing on 106


@pytest.mark.parametrize("price, buys, sells", [
    (104.5, [100, 102], [106, 108, 110]),       # nearer the lower line of its cell: the cell starts FILLED, nothing on 104
    (105.5, [100, 102, 104], [108, 110]),       # nearer the upper line: the cell starts EMPTY, nothing on 106
    (104.0, [100, 102], [106, 108, 110]),       # exactly on a line: nothing on that line
    (100.0, [], [102, 104, 106, 108, 110]),     # at the very bottom: everything is bought
    (110.0, [100, 102, 104, 106, 108], []),     # at the very top: nothing is
])
def test_the_line_nearest_the_starting_price_carries_no_order(price, buys, sells):
    grid = five_cells()
    grid.start(price)
    assert grid.open_buys() == buys and grid.open_sells() == sells
    assert len(buys) + len(sells) == 5  # one order per cell, always
    assert grid.coins == pytest.approx(len(sells) * 200 / price)
    assert grid.usdt == pytest.approx(1000 - len(sells) * 200)


def test_a_grid_cannot_start_outside_its_range_or_twice():
    for price in (99.99, 110.01):
        with pytest.raises(ValueError, match="outside the grid"):
            five_cells().start(price)
    grid = five_cells()
    with pytest.raises(RuntimeError, match="start the grid"):
        grid.on_price(105)
    grid.start(105)
    with pytest.raises(RuntimeError, match="already been started"):
        grid.start(105)


@pytest.mark.parametrize("settings, complaint", [
    (dict(lower_price=110, upper_price=100), "below the upper price"),
    (dict(lower_price=0), "above zero"),
    (dict(num_grids=0), "at least one cell"),
    (dict(total_investment=0), "investment has to be above zero"),
    (dict(fee_rate=1.0), "fee rate"),
    (dict(num_grids=2000), "closer together than one cent"),
])
def test_settings_that_make_no_grid_are_refused(settings, complaint):
    base = dict(lower_price=100, upper_price=110, num_grids=5, geometric=False, total_investment=1000)
    with pytest.raises(ValueError, match=complaint):
        Grid(**{**base, **settings})


# -------------------------------------------------------------- one cycle, by hand

def test_a_walk_up_and_down_without_fees():
    grid = five_cells()
    grid.start(105)

    # up to 108: the unit of the cell 106-108, bought at 105, is sold at 108
    (sold,) = grid.on_price(108.3)
    assert (sold.side, sold.cell, sold.price) == ("sell", 3, 108)  # at the line, not at 108.3
    assert sold.profit == pytest.approx(200 * 108 / 105 - 200)  # 5.71
    assert grid.usdt == pytest.approx(600 + 200 * 108 / 105)
    assert grid.open_buys() == [100, 102, 104, 106] and grid.open_sells() == [110]

    # down through 106 and 104 in one go: both buys fill, each at its own line
    bought = grid.on_price(103.9)
    assert [(f.side, f.cell, f.price) for f in bought] == [("buy", 3, 106), ("buy", 2, 104)]  # in the order the price met them
    assert [f.amount for f in bought] == pytest.approx([200 / 106, 200 / 104])
    assert grid.open_buys() == [100, 102] and grid.open_sells() == [106, 108, 110]

    # back up to 106: the unit bought at 104 is sold at 106
    (sold,) = grid.on_price(106)
    assert (sold.cell, sold.price) == (2, 106) and sold.profit == pytest.approx(200 * 106 / 104 - 200)  # 3.85
    assert grid.cycles == 2
    assert grid.profit == pytest.approx(200 * 108 / 105 - 200 + 200 * 106 / 104 - 200)

    # nothing happens while the price stays between the nearest orders
    for price in (105, 107.9, 104.1):
        assert grid.on_price(price) == []
    assert grid.equity(105) == pytest.approx(grid.usdt + grid.coins * 105)


def test_fees_are_taken_on_both_sides_and_the_units_still_fit():
    """0.1% a side: a unit plus its fee is exactly 200, so five units use the 1,000 to the cent."""
    grid = five_cells(fee_rate=0.001)
    assert grid.unit == pytest.approx(200 / 1.001)
    grid.start(100)  # everything is bought
    assert grid.usdt == pytest.approx(0, abs=1e-9) and grid.unfunded_buys == 0
    assert grid.fees_paid == pytest.approx(5 * 200 / 1.001 * 0.001)
    (sold,) = grid.on_price(102)
    amount = (200 / 1.001) / 100
    assert sold.amount == pytest.approx(amount) and sold.value == pytest.approx(amount * 102)
    assert sold.fee == pytest.approx(amount * 102 * 0.001)
    assert sold.profit == pytest.approx(amount * 102 * 0.999 - 200)  # 3.59: what came back less what the unit cost
    assert grid.usdt == pytest.approx(amount * 102 * 0.999)


def test_a_buy_without_the_money_for_it_is_counted_not_made():
    """Steps narrower than the fees lose a little on every cycle, until a buy cannot be paid for."""
    grid = Grid(100, 100.5, 5, geometric=False, total_investment=1000, fee_rate=0.01)
    assert smallest_step_pct(grid.levels) < break_even_step_pct(0.01)
    grid.start(100)
    for _ in range(40):
        grid.on_price(100.5)
        grid.on_price(100)
    assert grid.unfunded_buys > 0 and grid.usdt >= 0
    assert grid.profit < 0 and grid.equity(100) < 1000
    # a buy that cannot be paid for is counted once, however often the price is looked at below its line
    missed = grid.unfunded_buys
    for _ in range(5):
        grid.on_price(100)
    assert grid.unfunded_buys == missed


@pytest.mark.parametrize("investment", [753, 10_000, 250_000, 1_000_000, 3_000_000_000])
def test_every_unit_can_be_paid_for_whatever_the_size_of_the_investment(investment):
    """Seventy-five cells, all bought at once at the bottom of the range: the money is exactly enough."""
    grid = Grid(60000, 73000, 75, geometric=True, total_investment=investment, fee_rate=0.001)
    fills = grid.start(60000)
    assert len(fills) == 75 and grid.unfunded_buys == 0
    assert abs(grid.usdt) < investment * 1e-9


def test_an_order_fills_when_the_price_is_exactly_on_its_line():
    grid = five_cells()
    grid.start(105)
    assert [(f.side, f.price) for f in grid.on_price(104)] == [("buy", 104)]
    assert [(f.side, f.price) for f in grid.on_price(106)] == [("sell", 106)]
    assert [(f.side, f.price) for f in grid.on_price(108)] == [("sell", 108)]
    assert grid.cycles == 2


def test_sells_met_on_the_way_up_come_back_lowest_first():
    grid = five_cells()
    grid.start(100)  # all five cells bought
    assert [f.price for f in grid.on_price(107)] == [102, 104, 106]
    assert grid.nearest_sell() == 108 and grid.nearest_buy() == 104
    assert [f.price for f in grid.on_price(101)] == [104, 102]  # and buys on the way down highest first
    assert grid.nearest_buy() == 100 and grid.nearest_sell() == 104


def test_the_books_with_a_fee_by_hand():
    """0.1% a side on the by-hand grid: a unit is 199.80 and costs 200 with its fee."""
    grid = five_cells(fee_rate=0.001)
    unit = 200 / 1.001
    grid.start(105)
    assert grid.usdt == pytest.approx(600) and grid.coins == pytest.approx(2 * unit / 105)
    assert grid.equity(105) == pytest.approx(600 + 2 * unit)  # 999.60: the two buying fees are gone, nothing else
    assert grid.fees_paid == pytest.approx(2 * unit * 0.001)
    (sold,) = grid.on_price(108)
    assert grid.usdt == pytest.approx(600 + unit / 105 * 108 * 0.999)
    assert grid.equity(108) == pytest.approx(600 + unit / 105 * 108 * 0.999 + unit / 105 * 108)
    assert grid.profit == pytest.approx(unit / 105 * 108 * 0.999 - 200) and sold.profit == pytest.approx(grid.profit)
    assert grid.fees_paid == pytest.approx(2 * unit * 0.001 + unit / 105 * 108 * 0.001)


def test_nothing_is_left_over_once_everything_is_sold():
    """Seventy-five units bought and sold one by one: the coins come back to exactly nothing, not to a rounding crumb."""
    grid = Grid(60000, 73000, 75, geometric=True, total_investment=10_000, fee_rate=0.001)
    grid.start(60000)
    sold = grid.on_price(73000)
    assert len(sold) == 75 and grid.coins == 0.0 and grid.cycles == 75
    assert grid.equity(73000) == grid.usdt > 10_000


def test_prices_too_small_for_cents_are_refused():
    with pytest.raises(ValueError, match="kept in cents"):
        Grid(0.001, 0.05, 5, geometric=False, total_investment=1000)


# ----------------------------------------------------------------------- the stops

def test_the_stop_loss_sells_everything_at_the_price_seen_and_ends_the_grid():
    grid = five_cells(stop_loss_price=101)
    grid.start(105)
    assert [f.price for f in grid.on_price(103)] == [104]  # one more unit bought on the way down
    fills = grid.on_price(100.5)
    # the buy resting on 102 filled on the way down; then all four units are sold at the price seen
    assert [(f.side, f.price, f.reason) for f in fills] == [("buy", 102, "grid")] + [("sell", 100.5, "stop")] * 4
    assert sum(f.amount for f in fills[1:]) == pytest.approx(400 / 105 + 200 / 104 + 200 / 102)
    assert grid.usdt == pytest.approx(200 + (400 / 105 + 200 / 104 + 200 / 102) * 100.5)
    assert grid.coins == pytest.approx(0) and grid.stopped_reason.startswith("STOP-LOSS triggered at $100.50")
    assert grid.open_buys() == [] and grid.open_sells() == []
    assert grid.cycles == 0 and grid.profit == 0  # a forced sale is not a completed cycle
    assert grid.on_price(109) == [] and grid.usdt == pytest.approx(grid.equity(109))


def test_the_take_profit_and_the_drawdown_stop():
    grid = five_cells(take_profit_price=109)
    grid.start(105)
    grid.on_price(108)
    fills = grid.on_price(109.5)
    assert [(f.reason, f.price) for f in fills] == [("stop", 109.5)] and "TAKE-PROFIT" in grid.stopped_reason

    grid = five_cells(max_drawdown_pct=2.0)
    grid.start(105)  # 400 in coins at 105
    assert grid.on_price(104.5) == []
    # at 102: three units are held by then; worked out below, the loss from the peak of 1,000 passes 2% a little lower
    grid.on_price(103.9), grid.on_price(101.9)
    assert not grid.stopped_reason
    held = 400 / 105 + 200 / 104 + 200 / 102
    assert grid.coins == pytest.approx(held)
    limit_price = (980 - grid.usdt) / held  # where equity is exactly 980
    assert 100 < limit_price < 101.9
    assert grid.on_price(limit_price + 0.05) == [] and not grid.stopped_reason
    fills = grid.on_price(limit_price - 0.05)
    assert "MAX DRAWDOWN triggered: 2.0%" in grid.stopped_reason and all(f.reason == "stop" for f in fills)
    assert grid.coins == pytest.approx(0)


def test_the_price_at_which_the_drawdown_limit_is_reached_is_measured_from_the_peak():
    grid = five_cells(max_drawdown_pct=2.0)
    assert grid.price_at_drawdown_limit() is None  # nothing held yet
    grid.start(105)
    grid.on_price(109)  # the unit sold at 108 on the way; the books are worth 1,013.33 at 109, the best so far
    peak = 600 + 200 * 108 / 105 + 200 / 105 * 109
    assert grid.peak == pytest.approx(peak)
    # one unit of 200 / 105 coins is left next to 805.71 in cash: worth 2% less than the peak at 98.36
    limit = (peak * 0.98 - (600 + 200 * 108 / 105)) / (200 / 105)
    assert grid.price_at_drawdown_limit() == pytest.approx(limit) and 98 < limit < 99
    # on the way there more is bought, and the price moves up with every purchase
    grid.on_price(105.9)  # buys back at 106
    after_one_buy = (peak * 0.98 - (400 + 200 * 108 / 105)) / (200 / 105 + 200 / 106)
    assert grid.price_at_drawdown_limit() == pytest.approx(after_one_buy) and limit < after_one_buy < 104
    grid.on_price(104)  # that is below the next buy, on 104, so the buy comes first
    after_two_buys = (peak * 0.98 - (200 + 200 * 108 / 105)) / (200 / 105 + 200 / 106 + 200 / 104)
    assert grid.price_at_drawdown_limit() == pytest.approx(after_two_buys) and 102 < after_two_buys < 104
    assert not grid.stopped_reason
    fills = grid.on_price(after_two_buys)  # reached before the buy on 102
    assert grid.stopped_reason.startswith("MAX DRAWDOWN triggered: 2.0%")
    assert [(f.side, f.reason) for f in fills] == [("sell", "stop")] * 3
    assert grid.usdt == pytest.approx(peak * 0.98) and grid.coins == 0.0  # exactly nothing left, not a crumb
    assert grid.price_at_drawdown_limit() is None and grid.nearest_buy() is None and grid.nearest_sell() is None


def test_the_peak_follows_the_best_value_seen():
    grid = five_cells(max_drawdown_pct=50)
    grid.start(105)
    grid.on_price(109)
    # the unit sold on the way up was sold at 108, so at 109 the books are worth 805.71 + (200 / 105) x 109
    best = 600 + 200 * 108 / 105 + 200 / 105 * 109
    assert grid.peak == pytest.approx(best) and grid.equity(109) == pytest.approx(best)
    grid.on_price(107)
    assert grid.peak == pytest.approx(best)  # not lowered again
    assert grid.drawdown_pct(107) == pytest.approx((best - grid.equity(107)) / best * 100)


# ------------------------------------------------------ what must hold at every step

@pytest.mark.parametrize("geometric, fee_rate, seed", [(False, 0.0, 1), (True, 0.001, 2), (True, 0.0005, 3), (False, 0.002, 4)])
def test_the_books_balance_along_a_long_random_path(geometric, fee_rate, seed):
    rng = random.Random(seed)
    grid = Grid(60000, 80000, 12, geometric=geometric, total_investment=5000, fee_rate=fee_rate)
    price = 70000.0
    fills = grid.start(price)
    fees = sum(f.fee for f in fills)
    earned = 0.0
    cycles = 0
    for _ in range(20000):
        price = min(max(price * math.exp(rng.gauss(0, 0.004)), 55000), 85000)
        for f in grid.on_price(price):
            fees += f.fee
            assert f.price in grid.levels  # every fill is at a line
            if f.side == "sell":
                earned += f.profit
                cycles += 1
                assert f.profit > 0  # the steps are wider than the fees here
        # one order per cell, and never two on a line that a single price could fill both ways
        assert len(grid.open_buys()) + len(grid.open_sells()) == 12
        assert not set(grid.open_buys()) & set(grid.open_sells())
        # the coins are exactly the coins of the filled cells
        assert grid.coins == pytest.approx(sum(cell.amount for cell in grid.cells), abs=1e-12)
        # money in = money out: what was put in plus what the cycles earned is in cash or in filled cells
        assert grid.usdt + sum(cell.cost for cell in grid.cells) == pytest.approx(5000 + grid.profit, abs=1e-6)
        assert grid.usdt >= -1e-9
        # a buy rests below the price and a sell above it, always
        assert all(line < price for line in grid.open_buys()) and all(line > price for line in grid.open_sells())
        assert grid.nearest_buy() == max(grid.open_buys(), default=None)
        assert grid.nearest_sell() == min(grid.open_sells(), default=None)
    assert cycles == grid.cycles > 50 and earned == pytest.approx(grid.profit)
    assert fees == pytest.approx(grid.fees_paid) and grid.unfunded_buys == 0


def test_the_lines_view_for_the_dashboard():
    grid = five_cells()
    grid.start(104.5)  # cells 2, 3, 4 filled; buys on 100 and 102; sells on 106, 108, 110
    view = grid.lines()
    assert [entry["price"] for entry in view] == [100, 102, 104, 106, 108, 110]
    assert [entry["has_buy_order"] for entry in view] == [True, True, False, False, False, False]
    assert [entry["has_sell_order"] for entry in view] == [False, False, False, True, True, True]
    assert [entry["holding_crypto"] for entry in view] == [False, False, True, True, True, False]
    stopped = five_cells(stop_loss_price=103)
    stopped.start(104.5)
    stopped.on_price(102.5)
    assert not any(entry["has_buy_order"] or entry["has_sell_order"] or entry["holding_crypto"] for entry in stopped.lines())
