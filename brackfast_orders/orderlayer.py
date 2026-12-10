"""The order layer of a chart's price pane: the account's position and working orders as lines with their labels, an x
to cancel / close, dragging them (ReplaceOrder), the bracket levels clicked in (entries, stop) with the plan's targets
and stop limits, and Cancel Partial's lines. Brackfast Orders' ChartView draws it; Brackfast Charts' charts too.

Call it inside the price pane's implot plot (between begin_plot and end_plot): ``begin_frame`` first, then ``hline``
for lines of the chart's own (bid / ask) and ``draw``. The host (the chart) gives: ``session`` (an account, account.py,
with quotes and ``price``), ``settings`` (OrderSettings), ``symbol``, ``last_close``, ``tag(price, color, prefix,
kind)`` (a price label on the axis), ``stroke(line)`` (color u32, width, dash), ``hex(value)`` (a "#RRGGBB" color),
``pnl_color(positive)``. What the user asks of the orders (an x clicked, a line dropped through the market, a new
quantity typed into the field a click on an order's tag opens: qtyedit.py) lands in ``close_request`` for the panel to
send or confirm.
"""
from __future__ import annotations

import math
import time
from typing import Any

import msgspec
from imgui_bundle import imgui, implot

from brackfast_gateway.protocol import FINAL, CancelOrder, ClosePosition, Order, ReplaceOrder

from . import bracket, partial
from .qtyedit import QtyEdit
from .chart import (
	GRAB, INVISIBLE, PARTIAL_LABEL, PARTIAL_STEP, REPLACE_WAIT, TICK, _line, fmt_price, order_price, u32,
)
from .settings import ACTIVE_STATUSES, LineStyle


CLICK_PX = 4.0                                     # px the mouse may move between press and release of a click on a tag


def plot_px() -> tuple[float, float, float, float]:
	"""Linear plot -> pixel transform of the current plot: px = ax * x + bx, py = ay * y + by. From the plot's limits
	(doubles) and rectangle, as implot maps them: not from plot_to_pixels at 0 and 1, which returns floats; far from the
	visible prices (BTC/USD: 81,000) their rounding, times the price, put candles hundreds of pixels off, jumping while
	the limits moved (a vertical drag)."""
	lim = implot.get_plot_limits()
	pos, size = implot.get_plot_pos(), implot.get_plot_size()
	ax = size.x / (lim.x.max - lim.x.min) if lim.x.max != lim.x.min else 0.0
	ay = -size.y / (lim.y.max - lim.y.min) if lim.y.max != lim.y.min else 0.0
	return ax, pos.x - ax * lim.x.min, ay, pos.y - ay * lim.y.max


class OrderLayer:
	def __init__(self, host: Any) -> None:
		self.host = host
		self.entries: list[float] = []
		self.stop: float | None = None
		self.limit_offsets: dict[int, float] = {}         # entry index -> its dragged stop limit beyond the entry, in
		                                                   # the offset setting's unit ($, or % of the risk per share)
		self.r_multiple = 2.0                              # set by the panel from the settings
		self.close_request: tuple[list, str, bool] | None = None   # (commands, question, ask first): the panel sends them
		self.partial: partial.PartialWatch | None = None   # Cancel Partial's levels (the app's)
		self.ticket: Any = None                            # an open order ticket (ticket.TicketView): its prices as lines
		self.trading = True                                # off: shown only, no x, no drags (Brackfast Charts without
		                                                   # orders allowed)
		self.tool_hovered = False                          # an order line / level under the mouse: it drags, not the chart
		self.close_hovered = False                         # an x on a label under the mouse: it clicks, not the chart
		self.dragging_level = False                        # an entry / stop level held
		# a tag under the mouse belongs to its own line (_grab): the tags of the last frame, (owner, top left, bottom
		# right), and the drag lines held then; this frame's are collected meanwhile
		self._label_owners: list[tuple[str, imgui.ImVec2, imgui.ImVec2]] = []
		self._label_owners_now: list[tuple[str, imgui.ImVec2, imgui.ImVec2]] = []
		self._tools_held: set[str] = set()
		self._tools_held_now: set[str] = set()
		self._drag: dict[str, float] = {}                  # order id -> price while its line is held
		self._replaced: dict[str, tuple[float, float]] = {}    # order id -> (price, monotonic) after a drop
		self.qty = QtyEdit()                               # an order's quantity: a click on its tag (2026-12-08)
		self._pressed: tuple[str, imgui.ImVec2, bool] | None = None   # an order line held: (id, where, on its tag)

	@property
	def session(self) -> Any:
		return self.host.session

	@property
	def settings(self) -> Any:
		return self.host.settings

	@property
	def symbol(self) -> str:
		return self.host.symbol

	@property
	def can_act(self) -> bool:
		"""An x clicked or a line dropped can do something: trading on and the session ready."""
		return self.trading and self.session.ready

	@property
	def holding(self) -> bool:
		"""A level or an order line held: the price axis does not follow (it would run away from the mouse)."""
		return self.dragging_level or bool(self._drag)

	@property
	def dragging_order(self) -> bool:
		return bool(self._drag)

	def clear_levels(self) -> None:
		self.entries = []
		self.stop = None
		self.limit_offsets.clear()

	def apply_level(self, action: str, price: float) -> None:
		"""A level action at ``price`` (the chart's click with its binding): "entry", "stop" or "clear"."""
		if action == "clear":
			self.clear_levels()
		elif action == "entry":
			self.entries = bracket.place_entry(self.entries, price, self.settings.max_entries)
		elif action == "stop":
			self.stop = price

	def y_levels(self) -> list[float]:
		"""The prices the price axis should keep in view: levels, the plan's targets, working orders, the position."""
		levels = [*self.entries, *([self.stop] if self.stop is not None else []), *self.plan_tps()]
		levels += [p for o in self.session.working_orders(self.symbol) if (p := order_price(o)) is not None]
		position = self.session.positions.get(self.symbol)
		if position is not None and position.avg_price:
			levels.append(position.avg_price)
		return levels + (self.ticket.prices(self.symbol) if self.ticket is not None else [])

	def begin_frame(self) -> None:
		"""Before this frame's lines: last frame's tags and held lines become the ones ``_grab`` goes by."""
		self.close_hovered = False
		self._label_owners, self._label_owners_now = self._label_owners_now, []
		self._tools_held, self._tools_held_now = self._tools_held_now, set()

	def draw(self) -> None:
		"""The position, the working orders (with Cancel Partial's lines), the planned levels and an open ticket's prices."""
		self.position_line()
		self.order_lines()
		self.plan_lines()
		if self.ticket is not None:
			self.ticket.lines(self)
		if not self.can_act:
			self.qty.close()
		welcome = getattr(self.session, "welcome", None)
		got = self.qty.draw(self.session.orders, "", getattr(welcome, "broker", ""))  # the field a tag's click opened
		if got is not None:
			cmds, text = got
			self.close_request = (cmds, text, False)  # sent as a drag's replace is (the host's request)
		self.end_frame()

	def end_frame(self) -> None:
		"""After this frame's lines: a drag whose line was not held this frame is over. Its order went while it was
		held (filled, cancelled), or its line was left out: nothing lets it go else, and ``holding`` stayed true for
		good, so the chart under it no longer panned or zoomed (Brackfast Charts, 2026-12-10)."""
		for key in [k for k in self._drag if k not in self._tools_held_now]:
			del self._drag[key]

	def idle(self) -> None:
		"""A frame without ``draw`` (orders not shown, not connected): nothing under the mouse, nothing held."""
		self.tool_hovered = self.close_hovered = self.dragging_level = False
		self.end_frame()

	def hline(self, price: float, line: LineStyle, *, label: str = "", label_fill: imgui.ImVec4 | None = None,
			label_right: float = 70.0, tag_prefix: str = "", tag_kind: str = "", closable: bool = False,
			lead: tuple[str, imgui.ImVec4] | None = None, outlined: bool = False, owner: str = "") -> bool:
		"""A horizontal line across the plot in its style, a label box near the right edge, the price on the
		axis. Nothing when the style is switched off. ``closable``: an x right of the label (as TradingView);
		True when it was clicked. ``lead``: (text, color) in a black box left of the label (a position's P&L).
		``outlined``: the label black with text and border in its color (orders), else filled with white text."""
		if not line.show:
			return False
		clicked = False
		ax, bx, ay, by = plot_px()
		y = round(ay * price + by) + 0.5
		pos, size = implot.get_plot_pos(), implot.get_plot_size()
		x0, x1 = pos.x, pos.x + size.x
		dl = implot.get_plot_draw_list()
		implot.push_plot_clip_rect()
		col, width, dash = self.host.stroke(line)
		_line(dl, imgui.ImVec2(x0, y), imgui.ImVec2(x1, y), col, width, dash)
		color = self.host.hex(line.color)
		if label:
			tw = imgui.calc_text_size(label)
			lx = x1 - tw.x - label_right
			fill = label_fill or color
			b0, b1 = imgui.ImVec2(lx - 4, y - tw.y / 2 - 2), imgui.ImVec2(lx + tw.x + 4, y + tw.y / 2 + 2)
			self._label_owners_now.append((owner or f"tag:{label}", b0, b1))
			if outlined:
				dl.add_rect_filled(b0, b1, u32(imgui.ImVec4(0, 0, 0, 1)), 2.0)
				dl.add_rect(b0, b1, u32(fill), 2.0)
				dl.add_text(imgui.ImVec2(lx, y - tw.y / 2), u32(fill), label)
			else:
				dl.add_rect_filled(b0, b1, u32(fill), 2.0)
				dl.add_text(imgui.ImVec2(lx, y - tw.y / 2), u32(imgui.ImVec4(1, 1, 1, 1)), label)
			if lead is not None:
				text, text_color = lead
				lw = imgui.calc_text_size(text)
				p0, p1 = imgui.ImVec2(lx - 4 - lw.x - 8, y - tw.y / 2 - 2), imgui.ImVec2(lx - 4, y + tw.y / 2 + 2)
				dl.add_rect_filled(p0, p1, u32(imgui.ImVec4(0, 0, 0, 1)), 2.0)
				dl.add_rect(p0, p1, u32(fill), 2.0)
				dl.add_text(imgui.ImVec2(p0.x + 4, y - lw.y / 2), u32(text_color), text)
			if closable:
				clicked = self._close_box(dl, imgui.ImVec2(lx + tw.x + 5, y - tw.y / 2 - 2), tw.y + 4, fill)
		implot.pop_plot_clip_rect()
		self.host.tag(price, color, tag_prefix, tag_kind)
		return clicked

	def _close_box(self, dl: imgui.ImDrawList, p0: imgui.ImVec2, side: float, fill: imgui.ImVec4) -> bool:
		"""The x box at ``p0`` (a square of ``side``): lighter while the mouse is over it; True when clicked."""
		p1 = imgui.ImVec2(p0.x + side, p0.y + side)
		m = imgui.get_io().mouse_pos
		# by the rectangles, not implot's hover: an order's drag line under the mouse takes that from the plot
		pos, size = implot.get_plot_pos(), implot.get_plot_size()
		hovered = (p0.x <= m.x <= p1.x and p0.y <= m.y <= p1.y and pos.x <= m.x <= pos.x + size.x
			and pos.y <= m.y <= pos.y + size.y and imgui.is_window_hovered(imgui.HoveredFlags_.allow_when_blocked_by_active_item)
			and not imgui.is_popup_open("", imgui.PopupFlags_.any_popup_id | imgui.PopupFlags_.any_popup_level))
		self.close_hovered |= hovered
		box = imgui.ImVec4(1, 1, 1, 1) if hovered else fill
		dl.add_rect_filled(p0, p1, u32(box), 2.0)
		cross = u32(fill if hovered else imgui.ImVec4(1, 1, 1, 1))
		inset = side * 0.3
		dl.add_line(imgui.ImVec2(p0.x + inset, p0.y + inset), imgui.ImVec2(p1.x - inset, p1.y - inset), cross, 1.5)
		dl.add_line(imgui.ImVec2(p0.x + inset, p1.y - inset), imgui.ImVec2(p1.x - inset, p0.y + inset), cross, 1.5)
		return hovered and imgui.is_mouse_clicked(imgui.MouseButton_.left)

	def position_line(self) -> None:
		p = self.session.positions.get(self.symbol)
		if p is None or not p.qty:
			return
		last = self.host.last_close
		pnl = (last - p.avg_price) * p.qty if last is not None else p.unrealized_pl
		line = self.settings.line("position_long" if p.qty > 0 else "position_short")
		pnl_color = self.host.pnl_color(pnl >= 0)
		lead = (f"{pnl:+,.2f}", pnl_color) if self.settings.show_position_pl else None
		if self.hline(p.avg_price, line, label=f"{p.qty:g}", closable=self.can_act, lead=lead):
			self.close_request = ([ClosePosition(symbol=self.symbol)],
				f"Close the {self.symbol} position ({p.qty:g}) at market?", self.settings.confirm_close)

	def order_lines(self) -> None:
		self.tool_hovered = False                   # this frame's drag tools set it (orders first, then levels)
		now = time.monotonic()
		groups: dict[str, list[float]] = {}          # bracket / OCO -> the y of its order lines
		for o in self.session.working_orders(self.symbol):
			price = order_price(o)
			if price is None:
				continue
			moved = self._replaced.get(o.id)
			refused = self.session.refused_moves.get(o.id, 0.0)
			if moved is not None:
				if abs(moved[0] - price) < 1e-9 or now - moved[1] > REPLACE_WAIT or refused > moved[1]:
					del self._replaced[o.id]         # the gateway has the new price (or gave up, or refused it)
				else:
					price = moved[0]
			price = self._drag.get(o.id, price)
			if o.role == "take_profit":
				line = self.settings.line("order_take_profit")
			elif o.role == "stop_loss":
				line = self.settings.line("order_stop_loss")
			else:                                    # entries and other orders: by side (TradingView)
				line = self.settings.line("order_buy" if o.side == "buy" else "order_sell")
			style = self.settings.order_active_style if o.status in ACTIVE_STATUSES else self.settings.order_inactive_style
			line = msgspec.structs.replace(line, style=style)
			kind = {"take_profit": "TP", "stop_loss": "SL"}.get(o.role) or o.type.replace("_", " ").title()
			label = f"{kind} {o.qty - o.filled_qty:g}"
			if self.hline(price, line, label=label, closable=self.can_act, outlined=True, owner=o.id):
				self.close_request = ([CancelOrder(id=o.id)], f"Cancel {label} {self.symbol} @ {fmt_price(price)}?",
					self.settings.confirm_cancel)
			# a stop limit's limit: a line of its own; moved along while the stop is dragged (as that replace does),
			# dragged itself it replaces the limit alone (its handle first: it wins where the two lines overlap)
			limit = None
			if o.type == "stop_limit" and o.limit_price is not None and o.stop_price is not None:
				lk = f"{o.id}#limit"
				base = o.limit_price
				pending = self._replaced.get(lk)
				if pending is not None:
					if abs(pending[0] - o.limit_price) < 1e-9 or now - pending[1] > REPLACE_WAIT or refused > pending[1]:
						del self._replaced[lk]
					else:
						base = pending[0]
				limit = self._drag.get(lk, bracket.round_price(base + price - o.stop_price))
				self.hline(limit, line, label=f"Limit {o.qty - o.filled_qty:g}", outlined=True, owner=lk)
				if not self.close_hovered:
					self._drag_limit(o, limit, price)
			if line.show:
				_ax, _bx, ay, by = plot_px()
				for p in (price, limit) if limit is not None else (price,):
					groups.setdefault(o.parent_id or o.id, []).append(round(ay * p + by) + 0.5)
			if not self.close_hovered:                  # the x clicks; it does not grab the line
				self._drag_order(o, price)
		self._partial_lines()
		if self.settings.link_orders:
			self._link_groups(groups)

	def _partial_link(self, level: float, tp: float, label: str, line: LineStyle, label_right: float,
			tagged: bool = True) -> None:
		"""Which take profit a Cancel Partial level belongs to: a dotted line in its color from the middle of its label
		to that take profit's line, a dot where it meets it (several brackets: each to its own). ``tagged`` False (tags
		hidden): from the level's line, where the label's middle would be."""
		_ax, _bx, ay, by = plot_px()
		y0, y1 = round(ay * level + by) + 0.5, round(ay * tp + by) + 0.5
		tw = imgui.calc_text_size(label)
		right = implot.get_plot_pos().x + implot.get_plot_size().x
		x = round(right - label_right - tw.x / 2) + 0.5     # the label's middle (as _hline places it)
		half = tw.y / 2 + 2 if tagged else 0.0               # from the label box's edge, not through it
		a, b = (y0 + half, y1) if y1 > y0 else (y1, y0 - half)
		if b - a < 1:
			return
		col = u32(self.host.hex(line.color))
		dl = implot.get_plot_draw_list()
		implot.push_plot_clip_rect()
		_line(dl, imgui.ImVec2(x, a), imgui.ImVec2(x, b), col, 1.0, (2.0, 3.0))
		dl.add_circle_filled(imgui.ImVec2(x, y1), 3.0, col)
		implot.pop_plot_clip_rect()

	def _partial_lines(self) -> None:
		"""Cancel Partial's level of each working bracket (partial.py): a line with its percentage of the way from the
		entry to the target, linked to its take profit; dragged (between the two), that bracket's level moves. With
		``show_partial_levels`` off only the tag (text and x) is left out: line, link and drag stay."""
		if self.partial is None:
			return
		tagged = self.settings.show_partial_levels
		line = self.settings.line("partial_cancel")
		for i, (b, _level) in enumerate(self.partial.levels(self.symbol)):
			key = f"{b.entry.id}#partial"
			right = PARTIAL_LABEL + PARTIAL_STEP * i         # each bracket its own column: the links do not cross labels
			# the take profit as its line shows it (held, or moved and not confirmed yet): the level keeps its percentage
			# of the way there, so it moves along while the take profit is dragged
			entry, target = b.entry_price, self._shown_price(b.take_profit)
			level = self._drag.get(key) or self.partial.level(b, target)
			pct = partial.pct_of(entry, target, level)
			label = f"Cx Partial {pct:.0f}%"
			if self.hline(level, line, label=label if tagged else "", outlined=True, label_right=right, closable=tagged,
					owner=key):
				self.partial.off.add(b.entry.id)          # its x: no Cancel Partial for this bracket
				self.session.note("info", f"{b.entry.symbol} {b.entry.id}: cancel partial removed for this bracket")
				continue
			if line.show:
				self._partial_link(level, target, label, line, right, tagged)
			if not line.show or not self.can_act or self.close_hovered:
				continue
			drag = self._drag_y(key, hash(key) & 0x7FFFFFFF, level)
			if drag is None:
				continue
			changed, value, hovered, held = drag
			if held:
				lo, hi = min(entry, target), max(entry, target)
				self._drag[key] = min(max(bracket.round_price(value), lo), hi)
				continue
			dropped = self._drag.pop(key, None)
			if dropped is None:
				continue
			note = (f"{b.entry.symbol} {b.entry.id}: cancel partial at {fmt_price(dropped)} ({pct:.0f}% of the way to "
				"the target)")
			q = self.session.quotes.get(b.entry.symbol)
			if q is not None and partial.triggers_now(b, dropped, q.bid, q.ask):
				# where the price already is: the job would start at once; the panel asks first (the line stays meanwhile)
				e = b.entry
				self.close_request = ([partial.SetLevel(e.id, pct, dropped)], f"Move the {e.symbol} cancel partial level to "
					f"{fmt_price(dropped)}?\nThe price is already there: the entry is partly filled ({e.filled_qty:g} of "
					f"{e.qty:g}),\nso the rest of it is cancelled at once and the {e.filled_qty:g} shares filled get\n"
					f"their own take profit {fmt_price(b.take_profit.limit_price)} and stop loss "
					f"{fmt_price(b.stop_loss.stop_price)}.", True)
				continue
			self.partial.set_pct(b.entry.id, pct, note)

	def _shown_price(self, o: Order) -> float:
		"""An order's price as its line shows it: held (dragged), else moved and not confirmed yet, else its own."""
		price = order_price(o)
		moved = self._replaced.get(o.id)
		if (moved is not None and abs(moved[0] - price) >= 1e-9 and time.monotonic() - moved[1] <= REPLACE_WAIT
				and self.session.refused_moves.get(o.id, 0.0) <= moved[1]):
			price = moved[0]
		return self._drag.get(o.id, price)

	def _link_groups(self, groups: dict[str, list[float]]) -> None:
		"""Orders that belong together (a bracket's entry and legs, an OCO's take profit and stop loss) joined by
		a vertical line between their labels and the price axis, a dot where it meets each order line (as
		TradingView). Groups side by side, the first nearest the axis."""
		dl = implot.get_plot_draw_list()
		col = u32(imgui.ImVec4(0.70, 0.71, 0.75, 0.9))
		right = implot.get_plot_pos().x + implot.get_plot_size().x
		implot.push_plot_clip_rect()
		linked = [ys for ys in groups.values() if len(ys) >= 2]
		for i, ys in enumerate(linked):
			x = round(right - 20 - 8 * i) + 0.5
			dl.add_line(imgui.ImVec2(x, min(ys)), imgui.ImVec2(x, max(ys)), col, 1.0)
			for y in ys:
				dl.add_circle_filled(imgui.ImVec2(x, y), 2.5, col)
		implot.pop_plot_clip_rect()

	def _grab(self, key: str) -> float | None:
		"""The grab height for drag line ``key`` this frame, None: not this frame. The mouse on a tag (last frame's):
		that tag's line takes it, a grab area as high as the tag; the lines running behind the tag leave it alone.
		A line being held keeps its drag."""
		if key in self._tools_held:
			return GRAB
		m = imgui.get_io().mouse_pos
		for owner, b0, b1 in self._label_owners:
			if b0.x <= m.x <= b1.x and b0.y <= m.y <= b1.y:
				return max(GRAB, b1.y - b0.y + 4) if owner == key else None
		return GRAB

	def _drag_y(self, key: str, id: int, value: float) -> tuple[bool, float, bool, bool] | None:
		"""implot's drag line under ``_grab``'s rule: (changed, value, hovered, held), None when left out."""
		grab = self._grab(key)
		if grab is None:
			return None
		changed, value, _clicked, hovered, held = implot.drag_line_y(id, value, INVISIBLE, grab,
			implot.DragToolFlags_.no_fit, False, False, False)
		if held:
			self._tools_held_now.add(key)
		self.tool_hovered |= bool(hovered or held)
		return changed, value, hovered, held

	def _drag_limit(self, o: Order, limit: float, stop: float) -> None:
		"""The drag line on a stop limit's limit line: dropped, the limit alone is replaced (not past the stop: at
		or above it for a buy, at or below it for a sell)."""
		if not self.can_act:
			return
		lk = f"{o.id}#limit"
		drag = self._drag_y(lk, hash(lk) & 0x7FFFFFFF, limit)
		if drag is None:
			return
		changed, value, hovered, held = drag
		if held:
			value = bracket.round_price(value)
			self._drag[lk] = max(value, stop) if o.side == "buy" else min(value, stop)
			return
		dropped = self._drag.pop(lk, None)
		if dropped is None or o.limit_price is None or abs(dropped - o.limit_price) < 1e-9:
			return
		self._replaced[lk] = (dropped, time.monotonic())
		self.session.send(ReplaceOrder(id=o.id, limit_price=dropped))
		self.session.note("info", f"{o.symbol} {o.id}: limit moved to {fmt_price(dropped)}")

	def _bounds(self, o: Order) -> tuple[float, float]:
		"""Where ``o`` may be dragged: an order of a bracket whose entry still works stays on its side, a tick apart
		(as the broker wants: Alpaca refuses a long bracket's stop loss not 0.01 below its entry, 422). Entry: between
		its stop loss and take profit; stop loss / take profit: beyond / short of the entry. Else anywhere."""
		lo, hi = -math.inf, math.inf
		orders = self.session.orders
		if o.role == "entry":
			legs = [l for l in orders.values() if l.parent_id == o.id and l.status not in FINAL]
			for leg in legs:
				p = order_price(leg)
				if p is None:
					continue
				below = (leg.role == "stop_loss") == (o.side == "buy")     # a long's stop loss / a short's take profit
				if below:
					lo = max(lo, p + TICK)
				else:
					hi = min(hi, p - TICK)
		elif o.role in ("stop_loss", "take_profit") and o.parent_id:
			entry = orders.get(o.parent_id)
			p = order_price(entry) if entry is not None and entry.role == "entry" and entry.status not in FINAL else None
			if p is not None:
				above = (o.role == "take_profit") == (entry.side == "buy")   # a long's take profit / a short's stop loss
				if above:
					lo = p + TICK
				else:
					hi = p - TICK
		return lo, hi

	def _drag_order(self, o: Order, price: float) -> None:
		"""An invisible drag line on the order line: grab area and cursor come from implot."""
		if not self.can_act or o.type == "market":
			return
		drag = self._drag_y(o.id, hash(o.id) & 0x7FFFFFFF, price)
		if drag is None:
			return
		changed, value, hovered, held = drag
		m = imgui.get_io().mouse_pos
		if held:
			if o.id not in self._tools_held:         # just pressed: where, and whether on its tag (a click opens the
				box = self._tag_box(o.id)            # quantity field, a drag moves the price)
				self._pressed = (o.id, imgui.ImVec2(m.x, m.y), box is not None and box[0].x <= m.x <= box[1].x
					and box[0].y <= m.y <= box[1].y)
			lo, hi = self._bounds(o)                 # a bracket's orders stay on their sides (the broker refuses else)
			self._drag[o.id] = min(max(bracket.round_price(value), lo), hi)
			return
		dropped = self._drag.pop(o.id, None)
		pressed = self._pressed if self._pressed is not None and self._pressed[0] == o.id else None
		if dropped is not None and pressed is not None:
			self._pressed = None
			if pressed[2] and abs(m.x - pressed[1].x) <= CLICK_PX and abs(m.y - pressed[1].y) <= CLICK_PX:
				box = self._tag_box(o.id)            # a click on the tag: the field under it, nothing moved
				self.qty.open(o, imgui.ImVec2(box[0].x, box[1].y + 2) if box is not None else None)
				return
		if dropped is None or abs(dropped - (order_price(o) or 0)) < 1e-9:
			return
		if o.type in ("stop", "stop_limit"):
			cmd = ReplaceOrder(id=o.id, stop_price=dropped)
			if o.type == "stop_limit" and o.limit_price is not None and o.stop_price is not None:
				limit = self._replaced.get(f"{o.id}#limit", (o.limit_price, 0.0))[0]    # a limit just moved: that one
				cmd.limit_price = bracket.round_price(limit + dropped - o.stop_price)
		else:
			cmd = ReplaceOrder(id=o.id, limit_price=dropped)
		why = self.triggers_now(o, dropped) if self.settings.warn_marketable else ""
		if why:                                      # dropped through the market: ask first (the panel's popup)
			kind = {"take_profit": "take profit", "stop_loss": "stop loss"}.get(o.role) or "order"
			self.close_request = ([cmd], f"Move the {self.symbol} {kind} ({o.side} {o.qty - o.filled_qty:g} "
				f"{o.type.replace('_', ' ')}) to {fmt_price(dropped)}?\nThat is {why}.", True)
			return
		moves = self._partial_moves_into_price(o, dropped)
		if moves:                                    # its Cancel Partial level would act at once: ask first as well
			self.close_request = ([cmd], f"Move the {self.symbol} take profit to {fmt_price(dropped)}?\n{moves}", True)
			return
		self._replaced[o.id] = (dropped, time.monotonic())
		self.session.send(cmd)
		self.session.note("info", f"{o.symbol} {o.id}: moved to {fmt_price(dropped)}")

	def _tag_box(self, owner: str) -> tuple[imgui.ImVec2, imgui.ImVec2] | None:
		"""Where the tag of ``owner`` (an order's id) was last frame."""
		return next(((b0, b1) for key, b0, b1 in self._label_owners if key == owner), None)

	def _partial_moves_into_price(self, o: Order, price: float) -> str:
		"""A take profit moved to ``price`` takes its bracket's Cancel Partial level along (its percentage kept); why
		that would act at once ("" if not): the entry partly filled and the price already at the new level."""
		if o.role != "take_profit" or self.partial is None:
			return ""
		b = next((b for b, _level in self.partial.levels(o.symbol) if b.take_profit.id == o.id), None)
		q = self.session.quotes.get(o.symbol)
		level = self.partial.level(b, price) if b is not None else None
		if level is None or q is None or not partial.triggers_now(b, level, q.bid, q.ask):
			return ""
		e = b.entry
		return (f"Its cancel partial level moves along to {fmt_price(level)}, where the price already is: the entry is\n"
			f"partly filled ({e.filled_qty:g} of {e.qty:g}), so the rest of it is cancelled at once and the "
			f"{e.filled_qty:g} shares\nfilled get their own take profit {fmt_price(price)} and stop loss "
			f"{fmt_price(b.stop_loss.stop_price)}.")

	def triggers_now(self, o: Order, price: float) -> str:
		"""Why ``o`` moved to ``price`` would fill or trigger at once ("" if not): from the current quote. Not for the
		legs of an entry still working (they wait for it)."""
		parent = self.session.orders.get(o.parent_id) if o.parent_id else None
		if parent is not None and parent.role == "entry" and parent.status not in FINAL:
			return ""
		q = self.session.quotes.get(o.symbol)
		if q is None:
			return ""
		return bracket.triggers_now(o.side, o.type, price, q.bid, q.ask)

	def plan_tps(self) -> list[float]:
		if self.stop is None:
			return []
		if not self.entries:                         # a stop alone, with a position: Add bracket's target
			position = self.session.positions.get(self.symbol)
			if position is None:                     # without one: the market entry's target (Market Buy [1])
				p = bracket.stop_market_plan(self.stop, 1.0, self.r_multiple, ask=self.session.price(self.symbol, "buy"),
					bid=self.session.price(self.symbol, "sell"))
				return [p.brackets[0].take_profit] if p.brackets else []
			side = "sell" if position.qty > 0 else "buy"
			p = bracket.exit_plan(position.qty, position.avg_price, self.stop, self.r_multiple,
				self.session.price(self.symbol, side))
			return [p.take_profit] if p.take_profit is not None else []
		p = bracket.plan(self.entries, self.stop, 1.0, self.r_multiple)
		return [b.take_profit for b in p.brackets] if p.side else []

	def _plan_limits(self) -> list[tuple[int, float]]:
		"""(entry number, limit price) of the stop limit entries, as the panel plans them: levels beyond the
		current price with the settings' offset."""
		s = self.settings
		if self.stop is None or not self.entries or not s.stop_entries or (s.stop_offset <= 0 and not self.limit_offsets):
			return []
		side = bracket.side_of(self.entries, self.stop)
		price = self.session.price(self.symbol, side) if side else None
		if price is None:
			return []
		p = bracket.plan(self.entries, self.stop, 1.0, self.r_multiple, price=price, stop_offset=s.stop_offset,
			offset_percent=s.offset_percent, limit_offsets=self.limit_offsets)
		return [(i, b.limit) for i, b in enumerate(p.brackets) if b.kind == "stop_limit" and b.limit is not None]

	def plan_lines(self) -> None:
		self.dragging_level = False
		# a stop limit's limit lies a few cents from its entry: its drag line first, so it wins where they overlap
		# (the first item takes the hover); dragged, its distance from the entry is kept (limit_offsets)
		limits = self._plan_limits()                 # only with a stop and entries
		if limits:
			sign = 1.0 if bracket.side_of(self.entries, self.stop) == "buy" else -1.0
			for i, limit in limits:
				moved = self._drag_level(1200 + i, limit)
				if moved != limit:
					dollars = max(0.0, sign * (moved - self.entries[i]))
					per_share = abs(self.entries[i] - self.stop)
					# in the setting's unit: a percentage of the risk per share scales when entry or stop move
					self.limit_offsets[i] = round(dollars / per_share * 100 if self.settings.offset_percent and per_share
						else dollars, 4)
		# labels further left than the order labels: a level and an order at one price stay readable
		for i, e in enumerate(self.entries):
			self.hline(e, self._plan_line("plan_entry"), label=f"Entry {i + 1}", label_fill=self._dark("plan_entry"),
				label_right=230, owner=f"level{1000 + i}")
			self.entries[i] = self._drag_level(1000 + i, e)
		if self.stop is not None:
			self.hline(self.stop, self._plan_line("plan_stop"), label="Stoploss", label_fill=self._dark("plan_stop"),
				label_right=230, owner="level1100")
			self.stop = self._drag_level(1100, self.stop)
		for i, tp in enumerate(self.plan_tps()):        # one per entry, in its order (Add bracket's: no entry)
			self.hline(tp, self._plan_line("plan_target"), label=f"Target {i + 1}" if self.entries else "Target",
				label_fill=self._dark("plan_target"), label_right=230)
		# its label further left than the entry's, so both stay readable
		for i, limit in self._plan_limits():
			self.hline(limit, self._styled_plan_line("plan_limit"), label=f"Stop Limit {i + 1}",
				label_fill=self._dark("plan_limit"), label_right=330, owner=f"level{1200 + i}")

	def _plan_line(self, name: str) -> LineStyle:
		"""A planned level's style, always shown: switched off, the level would be invisible but still set."""
		return msgspec.structs.replace(self._styled_plan_line(name), show=True)

	def _styled_plan_line(self, name: str) -> LineStyle:
		"""A planned line in its color and width, in the style of all planned lines (Settings: plan_style)."""
		return msgspec.structs.replace(self.settings.line(name), style=self.settings.plan_style)

	def _dark(self, name: str) -> imgui.ImVec4:
		"""The label box of a planned level: its line color, darker."""
		c = self.host.hex(self.settings.line(name).color)
		return imgui.ImVec4(c.x * 0.6, c.y * 0.6, c.z * 0.6, c.w)

	def _drag_level(self, id: int, price: float) -> float:
		if not self.trading:
			return price
		drag = self._drag_y(f"level{id}", id, price)
		if drag is None:
			return price
		changed, value, hovered, held = drag
		if held:
			self.dragging_level = True
		return bracket.round_price(value) if changed else price
