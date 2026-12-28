"""
Grid Bot Backtester
===================
Fetches historical candles from OKX and runs the grid on them.

The grid is the same code the bot runs (grid_engine.py). Each candle gives four prices:
its open, its low and high in the order the candle's direction suggests (low first when
it closed at or above its open, high first when it closed lower), and its close. Between two of them
the price is taken to pass through everything in between: each order fills at the price
of its own line, and a stop acts at the price where its limit is reached. The bot looks
at the price every few seconds, so that is close to what it would see; in a fall faster
than that it would sell lower.

When no range is given, the grid is centred on the price at the START of the window, the
only price known at that moment.

Usage:
    python backtest.py                    # defaults: BTC/USDT, the last 30 days
    python backtest.py --days 90          # 90-day backtest
    python backtest.py --end 2026-04-15   # a window that ends on a given day (UTC), so it can be repeated
    python backtest.py --grids 100        # 100 grid cells (tight spacing)
    python backtest.py --symbol ETH/USDT  # test on ETH
    python backtest.py --geometric        # use geometric (%) spacing
    python backtest.py --max-drawdown 0   # without the bot's drawdown stop
    python backtest.py --sweep            # compare many settings on the same window

Run with --help for all options.
"""

import argparse
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from grid_engine import Grid, break_even_step_pct, build_grid_levels, smallest_step_pct


@dataclass
class BacktestConfig:
    symbol: str = "BTC/USDT"
    days: int = 30
    timeframe: str = "5m"
    num_grids: int = 10
    total_investment: float = 10000.0
    fee_rate: float = 0.001
    upper_price: float = 0.0
    lower_price: float = 0.0
    geometric: bool = False
    range_pct: float = 10.0
    max_drawdown_pct: float = 10.0  # the bot's default; 0 switches the stop off
    stop_loss_price: float = 0.0
    take_profit_price: float = 0.0


def fetch_candles(symbol: str, timeframe: str, days: int, end: datetime = None) -> list[list]:
    """Candles [time, open, high, low, close, volume] for the `days` days before `end` (default: now)."""
    import ccxt  # only needed to download; the simulation itself runs without it

    exchange = ccxt.okx({"enableRateLimit": True})
    end = end or datetime.now(timezone.utc)
    stop = int(end.timestamp() * 1000)
    since = int((end - timedelta(days=days)).timestamp() * 1000)
    all_candles = []
    print(f"  Fetching {symbol} {timeframe} candles for {days} days...")
    while since < stop:
        candles = exchange.fetch_ohlcv(symbol, timeframe, since=since, limit=300)
        if not candles:
            break
        all_candles.extend(candles)
        since = candles[-1][0] + 1
        time.sleep(exchange.rateLimit / 1000)
    seen = set()
    unique = []
    for c in all_candles:
        if c[0] not in seen and c[0] < stop:
            seen.add(c[0])
            unique.append(c)
    unique.sort(key=lambda c: c[0])
    if not unique:
        raise RuntimeError(f"no candles came back for {symbol}")
    t0 = datetime.fromtimestamp(unique[0][0] / 1000, tz=timezone.utc).strftime('%Y-%m-%d')
    t1 = datetime.fromtimestamp(unique[-1][0] / 1000, tz=timezone.utc).strftime('%Y-%m-%d')
    print(f"  Got {len(unique)} candles from {t0} to {t1}")
    return unique


def price_path(candle) -> tuple:
    """The four prices of a candle in the order they are taken to have happened.

    Only open, high, low and close are known, not the path between them. A candle that
    closed at or above its open is taken to have dipped first and risen after; one that
    closed lower, to have risen first.
    """
    _, o, h, l, c = candle[:5]
    return (o, l, h, c) if c >= o else (o, h, l, c)


def walk(grid: Grid, last: float, price: float) -> list:
    """Move the price from `last` to `price`, pausing wherever something happens on the way.

    On the way down that is the next line a buy rests on, the stop-loss price, and the price
    at which the drawdown reaches its limit; on the way up, the next line a sell rests on and
    the take-profit price. Returns the fills in the order they happened.
    """
    fills = []
    while not grid.stopped_reason:
        target = price
        if price < last:
            on_the_way = [grid.nearest_buy(), grid.price_at_drawdown_limit(),
                          grid.stop_loss_price if grid.stop_loss_price > 0 else None]
            on_the_way = [p for p in on_the_way if p is not None and price < p < last]
            if on_the_way:
                target = max(on_the_way)
        elif price > last:
            on_the_way = [grid.nearest_sell(), grid.take_profit_price if grid.take_profit_price > 0 else None]
            on_the_way = [p for p in on_the_way if p is not None and last < p < price]
            if on_the_way:
                target = min(on_the_way)
        fills += grid.on_price(target)
        if target == price:
            break
        last = target
    return fills


def auto_range(start_price: float, range_pct: float) -> tuple:
    """A range of +/- range_pct around the price at the start of the window."""
    spread = range_pct / 100
    return round(start_price * (1 - spread), 2), round(start_price * (1 + spread), 2)


def simulate(config: BacktestConfig, candles, stops_act_on_the_way: bool = True) -> dict:
    """Run the grid over the candles. The range in `config` has to be set (see auto_range).

    With stops_act_on_the_way=False a stop is noticed only at the four prices of a candle, after
    every order on the way there has filled: it then sells at the candle's low (or high), the
    worst it could do. The default is the other end: it sells at the price where its limit is reached.
    """
    start_price = candles[0][1]  # the open of the first candle: nothing of the window has been seen yet
    grid = Grid(config.lower_price, config.upper_price, config.num_grids, config.geometric,
                config.total_investment, config.fee_rate, config.max_drawdown_pct,
                config.stop_loss_price, config.take_profit_price)
    started_inside = grid.levels[0] <= start_price <= grid.levels[-1]
    trades = len(grid.start(start_price, allow_outside=True))

    max_drawdown = 0.0
    stopped_at = None
    last = start_price
    for candle in candles:
        for price in price_path(candle):
            trades += len(walk(grid, last, price) if stops_act_on_the_way else grid.on_price(price))
            max_drawdown = max(max_drawdown, grid.drawdown_pct(price))
            last = price
        if grid.stopped_reason and stopped_at is None:
            stopped_at = candle[0]

    end_price = candles[-1][4]
    final_equity = grid.equity(end_price)
    closes = [c[4] for c in candles]
    in_range = sum(1 for p in closes if config.lower_price <= p <= config.upper_price)
    return {
        "start_price": start_price, "end_price": end_price,
        "price_min": min(c[3] for c in candles), "price_max": max(c[2] for c in candles),
        "final_equity": final_equity,
        "total_return_pct": (final_equity - config.total_investment) / config.total_investment * 100,
        "buy_hold_return_pct": (end_price - start_price) / start_price * 100,
        "grid_profit": grid.profit, "total_fees": grid.fees_paid,
        "num_cycles": grid.cycles, "total_trades": trades,
        "max_drawdown_pct": max_drawdown,
        "in_range_pct": in_range / len(candles) * 100,
        "usdt_balance": grid.usdt, "crypto_balance": grid.coins,
        "days_actual": (candles[-1][0] - candles[0][0]) / (1000 * 86400),
        "started_inside": started_inside,
        "stopped_reason": grid.stopped_reason, "stopped_at": stopped_at,
        "unfunded_buys": grid.unfunded_buys,
        "step_pct": smallest_step_pct(grid.levels),
    }


_simulate = simulate  # the name this function had before


def run_backtest(config: BacktestConfig, candles=None, end: datetime = None) -> dict:
    if candles is None:
        candles = fetch_candles(config.symbol, config.timeframe, config.days, end)
    if config.upper_price == 0 or config.lower_price == 0:
        start_price = candles[0][1]
        config.lower_price, config.upper_price = auto_range(start_price, config.range_pct)
        print(f"  Auto range: ${config.lower_price:,.2f} - ${config.upper_price:,.2f} "
              f"(+/-{config.range_pct}% around the starting price ${start_price:,.2f})")
    r = simulate(config, candles)
    r["config"] = config
    r["grid_prices"] = build_grid_levels(config.lower_price, config.upper_price, config.num_grids, config.geometric)
    return r


def print_results(r):
    c = r["config"]
    spacing = "geometric" if c.geometric else "linear"
    print(f"\n{'='*60}")
    print(f"  BACKTEST RESULTS")
    print(f"{'='*60}")
    print(f"  Symbol:           {c.symbol}")
    print(f"  Period:           {c.days} days ({r['days_actual']:.1f} actual)")
    print(f"  Timeframe:        {c.timeframe}")
    print(f"  Grid range:       ${c.lower_price:,.2f} - ${c.upper_price:,.2f}")
    print(f"  Grid spacing:     {spacing}, {c.num_grids} levels")
    print(f"  Investment:       ${c.total_investment:,.2f}")
    print(f"{'─'*60}")
    print(f"  Start price:      ${r['start_price']:,.2f}")
    print(f"  End price:        ${r['end_price']:,.2f}")
    print(f"  Price range:      ${r['price_min']:,.2f} - ${r['price_max']:,.2f}")
    print(f"  Time in range:    {r['in_range_pct']:.1f}%")
    print(f"{'─'*60}")
    print(f"  Final equity:     ${r['final_equity']:,.2f}")
    print(f"  Total return:     {r['total_return_pct']:+.2f}%")
    print(f"  Buy & hold:       {r['buy_hold_return_pct']:+.2f}%")
    print(f"  Grid vs B&H:      {r['total_return_pct'] - r['buy_hold_return_pct']:+.2f}%")
    print(f"{'─'*60}")
    print(f"  Grid profit:      ${r['grid_profit']:,.2f}")
    print(f"  Fees paid:        ${r['total_fees']:,.2f}")
    print(f"  Completed cycles: {r['num_cycles']}")
    print(f"  Total trades:     {r['total_trades']}")
    print(f"  Max drawdown:     {r['max_drawdown_pct']:.2f}%")
    print(f"{'='*60}")

    if not r["started_inside"]:
        print(f"\n  NOTE: at the start of this window the price (${r['start_price']:,.2f}) was outside the range.")
        print(f"        The bot does not start there. This shows what the grid would have done anyway.")
    if r["stopped_reason"]:
        when = datetime.fromtimestamp(r["stopped_at"] / 1000, tz=timezone.utc).strftime('%Y-%m-%d %H:%M')
        print(f"\n  STOPPED on {when} UTC and stayed in USDT from then on:")
        print(f"        {r['stopped_reason']}")
    if r["step_pct"] <= break_even_step_pct(c.fee_rate):
        print(f"\n  NOTE: the narrowest gap between two lines is {r['step_pct']:.3f}%; buying and selling costs "
              f"{break_even_step_pct(c.fee_rate):.3f}%. A cycle across a gap that narrow loses money.")
    if r["unfunded_buys"]:
        print(f"\n  NOTE: {r['unfunded_buys']} buy(s) came due with no USDT left to pay for them.")

    gp = r["grid_prices"]
    if len(gp) <= 25:
        print(f"\n  Grid levels ({spacing}):")
        for i, p in enumerate(gp):
            if i > 0:
                diff = p - gp[i - 1]
                pct = diff / gp[i - 1] * 100
                print(f"    {i:3d}  ${p:>10,.2f}  (+${diff:,.2f} / +{pct:.2f}%)")
            else:
                print(f"    {i:3d}  ${p:>10,.2f}")
    else:
        step_pct = (gp[1] - gp[0]) / gp[0] * 100
        print(f"\n  {len(gp)} grid levels from ${gp[0]:,.2f} to ${gp[-1]:,.2f} (~{step_pct:.3f}%/level)")

    avg = r["grid_profit"] / r["num_cycles"] if r["num_cycles"] > 0 else 0
    print(f"\n  Avg profit per cycle: ${avg:,.2f}")
    print()


def sweep(base_config: BacktestConfig, candles) -> list:
    """Every combination of the settings below on the same candles, best return first."""
    grid_options = [10, 20, 30, 50, 75, 100, 150, 200]
    range_options = [3, 5, 8, 10, 15, 20]
    start_price = candles[0][1]
    results = []
    for rng in range_options:
        lower, upper = auto_range(start_price, rng)
        for ng in grid_options:
            for geo in (False, True):
                cfg = BacktestConfig(
                    symbol=base_config.symbol, days=base_config.days,
                    timeframe=base_config.timeframe, num_grids=ng,
                    total_investment=base_config.total_investment,
                    fee_rate=base_config.fee_rate, upper_price=upper,
                    lower_price=lower, geometric=geo, range_pct=rng,
                    max_drawdown_pct=base_config.max_drawdown_pct,
                    stop_loss_price=base_config.stop_loss_price,
                    take_profit_price=base_config.take_profit_price,
                )
                try:
                    r = simulate(cfg, candles)
                except ValueError:
                    continue  # lines closer together than a cent
                r["_cfg"] = cfg
                results.append(r)
    results.sort(key=lambda r: -r["total_return_pct"])
    return results


def run_sweep(base_config: BacktestConfig, candles=None, end: datetime = None):
    if candles is None:
        candles = fetch_candles(base_config.symbol, base_config.timeframe, base_config.days, end)
    closes = [c[4] for c in candles]
    results = sweep(base_config, candles)
    costly = break_even_step_pct(base_config.fee_rate)

    print(f"\n{'='*70}")
    print(f"  PARAMETER SWEEP - {base_config.symbol} ({base_config.days}d)")
    print(f"  Price range: ${min(closes):,.2f} - ${max(closes):,.2f}")
    print(f"  Every grid is centred on the starting price ${candles[0][1]:,.2f}")
    print(f"{'='*70}")
    print(f"  {'Grids':>6} {'Range%':>7} {'Spc':>4} {'Return%':>9} {'vs B&H':>8} {'Cycles':>7} {'Fees':>8} {'MaxDD%':>7}")
    print(f"  {'─'*60}")
    for r in results:
        rc = r["_cfg"]
        spc = "geo" if rc.geometric else "lin"
        vs = r["total_return_pct"] - r["buy_hold_return_pct"]
        mark = " *" if r["step_pct"] <= costly else ""
        print(f"  {rc.num_grids:>6} {rc.range_pct:>6}% {spc:>4} {r['total_return_pct']:>+8.2f}% "
              f"{vs:>+7.2f}% {r['num_cycles']:>7} ${r['total_fees']:>7.0f} {r['max_drawdown_pct']:>6.1f}%{mark}")
    print(f"\n  * lines closer together than the {costly:.3f}% that buying and selling costs")
    if results:
        best = results[0]
        bc = best["_cfg"]
        spc = "geometric" if bc.geometric else "linear"
        print(f"\n  HIGHEST RETURN ON THESE DAYS: {bc.num_grids} grids, +/-{bc.range_pct}% range, {spc}")
        print(f"        Return: {best['total_return_pct']:+.2f}% | Cycles: {best['num_cycles']} | MaxDD: {best['max_drawdown_pct']:.1f}%")
        print(f"        It was picked by looking at these same days.")
    print()
    return results


def parse_day(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Grid Bot Backtester")
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--end", type=parse_day, default=None,
                        help="last day of the window, YYYY-MM-DD in UTC (default: now)")
    parser.add_argument("--timeframe", default="5m")
    parser.add_argument("--grids", type=int, default=10)
    parser.add_argument("--investment", type=float, default=10000)
    parser.add_argument("--fee", type=float, default=0.001)
    parser.add_argument("--upper", type=float, default=0)
    parser.add_argument("--lower", type=float, default=0)
    parser.add_argument("--range-pct", type=float, default=10)
    parser.add_argument("--geometric", action="store_true")
    parser.add_argument("--max-drawdown", type=float, default=10.0,
                        help="the bot's drawdown stop in percent (default 10, as in the bot; 0 = off)")
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args(argv)

    config = BacktestConfig(
        symbol=args.symbol, days=args.days, timeframe=args.timeframe,
        num_grids=args.grids, total_investment=args.investment,
        fee_rate=args.fee, upper_price=args.upper, lower_price=args.lower,
        geometric=args.geometric, range_pct=args.range_pct,
        max_drawdown_pct=args.max_drawdown,
    )
    end = args.end + timedelta(days=1) if args.end else None  # through the end of that day

    if args.sweep:
        run_sweep(config, end=end)
    else:
        results = run_backtest(config, end=end)
        print_results(results)


if __name__ == "__main__":
    main()
