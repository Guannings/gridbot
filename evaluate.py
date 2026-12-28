"""
How the grid has done over every window, not just the latest one
================================================================
Runs the bot's suggested grid (10 cells, +/-5% around the price at the start, geometric
spacing, 0.1% fee, stop at a 10% drawdown) over every 30-, 60- and 90-day window that
starts at midnight UTC and fits between two dates, and writes what came out to results/.

    python evaluate.py                                   # 2023-01-01 to 2026-12-27
    python evaluate.py --start 2025-01-01 --end 2025-12-31 --out results_2025

Each window is run three times: with the stop selling at the price where its limit is
reached, with no stop at all, and with the stop selling at the low of the 5-minute candle
in which the limit is passed (the worst it could do).

Prices are OKX 5-minute candles, downloaded once (no account needed, about three minutes)
and kept in data_cache/, which is not part of the repository. The runs take about a minute
and a half on eight processor cores.

Neighbouring windows share most of their days, so the windows are not independent
observations; the tables describe what the windows looked like, nothing more.
"""
import argparse
import csv
import hashlib
import importlib.util
import json
import os
import statistics
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone

import numpy as np

from backtest import BacktestConfig, auto_range, simulate

LENGTHS = (30, 60, 90)
DEFAULTS = dict(num_grids=10, geometric=True, range_pct=5.0, fee_rate=0.001, total_investment=10000.0)
STOP_PCT = 10.0  # the bot's default drawdown stop
CANDLES_PER_DAY = 288
FLAT = 5.0  # a window counts as "up" or "down" when buying and holding moved more than this many percent
COLUMNS = ["start", "days", "start_price", "end_price", "hold", "grid", "grid_without_stop", "grid_stop_at_candle_low",
           "cycles", "in_range_pct", "max_drawdown_pct", "stopped", "stopped_after_days", "lower", "upper"]

# The table the README carried until December 2026: grid and buy-and-hold, as printed then.
README_FIGURES = {30: (4.6, 0.8), 60: (16.1, 7.6), 90: (-4.3, -22.8)}
# When those runs were made is not recorded. Their buy-and-hold figures are matched most closely by
# windows ending on the morning of 15 April 2026 (UTC); this moment is used to run them again.
README_WINDOWS_END = "2026-04-15T04:30"
PUBLISHED_BACKTESTER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "legacy", "backtest_published.py")


def day(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def download(symbol: str, start: datetime, end: datetime, log=print) -> np.ndarray:
    """OKX 5-minute candles from `start` up to, not including, `end`: rows of [ms, open, high, low, close, volume]."""
    import ccxt

    exchange = ccxt.okx({"enableRateLimit": True})
    since, stop = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    rows, calls = [], 0
    while since < stop:
        for attempt in range(5):
            try:
                batch = exchange.fetch_ohlcv(symbol, "5m", since=since, limit=300)
                break
            except Exception as error:  # the exchange or the network hiccuped; wait and ask again
                log(f"  retrying after {type(error).__name__}")
                time.sleep(2 + 3 * attempt)
        else:
            raise RuntimeError("OKX did not answer five times in a row")
        if not batch:
            break
        rows.extend(batch)
        since = batch[-1][0] + 1
        calls += 1
        if calls % 250 == 0:
            log(f"  {len(rows):,} candles so far")
    if not rows:
        raise RuntimeError(f"no candles came back for {symbol}")
    candles = np.array(rows, dtype=float)
    candles = candles[np.unique(candles[:, 0], return_index=True)[1]]
    return candles[candles[:, 0] < stop]


def check_candles(candles: np.ndarray, start: datetime = None, end: datetime = None):
    """Stop unless the candles are an unbroken run of 5-minute steps that covers what was asked for.

    A hole would be traded across as if it were one step, and a run that ends early would be
    written up as if it reached the last day.
    """
    steps = np.diff(candles[:, 0])
    if len(candles) < 2 or (steps != 300_000).any():
        raise ValueError(f"the candles are not an unbroken run of 5-minute steps ({int((steps != 300_000).sum())} breaks)")
    if not np.isfinite(candles[:, 1:5]).all() or (candles[:, 1:5] <= 0).any():
        raise ValueError("a candle holds a price that cannot be one")
    if start is not None and candles[0, 0] != start.timestamp() * 1000:
        raise ValueError(f"the candles start at {datetime.fromtimestamp(candles[0, 0] / 1000, tz=timezone.utc):%Y-%m-%d %H:%M}, "
                         f"not at {start:%Y-%m-%d %H:%M}")
    if end is not None and candles[-1, 0] != end.timestamp() * 1000 - 300_000:
        raise ValueError(f"the candles end at {datetime.fromtimestamp(candles[-1, 0] / 1000, tz=timezone.utc):%Y-%m-%d %H:%M}, "
                         f"before {end:%Y-%m-%d %H:%M}")


def cache_path(symbol: str, start: datetime, end: datetime, cache_dir: str) -> str:
    return os.path.join(cache_dir, f"{symbol.replace('/', '-')}_5m_{start:%Y-%m-%d}_{end:%Y-%m-%d}.npy")


def load_candles(symbol: str, start: datetime, end: datetime, cache_dir: str, log=print) -> tuple:
    """The candles from `start` up to `end`, and the file they are kept in. Downloads only when that file is missing.

    A download that does not cover the whole stretch is refused and not kept.
    """
    os.makedirs(cache_dir, exist_ok=True)
    path = cache_path(symbol, start, end, cache_dir)
    if not os.path.exists(path):
        log(f"  Downloading {symbol} 5-minute candles, {start:%Y-%m-%d} to {end:%Y-%m-%d}...")
        candles = download(symbol, start, end, log)
        check_candles(candles, start, end)
        np.save(path, candles)
    candles = np.load(path)
    check_candles(candles, start, end)
    return candles, path


def run_window(window: list, days: int, lower: float = None, upper: float = None) -> dict:
    """One window with the default grid: with the stop, without it, and with the stop at its worst."""
    start_price = window[0][1]
    if lower is None:
        lower, upper = auto_range(start_price, DEFAULTS["range_pct"])
    with_stop = simulate(BacktestConfig(days=days, lower_price=lower, upper_price=upper, max_drawdown_pct=STOP_PCT, **DEFAULTS), window)
    without = simulate(BacktestConfig(days=days, lower_price=lower, upper_price=upper, max_drawdown_pct=0.0, **DEFAULTS), window)
    at_low = simulate(BacktestConfig(days=days, lower_price=lower, upper_price=upper, max_drawdown_pct=STOP_PCT, **DEFAULTS), window,
                      stops_act_on_the_way=False)
    stopped_at = with_stop["stopped_at"]
    return {
        "start": datetime.fromtimestamp(window[0][0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
        "days": days,
        "start_price": start_price, "end_price": with_stop["end_price"],
        "hold": with_stop["buy_hold_return_pct"],
        "grid": with_stop["total_return_pct"],
        "grid_without_stop": without["total_return_pct"],
        "grid_stop_at_candle_low": at_low["total_return_pct"],
        "cycles": with_stop["num_cycles"],
        "in_range_pct": with_stop["in_range_pct"],
        "max_drawdown_pct": with_stop["max_drawdown_pct"],
        "stopped": bool(with_stop["stopped_reason"]),
        "stopped_after_days": (stopped_at - window[0][0]) / 86_400_000 if stopped_at else None,
        "lower": lower, "upper": upper,
    }


_CANDLES = None  # each worker process keeps its own copy of the candles


def _load_in_worker(path: str):
    global _CANDLES
    _CANDLES = np.load(path)


def _run_task(task):
    begin, days = task
    return run_window(_CANDLES[begin:begin + days * CANDLES_PER_DAY].tolist(), days)


def window_starts(candles: np.ndarray) -> list:
    """(first row, length in days) of every window that starts at midnight UTC and fits inside the candles."""
    first = datetime.fromtimestamp(candles[0, 0] / 1000, tz=timezone.utc)
    midnight = first.replace(hour=0, minute=0, second=0, microsecond=0)
    if midnight < first:
        midnight += timedelta(days=1)
    offset = int((midnight - first).total_seconds() // 300)
    return [(begin, days) for days in LENGTHS
            for begin in range(offset, len(candles) - days * CANDLES_PER_DAY + 1, CANDLES_PER_DAY)]


def all_windows(candles: np.ndarray, jobs: int = 1, log=print, path: str = None) -> list:
    """Run every window. With more than one process the candles are read from `path` by each of them."""
    global _CANDLES
    tasks = window_starts(candles)
    log(f"  {len(tasks):,} windows to run...")
    if jobs > 1 and path:
        with ProcessPoolExecutor(max_workers=jobs, initializer=_load_in_worker, initargs=(path,)) as pool:
            return list(pool.map(_run_task, tasks, chunksize=16))
    _CANDLES = candles
    return [_run_task(task) for task in tasks]


def share(count: int, total: int) -> float:
    return count / total * 100 if total else 0.0


def describe(rows: list) -> dict:
    """What a set of windows looked like."""
    if not rows:
        return {"windows": 0}
    n = len(rows)
    grid, hold = [r["grid"] for r in rows], [r["hold"] for r in rows]
    without, at_low = [r["grid_without_stop"] for r in rows], [r["grid_stop_at_candle_low"] for r in rows]
    stopped = [r for r in rows if r["stopped"]]
    return {
        "windows": n,
        "grid_median": statistics.median(grid), "grid_mean": statistics.fmean(grid),
        "hold_median": statistics.median(hold), "hold_mean": statistics.fmean(hold),
        "grid_lowest": min(grid), "grid_highest": max(grid),
        "hold_lowest": min(hold), "hold_highest": max(hold),
        "grid_ahead_of_hold": sum(r["grid"] > r["hold"] for r in rows),
        "grid_ahead_of_hold_pct": share(sum(r["grid"] > r["hold"] for r in rows), n),
        "grid_lost_money": sum(x < 0 for x in grid), "grid_lost_money_pct": share(sum(x < 0 for x in grid), n),
        "hold_lost_money": sum(x < 0 for x in hold), "hold_lost_money_pct": share(sum(x < 0 for x in hold), n),
        "stopped": len(stopped), "stopped_pct": share(len(stopped), n),
        "stop_left_the_grid_better_off_pct": share(sum(r["grid"] > r["grid_without_stop"] for r in stopped), len(stopped)),
        "without_stop": {
            "grid_median": statistics.median(without), "grid_mean": statistics.fmean(without),
            "grid_lowest": min(without), "grid_highest": max(without),
            "grid_ahead_of_hold_pct": share(sum(r["grid_without_stop"] > r["hold"] for r in rows), n),
            "grid_lost_money_pct": share(sum(x < 0 for x in without), n),
        },
        "stop_at_candle_low": {
            "grid_median": statistics.median(at_low), "grid_mean": statistics.fmean(at_low),
            "grid_lowest": min(at_low),
            "grid_ahead_of_hold_pct": share(sum(r["grid_stop_at_candle_low"] > r["hold"] for r in rows), n),
        },
        "in_range_median_pct": statistics.median(r["in_range_pct"] for r in rows),
        "cycles_median": statistics.median(r["cycles"] for r in rows),
    }


def direction(row: dict) -> str:
    return "up" if row["hold"] > FLAT else "down" if row["hold"] < -FLAT else "flat"


def summarise(rows: list) -> dict:
    by_length = {}
    for days in LENGTHS:
        of_length = [r for r in rows if r["days"] == days]
        by_length[str(days)] = {
            "all": describe(of_length),
            **{name: describe([r for r in of_length if direction(r) == name]) for name in ("up", "flat", "down")},
        }
    return by_length


def published_backtester():
    """The backtester as it was published (kept in legacy/), so that the old table can be run again."""
    spec = importlib.util.spec_from_file_location("backtest_published", PUBLISHED_BACKTESTER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def readme_windows(candles: np.ndarray) -> dict:
    """The three windows of the README's old table: the published code, and the new engine with the range set both ways.

    The published backtester centred the range on the midpoint between the lowest and the highest
    close of the whole window, prices that were not known when the window began.
    """
    end = datetime.fromisoformat(README_WINDOWS_END).replace(tzinfo=timezone.utc)
    last = int(np.searchsorted(candles[:, 0], end.timestamp() * 1000))
    if last >= len(candles) or last < max(LENGTHS) * CANDLES_PER_DAY or candles[last, 0] != end.timestamp() * 1000:
        return {}
    published = published_backtester()
    out = {}
    for days in LENGTHS:
        window = candles[last - days * CANDLES_PER_DAY:last + 1].tolist()
        closes = [c[4] for c in window]
        middle = (min(closes) + max(closes)) / 2
        whole_lower, whole_upper = auto_range(middle, DEFAULTS["range_pct"])
        old = published._simulate(published.BacktestConfig(
            days=days, num_grids=DEFAULTS["num_grids"], geometric=True, range_pct=DEFAULTS["range_pct"],
            total_investment=DEFAULTS["total_investment"], fee_rate=DEFAULTS["fee_rate"],
            lower_price=whole_lower, upper_price=whole_upper), window)
        from_whole_window = run_window(window, days, whole_lower, whole_upper)
        from_start = run_window(window, days)
        out[str(days)] = {
            "printed_in_april_2026": {"grid": README_FIGURES[days][0], "hold": README_FIGURES[days][1]},
            "published_code_run_again": {"grid": old["total_return_pct"], "hold": old["buy_hold_return_pct"]},
            "start_price": from_start["start_price"], "hold": from_start["hold"],
            "range_from_the_whole_window": {
                "lower": whole_lower, "upper": whole_upper,
                "start_price_inside": whole_lower <= from_start["start_price"] <= whole_upper,
                "grid": from_whole_window["grid"], "grid_without_stop": from_whole_window["grid_without_stop"],
                "stopped": from_whole_window["stopped"]},
            "range_around_the_starting_price": {
                "lower": from_start["lower"], "upper": from_start["upper"],
                "grid": from_start["grid"], "grid_without_stop": from_start["grid_without_stop"],
                "stopped": from_start["stopped"]},
        }
    return out


def figure(rows: list, path: str):
    """Each 30-day window as a dot: what holding did across, what the grid did up."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    month = [r for r in rows if r["days"] == 30]
    fig, ax = plt.subplots(figsize=(8, 6))
    stopped = [r for r in month if r["stopped"]]
    running = [r for r in month if not r["stopped"]]
    ax.scatter([r["hold"] for r in running], [r["grid"] for r in running], s=9, color="#1f77b4", alpha=0.6,
               label=f"grid ran to the end ({len(running):,})")
    ax.scatter([r["hold"] for r in stopped], [r["grid"] for r in stopped], s=9, color="#d62728", alpha=0.7,
               label=f"stopped at a 10% drawdown ({len(stopped):,})")
    low = min(r["hold"] for r in month)
    high = max(r["hold"] for r in month)
    ax.plot([low, high], [low, high], color="grey", linewidth=1, linestyle="--", label="grid = buy and hold")
    ax.axhline(0, color="black", linewidth=0.6)
    ax.axvline(0, color="black", linewidth=0.6)
    ax.set_xlabel("Buy and hold over the window (%)")
    ax.set_ylabel("Grid over the same window (%)")
    ax.set_title(f"Every 30-day window starting {month[0]['start']} to {month[-1]['start']}: grid against buy and hold")
    ax.legend(loc="upper left", fontsize=9)
    ax.grid(alpha=0.2)
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)
    return fig


def file_md5(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


def write(rows: list, extras: dict, out: str):
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "windows.csv"), "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if row[k] is None else round(row[k], 6) if isinstance(row[k], float) else row[k])
                             for k in COLUMNS})
    with open(os.path.join(out, "summary.json"), "w") as f:
        json.dump({**extras, "by_length": summarise(rows)}, f, indent=2)
        f.write("\n")
    figure(rows, os.path.join(out, "grid_vs_hold.png"))


def main(argv=None):
    parser = argparse.ArgumentParser(description="The default grid over every 30-, 60- and 90-day window.")
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--start", type=day, default=day("2023-01-01"), help="first day, YYYY-MM-DD (UTC)")
    parser.add_argument("--end", type=day, default=day("2026-12-27"), help="last day, YYYY-MM-DD (UTC)")
    parser.add_argument("--out", default="results")
    parser.add_argument("--cache", default="data_cache")
    parser.add_argument("--jobs", type=int, default=max(1, min(8, (os.cpu_count() or 2) - 1)))
    args = parser.parse_args(argv)

    candles, path = load_candles(args.symbol, args.start, args.end + timedelta(days=1), args.cache)
    print(f"  {len(candles):,} candles, {args.start:%Y-%m-%d} to {args.end:%Y-%m-%d}")
    rows = all_windows(candles, args.jobs, path=path)
    total_days = (args.end - args.start).days + 1
    extras = {
        "symbol": args.symbol, "first_day": f"{args.start:%Y-%m-%d}", "last_day": f"{args.end:%Y-%m-%d}",
        "days": total_days, "candles": len(candles), "candles_md5": file_md5(path),
        "stretches_end_to_end": {str(days): total_days // days for days in LENGTHS},
        "last_window_starts": {str(days): max((r["start"] for r in rows if r["days"] == days), default=None) for days in LENGTHS},
        "settings": {**DEFAULTS, "stop_at_drawdown_pct": STOP_PCT, "flat_means_within_pct": FLAT},
        "readme_windows_end": README_WINDOWS_END,
        "readme_windows": readme_windows(candles),
    }
    write(rows, extras, args.out)
    print(f"  Wrote {args.out}/windows.csv, summary.json and grid_vs_hold.png")
    for days, parts in summarise(rows).items():
        a = parts["all"]
        if not a["windows"]:
            print(f"  {days}d: no window of that length fits between the two dates")
            continue
        print(f"  {days}d: {a['windows']:,} windows | grid median {a['grid_median']:+.1f}% mean {a['grid_mean']:+.1f}% | "
              f"hold median {a['hold_median']:+.1f}% mean {a['hold_mean']:+.1f}% | "
              f"grid ahead in {a['grid_ahead_of_hold_pct']:.0f}% | stopped in {a['stopped_pct']:.0f}%")


if __name__ == "__main__":
    main()
