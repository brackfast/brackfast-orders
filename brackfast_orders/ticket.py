"""Conventional orders (Brackfast Charts' docs/orders.md, stage 4): TradingView's order ticket and the "+" menu at a
price, shared by Brackfast Orders and Brackfast Charts.

- ``Ticket``: what the ticket holds (side, type, quantity as shares or money, prices, TIF, extended hours): a
  simple order, no take profit or stop loss (asked for 2026-12-08; brackets are the Bracket panel's);
  ``plan_ticket`` turns it into the protocol's ``SubmitOrder`` or says why it cannot be sent.
- ``menu_items``: the "+" menu's orders at a price (below the market a buy limit and a sell stop, above it a buy stop
  and a sell limit); ``trade_menu`` draws them in an open popup or menu.
- ``TicketView``: the ticket as a widget (Brackfast Orders' panel tab "Order", Brackfast Charts' too); its prices as
  lines on the chart through the order layer (``OrderLayer.ticket``), draggable.

Sending goes through the program's own confirmation (Brackfast Orders' panel, Charts' OrderDialogs): ``send(cmds,
text, ask)``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable

from imgui_bundle import imgui

from brackfast_gateway.protocol import SubmitBracket, SubmitOrder, extended_hours_problem   # (a bracket: remember)

from . import bracket
from .chart import BUY, SELL, fmt_price
from .look import button
from .panel import GREY, WARN

TYPES = {"market": "Market", "limit": "Limit", "stop": "Stop", "stop_limit": "Stop Limit"}
UNITS = {"shares": "Shares", "money": "$ Value"}
TIFS = ("day", "gtc")
LAST_QTY: dict[str, int] = {}                  # symbol -> the last quantity sent from a ticket / the menu (this run)

FIELD_W = 110.0


@dataclass
class Ticket:
	symbol: str
	side: str = "buy"
	type: str = "limit"                         # TYPES
	unit: str = "shares"                        # UNITS: what ``amount`` is
	amount: float = 100.0
	limit: float | None = None
	stop: float | None = None
	tif: str = "day"
	extended: bool = False                      # also outside 9:30 - 16:00: the broker's types / TIFs (EXTENDED_HOURS)


@dataclass
class TicketPlan:
	commands: list = field(default_factory=list)
	qty: int = 0
	entry: float | None = None                  # the entry's price (a market order: the ask / bid now)
	problem: str = ""                           # why it cannot be sent ("": it can)
	marketable: str = ""                        # a limit / stop that fills or triggers at once: always asked first

	@property
	def ok(self) -> bool:
		return not self.problem and bool(self.commands)

	@property
	def value(self) -> float:
		return self.qty * (self.entry or 0.0)

def qty_for(symbol: str, settings: Any) -> int:
	"""The quantity a new ticket / the menu starts with: the last one sent for the symbol, else the settings'."""
	return LAST_QTY.get(symbol) or int(getattr(settings, "default_qty", 100) or 100)


def market_of(side: str, bid: float | None, ask: float | None) -> float | None:
	"""Where a market order of ``side`` fills: the ask for a buy, the bid for a sell."""
	p = ask if side == "buy" else bid
	return p if p and p > 0 else None


def entry_of(t: Ticket, bid: float | None, ask: float | None) -> float | None:
	if t.type == "market":
		return market_of(t.side, bid, ask)
	if t.type == "limit":
		return t.limit
	return t.stop                               # stop / stop limit: where it triggers


def describe(t: Ticket, qty: int, entry: float | None) -> str:
	""""Buy 100 AAPL Limit 187.50"."""
	kind = TYPES[t.type]
	price = {"limit": t.limit, "stop": t.stop}.get(t.type)
	if t.type == "stop_limit":
		text = f"{kind} {fmt_price(t.stop or 0)} / {fmt_price(t.limit or 0)}"
	elif price:
		text = f"{kind} {fmt_price(price)}"
	else:
		text = kind
	return f"{'Buy' if t.side == 'buy' else 'Sell'} {qty} {t.symbol} {text}"


def plan_ticket(t: Ticket, bid: float | None, ask: float | None, broker: str = "") -> TicketPlan:
	"""What the ticket sends at the current bid / ask: its commands, or why not (``problem``). ``broker``: the
	gateway's (``Welcome.broker``), whose rule says which orders may trade in the extended hours."""
	p = TicketPlan()
	if not t.symbol:
		p.problem = "no symbol"
		return p
	for name, needed in (("limit", t.type in ("limit", "stop_limit")), ("stop", t.type in ("stop", "stop_limit"))):
		value = getattr(t, name)
		if needed and not (value and value > 0):
			p.problem = f"a {name} price is needed"
			return p
	limit = bracket.round_price(t.limit) if t.type in ("limit", "stop_limit") and t.limit else None
	stop = bracket.round_price(t.stop) if t.type in ("stop", "stop_limit") and t.stop else None
	if t.type == "stop_limit" and limit is not None and stop is not None:
		if (t.side == "buy" and limit < stop) or (t.side == "sell" and limit > stop):
			p.problem = "the limit is " + ("below" if t.side == "buy" else "above") + " the stop"
			return p
	p.entry = entry = entry_of(t, bid, ask)
	if entry is None:
		p.problem = "no price for a market order yet"
		return p
	if t.unit == "shares":
		qty = math.floor(t.amount + 1e-9)
	elif t.unit == "money":
		qty = math.floor(t.amount / entry + 1e-9)
	else:
		p.problem = f"a quantity as {t.unit!r} is not offered"
		return p
	p.qty = qty
	if qty < 1:
		p.problem = "less than one share"
		return p
	if t.extended:
		why = extended_hours_problem(broker, t.type, t.tif)
		if why:
			p.problem = why
			return p
	if t.type in ("limit", "stop", "stop_limit"):
		price = stop if t.type in ("stop", "stop_limit") else limit
		p.marketable = bracket.triggers_now(t.side, "stop" if t.type == "stop_limit" else t.type, price, bid, ask)
		if p.marketable and t.type != "limit":    # a stop already through the market triggers at once: a market
			p.problem = f"the stop is {p.marketable}"   # order in disguise (TradingView refuses it too)
			return p
	p.commands = [SubmitOrder(id=bracket.new_id(), symbol=t.symbol, side=t.side, qty=float(qty), type=t.type,
		limit_price=limit, stop_price=stop, tif=t.tif, extended_hours=t.extended)]
	return p


def summary(t: Ticket, p: TicketPlan) -> str:
	"""The ticket's line under Send: shares and value."""
	return f"{p.qty} shares, value {p.value:,.0f}"


def menu_items(price: float, bid: float | None, ask: float | None) -> list[tuple[str, str]]:
	"""(side, type) the "+" menu offers at ``price``: those that would not fill or trigger at once (below the market a
	buy limit and a sell stop, above it a buy stop and a sell limit). No quote: all four."""
	out = []
	for side, kind in (("buy", "limit"), ("sell", "stop"), ("buy", "stop"), ("sell", "limit")):
		if not bracket.triggers_now(side, kind, price, bid, ask):
			out.append((side, kind))
	return out


def ticket_at(symbol: str, side: str, kind: str, price: float | None, settings: Any) -> Ticket:
	"""A ticket for ``symbol`` with that order at ``price`` (the menu's click), the quantity ``qty_for``'s."""
	t = Ticket(symbol=symbol, side=side, type=kind, amount=float(qty_for(symbol, settings)),
		tif=getattr(settings, "tif", "day") if getattr(settings, "tif", "day") in TIFS else "day")
	if price:
		if kind in ("limit", "stop_limit"):
			t.limit = bracket.round_price(price)
		if kind in ("stop", "stop_limit"):
			t.stop = bracket.round_price(price)
	return t


def price_of(t: Ticket) -> float | None:
	"""The ticket's order price: a stop's stop (a stop limit's too), a limit's limit; a market order none."""
	if t.type in ("stop", "stop_limit"):
		return t.stop
	return t.limit if t.type == "limit" else None


def set_type(t: Ticket, kind: str) -> None:
	"""Another type, the price kept (asked for 2026-12-08: Limit picked by hand after Stop left the limit at 0): the
	new type's price is the old one's (a stop limit: its stop, and its limit where it has none yet). From or to market:
	the fields stay as they are."""
	p = price_of(t)
	t.type = kind
	if p is None:
		return
	if kind == "limit":
		t.limit = p
	elif kind == "stop":
		t.stop = p
	elif kind == "stop_limit":
		t.stop, t.limit = p, t.limit or p


def set_side(t: Ticket, side: str, bid: float | None, ask: float | None) -> None:
	"""Buy <-> Sell (asked for 2026-12-08): a limit or a stop becomes the other where the price would fill or trigger at
	once on the new side (above the market a buy stop is a sell limit, below it a buy limit a sell stop); its price
	kept. Without a quote: swapped (the ticket was opened as the "+" menu's order that would not act at once). A
	stop limit and a market order keep their type."""
	if side == t.side:
		return
	t.side = side
	quoted = (bid is not None and bid > 0) or (ask is not None and ask > 0)
	if quoted:
		fit_type(t, bid, ask)
	elif t.type in ("limit", "stop") and price_of(t) is not None:
		set_type(t, "stop" if t.type == "limit" else "limit")


def fit_type(t: Ticket, bid: float | None, ask: float | None) -> None:
	"""A limit becomes a stop or a stop a limit where its price would fill or trigger at once and the other would not
	(a buy limit above the market is a buy stop; asked for 2026-12-08): after Buy <-> Sell, a ticket line dropped
	across the market, a price typed. Its price kept. A stop limit, a market order and no quote: as they are."""
	p = price_of(t)
	if t.type not in ("limit", "stop") or p is None:
		return
	other = "stop" if t.type == "limit" else "limit"
	if bracket.triggers_now(t.side, t.type, p, bid, ask) and not bracket.triggers_now(t.side, other, p, bid, ask):
		set_type(t, other)


def menu_label(side: str, kind: str, qty: int, price: float | None) -> str:
	at = f" @ {fmt_price(price)}" if price else ""
	return f"{'Buy' if side == 'buy' else 'Sell'} {qty}{at} {TYPES[kind]}"


def trade_menu(session: Any, settings: Any, symbol: str, price: float, *, market: bool = False) -> tuple | None:
	"""The "+" menu's items, drawn inside an open popup / menu: "Buy 100 @ 187.50 Limit" ..., with ``market`` also
	"Buy 100 Market" / "Sell 100 Market", then "Order ticket ...". A click: ("send", cmds, text, marketable) for an
	order sent as it is, ("ticket", Ticket) for the ticket; None: nothing clicked."""
	bid, ask = session.price(symbol, "sell"), session.price(symbol, "buy")
	qty = qty_for(symbol, settings)
	price = bracket.round_price(price)
	choices = [(side, kind, price) for side, kind in menu_items(price, bid, ask)]
	if market:
		choices += [("buy", "market", None), ("sell", "market", None)]
	result = None
	for side, kind, at in choices:
		color = BUY if side == "buy" else SELL
		imgui.push_style_color(imgui.Col_.text, color)
		clicked = imgui.menu_item(menu_label(side, kind, qty, at) + f"##trade-{side}-{kind}", "", False)[0]
		imgui.pop_style_color()
		if clicked:
			t = ticket_at(symbol, side, kind, at, settings)
			p = plan_ticket(t, bid, ask)
			result = ("send", p.commands, describe(t, p.qty, p.entry) + "?", p.marketable) if p.ok else ("ticket", t)
	imgui.separator()
	if imgui.menu_item("Order ticket ...##trade-ticket", "", False)[0]:
		side, kind = choices[0][:2] if choices else ("buy", "limit")
		result = ("ticket", ticket_at(symbol, side, kind, price, settings))
	return result


def remember(cmds: list) -> None:
	"""The quantity of orders sent from a ticket / the menu: the next ticket for the symbol starts with it."""
	for cmd in cmds:
		if isinstance(cmd, (SubmitOrder, SubmitBracket)):
			LAST_QTY[cmd.symbol] = int(cmd.qty)


def plus_box(dl: imgui.ImDrawList, right: float, y: float, color: int, fill: int) -> tuple[imgui.ImVec2, imgui.ImVec2]:
	"""TradingView's "+" at the price axis: a small box whose right edge is at ``right``, centered on ``y``; its
	corners."""
	s = round(imgui.get_text_line_height())
	p0, p1 = imgui.ImVec2(right - s, round(y - s / 2)), imgui.ImVec2(right, round(y - s / 2) + s)
	dl.add_rect_filled(p0, p1, fill, 2.0)
	dl.add_rect(p0, p1, color, 2.0)
	c = imgui.ImVec2((p0.x + p1.x) / 2, (p0.y + p1.y) / 2)
	arm = s * 0.28
	dl.add_line(imgui.ImVec2(c.x - arm, c.y), imgui.ImVec2(c.x + arm, c.y), color, 1.5)
	dl.add_line(imgui.ImVec2(c.x, c.y - arm), imgui.ImVec2(c.x, c.y + arm), color, 1.5)
	return p0, p1


class TicketView:
	"""The ticket as a widget: ``draw`` its fields, Send. ``send(cmds, text, ask)`` is the program's confirmation;
	``ticket`` None: nothing open (``draw`` says how to open one)."""

	def __init__(self, session: Any, settings: Any, send: Callable[[list, str, bool], None]) -> None:
		self.session = session
		self.settings = settings
		self.send = send
		self.ticket: Ticket | None = None
		self.opened = False                         # opened this frame (the program shows its tab)
		self.held: dict[int, set[str]] = {}         # per chart's layer (id): its lines held last frame (draw_lines)
		self.typed = False                          # a price field typed and left this frame (draw)

	def open(self, t: Ticket) -> None:
		self.ticket = t
		self.opened = True

	def close(self) -> None:
		self.ticket = None

	def plan(self) -> TicketPlan | None:
		t = self.ticket
		if t is None:
			return None
		return plan_ticket(t, *self.quote(), self.broker())

	def broker(self) -> str:
		"""The connected gateway's broker ("alpaca", "ibkr"; "" before the welcome: Alpaca's rule)."""
		welcome = getattr(self.session, "welcome", None)
		return welcome.broker if welcome is not None else ""

	def follow(self, symbol: str) -> None:
		"""The panel's symbol changed: an open ticket goes to the new symbol, its prices cleared (they were the old
		one's)."""
		t = self.ticket
		if t is not None and symbol and t.symbol != symbol:
			t.symbol, t.limit, t.stop = symbol, None, None
			t.amount = float(qty_for(symbol, self.settings)) if t.unit == "shares" else t.amount

	def draw(self, symbol: str = "") -> None:
		t = self.ticket
		if t is None:
			imgui.push_text_wrap_pos(0.0)
			imgui.text_colored(GREY, "No order ticket open. The \"+\" at the chart's price axis, or "
				+ ("the chart's right-click menu, " if symbol else "") + "opens one at a price.")
			imgui.pop_text_wrap_pos()
			if symbol and button("New ticket"):
				q = self.session.quotes.get(symbol)
				self.open(ticket_at(symbol, "buy", "limit", q.bid if q is not None and q.bid > 0 else None, self.settings))
			return
		imgui.text(f"Order {t.symbol}")
		imgui.same_line()
		x = imgui.get_cursor_pos_x() + imgui.get_content_region_avail().x - imgui.get_text_line_height()
		imgui.set_cursor_pos_x(x)
		from .app import _x_button                   # (the square x of the position and order rows, asked for 2026-12-08)
		if _x_button("ticket-close"):
			self.close()
			return
		if imgui.is_item_hovered():
			imgui.set_tooltip("Close the ticket (nothing is sent)")
		imgui.separator()
		w = (imgui.get_content_region_avail().x - imgui.get_style().item_spacing.x) / 2
		for side, label, color in (("buy", "Buy", BUY), ("sell", "Sell", SELL)):
			on = t.side == side
			c = color if on else imgui.ImVec4(color.x * 0.35, color.y * 0.35, color.z * 0.35, 1.0)
			imgui.push_style_color(imgui.Col_.button, c)
			imgui.push_style_color(imgui.Col_.button_hovered, color)
			imgui.push_style_color(imgui.Col_.button_active, color)
			imgui.push_style_color(imgui.Col_.text, imgui.ImVec4(1, 1, 1, 1))
			if button(f"{label}##ticket-side", imgui.ImVec2(w, 0)):
				set_side(t, side, *self.quote())
			imgui.pop_style_color(4)
			if side == "buy":
				imgui.same_line()
		self._combo("Type", "type", TYPES)
		imgui.set_next_item_width(FIELD_W)
		fmt = "%.0f" if t.unit == "shares" else "%.2f"
		changed, value = imgui.input_float("##ticket-amount", t.amount, 0.0, 0.0, fmt)
		if changed:
			t.amount = max(0.0, value)
		imgui.same_line()
		self._combo("", "unit", UNITS, width=imgui.get_content_region_avail().x)
		self.typed = False
		if t.type in ("stop", "stop_limit"):
			t.stop = self._price("Stop price", t.stop)
		if t.type in ("limit", "stop_limit"):
			t.limit = self._price("Limit price", t.limit)
		if self.typed:
			fit_type(t, *self.quote())
		imgui.separator()
		imgui.set_next_item_width(FIELD_W)
		i = TIFS.index(t.tif) if t.tif in TIFS else 0
		changed, i = imgui.combo("Time in Force##ticket", i, [v.upper() for v in TIFS])
		if changed:
			t.tif = TIFS[i]
		why = extended_hours_problem(self.broker(), t.type, t.tif)    # (the broker's rule: Alpaca limit / Day, IB
		possible = not why                                             # limit and stop limit, Day or GTC)
		imgui.begin_disabled(not possible)
		_, on = imgui.checkbox("Extended hours##ticket", t.extended and possible)
		imgui.end_disabled()
		t.extended = on and possible
		if imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled):
			imgui.set_tooltip("Also outside 9:30 - 16:00 New York" if possible
				else why[0].upper() + why[1:] + " (the broker's rule)")
		p = self.plan()
		imgui.separator()
		ready = self.session.ready
		blocked = getattr(self.session, "open_blocked", "") if ready else ""
		label = describe(t, p.qty, p.entry) if p is not None else "Send"
		color = BUY if t.side == "buy" else SELL
		imgui.push_style_color(imgui.Col_.button, color)
		imgui.push_style_color(imgui.Col_.text, imgui.ImVec4(1, 1, 1, 1))
		imgui.begin_disabled(not (p is not None and p.ok and ready and not blocked))
		clicked = button(f"{label}##ticket-send", imgui.ImVec2(imgui.get_content_region_avail().x,
			imgui.get_frame_height() * 1.5))
		imgui.end_disabled()
		imgui.pop_style_color(2)
		imgui.push_text_wrap_pos(0.0)
		why = ("not connected to the gateway" if not ready else blocked) or (p.problem if p is not None else "")
		if why:
			imgui.text_colored(WARN, why)
		elif p is not None:
			imgui.text_colored(GREY, summary(t, p))
			if p.marketable:
				imgui.text_colored(WARN, f"The limit is {p.marketable}.")
		imgui.pop_text_wrap_pos()
		if clicked and p is not None and p.ok:
			self.submit(t, p)

	def lines(self, layer: Any) -> None:
		"""Its prices as lines in ``layer``'s plot (``OrderLayer.draw`` calls it): ``draw_lines``."""
		draw_lines(layer, self)

	def prices(self, symbol: str) -> list[float]:
		return ticket_prices(self, symbol)

	def submit(self, t: Ticket, p: TicketPlan) -> None:
		"""Send (through the program's confirmation): asked first as ``confirm_orders`` says, a marketable limit
		always; the ticket closes, its lines go (the orders' own lines take over)."""
		ask = bool(getattr(self.settings, "confirm_orders", True)) or bool(p.marketable)
		text = describe(t, p.qty, p.entry)
		if p.marketable:
			text += f"\nThe limit is {p.marketable}."
		remember(p.commands)
		self.send(p.commands, text + "?", ask)
		self.close()

	def _combo(self, label: str, name: str, choices: dict[str, str], width: float = FIELD_W) -> None:
		t = self.ticket
		imgui.set_next_item_width(width)
		keys = list(choices)
		current = getattr(t, name)
		i = keys.index(current) if current in keys else 0
		changed, i = imgui.combo(f"{label}##ticket-{name}", i, list(choices.values()))
		if changed and name == "type":
			set_type(t, keys[i])                     # (its price kept)
		elif changed:
			setattr(t, name, keys[i])

	def _price(self, label: str, value: float | None) -> float | None:
		imgui.set_next_item_width(FIELD_W)
		changed, v = imgui.input_float(f"{label}##ticket", value or 0.0, 0.0, 0.0, "%.2f")
		if imgui.is_item_deactivated_after_edit():     # typed and left: a limit / stop across the market flips
			self.typed = True
		return (bracket.round_price(v) if v > 0 else None) if changed else value

	def quote(self) -> tuple[float | None, float | None]:
		"""(bid, ask) of the ticket's symbol, the last close where there is no quote (``Session.price``)."""
		t = self.ticket
		return self.session.price(t.symbol, "sell"), self.session.price(t.symbol, "buy")

def draw_lines(layer: Any, view: TicketView) -> None:
	"""The open ticket's prices as lines in the order layer's plot (dashed, the planned entry's color): its stop and /
	or limit; dragged (with trading on), each changes its field. Called by ``OrderLayer.draw``."""
	t = view.ticket
	if t is None or t.symbol != layer.symbol:
		return
	p = view.plan()
	qty = p.qty if p is not None and p.qty else int(t.amount) if t.unit == "shares" else 0
	verb = "Buy" if t.side == "buy" else "Sell"
	name = "plan_entry"
	if t.type in ("stop", "stop_limit") and t.stop:
		layer.hline(t.stop, layer._plan_line(name), label=f"{verb} Stop {qty}", label_fill=layer._dark(name),
			label_right=230, owner="level1400")
		t.stop = layer._drag_level(1400, t.stop)
	if t.type in ("limit", "stop_limit") and t.limit:
		label = f"{verb} Limit {qty}" if t.type == "limit" else f"Limit {qty}"
		layer.hline(t.limit, layer._plan_line(name), label=label, label_fill=layer._dark(name), label_right=230,
			owner="level1401")
		t.limit = layer._drag_level(1401, t.limit)
	held = {k for k in ("level1400", "level1401") if k in layer._tools_held_now}
	if view.held.get(id(layer)) and not held:        # let go: across the market a limit / stop flips (fit_type)
		fit_type(t, *view.quote())
	if held:
		view.held[id(layer)] = held
	else:
		view.held.pop(id(layer), None)
def ticket_prices(view: TicketView | None, symbol: str) -> list[float]:
	"""The open ticket's prices for ``symbol`` (the price axis keeps them in view)."""
	t = view.ticket if view is not None else None
	if t is None or t.symbol != symbol:
		return []
	return [v for v in (t.limit, t.stop) if v]
