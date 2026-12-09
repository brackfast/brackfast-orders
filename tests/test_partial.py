"""Cancel Partial (partial.py): a partly filled bracket entry at its level -> the rest cancelled, exits for the shares
bought. Through a stand-in Session (orders, quotes, sent commands)."""
from datetime import datetime, timezone

from brackfast_gateway.protocol import CancelOrder, Order, Quote, SubmitOco

import pytest

from brackfast_orders import bracket, partial
from brackfast_orders.partial import PartialWatch


@pytest.fixture(autouse=True)
def every_bracket_own(monkeypatch):
	"""The tests' short ids ("b1") count as this program's (test_another_programs_bracket_is_left_alone: not)."""
	monkeypatch.setattr(bracket, "own", lambda order_id: not order_id.startswith("bc-"))

NOW = datetime(2026, 11, 27, 15, tzinfo=timezone.utc)


class FakeSession:
	def __init__(self):
		self.orders: dict[str, Order] = {}
		self.quotes: dict[str, Quote] = {}
		self.sent, self.notes, self.watched = [], [], set()
		self.ready = True

	def send(self, cmd):
		self.sent.append(cmd)
		return True

	def note(self, level, text):
		self.notes.append((level, text))

	def watch(self, symbols):
		self.watched = set(symbols)

	def put(self, **kw):
		o = Order(symbol="SPY", side=kw.pop("side", "buy"), type=kw.pop("type", "limit"), qty=kw.pop("qty", 10),
			status=kw.pop("status", "open"), tif=kw.pop("tif", "day"), **kw)
		self.orders[o.id] = o
		return o

	def quote(self, bid, ask, symbol="SPY"):
		self.quotes[symbol] = Quote(symbol=symbol, ts=NOW, bid=bid, bid_size=1, ask=ask, ask_size=1)


def long_bracket(s, filled=0.0, status="open"):
	s.put(id="b1", role="entry", limit_price=100.0, filled_qty=filled, status=status)
	s.put(id="b1.tp", role="take_profit", side="sell", limit_price=110.0, parent_id="b1", status="held")
	s.put(id="b1.sl", role="stop_loss", side="sell", type="stop", stop_price=95.0, parent_id="b1", status="held")


def watch(s, pct=50.0):
	clock = [0.0]
	w = PartialWatch(s, lambda: pct, clock=lambda: clock[0])
	return w, clock


def test_levels_and_reached():
	assert partial.level_at(100, 110, 50) == 105 and partial.level_at(100, 90, 25) == 97.5      # long / short
	assert partial.pct_of(100, 110, 103) == 30
	assert partial.reached("buy", 105, 105, 105.02) and not partial.reached("buy", 105, 104.99, 105.1)
	assert partial.reached("sell", 97.5, 97.4, 97.5) and not partial.reached("sell", 97.5, 97.5, 97.51)
	assert not partial.reached("buy", 105, None, None) and not partial.reached("sell", 97.5, 0, 0)


def test_partly_filled_at_its_level_cancelled_then_exits_for_the_shares_bought():
	s = FakeSession()
	long_bracket(s, filled=4, status="partially_filled")
	w, clock = watch(s)
	assert [(b.entry.id, lvl) for b, lvl in w.levels("SPY")] == [("b1", 105.0)]
	s.quote(104.9, 105.0)
	w.advance()
	assert s.sent == [] and s.watched == {"SPY"}          # below the level; its quotes kept (another chart may show)
	s.quote(105.0, 105.05)
	w.advance()
	assert s.sent == [CancelOrder(id="b1")] and w.levels("SPY") == []
	w.advance()
	assert len(s.sent) == 1                                # once
	s.put(id="b1", role="entry", limit_price=100.0, filled_qty=5, status="canceled")      # one more filled meanwhile
	s.put(id="b1.tp", role="take_profit", side="sell", limit_price=110.0, parent_id="b1", status="canceled")
	s.put(id="b1.sl", role="stop_loss", side="sell", type="stop", stop_price=95.0, parent_id="b1", status="canceled")
	w.advance()
	oco = s.sent[-1]
	assert isinstance(oco, SubmitOco) and (oco.side, oco.qty, oco.take_profit, oco.stop_loss, oco.tif) == (
		"sell", 5.0, 110.0, 95.0, "day")                   # the final filled quantity
	assert not w.jobs and "b1" in w.done
	w.advance()
	assert s.watched == set()                              # nothing partly filled any more


def test_legs_kept_by_the_broker_are_cancelled_too_then_exits():
	s = FakeSession()
	long_bracket(s, filled=4, status="partially_filled")
	w, clock = watch(s)
	s.quote(106, 106.05)
	w.advance()
	s.put(id="b1", role="entry", limit_price=100.0, filled_qty=4, status="canceled")      # legs still working
	s.put(id="b1.tp", role="take_profit", side="sell", limit_price=110.0, parent_id="b1", status="open", qty=4)
	w.advance()
	clock[0] = partial.LEGS_WAIT + 0.1
	w.advance()
	assert s.sent[1:] == [CancelOrder(id="b1.tp"), CancelOrder(id="b1.sl")]
	s.put(id="b1.tp", role="take_profit", side="sell", limit_price=110.0, parent_id="b1", status="canceled")
	s.put(id="b1.sl", role="stop_loss", side="sell", type="stop", stop_price=95.0, parent_id="b1", status="canceled")
	w.advance()
	assert isinstance(s.sent[-1], SubmitOco) and s.sent[-1].qty == 4


def test_legs_kept_for_exactly_the_shares_bought_stay_and_no_oco():
	"""Interactive Brokers: the legs follow the filled quantity and survive the entry's cancel (paper test 2026-12-09):
	a new OCO would come on top of them."""
	s = FakeSession()
	long_bracket(s, filled=4, status="partially_filled")
	w, clock = watch(s)
	s.quote(106, 106.05)
	w.advance()
	s.put(id="b1", role="entry", limit_price=100.0, filled_qty=4, status="canceled")
	s.put(id="b1.tp", role="take_profit", side="sell", limit_price=110.0, parent_id="b1", status="open", qty=4)
	s.put(id="b1.sl", role="stop_loss", side="sell", type="stop", stop_price=95.0, parent_id="b1", status="held", qty=4)
	w.advance()
	clock[0] = partial.LEGS_WAIT + 0.1
	w.advance()
	assert s.sent == [CancelOrder(id="b1")] and not w.jobs and "b1" in w.done
	assert "kept by the broker for the 4 shares" in s.notes[-1][1]


def test_short_dragged_level_and_nothing_sent_when_it_filled_completely():
	s = FakeSession()
	s.put(id="s1", role="entry", side="sell", limit_price=100.0, filled_qty=3, status="partially_filled")
	s.put(id="s1.tp", role="take_profit", limit_price=90.0, parent_id="s1", status="held")
	s.put(id="s1.sl", role="stop_loss", type="stop_limit", stop_price=105.0, limit_price=105.5, parent_id="s1",
		status="held")
	w, clock = watch(s)
	assert w.levels("SPY")[0][1] == 95.0
	w.set_pct("s1", 20.0)                                  # dragged on the chart: 98
	s.quote(97.9, 98.0)
	w.advance()
	assert s.sent == [CancelOrder(id="s1")]
	s.put(id="s1", role="entry", side="sell", limit_price=100.0, filled_qty=10, status="filled")   # filled before
	w.advance()
	assert len(s.sent) == 1 and "s1" in w.done             # its bracket stays


def test_stop_limit_stop_loss_kept_and_nothing_bought_needs_no_exits():
	s = FakeSession()
	s.put(id="s1", role="entry", side="sell", limit_price=100.0, filled_qty=3, status="partially_filled")
	s.put(id="s1.tp", role="take_profit", limit_price=90.0, parent_id="s1", status="held")
	s.put(id="s1.sl", role="stop_loss", type="stop_limit", stop_price=105.0, limit_price=105.5, parent_id="s1",
		status="held")
	b = partial.brackets(s.orders.values())[0]
	oco = partial.exits(b, 3, "x1")
	assert (oco.side, oco.stop_loss, oco.stop_loss_limit) == ("buy", 105.0, 105.5)


def test_off_unfilled_exit_filled_and_timeout():
	s = FakeSession()
	long_bracket(s)                                        # nothing filled: never
	w, clock = watch(s, pct=0.0)
	s.quote(108, 108.1)
	w.advance()
	assert w.levels("SPY") == [] and s.sent == []          # off: no lines, nothing done
	w, clock = watch(s)
	w.advance()
	assert s.sent == [] and s.watched == set()             # not partly filled: nothing watched or done
	s.put(id="b1", role="entry", limit_price=100.0, filled_qty=2, status="partially_filled")
	w.advance()
	assert s.sent == [CancelOrder(id="b1")]
	s.put(id="b1.tp", role="take_profit", side="sell", limit_price=110.0, parent_id="b1", status="partially_filled",
		filled_qty=1)                                       # an exit filled meanwhile: stopped, nothing sent
	w.advance()
	assert len(s.sent) == 1 and s.notes[-1][0] == "warning" and not w.jobs
	s2 = FakeSession()
	long_bracket(s2, filled=2, status="partially_filled")
	w2, clock2 = watch(s2)
	s2.quote(106, 106.1)
	w2.advance()
	clock2[0] = partial.WAIT + 1                           # never cancelled
	w2.advance()
	assert len(s2.sent) == 1 and "not final" in s2.notes[-1][1]


def test_removed_line_no_cancel_partial_for_that_bracket():
	s = FakeSession()
	long_bracket(s, filled=4, status="partially_filled")
	w, clock = watch(s)
	w.off.add("b1")                                        # its x on the chart
	s.quote(106, 106.05)
	w.advance()
	assert w.levels("SPY") == [] and s.sent == [] and s.watched == set()
	del s.orders["b1"], s.orders["b1.tp"], s.orders["b1.sl"]
	w.advance()
	assert w.off == set()                                  # gone: forgotten


def test_restore_brings_removed_lines_back():
	s = FakeSession()
	long_bracket(s, filled=4, status="partially_filled")
	w, clock = watch(s)
	w.off.add("b1")
	assert w.levels("SPY") == []
	w.restore()                                            # a value entered in the panel's field
	assert [b.entry.id for b, _ in w.levels("SPY")] == ["b1"] and "back for 1" in s.notes[-1][1]
	s.quote(106, 106.05)
	w.advance()
	assert s.sent == [CancelOrder(id="b1")]                # and it acts again


def test_line_gone_when_the_entry_filled_completely():
	s = FakeSession()
	long_bracket(s, filled=4, status="partially_filled")
	w, clock = watch(s)
	assert len(w.levels("SPY")) == 1
	s.put(id="b1", role="entry", limit_price=100.0, filled_qty=10, status="partially_filled")   # all shares, status late
	s.quote(106, 106.05)
	w.advance()
	assert w.levels("SPY") == [] and s.sent == []         # no line, no cancel
	s.put(id="b1", role="entry", limit_price=100.0, filled_qty=10, status="filled")
	w.advance()
	assert w.levels("SPY") == [] and s.sent == [] and s.watched == set()


def test_a_new_value_is_for_brackets_without_a_level():
	s = FakeSession()
	long_bracket(s, filled=4, status="partially_filled")
	pct = [50.0]
	w = PartialWatch(s, lambda: pct[0], clock=lambda: 0.0)
	assert w.levels("SPY")[0][1] == 105.0                  # fixed at 50 % when its line first shows
	w.set_pct("b1", 20.0)                                  # (or dragged: 102)
	pct[0] = 30.0                                          # a new value in the panel's field
	w.restore()
	assert w.levels("SPY")[0][1] == 102.0                  # its level stays
	s.put(id="b2", role="entry", limit_price=200.0, status="open")
	s.put(id="b2.tp", role="take_profit", side="sell", limit_price=210.0, parent_id="b2", status="held")
	s.put(id="b2.sl", role="stop_loss", side="sell", type="stop", stop_price=195.0, parent_id="b2", status="held")
	assert dict((b.entry.id, lvl) for b, lvl in w.levels("SPY")) == {"b1": 102.0, "b2": 203.0}    # the new one: 30 %
	pct[0] = 0.0
	assert w.levels("SPY") == []                           # off: no lines


def test_dropped_into_the_price_triggers_now_only_when_partly_filled():
	s = FakeSession()
	long_bracket(s, filled=4, status="partially_filled")
	b = partial.brackets(s.orders.values())[0]
	assert partial.triggers_now(b, 104.0, 104.5, 104.55)        # long: the bid above the dropped level
	assert not partial.triggers_now(b, 105.0, 104.5, 104.55)    # not reached yet
	s2 = FakeSession()
	long_bracket(s2)                                            # nothing filled: nothing would happen
	assert not partial.triggers_now(partial.brackets(s2.orders.values())[0], 104.0, 104.5, 104.55)


def test_a_confirmed_level_is_set_by_the_panel_and_acts():
	from types import SimpleNamespace
	from brackfast_orders.panel import BracketPanel
	s = FakeSession()
	long_bracket(s, filled=4, status="partially_filled")
	w, clock = watch(s)
	panel = BracketPanel(s, SimpleNamespace(), SimpleNamespace())
	panel.partial = w
	s.quote(104.5, 104.55)
	w.advance()
	assert s.sent == []                                         # 50 %: 105, not reached
	panel._dispatch([partial.SetLevel("b1", 40.0, 104.0)])      # the popup's Send
	assert w.pcts["b1"] == 40.0 and w.level(partial.brackets(s.orders.values())[0]) == 104.0
	assert "confirmed" in s.notes[-1][1]
	w.advance()
	assert s.sent == [CancelOrder(id="b1")]                     # starts at once


def test_the_level_moves_along_with_the_take_profit_keeping_its_percentage():
	s = FakeSession()
	long_bracket(s, filled=4, status="partially_filled")
	w, clock = watch(s)
	assert w.levels("SPY")[0][1] == 105.0                  # 50 % of 100 -> 110
	s.put(id="b1.tp", role="take_profit", side="sell", limit_price=120.0, parent_id="b1", status="held")   # TP moved
	assert w.levels("SPY")[0][1] == 110.0                  # still 50 %: of 100 -> 120
	b = partial.brackets(s.orders.values())[0]
	assert w.level(b, target=130.0) == 115.0               # the chart, while the TP line is held at 130
	w.set_pct("b1", 25.0)                                  # dragged
	assert w.levels("SPY")[0][1] == 105.0
	s.put(id="b1.tp", role="take_profit", side="sell", limit_price=140.0, parent_id="b1", status="held")
	assert w.levels("SPY")[0][1] == 110.0                  # its 25 % kept


def test_a_take_profit_moved_so_that_its_level_acts_at_once_asks_first():
	from types import SimpleNamespace
	from brackfast_orders.orderlayer import OrderLayer
	s = FakeSession()
	long_bracket(s, filled=4, status="partially_filled")      # 100 -> 110, 50 %: 105
	w, clock = watch(s)
	chart = SimpleNamespace(partial=w, session=s)
	s.quote(104.0, 104.05)
	tp = s.orders["b1.tp"]
	why = OrderLayer._partial_moves_into_price(chart, tp, 107.0)    # its level along to 103.50: the bid above it
	assert "moves along to 103.50" in why and "4 of 10" in why
	assert OrderLayer._partial_moves_into_price(chart, tp, 112.0) == ""        # 106: not reached
	assert OrderLayer._partial_moves_into_price(chart, s.orders["b1.sl"], 90.0) == ""   # not a take profit
	long_bracket(s2 := FakeSession())                                          # nothing filled: nothing would happen
	s2.quote(104.0, 104.05)
	chart2 = SimpleNamespace(partial=watch(s2)[0], session=s2)
	assert OrderLayer._partial_moves_into_price(chart2, s2.orders["b1.tp"], 107.0) == ""


def test_a_brackets_orders_stay_on_their_sides_while_dragged():
	import math
	from types import SimpleNamespace
	from brackfast_orders.orderlayer import OrderLayer
	s = FakeSession()
	long_bracket(s)                                          # entry 100, take profit 110, stop loss 95
	chart = SimpleNamespace(session=s)
	assert OrderLayer._bounds(chart, s.orders["b1"]) == (95.01, 109.99)      # the entry between its legs
	assert OrderLayer._bounds(chart, s.orders["b1.sl"]) == (-math.inf, 99.99)  # the stop loss below the entry
	assert OrderLayer._bounds(chart, s.orders["b1.tp"]) == (100.01, math.inf)  # the take profit above it
	s.put(id="s1", role="entry", side="sell", limit_price=50.0, status="open")
	s.put(id="s1.tp", role="take_profit", limit_price=45.0, parent_id="s1", status="held")
	s.put(id="s1.sl", role="stop_loss", type="stop", stop_price=52.0, parent_id="s1", status="held")
	assert OrderLayer._bounds(chart, s.orders["s1"]) == (45.01, 51.99)        # a short: above its take profit, below its stop
	assert OrderLayer._bounds(chart, s.orders["s1.sl"]) == (50.01, math.inf)
	s.put(id="b1", role="entry", limit_price=100.0, status="filled", filled_qty=10)
	assert OrderLayer._bounds(chart, s.orders["b1.sl"]) == (-math.inf, math.inf)   # filled: the exits anywhere


def test_another_programs_bracket_is_left_alone(monkeypatch):
	"""Brackfast Charts' bracket (bc-...) in Brackfast Orders: no line, no cancel (docs/orders.md, both programs)."""
	s = FakeSession()
	s.put(id="bc-1", role="entry", limit_price=100.0, filled_qty=4, leg_ids=["bc-1.tp", "bc-1.sl"])
	s.put(id="bc-1.tp", side="sell", role="take_profit", parent_id="bc-1", limit_price=110.0, status="held")
	s.put(id="bc-1.sl", side="sell", type="stop", role="stop_loss", parent_id="bc-1", stop_price=95.0, status="held")
	s.quote(109.0, 109.02)
	w = PartialWatch(s, lambda: 50.0)
	assert w.levels("SPY") == []
	w.advance()
	assert not s.sent and not w.jobs
	monkeypatch.setattr(bracket, "ID_PREFIX", "bc")
	monkeypatch.undo()
	assert bracket.own("bf-1-2") and not bracket.own("bc-1-2")
	assert bracket.new_id().startswith("bf-")
