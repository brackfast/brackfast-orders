"""A working order's quantity changed (asked for 2026-12-08, from Brackfast Charts): a small field opened on the order's
tag in a chart (orderlayer.py: a click on the tag, not a drag) or on its Qty in an orders table. The field holds what is
still to fill, as the tag shows it; Enter sends ``ReplaceOrder`` with the order's new total (what has filled + the
field), a bracket entry's legs along to the same total, so the bracket stays whole. Escape or a click outside: kept.

Alpaca does not change a bracket's quantity ("qty cannot be changed for advanced orders", HTTP 422; paper test
2026-12-08). There (``RESUBMIT``) a bracket whose entry has not filled is cancelled and placed again with the new
quantity at the same prices (decided by the user the same day), after a question in the field itself: the cancel is
sent at once, the new bracket (a new id: back of the queue) only once the old entry is reported cancelled
(``follow_up``, each frame), so a cancel that fails never leaves two brackets. Its exits alone, an OCO's and a partly
filled entry's are not changed there (the field says why).

Not changed anywhere: a market order (the gateway gives it no replace), a leg whose entry still works (the entry's
quantity takes its legs along), anything final.
"""
from __future__ import annotations

import time
from typing import Any

from imgui_bundle import imgui

from brackfast_gateway.protocol import FINAL, CancelOrder, Order, ReplaceOrder, SubmitBracket

from . import bracket

POPUP = "##order-qty"
FIELD_W = 90.0
WARN_INK = imgui.ImVec4(0xF2 / 255, 0x36 / 255, 0x45 / 255, 1.0)     # chart.SELL (not imported: chart imports the layer, the layer this)
RESUBMIT = frozenset({"alpaca"})                 # brokers that change no bracket's quantity: cancelled and placed again
RESUBMIT_WAIT = 30.0                             # s the new bracket waits for the old entry's cancel, then dropped

# old entry id -> (the new bracket, monotonic when asked): sent once the old one is cancelled (follow_up)
PENDING: dict[str, tuple[SubmitBracket, float]] = {}


def kind_of(o: Order) -> str:
	"""The order as its tag names it: "TP", "SL", "Limit", "Stop limit"."""
	return {"take_profit": "TP", "stop_loss": "SL"}.get(o.role) or o.type.replace("_", " ").capitalize()


def left_of(o: Order) -> float:
	"""What is still to fill (the tag's number)."""
	return o.qty - o.filled_qty


def legs_of(orders: dict[str, Order], o: Order) -> list[Order]:
	"""A bracket entry's legs that still work (none for other orders)."""
	if o.role != "entry":
		return []
	return [leg for leg in orders.values() if leg.parent_id == o.id and leg.status not in FINAL]


def resubmits(orders: dict[str, Order], o: Order, broker: str) -> bool:
	"""Its quantity is changed by cancelling the bracket and placing it again (Alpaca, a bracket's entry)."""
	return broker in RESUBMIT and o.role == "entry" and bool(legs_of(orders, o))


def why_not(orders: dict[str, Order], o: Order, broker: str = "") -> str:
	"""Why ``o``'s quantity cannot be changed; "" when it can."""
	if o.status in FINAL:
		return f"The order is {o.status}."
	if o.type == "market":
		return "A market order's quantity cannot be changed."
	parent = orders.get(o.parent_id) if o.parent_id else None
	if parent is not None and parent.role == "entry" and parent.status not in FINAL:
		return "Its entry still works: change the entry's quantity, its stop and target follow."
	if broker in RESUBMIT:
		if o.role in ("take_profit", "stop_loss"):
			return "Alpaca does not change the quantity of a bracket's or an OCO's exits."
		if resubmits(orders, o, broker):
			if o.filled_qty:
				return ("Partly filled: Alpaca does not change a bracket's quantity, and placing it again would leave "
					"the filled part without its stop and target.")
			legs = {leg.role: leg for leg in legs_of(orders, o)}
			if "take_profit" not in legs or "stop_loss" not in legs:
				return "Alpaca does not change a bracket's quantity, and this one has not both its stop and target."
	return ""


def bracket_again(orders: dict[str, Order], o: Order, qty: float) -> SubmitBracket:
	"""The bracket of entry ``o`` as a new one with ``qty``: the same side, prices, stop limit and time in force."""
	legs = {leg.role: leg for leg in legs_of(orders, o)}
	tp, sl = legs["take_profit"], legs["stop_loss"]
	return SubmitBracket(id=bracket.new_id(), symbol=o.symbol, side=o.side, qty=qty,
		take_profit=tp.limit_price, stop_loss=sl.stop_price,
		limit_price=o.limit_price if o.type in ("limit", "stop_limit") else None,
		stop_price=o.stop_price if o.type in ("stop", "stop_limit") else None,
		stop_loss_limit=sl.limit_price if sl.type == "stop_limit" else None, tif=o.tif)


def qty_commands(orders: dict[str, Order], o: Order, left: float, broker: str = "") -> tuple[list, str] | str:
	"""The commands that leave ``left`` to fill (the order's total: filled + left; a bracket entry's working legs to
	the same total) and a line saying so; or why not ("" when ``left`` is what it is now: nothing to send). Where the
	broker changes no bracket's quantity (``resubmits``): the cancel alone; the new bracket waits in ``PENDING``."""
	why = why_not(orders, o, broker)
	if why:
		return why
	if not left > 0:
		return "The quantity must be more than 0."
	if abs(left - left_of(o)) < 1e-9:
		return ""
	if resubmits(orders, o, broker):
		again = bracket_again(orders, o, left)
		PENDING[o.id] = (again, time.monotonic())
		return [CancelOrder(id=o.id)], (f"{o.symbol} bracket cancelled, placed again with {left:g} ({again.id}) "
			"once the cancel is done")
	total = o.filled_qty + left
	legs = legs_of(orders, o)
	cmds = [ReplaceOrder(id=o.id, qty=total)] + [ReplaceOrder(id=leg.id, qty=total) for leg in legs]
	text = (f"{o.symbol} {kind_of(o)} quantity {left_of(o):g} -> {left:g}"
		+ (" (its stop and target too)" if legs else ""))
	return cmds, text


def follow_up(session: Any) -> None:
	"""Each frame (both programs, with the session's lock): a bracket waiting to be placed again is sent once its old
	entry is cancelled; dropped (with a note) when the old one filled or the cancel did not come in time."""
	for old_id, (again, asked) in list(PENDING.items()):
		o = session.orders.get(old_id)
		status = o.status if o is not None else ""
		if status in ("canceled", "expired"):
			del PENDING[old_id]
			session.send(again)
			session.note("info", f"{again.symbol} bracket placed again with {again.qty:g}: {again.id}")
		elif status in ("filled", "rejected") or (o is not None and o.filled_qty):
			del PENDING[old_id]
			session.note("warning", f"{again.symbol} bracket not placed again: the old one {status or 'filled'} meanwhile")
		elif time.monotonic() - asked > RESUBMIT_WAIT:
			del PENDING[old_id]
			session.note("warning", f"{again.symbol} bracket not placed again: its cancel did not come in "
				f"{RESUBMIT_WAIT:.0f} s")


def parse_qty(text: str) -> float | None:
	try:
		value = float(text.strip().replace(",", "."))
	except ValueError:
		return None
	return value if value == value else None


class QtyEdit:
	"""The field, opened on one order at a time. ``where`` names the place that opened it (a chart's layer, an orders
	table): only that place draws it, so its popup lives in one ID stack."""

	def __init__(self) -> None:
		self.order_id: str | None = None
		self.where = ""
		self.text = ""
		self.error = ""
		self.asking: float | None = None              # a resubmit asked first (the quantity typed), in the field
		self.at: imgui.ImVec2 | None = None
		self._open = False

	def open(self, o: Order, at: imgui.ImVec2 | None, where: str = "") -> None:
		self.order_id, self.where, self.at = o.id, where, at
		self.text, self.error, self.asking, self._open = f"{left_of(o):g}", "", None, True

	def close(self) -> None:
		self.order_id = None

	def draw(self, orders: dict[str, Order], where: str = "", broker: str = "") -> tuple[list, str] | None:
		"""The popup, while open; the commands and their line once Enter was pressed with a quantity that differs (a
		resubmit: once its question was answered)."""
		if self.order_id is None or where != self.where:
			return None
		o = orders.get(self.order_id)
		if o is None:
			self.order_id = None
			return None
		first = self._open
		if first:
			self._open = False
			imgui.open_popup(POPUP)
			if self.at is not None:
				imgui.set_next_window_pos(self.at)
		imgui.set_next_window_viewport(imgui.get_window_viewport().id_)     # (in this window's OS window)
		if not imgui.begin_popup(POPUP):
			self.order_id = None
			return None
		result = None
		imgui.text(f"{o.symbol} {kind_of(o)}  {o.side}")
		why = why_not(orders, o, broker)
		wrap = imgui.get_font_size() * 20
		if why:
			imgui.push_text_wrap_pos(wrap)
			imgui.text_colored(WARN_INK, why)
			imgui.pop_text_wrap_pos()
		elif self.asking is not None:
			result = self._ask(orders, o, broker, wrap)
		else:
			if first:
				imgui.set_keyboard_focus_here()
			imgui.set_next_item_width(FIELD_W)
			entered, self.text = imgui.input_text("Quantity##qty", self.text, imgui.InputTextFlags_.enter_returns_true
				| imgui.InputTextFlags_.chars_decimal | imgui.InputTextFlags_.auto_select_all)
			if o.filled_qty:
				imgui.text_disabled(f"{o.filled_qty:g} filled already: the field is what is left to fill")
			if resubmits(orders, o, broker):
				imgui.text_disabled("Alpaca: the bracket is cancelled and placed again")
			elif legs_of(orders, o):
				imgui.text_disabled("Its stop and target are changed with it")
			if self.error:
				imgui.text_colored(WARN_INK, self.error)
			if entered:
				value = parse_qty(self.text)
				if value is not None and value > 0 and abs(value - left_of(o)) > 1e-9 and resubmits(orders, o, broker):
					self.asking = value              # asked first, in the field
				else:
					got: Any = "Not a number." if value is None else qty_commands(orders, o, value, broker)
					if isinstance(got, tuple):
						result = got
						self.order_id = None
						imgui.close_current_popup()
					elif got == "":                  # unchanged: nothing to send
						self.order_id = None
						imgui.close_current_popup()
					else:
						self.error = got
		if imgui.is_key_pressed(imgui.Key.escape, False):
			self.order_id = None
			imgui.close_current_popup()
		imgui.end_popup()
		return result

	def _ask(self, orders: dict[str, Order], o: Order, broker: str, wrap: float) -> tuple[list, str] | None:
		"""Alpaca's bracket: cancel it and place it again with the quantity typed? Place again (or Enter) / Keep."""
		qty = self.asking
		imgui.push_text_wrap_pos(wrap)
		imgui.text(f"Alpaca does not change a bracket's quantity. Cancel this bracket and place it again with {qty:g} "
			"at the same prices?")
		imgui.text_disabled("A new order: it goes to the back of the queue. Placed once the cancel is done.")
		imgui.pop_text_wrap_pos()
		place = imgui.button("Place again") or imgui.is_key_pressed(imgui.Key.enter, False) \
			or imgui.is_key_pressed(imgui.Key.keypad_enter, False)
		imgui.same_line()
		if imgui.button("Keep"):
			self.order_id = None
			imgui.close_current_popup()
			return None
		if not place:
			return None
		got = qty_commands(orders, o, qty, broker)
		self.order_id = None
		imgui.close_current_popup()
		return got if isinstance(got, tuple) else None
