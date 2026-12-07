import pytest

from brackfast_orders import bracket


def test_long_two_entries_split_the_risk():
	p = bracket.plan([100.0, 99.0], 98.0, 100.0, 2.0)
	assert p.ok and p.side == "buy" and not p.market
	assert [(b.entry, b.qty, b.take_profit) for b in p.brackets] == [(100.0, 25, 104.0), (99.0, 50, 101.0)]
	assert p.risk == pytest.approx(100.0)


def test_short_and_rounding():
	p = bracket.plan([50.004], 51.0, 99.0, 1.5)
	assert p.side == "sell" and p.brackets[0].entry == 50.0 and p.brackets[0].qty == 99
	assert p.brackets[0].take_profit == 48.5


def test_problems():
	assert "entry" in bracket.plan([], 10.0, 100, 2).problem
	assert "both sides" in bracket.plan([11.0, 9.0], 10.0, 100, 2).problem
	assert "too small" in bracket.plan([100.0], 50.0, 10, 2).problem
	assert "beyond the stop" in bracket.plan([100.0], 98.0, 100, 2, market_price=97.5).problem
	assert "below zero" in bracket.plan([1.0], 2.0, 100, 2).problem


def test_market_plan_and_commands():
	p = bracket.plan([100.0, 99.5], 98.0, 100.0, 2.0, market_price=101.0)
	assert p.market and [b.entry for b in p.brackets] == [101.0, 101.0]
	cmds = bracket.commands(p, "AAPL", tif="gtc")
	assert len(cmds) == 2 and all(c.limit_price is None and c.tif == "gtc" and c.side == "buy" for c in cmds)
	assert cmds[0].id != cmds[1].id and len(cmds[0].id) <= 48
	assert cmds[0].stop_loss == 98.0 and cmds[0].take_profit == 107.0


def test_place_entry_moves_the_nearest_when_full():
	e = bracket.place_entry([], 10.0)
	e = bracket.place_entry(e, 11.0)
	e = bracket.place_entry(e, 12.0)
	assert bracket.place_entry(e, 11.4, max_entries=3) == [10.0, 11.4, 12.0]


def test_sub_dollar_ticks():
	assert bracket.round_price(0.123456) == 0.1235 and bracket.round_price(12.346) == 12.35


def test_levels_beyond_the_price_are_stop_entries():
	# long, ask 100: the level at 99 is a pullback (limit), the one at 101 a breakout (stop)
	p = bracket.plan([99.0, 101.0], 97.0, 100.0, 2.0, price=100.0)
	assert [b.kind for b in p.brackets] == ["limit", "stop"] and p.kind == "entry"
	cmds = bracket.commands(p, "SPY")
	assert [(c.limit_price, c.stop_price) for c in cmds] == [(99.0, None), (None, 101.0)]
	# with an offset: stop limit, the limit beyond the stop; short: below the bid
	p = bracket.plan([99.0], 102.0, 100.0, 2.0, price=100.0, stop_offset=0.05)
	assert (p.kind, p.brackets[0].limit) == ("stop_limit", 98.95)
	c = bracket.commands(p, "SPY")[0]
	assert (c.side, c.stop_price, c.limit_price) == ("sell", 99.0, 98.95)
	# no price: limit entries, as before
	assert bracket.plan([101.0], 97.0, 100.0, 2.0).kind == "limit"


def test_offset_in_dollars_or_percent_of_the_risk():
	assert bracket.parse_offset("0.05") == (0.05, False)
	assert bracket.parse_offset(" 10 % ") == (10.0, True)
	assert bracket.parse_offset("$0,1") == (0.1, False)
	assert bracket.parse_offset("abc") is None and bracket.parse_offset("-1") is None
	assert bracket.fmt_offset(10.0, True) == "10%" and bracket.fmt_offset(0.05, False) == "0.05"
	# the tooltip's example: entry 100, stoploss 99, 10% of the risk per share -> limit 100.10
	p = bracket.plan([100.0], 99.0, 100.0, 2.0, price=99.5, stop_offset=10, offset_percent=True)
	assert (p.brackets[0].kind, p.brackets[0].limit) == ("stop_limit", 100.1)


def test_exit_plan_long_and_short():
	p = bracket.exit_plan(100, 50.0, 48.0, 2.0, 50.5)
	assert (p.side, p.qty, p.take_profit, p.ok, p.risk, p.reward) == ("sell", 100, 54.0, True, 200.0, 400.0)
	p = bracket.exit_plan(-100, 50.0, 52.0, 2.0, 49.5)
	assert (p.side, p.take_profit, p.ok) == ("buy", 46.0, True)
	p = bracket.exit_plan(100, 50.0, 51.0, 2.0, 51.5)                # the stop in profit: negative risk
	assert p.ok and p.take_profit == 52.0 and p.risk == -100.0


def test_exit_plan_problems():
	assert "CTRL+Click" in bracket.exit_plan(100, 50.0, None, 2.0, 50.5).problem
	assert "below the current price" in bracket.exit_plan(100, 50.0, 49.0, 2.0, 48.0).problem
	assert "above the current price" in bracket.exit_plan(-100, 50.0, 51.0, 2.0, 52.0).problem
	assert "already passed" in bracket.exit_plan(100, 50.0, 47.0, 2.0, 57.0).problem
	assert "whole shares" in bracket.exit_plan(0.5, 50.0, 48.0, 2.0, 50.5).problem


def test_exit_commands():
	p = bracket.exit_plan(-40, 50.0, 52.0, 1.5, 49.5)
	(cmd,) = bracket.exit_commands(p, "SPY", tif="gtc")
	assert (cmd.symbol, cmd.side, cmd.qty, cmd.take_profit, cmd.stop_loss, cmd.tif) == ("SPY", "buy", 40.0, 47.0, 52.0, "gtc")
	assert bracket.exit_commands(bracket.exit_plan(-40, 50.0, None, 1.5, 49.5), "SPY") == []


def test_place_entry_up_to_max_entries():
	e = []
	for price in (10.0, 11.0, 12.0, 13.0):
		e = bracket.place_entry(e, price)
	assert e == [10.0, 11.0, 12.0, 13.0]                        # 4 by default
	assert bracket.place_entry(e, 12.4) == [10.0, 11.0, 12.4, 13.0]
	assert bracket.place_entry([10.0, 11.0], 10.8, max_entries=2) == [10.0, 10.8]


def test_split_qty_adds_up_exactly():
	assert bracket.split_qty(100, 3) == [34, 33, 33]
	assert bracket.split_qty(101, 2) == [51, 50]
	assert bracket.split_qty(2, 3) == [1, 1, 0]
	for qty in range(1, 50):
		for parts in (1, 2, 3):
			assert sum(bracket.split_qty(qty, parts)) == qty


def test_exit_commands_in_parts():
	p = bracket.exit_plan(100, 50.0, 48.0, 2.0, 50.5)
	cmds = bracket.exit_commands(p, "SPY", parts=3)
	assert [c.qty for c in cmds] == [34.0, 33.0, 33.0] and len({c.id for c in cmds}) == 3
	assert all((c.take_profit, c.stop_loss, c.side) == (54.0, 48.0, "sell") for c in cmds)
	assert bracket.exit_commands(bracket.exit_plan(2, 50.0, 48.0, 2.0, 50.5), "SPY", parts=3) == []


def test_covered_qty():
	from brackfast_gateway.protocol import Order
	mk = lambda id, side, role="simple", qty=5, parent="", status="open", filled=0: Order(id=id, symbol="QQQ", side=side,
		type="limit", qty=qty, status=status, role=role, parent_id=parent, filled_qty=filled)
	oco = [mk("x1", "sell", "take_profit"), mk("x1.sl", "sell", "stop_loss", parent="x1", status="held")]
	assert bracket.covered_qty(oco, "sell") == 5                             # an OCO's two orders: 5 once
	pending = [mk("b1", "buy", "entry", qty=3), mk("b1.tp", "sell", "take_profit", 3, "b1", "held"),
		mk("b1.sl", "sell", "stop_loss", 3, "b1", "held")]
	assert bracket.covered_qty(oco + pending, "sell") == 5                   # legs of an unfilled entry: not yet
	filled = [mk("b2.tp", "sell", "take_profit", 2, "b2"), mk("b2.sl", "sell", "stop_loss", 2, "b2")]  # entry gone
	assert bracket.covered_qty(oco + filled + [mk("s1", "sell", qty=4, filled=1)], "sell") == 5 + 2 + 3
	assert bracket.covered_qty(oco, "buy") == 0


def test_dragged_stop_limit_offsets():
	# a long breakout entry at 101 (price 100): the setting's 0.05, entry 0 dragged to 0.30 beyond it
	p = bracket.plan([101.0, 102.0], 99.0, 100.0, 2.0, price=100.0, stop_offset=0.05, limit_offsets={0: 0.30})
	assert [(b.kind, b.limit) for b in p.brackets] == [("stop_limit", 101.30), ("stop_limit", 102.05)]
	p = bracket.plan([99.0], 101.0, 100.0, 2.0, price=100.0, limit_offsets={0: 0.2})       # a short, no setting
	assert (p.brackets[0].kind, p.brackets[0].limit) == ("stop_limit", 98.8)


def test_percent_stop_limits_scale_with_the_entry():
	# 12% of the risk per share; the entry 2.00 above the stop, then 3.00: 0.24, then 0.36 beyond it
	for entry, limit in ((101.0, 101.24), (102.0, 102.36)):
		p = bracket.plan([entry], 99.0, 100.0, 2.0, price=100.0, stop_offset=12, offset_percent=True)
		assert p.brackets[0].limit == limit
	# a dragged one (20%) scales as well
	for entry, limit in ((101.0, 101.40), (102.0, 102.60)):
		p = bracket.plan([entry], 99.0, 100.0, 2.0, price=100.0, stop_offset=12, offset_percent=True, limit_offsets={0: 20})
		assert p.brackets[0].limit == limit


def test_stop_alone_market_long_and_short():
	p = bracket.stop_market_plan(98.0, 100.0, 2.0, ask=100.5, bid=100.4)       # ask above the stop: long at the ask
	assert p.ok and p.market and p.side == "buy" and p.kind == "market"
	assert [(b.entry, b.qty, b.take_profit, b.stop) for b in p.brackets] == [(100.5, 40, 105.5, 98.0)]
	assert p.risk == pytest.approx(100.0)
	cmds = bracket.commands(p, "AAPL")
	assert len(cmds) == 1 and cmds[0].side == "buy" and cmds[0].qty == 40.0
	assert cmds[0].limit_price is None and cmds[0].stop_price is None
	assert cmds[0].stop_loss == 98.0 and cmds[0].take_profit == 105.5
	s = bracket.stop_market_plan(51.0, 99.0, 1.5, ask=50.02, bid=50.0)         # bid below the stop: short at the bid
	assert s.ok and s.side == "sell" and [(b.entry, b.qty, b.take_profit) for b in s.brackets] == [(50.0, 99, 48.5)]


def test_stop_alone_market_in_parts():
	p = bracket.stop_market_plan(98.0, 100.0, 2.0, ask=100.5, bid=100.4, parts=3)
	assert p.ok and [b.qty for b in p.brackets] == [14, 13, 13]
	assert {(b.entry, b.stop, b.take_profit) for b in p.brackets} == {(100.5, 98.0, 105.5)}
	assert len(bracket.commands(p, "AAPL")) == 3
	assert "3 brackets" in bracket.stop_market_plan(98.0, 5.0, 2.0, ask=100.0, bid=99.9, parts=3).problem


def test_stop_alone_market_problems():
	assert "stop loss" in bracket.stop_market_plan(None, 100, 2, ask=10.0, bid=9.9).problem
	assert "no current price" in bracket.stop_market_plan(10.0, 100, 2, ask=None, bid=None).problem
	assert "at the current price" in bracket.stop_market_plan(10.0, 100, 2, ask=10.0, bid=10.0).problem
	assert "at the current price" in bracket.stop_market_plan(10.0, 100, 2, ask=10.01, bid=9.99).problem
	assert "too small for one share" in bracket.stop_market_plan(50.0, 10, 2, ask=100.0, bid=99.9).problem
	assert "risk must" in bracket.stop_market_plan(98.0, 0, 2, ask=100.0, bid=99.9).problem
	assert "Reward/Risk" in bracket.stop_market_plan(98.0, 100, 0, ask=100.0, bid=99.9).problem
	assert "below zero" in bracket.stop_market_plan(2.0, 100, 2, ask=1.5, bid=1.0).problem
	assert not bracket.commands(bracket.stop_market_plan(50.0, 10, 2, ask=100.0, bid=99.9), "AAPL")


def test_one_entry_split_into_parts():
	one = bracket.plan([100.0], 98.0, 100.0, 2.0)
	p = bracket.plan([100.0], 98.0, 100.0, 2.0, parts=3)
	assert p.ok and p.side == "buy" and [b.qty for b in p.brackets] == [17, 17, 16]
	assert p.qty == one.qty == 50 and p.risk == pytest.approx(one.risk)
	assert {(b.entry, b.stop, b.take_profit, b.kind) for b in p.brackets} == {(100.0, 98.0, 104.0, "limit")}
	cmds = bracket.commands(p, "AAPL")
	assert len(cmds) == 3 and len({c.id for c in cmds}) == 3 and all(c.limit_price == 100.0 for c in cmds)
	assert bracket.plan([100.0], 98.0, 100.0, 2.0, parts=1).brackets == one.brackets


def test_one_entry_split_keeps_a_stop_limit_entry():
	p = bracket.plan([102.0], 100.0, 100.0, 2.0, price=101.0, stop_offset=0.05, parts=2)
	assert p.ok and [(b.kind, b.entry, b.limit, b.qty) for b in p.brackets] == [("stop_limit", 102.0, 102.05, 25)] * 2
	assert all(c.stop_price == 102.0 and c.limit_price == 102.05 for c in bracket.commands(p, "AAPL"))


def test_several_entries_only_their_number_of_parts():
	entries = [100.0, 99.0]
	assert bracket.plan(entries, 98.0, 100.0, 2.0, parts=2).brackets == bracket.plan(entries, 98.0, 100.0, 2.0).brackets
	for parts in (1, 3, 4):
		p = bracket.plan(entries, 98.0, 100.0, 2.0, parts=parts)
		assert not p.ok and "2 entry levels" in p.problem and not bracket.commands(p, "AAPL")


def test_one_entry_split_too_small():
	assert "4 brackets" in bracket.plan([100.0], 98.0, 6.0, 2.0, parts=4).problem      # 3 shares
	assert "one share" in bracket.plan([100.0], 98.0, 1.0, 2.0, parts=2).problem


def _order(id, side, role="simple", qty=10, parent="", status="open", filled=0, type="limit", limit=None, stop=None,
		tif="day"):
	from brackfast_gateway.protocol import Order
	return Order(id=id, symbol="F", side=side, type=type, qty=qty, status=status, role=role, parent_id=parent,
		filled_qty=filled, limit_price=limit, stop_price=stop, tif=tif)


def test_split_plan_one_bracket_for_the_whole_position():
	oco = [_order("x1", "sell", "take_profit", limit=12.0, tif="gtc"),
		_order("x1.sl", "sell", "stop_loss", parent="x1", status="held", type="stop", stop=9.5)]
	p = bracket.split_plan(oco, 10)
	assert (p.side, p.qty, p.take_profit, p.stop, p.stop_limit, p.tif, p.cancel) == ("sell", 10, 12.0, 9.5, None, "gtc",
		["x1", "x1.sl"])
	legs = [_order("b1.tp", "buy", "take_profit", 7, "b1", limit=8.0),        # a filled bracket's legs, short
		_order("b1.sl", "buy", "stop_loss", 7, "b1", type="stop_limit", stop=11.0, limit=11.1)]
	p = bracket.split_plan(legs, -7)
	assert (p.side, p.qty, p.stop, p.stop_limit, p.cancel) == ("buy", 7, 11.0, 11.1, ["b1.tp", "b1.sl"])
	cmds = bracket.split_commands(p, "F", 3)
	assert [c.qty for c in cmds] == [3.0, 2.0, 2.0] and len({c.id for c in cmds}) == 3
	assert all((c.side, c.take_profit, c.stop_loss, c.stop_loss_limit, c.tif) == ("buy", 8.0, 11.0, 11.1, "day")
		for c in cmds)
	assert bracket.split_commands(p, "F", 1) == [] and bracket.split_commands(p, "F", 8) == []


def test_split_plan_none_unless_exactly_one_full_bracket():
	tp, sl = _order("x1", "sell", "take_profit", limit=12.0), _order("x1.sl", "sell", "stop_loss", parent="x1", stop=9.5)
	assert bracket.split_plan([tp, sl], 12) is None                       # 2 shares without exits
	assert bracket.split_plan([], 10) is None
	half = [_order("y1", "sell", "take_profit", 5, limit=12.0), _order("y1.sl", "sell", "stop_loss", 5, "y1", stop=9.5)]
	assert bracket.split_plan(half + [_order("y2", "sell", "take_profit", 5, limit=12.0),
		_order("y2.sl", "sell", "stop_loss", 5, "y2", stop=9.5)], 10) is None   # already two brackets
	assert bracket.split_plan([tp, _order("x1.sl", "sell", "stop_loss", parent="x1", stop=9.5, filled=1)], 10) is None
	assert bracket.split_plan([tp], 10) is None                           # a take profit alone
	assert bracket.split_plan([_order("x1", "sell", "take_profit", 1, limit=12.0),
		_order("x1.sl", "sell", "stop_loss", 1, "x1", stop=9.5)], 1) is None     # 1 share: nothing to split
	pending = [_order("e1", "buy", "entry", 5), _order("e1.tp", "sell", "take_profit", 5, "e1", "held", limit=13.0),
		_order("e1.sl", "sell", "stop_loss", 5, "e1", "held", stop=9.0)]
	assert bracket.split_plan([tp, sl] + pending, 10).cancel == ["x1", "x1.sl"]   # an unfilled entry's legs: not exits


class _FakeSession:
	def __init__(self, orders, qty):
		from brackfast_gateway.protocol import Position
		self.ready = True
		self.orders = {o.id: o for o in orders}
		self.positions = {"F": Position(symbol="F", qty=qty, avg_price=10.0)}
		self.sent, self.notes = [], []

	def send(self, cmd):
		self.sent.append(cmd)

	def note(self, level, text):
		self.notes.append((level, text))


def _split_panel(qty=10):
	import msgspec
	from brackfast_orders.panel import BracketPanel, SplitJob
	orders = [_order("x1", "sell", "take_profit", qty, limit=12.0), _order("x1.sl", "sell", "stop_loss", qty, "x1",
		"held", type="stop", stop=9.5)]
	session = _FakeSession(orders, qty)
	panel = BracketPanel.__new__(BracketPanel)
	panel.session, panel._split = session, None
	p = bracket.split_plan(orders, qty)
	panel._start_split(SplitJob("F", qty, p.cancel, bracket.split_commands(p, "F", 2)))
	final = lambda id, status="canceled", **kw: session.orders.__setitem__(id,
		msgspec.structs.replace(session.orders[id], status=status, **kw))
	return panel, session, final


def test_split_job_cancels_then_sends_the_new_brackets():
	from brackfast_gateway.protocol import CancelOrder, SubmitOco
	panel, session, final = _split_panel()
	assert [c.id for c in session.sent if isinstance(c, CancelOrder)] == ["x1"]   # the broker cancels its OCO partner
	session.sent.clear()
	final("x1")
	panel._advance_split()
	assert session.sent == [] and panel._split is not None             # the stop loss still working: wait
	panel._split.second_at = 1.0                                       # ... SPLIT_SECOND later still working:
	panel._advance_split()
	assert [c.id for c in session.sent] == ["x1.sl"]                    # cancelled on its own, once
	panel._advance_split()
	assert len(session.sent) == 1
	session.sent.clear()
	final("x1.sl")
	panel._advance_split()
	assert [(type(c), c.qty) for c in session.sent] == [(SubmitOco, 5.0), (SubmitOco, 5.0)] and panel._split is None


def test_split_job_sends_nothing_when_an_exit_filled_or_the_position_changed():
	import msgspec
	panel, session, final = _split_panel()
	session.sent.clear()
	final("x1.sl", "filled", filled_qty=10)
	panel._advance_split()
	assert session.sent == [] and panel._split is None and session.notes[-1][0] == "warning"
	panel, session, final = _split_panel()
	session.sent.clear()
	final("x1"), final("x1.sl")
	session.positions["F"] = msgspec.structs.replace(session.positions["F"], qty=6)
	panel._advance_split()
	assert session.sent == [] and "position changed" in session.notes[-1][1]


def test_triggers_now():
	t = bracket.triggers_now
	assert "bid 169.40" in t("sell", "limit", 168.62, 169.40, 169.42)         # a take profit dragged below the bid
	assert t("sell", "limit", 169.41, 169.40, 169.42) == ""
	assert "fill at once" in t("buy", "limit", 169.42, 169.40, 169.42)         # at the ask
	assert t("buy", "limit", 169.41, 169.40, 169.42) == ""
	assert "trigger" in t("sell", "stop", 169.50, 169.40, 169.42)              # a stop loss dragged above the bid
	assert t("sell", "stop", 169.30, 169.40, 169.42) == ""
	assert "ask 169.42" in t("buy", "stop_limit", 169.00, 169.40, 169.42)      # a short's stop below the ask
	assert t("buy", "stop", 170.0, 169.40, 169.42) == ""
	assert t("sell", "limit", 1.0, None, None) == "" and t("sell", "limit", 1.0, 0.0, 0.0) == ""   # no quote
	assert t("sell", "market", 1.0, 169.40, 169.42) == ""


def test_chart_triggers_now_not_for_legs_of_a_working_entry():
	from brackfast_gateway.protocol import Quote
	from datetime import datetime, timezone
	from types import SimpleNamespace
	from brackfast_orders.orderlayer import OrderLayer
	chart = SimpleNamespace()
	entry = _order("e1", "buy", "entry", 5, limit=169.0)
	tp = _order("e1.tp", "sell", "take_profit", 5, "e1", "held", limit=170.0)
	chart.session = _FakeSession([entry, tp], 0)
	chart.session.quotes = {"F": Quote(symbol="F", ts=datetime.now(timezone.utc), bid=169.40, bid_size=1, ask=169.42, ask_size=1)}
	assert OrderLayer.triggers_now(chart, tp, 168.0) == ""                              # waits for its entry
	chart.session.orders["e1"] = _order("e1", "buy", "entry", 5, status="filled", limit=169.0)
	assert "fill at once" in OrderLayer.triggers_now(chart, tp, 168.0)
	assert "fill at once" in OrderLayer.triggers_now(chart, entry, 170.0)               # a buy entry dragged above the ask


def test_entries_on_both_sides_of_the_current_price():
	p = bracket.plan([101.0, 99.0], 97.0, 100.0, 2.0, current=100.0)         # a breakout above, a pullback below
	assert not p.ok and p.side == "buy" and "above and below the current price 100.00" in p.problem
	assert not bracket.commands(p, "F")
	assert not bracket.plan([101.0, 99.0], 97.0, 100.0, 2.0, price=100.0, current=100.0, parts=2).ok
	assert bracket.plan([99.5, 99.0], 97.0, 100.0, 2.0, current=100.0).ok     # both below: pullbacks
	assert bracket.plan([101.0, 102.0], 97.0, 100.0, 2.0, current=100.0).ok   # both above: breakouts
	assert bracket.plan([100.0, 99.0], 97.0, 100.0, 2.0, current=100.0).ok    # one at the price
	assert bracket.plan([101.0, 99.0], 97.0, 100.0, 2.0).ok                   # no price known: as before
	s = bracket.plan([49.0, 51.0], 53.0, 100.0, 2.0, current=50.0)            # short
	assert "above and below" in s.problem


def test_entries_beyond_the_price_need_stop_orders():
	off = bracket.plan([101.0], 97.0, 100.0, 2.0, current=100.0, stop_entries=False)     # long, entry above the ask
	assert not off.ok and "above the current price 100.00" in off.problem and "Enable stop limit orders" in off.problem
	on = bracket.plan([101.0], 97.0, 100.0, 2.0, price=100.0, current=100.0, stop_entries=True, stop_offset=0.05)
	assert on.ok and on.brackets[0].kind == "stop_limit"
	assert bracket.plan([99.0], 97.0, 100.0, 2.0, current=100.0, stop_entries=False).ok   # a pullback: a limit
	short = bracket.plan([49.0], 53.0, 100.0, 2.0, current=50.0, stop_entries=False)
	assert "below the current price" in short.problem
	assert bracket.plan([101.0], 97.0, 100.0, 2.0, stop_entries=False).ok                 # no price known: as before
