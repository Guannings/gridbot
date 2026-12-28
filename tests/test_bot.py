"""
The bot on a made-up exchange that hands out one price per call: what it books, what it
writes for the dashboard, how a stop ends it, and that live trading stays switched off.
"""
import contextlib
import io
import json

import pytest

import grid_bot
from grid_bot import GridBot, GridConfig


class MadeUpExchange:
    """Gives the prices in turn, then stops the bot the way Ctrl+C would."""

    def __init__(self, prices):
        self.prices = list(prices)
        self.asked = []

    def fetch_ticker(self, symbol):
        self.asked.append(symbol)
        if not self.prices:
            raise KeyboardInterrupt
        price = self.prices.pop(0)
        if isinstance(price, Exception):
            raise price
        return {"last": price}


def config(tmp_path, **settings):
    base = dict(symbol="BTC/USDT", lower_price=100, upper_price=110, num_grids=5, geometric=False,
                total_investment=1000, fee_rate=0.0, poll_interval=5, max_drawdown_pct=0.0,
                state_file=str(tmp_path / "state.json"))
    return GridConfig(**{**base, **settings})


def run_bot(tmp_path, prices, monkeypatch, **settings):
    slept = []
    monkeypatch.setattr(grid_bot.time, "sleep", slept.append)
    monkeypatch.setattr(grid_bot.signal, "signal", lambda *a: None)  # leave the test runner's Ctrl+C alone
    bot = GridBot(config(tmp_path, **settings), exchange=MadeUpExchange(prices))
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        bot.run()
    return bot, printed.getvalue(), slept


def test_a_short_run_books_what_the_grid_did(tmp_path, monkeypatch):
    bot, printed, slept = run_bot(tmp_path, [105, 108.3, 103.9, 106], monkeypatch)
    assert slept == [5, 5, 5, 5]  # one wait before each look at the price, the last one ended by Ctrl+C
    assert bot.exchange.asked == ["BTC/USDT"] * 5
    assert bot.num_completed_cycles == 2
    assert bot.total_profit == pytest.approx(200 * 108 / 105 - 200 + 200 * 106 / 104 - 200)
    assert bot.usdt_balance == pytest.approx(600 + 200 * 108 / 105 - 400 + 200 * 106 / 104)
    assert bot.crypto_balance == pytest.approx(200 / 105 + 200 / 106)
    assert [(t.side, t.price, t.actual_price, t.grid_level) for t in bot.trades] == [
        ("buy", 105, 105, 3), ("buy", 105, 105, 4),       # the opening inventory, bought at 105 for the cells from 106 and 108 up
        ("sell", 108, 108, 4),                             # sold at its level, not at the 108.3 the bot saw
        ("buy", 106, 106, 3), ("buy", 104, 104, 2),       # met in that order on the way down
        ("sell", 106, 106, 3),
    ]
    assert "GRID BOT INITIALIZATION (PAPER TRADING)" in printed and "Bot stopped by user." in printed
    assert "SELL @ grid $108.00" in printed and "BUY  @ grid $104.00" in printed
    assert "SELL Grid  4 | $    108.00 | SELL order (bought 1.904762 @ $105.00)" in printed
    assert "BUY  Grid  2 | $    104.00 | BUY order placed" in printed
    assert "---- Grid  3 | $    106.00 | no order" in printed
    assert "Mode: PAPER" in printed and "LIVE" not in printed


def test_the_state_file_keeps_the_shape_the_dashboard_reads(tmp_path, monkeypatch):
    bot, _, _ = run_bot(tmp_path, [105, 108.3], monkeypatch)
    state = json.loads((tmp_path / "state.json").read_text())
    for key in ("config", "grid_levels", "trades", "usdt_balance", "crypto_balance", "total_fees_paid", "total_profit",
                "num_completed_cycles", "start_time", "last_price", "last_update", "total_value", "mode"):
        assert key in state, key
    assert state["mode"] == "paper" and state["last_price"] == 108.3 and state["num_completed_cycles"] == 1
    assert state["total_value"] == pytest.approx(bot.usdt_balance + bot.crypto_balance * 108.3)
    assert [level["price"] for level in state["grid_levels"]] == [100, 102, 104, 106, 108, 110]
    assert [level["has_buy_order"] for level in state["grid_levels"]] == [True, True, True, True, False, False]
    assert [level["has_sell_order"] for level in state["grid_levels"]] == [False, False, False, False, False, True]
    assert set(state["trades"][0]) == {"timestamp", "side", "price", "actual_price", "amount", "cost", "fee", "grid_level"}
    assert not {"api_key", "api_secret", "passphrase"} & set(state["config"])


def test_a_stop_sells_everything_and_ends_the_run(tmp_path, monkeypatch):
    bot, printed, _ = run_bot(tmp_path, [105, 103, 100.5, 109], monkeypatch, stop_loss_price=101)
    assert bot.stopped_reason.startswith("STOP-LOSS triggered at $100.50") and bot.crypto_balance == pytest.approx(0)
    assert bot.exchange.prices == [109]  # the bot did not ask for another price after the stop
    assert "[SAFETY] Sold all." in printed and "Stop reason: STOP-LOSS" in printed
    assert json.loads((tmp_path / "state.json").read_text())["stopped_reason"].startswith("STOP-LOSS")
    assert [t.side for t in bot.trades[-4:]] == ["sell"] * 4
    assert all(t.actual_price == 100.5 and t.price == 100.5 for t in bot.trades[-4:])  # market sales, not sales at a level


@pytest.mark.parametrize("first_price, settings, message", [
    (99, {}, "is OUTSIDE your grid range"),
    (111, {}, "is OUTSIDE your grid range"),
    (100.5, {"stop_loss_price": 101}, "already at/below stop-loss"),
    (101, {"stop_loss_price": 101}, "already at/below stop-loss"),
    (109.5, {"take_profit_price": 109}, "already at/above take-profit"),
    (109, {"take_profit_price": 109}, "already at/above take-profit"),
    (ConnectionError("no route"), {}, "Failed to fetch price"),
])
def test_the_bot_does_not_start_where_it_should_not(tmp_path, monkeypatch, first_price, settings, message):
    bot, printed, _ = run_bot(tmp_path, [first_price, 105], monkeypatch, **settings)
    assert message in printed and bot.trades == [] and not (tmp_path / "state.json").exists()


def test_a_price_that_fails_to_arrive_is_asked_for_again(tmp_path, monkeypatch):
    bot, printed, _ = run_bot(tmp_path, [105, ConnectionError("timeout"), 108.3], monkeypatch)
    assert "Price fetch error: timeout. Retrying..." in printed and bot.num_completed_cycles == 1


def test_live_trading_stays_off_whatever_is_asked(tmp_path, monkeypatch):
    for name in ("OKX_API_KEY", "OKX_API_SECRET", "OKX_PASSPHRASE"):
        monkeypatch.setenv(name, "made-up-value")
    asked = []
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "YES")
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        cfg = grid_bot._setup_live_mode(config(tmp_path, live=True, api_key="x", api_secret="y", passphrase="z"))
    assert cfg.live is False and (cfg.api_key, cfg.api_secret, cfg.passphrase) == ("", "", "")
    assert asked == [] and "live trading was taken out of this version" in printed.getvalue()
    assert "made-up-value" not in printed.getvalue()
    bot = GridBot(cfg, exchange=MadeUpExchange([105]))
    assert bot.is_live is False
    source = open(grid_bot.__file__, encoding="utf-8").read()
    for name in ("create_order", "create_limit", "create_market", "cancel_order", "cancel_all", "fetch_balance",
                 '"apiKey"', '"secret"', '"password"', "os.environ.get", "os.getenv", "os.environ["):
        assert name not in source, name  # nothing in the file can send or cancel an order, or read a key


def test_the_exchange_is_opened_without_any_key(tmp_path, monkeypatch):
    for name in ("OKX_API_KEY", "OKX_API_SECRET", "OKX_PASSPHRASE"):
        monkeypatch.setenv(name, "made-up-value")
    opened = []
    monkeypatch.setattr(grid_bot.ccxt, "okx", lambda options=None: opened.append(options) or MadeUpExchange([105]))
    GridBot(config(tmp_path, live=True, api_key="x", api_secret="y", passphrase="z"))
    assert opened == [{"enableRateLimit": True}]


def test_a_saved_config_cannot_switch_live_trading_on(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OKX_API_KEY", "made-up-value")
    saved = {"symbol": "ETH/USDT", "upper_price": 3000.0, "lower_price": 2500.0, "num_grids": 8, "geometric": True,
             "total_investment": 400.0, "fee_rate": 0.001, "poll_interval": 5, "live": True, "max_drawdown_pct": 10.0,
             "stop_loss_price": 0.0, "take_profit_price": 0.0, "log_file": "grid_bot_log.json",
             "state_file": "grid_bot_state.json"}
    (tmp_path / "config.json").write_text(json.dumps(saved))
    loaded = grid_bot.load_config()
    assert loaded.symbol == "ETH/USDT" and loaded.num_grids == 8 and loaded.live is False and loaded.api_key == ""
    with contextlib.redirect_stdout(io.StringIO()):
        grid_bot.save_config(loaded)
    again = json.loads((tmp_path / "config.json").read_text())
    assert not {"api_key", "api_secret", "passphrase"} & set(again) and again["live"] is False


def test_levels_too_close_for_the_fees_are_warned_about():
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        assert grid_bot.warn_if_steps_do_not_cover_fees(100, 101, 20, False, 0.001) is True   # 0.05% apart
        assert grid_bot.warn_if_steps_do_not_cover_fees(100, 103, 20, False, 0.001) is True   # 0.15%: more than one fee, less than two
        assert grid_bot.warn_if_steps_do_not_cover_fees(100, 105, 20, False, 0.001) is False  # 0.24%
        assert grid_bot.warn_if_steps_do_not_cover_fees(65000, 75000, 10, True, 0.001) is False
    assert "a cycle across a gap that narrow loses money" in printed.getvalue()
    assert printed.getvalue().count("WARNING") == 2


def test_fees_and_every_kind_of_stop_reach_the_grid(tmp_path, monkeypatch):
    """The bot's settings are the grid's settings: a fee is charged, and each stop ends the run."""
    bot, printed, _ = run_bot(tmp_path, [105, 108.3], monkeypatch, fee_rate=0.001)
    unit = 200 / 1.001
    assert bot.total_fees_paid == pytest.approx(2 * unit * 0.001 + unit / 105 * 108 * 0.001)
    assert [t.fee for t in bot.trades] == pytest.approx([unit * 0.001, unit * 0.001, unit / 105 * 108 * 0.001])
    assert bot.usdt_balance == pytest.approx(600 + unit / 105 * 108 * 0.999)
    assert "Per Grid:       $199.80 USDT (plus its buying fee)" in printed

    bot, printed, _ = run_bot(tmp_path, [105, 103.9, 101.9, 101.0, 109], monkeypatch, max_drawdown_pct=2.0)
    assert bot.stopped_reason.startswith("MAX DRAWDOWN triggered") and bot.exchange.prices == [109]
    assert bot.crypto_balance == 0 and "Max Drawdown:   2.0%" in printed

    bot, _, _ = run_bot(tmp_path, [105, 109.5, 104], monkeypatch, take_profit_price=109)
    assert bot.stopped_reason.startswith("TAKE-PROFIT triggered at $109.50") and bot.exchange.prices == [104]


def test_the_status_box_and_the_running_state_file(tmp_path, monkeypatch):
    seen = []

    class Watching(MadeUpExchange):
        def fetch_ticker(self, symbol):
            state = tmp_path / "state.json"
            if state.exists():
                seen.append(json.loads(state.read_text())["last_price"])
            return super().fetch_ticker(symbol)

    monkeypatch.setattr(grid_bot.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(grid_bot.signal, "signal", lambda *a: None)
    bot = GridBot(config(tmp_path), exchange=Watching([105, 105.5, 108.3, 107]))
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        bot.run()
    assert seen == [105, 105.5, 108.3, 107]  # the file is rewritten after every look at the price
    total = bot.usdt_balance + bot.crypto_balance * 107
    assert f"|  Total:    ${total:>12,.2f}              |" in printed.getvalue()
    assert f"|  P&L:      ${total - 1000:>+12,.2f}              |" in printed.getvalue()
    assert f"|  Buys:      {4:>12d}              |" in printed.getvalue()
    assert f"|  Sells:     {1:>12d}              |" in printed.getvalue()


def test_the_state_file_keeps_the_last_hundred_trades(tmp_path, monkeypatch):
    prices = [105] + [103.9, 106.1] * 60  # one buy at 104 and one sale at 106 on every round
    bot, _, _ = run_bot(tmp_path, prices, monkeypatch)
    assert len(bot.trades) == 2 + 120
    kept = json.loads((tmp_path / "state.json").read_text())["trades"]
    assert len(kept) == 100 and kept[-1]["timestamp"] == bot.trades[-1].timestamp and kept[0]["timestamp"] == bot.trades[22].timestamp


def test_the_bot_starts_with_the_price_exactly_on_the_edge_of_its_range(tmp_path, monkeypatch):
    bot, printed, _ = run_bot(tmp_path, [100], monkeypatch)
    assert "OUTSIDE" not in printed and len(bot.trades) == 5 and bot.grid.open_buys() == []
    bot, printed, _ = run_bot(tmp_path, [110], monkeypatch)
    assert "OUTSIDE" not in printed and bot.trades == [] and len(bot.grid.open_buys()) == 5


class Answers:
    """Stands in for the person at the keyboard: gives the prepared answers in turn."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def __call__(self, prompt=""):
        self.asked.append(prompt)
        return self.answers.pop(0)


def set_up(tmp_path, monkeypatch, answers, price=105.0):
    import backtest
    ran = {}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.input", answers)
    monkeypatch.setattr(grid_bot.ccxt, "okx", lambda options=None: MadeUpExchange([price]))
    monkeypatch.setattr(backtest, "run_backtest", lambda cfg, candles=None, end=None: ran.update(config=cfg) or {"stub": True})
    monkeypatch.setattr(backtest, "print_results", lambda r: ran.update(printed=r))
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        result = grid_bot.interactive_setup()
    return result, ran, printed.getvalue()


def test_the_setup_takes_the_answers_as_given(tmp_path, monkeypatch):
    #              pair lower  upper  grids geo  invest  poll  maxdd stop  take  backtest days  start
    answers = Answers("1", "100", "110", "5", "n", "1000", "7", "8", "101", "109.5", "y", "60", "y")
    cfg, ran, printed = set_up(tmp_path, monkeypatch, answers)
    assert (cfg.symbol, cfg.lower_price, cfg.upper_price, cfg.num_grids, cfg.geometric) == ("BTC/USDT", 100, 110, 5, False)
    assert (cfg.total_investment, cfg.poll_interval, cfg.max_drawdown_pct, cfg.stop_loss_price, cfg.take_profit_price) == (1000, 7, 8, 101, 109.5)
    assert cfg.live is False and answers.answers == []
    bt = ran["config"]
    assert (bt.lower_price, bt.upper_price, bt.num_grids, bt.geometric, bt.days) == (100, 110, 5, False, 60)
    assert (bt.total_investment, bt.max_drawdown_pct, bt.stop_loss_price, bt.take_profit_price) == (1000, 8, 101, 109.5)
    assert ran["printed"] == {"stub": True}
    assert "Per grid: $199.80 plus its buying fee" in printed
    assert "The range above was set from today's price, which was not known 60 days ago." in printed
    saved = json.loads((tmp_path / "config.json").read_text())
    assert saved["lower_price"] == 100 and saved["geometric"] is False and saved["max_drawdown_pct"] == 8
    assert "WARNING" not in printed


def test_the_setup_defaults_and_its_warning_about_fees(tmp_path, monkeypatch):
    # everything left at its default except the range and the number of grids; no backtest
    answers = Answers("2", "100", "101", "20", "", "", "", "", "", "", "n", "y")
    cfg, ran, printed = set_up(tmp_path, monkeypatch, answers)
    assert (cfg.symbol, cfg.geometric, cfg.total_investment, cfg.poll_interval, cfg.max_drawdown_pct) == ("ETH/USDT", True, 753.0, 5, 10.0)
    assert ran == {} and "WARNING: the narrowest gap between two levels is 0.050%." in printed
    assert any("(0 = no drawdown stop)" in prompt for prompt in answers.asked)


def test_settings_that_make_no_grid_are_turned_down_before_anything_is_saved(tmp_path, monkeypatch):
    answers = Answers("1", "110", "100", "5", "n", "1000", "7", "8", "0", "0")  # lower above upper
    with pytest.raises(SystemExit) as stopped:
        set_up(tmp_path, monkeypatch, answers)
    assert stopped.value.code == 1 and not (tmp_path / "config.json").exists()


def test_a_saved_config_that_makes_no_grid_ends_with_a_message_not_a_traceback(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bad = {"symbol": "BTC/USDT", "upper_price": 100.0, "lower_price": 110.0, "num_grids": 5, "geometric": False,
           "total_investment": 1000.0, "fee_rate": 0.001, "poll_interval": 5, "live": False, "max_drawdown_pct": 10.0,
           "stop_loss_price": 0.0, "take_profit_price": 0.0, "log_file": "x.json", "state_file": "state.json"}
    (tmp_path / "config.json").write_text(json.dumps(bad))
    monkeypatch.setattr("builtins.input", Answers("y"))
    monkeypatch.setattr(grid_bot.ccxt, "okx", lambda options=None: MadeUpExchange([105]))
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        assert grid_bot.main() == 1
    assert "The saved settings do not make a grid" in printed.getvalue()
