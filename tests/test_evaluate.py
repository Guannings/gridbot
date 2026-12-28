"""
evaluate.py: which windows it runs, how it sorts and summarises them, where its prices
come from, and that the numbers kept in results/ are the ones its own code gives.
"""
import csv
import json
import pathlib
import statistics
import sys
import types
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import evaluate
from backtest import BacktestConfig, simulate

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIVE_MINUTES = 300_000
QUIET = lambda text: None


def made_up_candles(days, start="2024-03-01", seed=3, drift=0.0, first_offset=0):
    """An unbroken run of 5-minute candles from 50,000 that wanders a little (and sinks, with a negative drift)."""
    rng = np.random.default_rng(seed)
    n = days * 288
    close = 50_000 * np.exp(np.cumsum(rng.normal(drift, 0.0012, n)))
    open_ = np.concatenate([[50_000.0], close[:-1]])
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.0005, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.0005, n)))
    t0 = int(datetime.fromisoformat(start).replace(tzinfo=timezone.utc).timestamp() * 1000) + first_offset
    times = t0 + np.arange(n) * FIVE_MINUTES
    return np.column_stack([times, open_, high, low, close, np.ones(n)])


def default_config(lower, upper, stop):
    return BacktestConfig(days=30, num_grids=10, geometric=True, lower_price=lower, upper_price=upper,
                          fee_rate=0.001, total_investment=10000.0, max_drawdown_pct=stop)


# ------------------------------------------------------------------------------ one window

def test_one_window_is_the_default_grid_around_its_first_price():
    window = made_up_candles(30).tolist()
    row = evaluate.run_window(window, 30)
    assert row["start"] == "2024-03-01" and row["days"] == 30
    assert (row["lower"], row["upper"]) == (47500.0, 52500.0) and row["start_price"] == 50_000
    assert row["hold"] == pytest.approx((window[-1][4] / 50_000 - 1) * 100) and row["end_price"] == window[-1][4]
    by_hand = simulate(default_config(47500.0, 52500.0, 10.0), window)
    assert row["grid"] == by_hand["total_return_pct"] and row["cycles"] == by_hand["num_cycles"]
    assert not row["stopped"] and row["stopped_after_days"] is None
    assert row["grid"] == row["grid_without_stop"] == row["grid_stop_at_candle_low"]  # no stop, so all three agree


def test_a_window_that_is_stopped_keeps_its_three_results_apart():
    window = made_up_candles(30, drift=-0.00004).tolist()  # sinks by about 29% over the month
    row = evaluate.run_window(window, 30)
    with_stop = simulate(default_config(47500.0, 52500.0, 10.0), window)
    without = simulate(default_config(47500.0, 52500.0, 0.0), window)
    at_low = simulate(default_config(47500.0, 52500.0, 10.0), window, stops_act_on_the_way=False)
    assert row["hold"] < -20 and row["stopped"] is True and with_stop["stopped_reason"] and not without["stopped_reason"]
    # stopped 10% below the best value the books had reached, which was a little above where they started
    assert row["grid"] == with_stop["total_return_pct"] and -10.2 < row["grid"] < -5
    assert row["grid_without_stop"] == without["total_return_pct"] < row["grid"] - 5
    assert row["grid_stop_at_candle_low"] == at_low["total_return_pct"] < row["grid"]  # noticed later, sold lower
    assert row["stopped_after_days"] == pytest.approx((with_stop["stopped_at"] - window[0][0]) / 86_400_000)
    assert 0 < row["stopped_after_days"] < 30
    assert 10.0 <= row["max_drawdown_pct"] < 10.2  # the limit, plus the fee of the sale


# ----------------------------------------------------------------------- which windows

def test_every_midnight_start_that_fits_is_run_once(tmp_path):
    candles = made_up_candles(95)
    rows = evaluate.all_windows(candles, jobs=1, log=QUIET)
    by_length = {days: [r for r in rows if r["days"] == days] for days in (30, 60, 90)}
    assert {days: len(found) for days, found in by_length.items()} == {30: 66, 60: 36, 90: 6}  # 95 - 30 + 1, and so on
    starts = [r["start"] for r in by_length[30]]
    assert starts[0] == "2024-03-01" and starts[-1] == "2024-05-05" and len(set(starts)) == 66
    # candles that begin in the middle of a day: the first window waits for the next midnight
    late = made_up_candles(31, first_offset=7 * 3_600_000)[: 31 * 288 - 84]
    assert evaluate.window_starts(late) == [(204, 30)]  # 17 hours of 5-minute candles later
    assert [r["start"] for r in evaluate.all_windows(late, jobs=1, log=QUIET)] == ["2024-03-02"]
    # more than one process reads the candles from their file and gives the same rows
    short = made_up_candles(33)
    path = tmp_path / "candles.npy"
    np.save(path, short)
    assert evaluate.all_windows(short, jobs=2, log=QUIET, path=str(path)) == evaluate.all_windows(short, jobs=1, log=QUIET)


def test_candles_that_are_not_what_was_asked_for_are_refused():
    candles = made_up_candles(2)
    start = datetime(2024, 3, 1, tzinfo=timezone.utc)
    evaluate.check_candles(candles)
    evaluate.check_candles(candles, start, start + timedelta(days=2))
    with pytest.raises(ValueError, match="not an unbroken run of 5-minute steps \\(1 breaks\\)"):
        evaluate.check_candles(np.delete(candles, 100, axis=0))
    with pytest.raises(ValueError, match="not an unbroken run"):
        evaluate.check_candles(np.vstack([candles[:50], candles[49:]]))  # one candle twice
    with pytest.raises(ValueError, match="not an unbroken run"):
        evaluate.check_candles(candles[::-1])  # newest first
    broken = candles.copy()
    broken[50, 3] = 0.0
    with pytest.raises(ValueError, match="a price that cannot be one"):
        evaluate.check_candles(broken)
    with pytest.raises(ValueError, match="the candles end at 2024-03-02 23:55, before 2024-03-04 00:00"):
        evaluate.check_candles(candles, start, start + timedelta(days=3))
    with pytest.raises(ValueError, match="the candles start at 2024-03-01 00:00, not at 2024-02-29 00:00"):
        evaluate.check_candles(candles, start - timedelta(days=1), start + timedelta(days=2))


# ----------------------------------------------------------------------------- the summary

def test_the_summary_by_hand():
    def row(days, hold, grid, stopped=False, without=None, at_low=None, in_range=50.0, cycles=10):
        return {"days": days, "hold": hold, "grid": grid, "grid_without_stop": grid if without is None else without,
                "grid_stop_at_candle_low": grid if at_low is None else at_low,
                "stopped": stopped, "in_range_pct": in_range, "cycles": cycles}

    rows = [row(30, 12.0, 3.0), row(30, 6.0, 2.0), row(30, 1.0, 4.0), row(30, -2.0, -1.0),
            row(30, -8.0, -10.0, stopped=True, without=-7.0, at_low=-12.0),
            row(30, -20.0, -9.5, stopped=True, without=-18.0, at_low=-9.5),
            row(60, 5.0, 5.0), row(60, -5.0, 1.0)]
    assert [evaluate.direction(r) for r in rows[:6]] == ["up", "up", "flat", "flat", "down", "down"]
    assert evaluate.direction(row(30, 5.0, 0)) == "flat" and evaluate.direction(row(30, -5.0, 0)) == "flat"  # exactly 5% is flat
    month = evaluate.summarise(rows)["30"]
    everything = month["all"]
    assert everything["windows"] == 6
    assert everything["grid_median"] == pytest.approx(0.5) and everything["hold_median"] == pytest.approx(-0.5)
    assert everything["grid_mean"] == pytest.approx(-11.5 / 6) and everything["hold_mean"] == pytest.approx(-11 / 6)
    assert (everything["grid_lowest"], everything["grid_highest"]) == (-10.0, 4.0)
    assert (everything["hold_lowest"], everything["hold_highest"]) == (-20.0, 12.0)
    assert everything["grid_ahead_of_hold"] == 3 and everything["grid_ahead_of_hold_pct"] == pytest.approx(50)
    assert everything["grid_lost_money"] == 3 and everything["hold_lost_money"] == 3
    assert everything["grid_lost_money_pct"] == pytest.approx(50) and everything["hold_lost_money_pct"] == pytest.approx(50)
    assert everything["stopped"] == 2 and everything["stopped_pct"] == pytest.approx(100 / 3)
    assert everything["stop_left_the_grid_better_off_pct"] == pytest.approx(50)  # -9.5 beats -18; -10 does not beat -7
    no_stop = everything["without_stop"]
    assert no_stop["grid_median"] == pytest.approx(0.5) and no_stop["grid_mean"] == pytest.approx(-17 / 6)
    assert (no_stop["grid_lowest"], no_stop["grid_highest"]) == (-18.0, 4.0)
    assert no_stop["grid_ahead_of_hold_pct"] == pytest.approx(200 / 3)  # 4 > 1, -1 > -2, -7 > -8, -18 > -20
    assert no_stop["grid_lost_money_pct"] == pytest.approx(50)
    worst = everything["stop_at_candle_low"]
    assert worst["grid_lowest"] == -12.0 and worst["grid_mean"] == pytest.approx(-13.5 / 6)
    assert worst["grid_ahead_of_hold_pct"] == pytest.approx(50) and worst["grid_median"] == pytest.approx(0.5)
    assert month["up"]["windows"] == 2 and month["up"]["grid_ahead_of_hold"] == 0
    assert month["flat"]["grid_ahead_of_hold"] == 2 and month["down"]["grid_ahead_of_hold"] == 1
    assert month["down"]["stopped_pct"] == 100 and month["up"]["stop_left_the_grid_better_off_pct"] == 0
    two_months = evaluate.summarise(rows)["60"]
    assert two_months["all"]["grid_ahead_of_hold"] == 1  # equal is not ahead
    assert evaluate.summarise(rows)["90"]["all"] == {"windows": 0}


# --------------------------------------------------------------------------- the prices

class FakeOKX:
    """Serves made-up 5-minute candles 300 at a time, repeating the last one of each batch at the start of the next."""
    rateLimit = 0
    asked = []
    newest = 0

    def __init__(self, options=None):
        pass

    def fetch_ohlcv(self, symbol, timeframe, since, limit):
        FakeOKX.asked.append(since)
        assert len(FakeOKX.asked) < 60, "the download keeps asking"
        first = -(-since // FIVE_MINUTES) * FIVE_MINUTES
        times = [first + i * FIVE_MINUTES for i in range(limit) if first + i * FIVE_MINUTES <= FakeOKX.newest]
        if times and times[0] > since:  # a real exchange can hand back a candle already seen
            times = ([times[0] - FIVE_MINUTES] + times)[:limit]
        return [[t, 1.0, 2.0, 0.5, 1.5, 9.0] for t in times]


def test_downloading_pages_through_and_keeps_each_candle_once(monkeypatch):
    start, end = evaluate.day("2024-03-01"), evaluate.day("2024-03-04")
    FakeOKX.asked, FakeOKX.newest = [], int((end + timedelta(days=2)).timestamp() * 1000)
    monkeypatch.setitem(sys.modules, "ccxt", types.SimpleNamespace(okx=FakeOKX))
    monkeypatch.setattr(evaluate.time, "sleep", lambda seconds: None)  # no waiting between retries here
    candles = evaluate.download("BTC/USDT", start, end, log=QUIET)
    assert len(candles) == 3 * 288 and len(set(candles[:, 0])) == len(candles)
    assert candles[0, 0] == start.timestamp() * 1000 and candles[-1, 0] == end.timestamp() * 1000 - FIVE_MINUTES
    assert (np.diff(candles[:, 0]) == FIVE_MINUTES).all()
    evaluate.check_candles(candles, start, end)
    assert len(FakeOKX.asked) == 3  # 864 candles, 300 at a time
    # an exchange that has nothing newer than the last candle asked for: the download ends, it does not ask for ever
    FakeOKX.asked, FakeOKX.newest = [], int(end.timestamp() * 1000) - FIVE_MINUTES
    up_to_now = evaluate.download("BTC/USDT", start, end, log=QUIET)
    assert np.array_equal(up_to_now, candles) and len(FakeOKX.asked) == 4  # the fourth answer is empty
    FakeOKX.asked = []
    FakeOKX.newest = 0
    with pytest.raises(RuntimeError, match="no candles came back"):
        evaluate.download("BTC/USDT", start, end, log=QUIET)


def test_prices_are_downloaded_once_and_a_short_download_is_not_kept(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(evaluate, "download", lambda symbol, start, end, log=print: asked.append(1) or made_up_candles(2))
    start = evaluate.day("2024-03-01")
    first, path = evaluate.load_candles("BTC/USDT", start, start + timedelta(days=2), str(tmp_path / "cache"), log=QUIET)
    again, same_path = evaluate.load_candles("BTC/USDT", start, start + timedelta(days=2), str(tmp_path / "cache"), log=QUIET)
    assert len(asked) == 1 and path == same_path and np.array_equal(first, again)
    assert pathlib.Path(path).name == "BTC-USDT_5m_2024-03-01_2024-03-03.npy"
    assert evaluate.file_md5(path) == evaluate.file_md5(same_path) and len(evaluate.file_md5(path)) == 32
    # a download that stops a day early is refused, and nothing is left in the cache under the full name
    with pytest.raises(ValueError, match="the candles end at 2024-03-02 23:55"):
        evaluate.load_candles("BTC/USDT", start, start + timedelta(days=3), str(tmp_path / "cache"), log=QUIET)
    assert not pathlib.Path(evaluate.cache_path("BTC/USDT", start, start + timedelta(days=3), str(tmp_path / "cache"))).exists()
    # a kept file that has a hole in it is refused as well
    holed = np.delete(made_up_candles(2), 7, axis=0)
    np.save(evaluate.cache_path("ETH/USDT", start, start + timedelta(days=2), str(tmp_path / "cache")), holed)
    with pytest.raises(ValueError, match="not an unbroken run"):
        evaluate.load_candles("ETH/USDT", start, start + timedelta(days=2), str(tmp_path / "cache"), log=QUIET)


def test_a_whole_run_writes_the_three_files(tmp_path, monkeypatch):
    monkeypatch.setattr(evaluate, "download", lambda symbol, start, end, log=print: made_up_candles(35))
    evaluate.main(["--start", "2024-03-01", "--end", "2024-04-04", "--out", str(tmp_path / "out"),
                   "--cache", str(tmp_path / "cache"), "--jobs", "1"])
    rows = list(csv.DictReader(open(tmp_path / "out" / "windows.csv")))
    assert len(rows) == 6 and list(rows[0]) == evaluate.COLUMNS  # 35 - 30 + 1 windows of 30 days, none longer
    direct = evaluate.run_window(made_up_candles(35)[:30 * 288].tolist(), 30)
    assert float(rows[0]["grid"]) == pytest.approx(direct["grid"], abs=5e-7)  # kept to six decimals
    assert float(rows[0]["hold"]) == pytest.approx(direct["hold"], abs=5e-7) and rows[0]["stopped_after_days"] == ""
    summary = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert summary["candles"] == 35 * 288 and summary["first_day"] == "2024-03-01" and summary["last_day"] == "2024-04-04"
    assert summary["days"] == 35 and summary["stretches_end_to_end"] == {"30": 1, "60": 0, "90": 0}
    assert summary["last_window_starts"] == {"30": "2024-03-06", "60": None, "90": None}
    assert summary["by_length"]["30"]["all"]["windows"] == 6 and summary["readme_windows"] == {}
    assert summary["settings"]["stop_at_drawdown_pct"] == 10.0
    assert (tmp_path / "out" / "grid_vs_hold.png").read_bytes()[:4] == b"\x89PNG"


def test_the_picture_has_buy_and_hold_across_and_the_grid_up(tmp_path):
    rows = [{"days": 30, "start": "2024-03-01", "hold": 12.0, "grid": 3.0, "stopped": False},
            {"days": 30, "start": "2024-03-02", "hold": -15.0, "grid": -10.0, "stopped": True},
            {"days": 60, "start": "2024-03-01", "hold": 99.0, "grid": 99.0, "stopped": False}]
    fig = evaluate.figure(rows, str(tmp_path / "picture.png"))
    axis = fig.axes[0]
    running, stopped = axis.collections
    assert running.get_offsets().tolist() == [[12.0, 3.0]] and stopped.get_offsets().tolist() == [[-15.0, -10.0]]
    assert axis.get_xlabel().startswith("Buy and hold") and axis.get_ylabel().startswith("Grid")


# ----------------------------------------------------------- the old table's three windows

def test_the_old_table_is_run_again_three_ways():
    """Made-up candles up to the moment the old windows are taken to have ended."""
    end = datetime.fromisoformat(evaluate.README_WINDOWS_END).replace(tzinfo=timezone.utc)
    candles = made_up_candles(92, start="2026-01-13", seed=11)
    candles[:, 0] += int(end.timestamp() * 1000) - candles[91 * 288, 0]  # put the end moment 91 days in
    assert evaluate.README_FIGURES == {30: (4.6, 0.8), 60: (16.1, 7.6), 90: (-4.3, -22.8)}  # as the old README printed them
    again = evaluate.readme_windows(candles)
    assert set(again) == {"30", "60", "90"}
    last = 91 * 288
    for days in (30, 60, 90):
        window = candles[last - days * 288:last + 1].tolist()
        closes = [c[4] for c in window]
        middle = (min(closes) + max(closes)) / 2
        got = again[str(days)]
        assert got["printed_in_april_2026"] == {"grid": evaluate.README_FIGURES[days][0], "hold": evaluate.README_FIGURES[days][1]}
        whole = got["range_from_the_whole_window"]
        assert (whole["lower"], whole["upper"]) == (round(middle * 0.95, 2), round(middle * 1.05, 2))
        assert whole["start_price_inside"] == (whole["lower"] <= window[0][1] <= whole["upper"])
        assert whole["grid_without_stop"] == simulate(default_config(whole["lower"], whole["upper"], 0.0), window)["total_return_pct"]
        assert whole["grid"] == simulate(default_config(whole["lower"], whole["upper"], 10.0), window)["total_return_pct"]
        fresh = got["range_around_the_starting_price"]
        assert (fresh["lower"], fresh["upper"]) == (round(window[0][1] * 0.95, 2), round(window[0][1] * 1.05, 2))
        assert fresh["grid"] == simulate(default_config(fresh["lower"], fresh["upper"], 10.0), window)["total_return_pct"]
        # the published backtester, as kept in legacy/, on its own range
        published = evaluate.published_backtester()
        old = published._simulate(published.BacktestConfig(days=days, num_grids=10, geometric=True, range_pct=5.0,
                                                          total_investment=10000.0, fee_rate=0.001,
                                                          lower_price=whole["lower"], upper_price=whole["upper"]), window)
        assert got["published_code_run_again"] == {"grid": old["total_return_pct"], "hold": old["buy_hold_return_pct"]}
        assert got["start_price"] == window[0][1] and got["hold"] == pytest.approx((closes[-1] / window[0][1] - 1) * 100)
    assert evaluate.readme_windows(candles[: 91 * 288 - 5]) == {}  # candles that stop before that moment: nothing to run


def test_the_published_backtester_is_kept_as_it_was():
    text = (ROOT / "legacy" / "backtest_published.py").read_text(encoding="utf-8")
    assert "mid = (min(closes) + max(closes)) / 2" in text  # the range it set from the whole window
    assert "start_price = candles[0][4]" in text and "def run_sweep(base_config):" in text


# ------------------------------------------------------------- the results kept in the repository

RESULTS = ROOT / "results"
SUMMARY = json.loads((RESULTS / "summary.json").read_text())


def saved_rows():
    rows = []
    for r in csv.DictReader(open(RESULTS / "windows.csv")):
        rows.append({"start": r["start"], "days": int(r["days"]), "hold": float(r["hold"]), "grid": float(r["grid"]),
                     "grid_without_stop": float(r["grid_without_stop"]),
                     "grid_stop_at_candle_low": float(r["grid_stop_at_candle_low"]), "cycles": int(r["cycles"]),
                     "in_range_pct": float(r["in_range_pct"]), "stopped": r["stopped"] == "True",
                     "stopped_after_days": float(r["stopped_after_days"]) if r["stopped_after_days"] else None,
                     "start_price": float(r["start_price"]), "lower": float(r["lower"]), "upper": float(r["upper"])})
    return rows


def close_enough(rebuilt, saved, where):
    for key, value in saved.items():
        if isinstance(value, dict):
            close_enough(rebuilt[key], value, where + (key,))
        else:
            assert rebuilt[key] == pytest.approx(value, abs=1e-5), where + (key,)


def test_the_saved_summary_is_what_the_saved_windows_add_up_to():
    rebuilt = evaluate.summarise(saved_rows())
    for days in ("30", "60", "90"):
        for part in ("all", "up", "flat", "down"):
            close_enough(rebuilt[days][part], SUMMARY["by_length"][days][part], (days, part))


def test_the_saved_windows_are_all_of_them_and_each_starts_around_its_own_first_price():
    rows = saved_rows()
    first, last = evaluate.day(SUMMARY["first_day"]), evaluate.day(SUMMARY["last_day"])
    total_days = (last - first).days + 1
    assert SUMMARY["candles"] == total_days * 288 and SUMMARY["days"] == total_days
    for days in (30, 60, 90):
        of_length = [r for r in rows if r["days"] == days]
        assert len(of_length) == total_days - days + 1 == SUMMARY["by_length"][str(days)]["all"]["windows"]
        assert len({r["start"] for r in of_length}) == len(of_length) and of_length[0]["start"] == SUMMARY["first_day"]
        assert of_length[-1]["start"] == SUMMARY["last_window_starts"][str(days)] == f"{last - timedelta(days=days - 1):%Y-%m-%d}"
        assert SUMMARY["stretches_end_to_end"][str(days)] == total_days // days
    for r in rows:
        assert r["lower"] == pytest.approx(r["start_price"] * 0.95, abs=0.011)
        assert r["upper"] == pytest.approx(r["start_price"] * 1.05, abs=0.011)
        assert r["grid"] >= -10.2  # the stop: 10% below the best value, less the fee of the sale
        assert r["grid_stop_at_candle_low"] <= r["grid"] + 1e-6 or not r["stopped"]
        if not r["stopped"]:
            assert r["grid"] == r["grid_without_stop"] and r["stopped_after_days"] is None
        else:
            assert 0 <= r["stopped_after_days"] <= r["days"]


def test_the_saved_numbers_come_out_again_from_the_saved_prices():
    """Runs only where the price file is at hand and is the one the results were made from."""
    path = ROOT / "data_cache" / f"BTC-USDT_5m_{SUMMARY['first_day']}_2026-12-28.npy"
    if not path.exists() or evaluate.file_md5(str(path)) != SUMMARY["candles_md5"]:
        pytest.skip("the price file behind results/ is not here")
    candles = np.load(path)
    by_start = {(r["start"], r["days"]): r for r in saved_rows()}
    for start, days in (("2023-01-01", 30), ("2024-08-01", 30), ("2025-10-01", 60), ("2026-01-10", 90), ("2026-11-28", 30)):
        begin = int(np.searchsorted(candles[:, 0], evaluate.day(start).timestamp() * 1000))
        again = evaluate.run_window(candles[begin:begin + days * 288].tolist(), days)
        saved = by_start[(start, days)]
        for key in ("hold", "grid", "grid_without_stop", "grid_stop_at_candle_low", "cycles", "in_range_pct", "stopped"):
            assert again[key] == pytest.approx(saved[key], abs=1e-5), (start, days, key)
    old = evaluate.readme_windows(candles)
    for days in ("30", "60", "90"):
        close_enough(old[days], SUMMARY["readme_windows"][days], (days,))
