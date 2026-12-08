"""The order ticket and the "+" menu (ticket.py; Brackfast Charts' docs/orders.md stage 4): the ticket's commands and
its checks, the menu's orders at a price, the widget and its lines drawn in headless frames, the chart's "+" opening
the menu, the app's Order tab."""
from datetime import datetime, timedelta, timezone

import pytest
from imgui_bundle import imgui

from brackfast_gateway.protocol import BarData, SubmitOrder

from brackfast_orders import ticket
from brackfast_orders.chart import ChartView
from brackfast_orders.settings import Settings
from brackfast_orders.ticket import Ticket, TicketView, menu_items, plan_ticket

from test_orderlayer import _frames, _session

BID, ASK = 101.0, 101.02                         # (the test session's quote for F)


@pytest.fixture(autouse=True)
def fresh_quantities():
	ticket.LAST_QTY.clear()
	yield
	ticket.LAST_QTY.clear()


def test_a_limit_order():
	p = plan_ticket(Ticket(symbol="F", side="buy", type="limit", amount=50, limit=99.5), BID, ASK)
	assert p.ok and p.qty == 50 and not p.marketable
	cmd = p.commands[0]
	assert isinstance(cmd, SubmitOrder) and (cmd.side, cmd.type, cmd.qty, cmd.limit_price, cmd.stop_price) == \
		("buy", "limit", 50, 99.5, None)
	assert ticket.summary(Ticket(symbol="F", amount=50, limit=99.5), p) == "50 shares, value 4,975"
	assert not hasattr(Ticket(symbol="F"), "tp_on")                # no take profit / stop loss: brackets are the panel's


def test_market_stop_and_stop_limit():
	p = plan_ticket(Ticket(symbol="F", side="sell", type="market", amount=10), BID, ASK)
	assert p.ok and p.entry == BID and p.commands[0].type == "market"
	assert plan_ticket(Ticket(symbol="F", type="market", amount=10), None, None).problem.startswith("no price")
	p = plan_ticket(Ticket(symbol="F", side="buy", type="stop", amount=10, stop=102.0), BID, ASK)
	assert p.ok and p.commands[0].stop_price == 102.0
	p = plan_ticket(Ticket(symbol="F", side="buy", type="stop", amount=10, stop=100.0), BID, ASK)
	assert "trigger" in p.problem                                    # a buy stop below the ask: refused
	p = plan_ticket(Ticket(symbol="F", side="buy", type="stop_limit", amount=10, stop=102.0, limit=101.9), BID, ASK)
	assert p.problem == "the limit is below the stop"
	p = plan_ticket(Ticket(symbol="F", side="buy", type="stop_limit", amount=10, stop=102.0, limit=102.1), BID, ASK)
	assert p.ok and (p.commands[0].stop_price, p.commands[0].limit_price) == (102.0, 102.1)


def test_quantity_as_shares_or_money():
	t = Ticket(symbol="F", side="buy", type="limit", unit="money", amount=5_000, limit=99.0)
	p = plan_ticket(t, BID, ASK)
	assert p.qty == 50 and isinstance(p.commands[0], SubmitOrder)
	assert set(ticket.UNITS) == {"shares", "money"}
	assert plan_ticket(Ticket(symbol="F", type="limit", unit="risk", amount=100, limit=99.0), BID, ASK).problem


def test_the_checks():
	def problem(**kw) -> str:
		return plan_ticket(Ticket(symbol="F", **kw), BID, ASK).problem
	assert problem(type="limit", amount=10) == "a limit price is needed"
	assert problem(type="limit", amount=0.5, limit=99) == "less than one share"
	assert problem(type="stop", amount=10, stop=102, extended=True) == "extended hours: limit orders only"
	assert problem(type="limit", amount=10, limit=99, extended=True, tif="gtc") == "extended hours: tif day only"
	p = plan_ticket(Ticket(symbol="F", type="limit", amount=10, limit=99, extended=True), BID, ASK)
	assert p.ok and p.commands[0].extended_hours
	ib = plan_ticket(Ticket(symbol="F", type="stop_limit", amount=10, stop=103, limit=103.5, extended=True, tif="gtc"),
		BID, ASK, "ibkr")                                           # IB: stop limits and GTC too (the broker's rule)
	assert ib.ok and ib.commands[0].extended_hours and ib.commands[0].tif == "gtc"
	assert plan_ticket(Ticket(symbol="F", type="stop", amount=10, stop=103, extended=True), BID, ASK,
		"ibkr").problem == "extended hours: limit and stop limit orders only"
	p = plan_ticket(Ticket(symbol="F", side="buy", type="limit", amount=10, limit=101.5), BID, ASK)
	assert p.ok and "ask" in p.marketable                           # a limit through the market: sent, asked first


def test_the_menus_orders_at_a_price():
	assert menu_items(99.0, BID, ASK) == [("buy", "limit"), ("sell", "stop")]
	assert menu_items(103.0, BID, ASK) == [("buy", "stop"), ("sell", "limit")]
	assert len(menu_items(99.0, None, None)) == 4
	settings = Settings()
	t = ticket.ticket_at("F", "sell", "stop", 99.004, settings)
	assert (t.stop, t.limit, t.amount) == (99.0, None, 100)
	ticket.remember([SubmitOrder(id="x", symbol="F", side="buy", qty=37, type="limit", limit_price=1)])
	assert ticket.ticket_at("F", "buy", "limit", 99, settings).amount == 37 and ticket.qty_for("G", settings) == 100


def test_the_widget_sends_through_the_programs_confirmation_and_closes():
	s = _session()
	settings = Settings()
	sent: list = []
	view = TicketView(s, settings, lambda cmds, text, ask: sent.append((cmds, text, ask)))

	def draw(frame: int) -> None:
		with s.lock:
			view.draw("F")

	_frames(draw, 2)                                                 # nothing open: the hint and New ticket
	view.open(Ticket(symbol="F", side="buy", type="limit", amount=20, limit=99.0))
	_frames(draw, 2)                                                 # every field drawn
	p = view.plan()
	view.submit(view.ticket, p)
	assert view.ticket is None and ticket.LAST_QTY["F"] == 20
	(cmds, text, ask), = sent
	assert isinstance(cmds[0], SubmitOrder) and ask and text.startswith("Buy 20 F Limit 99.00")
	settings.confirm_orders = False
	view.open(Ticket(symbol="F", type="limit", amount=5, limit=99.0))
	view.submit(view.ticket, view.plan())
	assert sent[-1][2] is False
	view.open(Ticket(symbol="F", side="sell", type="limit", amount=5, limit=100.5))    # through the bid: always asked
	view.submit(view.ticket, view.plan())
	assert sent[-1][2] is True


def _chart(settings: Settings) -> tuple:
	s = _session()
	chart = ChartView(s, settings)
	chart.show("F", "5m")
	t0 = datetime.now(timezone.utc) - timedelta(minutes=5 * 60)
	chart.series.set_history([BarData(t0 + timedelta(minutes=5 * i), 100.0, 102.0, 98.0, 101.0, 1000.0) for i in range(60)],
		datetime.now(timezone.utc))
	return s, chart


def test_the_tickets_lines_on_the_chart_and_a_drag_changes_its_field():
	settings = Settings()
	s, chart = _chart(settings)
	view = TicketView(s, settings, lambda *a: None)
	chart.layer.ticket = view
	view.open(Ticket(symbol="F", side="buy", type="stop_limit", amount=20, stop=103.0, limit=103.5))
	box: list = []
	owners: list[set[str]] = []

	def draw(frame: int) -> None:
		io = imgui.get_io()
		if box:
			(x0, y0), (x1, y1) = box[0]
			io.add_mouse_pos_event((x0 + x1) / 2, (y0 + y1) / 2 + (30 if frame >= 6 else 0))
			io.add_mouse_button_event(0, 4 <= frame < 8)
		with s.lock:
			chart.draw(imgui.ImVec2(1000, 600))
		owners.append({o for o, _a, _b in chart.layer._label_owners_now})
		if not box:
			box.extend(((a.x, a.y), (b.x, b.y)) for o, a, b in chart.layer._label_owners_now if o == "level1401")

	_frames(draw, 10)
	assert {"level1400", "level1401"} <= owners[0] and not {"level1402", "level1403"} & owners[0]
	assert view.ticket.limit < 103.5 and view.ticket.stop == 103.0   # dragged down: the limit's field followed
	assert view.ticket.limit in chart.layer.y_levels() and view.ticket.limit in ticket.ticket_prices(view, "F")


def test_the_plus_opens_the_menu_and_its_first_item_is_the_charts_request(monkeypatch):
	settings = Settings()
	s, chart = _chart(settings)
	at: list = []
	labels: list[str] = []
	pick: list = []                              # set: the menu's first item counts as clicked (as a click would)
	real_item = imgui.menu_item

	def item(label, *a, **k):
		labels.append(label)
		r = real_item(label, *a, **k)
		if pick and label.startswith("Buy") and not pick[0]:
			pick[0] = True
			return (True, r[1])
		return r

	def draw(frame: int) -> None:
		io = imgui.get_io()
		if chart.plot_rect is not None and not at:
			pos, size = chart.plot_rect
			at.append((pos.x + size.x - 8, pos.y + size.y * 0.9))    # low in the pane: below the market
		if at:
			io.add_mouse_pos_event(*at[0])
			io.add_mouse_button_event(0, frame == 3)
		if frame == 6:
			pick.append(False)
		with s.lock:
			chart.draw(imgui.ImVec2(1000, 600))

	monkeypatch.setattr(imgui, "menu_item", item)
	_frames(draw, 8)
	price = chart.trade_request and chart.trade_request[1][0].limit_price
	assert any(label.startswith("Buy 100 @") and "Limit" in label for label in labels)
	assert any(label.startswith("Sell 100 @") and "Stop" in label for label in labels)
	kind, cmds, text, marketable = chart.trade_request
	assert kind == "send" and cmds[0].side == "buy" and cmds[0].type == "limit" and price < BID and not marketable
	assert text.startswith("Buy 100 F Limit")


def test_the_apps_order_tab_opens_with_a_ticket(monkeypatch):
	from brackfast_orders.app import BrackfastApp
	s = _session()
	app = BrackfastApp(s, Settings())
	monkeypatch.setattr("brackfast_orders.settings.save", lambda *a: None)
	app.chart.show("F", "5m")
	app.chart.trade_request = ("ticket", ticket.ticket_at("F", "buy", "limit", 99.0, app.settings))
	tabs: list = []

	def draw(frame: int) -> None:
		with s.lock:
			app._trade_request()
			app._panel_tabs()
		tabs.append(app.panel_tab)

	_frames(draw, 3)
	assert app.ticket.ticket is not None and tabs[-1] == "order"
	sent: list = []
	monkeypatch.setattr(s, "send", sent.append)
	app.settings.confirm_menu = False                     # (the "+" menu's own setting)
	cmds = plan_ticket(Ticket(symbol="F", type="limit", amount=3, limit=99.0), BID, ASK).commands
	app.chart.trade_request = ("send", cmds, "Buy 3 F Limit 99.00?", "")
	_frames(draw, 2)
	assert [type(c).__name__ for c in sent] == ["SubmitOrder"] and ticket.LAST_QTY["F"] == 3


def test_the_ticket_and_the_plus_menu_confirm_apart():
	"""Two settings since 2026-12-08; an older file's single confirm_orders counts for both."""
	import msgspec
	from brackfast_orders.settings import OrderSettings
	s = OrderSettings(confirm_orders=False, confirm_menu=True)
	assert not s.confirm_orders and s.confirm_menu
	old = msgspec.json.decode(b'{"confirm_orders": false}', type=OrderSettings)
	assert old.confirm_orders is False and old.confirm_menu is False
	assert OrderSettings().confirm_menu is True


def test_buy_to_sell_changes_the_type_and_keeps_the_price():
	from brackfast_orders.ticket import set_side, set_type
	t = Ticket(symbol="F", side="buy", type="stop", stop=105.0)        # the "+" above the market: a buy stop
	set_side(t, "sell", BID, ASK)
	assert (t.side, t.type, t.limit) == ("sell", "limit", 105.0)      # a sell limit at the same price
	set_side(t, "buy", BID, ASK)
	assert (t.type, t.stop) == ("stop", 105.0)
	below = Ticket(symbol="F", side="buy", type="limit", limit=95.0)  # below it: a buy limit <-> a sell stop
	set_side(below, "sell", BID, ASK)
	assert (below.type, below.stop) == ("stop", 95.0)
	odd = Ticket(symbol="F", side="sell", type="stop", stop=95.0)     # a sell stop below: buy -> a limit below
	set_side(odd, "buy", None, None)                                  # no quote: swapped all the same
	assert (odd.type, odd.limit) == ("limit", 95.0)
	market = Ticket(symbol="F", type="market")
	set_side(market, "sell", BID, ASK)
	assert market.type == "market"
	both = Ticket(symbol="F", side="buy", type="stop_limit", stop=105.0, limit=105.2)
	set_side(both, "sell", BID, ASK)
	assert both.type == "stop_limit"                                  # kept: its two prices are the user's
	hand = Ticket(symbol="F", side="sell", type="stop", stop=105.0)   # Limit picked by hand: the price kept, not 0
	set_type(hand, "limit")
	assert hand.limit == 105.0
	set_type(hand, "stop_limit")
	assert (hand.stop, hand.limit) == (105.0, 105.0)


def test_a_click_on_sell_in_the_widget_turns_a_buy_stop_into_a_sell_limit():
	s = _session()
	view = TicketView(s, Settings(), lambda *a: None)
	view.open(Ticket(symbol="F", side="buy", type="stop", amount=10, stop=105.0))
	at: list = []
	real = ticket.button

	def btn(label, *a, **k):
		r = real(label, *a, **k)
		if label.startswith("Sell##") and not at:
			lo, hi = imgui.get_item_rect_min(), imgui.get_item_rect_max()
			at.append(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2))
		return r

	def draw(frame: int) -> None:
		io = imgui.get_io()
		if at:
			io.add_mouse_pos_event(*at[0])
			io.add_mouse_button_event(0, frame == 3)
		with s.lock:
			view.draw("F")

	ticket.button = btn
	try:
		_frames(draw, 6)
	finally:
		ticket.button = real
	t = view.ticket
	assert (t.side, t.type, t.limit) == ("sell", "limit", 105.0)


def test_fit_type_flips_a_limit_or_stop_that_would_act_at_once():
	from brackfast_orders.ticket import fit_type
	t = Ticket(symbol="F", side="buy", type="limit", amount=10, limit=102.0)
	fit_type(t, BID, ASK)
	assert t.type == "stop" and t.stop == 102.0                     # a buy limit above the market: a buy stop
	t.stop = 100.0
	fit_type(t, BID, ASK)
	assert t.type == "limit" and t.limit == 100.0                   # a buy stop below it: a buy limit
	s = Ticket(symbol="F", side="sell", type="limit", amount=10, limit=100.0)
	fit_type(s, BID, ASK)
	assert s.type == "stop" and s.stop == 100.0
	fit_type(s, BID, ASK)
	assert s.type == "stop"                                         # not acting at once: kept
	both = Ticket(symbol="F", side="buy", type="stop_limit", amount=10, stop=100.0, limit=100.5)
	fit_type(both, BID, ASK)
	assert both.type == "stop_limit"
	quiet = Ticket(symbol="F", side="buy", type="limit", amount=10, limit=102.0)
	fit_type(quiet, None, None)
	assert quiet.type == "limit"                                    # no quote: as it is


def test_a_buy_limit_line_dropped_above_the_market_becomes_a_buy_stop():
	settings = Settings()
	s, chart = _chart(settings)
	view = TicketView(s, settings, lambda *a: None)
	chart.layer.ticket = view
	view.open(Ticket(symbol="F", side="buy", type="limit", amount=20, limit=100.0))
	box: list = []
	seen: list[tuple[str, float | None]] = []

	def draw(frame: int) -> None:
		io = imgui.get_io()
		if box:
			(x0, y0), (x1, y1) = box[0]
			io.add_mouse_pos_event((x0 + x1) / 2, (y0 + y1) / 2 - (200 if frame >= 6 else 0))
			io.add_mouse_button_event(0, 4 <= frame < 9)
		with s.lock:
			chart.draw(imgui.ImVec2(1000, 600))
		seen.append((view.ticket.type, ticket.price_of(view.ticket)))
		if not box:
			box.extend(((a.x, a.y), (b.x, b.y)) for o, a, b in chart.layer._label_owners_now if o == "level1401")

	_frames(draw, 12)
	held = seen[7]
	assert held[0] == "limit" and held[1] > ASK                     # above the market while held: still a limit
	assert view.ticket.type == "stop" and view.ticket.stop == held[1]   # dropped there: a buy stop at that price


def test_a_typed_price_across_the_market_flips_the_type(monkeypatch):
	settings = Settings()
	s = _session()
	view = TicketView(s, settings, lambda *a: None)
	view.open(Ticket(symbol="F", side="sell", type="stop", amount=20, stop=100.0))
	monkeypatch.setattr(ticket.imgui, "input_float", lambda label, v, *a: (label.startswith("Stop"), 103.0)
		if label.startswith("Stop") else (False, v))
	monkeypatch.setattr(ticket.imgui, "is_item_deactivated_after_edit", lambda: True)

	def draw(frame: int) -> None:
		imgui.begin("t")
		with s.lock:
			view.draw("F")
		imgui.end()

	_frames(draw, 1)
	assert view.ticket.type == "limit" and view.ticket.limit == 103.0  # a sell stop above the market: a sell limit
