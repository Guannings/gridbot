"""
The README's results against results/summary.json: every row of its tables is rebuilt here
and has to be on the page as rebuilt. A few facts the prose leans on are checked as well.
"""
import json
import pathlib

import pytest

import evaluate

ROOT = pathlib.Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
SUMMARY = json.loads((ROOT / "results" / "summary.json").read_text(encoding="utf-8"))
BY_LENGTH = SUMMARY["by_length"]
OLD = SUMMARY["readme_windows"]
LENGTHS = ("30", "60", "90")
BEFORE_THE_CORRECTIONS = README.split("# **Corrections, December 2026**")[0]


def pct(x):
    text = f"{x:+.1f}%"
    return "+0.0%" if text == "-0.0%" else text


def whole(x):
    return f"{x:.0f}%"


def across(label, cell):
    """One table row: a label and one cell for each window length."""
    return f"| {label} | " + " | ".join(cell(BY_LENGTH[days]["all"]) for days in LENGTHS) + " |"


def rows():
    """Every table row and sentence of the README that carries a figure from the saved run."""
    out = {
        "windows": across("Windows", lambda a: f"{a['windows']:,}"),
        "grid_median": across("Grid: median (the middle result)", lambda a: pct(a["grid_median"])),
        "grid_mean": across("Grid: average", lambda a: pct(a["grid_mean"])),
        "hold_median": across("Buy & hold: median", lambda a: pct(a["hold_median"])),
        "hold_mean": across("Buy & hold: average", lambda a: pct(a["hold_mean"])),
        "ahead": across("Windows in which the grid did better than buy & hold", lambda a: whole(a["grid_ahead_of_hold_pct"])),
        "lost": across("Windows that lost money: grid / buy & hold",
                       lambda a: f"{whole(a['grid_lost_money_pct'])} / {whole(a['hold_lost_money_pct'])}"),
        "grid_range": across("Grid: lowest and highest result", lambda a: f"{pct(a['grid_lowest'])} / {pct(a['grid_highest'])}"),
        "hold_range": across("Buy & hold: lowest and highest result", lambda a: f"{pct(a['hold_lowest'])} / {pct(a['hold_highest'])}"),
        "stopped": across("Windows ended early by the 10% drawdown stop", lambda a: whole(a["stopped_pct"])),
        "nostop_median": across("Grid without the stop: median", lambda a: pct(a["without_stop"]["grid_median"])),
        "nostop_mean": across("Grid without the stop: average", lambda a: pct(a["without_stop"]["grid_mean"])),
        "nostop_ahead": across("Did better than buy & hold", lambda a: whole(a["without_stop"]["grid_ahead_of_hold_pct"])),
        "nostop_lost": across("Lost money", lambda a: whole(a["without_stop"]["grid_lost_money_pct"])),
        "nostop_range": across("Lowest and highest result",
                               lambda a: f"{pct(a['without_stop']['grid_lowest'])} / {pct(a['without_stop']['grid_highest'])}"),
        "stop_helped": across("Of the windows the stop ended, those that ended higher than they would have without it",
                              lambda a: whole(a["stop_left_the_grid_better_off_pct"])),
    }
    for days in LENGTHS:
        for key, label in (("up", "rose more than 5%"), ("flat", "stayed within 5%"), ("down", "fell more than 5%")):
            a = BY_LENGTH[days][key]
            out[f"direction_{days}_{key}"] = (f"| {days} days | {label} | {a['windows']:,} | {pct(a['grid_median'])} | "
                                              f"{pct(a['hold_median'])} | {whole(a['grid_ahead_of_hold_pct'])} | {whole(a['stopped_pct'])} |")
        w = OLD[days]
        fresh = w["range_around_the_starting_price"]
        out[f"old_{days}"] = (f"| {days} days | {pct(w['printed_in_april_2026']['grid'])} | {pct(w['published_code_run_again']['grid'])} | "
                              f"{pct(w['range_from_the_whole_window']['grid_without_stop'])} | {pct(fresh['grid_without_stop'])} | "
                              f"{pct(fresh['grid'])}{' (stopped)' if fresh['stopped'] else ''} | {pct(w['hold'])} |")
    worst = [BY_LENGTH[days]["all"]["stop_at_candle_low"] for days in LENGTHS]
    out["stop_at_its_worst"] = (
        f"the lowest result is {pct(min(w['grid_lowest'] for w in worst))}, the grid did better than buy & hold in "
        + " / ".join(whole(w["grid_ahead_of_hold_pct"]) for w in worst) + " of the windows, and its averages are "
        + " / ".join(pct(w["grid_mean"]) for w in worst))
    stretches = SUMMARY["stretches_end_to_end"]
    out["stretches"] = (f"the period holds {stretches['30']} thirty-day stretches end to end, {stretches['60']} of sixty days "
                        f"and {stretches['90']} of ninety")
    out["span"] = (f"fits between {SUMMARY['first_day']} and {SUMMARY['last_day']} (the last 30-day window starts on "
                   f"{SUMMARY['last_window_starts']['30']})")
    out["candles"] = f"{SUMMARY['candles']:,} five-minute candles"
    ninety = OLD["90"]
    whole_range = ninety["range_from_the_whole_window"]
    out["ninety_range"] = (f"that range ({whole_range['lower']:,.0f} to {whole_range['upper']:,.0f}) lay entirely below the price "
                           f"the window started at ({ninety['start_price']:,.0f})")
    out["ninety_fresh"] = (f"the same window ends at {pct(ninety['range_around_the_starting_price']['grid_without_stop'])} without the "
                           f"stop and at {pct(ninety['range_around_the_starting_price']['grid'])} with it")
    out["not_reproduced"] = (f"it gives {pct(OLD['60']['published_code_run_again']['grid'])} and "
                             f"{pct(OLD['90']['published_code_run_again']['grid'])}, not the "
                             f"{pct(OLD['60']['printed_in_april_2026']['grid'])} and {pct(OLD['90']['printed_in_april_2026']['grid'])} "
                             "that were printed")
    out["thirty_reproduced"] = f"the published code gives {pct(OLD['30']['published_code_run_again']['grid'])} for the 30-day window"
    return out


@pytest.mark.parametrize("name", sorted(rows()))
def test_each_row_is_on_the_page_as_rebuilt_from_the_saved_run(name):
    assert rows()[name] in README, rows()[name]


def test_what_the_prose_takes_for_granted():
    s = SUMMARY["settings"]
    # "10 grids, +/-5% around the price at the start, geometric spacing, 0.1% fee, stop at a 10% drawdown"
    assert (s["num_grids"], s["range_pct"], s["geometric"], s["fee_rate"], s["stop_at_drawdown_pct"]) == (10, 5.0, True, 0.001, 10.0)
    assert s["flat_means_within_pct"] == 5.0 and SUMMARY["symbol"] == "BTC/USDT"
    for days in LENGTHS:
        parts = BY_LENGTH[days]
        assert sum(parts[k]["windows"] for k in ("up", "flat", "down")) == parts["all"]["windows"]
    # the old table: what was printed, and the moment the windows are taken to have ended
    assert SUMMARY["readme_windows_end"] == evaluate.README_WINDOWS_END == "2026-04-15T04:30"
    assert "the morning of 15 April 2026 (UTC)" in README
    for days, printed in (("30", (4.6, 0.8)), ("60", (16.1, 7.6)), ("90", (-4.3, -22.8))):
        assert evaluate.README_FIGURES[int(days)] == printed
        assert (OLD[days]["printed_in_april_2026"]["grid"], OLD[days]["printed_in_april_2026"]["hold"]) == printed
    # "as printed" for the 30-day window: within a tenth of a point; the other two are further off than that
    assert abs(OLD["30"]["published_code_run_again"]["grid"] - 4.6) < 0.15
    assert abs(OLD["60"]["published_code_run_again"]["grid"] - 16.1) > 1 and abs(OLD["90"]["published_code_run_again"]["grid"] + 4.3) > 0.5
    # the 90-day window: the whole-window range did not contain the starting price; the other two did
    assert OLD["90"]["range_from_the_whole_window"]["start_price_inside"] is False
    assert OLD["90"]["range_from_the_whole_window"]["upper"] < OLD["90"]["start_price"]
    assert OLD["30"]["range_from_the_whole_window"]["start_price_inside"] and OLD["60"]["range_from_the_whole_window"]["start_price_inside"]
    # "'~57% APR' is about twelve times a 30-day result of +4.7%"
    assert round(OLD["30"]["published_code_run_again"]["grid"] * 12) == 57


def test_the_page_does_not_point_at_things_that_are_not_there():
    assert "SESSION.md" not in BEFORE_THE_CORRECTIONS
    for name in ("grid_engine.py", "evaluate.py", "backtest.py", "grid_bot.py", "grid_bot_dashboard.html", "requirements.txt",
                 "legacy/backtest_published.py"):
        assert name in README and (ROOT / name).exists(), name
    assert "results/grid_vs_hold.png" in README and (ROOT / "results" / "grid_vs_hold.png").read_bytes()[:4] == b"\x89PNG"
    for gone in ("57% APR", "consistently outperforms", "export OKX_API_KEY", "for live trading only", "paper trading by default",
                 "kinder", "says little"):
        assert gone not in BEFORE_THE_CORRECTIONS, gone


def test_the_commands_and_requirements_shown_are_the_real_ones():
    backtester = (ROOT / "backtest.py").read_text(encoding="utf-8")
    for option in ("--days", "--end", "--grids", "--range-pct", "--geometric", "--max-drawdown", "--sweep", "--symbol"):
        assert option in README and f'"{option}"' in backtester
    study = (ROOT / "evaluate.py").read_text(encoding="utf-8")
    for option in ("--start", "--end", "--out"):
        assert f'"{option}"' in study
    assert "python evaluate.py" in README and "pip install -r requirements.txt" in README
    pinned = (ROOT / "requirements.txt").read_text(encoding="utf-8").split()
    assert sorted(line.split("==")[0] for line in pinned) == ["ccxt", "matplotlib", "numpy"] and all("==" in line for line in pinned)
    assert "Python 3.11+" in README  # the pinned numpy does not install on anything older
