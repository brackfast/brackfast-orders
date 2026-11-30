"""The chart: candles of one symbol and timeframe, the account's orders and position on it, and
bracket levels clicked into it.

	SHIFT+Click   entry level (up to 4)      CTRL+Click   stop level      ALT+Click   clear     (by default:
	              Settings -> Hotkeys sets each to a key held plus a left / right click, or a key alone)
	drag an order line          replace the order at the new price
	drag an entry / stop level  move it      double-click   fit the newest bars

x is the bar index (no gaps over nights and weekends); time labels come from the bars. The price
axis follows the visible bars and the levels. Call ``draw`` with the session's lock held.
"""
from __future__ import annotations

import ctypes
import math
import sys
import time
from datetime import datetime, timezone
from typing import Any

import msgspec
import numpy as np
from imgui_bundle import imgui, implot

from brackfast_gateway.protocol import FINAL, CancelOrder, ClosePosition, Order, ReplaceOrder

from . import bracket, partial
from .series import NY, POST, PRE, REGULAR, Series, session_kinds
from .session import Session
from .settings import ACTIVE_STATUSES, LEVEL_ACTIONS, MODIFIER_KEYS, LineStyle, Settings, binding_problem

if sys.platform == "win32":
	_get_key_state = ctypes.windll.user32.GetAsyncKeyState

	def _key_down(vk: int) -> bool:
		return bool(_get_key_state(vk) & 0x8000)
else:
	# X11 (and XWayland): the keyboard through XQueryKeymap; Windows' virtual keys -> left / right keysyms
	_X_KEYSYMS = {0x10: (0xFFE1, 0xFFE2), 0x11: (0xFFE3, 0xFFE4), 0x12: (0xFFE9, 0xFFEA)}
	_x11: Any = None                     # (libX11, display, {vk: keycodes}); False: no X11

	def _x11_open() -> Any:
		global _x11
		if _x11 is None:
			_x11 = False
			try:
				lib = ctypes.CDLL("libX11.so.6")
				lib.XOpenDisplay.restype = ctypes.c_void_p
				lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
				lib.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
				lib.XQueryKeymap.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
				display = lib.XOpenDisplay(None)
				if display:
					codes = {vk: [c for c in (lib.XKeysymToKeycode(display, s) for s in syms) if c]
						for vk, syms in _X_KEYSYMS.items()}
					_x11 = (lib, display, codes)
			except (OSError, AttributeError):
				pass
		return _x11

	def _key_down(vk: int) -> bool:
		x11 = _x11_open()
		if not x11:
			return False
		lib, display, codes = x11
		keys = ctypes.create_string_buffer(32)
		lib.XQueryKeymap(display, keys)
		return any(keys.raw[c >> 3] & (1 << (c & 7)) for c in codes.get(vk, ()))


def modifiers() -> tuple[bool, bool, bool]:
	"""Shift, Ctrl, Alt held: imgui's keys, or the keyboard's (Windows; X11 on Linux). imgui sees keys only
	while a Brackfast window has the focus, but the mouse (wheel, the first click) works over it without."""
	io = imgui.get_io()
	return (io.key_shift or _key_down(0x10), io.key_ctrl or _key_down(0x11), io.key_alt or _key_down(0x12))

VISIBLE_BARS = 140                       # bars shown after a fit
MIN_VISIBLE_BARS = 10                    # zoomed in at most this far
FRAME_PAD = 6                            # px between the chart frame's top / bottom edge and its panes
VOLUME_SHARE = 0.2                       # the volume pane's part of the chart's height
RIGHT_MARGIN = 8                         # empty bars right of the newest one
REPLACE_WAIT = 10.0                      # s a dragged order line waits for the gateway's new price


def rgba(hex_color: str, alpha: float = 1.0) -> imgui.ImVec4:
	""""#RRGGBB" or "#RRGGBBAA" (AA: opacity, FF = opaque); ``alpha`` multiplies the opacity."""
	h = hex_color.lstrip("#")
	if len(h) not in (6, 8):
		raise ValueError(f"color {hex_color!r}: #RRGGBB or #RRGGBBAA")
	a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
	return imgui.ImVec4(int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255, a * alpha)


def to_hex(c: imgui.ImVec4 | list[float]) -> str:
	"""A color as "#RRGGBB", or "#RRGGBBAA" when it is not opaque."""
	values = [c.x, c.y, c.z, c.w] if isinstance(c, imgui.ImVec4) else list(c) + [1.0] * (4 - len(c))
	digits = [round(max(0.0, min(1.0, v)) * 255) for v in values[:4]]
	return "#" + "".join(f"{d:02X}" for d in (digits if digits[3] < 255 else digits[:3]))


BUY = rgba("#2962FF")
SELL = rgba("#F23645")
TEXT_DARK = rgba("#101418")
INVISIBLE = imgui.ImVec4(0, 0, 0, 0)
WATERMARK = imgui.ImVec4(1.0, 1.0, 1.0, 0.07)
OHLCV_LABEL = rgba("#9598A1")
CROSS_BG = rgba("#363A45")                       # crosshair labels on the axes                    # the letters O H L C V (the values: in the candle's color)
_COLORS: dict[str, imgui.ImVec4] = {}          # "#RRGGBB" -> color, for the settings' colors


def u32(c: imgui.ImVec4) -> int:
	return imgui.color_convert_float4_to_u32(c)


def fmt_price(p: float) -> str:
	return f"{p:,.2f}" if p >= 1 else f"{p:.4f}"


def price_ticks(lo: float, hi: float, target: int = 8) -> list[float]:
	"""About ``target`` round prices in [lo, hi]: steps of 1, 2 or 5 x 10^n."""
	span = hi - lo
	if not span > 0:
		return [lo]
	raw = span / target
	magnitude = 10 ** math.floor(math.log10(raw))
	step = next(m * magnitude for m in (1, 2, 5, 10) if m * magnitude >= raw)
	first = math.ceil(lo / step) * step
	return [round(first + k * step, 10) for k in range(int((hi - first) / step) + 1)]


TICK = 0.01                                      # a bracket's orders at least this far apart while dragged (_bounds)
GRAB = 6.0                                       # px: a drag line's grab area (implot's thickness; a tag's own: its height)
PARTIAL_LABEL = 150.0                            # px: the first Cancel Partial label's distance from the right edge
PARTIAL_STEP = 120.0                             # px further left for each further bracket's (its link a column of its own)


def _line(dl: imgui.ImDrawList, a: imgui.ImVec2, b: imgui.ImVec2, col: int, width: float,
		dash: tuple[float, float] | None) -> None:
	"""A solid line, or dashes (on, off) along it (horizontal or vertical lines only)."""
	if dash is None:
		dl.add_line(a, b, col, width)
		return
	on, off = dash
	horizontal = abs(b.x - a.x) >= abs(b.y - a.y)
	start, end = (a.x, b.x) if horizontal else (a.y, b.y)
	t = start
	while t < end:
		t2 = min(t + on, end)
		if horizontal:
			dl.add_line(imgui.ImVec2(t, a.y), imgui.ImVec2(t2, a.y), col, width)
		else:
			dl.add_line(imgui.ImVec2(a.x, t), imgui.ImVec2(a.x, t2), col, width)
		t = t2 + off


def stack(ys: list[float], h: float, bottom: float) -> list[float]:
	"""Label centers (sorted, top to bottom) moved apart to at least ``h``; pushed down where they overlap,
	back up where they would pass ``bottom``."""
	out = list(ys)
	for i in range(1, len(out)):
		out[i] = max(out[i], out[i - 1] + h)
	if out and out[-1] > bottom:
		out[-1] = bottom
		for i in range(len(out) - 2, -1, -1):
			out[i] = min(out[i], out[i + 1] - h)
	return out


QUOTE_TAGS = ("ask", "last", "bid")               # their order on the axis, top to bottom, whatever their prices


def order_tags(items: list[tuple]) -> list[tuple]:
	"""Price tags (y, price, color, prefix, kind) top to bottom, by price; ask, last price and bid in that order
	among themselves. They lie within a pixel or two (BTC/USD): by their exact prices, each quote would reorder
	them, and overlapping tags stacked apart would trade places (a flicker). Their prices, highest first, go to
	ask, last, bid; the other tags sort around them as before."""
	quotes = sorted((t[1] for t in items if t[4] in QUOTE_TAGS), reverse=True)
	present = [k for k in QUOTE_TAGS if any(t[4] == k for t in items)]
	effective = dict(zip(present, quotes))
	rank = {k: i for i, k in enumerate(QUOTE_TAGS)}
	return sorted(items, key=lambda t: (-effective.get(t[4], t[1]), rank.get(t[4], 1)))


def visible_bars(xlim: tuple[float, float], n: int, half: float = 0.35) -> slice:
	"""The bars (index i, drawn from i - half to i + half) of which some part is between the x limits: they set the
	price and volume ranges, so a bar just outside (its slot partly in view, the candle not) must not count.
	``half`` 0.5: whole slots (the session shading)."""
	i0 = min(n, max(0, math.floor(xlim[0] - half) + 1))
	i1 = min(n, math.ceil(xlim[1] + half))
	return slice(i0, max(i0, i1))


def volume_top(vols: np.ndarray) -> float:
	"""Upper end of the volume pane: fitted to the biggest bar in view (as TradingView), 10% above it. Only a lone
	outlier, more than 2.5 x the next biggest bar, is cut at the top (the pane fits the others). Before, the top
	was 1.5 x the 98th percentile: over days of 5m bars every open and close went above it (NVDA, 2 weeks: 20 bars
	cut, the pane looked unfitted)."""
	vols = vols[vols > 0]
	if not len(vols):
		return 1.0
	if len(vols) < 2:
		return float(vols[0]) * 1.1
	second, first = (float(v) for v in np.partition(vols, len(vols) - 2)[-2:])
	top = first
	if len(vols) >= 20 and first > 2.5 * second:
		top = second * 1.25                          # a lone outlier: cut, the others fill the pane
	return top * 1.1


def fmt_change(close: float, previous: float) -> str:
	"""Change against the previous close, absolute and in percent: '+0.05 (+5.00%)'."""
	change = close - previous
	pct = change / previous * 100 if previous else 0.0
	decimals = 2 if previous >= 1 else 4                    # as the prices (fmt_price)
	return f"{'+' if change >= 0 else '-'}{abs(change):,.{decimals}f} ({pct:+.2f}%)"


def fmt_volume(v: float) -> str:
	for div, unit in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
		if v >= div:
			return f"{v / div:.1f}{unit}"
	return f"{v:.0f}"


def order_price(o: Order) -> float | None:
	"""Where an order's line goes: the limit for limit / take profit, the stop for stops."""
	if o.type in ("stop", "stop_limit"):
		return o.stop_price
	return o.limit_price


class ChartView:
	def __init__(self, session: Session, settings: Any = None) -> None:
		self.session = session
		self.settings = settings or Settings()      # colors, bid / ask lines (changed by the settings dialog)
		self.series: Series | None = None
		self.entries: list[float] = []
		self.stop: float | None = None
		self.limit_offsets: dict[int, float] = {}         # entry index -> its dragged stop limit beyond the entry, in
		                                                   # the offset setting's unit ($, or % of the risk per share)
		self._fit = True
		self.auto_y = True                                 # price axis follows the visible bars (off: scaled by hand)
		self._regular = False                              # the series shows regular trading hours only
		self._loads = 0                                    # the series' loads / prepended bars seen so far
		self._prepended = 0
		self._gesture: str | None = None                   # "pan" | "price" | "time" while the left button is down
		self._tool_hovered = False                         # an order line / level under the mouse: it drags, not the chart
		self._close_hovered = False                        # an x on a label under the mouse: it clicks, not the chart
		# a tag under the mouse belongs to its own line (_grab): the tags of the last frame, (owner, top left, bottom
		# right), and the drag lines held then; this frame's are collected meanwhile
		self._label_owners: list[tuple[str, imgui.ImVec2, imgui.ImVec2]] = []
		self._label_owners_now: list[tuple[str, imgui.ImVec2, imgui.ImVec2]] = []
		self._tools_held: set[str] = set()
		self._tools_held_now: set[str] = set()
		self.save_settings = False                         # changed on the chart (trading hours): the app saves them
		self.notice = ""                                   # a note at the top right (a newer version): the app sets it
		self.notice_id = ""                                # what the note is about (the version): its x hides it for that
		self.notice_tip = ""                               # the note's tooltip
		self.notice_clicked = False                        # the note was clicked: the app acts and clears it
		self._notice_closed = ""                          # the notice_id closed with its x (until another one comes)
		self.close_request: tuple[list, str, bool] | None = None   # (commands, question, ask first): the panel sends them
		self.plot_rect: tuple | None = None                # (pos, size) of the plot, last frame
		self.frame_max = imgui.ImVec2(0, 0)                # bottom right corner of the plot with its axes
		self._n = 0
		self._xticks: list[float] = []                     # this frame's ticks: where the grid lines go
		self._yticks: list[float] = []
		self._tags: list[tuple[float, imgui.ImVec4, str, str]] = []
		self._panes: dict[str, tuple] = {}                 # "price" / "volume" -> geometry (crosshair labels)
		self._xlim = (0.0, 1.0)
		self._ylim = (0.0, 1.0)
		self._drag: dict[str, float] = {}                  # order id -> price while its line is held
		self.partial: partial.PartialWatch | None = None   # Cancel Partial's levels (the app's)
		self._replaced: dict[str, tuple[float, float]] = {}    # order id -> (price, monotonic) after a drop
		self._dragging_level = False

	# -- symbol / timeframe -----------------------------------------------------------

	def show(self, symbol: str, timeframe: str) -> None:
		"""Show symbol and timeframe, in the settings' trading hours (regular or extended)."""
		regular = self.settings.session == "regular"
		if self.series is not None and (self.series.symbol, self.series.timeframe, self._regular) == (symbol, timeframe,
				regular):
			return
		if self.series is not None:
			if self.series.symbol != symbol:
				self.clear_levels()
			self.session.close_series(self.series.symbol, self.series.timeframe, self._regular)
		self._regular = regular
		self.series = self.session.open_series(symbol, timeframe, regular)
		self._fit = True
		self.auto_y = True
		self._n = 0

	def reload(self) -> None:
		"""The shown series' history again (F5), the price axis fitted to the candles again."""
		self.auto_y = True
		if self.series is not None:
			self.session.reload(self.series)

	def close(self) -> None:
		if self.series is not None:
			self.session.close_series(self.series.symbol, self.series.timeframe, self._regular)
			self.series = None

	@property
	def symbol(self) -> str:
		return self.series.symbol if self.series is not None else ""

	def clear_levels(self) -> None:
		self.entries = []
		self.stop = None
		self.limit_offsets.clear()

	# -- drawing ------------------------------------------------------------------------

	def draw(self, size: imgui.ImVec2) -> None:
		if self.series is not None and self._regular != (self.settings.session == "regular"):
			self.show(self.series.symbol, self.series.timeframe)    # trading hours changed in the settings
		s = self.series
		if s is None:
			return
		if s.loads != self._loads:                   # a new load (symbol, timeframe, reconnect): the newest bars
			self._loads, self._prepended, self._fit, self._n = s.loads, 0, True, 0
		if s.prepended != self._prepended:           # older bars put in front: the view moves with its bars
			shift = s.prepended - self._prepended
			self._prepended = s.prepended
			self._xlim = (self._xlim[0] + shift, self._xlim[1] + shift)
			self._n += shift
		a = s.arrays()
		n = len(a["x"])
		if self._fit and n:
			lo = max(0.0, n - VISIBLE_BARS)
			self._xlim = (lo - 0.5, n - 0.5 + RIGHT_MARGIN)
		elif n > self._n > 0 and self._xlim[0] <= self._n - 1 <= self._xlim[1]:
			shift = n - self._n                  # a new bar while the newest one was in view: scroll along
			self._xlim = (self._xlim[0] + shift, self._xlim[1] + shift)
		self._n = n
		implot.get_input_map().override_mod = 0      # implot ignores the mouse while Ctrl is held: CTRL+Click is ours
		flags = (implot.Flags_.no_title | implot.Flags_.no_legend | implot.Flags_.no_menus | implot.Flags_.no_box_select
			| implot.Flags_.no_mouse_text | implot.Flags_.crosshairs)
		volume = self.settings.show_volume and n > 0
		inner_h = size.y - 2 * FRAME_PAD                  # the panes, between the frame's top and bottom margins
		price_h = inner_h * (1.0 - VOLUME_SHARE) if volume else inner_h
		implot.push_style_color(implot.Col_.plot_bg, self._color("background"))
		implot.push_style_color(implot.Col_.frame_bg, self._color("axis_background"))   # around the plot: the axes
		implot.push_style_color(implot.Col_.crosshairs, self._cross_color())   # as the line through the other pane
		# the panes as one chart: no frame outline, spacing or vertical padding between them; _outline draws
		# one frame around both
		outline = imgui.get_style().frame_border_size
		implot.push_style_var(implot.StyleVar_.plot_padding, imgui.ImVec2(implot.get_style().plot_padding.x, 0))
		imgui.push_style_var(imgui.StyleVar_.item_spacing, imgui.ImVec2(imgui.get_style().item_spacing.x, 0))
		imgui.push_style_var(imgui.StyleVar_.frame_border_size, 0.0)
		aligned = implot.begin_aligned_plots("##panes")      # same axis padding: the volume bars under the candles
		start = imgui.get_cursor_screen_pos()
		# the frame: the panes' padding is 0 above and below (no gap between them), so the frame's own margins at
		# its top and bottom, in the axes' background
		imgui.get_window_draw_list().add_rect_filled(start, imgui.ImVec2(start.x + size.x, start.y + size.y),
			u32(self._color("axis_background")), imgui.get_style().frame_rounding)
		imgui.set_cursor_screen_pos(imgui.ImVec2(start.x, start.y + FRAME_PAD))
		self.frame_max = imgui.ImVec2(start.x + size.x, start.y + FRAME_PAD + price_h)    # the price pane, axes included
		if not implot.begin_plot("##chart", imgui.ImVec2(size.x, price_h), flags):
			if aligned:
				implot.end_aligned_plots()
			imgui.pop_style_var(2)
			implot.pop_style_var()
			implot.pop_style_color(3)
			return
		# grid lines are ours (_grid: on / off per direction, color, style); implot's are off. The axes are
		# locked: panning and zooming are ours too (_mouse, as TradingView), the limits set every frame.
		locked = implot.AxisFlags_.lock | implot.AxisFlags_.no_highlight | implot.AxisFlags_.no_grid_lines
		time_axis = locked | (implot.AxisFlags_.no_decorations if volume else 0)    # the time labels under the volume
		implot.setup_axes("", "", time_axis, locked | implot.AxisFlags_.opposite)
		if n or self._fit:
			implot.setup_axis_limits(implot.ImAxis_.x1, *self._xlim, imgui.Cond_.always)
		if n:
			self._fit = False
		# auto-scale, but not while a level or an order line is held: the range includes them, and a line dragged
		# past the bars would widen it under the mouse each frame, so the line ran away from the cursor
		if self.auto_y and not (self._dragging_level or self._drag):
			ylo, yhi = self._y_range(a)
		else:
			ylo, yhi = self._ylim
		implot.setup_axis_limits(implot.ImAxis_.y1, ylo, yhi, imgui.Cond_.always)
		self._yticks = price_ticks(ylo, yhi)
		implot.setup_axis_ticks(implot.ImAxis_.y1, self._yticks, [fmt_price(v) for v in self._yticks])
		self._time_ticks(a)

		self._tags: list[tuple[float, imgui.ImVec4, str, str]] = []    # (price, color, word before it, kind): _draw_tags
		self._sessions(a)
		self._watermark()
		self._grid()
		self._candles(a)
		self._ohlcv(a)
		self._last_price(a)
		self._bid_ask()
		self._close_hovered = False
		self._label_owners, self._label_owners_now = self._label_owners_now, []
		self._tools_held, self._tools_held_now = self._tools_held_now, set()
		self._position_line()
		self._order_lines()
		self._plan_lines()
		self._notice()
		tags = self._tag_geometry()                  # drawn after end_plot: in front of the pane's frame
		self._panes = {"price": self._pane_geometry()}
		lim = implot.get_plot_limits()
		self._xlim = (lim.x.min, lim.x.max)
		self._ylim = (lim.y.min, lim.y.max)
		self._mouse(n, time_axis_here=not volume)    # changes the limits for the next frame
		implot.end_plot()
		self._draw_tags(*tags)
		if volume:
			self._volume_pane(a, imgui.ImVec2(size.x, inner_h - price_h), flags, locked, n)
		if aligned:
			implot.end_aligned_plots()
		imgui.dummy(imgui.ImVec2(0, FRAME_PAD))           # the bottom margin, inside the chart's size
		imgui.pop_style_var(2)
		implot.pop_style_var()
		implot.pop_style_color(3)
		if outline > 0:
			imgui.get_window_draw_list().add_rect(start, imgui.ImVec2(start.x + size.x, start.y + size.y),
				imgui.get_color_u32(imgui.Col_.border), imgui.get_style().frame_rounding, outline)
		self._session_badge(imgui.ImVec2(start.x + size.x, start.y + size.y))
		self._crosshair_labels(a)
		self._gesture_cursor()

		if self.session.refused:                         # beta on a live account
			self._overlay(start, self.session.refused)
			return
		if not self.session.connected and self.session._state_seen:     # the connection lost: the bars cleared
			self._overlay(start, f"Not connected to the gateway: {self.session.connection_text}")
			return
		if not s.loaded:                                 # still loading (or no gateway yet): no message
			return
		if s.error:
			self._overlay(start, s.error)
		elif not n:
			self._overlay(start, f"no bars for {s.symbol} {s.timeframe}")

	def _ohlcv(self, a: dict[str, np.ndarray]) -> None:
		"""'O 1.00 H 1.00 L 1.00 C 1.00 +0.05 (+5.00%)' at the top left of the price pane, as in pardus:
		the bar under the mouse, else the newest one; the values in the candle's color. The change is the
		close's against the bar before (as TradingView), in the up / down color of its sign."""
		n = len(a["x"])
		if not n or not self.settings.show_ohlcv:
			return
		i = n - 1
		if implot.is_plot_hovered():
			i = int(round(implot.get_plot_mouse_pos().x))
		elif self._volume_hovered():
			# the volume pane (drawn after this one) shares the time axis: the bar under the mouse there
			ax, bx, _ay, _by = self._px()
			i = int(round((imgui.get_io().mouse_pos.x - bx) / ax)) if ax else n - 1
		if not 0 <= i < n:
			i = n - 1
		up = a["close"][i] >= a["open"][i]
		value_col = u32(self._color("up_color" if up else "down_color"))
		label_col = u32(OHLCV_LABEL)
		parts = [("O", fmt_price(float(a["open"][i])), value_col), ("H", fmt_price(float(a["high"][i])), value_col),
			("L", fmt_price(float(a["low"][i])), value_col), ("C", fmt_price(float(a["close"][i])), value_col)]
		if i > 0:
			parts.append(("", fmt_change(float(a["close"][i]), float(a["close"][i - 1])),
				u32(self._color("up_color" if a["close"][i] >= a["close"][i - 1] else "down_color"))))
		pos = implot.get_plot_pos()
		x, y = pos.x + 8, pos.y + 6
		gap = imgui.calc_text_size(" ").x
		dl = implot.get_plot_draw_list()
		implot.push_plot_clip_rect()
		for label, value, col in parts:
			if label:
				dl.add_text(imgui.ImVec2(x, y), label_col, label)
				x += imgui.calc_text_size(label).x + gap
			dl.add_text(imgui.ImVec2(x, y), col, value)
			x += imgui.calc_text_size(value).x + 2.5 * gap
		implot.pop_plot_clip_rect()

	def _volume_hovered(self) -> bool:
		"""The mouse over the volume pane (its rectangle of the last frame: it is drawn after the price pane), not
		behind a dialog."""
		pane = self._panes.get("volume") if hasattr(self, "_panes") else None
		if pane is None or imgui.is_popup_open("", imgui.PopupFlags_.any_popup_id | imgui.PopupFlags_.any_popup_level):
			return False
		pos, size, m = pane[4], pane[5], imgui.get_io().mouse_pos
		return (pos.x <= m.x <= pos.x + size.x and pos.y <= m.y <= pos.y + size.y
			and imgui.is_window_hovered(imgui.HoveredFlags_.allow_when_blocked_by_active_item))

	@staticmethod
	def _cross_color() -> imgui.ImVec4:
		"""The crosshair's lines: the text color, half transparent."""
		c = imgui.get_style_color_vec4(imgui.Col_.text)
		return imgui.ImVec4(c.x, c.y, c.z, c.w * 0.5)

	def _pane_geometry(self) -> tuple:
		"""(ax, bx, ay, by, plot pos, plot size) of the open plot: plot -> pixel transform and its rectangle."""
		ax, bx, ay, by = self._px()
		return ax, bx, ay, by, implot.get_plot_pos(), implot.get_plot_size()

	def _crosshair_labels(self, a: dict[str, np.ndarray]) -> None:
		"""As TradingView: under the mouse, the value on the pane's y axis (price, or volume in the volume
		pane) and the bar's date and time on the time axis. Drawn last, in front of everything."""
		m = imgui.get_io().mouse_pos
		if imgui.is_popup_open("", imgui.PopupFlags_.any_popup_id | imgui.PopupFlags_.any_popup_level):
			return
		hovered = None
		for name, (ax, bx, ay, by, pos, size) in self._panes.items():
			if pos.x <= m.x <= pos.x + size.x and pos.y <= m.y <= pos.y + size.y:
				hovered = name
		if hovered is None or not len(a["x"]):
			return
		ax, bx, ay, by, pos, size = self._panes[hovered]
		dl = imgui.get_window_draw_list()
		# the vertical line through the other pane too (implot draws it in the hovered one only)
		for name, (_ax, _bx, _ay, _by, ppos, psize) in self._panes.items():
			if name != hovered and ppos.x <= m.x <= ppos.x + psize.x:
				x = round(m.x) + 0.5
				dl.add_line(imgui.ImVec2(x, ppos.y), imgui.ImVec2(x, ppos.y + psize.y), u32(self._cross_color()), 1.0)
		text_h = imgui.get_text_line_height()
		h = text_h + 4
		bg, fg = u32(CROSS_BG), u32(imgui.ImVec4(1, 1, 1, 1))
		# y: the value at the mouse, where the axis values start
		value = (m.y - by) / ay if ay else 0.0
		text = fmt_volume(max(0.0, value)) if hovered == "volume" else fmt_price(value)
		x0 = pos.x + size.x + implot.get_style().label_padding.x
		w = imgui.calc_text_size(text).x
		dl.add_rect_filled(imgui.ImVec2(x0 - 5, m.y - h / 2), imgui.ImVec2(x0 + w + 5, m.y + h / 2), bg, 2.0)
		dl.add_text(imgui.ImVec2(x0, m.y - text_h / 2), fg, text)
		# x: the bar under the mouse, on the time axis under the lowest pane
		i = int(round((m.x - bx) / ax)) if ax else -1
		if not 0 <= i < len(a["x"]):
			return
		ts = datetime.fromtimestamp(float(a["t"][i]), timezone.utc).astimezone(NY)
		daily = self.series is not None and self.series.timeframe == "1D"
		text = ts.strftime("%a %d %b '%y") if daily else ts.strftime("%a %d %b '%y  %H:%M")
		lowest = self._panes.get("volume") or self._panes["price"]
		_ax, _bx, _ay, _by, lpos, lsize = lowest
		w = imgui.calc_text_size(text).x
		cx = ax * i + bx
		y0 = lpos.y + lsize.y + implot.get_style().label_padding.y
		dl.add_rect_filled(imgui.ImVec2(cx - w / 2 - 5, y0 - 1), imgui.ImVec2(cx + w / 2 + 5, y0 + h - 1), bg, 2.0)
		dl.add_text(imgui.ImVec2(cx - w / 2, y0 + 1), fg, text)

	def _volume_pane(self, a: dict[str, np.ndarray], size: imgui.ImVec2, flags: int, locked: int, n: int) -> None:
		"""Volume bars under the candles, the same bars in view; the time labels are at its bottom."""
		if not implot.begin_plot("##volume", size, flags):
			return
		implot.setup_axes("", "", locked, locked | implot.AxisFlags_.opposite)
		implot.setup_axis_limits(implot.ImAxis_.x1, *self._xlim, imgui.Cond_.always)
		vis = self._visible(a)
		vols = a["volume"][vis]
		top = volume_top(vols)
		implot.setup_axis_limits(implot.ImAxis_.y1, 0.0, top, imgui.Cond_.always)
		ticks = [top / 1.1]
		implot.setup_axis_ticks(implot.ImAxis_.y1, ticks, [fmt_volume(ticks[0])])
		self._time_ticks(a)
		self._sessions(a)
		if self.settings.line("grid_vertical").show:
			self._grid(horizontal=False)
		if vis.stop > vis.start:
			ax, bx, ay, by = self._px()
			x = a["x"][vis] * ax + bx
			y = vols * ay + by
			y0 = by                                           # volume 0
			half = max(1.0, abs(ax) * 0.35)
			up = a["close"][vis] >= a["open"][vis]
			cu, cd = u32(self._color("volume_up")), u32(self._color("volume_down"))
			dl = implot.get_plot_draw_list()
			implot.push_plot_clip_rect()
			for i in range(len(x)):
				if vols[i] <= 0:
					continue
				xi = float(x[i])
				yi = min(float(y[i]), y0 - 1.0)             # at least a pixel high: never invisible
				dl.add_rect_filled(imgui.ImVec2(xi - half, yi), imgui.ImVec2(xi + half, y0), cu if up[i] else cd)
			implot.pop_plot_clip_rect()
		pos, psize = implot.get_plot_pos(), implot.get_plot_size()
		self._panes["volume"] = self._pane_geometry()
		self._volume_mouse(pos, psize, imgui.ImVec2(pos.x + psize.x, pos.y + size.y), n)
		implot.end_plot()

	def _volume_mouse(self, pos: imgui.ImVec2, size: imgui.ImVec2, frame: imgui.ImVec2, n: int) -> None:
		"""The volume pane moves and zooms the time axis as the chart does; its bottom is the time axis."""
		io = imgui.get_io()
		if imgui.is_popup_open("", imgui.PopupFlags_.any_popup_id | imgui.PopupFlags_.any_popup_level):
			return
		m = io.mouse_pos
		bottom, right = pos.y + size.y, pos.x + size.x
		on_pane = pos.x <= m.x <= right and pos.y <= m.y <= bottom
		on_time = pos.x <= m.x <= right and bottom < m.y <= frame.y + 40
		left = imgui.MouseButton_.left
		if imgui.is_mouse_double_clicked(left) and on_pane:
			self._fit, self.auto_y = True, True
			return
		if imgui.is_mouse_clicked(left):
			if on_pane:
				self._gesture = "pan"
			elif on_time:
				self._gesture = "time"
		if io.mouse_wheel and (on_pane or on_time):
			self._zoom_time(0.9 ** io.mouse_wheel, n, self._mouse_x() if on_pane and modifiers()[1] else None)

	def _overlay(self, pos: imgui.ImVec2, text: str) -> None:
		"""A message at the top left of the chart (``pos``: its frame's corner)."""
		imgui.get_window_draw_list().add_text(imgui.ImVec2(pos.x + 12, pos.y + FRAME_PAD + 10), u32(rgba("#B0BEC5")),
			text)

	def _visible(self, a: dict[str, np.ndarray], half: float = 0.35) -> slice:
		return visible_bars(self._xlim, len(a["x"]), half)

	def _y_range(self, a: dict[str, np.ndarray]) -> tuple[float, float]:
		vis = self._visible(a)
		levels = [*self.entries, *([self.stop] if self.stop is not None else []), *self._plan_tps()]
		levels += [p for o in self.session.working_orders(self.symbol) if (p := order_price(o)) is not None]
		position = self.session.positions.get(self.symbol)
		if position is not None and position.avg_price:
			levels.append(position.avg_price)
		lows, highs = a["low"][vis], a["high"][vis]
		lo_values = ([float(lows.min())] if len(lows) else []) + levels
		hi_values = ([float(highs.max())] if len(highs) else []) + levels
		if not lo_values:
			return 0.0, 1.0
		lo, hi = min(lo_values), max(hi_values)
		pad = (hi - lo) * 0.06 or max(hi * 0.01, 0.01)
		return lo - pad, hi + pad

	def _time_ticks(self, a: dict[str, np.ndarray]) -> None:
		self._xticks = []
		n = len(a["x"])
		if not n:
			return
		vis = self._visible(a)
		idx = np.arange(max(vis.start, int(np.ceil(self._xlim[0]))), vis.stop)    # ticks left of the plot are not drawn
		if not len(idx):
			return
		step = max(1, len(idx) // 7)
		ticks = idx[step // 2::step]             # not at the very edge, where the label would be cut
		labels, prev = [], None
		for i in ticks:
			ts = datetime.fromtimestamp(a["t"][i], timezone.utc).astimezone(NY)
			labels.append(self._label(ts, prev))
			prev = ts
		self._xticks = [float(i) for i in ticks]
		implot.setup_axis_ticks(implot.ImAxis_.x1, self._xticks, labels)

	def _label(self, ts: datetime, prev: datetime | None) -> str:
		"""New York time; the date where the day changes from the previous tick (and on the first)."""
		if self.series is not None and self.series.timeframe == "1D":
			return ts.strftime("%b %d '%y") if prev is None or prev.year != ts.year else ts.strftime("%b %d")
		if prev is None or prev.date() != ts.date():
			return ts.strftime("%b %d %H:%M")
		return ts.strftime("%H:%M")

	def _px(self) -> tuple[float, float, float, float]:
		"""Linear plot -> pixel transform: px = ax * x + bx, py = ay * y + by. From the plot's limits (doubles) and
		rectangle, as implot maps them: not from plot_to_pixels at 0 and 1, which returns floats; far from the
		visible prices (BTC/USD: 81,000) their rounding, times the price, put candles hundreds of pixels off,
		jumping while the limits moved (a vertical drag)."""
		lim = implot.get_plot_limits()
		pos, size = implot.get_plot_pos(), implot.get_plot_size()
		ax = size.x / (lim.x.max - lim.x.min) if lim.x.max != lim.x.min else 0.0
		ay = -size.y / (lim.y.max - lim.y.min) if lim.y.max != lim.y.min else 0.0
		return ax, pos.x - ax * lim.x.min, ay, pos.y - ay * lim.y.max

	def _grid(self, horizontal: bool = True) -> None:
		"""Grid lines at the price ticks (horizontal) and time ticks (vertical), in their line styles."""
		h, v = self.settings.line("grid_horizontal"), self.settings.line("grid_vertical")
		if not horizontal:
			h = msgspec.structs.replace(h, show=False)
		if not (h.show or v.show):
			return
		ax, bx, ay, by = self._px()
		pos, size = implot.get_plot_pos(), implot.get_plot_size()
		x0, x1, y0, y1 = pos.x, pos.x + size.x, pos.y, pos.y + size.y
		dl = implot.get_plot_draw_list()
		implot.push_plot_clip_rect()
		if h.show:
			col, width, dash = self._stroke(h)
			for value in self._yticks:
				y = round(ay * value + by) + 0.5
				_line(dl, imgui.ImVec2(x0, y), imgui.ImVec2(x1, y), col, width, dash)
		if v.show:
			col, width, dash = self._stroke(v)
			for i in self._xticks:
				x = round(ax * i + bx) + 0.5
				_line(dl, imgui.ImVec2(x, y0), imgui.ImVec2(x, y1), col, width, dash)
		implot.pop_plot_clip_rect()

	def _stroke(self, line: LineStyle) -> tuple[int, float, tuple[float, float] | None]:
		"""A line style as (color u32, width, dash (on, off) or None for solid)."""
		width = max(0.5, float(line.width))
		dash = {"dashed": (6.0, 4.0), "dotted": (max(1.0, width), 3.0)}.get(line.style)
		return u32(self._hex(line.color)), width, dash

	def _sessions(self, a: dict[str, np.ndarray]) -> None:
		"""Pre- and post-market bars on a background of their own (intraday charts), behind everything."""
		if not self.settings.show_sessions or self.series is None or self.series.timeframe == "1D" or self._regular:
			return
		vis = self._visible(a, 0.5)                  # whole slots: the shading reaches the plot's edges
		if vis.stop <= vis.start:
			return
		kinds = session_kinds(a["t"][vis])
		ax, bx, _ay, _by = self._px()
		pos, size = implot.get_plot_pos(), implot.get_plot_size()
		colors = {PRE: u32(self._color("premarket_color")), POST: u32(self._color("postmarket_color"))}
		dl = implot.get_plot_draw_list()
		implot.push_plot_clip_rect()
		start = 0
		for i in range(1, len(kinds) + 1):        # runs of bars of one session: one rectangle each
			if i < len(kinds) and kinds[i] == kinds[start]:
				continue
			kind = int(kinds[start])
			if kind in colors:
				x0 = ax * (vis.start + start - 0.5) + bx
				x1 = ax * (vis.start + i - 0.5) + bx
				dl.add_rect_filled(imgui.ImVec2(x0, pos.y), imgui.ImVec2(x1, pos.y + size.y), colors[kind])
			start = i
		implot.pop_plot_clip_rect()

	def _watermark(self) -> None:
		"""Symbol and timeframe in the middle of the plot, large and faint, behind everything; the name below, smaller."""
		if not self.settings.show_watermark or self.series is None:
			return
		text = f"{self.series.symbol} · {self.series.timeframe}"
		pos, size = implot.get_plot_pos(), implot.get_plot_size()
		font_size = max(16.0, min(96.0, size.y * 0.14))
		width = imgui.calc_text_size(text).x * font_size / imgui.get_font_size()    # fonts scale linearly
		at = imgui.ImVec2(pos.x + (size.x - width) / 2, pos.y + (size.y - font_size) / 2)
		implot.push_plot_clip_rect()
		dl = implot.get_plot_draw_list()
		dl.add_text(imgui.get_font(), font_size, at, u32(WATERMARK), text)
		if self.series.name:                    # the instrument's name below, smaller (narrowed to the plot)
			name = self.series.name
			small = font_size * 0.4
			name_width = imgui.calc_text_size(name).x * small / imgui.get_font_size()
			if name_width > size.x * 0.9:
				small, name_width = small * size.x * 0.9 / name_width, size.x * 0.9
			dl.add_text(imgui.get_font(), small, imgui.ImVec2(pos.x + (size.x - name_width) / 2, at.y + font_size * 1.05),
				u32(WATERMARK), name)
		implot.pop_plot_clip_rect()

	def _notice(self) -> None:
		"""``notice`` at the top right of the price pane (a newer version: available, downloading, ready), no popup: a
		click sets ``notice_clicked`` (the app acts: update, restart, the download page), its x closes it while
		``notice_id`` stays the same. It clicks, not the chart (no pan, no level)."""
		if not self.notice or (self.notice_id or self.notice) == self._notice_closed:
			return
		pos, size = implot.get_plot_pos(), implot.get_plot_size()
		text = self.notice
		tw = imgui.calc_text_size(text)
		pad = imgui.ImVec2(8, 4)
		box = tw.y + 2                                     # the x
		w, h = tw.x + 2 * pad.x + box + 6, tw.y + 2 * pad.y
		p0 = imgui.ImVec2(round(pos.x + size.x - w - 10), round(pos.y + 8))
		p1 = imgui.ImVec2(p0.x + w, p0.y + h)
		x0 = imgui.ImVec2(p1.x - pad.x - box, p0.y + (h - box) / 2)
		x1 = imgui.ImVec2(x0.x + box, x0.y + box)
		m = imgui.get_io().mouse_pos
		usable = (imgui.is_window_hovered(imgui.HoveredFlags_.allow_when_blocked_by_active_item) and self._gesture is None
			and not imgui.is_popup_open("", imgui.PopupFlags_.any_popup_id | imgui.PopupFlags_.any_popup_level))
		on_box = usable and p0.x <= m.x <= p1.x and p0.y <= m.y <= p1.y
		on_x = on_box and x0.x - 3 <= m.x <= x1.x + 3 and x0.y - 3 <= m.y <= x1.y + 3
		self._close_hovered |= on_box
		dl = implot.get_plot_draw_list()
		implot.push_plot_clip_rect()
		fill = imgui.ImVec4(0x3B / 255, 0x6E / 255, 0xF5 / 255, 1.0 if on_box and not on_x else 0.88)    # Brackfast blue
		dl.add_rect_filled(p0, p1, u32(fill), 4.0)
		white = u32(imgui.ImVec4(1, 1, 1, 1))
		dl.add_text(imgui.ImVec2(p0.x + pad.x, p0.y + pad.y), white, text)
		if on_x:
			dl.add_rect_filled(x0, x1, u32(imgui.ImVec4(1, 1, 1, 0.25)), 2.0)
		inset = box * 0.28
		dl.add_line(imgui.ImVec2(x0.x + inset, x0.y + inset), imgui.ImVec2(x1.x - inset, x1.y - inset), white, 1.5)
		dl.add_line(imgui.ImVec2(x0.x + inset, x1.y - inset), imgui.ImVec2(x1.x - inset, x0.y + inset), white, 1.5)
		implot.pop_plot_clip_rect()
		if on_box:
			imgui.set_mouse_cursor(imgui.MouseCursor_.hand)
			if on_x or self.notice_tip:
				imgui.set_tooltip("Close" if on_x else self.notice_tip)
			if imgui.is_mouse_clicked(imgui.MouseButton_.left):
				if on_x:
					self._notice_closed = self.notice_id or self.notice
				else:
					self.notice_clicked = True

	def _session_badge(self, frame_max: imgui.ImVec2) -> None:
		"""EXT (extended) / REG (regular trading hours) in the corner of the axes, right of the time labels (below
		the price axis of the bottom pane, up to ``frame_max``); a click switches them (the chart reloads in the
		new hours and the settings are saved). Daily charts have no trading hours: none. No pane's gesture
		reaches this corner (the price axis ends at the pane's bottom, the time axis at its right)."""
		if not self.settings.show_session_badge or self.series is None or self.series.timeframe == "1D":
			return
		pane = self._panes.get("volume") or self._panes.get("price")
		if pane is None:
			return
		pos, size = pane[4], pane[5]
		x0, y0 = pos.x + size.x, pos.y + size.y               # the corner: the bottom pane's lower right ...
		regular = self.settings.session == "regular"
		text = "REG" if regular else "EXT"
		tw = imgui.calc_text_size(text)
		pad = imgui.ImVec2(5, 1)
		w, h = tw.x + 2 * pad.x, tw.y + 2 * pad.y
		cx, cy = (x0 + frame_max.x) / 2, (y0 + frame_max.y - FRAME_PAD) / 2    # ... to the frame's (time labels' row)
		p0 = imgui.ImVec2(round(cx - w / 2), round(cy - h / 2))
		p1 = imgui.ImVec2(p0.x + w, p0.y + h)
		m = imgui.get_io().mouse_pos
		hovered = (p0.x <= m.x <= p1.x and p0.y <= m.y <= p1.y and imgui.is_window_hovered(
			imgui.HoveredFlags_.allow_when_blocked_by_active_item) and self._gesture is None and not self._drag
			and not imgui.is_popup_open("", imgui.PopupFlags_.any_popup_id | imgui.PopupFlags_.any_popup_level))
		dl = imgui.get_window_draw_list()
		fg = imgui.ImVec4(0.69, 0.75, 0.77, 1.0 if hovered else 0.8)      # as the axis labels (#B0BEC5)
		dl.add_rect_filled(p0, p1, u32(imgui.ImVec4(1, 1, 1, 0.14 if hovered else 0.06)), 3.0)
		dl.add_rect(p0, p1, u32(imgui.ImVec4(fg.x, fg.y, fg.z, 0.35)), 3.0)
		dl.add_text(imgui.ImVec2(p0.x + pad.x, p0.y + pad.y), u32(fg), text)
		if hovered:
			imgui.set_tooltip(("Regular trading hours (9:30 - 16:00)" if regular else "Extended trading hours (4:00 - 20:00)")
				+ "\nClick for " + ("extended" if regular else "regular") + " hours")
			if imgui.is_mouse_clicked(imgui.MouseButton_.left):
				self.settings.session = "extended" if regular else "regular"     # draw() reloads the series next frame
				self.save_settings = True

	def _candles(self, a: dict[str, np.ndarray]) -> None:
		vis = self._visible(a)
		if vis.stop <= vis.start:
			return
		ax, bx, ay, by = self._px()
		x = a["x"][vis] * ax + bx
		o, h, l, c = (a[k][vis] * ay + by for k in ("open", "high", "low", "close"))
		half = max(1.0, abs(ax) * 0.35)
		up = a["close"][vis] >= a["open"][vis]
		dl = implot.get_plot_draw_list()
		implot.push_plot_clip_rect()
		up_col, down_col = self._color("up_color"), self._color("down_color")
		cu, cd = u32(up_col), u32(down_col)
		for i in range(len(x)):
			col = cu if up[i] else cd
			xi = float(x[i])
			dl.add_line(imgui.ImVec2(xi, float(h[i])), imgui.ImVec2(xi, float(l[i])), col, 1.0)
			top, bot = (float(c[i]), float(o[i])) if up[i] else (float(o[i]), float(c[i]))
			if bot - top < 1.0:
				bot = top + 1.0
			dl.add_rect_filled(imgui.ImVec2(xi - half, top), imgui.ImVec2(xi + half, bot), col)
		implot.pop_plot_clip_rect()
		last = a["close"][-1] if len(a["close"]) else None
		if last is not None:
			self._tag(float(last), up_col if a["close"][-1] >= a["open"][-1] else down_col, kind="last")

	# -- lines --------------------------------------------------------------------------

	def _hline(self, price: float, line: LineStyle, *, label: str = "", label_fill: imgui.ImVec4 | None = None,
			label_right: float = 70.0, tag_prefix: str = "", tag_kind: str = "", closable: bool = False,
			lead: tuple[str, imgui.ImVec4] | None = None, outlined: bool = False, owner: str = "") -> bool:
		"""A horizontal line across the plot in its style, a label box near the right edge, the price on the
		axis. Nothing when the style is switched off. ``closable``: an x right of the label (as TradingView);
		True when it was clicked. ``lead``: (text, color) in a black box left of the label (a position's P&L).
		``outlined``: the label black with text and border in its color (orders), else filled with white text."""
		if not line.show:
			return False
		clicked = False
		ax, bx, ay, by = self._px()
		y = round(ay * price + by) + 0.5
		pos, size = implot.get_plot_pos(), implot.get_plot_size()
		x0, x1 = pos.x, pos.x + size.x
		dl = implot.get_plot_draw_list()
		implot.push_plot_clip_rect()
		col, width, dash = self._stroke(line)
		_line(dl, imgui.ImVec2(x0, y), imgui.ImVec2(x1, y), col, width, dash)
		color = self._hex(line.color)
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
		self._tag(price, color, tag_prefix, tag_kind)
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
		self._close_hovered |= hovered
		box = imgui.ImVec4(1, 1, 1, 1) if hovered else fill
		dl.add_rect_filled(p0, p1, u32(box), 2.0)
		cross = u32(fill if hovered else imgui.ImVec4(1, 1, 1, 1))
		inset = side * 0.3
		dl.add_line(imgui.ImVec2(p0.x + inset, p0.y + inset), imgui.ImVec2(p1.x - inset, p1.y - inset), cross, 1.5)
		dl.add_line(imgui.ImVec2(p0.x + inset, p1.y - inset), imgui.ImVec2(p1.x - inset, p0.y + inset), cross, 1.5)
		return hovered and imgui.is_mouse_clicked(imgui.MouseButton_.left)

	def _tag(self, price: float, color: imgui.ImVec4, prefix: str = "", kind: str = "") -> None:
		"""A price label on the axis, optionally with a word before the price ("Bid 105.49"); drawn at the
		end of the frame, with the others."""
		self._tags.append((price, color, prefix, kind))

	def _tag_geometry(self) -> tuple:
		"""What _draw_tags needs from the plot, taken while it is open: (ay, by, plot pos, plot size, label padding)."""
		_ax, _bx, ay, by = self._px()
		return ay, by, implot.get_plot_pos(), implot.get_plot_size(), implot.get_style().label_padding.x

	def _draw_tags(self, ay: float, by: float, pos: imgui.ImVec2, size: imgui.ImVec2, label_padding: float) -> None:
		"""The price labels on the price axis, each at its price; where they would overlap, they are pushed
		apart (down, near the bottom edge up), so every one stays readable. Called after end_plot, so they
		are in front of the pane's frame."""
		if not self._tags:
			return
		top, bottom = pos.y, pos.y + size.y
		text_h = imgui.get_text_line_height()
		h = text_h + 4
		items = order_tags([(ay * price + by, price, color, prefix, kind) for price, color, prefix, kind in self._tags])
		ys = stack([item[0] for item in items], h, bottom - h / 2)
		# the price where the axis values start (right of the plot + implot's label padding), so all values
		# line up with them; a word before it ("Bid") reaches into the plot
		value_x = pos.x + size.x + label_padding
		price_w = max(imgui.calc_text_size(fmt_price(price)).x for _, price, _, _, _ in items)
		right = value_x + price_w + 5
		edge = self.frame_max.x - 1                  # the frame's right edge: implot sizes the axis for its ticks,
		if right > edge:                             # a wider tag price (and the box) would reach out of it
			value_x -= right - edge
			right = edge
		dl = imgui.get_window_draw_list()
		dl.push_clip_rect(imgui.ImVec2(pos.x, top - h), imgui.ImVec2(edge + 1, bottom + h), True)
		for (_y_price, price, color, prefix, _kind), y in zip(items, ys):
			if not top - h / 2 <= y <= bottom + h / 2:
				continue
			word = f"{prefix} " if prefix else ""
			word_w = imgui.calc_text_size(word).x if word else 0.0
			left = value_x - 5 - word_w
			col = u32(color)
			dl.add_rect_filled(imgui.ImVec2(left, y - h / 2), imgui.ImVec2(right, y + h / 2), col, 2.0)
			luminance = 0.299 * color.x + 0.587 * color.y + 0.114 * color.z
			text_col = u32(TEXT_DARK if luminance > 0.6 else imgui.ImVec4(1, 1, 1, 1))
			if word:
				dl.add_text(imgui.ImVec2(value_x - word_w, y - text_h / 2), text_col, word)
			dl.add_text(imgui.ImVec2(value_x, y - text_h / 2), text_col, fmt_price(price))
		dl.pop_clip_rect()

	def _hex(self, value: str) -> imgui.ImVec4:
		"""A "#RRGGBB" color (grey when it cannot be read)."""
		color = _COLORS.get(value)
		if color is None:
			try:
				color = _COLORS[value] = rgba(value)
			except (ValueError, IndexError):
				color = rgba("#B2B5BE")
		return color

	def _color(self, name: str) -> imgui.ImVec4:
		"""A color from the settings ("#RRGGBB")."""
		value = getattr(self.settings, name)
		color = _COLORS.get(value)
		if color is None:
			try:
				color = _COLORS[value] = rgba(value)
			except ValueError:
				color = rgba(getattr(Settings(), name))
		return color

	def _last_price(self, a: dict[str, np.ndarray]) -> None:
		"""A line at the newest close (its price is on the axis already, in the candle's color)."""
		line = self.settings.line("last_price")
		if not line.show or not len(a["close"]):
			return
		ax, bx, ay, by = self._px()
		y = round(ay * float(a["close"][-1]) + by) + 0.5
		pos, size = implot.get_plot_pos(), implot.get_plot_size()
		implot.push_plot_clip_rect()
		col, width, dash = self._stroke(line)
		_line(implot.get_plot_draw_list(), imgui.ImVec2(pos.x, y), imgui.ImVec2(pos.x + size.x, y), col, width, dash)
		implot.pop_plot_clip_rect()

	def _bid_ask(self) -> None:
		"""Lines at the latest bid and ask, their prices on the axis."""
		q = self.session.quotes.get(self.symbol)
		if q is None:
			return
		for price, name in ((q.bid, "bid"), (q.ask, "ask")):
			if price > 0:
				self._hline(price, self.settings.line(name), tag_prefix=name.title(), tag_kind=name)

	def _position_line(self) -> None:
		p = self.session.positions.get(self.symbol)
		if p is None or not p.qty:
			return
		last = self.series.last_close if self.series is not None else None
		pnl = (last - p.avg_price) * p.qty if last is not None else p.unrealized_pl
		line = self.settings.line("position_long" if p.qty > 0 else "position_short")
		pnl_color = self._hex(self.settings.up_color if pnl >= 0 else self.settings.down_color)
		lead = (f"{pnl:+,.2f}", pnl_color) if self.settings.show_position_pl else None
		if self._hline(p.avg_price, line, label=f"{p.qty:g}", closable=self.session.ready, lead=lead):
			self.close_request = ([ClosePosition(symbol=self.symbol)],
				f"Close the {self.symbol} position ({p.qty:g}) at market?", self.settings.confirm_close)

	def _order_lines(self) -> None:
		self._tool_hovered = False                   # this frame's drag tools set it (orders first, then levels)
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
			if self._hline(price, line, label=label, closable=self.session.ready, outlined=True, owner=o.id):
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
				self._hline(limit, line, label=f"Limit {o.qty - o.filled_qty:g}", outlined=True, owner=lk)
				if not self._close_hovered:
					self._drag_limit(o, limit, price)
			if line.show:
				_ax, _bx, ay, by = self._px()
				for p in (price, limit) if limit is not None else (price,):
					groups.setdefault(o.parent_id or o.id, []).append(round(ay * p + by) + 0.5)
			if not self._close_hovered:                  # the x clicks; it does not grab the line
				self._drag_order(o, price)
		self._partial_lines()
		if self.settings.link_orders:
			self._link_groups(groups)

	def _partial_link(self, level: float, tp: float, label: str, line: LineStyle, label_right: float,
			tagged: bool = True) -> None:
		"""Which take profit a Cancel Partial level belongs to: a dotted line in its color from the middle of its label
		to that take profit's line, a dot where it meets it (several brackets: each to its own). ``tagged`` False (tags
		hidden): from the level's line, where the label's middle would be."""
		_ax, _bx, ay, by = self._px()
		y0, y1 = round(ay * level + by) + 0.5, round(ay * tp + by) + 0.5
		tw = imgui.calc_text_size(label)
		right = implot.get_plot_pos().x + implot.get_plot_size().x
		x = round(right - label_right - tw.x / 2) + 0.5     # the label's middle (as _hline places it)
		half = tw.y / 2 + 2 if tagged else 0.0               # from the label box's edge, not through it
		a, b = (y0 + half, y1) if y1 > y0 else (y1, y0 - half)
		if b - a < 1:
			return
		col = u32(self._hex(line.color))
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
			if self._hline(level, line, label=label if tagged else "", outlined=True, label_right=right, closable=tagged,
					owner=key):
				self.partial.off.add(b.entry.id)          # its x: no Cancel Partial for this bracket
				self.session.note("info", f"{b.entry.symbol} {b.entry.id}: cancel partial removed for this bracket")
				continue
			if line.show:
				self._partial_link(level, target, label, line, right, tagged)
			if not line.show or not self.session.ready or self._close_hovered:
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
		self._tool_hovered |= bool(hovered or held)
		return changed, value, hovered, held

	def _drag_limit(self, o: Order, limit: float, stop: float) -> None:
		"""The drag line on a stop limit's limit line: dropped, the limit alone is replaced (not past the stop: at
		or above it for a buy, at or below it for a sell)."""
		if not self.session.ready:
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
		if not self.session.ready or o.type == "market":
			return
		drag = self._drag_y(o.id, hash(o.id) & 0x7FFFFFFF, price)
		if drag is None:
			return
		changed, value, hovered, held = drag
		if held:
			lo, hi = self._bounds(o)                 # a bracket's orders stay on their sides (the broker refuses else)
			self._drag[o.id] = min(max(bracket.round_price(value), lo), hi)
			return
		dropped = self._drag.pop(o.id, None)
		if dropped is None or abs(dropped - (order_price(o) or 0)) < 1e-9:
			return
		if o.type in ("stop", "stop_limit"):
			cmd = ReplaceOrder(id=o.id, stop_price=dropped)
			if o.type == "stop_limit" and o.limit_price is not None and o.stop_price is not None:
				limit = self._replaced.get(f"{o.id}#limit", (o.limit_price, 0.0))[0]    # a limit just moved: that one
				cmd.limit_price = bracket.round_price(limit + dropped - o.stop_price)
		else:
			cmd = ReplaceOrder(id=o.id, limit_price=dropped)
		why = self._triggers_now(o, dropped) if self.settings.warn_marketable else ""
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

	def _triggers_now(self, o: Order, price: float) -> str:
		"""Why ``o`` moved to ``price`` would fill or trigger at once ("" if not): from the current quote. Not for the
		legs of an entry still working (they wait for it)."""
		parent = self.session.orders.get(o.parent_id) if o.parent_id else None
		if parent is not None and parent.role == "entry" and parent.status not in FINAL:
			return ""
		q = self.session.quotes.get(o.symbol)
		if q is None:
			return ""
		return bracket.triggers_now(o.side, o.type, price, q.bid, q.ask)

	def _plan_tps(self) -> list[float]:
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

	r_multiple = 2.0                                     # set by the panel from the settings

	def _plan_lines(self) -> None:
		self._dragging_level = False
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
			self._hline(e, self._plan_line("plan_entry"), label=f"Entry {i + 1}", label_fill=self._dark("plan_entry"),
				label_right=230, owner=f"level{1000 + i}")
			self.entries[i] = self._drag_level(1000 + i, e)
		if self.stop is not None:
			self._hline(self.stop, self._plan_line("plan_stop"), label="Stoploss", label_fill=self._dark("plan_stop"),
				label_right=230, owner="level1100")
			self.stop = self._drag_level(1100, self.stop)
		for i, tp in enumerate(self._plan_tps()):        # one per entry, in its order (Add bracket's: no entry)
			self._hline(tp, self._plan_line("plan_target"), label=f"Target {i + 1}" if self.entries else "Target",
				label_fill=self._dark("plan_target"), label_right=230)
		# its label further left than the entry's, so both stay readable
		for i, limit in self._plan_limits():
			self._hline(limit, self._styled_plan_line("plan_limit"), label=f"Stop Limit {i + 1}",
				label_fill=self._dark("plan_limit"), label_right=330, owner=f"level{1200 + i}")

	def _plan_line(self, name: str) -> LineStyle:
		"""A planned level's style, always shown: switched off, the level would be invisible but still set."""
		return msgspec.structs.replace(self._styled_plan_line(name), show=True)

	def _styled_plan_line(self, name: str) -> LineStyle:
		"""A planned line in its color and width, in the style of all planned lines (Settings: plan_style)."""
		return msgspec.structs.replace(self.settings.line(name), style=self.settings.plan_style)

	def _dark(self, name: str) -> imgui.ImVec4:
		"""The label box of a planned level: its line color, darker."""
		c = self._hex(self.settings.line(name).color)
		return imgui.ImVec4(c.x * 0.6, c.y * 0.6, c.z * 0.6, c.w)

	def _drag_level(self, id: int, price: float) -> float:
		drag = self._drag_y(f"level{id}", id, price)
		if drag is None:
			return price
		changed, value, hovered, held = drag
		if held:
			self._dragging_level = True
		return bracket.round_price(value) if changed else price

	# -- mouse ---------------------------------------------------------------------------

	def _mouse(self, n: int, time_axis_here: bool = True) -> None:
		"""TradingView's mouse:

		- wheel on the chart or the time axis: zoom the time axis (the right edge stays)
		- CTRL+wheel on the chart: zoom the time axis around the mouse (the bar under it stays)
		- drag the chart: move it (time; prices too once the price axis is scaled by hand)
		- drag / wheel on the price axis: scale prices (auto-scale off); double-click it: auto-scale again
		- drag the time axis: zoom the time axis
		- double-click the chart: the newest bars, auto-scale
		- the level actions (Settings: Hotkeys; SHIFT / CTRL / ALT+Click by default): entry / stop / clear
		"""
		io = imgui.get_io()
		self.plot_rect = (implot.get_plot_pos(), implot.get_plot_size())
		on_plot = implot.is_plot_hovered()
		# the axis areas: implot reports no hover on locked axes, so by the plot's rectangle (the price axis
		# right of it, the time axis below it, both up to the frame's edge)
		pos, size = self.plot_rect
		frame = self.frame_max
		m = io.mouse_pos
		# not while a dialog (settings, confirmation) is open over the chart
		inside = not imgui.is_popup_open("", imgui.PopupFlags_.any_popup_id | imgui.PopupFlags_.any_popup_level)
		right, bottom = pos.x + size.x, pos.y + size.y
		on_price = inside and right < m.x <= frame.x and pos.y <= m.y <= bottom
		on_time = time_axis_here and inside and bottom < m.y <= frame.y and pos.x <= m.x <= right
		shift, ctrl, alt = modifiers()
		bindings = {a: self.settings.binding(a) for a in LEVEL_ACTIONS}
		# a key of a click binding held: the click is that action's, it does not move the chart
		modifier = shift or ctrl or alt or any(b.key and b.button == "left" and self._held(b.key) for b in bindings.values())
		left = imgui.MouseButton_.left

		if imgui.is_mouse_double_clicked(left) and not modifier:
			if on_price:
				self.auto_y = True
				return
			if on_plot and not self._tool_hovered and not self._close_hovered:
				self._fit, self.auto_y = True, True
				return
		if imgui.is_mouse_clicked(left):
			if on_plot and not modifier and not self._tool_hovered and not self._close_hovered:
				self._gesture = "pan"
			elif on_price:
				self._gesture = "price"
			elif on_time:
				self._gesture = "time"
		if not imgui.is_mouse_down(left):
			self._gesture = None

		ax, _bx, ay, _by = self._px()
		dx, dy = io.mouse_delta.x, io.mouse_delta.y
		if self._gesture == "pan" and (dx or dy) and ax:
			bars = dx / ax
			self._xlim = (self._xlim[0] - bars, self._xlim[1] - bars)
			if not self.auto_y and ay:
				move = dy / ay
				self._ylim = (self._ylim[0] - move, self._ylim[1] - move)
		elif self._gesture == "price" and dy:
			self._scale_prices(math.exp(dy * 0.006))
		elif self._gesture == "time" and dx:
			self._zoom_time(math.exp(-dx * 0.006), n)

		wheel = io.mouse_wheel
		if wheel:
			if on_price:
				self._scale_prices(0.9 ** wheel)
			elif on_plot or on_time:
				self._zoom_time(0.9 ** wheel, n, self._mouse_x() if on_plot and ctrl else None)

		clear = bindings["clear"]
		if not clear.button and not binding_problem(clear) and inside and not io.want_text_input:
			k = getattr(imgui.Key, clear.key, None)       # a key alone clears wherever the mouse is (no price needed)
			if k is not None and imgui.is_key_pressed(k, False):
				self.clear_levels()
				return
		if not on_plot or self._drag or self._dragging_level or self._close_hovered:
			return
		action = self._level_action({a: b for a, b in bindings.items() if not (a == "clear" and not b.button)})
		if action is None:
			return
		price = bracket.round_price(implot.get_plot_mouse_pos().y)
		if price <= 0:
			return
		if action == "clear":
			self.clear_levels()
		elif action == "entry":
			self.entries = bracket.place_entry(self.entries, price, self.settings.max_entries)
		elif action == "stop":
			self.stop = price

	def _held(self, key: str) -> bool:
		"""A binding's key held down: Shift / Ctrl / Alt from modifiers() (also without the window's focus), others
		from imgui."""
		if key in MODIFIER_KEYS:
			return modifiers()[MODIFIER_KEYS.index(key)]
		k = getattr(imgui.Key, key, None)
		return k is not None and imgui.is_key_down(k)

	def _level_action(self, bindings: dict) -> str | None:
		"""The level action (Settings: Hotkeys) the mouse or keyboard asks for now, the mouse over the plot: its click
		with its key held, or its key pressed alone. A binding with a key wins over one without (Right click /
		CTRL+Right click); bindings that can not work are skipped."""
		typing = imgui.get_io().want_text_input
		matches = []
		for action, b in bindings.items():
			if binding_problem(b):
				continue
			if b.button:
				button = imgui.MouseButton_.left if b.button == "left" else imgui.MouseButton_.right
				if imgui.is_mouse_clicked(button) and (not b.key or self._held(b.key)):
					matches.append((bool(b.key), action))
			elif not typing:
				k = getattr(imgui.Key, b.key, None)
				if k is not None and imgui.is_key_pressed(k, False):
					matches.append((True, action))
		return max(matches)[1] if matches else None

	def _mouse_x(self) -> float | None:
		"""The mouse's x in bars (the current plot's transform)."""
		ax, bx, _ay, _by = self._px()
		return (imgui.get_io().mouse_pos.x - bx) / ax if ax else None

	def _gesture_cursor(self) -> None:
		"""Our cursor while one of our drags runs: implot shows "not allowed" when a plot with locked axes is
		dragged (the panning is ours), which then stayed on screen. Last in the frame, so it wins."""
		cursor = {"pan": imgui.MouseCursor_.hand, "price": imgui.MouseCursor_.resize_ns,
			"time": imgui.MouseCursor_.resize_ew}.get(self._gesture or "")
		if cursor is not None:
			imgui.set_mouse_cursor(cursor)

	def _zoom_time(self, factor: float, n: int, anchor: float | None = None) -> None:
		"""Time axis wider (factor > 1) or narrower around ``anchor`` (a bar position that stays where it
		is on screen); without one its right edge stays where it is."""
		lo, hi = self._xlim
		width = min(max((hi - lo) * factor, MIN_VISIBLE_BARS), max(n, MIN_VISIBLE_BARS) + RIGHT_MARGIN * 4)
		if anchor is None or hi <= lo:
			self._xlim = (hi - width, hi)
			return
		left = anchor - (anchor - lo) * width / (hi - lo)
		self._xlim = (left, left + width)

	def _scale_prices(self, factor: float) -> None:
		"""Price axis range times factor around its middle; auto-scale off."""
		lo, hi = self._ylim
		mid, half = (lo + hi) / 2, max((hi - lo) / 2 * factor, 1e-6)
		self._ylim = (mid - half, mid + half)
		self.auto_y = False
