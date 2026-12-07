"""The order ticket and the "+" menu (ticket.py; Brackfast Charts' docs/orders.md stage 4): the ticket's commands and
its checks, the menu's orders at a price, the widget and its lines drawn in headless frames, the chart's "+" opening
the menu, the app's Order tab."""
from datetime import datetime, timedelta, timezone

import pytest
from imgui_bundle import imgui

from brackfast_gateway.protocol import BarData, SubmitBracket, SubmitOrder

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


def test_a_limit_order_and_a_bracket():
	p = plan_ticket(Ticket(symbol="F", side="buy", type="limit", amount=50, limit=99.5), BID, ASK)
	assert p.ok and p.qty == 50 and not p.marketable
	cmd = p.commands[0]
	assert isinstance(cmd, SubmitOrder) and (cmd.side, cmd.type, cmd.qty, cmd.limit_price, cmd.stop_price) == \
		("buy", "limit", 50, 99.5, None)
	t = Ticket(symbol="F", side="buy", type="limit", amount=50, limit=99.5, tp_on=True, tp=103.0, sl_on=True, sl=98.5)
	p = plan_ticket(t, BID, ASK)
	cmd = p.commands[0]
	assert isinstance(cmd, SubmitBracket) and (cmd.take_profit, cmd.stop_loss, cmd.limit_price) == (103.0, 98.5, 99.5)
	assert p.risk == 50.0 and p.reward == 175.0 and "R:R 3.50" in ticket.summary(t, p)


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


def test_quantity_as_money_or_risk_and_exits_as_distance_or_r():
	t = Ticket(symbol="F", side="buy", type="limit", unit="money", amount=5_000, limit=99.0)
	assert plan_ticket(t, BID, ASK).qty == 50
	t = Ticket(symbol="F", side="buy", type="limit", unit="risk", amount=100, limit=99.0)
	assert plan_ticket(t, BID, ASK).problem == "a quantity by risk needs a stop loss"
	t.sl_on, t.sl, t.sl_unit, t.tp_on, t.tp, t.tp_unit = True, 2.0, "distance", True, 2.5, "r"
	p = plan_ticket(t, BID, ASK)
	assert (p.qty, p.stop_loss, p.take_profit) == (50, 97.0, 104.0)
	t = Ticket(symbol="F", side="sell", type="limit", amount=10, limit=103.0, tp_on=True, tp=3.0, tp_unit="distance",
		sl_on=True, sl=104.0)
	p = plan_ticket(t, BID, ASK)
	assert (p.take_profit, p.stop_loss) == (100.0, 104.0)


def test_the_checks():
	def problem(**kw) -> str:
		return plan_ticket(Ticket(symbol="F", **kw), BID, ASK).problem
	assert problem(type="limit", amount=10) == "a limit price is needed"
	assert problem(type="limit", amount=10, limit=99, tp_on=True, tp=103) == \
		"take profit and stop loss go together (a bracket), or neither"
	assert "above the entry" in problem(type="limit", amount=10, limit=99, tp_on=True, tp=98, sl_on=True, sl=97)
	assert problem(type="limit", amount=0.5, limit=99) == "less than one share"
	assert problem(type="stop", amount=10, stop=102, extended=True) == "extended hours: limit orders only"
	assert problem(type="limit", amount=10, limit=99, extended=True, tif="gtc") == "extended hours: Day orders only"
	p = plan_ticket(Ticket(symbol="F", type="limit", amount=10, limit=99, extended=True), BID, ASK)
	assert p.ok and p.commands[0].extended_hours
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
	view.open(Ticket(symbol="F", side="buy", type="limit", amount=20, limit=99.0, tp_on=True, tp=102, sl_on=True, sl=98))
	_frames(draw, 2)                                                 # every field drawn
	p = view.plan()
	view.submit(view.ticket, p)
	assert view.ticket is None and ticket.LAST_QTY["F"] == 20
	(cmds, text, ask), = sent
	assert isinstance(cmds[0], SubmitBracket) and ask and text.startswith("Buy 20 F Limit 99.00")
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
	view.open(Ticket(symbol="F", side="buy", type="limit", amount=20, limit=99.0, tp_on=True, tp=2.0, tp_unit="r",
		sl_on=True, sl=98.0))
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
			box.extend(((a.x, a.y), (b.x, b.y)) for o, a, b in chart.layer._label_owners_now if o == "level1402")

	_frames(draw, 10)
	assert {"level1401", "level1402", "level1403"} <= owners[0]
	assert view.ticket.sl < 98.0                                     # dragged down: the stop loss's field followed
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
	app.settings.confirm_orders = False
	cmds = plan_ticket(Ticket(symbol="F", type="limit", amount=3, limit=99.0), BID, ASK).commands
	app.chart.trade_request = ("send", cmds, "Buy 3 F Limit 99.00?", "")
	_frames(draw, 2)
	assert [type(c).__name__ for c in sent] == ["SubmitOrder"] and ticket.LAST_QTY["F"] == 3
