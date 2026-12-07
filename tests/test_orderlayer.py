"""The order layer (orderlayer.py) drawn in real imgui / implot frames without a window: the chart with a position, a
working bracket, a stop limit, the levels clicked in and Cancel Partial's line, and the panel beside it."""
from datetime import datetime, timedelta, timezone

from imgui_bundle import imgui, implot

from brackfast_gateway.protocol import Account, BarData, Order, Position, Quote, Status, Welcome

import pytest

from brackfast_orders import bracket
from brackfast_orders.chart import ChartView
from brackfast_orders.orderlayer import OrderLayer
from brackfast_orders.panel import BracketPanel
from brackfast_orders.partial import PartialWatch
from brackfast_orders.session import Session
from brackfast_orders.settings import Settings


@pytest.fixture(autouse=True)
def every_bracket_own(monkeypatch):
	monkeypatch.setattr(bracket, "own", lambda order_id: True)     # (the short ids "b1": this program's)


def _session() -> Session:
	s = Session(None)
	s._on_state(True, "connected")
	now = datetime.now(timezone.utc)
	for m in (Welcome(protocol=3, gateway="test", broker="simulated", environment="paper", account="SIMULATED"),
			Status(state="ready"), Account(account="SIMULATED", equity=10_000.0, last_equity=10_000.0),
			Position(symbol="F", qty=10, avg_price=99.0),
			Order(id="b1", symbol="F", side="buy", type="limit", qty=10, status="partially_filled", role="entry",
				limit_price=100.0, filled_qty=4, leg_ids=["b1.tp", "b1.sl"]),
			Order(id="b1.tp", symbol="F", side="sell", type="limit", qty=10, status="held", role="take_profit",
				parent_id="b1", limit_price=110.0),
			Order(id="b1.sl", symbol="F", side="sell", type="stop", qty=10, status="held", role="stop_loss",
				parent_id="b1", stop_price=95.0),
			Order(id="s1", symbol="F", side="sell", type="stop_limit", qty=5, status="open", stop_price=97.0,
				limit_price=96.9),
			Quote(symbol="F", ts=now, bid=101.0, bid_size=1, ask=101.02, ask_size=1)):
		s._on_message(m)
	return s


def _frames(draw, n: int) -> None:
	ctx = imgui.create_context()
	plot_ctx = implot.create_context()
	try:
		io = imgui.get_io()
		io.set_ini_filename("")
		io.display_size = imgui.ImVec2(1200, 700)
		io.delta_time = 1 / 60
		io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
		for frame in range(n):
			imgui.new_frame()
			imgui.set_next_window_pos(imgui.ImVec2(0, 0))
			imgui.set_next_window_size(imgui.ImVec2(1200, 700))
			imgui.begin("window")
			draw(frame)
			imgui.end()
			imgui.end_frame()
	finally:
		implot.destroy_context(plot_ctx)
		imgui.destroy_context(ctx)


def test_the_chart_draws_its_orders_levels_and_partial_line_through_the_layer():
	s = _session()
	settings = Settings()
	chart = ChartView(s, settings)
	chart.show("F", "5m")
	t0 = datetime.now(timezone.utc) - timedelta(minutes=5 * 60)
	chart.series.set_history([BarData(t0 + timedelta(minutes=5 * i), 100.0, 102.0, 98.0, 101.0, 1000.0) for i in range(60)],
		datetime.now(timezone.utc))
	chart.partial = PartialWatch(s, lambda: 50.0)
	chart.entries, chart.stop = [99.5], 98.0                   # a level clicked: the plan's target too
	assert isinstance(chart.layer, OrderLayer) and chart.layer.entries == [99.5]
	panel = BracketPanel(s, chart, settings, save=lambda: None)
	owners: list[set[str]] = []

	def draw(frame: int) -> None:
		with s.lock:
			imgui.begin_child("chart", imgui.ImVec2(900, 0))
			chart.draw(imgui.get_content_region_avail())
			imgui.end_child()
			imgui.same_line()
			imgui.begin_child("panel", imgui.ImVec2(0, 0))
			panel.draw()
			imgui.end_child()
		owners.append({owner for owner, _a, _b in chart.layer._label_owners_now})

	_frames(draw, 3)
	tags = owners[-1]
	assert {"b1", "b1.tp", "b1.sl", "s1", "s1#limit", "level1000", "level1100", "b1#partial"} <= tags, tags
	assert "tag:10" in tags                                      # the position's label (its quantity)
	assert any(t.startswith("tag:Target") for t in tags)        # the planned target
	assert chart.close_request is None                          # nothing clicked


def test_orders_sent_clears_the_levels_and_fits_the_prices():
	chart = ChartView(Session(None), Settings())
	chart.entries, chart.stop, chart.auto_y = [10.0], 9.0, False
	chart.limit_offsets[0] = 0.05
	chart.orders_sent()
	assert chart.entries == [] and chart.stop is None and not chart.limit_offsets and chart.auto_y


def test_no_layer_attribute_hides_a_method():
	import inspect
	layer = OrderLayer(ChartView(Session(None), Settings()))
	methods = {name for name, _ in inspect.getmembers(OrderLayer, inspect.isfunction)}
	assert not methods & set(vars(layer)), methods & set(vars(layer))


def test_a_take_profit_dragged_by_its_label_is_replaced():
	from brackfast_gateway.protocol import ReplaceOrder
	s = _session()
	sent: list = []
	s.send = sent.append
	settings = Settings()
	chart = ChartView(s, settings)
	chart.show("F", "5m")
	t0 = datetime.now(timezone.utc) - timedelta(minutes=5 * 60)
	chart.series.set_history([BarData(t0 + timedelta(minutes=5 * i), 100.0, 102.0, 98.0, 101.0, 1000.0) for i in range(60)],
		datetime.now(timezone.utc))
	box: list = []

	def draw(frame: int) -> None:
		io = imgui.get_io()
		if box:                                              # the take profit's label, found in an earlier frame
			(x0, y0), (x1, y1) = box[0]
			x, y = (x0 + x1) / 2, (y0 + y1) / 2
			io.add_mouse_pos_event(x, y + (40 if frame >= 6 else 0))
			io.add_mouse_button_event(0, 4 <= frame < 8)
		with s.lock:
			chart.draw(imgui.ImVec2(900, 600))
		if not box:
			for owner, a, b in chart.layer._label_owners_now:
				if owner == "b1.tp":
					box.append(((a.x, a.y), (b.x, b.y)))

	_frames(draw, 10)
	moves = [c for c in sent if isinstance(c, ReplaceOrder)]
	assert len(moves) == 1 and moves[0].id == "b1.tp" and moves[0].limit_price < 110.0, sent


def test_shown_only_no_x_and_no_drag():
	s = _session()
	sent: list = []
	s.send = sent.append
	chart = ChartView(s, Settings())
	chart.layer.trading = False
	chart.show("F", "5m")
	t0 = datetime.now(timezone.utc) - timedelta(minutes=5 * 60)
	chart.series.set_history([BarData(t0 + timedelta(minutes=5 * i), 100.0, 102.0, 98.0, 101.0, 1000.0) for i in range(60)],
		datetime.now(timezone.utc))
	box: list = []

	def draw(frame: int) -> None:
		io = imgui.get_io()
		if box:
			(x0, y0), (x1, y1) = box[0]
			io.add_mouse_pos_event((x0 + x1) / 2, (y0 + y1) / 2 + (40 if frame >= 6 else 0))
			io.add_mouse_button_event(0, 4 <= frame < 8)
		with s.lock:
			chart.draw(imgui.ImVec2(900, 600))
		if not box:
			box.extend(((a.x, a.y), (b.x, b.y)) for owner, a, b in chart.layer._label_owners_now if owner == "b1.tp")

	_frames(draw, 10)
	from brackfast_orders.account import is_trading
	assert box and not [c for c in sent if is_trading(c)] and chart.close_request is None   # the line was there
	assert not chart.layer.can_act
