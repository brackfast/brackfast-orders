"""The chart: candles of one symbol and timeframe, the account's orders and position on it, and
bracket levels clicked into it.

	SHIFT+Click   entry level (up to 4)      CTRL+Click   stop level      Esc         clear     (by default:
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
from datetime import datetime, timezone
from typing import Any

import msgspec
import numpy as np
from imgui_bundle import imgui, implot

from brackfast_gateway.protocol import Order

from . import bracket
from .series import NY, POST, PRE, REGULAR, Series, session_kinds
from .session import Session
from .settings import LEVEL_ACTIONS, MODIFIER_KEYS, LineStyle, Settings, binding_problem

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


from .orderlayer import OrderLayer, plot_px  # noqa: E402  (it uses the helpers above)


class ChartView:
	def __init__(self, session: Session, settings: Any = None) -> None:
		self.session = session
		self.settings = settings or Settings()      # colors, bid / ask lines (changed by the settings dialog)
		self.series: Series | None = None
		self.layer = OrderLayer(self)                      # position, orders, levels and their drags (orderlayer.py)
		self.trade_request: tuple | None = None            # the "+" menu's choice (ticket.trade_menu): the app sends it
		                                                   # or opens the ticket
		self._plus_price: float | None = None              # the price the "+" was clicked at (its menu)
		self.plus_hovered = False                          # the mouse on the "+": it clicks, the chart does not pan
		self._open_plus = False
		self._fit = True
		self.auto_y = True                                 # price axis follows the visible bars (off: scaled by hand)
		self._regular = False                              # the series shows regular trading hours only
		self._loads = 0                                    # the series' loads / prepended bars seen so far
		self._prepended = 0
		self._gesture: str | None = None                   # "pan" | "price" | "time" while the left button is down
		self.save_settings = False                         # changed on the chart (trading hours): the app saves them
		self.notice = ""                                   # a note at the top right (a newer version): the app sets it
		self.notice_id = ""                                # what the note is about (the version): its x hides it for that
		self.notice_tip = ""                               # the note's tooltip
		self.notice_clicked = False                        # the note was clicked: the app acts and clears it
		self._notice_closed = ""                          # the notice_id closed with its x (until another one comes)
		self.plot_rect: tuple | None = None                # (pos, size) of the plot, last frame
		self.frame_max = imgui.ImVec2(0, 0)                # bottom right corner of the plot with its axes
		self._n = 0
		self._xticks: list[float] = []                     # this frame's ticks: where the grid lines go
		self._yticks: list[float] = []
		self._tags: list[tuple[float, imgui.ImVec4, str, str]] = []
		self._panes: dict[str, tuple] = {}                 # "price" / "volume" -> geometry (crosshair labels)
		self._xlim = (0.0, 1.0)
		self._ylim = (0.0, 1.0)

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

	# the layer's levels and requests, as the panel and the app use them (panel.Levels)
	entries = property(lambda self: self.layer.entries, lambda self, v: setattr(self.layer, "entries", v))
	stop = property(lambda self: self.layer.stop, lambda self, v: setattr(self.layer, "stop", v))
	limit_offsets = property(lambda self: self.layer.limit_offsets)
	close_request = property(lambda self: self.layer.close_request,
		lambda self, v: setattr(self.layer, "close_request", v))
	partial = property(lambda self: self.layer.partial, lambda self, v: setattr(self.layer, "partial", v))
	r_multiple = property(lambda self: self.layer.r_multiple, lambda self, v: setattr(self.layer, "r_multiple", v))

	def clear_levels(self) -> None:
		self.layer.clear_levels()

	def orders_sent(self) -> None:
		"""The panel sent orders: the levels cleared (the orders' own lines take over), the price axis fitted again so
		that the new orders are in view."""
		self.layer.clear_levels()
		self.auto_y = True

	# the order layer's host (orderlayer.py)

	@property
	def last_close(self) -> float | None:
		return self.series.last_close if self.series is not None else None

	def tag(self, price: float, color: imgui.ImVec4, prefix: str = "", kind: str = "") -> None:
		self._tag(price, color, prefix, kind)

	def stroke(self, line: LineStyle) -> tuple[int, float, tuple[float, float] | None]:
		return self._stroke(line)

	def hex(self, value: str) -> imgui.ImVec4:
		return self._hex(value)

	def pnl_color(self, positive: bool) -> imgui.ImVec4:
		return self._hex(self.settings.up_color if positive else self.settings.down_color)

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
		if self.auto_y and not self.layer.holding:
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
		self.layer.begin_frame()
		self.layer.draw()
		self._plus()
		self._notice()
		tags = self._tag_geometry()                  # drawn after end_plot: in front of the pane's frame
		self._panes = {"price": self._pane_geometry()}
		lim = implot.get_plot_limits()
		self._xlim = (lim.x.min, lim.x.max)
		self._ylim = (lim.y.min, lim.y.max)
		self._mouse(n, time_axis_here=not volume)    # changes the limits for the next frame
		implot.end_plot()
		self._draw_tags(*tags)
		self._trade_menu()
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
		levels = self.layer.y_levels()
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
		"""The current plot's linear plot -> pixel transform (orderlayer.plot_px)."""
		return plot_px()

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
		self.layer.close_hovered |= on_box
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
			imgui.HoveredFlags_.allow_when_blocked_by_active_item) and self._gesture is None and not self.layer.dragging_order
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
				self.layer.hline(price, self.settings.line(name), tag_prefix=name.title(), tag_kind=name)

	# -- mouse ---------------------------------------------------------------------------

	def _mouse(self, n: int, time_axis_here: bool = True) -> None:
		"""TradingView's mouse:

		- wheel on the chart or the time axis: zoom the time axis (the right edge stays)
		- CTRL+wheel on the chart: zoom the time axis around the mouse (the bar under it stays)
		- drag the chart: move it (time; prices too once the price axis is scaled by hand)
		- drag / wheel on the price axis: scale prices (auto-scale off); double-click it: auto-scale again
		- drag the time axis: zoom the time axis
		- double-click the chart: the newest bars, auto-scale
		- the level actions (Settings: Hotkeys; SHIFT / CTRL+Click and Esc by default): entry / stop / clear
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
			if on_plot and not self.layer.tool_hovered and not self.layer.close_hovered and not self.plus_hovered:
				self._fit, self.auto_y = True, True
				return
		if imgui.is_mouse_clicked(left):
			if (on_plot and not modifier and not self.layer.tool_hovered and not self.layer.close_hovered
					and not self.plus_hovered):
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
		if not on_plot or self.layer.holding or self.layer.close_hovered:
			return
		action = self._level_action({a: b for a, b in bindings.items() if not (a == "clear" and not b.button)})
		if action is None:
			return
		price = bracket.round_price(implot.get_plot_mouse_pos().y)
		if price <= 0:
			return
		self.layer.apply_level(action, price)

	def _plus(self) -> None:
		"""TradingView's "+" at the price axis, at the mouse's price while it is over the plot (trading on): a click
		opens the menu of orders at that price (``_trade_menu``)."""
		from . import ticket                         # (it uses this module's helpers)
		self.plus_hovered = False
		if not self.layer.can_act or self.layer.holding or self.layer.tool_hovered or not implot.is_plot_hovered():
			return
		if imgui.is_popup_open("", imgui.PopupFlags_.any_popup_id | imgui.PopupFlags_.any_popup_level):
			return
		price = bracket.round_price(implot.get_plot_mouse_pos().y)
		if price <= 0:
			return
		_ax, _bx, ay, by = self._px()
		pos, size = implot.get_plot_pos(), implot.get_plot_size()
		y = ay * price + by
		dl = implot.get_plot_draw_list()
		implot.push_plot_clip_rect()
		color = self._cross_color()
		p0, p1 = ticket.plus_box(dl, pos.x + size.x - 2, y, u32(imgui.ImVec4(color.x, color.y, color.z, 1.0)),
			u32(self._color("background")))
		implot.pop_plot_clip_rect()
		m = imgui.get_io().mouse_pos
		self.plus_hovered = p0.x <= m.x <= p1.x and p0.y <= m.y <= p1.y
		if self.plus_hovered:
			imgui.set_tooltip(f"Orders at {fmt_price(price)}")
			if imgui.is_mouse_clicked(imgui.MouseButton_.left):
				self._plus_price = price
				self._open_plus = True               # opened outside the plot (_trade_menu): its id there

	def _trade_menu(self) -> None:
		"""The "+" menu: ``ticket.trade_menu`` at the price clicked; its choice goes to ``trade_request``."""
		from . import ticket
		from .panel import in_this_window
		if self._plus_price is None:
			return
		if self._open_plus:
			self._open_plus = False
			imgui.open_popup("##plus")
		in_this_window()
		if imgui.begin_popup("##plus"):
			choice = ticket.trade_menu(self.session, self.settings, self.symbol, self._plus_price)
			if choice is not None:
				self.trade_request = choice
				imgui.close_current_popup()
			imgui.end_popup()
		else:
			self._plus_price = None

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
