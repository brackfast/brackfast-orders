"""The order panel next to the chart: risk, R multiple, the brackets the clicked levels make, and
the buttons that send them (limit at the levels, or market now), each as [1] [2] ... brackets."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Protocol

from imgui_bundle import imgui

from brackfast_gateway.protocol import FINAL, CancelAll, CancelOrder, ClosePosition, FlattenAll, SubmitBracket, SubmitOco

from . import bracket, partial, settings as settings_mod
from .look import button
from .chart import BUY, SELL, fmt_price, rgba
from .session import Session
from .settings import OrderSettings

GREY = rgba("#90A4AE")
WARN = rgba("#FFB300")
RED = rgba("#EF5350")
GREEN = rgba("#26A69A")
EXIT = rgba("#FF9800")                         # the Add Bracket buttons (orange, as stop losses)
EXIT_OFF = rgba("#8A5300")                     # ... while they can not be sent: a darker orange
FLATTEN = rgba("#F23645")                      # Flatten Account: red as the sell buttons, white text
FLATTEN_HOVER = rgba("#F55A67")
FLATTEN_ACTIVE = rgba("#C22B37")
FLATTEN_TEXT = rgba("#FFFFFF")
BUTTON_W = 101                                # the panel's buttons, two side by side
FIELD_W = 70                                   # its input fields (their labels to the right)


def panel_width() -> float:
	"""The panel as wide as two buttons side by side, plus its padding and border."""
	style = imgui.get_style()
	return 2 * BUTTON_W + style.item_spacing.x + 2 * style.window_padding.x + 2 * style.child_border_size


def fitting(labels: list[str], width: float) -> str:
	"""The first label that fits a button ``width`` wide (its frame padding included), else the last one."""
	pad = 2 * imgui.get_style().frame_padding.x
	return next((t for t in labels if imgui.calc_text_size(t).x + pad <= width), labels[-1])

LEVEL_HINTS = {"entry": "entry level (more clicks: more entries)", "stop": "stop level", "clear": "clear the levels"}
HOTKEYS = [                                    # (keys, action): the [Hotkeys] tooltip, after the configured ones
	("Drag a line", "move a level or an order"),
	("Click x on a label", "cancel the order / close the position"),
	("Drag the chart", "move it"),
	("Wheel", "zoom the time axis (the right edge stays)"),
	("CTRL+Wheel", "zoom the time axis around the mouse"),
	("Double-click the chart", "the newest bars, auto-scale"),
	("Drag / wheel price axis", "scale prices"),
	("Double-click price axis", "auto-scale prices"),
	("Drag the time axis", "zoom the time axis"),
	("Type a number", "timeframe (5, 45m, 2h, 1d), Enter"),
	("Type a letter", "symbol, Enter"),
]


def key_label(name: str) -> str:
	"""A hotkey's key as shown ("F5", "Page Up"), "none" without one."""
	key = getattr(imgui.Key, name, None) if name else None
	return imgui.get_key_name(key) if key is not None else "none"


OFFSET_HELP = (                                # the offset field's tooltip: text, examples, text
	"Entry levels beyond the current price (breakouts) go in as stop limit orders.\n"
	"The offset sets the limit price, beyond the stop price:",
	[("0.05", "a dollar amount: the limit 5 cents beyond the stop"),
		("10%", "a percentage of the risk per share (entry to stoploss):\n"
			"entry 100.00 and stoploss 99.00 give the limit 100.10"),
		("0", "a plain stop order, no limit")],
	"A larger offset fills more surely in a fast move; the limit caps the price you pay.",
)


def in_this_window() -> None:
	"""Before begin_popup_modal: the dialog drawn inside the current window's OS window. On its own (a modal
	gets an OS window of its own, io.config_viewports_no_auto_merge) a click on Brackfast puts it behind."""
	imgui.set_next_window_viewport(imgui.get_window_viewport().id_)


TITLE_MARGIN = 4.0                                 # px above and below a dialog's title, beyond the frame padding


def begin_dialog(name: str, flags: int) -> bool:
	"""begin_popup_modal with a taller title bar: imgui sizes it from the frame padding when the window begins, so
	the padding is larger only for that."""
	pad = imgui.get_style().frame_padding
	imgui.push_style_var(imgui.StyleVar_.frame_padding, imgui.ImVec2(pad.x + TITLE_MARGIN, pad.y + TITLE_MARGIN))
	opened = imgui.begin_popup_modal(name, None, flags)[0]
	imgui.pop_style_var()
	return opened


def clicked_outside() -> bool:
	"""In a popup (between begin_popup_modal and end_popup): a mouse click outside it, so it should close.
	Outside: not over it nor over a popup of its own (a combo's list, a color picker), which may reach past
	its edge (an entry there, clicked, closed the dialog). Not on its first frame: the click that opened it
	is outside it too. A click back on the dialog while one of its popups is open (a color picker) is not
	outside either: imgui closes that popup only at the end of the click's frame, the dialog counts as
	blocked by it until then (that click closed the dialog)."""
	if imgui.is_window_appearing() or not (imgui.is_mouse_clicked(imgui.MouseButton_.left)
			or imgui.is_mouse_clicked(imgui.MouseButton_.right)):
		return False
	if not imgui.is_window_focused(imgui.FocusedFlags_.root_and_child_windows):
		return False
	# root_and_child_windows takes the popups opened from it in (imgui's popup hierarchy)
	return not imgui.is_window_hovered(imgui.HoveredFlags_.root_and_child_windows
		| imgui.HoveredFlags_.allow_when_blocked_by_active_item | imgui.HoveredFlags_.allow_when_blocked_by_popup)


class Levels(Protocol):
	"""What the panel needs of a chart (Brackfast Orders' ChartView, Brackfast Charts' levels of a symbol): its symbol,
	the bracket levels clicked into it, a request from its order lines (an x clicked, a line dropped through the
	market), and what to do once orders went out."""
	symbol: str
	entries: list[float]
	stop: float | None
	limit_offsets: dict[int, float]
	close_request: tuple[list, str, bool] | None
	r_multiple: float

	def clear_levels(self) -> None: ...

	def orders_sent(self) -> None: ...


SPLIT_WAIT = 15.0                              # s: a split's old bracket must be cancelled by then, else nothing is sent
SPLIT_SECOND = 1.5                             # s: the bracket's other order cancelled too when still working by then


@dataclass
class SplitJob:
	"""Split Bracket after the confirmation: the old bracket's orders cancelled, then (once both are final and the
	position is unchanged) the new brackets sent. ``_advance_split`` moves it on each frame."""
	symbol: str
	position_qty: float
	cancel: list[str]
	brackets: list[SubmitOco]
	deadline: float = 0.0                      # time.monotonic(); set when the cancel goes out
	second_at: float = 0.0                     # time.monotonic(): the other order cancelled too if still working then


class BracketPanel:
	def __init__(self, session: Session, chart: Levels, settings: OrderSettings,
			save: Callable[[], None] | None = None) -> None:
		self.session = session
		self.chart = chart
		self.settings = settings
		# a setting changed in the panel (Risk, R, TIF ...): written at once. Brackfast Orders: its settings file; another
		# program hands its own
		self._save = save or (lambda: settings_mod.save(self.settings))
		self._pending: list | None = None              # commands waiting for the confirmation
		self._pending_text = ""
		self._offset_text: str | None = None             # the offset field while it is typed in
		self._split: SplitJob | None = None              # a Split Bracket under way
		self.partial = None                              # Cancel Partial's PartialWatch (the app's)
		self._bw = float(BUTTON_W)                       # a button's width, two side by side (set by draw)
		self.center: imgui.ImVec2 | None = None          # Brackfast Orders' window's center (the app's): Confirm opens there
		self._open_confirm = False                       # _confirm asked: the popup opens in _confirm_popup
		self.popup_outside = False                       # the program draws _confirm_popup itself (Brackfast Orders' tabs:
		                                                 # the Order tab's orders are confirmed by it too)
		self.named = False                               # the heading names the symbol ("Bracket AAPL": Brackfast Charts,
		                                                 # whose panel serves several charts)

	def draw(self) -> None:
		s, chart = self.settings, self.chart
		if chart.close_request is not None:          # an x on an order's / the position's label in the chart
			cmds, text, ask = chart.close_request
			chart.close_request = None
			self._confirm(cmds, text, ask=ask)
		chart.r_multiple = s.r_multiple
		self._advance_split()
		symbol = chart.symbol
		# the buttons: two side by side across the panel's width (Brackfast Charts' panel can be made wider)
		self._bw = max(BUTTON_W, (imgui.get_content_region_avail().x - imgui.get_style().item_spacing.x) / 2)
		imgui.text(f"Bracket {symbol}" if self.named and symbol else "Bracket")
		self._hotkeys()
		imgui.separator()

		imgui.set_next_item_width(FIELD_W)
		changed, risk = imgui.input_float("Risk per Trade $", s.risk, 0.0, 0.0, "%.0f")
		if changed:
			s.risk = max(1.0, min(risk, s.max_risk))
			self._save()
		if s.risk >= s.max_risk:
			imgui.same_line()
			imgui.text_colored(RED, f"max {s.max_risk:,.0f}")
		imgui.set_next_item_width(FIELD_W)
		changed, r = imgui.input_float("Target Reward/Risk", s.r_multiple, 0.0, 0.0, "%.2f")
		if changed:
			s.r_multiple = max(0.1, min(r, 20.0))
			self._save()
		if s.stop_entries:                                  # Settings: stop orders for entries beyond the price
			self._offset_field()
		imgui.set_next_item_width(FIELD_W)
		tifs = ["day", "gtc"]                            # the protocol's values; shown in capitals
		changed, i = imgui.combo("Time in Force", tifs.index(s.tif) if s.tif in tifs else 0, [v.upper() for v in tifs])
		if changed:
			s.tif = tifs[i]
			self._save()
		imgui.set_next_item_width(FIELD_W)
		changed, pct = imgui.input_float("Cancel Partial % TP", s.partial_cancel_pct, 0.0, 0.0,
			"%.0f" if s.partial_cancel_pct > 0 else "off")
		if changed:
			s.partial_cancel_pct = max(0.0, min(pct, 99.0))
			self._save()
		# the field used (a value entered, the same one again, or only Enter in it): the lines removed with their x come
		# back, at their levels (a new value is for brackets without a level: partial.py). On leaving it, not on an
		# edit: typed fast, "50" over "50" is no edit for imgui
		if (changed or imgui.is_item_deactivated()) and self.partial is not None and self.partial.off:
			self.partial.restore()
		if imgui.is_item_hovered():
			imgui.set_tooltip("A bracket's entry partly filled and the price this far from the entry toward the target\n"
				"(percent of the way): the rest of the entry is cancelled, and the shares bought get exits of their\n"
				"own at the bracket's target and stop. A line on the chart shows each bracket's level; drag it to\n"
				"move that bracket's level, its x removes it (Enter in this field brings removed lines back).\n"
				"A new value is for brackets without a level; existing levels stay.\n"
				"0: off. Works while Brackfast Orders runs.")
		imgui.separator()

		side = bracket.side_of(chart.entries, chart.stop) if chart.stop is not None else None
		market_price = self.session.price(symbol, side) if side else None
		# at the levels: limit entries, stop entries for the levels beyond the current price (breakouts)
		limit = bracket.plan(chart.entries, chart.stop, s.risk, s.r_multiple,
			price=market_price if s.stop_entries else None, stop_offset=s.stop_offset, limit_offsets=chart.limit_offsets,
			offset_percent=s.offset_percent, current=market_price, stop_entries=s.stop_entries)
		# market: only from a stop alone (no entry lines), entered now, the side from the current price (above the
		# stop: long); with an entry line set the market buttons are disabled
		ask, bid = self.session.price(symbol, "buy"), self.session.price(symbol, "sell")
		markets = [bracket.stop_market_plan(chart.stop, s.risk, s.r_multiple, ask=ask, bid=bid, parts=parts)
			for parts in range(1, s.max_entries + 1)]
		market = markets[0]
		if not chart.entries:
			side = market.side

		if side:
			imgui.text_colored(BUY if side == "buy" else SELL, "LONG" if side == "buy" else "SHORT")
		else:
			imgui.text("")                           # its line kept: the buttons below do not move
		ready = self.session.ready and bool(symbol)
		blocked = self.session.open_blocked if ready else ""     # the daily loss limit reached
		# each button, under it its plan (orders in the tooltip) or why it can not send
		# Limit Buy [1] [2] ... [max_entries]: one entry level split into that many brackets; k levels: only [k]
		levels_label = bracket.ENTRY_KINDS.get(limit.kind, "Entry")
		count = max(s.max_entries, len(chart.entries))
		limits = [bracket.plan(chart.entries, chart.stop, s.risk, s.r_multiple, price=market_price if s.stop_entries
			else None, stop_offset=s.stop_offset, limit_offsets=chart.limit_offsets, offset_percent=s.offset_percent,
			parts=parts, current=market_price, stop_entries=s.stop_entries) for parts in range(1, count + 1)]
		self._count_buttons(f"{levels_label} {self._verb(limit)}".rstrip(), limit.side, limits, ready and not blocked,
			levels_label, "limit")
		offline = ("no symbol" if not symbol else "" if self.session.ready else
			"not connected to the gateway" if not self.session.connected else "waiting for the gateway") or blocked
		y0 = imgui.get_cursor_pos_y()
		self._plan_line(limit, offline or self._keys(limit.problem))
		self._two_lines(y0)
		with_entries = bool(chart.entries)
		self._count_buttons("Market" if with_entries else f"Market {self._verb(market)}".rstrip(),
			None if with_entries else market.side, markets, ready and not blocked and not with_entries, "Market", "market")
		y0 = imgui.get_cursor_pos_y()
		if offline or chart.stop is None and not with_entries:
			pass                                     # the reason is above already
		elif with_entries:
			self._plan_line(None, "Market: only with a stop alone, no entry line")
		else:
			at = f"@~{fmt_price(market.brackets[0].entry)}" if market.brackets else ""
			self._plan_line(market, self._keys(market.problem), at)
		self._two_lines(y0)
		imgui.begin_disabled(not (chart.entries or chart.stop is not None))     # only with levels to clear
		if button("Clear Levels", imgui.ImVec2(self._bw, 0)):
			chart.clear_levels()
		imgui.end_disabled()
		imgui.separator()

		working = self.session.working_orders(symbol)
		position = self.session.positions.get(symbol)
		if position is not None:
			imgui.text(f"Position {position.qty:g} @ {fmt_price(position.avg_price)}")
			if self.settings.show_position_pl:
				imgui.same_line()
				imgui.text_colored(GREEN if position.unrealized_pl >= 0 else RED, f"{position.unrealized_pl:+,.2f}")
			self._add_bracket(symbol, position, working, ready)
		# Cancel Orders / Close Position at the panel's bottom edge (after the rest when it scrolls)
		spacing = imgui.get_style().item_spacing.y
		row_h = 1 + 2 * (spacing + imgui.get_frame_height())        # the separator, then two rows of buttons
		room = imgui.get_content_region_avail().y - row_h - spacing
		if room > 0:
			imgui.set_cursor_pos_y(imgui.get_cursor_pos_y() + room)
		imgui.separator()
		imgui.begin_disabled(not (ready and working))
		# many orders: "Cancel Orders (12)" is wider than the button, then "Cancel (12)"
		full = f"Cancel Orders ({len(working)})"
		label = fitting([full, f"Cancel ({len(working)})"], self._bw)
		if button(f"{label}###cancel_orders", imgui.ImVec2(self._bw, 0)):
			self.session.send(CancelAll(symbol=symbol))
		if label != full and imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled):
			imgui.set_tooltip(f"Cancel the {len(working)} working {symbol} orders")
		imgui.end_disabled()
		imgui.same_line()
		imgui.begin_disabled(not (ready and position is not None))
		if button("Close Position", imgui.ImVec2(self._bw, 0)):
			self._confirm([ClosePosition(symbol=symbol)], f"Close the {symbol} position ({position.qty:g}) at market?"
				if position else "", force=True)
		imgui.end_disabled()
		every_order, positions = self.session.working_orders(), self.session.positions
		imgui.begin_disabled(not (self.session.ready and (every_order or positions)))
		# red with white text: it acts on the whole account
		imgui.push_style_color(imgui.Col_.button, FLATTEN)
		imgui.push_style_color(imgui.Col_.button_hovered, FLATTEN_HOVER)
		imgui.push_style_color(imgui.Col_.button_active, FLATTEN_ACTIVE)
		imgui.push_style_color(imgui.Col_.text, FLATTEN_TEXT)
		clicked = button("Flatten Account", imgui.ImVec2(2 * self._bw + imgui.get_style().item_spacing.x, 0))
		imgui.pop_style_color(4)
		if clicked:
			self._confirm([FlattenAll()], f"Flatten the account:\nCancel all {len(every_order)} orders and close all "
				f"{len(positions)} positions at market?", force=True)
		if imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled):
			imgui.set_tooltip("Every symbol of the account: its working orders cancelled, its positions\n"
				"closed at market")
		imgui.end_disabled()
		if not self.popup_outside:
			self._confirm_popup()

	def _count_buttons(self, label: str, side: str | None, plans: list[bracket.Plan], active: bool, kind: str,
			key: str) -> None:
		"""``label [1]``, then [2] ... [n]: button n sends ``plans[n - 1]`` (n brackets), enabled while that plan is ok
		(Limit: one entry level split into n; k levels: only [k]. Market with a stop alone: as many as wanted). The
		row as wide as two buttons; small buttons that do not fit go on to a second row (many entry levels allowed)."""
		def tooltip(parts: int) -> str:
			p = plans[parts - 1]
			if not p.brackets or not (active or not p.ok):
				return ""
			return (f"{parts} bracket{'s' if parts > 1 else ''}: {' + '.join(str(b.qty) for b in p.brackets)} shares"
				if p.ok else self._keys(p.problem))

		clicked = self._button_row(label, list(range(1, len(plans) + 1)), side, key,
			lambda parts: active and plans[parts - 1].ok, tooltip)
		if clicked is not None:
			self._send(plans[clicked - 1], kind)

	def _button_row(self, label: str, counts: list[int], side: str | None, key: str, enabled, tooltip) -> int | None:
		"""``label [counts[0]]``, then a small button per further count: the count clicked, else None. ``enabled`` /
		``tooltip``: per count. The row as wide as two buttons; small buttons that do not fit go on to a second row
		(many entry levels allowed). ``side``: the buttons' color (``_side_button``)."""
		style = imgui.get_style()
		wide = 2 * self._bw + style.item_spacing.x
		gap, pad = 2.0, 2.0                        # between the small buttons, their text's padding
		n = len(counts)
		first = f"{label} [{counts[0]}]"
		first_w = wide if n == 1 else max(self._bw, imgui.calc_text_size(first).x + 2 * style.frame_padding.x)
		small_min = imgui.calc_text_size(f"[{counts[-1]}]").x + 2 * pad + 4
		small = max(small_min, (wide - first_w - (n - 1) * gap) / (n - 1)) if n > 1 else 0.0
		x = first_w                                # the row's width so far
		out = None
		for i, count in enumerate(counts):
			w = first_w if i == 0 else small
			if i:
				if x + gap + w <= wide + 0.5:
					imgui.same_line(0, gap)
					x += gap + w
				else:                                # on to the next row
					x = w
			on = enabled(count)
			imgui.begin_disabled(not on)
			if i:
				imgui.push_style_var(imgui.StyleVar_.frame_padding, imgui.ImVec2(pad, style.frame_padding.y))
			color = side if side not in ("exit", "exit_off") else ("exit" if on else "exit_off")
			if self._side_button(f"{first}###{key}{count}" if i == 0 else f"[{count}]###{key}{count}", color, w):
				out = count
			if i:
				imgui.pop_style_var()
			imgui.end_disabled()
			text = tooltip(count)
			if text and imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled):
				imgui.set_tooltip(text)
		return out

	def _keys(self, text: str) -> str:
		"""bracket's texts name the default clicks: as configured (Settings: Hotkeys)."""
		s = self.settings
		for default, action in (("SHIFT+Click", "entry"), ("CTRL+Click", "stop"), ("Esc", "clear")):
			text = text.replace(default, settings_mod.binding_label(s.binding(action)))
		return text

	def _add_bracket(self, symbol: str, position, working: list, ready: bool) -> None:
		"""Exits for the position, one cancelling the other: the stop level and a take profit Target Reward/Risk
		times the stop's distance beyond the average price; for the shares working exits do not cover yet."""
		chart = self.chart
		side = "sell" if position.qty > 0 else "buy"
		p = bracket.exit_plan(position.qty, position.avg_price, chart.stop, self.settings.r_multiple,
			self.session.price(symbol, side))
		# the shares working exits do not cover yet: the brackets are for these (all of them without exits)
		covered = bracket.covered_qty(working, side)
		uncovered = int(abs(position.qty) - covered)
		if covered and uncovered > 0:
			p = bracket.exit_plan(uncovered if position.qty > 0 else -uncovered, position.avg_price, chart.stop,
				self.settings.r_multiple, self.session.price(symbol, side))
		problem = p.problem if uncovered > 0 else f"all {abs(position.qty):g} shares of the position have exit orders"
		split = bracket.split_plan(working, position.qty) if uncovered <= 0 else None
		if split is not None:                          # one bracket for the whole position: Split Bracket [2] [3] ...
			self._split_bracket(symbol, position, split, ready)
			return
		# [1] [2] [3]: the position in that many brackets (the same stop and target), exactly its size together
		small = (self._bw - imgui.get_style().item_spacing.x) / 2
		for parts in (1, 2, 3):
			if parts > 1:
				imgui.same_line()
			active = ready and not problem and parts <= p.qty
			imgui.begin_disabled(not active)
			label = "Add Bracket [1]" if parts == 1 else f"[{parts}]###bracket{parts}"
			if self._side_button(label, "exit" if active else "exit_off", self._bw if parts == 1 else small):
				qtys = bracket.split_qty(p.qty, parts)
				text = (f"Add {parts} bracket{'s' if parts > 1 else ''} to the {symbol} position: {side} "
					f"{' + '.join(str(q) for q in qtys)}, take profit {fmt_price(p.take_profit)}, "
					f"stop loss {fmt_price(p.stop)}, risk {p.risk:,.2f}?")
				self._confirm(bracket.exit_commands(p, symbol, tif=self.settings.tif, parts=parts), text)
			imgui.end_disabled()
			if imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled) and not problem and parts <= p.qty:
				imgui.set_tooltip(f"{parts} bracket{'s' if parts > 1 else ''}: "
					f"{' + '.join(str(q) for q in bracket.split_qty(p.qty, parts))} shares")
		imgui.push_text_wrap_pos(0.0)
		if problem:
			imgui.text_colored(WARN, self._keys(problem))
		else:
			shares = f"{p.qty} of {abs(position.qty):g} Shares ({covered:g} with Exits)" if covered else f"{p.qty} Shares"
			imgui.text_colored(GREY, f"{shares}, Target {fmt_price(p.take_profit)}, Stop {fmt_price(p.stop)}")
		imgui.pop_text_wrap_pos()

	def _split_bracket(self, symbol: str, position, split: bracket.SplitPlan, ready: bool) -> None:
		"""Split Bracket [2] [3] ...: the position's one bracket sent again as that many with its prices, the shares
		split as Add Bracket's. Cancelled first, so for a moment the position has no exits (the broker refuses new exits
		for shares the old ones still hold)."""
		busy = self._split is not None
		counts = list(range(2, max(3, self.settings.max_entries) + 1))

		def tooltip(parts: int) -> str:
			if parts > split.qty:
				return ""
			return f"{parts} brackets: {' + '.join(str(q) for q in bracket.split_qty(split.qty, parts))} shares"

		parts = self._button_row("Split Bracket", counts, "exit", "split",
			lambda parts: ready and not busy and parts <= split.qty, tooltip)
		if parts is not None:
			qtys = bracket.split_qty(split.qty, parts)
			job = SplitJob(symbol, position.qty, split.cancel, bracket.split_commands(split, symbol, parts))
			self._confirm([job], f"Split the {symbol} bracket into {parts}: {split.side} {' + '.join(map(str, qtys))},\n"
				f"take profit {fmt_price(split.take_profit)}, stop loss {fmt_price(split.stop)}?\n"
				"The bracket is cancelled first: for a moment the position has no exits.")
		imgui.push_text_wrap_pos(0.0)
		if busy:
			imgui.text_colored(WARN, "splitting the bracket ...")
		else:
			imgui.text_colored(GREY, f"{split.qty} Shares in 1 Bracket, Target {fmt_price(split.take_profit)}, "
				f"Stop {fmt_price(split.stop)}")
		imgui.pop_text_wrap_pos()

	def _start_split(self, job: SplitJob) -> None:
		if self._split is not None:
			return
		self._split = job
		now = time.monotonic()
		job.deadline, job.second_at = now + SPLIT_WAIT, now + SPLIT_SECOND
		# one order of the bracket: the broker cancels the other with it (one cancels the other); a cancel for the
		# second as well was refused ("order pending cancel", Alpaca). _advance_split cancels it if it stays working.
		self.session.send(CancelOrder(id=job.cancel[0]))
		self.session.note("info", f"{job.symbol}: splitting the bracket into {len(job.brackets)}: cancelling "
			f"{job.cancel[0]} (with {', '.join(job.cancel[1:])})")

	def _advance_split(self) -> None:
		"""Each frame while a split is under way: once the old bracket's orders are final, the new brackets go out,
		unless an exit filled or the position changed meanwhile (then nothing is sent). The bracket's other order is
		cancelled on its own when it is still working ``SPLIT_SECOND`` after the first one's cancel."""
		job = self._split
		if job is None:
			return
		session = self.session
		orders = [session.orders.get(i) for i in job.cancel]
		position = session.positions.get(job.symbol)
		stop = ""
		if not session.ready:
			stop = "the connection to the gateway was lost"
		elif any(o is not None and (o.status == "filled" or o.filled_qty) for o in orders):
			stop = "an exit filled meanwhile"
		elif all(o is None or o.status in FINAL for o in orders):
			if position is None or position.qty != job.position_qty:
				stop = "the position changed meanwhile"
			else:
				self._split = None
				for cmd in job.brackets:
					session.send(cmd)
				session.note("info", f"{job.symbol}: bracket split, sent "
					f"{' + '.join(f'{c.qty:g}' for c in job.brackets)} ({', '.join(c.id for c in job.brackets)})")
				return
		elif time.monotonic() > job.deadline:
			stop = f"the bracket was not cancelled within {SPLIT_WAIT:g} s"
		elif job.second_at and time.monotonic() > job.second_at:
			job.second_at = 0.0                  # once: the other order still working, cancelled on its own
			for order_id, o in zip(job.cancel[1:], orders[1:]):
				if o is not None and o.status not in FINAL:
					session.send(CancelOrder(id=order_id))
					session.note("info", f"{job.symbol}: {order_id} still working, cancelled too")
		if stop:
			self._split = None
			session.note("warning", f"{job.symbol}: split stopped, no new brackets sent: {stop}. Check the "
				"position's exits (Add Bracket protects shares without exits).")

	def _offset_field(self) -> None:
		"""The stop limit offset: dollars ("0.05") or a percentage of the risk per share ("10%"). Taken while it
		is valid; red while it is not, and back to the setting when left."""
		s = self.settings
		shown = bracket.fmt_offset(s.stop_offset, s.offset_percent)
		text = self._offset_text if self._offset_text is not None else shown
		valid = bracket.parse_offset(text) is not None
		if not valid:
			imgui.push_style_color(imgui.Col_.text, RED)
		imgui.set_next_item_width(FIELD_W)
		changed, text = imgui.input_text("Stop Limit Offset", text)
		if imgui.is_item_deactivated_after_edit() and bracket.parse_offset(text) is not None:
			self.chart.limit_offsets.clear()         # typed and left (Enter, Tab): it sets every stop limit again
		if not valid:
			imgui.pop_style_color()
		if imgui.is_item_hovered() and imgui.begin_tooltip():
			intro, examples, outro = OFFSET_HELP
			imgui.text(intro)
			if imgui.begin_table("offset_help", 2, imgui.TableFlags_.sizing_fixed_fit):
				for value, meaning in examples:
					imgui.table_next_row()
					imgui.table_next_column()
					imgui.text_colored(GREY, value)
					imgui.table_next_column()
					imgui.text(meaning)
				imgui.end_table()
			imgui.text(outro)
			imgui.end_tooltip()
		if imgui.is_item_active():
			self._offset_text = text
			parsed = bracket.parse_offset(text)
			if changed and parsed is not None:
				s.stop_offset, s.offset_percent = round(parsed[0], 4), parsed[1]
				self._save()
		else:
			self._offset_text = None

	def _hotkeys(self) -> None:
		"""'[Hotkeys]' at the right of the row; hovered, the table of keys (Settings: Hotkeys) and mouse actions."""
		text = "[Hotkeys]"
		imgui.same_line()
		imgui.set_cursor_pos_x(imgui.get_cursor_pos_x() + imgui.get_content_region_avail().x - imgui.calc_text_size(text).x)
		imgui.text_colored(GREY, text)
		if not imgui.is_item_hovered() or not imgui.begin_tooltip():
			return
		flags = imgui.TableFlags_.sizing_fixed_fit | imgui.TableFlags_.borders_inner_h
		if imgui.begin_table("hotkeys", 2, flags):
			for keys, action in self._hotkey_rows():
				imgui.table_next_row()
				imgui.table_next_column()
				imgui.text_colored(GREY, keys)
				imgui.table_next_column()
				imgui.text(action)
			imgui.end_table()
		imgui.end_tooltip()

	def _hotkey_rows(self) -> list[tuple[str, str]]:
		"""The [Hotkeys] tooltip's rows (keys, action): Brackfast Orders' keyboard actions, the level actions, its mouse.
		Another program's panel gives its own."""
		keyboard = [(key_label(self.settings.hotkey(a)), label) for a, (label, _d) in settings_mod.HOTKEY_ACTIONS.items()
			if self.settings.hotkey(a)]
		levels = [(settings_mod.binding_label(self.settings.binding(a)), LEVEL_HINTS[a]) for a in LEVEL_HINTS]
		return keyboard + levels + HOTKEYS

	@staticmethod
	def _side_button(label: str, side: str | None, width: float = BUTTON_W) -> bool:
		"""A send button in the side's color, as the chart's buy / sell orders: blue to buy, red to sell, orange for
		exits ("exit", "exit_off" while they can not be sent: darker); half as high again as the other buttons."""
		size = imgui.ImVec2(width, imgui.get_frame_height() * 1.5)
		color = {"buy": BUY, "sell": SELL, "exit": EXIT, "exit_off": EXIT_OFF}.get(side or "")
		if color is None:
			return button(label, size)
		lighter = imgui.ImVec4(min(color.x * 1.2, 1.0), min(color.y * 1.2, 1.0), min(color.z * 1.2, 1.0), color.w)
		darker = imgui.ImVec4(color.x * 0.8, color.y * 0.8, color.z * 0.8, color.w)
		imgui.push_style_color(imgui.Col_.button, color)
		imgui.push_style_color(imgui.Col_.button_hovered, lighter)
		imgui.push_style_color(imgui.Col_.button_active, darker)
		imgui.push_style_color(imgui.Col_.text, imgui.ImVec4(1, 1, 1, 1))
		clicked = button(label, size)
		imgui.pop_style_color(4)
		return clicked

	@staticmethod
	def _verb(p: bracket.Plan | None) -> str:
		if p is None or p.side is None:
			return ""
		return "Buy" if p.side == "buy" else "Sell"

	@staticmethod
	def _two_lines(y0: float) -> None:
		"""Below a send button its message takes two lines' room, whether it has none, one or two: the panel below
		does not move when it changes."""
		end = y0 + 2 * imgui.get_text_line_height_with_spacing()
		if imgui.get_cursor_pos_y() < end:
			imgui.set_cursor_pos_y(end)

	def _plan_line(self, p: bracket.Plan | None, problem: str, at: str = "") -> None:
		"""Under a send button: why it can not send (``problem``), else its plan in a line; the plan's orders (type,
		qty, entry, target, stop, risk) in the line's tooltip, to keep the panel short."""
		imgui.push_text_wrap_pos(0.0)
		if problem or p is None:
			imgui.text_colored(WARN, problem)
			imgui.pop_text_wrap_pos()
			return
		shares = f"{p.qty}{at}" if at else f"{p.qty} Shares"           # market: "20@~771.25"
		imgui.text_colored(GREY, f"[{len(p.brackets)}] {shares}, Value {p.value:,.0f}")
		imgui.pop_text_wrap_pos()
		if not imgui.is_item_hovered() or not imgui.begin_tooltip():
			return
		flags = imgui.TableFlags_.borders_inner_h | imgui.TableFlags_.sizing_fixed_fit
		if imgui.begin_table("plan", 6, flags):
			for name in ("Type", "Qty", "Entry", "Target", "Stop", "Risk"):
				imgui.table_setup_column(name)
			imgui.table_headers_row()
			for b in p.brackets:
				imgui.table_next_row()
				kind = {"stop_limit": "Stop Lmt"}.get(b.kind) or bracket.ENTRY_KINDS[b.kind]
				for value in (kind, f"{b.qty}", fmt_price(b.entry), fmt_price(b.take_profit), fmt_price(b.stop),
						f"{b.risk:,.0f}"):
					imgui.table_next_column()
					imgui.text(value)
			imgui.end_table()
		imgui.end_tooltip()

	def _send(self, p: bracket.Plan, kind: str) -> None:
		cmds = bracket.commands(p, self.chart.symbol, tif=self.settings.tif)
		if not cmds:
			return
		text = (f"{kind} {'buy' if p.side == 'buy' else 'sell'} {p.qty} {self.chart.symbol} in {len(cmds)} "
			f"bracket(s), risk {p.risk:,.2f}?")
		self._confirm(cmds, text)

	def _confirm(self, cmds: list, text: str, *, force: bool = False, ask: bool | None = None) -> None:
		"""Send ``cmds``, or first ask: ``force``, ``ask`` (when given), else the live / paper setting."""
		live = self.session.environment == "live"
		if ask is None:
			ask = self.settings.confirm_live if live else self.settings.confirm_paper
		ask = ask or force
		if not ask:
			self._dispatch(cmds)
			return
		self._pending = cmds
		self._pending_text = text + ("\n\nLIVE ACCOUNT" if live else "")
		self._open_confirm = True                    # opened where the popup is drawn (_confirm_popup): the same id

	def _dispatch(self, cmds: list) -> None:
		for level in [cmd for cmd in cmds if isinstance(cmd, partial.SetLevel)]:     # Cancel Partial's level, confirmed
			if self.partial is not None:
				self.partial.set_pct(level.entry_id, level.pct, f"cancel partial at {fmt_price(level.level)} for "
					f"{level.entry_id}, confirmed: it starts now")
		cmds = [cmd for cmd in cmds if not isinstance(cmd, partial.SetLevel)]
		jobs = [cmd for cmd in cmds if isinstance(cmd, SplitJob)]
		cmds = [cmd for cmd in cmds if not isinstance(cmd, SplitJob)]
		for job in jobs:
			self._start_split(job)
		for cmd in cmds:
			self.session.send(cmd)
		if any(isinstance(cmd, (SubmitBracket, SubmitOco)) for cmd in cmds):
			self.chart.orders_sent()             # the levels cleared: the orders' own lines take over
		for cmd in cmds:
			self.session.note("info", f"sent {type(cmd).__name__} {getattr(cmd, 'id', '') or getattr(cmd, 'symbol', '')}"
				.rstrip())

	def _confirm_popup(self) -> None:
		# at the window's center, as the app's dialogs: without a place imgui put it at the left (2026-12-02,
		# Flatten Account), going by the hidden main OS window
		if self._open_confirm:
			self._open_confirm = False
			imgui.open_popup("Confirm##orders")
		if self.center is not None:
			imgui.set_next_window_pos(self.center, imgui.Cond_.appearing, imgui.ImVec2(0.5, 0.5))
		in_this_window()
		if begin_dialog("Confirm##orders", imgui.WindowFlags_.always_auto_resize):
			if clicked_outside():                    # as Cancel
				self._pending = None
				imgui.close_current_popup()
			imgui.text(self._pending_text)
			# Send / Cancel centered under the text (the dialog is as wide as the text)
			buttons = 2 * 100 + imgui.get_style().item_spacing.x
			room = imgui.get_content_region_avail().x - buttons
			if room > 0:
				imgui.set_cursor_pos_x(imgui.get_cursor_pos_x() + room / 2)
			if button("Send", imgui.ImVec2(100, 0)) or imgui.is_key_pressed(imgui.Key.enter):
				if self._pending:
					self._dispatch(self._pending)
				self._pending = None
				imgui.close_current_popup()
			imgui.same_line()
			if button("Cancel", imgui.ImVec2(100, 0)) or imgui.is_key_pressed(imgui.Key.escape):
				self._pending = None
				imgui.close_current_popup()
			imgui.end_popup()
