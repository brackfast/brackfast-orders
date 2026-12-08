"""A working order's quantity (qtyedit.py): a click on its tag in the chart opens the field, Enter sends the new total
(a bracket entry's legs along); the rules without imgui."""
from datetime import datetime, timedelta, timezone

from imgui_bundle import imgui

from brackfast_gateway.protocol import BarData, Order, ReplaceOrder

from brackfast_orders.chart import ChartView
from brackfast_orders.qtyedit import qty_commands, why_not
from brackfast_orders.settings import Settings

from test_orderlayer import _frames, _session, every_bracket_own    # noqa: F401 (the fixture)


def _chart(s):
	chart = ChartView(s, Settings())
	chart.show("F", "5m")
	t0 = datetime.now(timezone.utc) - timedelta(minutes=5 * 60)
	chart.series.set_history([BarData(t0 + timedelta(minutes=5 * i), 100.0, 102.0, 98.0, 101.0, 1000.0) for i in range(60)],
		datetime.now(timezone.utc))
	return chart


def _click_tag(chart, s, owner: str, typed: str = "", frames: int = 14) -> list:
	"""The tag of ``owner`` pressed in frame 4, let go in frame 6 without moving; ``typed`` into the field from frame
	9, Enter in frame 11. The ids of what the popup showed (its texts) per frame."""
	box: list = []
	shown: list = []
	real = imgui.text_colored

	def colored(c, t, *a):
		shown.append(t)
		return real(c, t, *a)

	def draw(frame: int) -> None:
		io = imgui.get_io()
		if box:
			(x0, y0), (x1, y1) = box[0]
			io.add_mouse_pos_event((x0 + x1) / 2, (y0 + y1) / 2)
			io.add_mouse_button_event(0, 4 <= frame < 6)
		if typed and frame == 9:
			io.add_input_characters_utf8(typed)
		if typed and frame in (11, 12):
			io.add_key_event(imgui.Key.enter, frame == 11)
		with s.lock:
			chart.draw(imgui.ImVec2(900, 600))
		if not box:
			for key, a, b in chart.layer._label_owners_now:
				if key == owner:
					box.append(((a.x, a.y), (b.x, b.y)))

	imgui.text_colored = colored
	try:
		_frames(draw, frames)
	finally:
		imgui.text_colored = real
	return shown


def test_a_click_on_an_entrys_tag_changes_its_quantity_and_its_legs():
	s = _session()
	sent: list = []
	s.send = sent.append
	chart = _chart(s)
	_click_tag(chart, s, "b1", "8")
	assert not [c for c in sent if isinstance(c, ReplaceOrder)]  # the click moved nothing
	cmds, text, ask = chart.close_request
	# 4 filled + 8 left: 12 in all, the stop and target to the same
	assert cmds == [ReplaceOrder(id="b1", qty=12), ReplaceOrder(id="b1.tp", qty=12), ReplaceOrder(id="b1.sl", qty=12)]
	assert "6 -> 8" in text and "stop and target" in text and not ask
	assert chart.layer.qty.order_id is None                      # the field closed


def test_a_legs_tag_says_why_not():
	s = _session()
	chart = _chart(s)
	shown = _click_tag(chart, s, "b1.tp")
	assert chart.layer.qty.order_id == "b1.tp" and any("entry still works" in t for t in shown)
	assert chart.close_request is None


def test_the_rules():
	s = _session()
	orders = s.orders
	stop_limit = orders["s1"]
	cmds, text = qty_commands(orders, stop_limit, 3)
	assert cmds == [ReplaceOrder(id="s1", qty=3)] and "5 -> 3" in text
	assert qty_commands(orders, stop_limit, 5) == ""              # unchanged: nothing to send
	assert "more than 0" in qty_commands(orders, stop_limit, 0)
	assert "entry still works" in why_not(orders, orders["b1.sl"])
	market = Order(id="m", symbol="F", side="buy", type="market", qty=1, status="open")
	assert "market" in why_not(orders, market)
	done = Order(id="d", symbol="F", side="buy", type="limit", qty=1, status="filled", limit_price=1.0)
	assert "filled" in why_not(orders, done)


def _alpaca(s):
	"""The session's broker Alpaca, its bracket's entry not filled yet."""
	import msgspec
	s.welcome = msgspec.structs.replace(s.welcome, broker="alpaca")
	b1 = s.orders["b1"]
	b1.filled_qty, b1.status = 0.0, "open"
	return s


def test_on_alpaca_a_bracket_is_cancelled_and_placed_again_after_a_question(monkeypatch):
	from brackfast_gateway.protocol import CancelOrder

	from brackfast_orders import qtyedit
	monkeypatch.setattr(qtyedit, "PENDING", {})
	s = _alpaca(_session())
	sent: list = []
	s.send = sent.append
	chart = _chart(s)
	box: list = []

	def draw(frame: int) -> None:
		io = imgui.get_io()
		if box:
			(x0, y0), (x1, y1) = box[0]
			io.add_mouse_pos_event((x0 + x1) / 2, (y0 + y1) / 2)
			io.add_mouse_button_event(0, 4 <= frame < 6)
		if frame == 9:
			io.add_input_characters_utf8("3")
		if frame in (11, 12, 15, 16):                                # Enter: the quantity, then the question's answer
			io.add_key_event(imgui.Key.enter, frame in (11, 15))
		with s.lock:
			chart.draw(imgui.ImVec2(900, 600))
		if frame == 13:
			assert chart.layer.qty.asking == 3 and chart.close_request is None    # asked first, nothing sent
		if not box:
			for key, a, b in chart.layer._label_owners_now:
				if key == "b1":
					box.append(((a.x, a.y), (b.x, b.y)))

	_frames(draw, 18)
	cmds, text, ask = chart.close_request
	assert cmds == [CancelOrder(id="b1")] and not ask              # the cancel alone, at once
	again, _t = qtyedit.PENDING["b1"]
	assert (again.side, again.qty, again.limit_price, again.take_profit, again.stop_loss) == ("buy", 3, 100.0, 110.0, 95.0)
	qtyedit.follow_up(s)
	assert not [c for c in sent if c is again]                     # the old entry still works: not yet
	s.orders["b1"].status = "canceled"
	qtyedit.follow_up(s)
	assert [c for c in sent if c is again] and not qtyedit.PENDING # cancelled: the new bracket sent


def test_a_resubmit_is_dropped_when_the_old_bracket_fills_or_the_cancel_does_not_come(monkeypatch):
	from brackfast_orders import qtyedit
	monkeypatch.setattr(qtyedit, "PENDING", {})
	s = _alpaca(_session())
	sent: list = []
	s.send = sent.append
	cmds, _text = qtyedit.qty_commands(s.orders, s.orders["b1"], 3, "alpaca")
	s.orders["b1"].status = "filled"
	qtyedit.follow_up(s)
	assert not qtyedit.PENDING and not sent
	s.orders["b1"].status = "open"
	qtyedit.qty_commands(s.orders, s.orders["b1"], 3, "alpaca")
	monkeypatch.setattr(qtyedit.time, "monotonic", lambda: 1e12)   # long after: the cancel never came
	qtyedit.follow_up(s)
	assert not qtyedit.PENDING and not sent


def test_on_alpaca_not_its_exits_nor_a_partly_filled_bracket():
	s = _session()                                               # b1 partly filled (4 of 10)
	assert "Partly filled" in why_not(s.orders, s.orders["b1"], "alpaca")
	s.orders["b1"].status = "filled"
	assert "exits" in why_not(s.orders, s.orders["b1.tp"], "alpaca")
	assert why_not(s.orders, s.orders["s1"], "alpaca") == ""       # a single order: replaced, as everywhere
	assert why_not(s.orders, s.orders["b1.tp"], "") == ""          # elsewhere an exit's quantity is replaced
