import pytest

from brackfast_orders.chart import order_tags, price_ticks


@pytest.mark.parametrize("lo,hi,expected", [
	(769.13, 771.87, [769.5, 770.0, 770.5, 771.0, 771.5]),
	(0.1234, 0.1301, [0.124, 0.125, 0.126, 0.127, 0.128, 0.129, 0.13]),
	(10.0, 30.0, [10, 15, 20, 25, 30]),                  # 20 / 8 = 2.5: step 5
])
def test_price_ticks(lo, hi, expected):
	assert price_ticks(lo, hi) == pytest.approx(expected)


def test_price_ticks_degenerate():
	assert price_ticks(100.0, 100.0) == [100.0]


def test_labels_stacked_where_they_overlap():
	from brackfast_orders.chart import stack
	assert stack([100.0, 105.0, 300.0], 18, 500) == [100.0, 118.0, 300.0]     # the second pushed down, the third stays
	assert stack([100.0, 100.0, 100.0], 18, 500) == [100.0, 118.0, 136.0]
	assert stack([480.0, 490.0, 495.0], 18, 500) == [464.0, 482.0, 500.0]     # at the bottom: pushed up


def test_volume_top_fits_the_biggest_bar():
	import numpy as np
	from brackfast_orders.chart import volume_top
	vols = np.array([10_000.0] * 200 + [1_700_000.0, 900_000.0])        # open and close: both shown whole
	assert volume_top(vols) == pytest.approx(1_870_000.0)
	days = np.array(([10_000.0] * 90 + [400_000.0, 520_000.0]) * 10)    # ten days of spikes: none cut
	assert volume_top(days) == pytest.approx(572_000.0)
	lone = np.array([10_000.0] * 200 + [12_000.0, 5_000_000.0])          # one freak bar: cut, the rest fills the pane
	assert volume_top(lone) == pytest.approx(12_000.0 * 1.25 * 1.1)
	assert volume_top(np.array([5.0, 8.0])) == pytest.approx(8.8)       # few bars: the biggest
	assert volume_top(np.array([7.0])) == pytest.approx(7.7)
	assert volume_top(np.array([0.0])) == 1.0


def test_session_kinds_new_york_time():
	from datetime import datetime, timezone
	import numpy as np
	from brackfast_orders.chart import POST, PRE, REGULAR, session_kinds
	def t(y, mo, d, h, mi):
		return datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp()
	# summer (EDT, UTC-4): 9:29 / 9:30 / 15:59 / 16:00 New York
	summer = np.array([t(2026, 7, 1, 13, 29), t(2026, 7, 1, 13, 30), t(2026, 7, 1, 19, 59), t(2026, 7, 1, 20, 0)])
	assert list(session_kinds(summer)) == [PRE, REGULAR, REGULAR, POST]
	# winter (EST, UTC-5)
	winter = np.array([t(2026, 12, 1, 14, 29), t(2026, 12, 1, 14, 30), t(2026, 12, 1, 21, 0)])
	assert list(session_kinds(winter)) == [PRE, REGULAR, POST]


def test_colors_with_alpha():
	from brackfast_orders.chart import rgba, to_hex
	c = rgba("#18203080")
	assert (round(c.x * 255), round(c.y * 255), round(c.z * 255), round(c.w * 255)) == (0x18, 0x20, 0x30, 0x80)
	assert rgba("#182030").w == 1.0
	assert to_hex(c) == "#18203080" and to_hex(rgba("#182030")) == "#182030"   # opaque: no alpha digits
	assert to_hex([1.0, 0.0, 0.0, 0.5]) == "#FF000080"
	with pytest.raises(ValueError):
		rgba("#12345")


def test_fmt_change():
	from brackfast_orders.chart import fmt_change
	assert fmt_change(105, 100) == "+5.00 (+5.00%)"
	assert fmt_change(99.5, 100) == "-0.50 (-0.50%)"
	assert fmt_change(1500, 1600) == "-100.00 (-6.25%)"
	assert fmt_change(0.1234, 0.13) == "-0.0066 (-5.08%)"



def test_quote_tags_keep_their_order():
	"""Ask, last price, bid within a pixel (BTC/USD): top to bottom ask, last, bid, whatever their prices; other
	tags by price around them."""
	for ask, last, bid in ((81387.25, 81385.0, 81383.75), (81387.25, 81388.0, 81383.75), (81387.25, 81382.0, 81383.75)):
		items = [(100.0, ask, "a", "Ask", "ask"), (101.0, bid, "b", "Bid", "bid"), (100.5, last, "l", "", "last"),
			(140.0, 81380.0, "o", "", ""), (60.0, 81400.0, "t", "", "")]
		assert [t[2] for t in order_tags(items)] == ["t", "a", "l", "b", "o"]


def test_visible_bars_only_those_partly_in_view():
	"""A bar whose candle (i +- 0.35) is outside the x limits does not count for the price / volume range: a big
	volume bar just off the view squashed the visible ones when zoomed in."""
	from brackfast_orders.chart import visible_bars
	assert visible_bars((10.6, 20.2), 100) == slice(11, 21)          # bar 10 ends at 10.35, bar 21 starts at 20.65
	assert visible_bars((10.2, 20.7), 100) == slice(10, 22)          # bar 10 to 10.35, bar 21 from 20.65: in view
	assert visible_bars((10.6, 20.2), 100, 0.5) == slice(11, 21)     # whole slots: bar 10's ends at 10.5
	assert visible_bars((10.4, 20.6), 100, 0.5) == slice(10, 22)
	assert visible_bars((-0.5, 50.0), 30) == slice(0, 30)             # clamped to the bars there are
	assert visible_bars((40.0, 50.0), 30) == slice(30, 30)            # none in view


def test_a_tag_under_the_mouse_belongs_to_its_own_line():
	from types import SimpleNamespace
	from imgui_bundle import imgui
	from brackfast_orders.chart import GRAB
	from brackfast_orders.orderlayer import OrderLayer
	ctx = imgui.create_context()
	try:
		io = imgui.get_io()
		tag = ("tp1", imgui.ImVec2(100, 50), imgui.ImVec2(160, 68))          # TP 1's tag, 18 px high
		chart = SimpleNamespace(_label_owners=[tag, ("tag:Target", imgui.ImVec2(300, 50), imgui.ImVec2(360, 68))],
			_tools_held=set())
		io.mouse_pos = imgui.ImVec2(120, 52)                                  # on the tag, near its top edge
		assert OrderLayer._grab(chart, "tp1") == 22                           # its line: grabbed there, as high as the tag
		assert OrderLayer._grab(chart, "partial") is None                     # a line behind the tag: left out
		chart._tools_held = {"partial"}
		assert OrderLayer._grab(chart, "partial") == GRAB                     # held: keeps its drag
		io.mouse_pos = imgui.ImVec2(320, 60)                                 # a tag without a drag line (planned target)
		assert OrderLayer._grab(chart, "tp1") is None
		io.mouse_pos = imgui.ImVec2(500, 60)                                 # no tag: every line as usual
		assert OrderLayer._grab(chart, "tp1") == GRAB and OrderLayer._grab(chart, "partial") == GRAB
	finally:
		imgui.destroy_context(ctx)


def test_no_attribute_hides_a_method():
	import inspect
	from brackfast_orders.chart import ChartView
	from brackfast_orders.session import Session
	from brackfast_orders.settings import Settings
	chart = ChartView(Session(None), Settings())
	methods = {name for name, _ in inspect.getmembers(ChartView, inspect.isfunction)}
	assert not methods & set(vars(chart)), methods & set(vars(chart))    # (a set named _held hid _held(); 2026-11-27)


def test_no_attribute_declared_twice():
	import collections
	import inspect
	import re
	from brackfast_orders.chart import ChartView
	names = re.findall(r"^\t\tself\.(\w+)\s*:", inspect.getsource(ChartView.__init__), re.M)
	twice = [n for n, k in collections.Counter(names).items() if k > 1]
	assert not twice, twice                          # (a second _tags took the price axis' list; 2026-11-27)
