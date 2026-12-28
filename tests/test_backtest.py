"""
The backtester on made-up candles: the order prices are taken in, a run worked out by
hand, the stop, a start outside the range, and the fact that the range is set from the
first price alone.

A candle is [time in ms, open, high, low, close, volume].
"""
import contextlib
import io
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest

import backtest
from backtest import BacktestConfig, auto_range, price_path, simulate, walk
from grid_engine import Grid

FIVE_MINUTES = 300_000


def candles(*ohlc, start=0):
    return [[start + i * FIVE_MINUTES, o, h, l, c, 1.0] for i, (o, h, l, c) in enumerate(ohlc)]


def five_cells(**settings):
    base = dict(lower_price=100, upper_price=110, num_grids=5, geometric=False, total_investment=1000,
                fee_rate=0.0, max_drawdown_pct=0.0)
    return BacktestConfig(**{**base, **settings})


def test_a_candle_is_taken_low_first_when_it_rose_and_high_first_when_it_fell():
    assert price_path([0, 105, 108, 104, 107, 1]) == (105, 104, 108, 107)
    assert price_path([0, 105, 108, 104, 103, 1]) == (105, 108, 104, 103)
    assert price_path([0, 105, 108, 104, 105, 1]) == (105, 104, 108, 105)  # unchanged counts as risen


def test_the_range_is_a_percentage_either_side_of_the_starting_price():
    assert auto_range(100, 5) == (95, 105)
    assert auto_range(73694.1, 5) == (round(73694.1 * 0.95, 2), round(73694.1 * 1.05, 2))


def test_three_candles_by_hand():
    """Starts at 105 with the cells above 106 bought. Sells at 108, buys back at 106 and 104, sells at 106."""
    window = candles((105, 108.5, 104.5, 108),      # dips to 104.5 (no buy: that one rests on 104), then 108.5: sell at 108
                     (108, 108.2, 103.5, 104),      # 108.2 (nothing), then down to 103.5: buys at 106 and 104
                     (104, 106.5, 103.9, 106.2))    # 103.9 (nothing), then 106.5: the unit bought at 104 is sold at 106
    r = simulate(five_cells(), window)
    first, second = 200 * 108 / 105 - 200, 200 * 106 / 104 - 200
    assert r["num_cycles"] == 2 and r["grid_profit"] == pytest.approx(first + second)
    assert r["total_trades"] == 6  # two to start, then one sale, two buys, one sale
    usdt = 600 + 200 * 108 / 105 - 400 + 200 * 106 / 104
    coins = 200 / 105 + 200 / 106  # the top cell's unit and the one bought back at 106
    assert r["usdt_balance"] == pytest.approx(usdt) and r["crypto_balance"] == pytest.approx(coins)
    assert r["final_equity"] == pytest.approx(usdt + coins * 106.2)
    assert r["total_return_pct"] == pytest.approx((usdt + coins * 106.2 - 1000) / 10)
    assert r["buy_hold_return_pct"] == pytest.approx((106.2 - 105) / 105 * 100)
    assert (r["start_price"], r["end_price"], r["price_min"], r["price_max"]) == (105, 106.2, 103.5, 108.5)
    assert r["in_range_pct"] == 100 and r["started_inside"] and not r["stopped_reason"]
    assert r["days_actual"] == pytest.approx(10 / 1440) and r["total_fees"] == 0 and r["unfunded_buys"] == 0
    assert r["step_pct"] == pytest.approx(2 / 108 * 100)


def test_a_fall_through_the_grid_trips_the_drawdown_stop_and_the_rest_is_sat_out_in_cash():
    window = candles((105, 105, 104.9, 105), (105, 105, 99, 99.5), (99.5, 99.6, 90, 91), (91, 130, 91, 130), start=1_000_000)
    r = simulate(five_cells(max_drawdown_pct=5.0), window)
    # Second candle: buys at 104, 102 and 100 on the way to 99. All the money is in coins now:
    held = 400 / 105 + 200 / 104 + 200 / 102 + 200 / 100  # 9.6934 of them
    assert held * 99 > 950  # worth 959.65 at 99, a loss of 4%: not yet
    # Third candle falls to 90. The coins are worth 950 at 98.005, and that is where they are sold,
    # not at the 90 the candle went on to.
    assert r["stopped_reason"].startswith("MAX DRAWDOWN triggered: 5.0%")
    assert r["stopped_at"] == 1_000_000 + 2 * FIVE_MINUTES
    assert r["final_equity"] == pytest.approx(950) and r["crypto_balance"] == pytest.approx(0)
    assert r["total_return_pct"] == pytest.approx(-5) and r["max_drawdown_pct"] == pytest.approx(5)  # the rally to 130 changes nothing
    assert r["total_trades"] == 2 + 3 + 5
    without = simulate(five_cells(), window)
    assert not without["stopped_reason"] and without["final_equity"] > 1000  # held through, and sold all the way up
    assert without["max_drawdown_pct"] == pytest.approx((1000 - held * 90) / 10)  # 12.8% at the low of 90


def test_a_fall_after_a_rise_by_hand_with_a_line_and_the_limit_on_the_same_leg():
    """Up to 109 (one sale at 108), then one candle down to 95 with a 2% drawdown stop.

    The books are worth most at the second candle's high of 109.1: 1,013.52. On the way down a unit
    is bought back at 106 and one at 104; with those three units the books are worth 2% less than
    that at 102.81, before the buy on 102 is reached. That is where everything is sold.
    """
    window = candles((105, 109, 104.5, 109), (109, 109.1, 95, 96))
    r = simulate(five_cells(max_drawdown_pct=2.0), window)
    peak = 600 + 200 * 108 / 105 + 200 / 105 * 109.1
    coins = 200 / 105 + 200 / 106 + 200 / 104
    cash = 600 + 200 * 108 / 105 - 400
    stop_price = (0.98 * peak - cash) / coins
    assert 102 < stop_price < 104
    assert r["stopped_reason"].startswith("MAX DRAWDOWN triggered: 2.0%") and r["stopped_at"] == FIVE_MINUTES
    assert r["final_equity"] == pytest.approx(0.98 * peak) and r["final_equity"] == pytest.approx(cash + coins * stop_price)
    assert r["total_trades"] == 2 + 1 + 2 + 3 and r["num_cycles"] == 1
    assert r["max_drawdown_pct"] == pytest.approx(2.0)
    # the same candles with the stop noticed only at the candle's low: two more buys, and everything sold at 95
    late = simulate(five_cells(max_drawdown_pct=2.0), window, stops_act_on_the_way=False)
    more_coins = coins + 200 / 102 + 200 / 100
    assert late["final_equity"] == pytest.approx(cash - 400 + more_coins * 95) and late["total_trades"] == 2 + 1 + 4 + 5
    assert late["final_equity"] < r["final_equity"]


def test_walking_pauses_at_whatever_comes_first():
    """A take-profit below the next sell line is reached first and sells everything there."""
    grid = Grid(100, 110, 5, geometric=False, total_investment=1000, fee_rate=0.0, take_profit_price=107)
    grid.start(105)
    fills = walk(grid, 105, 109.5)
    assert [(f.reason, f.price) for f in fills] == [("stop", 107), ("stop", 107)]
    assert grid.usdt == pytest.approx(600 + 400 / 105 * 107)
    # a stop-loss between two buy lines: the buy above it fills, the one below it does not
    grid = Grid(100, 110, 5, geometric=False, total_investment=1000, fee_rate=0.0, stop_loss_price=103)
    grid.start(105)
    fills = walk(grid, 105, 99)
    assert [(f.side, f.price) for f in fills] == [("buy", 104)] + [("sell", 103)] * 3
    # nothing to pause at: one step
    grid = Grid(100, 110, 5, geometric=False, total_investment=1000, fee_rate=0.0)
    grid.start(105)
    assert walk(grid, 105, 105.5) == [] and walk(grid, 105.5, 105.5) == []


def test_a_grid_that_runs_out_of_money_still_gets_to_the_end_of_the_candles():
    """Steps narrower than the fees: buys go unpaid, and the walk must not wait on them for ever."""
    zigzag = candles(*[(100.2, 100.5, 100.0, 100.3) if i % 2 else (100.3, 100.5, 100.0, 100.2) for i in range(400)])
    r = simulate(BacktestConfig(lower_price=100, upper_price=100.5, num_grids=5, total_investment=1000,
                                fee_rate=0.01, max_drawdown_pct=0.0), zigzag)
    assert r["unfunded_buys"] >= 1 and r["final_equity"] < 1000 and r["grid_profit"] < 0


def test_small_things_the_report_depends_on():
    # a start exactly on the edge of the range is inside it
    edge = simulate(five_cells(), candles((100, 100.5, 100, 100.2)))
    assert edge["started_inside"] and simulate(five_cells(), candles((110, 110, 109.8, 109.9)))["started_inside"]
    # time in range: closes of 105, 111 and 99 on a grid from 100 to 110
    assert simulate(five_cells(), candles((105, 105.5, 104.5, 105), (105, 111.5, 105, 111), (111, 111, 98.5, 99)))["in_range_pct"] == pytest.approx(100 / 3)
    # the cycle profit reported is the engine's, fees taken off once
    one = simulate(five_cells(fee_rate=0.001), candles((105, 108.5, 104.5, 108)))
    unit = 200 / 1.001
    assert one["num_cycles"] == 1 and one["grid_profit"] == pytest.approx(unit / 105 * 108 * 0.999 - 200)
    assert one["total_fees"] == pytest.approx(2 * unit * 0.001 + unit / 105 * 108 * 0.001)
    assert one["final_equity"] == pytest.approx(600 + unit / 105 * 108 * 0.999 + unit / 105 * 108)


def test_the_range_is_set_automatically_when_either_end_is_missing():
    window = candles((200, 201, 199, 200))
    for given in (dict(lower_price=150, upper_price=0), dict(lower_price=0, upper_price=250), dict()):
        config = BacktestConfig(range_pct=5, **given)
        with contextlib.redirect_stdout(io.StringIO()):
            backtest.run_backtest(config, window)
        assert (config.lower_price, config.upper_price) == (190, 210)


def test_a_stop_loss_and_a_take_profit_act_at_their_own_price_inside_a_candle():
    fall = simulate(five_cells(stop_loss_price=101), candles((105, 105.5, 96, 97)))
    # on the way down: buys at 104 and 102, then everything is sold at 101, not at 96
    held = 400 / 105 + 200 / 104 + 200 / 102
    assert fall["stopped_reason"].startswith("STOP-LOSS triggered at $101.00")
    assert fall["final_equity"] == pytest.approx(200 + held * 101)
    rise = simulate(five_cells(take_profit_price=109), candles((105, 112, 104.5, 111)))
    # on the way up: the unit of the cell 106-108 is sold at 108, the last one at the take-profit price of 109
    assert rise["stopped_reason"].startswith("TAKE-PROFIT triggered at $109.00")
    assert rise["final_equity"] == pytest.approx(600 + 200 / 105 * 108 + 200 / 105 * 109)


def test_a_start_outside_the_range_is_run_anyway_and_said_so():
    below = simulate(five_cells(), candles((95, 96, 94, 95.5), (95.5, 112, 95, 111)))
    assert not below["started_inside"]
    assert below["num_cycles"] == 5 and below["total_trades"] == 10  # five units bought at 95, all five sold on the way up
    assert below["crypto_balance"] == pytest.approx(0)
    assert below["final_equity"] == pytest.approx(200 / 95 * (102 + 104 + 106 + 108 + 110))
    above = simulate(five_cells(), candles((115, 116, 114, 115)))
    assert not above["started_inside"] and above["total_trades"] == 0 and above["final_equity"] == 1000


def test_the_range_comes_from_the_first_price_and_from_nothing_later():
    calm = candles((200, 201, 199, 200), (200, 202, 198, 201))
    wild = candles((200, 201, 199, 200), (200, 400, 50, 300))
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        a = backtest.run_backtest(BacktestConfig(range_pct=5), calm)
        b = backtest.run_backtest(BacktestConfig(range_pct=5), wild)
    assert (a["config"].lower_price, a["config"].upper_price) == (190, 210)
    assert (b["config"].lower_price, b["config"].upper_price) == (190, 210)
    assert "Auto range: $190.00 - $210.00 (+/-5% around the starting price $200.00)" in printed.getvalue()
    # a range that is given is left alone
    given = BacktestConfig(lower_price=150, upper_price=250)
    with contextlib.redirect_stdout(io.StringIO()):
        backtest.run_backtest(given, calm)
    assert (given.lower_price, given.upper_price) == (150, 250)


def test_the_printed_report_carries_the_notes_that_apply():
    def report(config, window):
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            backtest.print_results(backtest.run_backtest(config, window))
        return printed.getvalue()

    plain = report(five_cells(), candles((105, 108.5, 104.5, 108)))
    assert "Total return:" in plain and "Grid vs B&H:" in plain and "NOTE" not in plain and "STOPPED" not in plain
    assert "Annualized" not in plain  # a few weeks are not multiplied up to a year any more
    outside = report(five_cells(), candles((95, 96, 94, 95.5)))
    assert "NOTE: at the start of this window the price ($95.00) was outside the range." in outside
    stopped = report(five_cells(max_drawdown_pct=5.0), candles((105, 105, 104.9, 105), (105, 105, 99, 99.5), (99.5, 99.6, 90, 91)))
    assert "STOPPED on 1970-01-01 00:10 UTC and stayed in USDT from then on:" in stopped
    tight = report(BacktestConfig(lower_price=100, upper_price=101, num_grids=20, total_investment=1000,
                                  max_drawdown_pct=0), candles((100.5, 100.6, 100.4, 100.5)))
    assert "A cycle across a gap that narrow loses money." in tight and "0.200%" in tight


def test_the_sweep_centres_every_grid_on_the_starting_price_and_ranks_by_return():
    window = candles(*[(100 + (i % 7), 104 + (i % 7), 98 + (i % 7), 101 + (i % 7)) for i in range(60)])
    results = backtest.sweep(BacktestConfig(total_investment=1000, max_drawdown_pct=0), window)
    assert len(results) == 6 * 8 * 2
    stops = backtest.sweep(BacktestConfig(total_investment=1000, max_drawdown_pct=7, stop_loss_price=50,
                                          take_profit_price=500, fee_rate=0.002), window)
    assert {(r["_cfg"].max_drawdown_pct, r["_cfg"].stop_loss_price, r["_cfg"].take_profit_price, r["_cfg"].fee_rate)
            for r in stops} == {(7, 50, 500, 0.002)}
    returns = [r["total_return_pct"] for r in results]
    assert returns == sorted(returns, reverse=True)
    for r in results:
        cfg = r["_cfg"]
        assert (cfg.lower_price, cfg.upper_price) == auto_range(100, cfg.range_pct)
        assert r["started_inside"]
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        backtest.run_sweep(BacktestConfig(total_investment=1000, max_drawdown_pct=0), window)
    text = printed.getvalue()
    assert "Every grid is centred on the starting price $100.00" in text
    assert "HIGHEST RETURN ON THESE DAYS" in text and "It was picked by looking at these same days." in text
    marked = [line for line in text.splitlines() if line.rstrip().endswith("*")]
    assert any(line.split()[0] == "200" and line.split()[1] == "3%" for line in marked)  # 200 cells in 6%: 0.03% apart


class FakeExchange:
    """Serves 5-minute candles between two times, 300 at a time, with the last one repeated in the next batch."""
    rateLimit = 0
    calls = []

    def __init__(self, options=None):
        self.options = options

    def fetch_ohlcv(self, symbol, timeframe, since, limit):
        FakeExchange.calls.append(since)
        first = -(-since // FIVE_MINUTES) * FIVE_MINUTES
        times = [first + i * FIVE_MINUTES for i in range(limit) if first + i * FIVE_MINUTES < FakeExchange.newest]
        return [[t, 1.0, 2.0, 0.5, 1.5, 9.0] for t in times]


def test_fetching_pages_through_the_window_and_stops_at_its_end(monkeypatch):
    end = datetime(2026, 4, 15, 4, 30, tzinfo=timezone.utc)
    FakeExchange.calls, FakeExchange.newest = [], int((end + timedelta(days=3)).timestamp() * 1000)
    monkeypatch.setitem(sys.modules, "ccxt", types.SimpleNamespace(okx=FakeExchange))
    monkeypatch.setattr(backtest.time, "sleep", lambda seconds: None)
    with contextlib.redirect_stdout(io.StringIO()):
        got = backtest.fetch_candles("BTC/USDT", "5m", 2, end)
    assert len(got) == 2 * 288 and len({c[0] for c in got}) == len(got)
    assert got[0][0] == int((end - timedelta(days=2)).timestamp() * 1000)
    assert got[-1][0] == int(end.timestamp() * 1000) - FIVE_MINUTES  # nothing from the end onwards
    assert len(FakeExchange.calls) == 2


def test_the_command_line_passes_its_options_on(monkeypatch):
    seen = {}

    def fake_run(config, candles=None, end=None):
        seen.update(config=config, end=end)
        return {"stub": True}

    monkeypatch.setattr(backtest, "run_backtest", fake_run)
    monkeypatch.setattr(backtest, "print_results", lambda r: seen.update(printed=r))
    backtest.main(["--days", "60", "--end", "2026-04-15", "--grids", "20", "--range-pct", "5", "--geometric",
                   "--max-drawdown", "0", "--fee", "0.002", "--investment", "500"])
    cfg = seen["config"]
    assert (cfg.days, cfg.num_grids, cfg.range_pct, cfg.geometric, cfg.max_drawdown_pct, cfg.fee_rate,
            cfg.total_investment) == (60, 20, 5, True, 0, 0.002, 500)
    assert seen["end"] == datetime(2026, 4, 16, tzinfo=timezone.utc)  # through the end of the day named
    assert seen["printed"] == {"stub": True}
    backtest.main([])
    assert seen["end"] is None and seen["config"].max_drawdown_pct == 10.0 and seen["config"].days == 30
