"""Conventional orders (Brackfast Charts' docs/orders.md, stage 4): TradingView's order ticket and the "+" menu at a
price, shared by Brackfast Orders and Brackfast Charts.

- ``Ticket``: what the ticket holds (side, type, quantity as shares / money / risk, prices, take profit and stop
  loss, TIF, extended hours); ``plan_ticket`` turns it into the protocol's commands (a ``SubmitOrder``, or a
  ``SubmitBracket`` with both exits) or says why it cannot be sent.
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

from brackfast_gateway.protocol import SubmitBracket, SubmitOrder

from . import bracket
from .chart import BUY, SELL, fmt_price
from .look import button
from .panel import GREY, WARN

TYPES = {"market": "Market", "limit": "Limit", "stop": "Stop", "stop_limit": "Stop Limit"}
UNITS = {"shares": "Shares", "money": "$ Value", "risk": "$ Risk"}
EXIT_UNITS = {"price": "Price", "distance": "Distance", "r": "R"}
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
	tp_on: bool = False
	tp: float = 0.0                             # in ``tp_unit``: a price, a distance from the entry, or R
	tp_unit: str = "price"
	sl_on: bool = False
	sl: float = 0.0                             # in ``sl_unit``: a price or a distance from the entry
	sl_unit: str = "price"
	tif: str = "day"
	extended: bool = False                      # limit orders with Day only, no bracket (the protocol, Alpaca)


@dataclass
class TicketPlan:
	commands: list = field(default_factory=list)
	qty: int = 0
	entry: float | None = None                  # the entry's price (a market order: the ask / bid now)
	take_profit: float | None = None
	stop_loss: float | None = None
	problem: str = ""                           # why it cannot be sent ("": it can)
	marketable: str = ""                        # a limit / stop that fills or triggers at once: always asked first

	@property
	def ok(self) -> bool:
		return not self.problem and bool(self.commands)

	@property
	def value(self) -> float:
		return self.qty * (self.entry or 0.0)

	@property
	def risk(self) -> float | None:
		return None if self.stop_loss is None or self.entry is None else self.qty * abs(self.entry - self.stop_loss)

	@property
	def reward(self) -> float | None:
		return None if self.take_profit is None or self.entry is None else self.qty * abs(self.take_profit - self.entry)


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


def exit_prices(t: Ticket, entry: float | None) -> tuple[float | None, float | None]:
	"""(take profit, stop loss) as prices, from their units; None where off or not known yet."""
	sign = 1.0 if t.side == "buy" else -1.0
	sl = None
	if t.sl_on and entry is not None:
		sl = t.sl if t.sl_unit == "price" else entry - sign * t.sl
	tp = None
	if t.tp_on and entry is not None:
		if t.tp_unit == "price":
			tp = t.tp
		elif t.tp_unit == "distance":
			tp = entry + sign * t.tp
		elif sl is not None:                   # R: that many times the risk per share beyond the entry
			tp = entry + sign * t.tp * abs(entry - sl)
	return (bracket.round_price(tp) if tp else tp), (bracket.round_price(sl) if sl else sl)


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


def plan_ticket(t: Ticket, bid: float | None, ask: float | None) -> TicketPlan:
	"""What the ticket sends at the current bid / ask: its commands, or why not (``problem``)."""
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
	p.take_profit, p.stop_loss = tp, sl = exit_prices(t, entry)
	if t.tp_on != t.sl_on:
		p.problem = "take profit and stop loss go together (a bracket), or neither"
		return p
	if t.tp_on and (tp is None or sl is None or tp <= 0 or sl <= 0):
		p.problem = "take profit and stop loss: a price each" if t.tp_unit != "r" or sl is not None else "R needs a stop loss"
		return p
	if tp is not None and sl is not None:
		if t.side == "buy" and not (tp > entry > sl):
			p.problem = "a buy's take profit goes above the entry, its stop loss below"
			return p
		if t.side == "sell" and not (tp < entry < sl):
			p.problem = "a sell's take profit goes below the entry, its stop loss above"
			return p
	if t.unit == "shares":
		qty = math.floor(t.amount + 1e-9)
	elif t.unit == "money":
		qty = math.floor(t.amount / entry + 1e-9)
	else:
		if sl is None:
			p.problem = "a quantity by risk needs a stop loss"
			return p
		per = abs(entry - sl)
		qty = math.floor(t.amount / per + 1e-9) if per > 0 else 0
	p.qty = qty
	if qty < 1:
		p.problem = "less than one share"
		return p
	if t.extended:
		if t.type != "limit":
			p.problem = "extended hours: limit orders only"
			return p
		if t.tif != "day":
			p.problem = "extended hours: Day orders only"
			return p
		if t.tp_on:
			p.problem = "extended hours: no bracket"
			return p
	if t.type in ("limit", "stop", "stop_limit"):
		price = stop if t.type in ("stop", "stop_limit") else limit
		p.marketable = bracket.triggers_now(t.side, "stop" if t.type == "stop_limit" else t.type, price, bid, ask)
		if p.marketable and t.type != "limit":    # a stop already through the market triggers at once: a market
			p.problem = f"the stop is {p.marketable}"   # order in disguise (TradingView refuses it too)
			return p
	if tp is not None and sl is not None:
		p.commands = [SubmitBracket(id=bracket.new_id(), symbol=t.symbol, side=t.side, qty=float(qty), take_profit=tp,
			stop_loss=sl, limit_price=limit, stop_price=stop, tif=t.tif)]
	else:
		p.commands = [SubmitOrder(id=bracket.new_id(), symbol=t.symbol, side=t.side, qty=float(qty), type=t.type,
			limit_price=limit, stop_price=stop, tif=t.tif, extended_hours=t.extended)]
	return p


def summary(t: Ticket, p: TicketPlan) -> str:
	"""The ticket's line under Send: value, risk and R:R where known."""
	parts = [f"{p.qty} shares", f"value {p.value:,.0f}"]
	if p.risk is not None:
		parts.append(f"risk {p.risk:,.0f}")
	if p.risk and p.reward is not None:
		parts.append(f"R:R {p.reward / p.risk:.2f}")
	return ", ".join(parts)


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

	def open(self, t: Ticket) -> None:
		self.ticket = t
		self.opened = True

	def close(self) -> None:
		self.ticket = None

	def plan(self) -> TicketPlan | None:
		t = self.ticket
		if t is None:
			return None
		return plan_ticket(t, self.session.price(t.symbol, "sell"), self.session.price(t.symbol, "buy"))

	def follow(self, symbol: str) -> None:
		"""The panel's symbol changed: an open ticket goes to the new symbol, its prices cleared (they were the old
		one's)."""
		t = self.ticket
		if t is not None and symbol and t.symbol != symbol:
			t.symbol, t.limit, t.stop, t.tp_on, t.sl_on = symbol, None, None, False, False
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
		x = imgui.get_cursor_pos_x() + imgui.get_content_region_avail().x - imgui.get_frame_height()
		imgui.set_cursor_pos_x(x)
		if imgui.small_button("x##ticket-close"):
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
				t.side = side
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
		if t.type in ("stop", "stop_limit"):
			t.stop = self._price("Stop price", t.stop)
		if t.type in ("limit", "stop_limit"):
			t.limit = self._price("Limit price", t.limit)
		imgui.separator()
		_, t.tp_on = imgui.checkbox("Take profit##ticket-tp-on", t.tp_on)
		if t.tp_on:
			t.tp = self._exit("tp", t.tp, EXIT_UNITS)
		_, t.sl_on = imgui.checkbox("Stop loss##ticket-sl-on", t.sl_on)
		if t.sl_on:
			t.sl = self._exit("sl", t.sl, {k: v for k, v in EXIT_UNITS.items() if k != "r"})
		imgui.separator()
		imgui.set_next_item_width(FIELD_W)
		i = TIFS.index(t.tif) if t.tif in TIFS else 0
		changed, i = imgui.combo("Time in Force##ticket", i, [v.upper() for v in TIFS])
		if changed:
			t.tif = TIFS[i]
		possible = t.type == "limit" and t.tif == "day" and not t.tp_on
		imgui.begin_disabled(not possible)
		_, on = imgui.checkbox("Extended hours##ticket", t.extended and possible)
		imgui.end_disabled()
		t.extended = on and possible
		if not possible and imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled):
			imgui.set_tooltip("Limit orders with Day only, not a bracket (the broker's rule)")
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
		if p.take_profit is not None and p.stop_loss is not None:
			text += f"\nTake profit {fmt_price(p.take_profit)}, stop loss {fmt_price(p.stop_loss)}"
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
		if changed:
			setattr(t, name, keys[i])

	def _price(self, label: str, value: float | None) -> float | None:
		imgui.set_next_item_width(FIELD_W)
		changed, v = imgui.input_float(f"{label}##ticket", value or 0.0, 0.0, 0.0, "%.2f")
		return (bracket.round_price(v) if v > 0 else None) if changed else value

	def _exit(self, name: str, value: float, units: dict[str, str]) -> float:
		imgui.indent()
		imgui.set_next_item_width(FIELD_W - imgui.get_style().indent_spacing)
		changed, v = imgui.input_float(f"##ticket-{name}", value, 0.0, 0.0, "%.2f")
		imgui.same_line()
		self._combo("", f"{name}_unit", units, width=imgui.get_content_region_avail().x)
		imgui.unindent()
		return max(0.0, v) if changed else value


def draw_lines(layer: Any, view: TicketView) -> None:
	"""The open ticket's prices as lines in the order layer's plot (dashed, the planned lines' colors): the entry, the
	take profit and the stop loss; dragged (with trading on), each changes its field. Called by ``OrderLayer.draw``."""
	t = view.ticket
	if t is None or t.symbol != layer.symbol:
		return
	p = view.plan()
	entry = p.entry if p is not None else None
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
	tp, sl = exit_prices(t, entry)
	if sl is not None:
		layer.hline(sl, layer._plan_line("plan_stop"), label="Stop loss", label_fill=layer._dark("plan_stop"),
			label_right=230, owner="level1402")
		moved = layer._drag_level(1402, sl)
		if moved != sl:
			t.sl = moved if t.sl_unit == "price" else round(abs(entry - moved), 2)
	if tp is not None:
		layer.hline(tp, layer._plan_line("plan_target"), label="Take profit", label_fill=layer._dark("plan_target"),
			label_right=230, owner="level1403")
		moved = layer._drag_level(1403, tp)
		if moved != tp:
			if t.tp_unit == "price":
				t.tp = moved
			elif t.tp_unit == "distance":
				t.tp = round(abs(moved - entry), 2)
			elif sl is not None and abs(entry - sl) > 0:
				t.tp = round(abs(moved - entry) / abs(entry - sl), 2)


def ticket_prices(view: TicketView | None, symbol: str) -> list[float]:
	"""The open ticket's prices for ``symbol`` (the price axis keeps them in view)."""
	t = view.ticket if view is not None else None
	if t is None or t.symbol != symbol:
		return []
	p = view.plan()
	out = [v for v in (t.limit, t.stop) if v]
	if p is not None:
		out += [v for v in (p.take_profit, p.stop_loss) if v]
	return out
