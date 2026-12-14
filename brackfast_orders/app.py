"""Brackfast: the window. The session's network side runs on an asyncio loop in a second thread.

	brackfast                                   # the gateway from Settings -> Connection (default 127.0.0.1:4102)
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
import threading
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from imgui_bundle import hello_imgui, imgui, immapp, implot

from brackfast_gateway.autostart import GatewayStarter
from brackfast_gateway.protocol import FINAL, CancelOrder, ClosePosition

from . import __version__, about, edition, look, qtyedit, redact, settings as settings_mod, ticket as ticket_mod, updates
from .chart import BUY, SELL, ChartView, fmt_price, rgba, to_hex
from .connectors import Connector, GatewayConnector
from .panel import (GREEN, GREY, RED, WARN, BracketPanel, begin_dialog, clicked_outside, in_this_window, key_label,
	panel_width)
from .series import CHART_TIMEFRAMES, NY, timeframe_seconds
from .partial import PartialWatch
from .session import Session
from .symbols import LIST_WIDTH, SymbolList
from .titlebar import follow_os_windows, round_corners, set_app_id, set_window_icon, title_bar

# The settings each tab of the settings dialog shows: what its Defaults button sets back
SETTINGS_TABS = {
	"Connection": ("gateway_host", "gateway_port", "start_gateway"),
	"Chart": ("up_color", "down_color", "background", "axis_background", "show_watermark", "show_ohlcv", "session",
		"show_session_badge", "show_sessions", "premarket_color", "postmarket_color", "show_volume", "volume_up", "volume_down"),
	"Lines": ("lines", "plan_style", "order_active_style", "order_inactive_style"),
	"Orders": ("confirm_cancel", "confirm_close", "warn_marketable", "confirm_orders", "confirm_menu", "default_qty", "link_orders",
		"show_partial_levels", "max_risk", "daily_loss_limit", "show_day_pl", "show_position_pl", "max_entries", "stop_entries"),
	"Hotkeys": ("hotkeys", "level_bindings"),
}
RECENT_SYMBOLS = 20                               # at most this many in the symbol combo
FONT_SIZE = 14.0                                  # pixels at 100 % display scaling
FONT_FILE = "fonts/Roboto/Roboto-Regular.ttf"     # in imgui_bundle's assets (as the Brackfast Gateway)
CHART_FONT_SIZE = 13.0                            # everything in the chart pane (axes, labels, tags)
BODY_PADDING = 4.0                                # pixels between the window's edge and its content
PLOT_PADDING = 3.0                                # pixels between a chart pane's frame and its plot / axes
BOTTOM_HEIGHT = 285                                # the Positions / Orders / Log tabs, by default (Settings: bottom_height)
SPLITTER = 8                                       # the bar between chart and tabs that moves their border
LEVEL_COLORS = {"warning": WARN, "error": RED}
# Off Windows: one ordinary OS window with the system's frame, no multi-viewports. Brackfast's own frameless window
# (Windows) needs the window's place on the screen for the mouse: Wayland compositors (GNOME, WSLg) place windows
# themselves and do not report it, so the mouse was off by about a title bar's height (2026-11-30, WSLg).
OS_WINDOW = sys.platform != "win32"
LED_GREEN = imgui.ImVec4(0.22, 0.84, 0.36, 1.0)        # the top bar's gateway LED: ready
LED_AMBER = imgui.ImVec4(1.00, 0.68, 0.10, 1.0)        # gateway connected, not ready (or its order updates down)
LED_RED = imgui.ImVec4(0.95, 0.24, 0.24, 1.0)          # gateway not connected
LED_PAPER = imgui.ImVec4(0.33, 0.56, 1.00, 1.0)        # the account's name (PAPER / LIVE), as the gateway's bar:
LED_LIVE = imgui.ImVec4(1.00, 0.50, 0.12, 1.0)         #   blue paper, orange live (green / red: the connection)
LED_OFF = imgui.ImVec4(0.30, 0.32, 0.35, 1.0)          # no account (offline)
# keys a hotkey can have (imgui.Key member names): not letters and digits, those type a symbol or timeframe
HOTKEY_KEYS = [f"f{i}" for i in range(1, 13)] + ["insert", "delete", "home", "end", "page_up", "page_down", "pause",
	"scroll_lock", "print_screen"]


def _x_button(id: str) -> bool:
	"""A small square button with an x drawn in its middle (a text "x" sits off center): cancel / close."""
	side = imgui.get_text_line_height()
	clicked = imgui.invisible_button(f"##x{id}", imgui.ImVec2(side, side))
	color = imgui.Col_.button_active if imgui.is_item_active() else (
		imgui.Col_.button_hovered if imgui.is_item_hovered() else imgui.Col_.button)
	p0, p1 = imgui.get_item_rect_min(), imgui.get_item_rect_max()
	dl = imgui.get_window_draw_list()
	dl.add_rect_filled(p0, p1, imgui.get_color_u32(color), imgui.get_style().frame_rounding)
	inset = round(side * 0.3)
	ink = imgui.get_color_u32(imgui.Col_.text)
	dl.add_line(imgui.ImVec2(p0.x + inset, p0.y + inset), imgui.ImVec2(p1.x - inset, p1.y - inset), ink, 1.5)
	dl.add_line(imgui.ImVec2(p0.x + inset, p1.y - inset), imgui.ImVec2(p1.x - inset, p0.y + inset), ink, 1.5)
	return clicked


def _ny(ts: datetime | None, fmt: str = "%H:%M:%S") -> str:
	return "" if ts is None else ts.astimezone(NY).strftime(fmt)


class BrackfastApp:
	def __init__(self, session: Session, settings: settings_mod.Settings, starter: GatewayStarter | None = None) -> None:
		self.session = session
		self.settings = settings
		self.starter = starter                          # starts the Brackfast Gateway when none runs (None: not ours to)
		self.starters: list[GatewayStarter] = [starter] if starter is not None else []    # each one stopped at the end
		self.connected_to = connection(settings)        # what the session's connector was made from
		self.chart = ChartView(session, settings)
		self.panel = BracketPanel(session, self.chart, settings)
		self.partial = PartialWatch(session, lambda: self.settings.partial_cancel_pct)    # Cancel Partial (partial.py)
		self.chart.partial = self.partial
		self.panel.partial = self.partial
		self.panel.popup_outside = True               # its Confirm drawn after the tabs: the Order tab's orders use it
		self.ticket = ticket_mod.TicketView(session, settings, self._send_ticket)    # the panel's Order tab
		self.chart.layer.ticket = self.ticket
		self.panel_tab = "bracket"                    # the panel's tab shown: "bracket" | "order"
		self.symbol_input = settings.symbol
		self.recent: list[str] = [settings.symbol]    # symbols shown in this run, newest first (the combo)
		self.timeframes: set[str] = {settings.timeframe}    # timeframes shown in this run (the timeframe combo)
		self.quick_text = ""                          # the type-to-switch box: its text, opened this frame
		self.quick_open = False
		self.quick_cursor_frames = 0                  # frames the cursor is put after the text
		self.symbol_list = SymbolList()               # the market's symbols under the symbol boxes (as Brackfast Charts)
		self.bar_list = SymbolList()                  # ... under the top bar's symbol field
		self.bar_typed = False                        # typed into the top bar's symbol field: its list shown
		self.bar_list_shown = False                   # ... drawn last frame
		self.bar_list_hovered = False                 # ... the mouse on it last frame
		self.working_only = True
		self.active_only = False                     # Orders tab: open / partly filled only (no held, no pending)
		self.panel_scrolls = False                   # the panel needed its scrollbar last frame: wider by it
		self.settings_requested = False
		self.settings_inside = True                  # the settings dialog fits in Brackfast's window
		self.settings_pane = imgui.ImVec2(0, 0)      # the largest settings tab seen: its pane's size
		self.updates = updates.UpdateCheck()         # Settings -> About, and the chart's notice
		self.maximized = False                       # filling the monitor's work area (taskbar left free)
		self.restore: tuple[imgui.ImVec2, imgui.ImVec2] | None = None    # place before maximizing
		self.place: tuple[imgui.ImVec2, imgui.ImVec2] | None = None      # set at the next frame's start
		self.fullscreen = False                      # covering the whole monitor, no title bar (F11)
		self.fs_restore: tuple[imgui.ImVec2, imgui.ImVec2] | None = None   # place before fullscreen
		self.capturing: str | None = None            # Settings: the hotkey action waiting for its new key
		self.center = imgui.ImVec2(700, 500)         # of the window: dialogs open there

	def run(self) -> None:
		self.chart.show(self.settings.symbol, self.settings.timeframe)
		if self.settings.check_updates:
			self.updates.start()                     # at start, in the background; a newer one: the chart says so
		# The OS main window stays hidden: Brackfast's window is a Dear ImGui window in an OS window of its
		# own (multi-viewports) with our title bar instead of the system's, as the Brackfast Gateway's.
		set_app_id()                                 # before the first window: our own taskbar group
		params = hello_imgui.RunnerParams()
		params.app_window_params.window_title = f"{edition.name()} {__version__}"
		if OS_WINDOW:                                # the OS window itself, framed by the system (OS_WINDOW)
			params.app_window_params.window_geometry.size = (1500, 950)
			params.app_window_params.restore_previous_geometry = True
			params.imgui_window_params.enable_viewports = False
		else:
			params.app_window_params.hidden = True
			# as large as the monitor's work area: imgui keeps a dialog (Settings) within the main viewport's size,
			# 800 x 600 by default (the Lines tab scrolled)
			params.app_window_params.window_geometry.full_screen_mode = hello_imgui.FullScreenMode.full_monitor_work_area
			params.imgui_window_params.enable_viewports = True
		params.imgui_window_params.default_imgui_window_type = hello_imgui.DefaultImGuiWindowType.no_default_window
		params.imgui_window_params.show_menu_bar = False
		params.imgui_window_params.show_status_bar = False
		params.imgui_window_params.tweaked_theme.theme = hello_imgui.ImGuiTheme_.so_dark_accent_blue
		params.imgui_window_params.remember_theme = False
		params.fps_idling.fps_idle = 15.0
		params.callbacks.show_gui = self.gui
		params.callbacks.post_init = self._post_init
		params.callbacks.pre_new_frame = self._pre_new_frame
		params.callbacks.setup_imgui_style = self._style
		params.callbacks.load_additional_fonts = self._fonts
		params.ini_folder_type = hello_imgui.IniFolderType.app_user_config_folder
		params.ini_filename = "Brackfast Orders/brackfast-orders.ini"
		addons = immapp.AddOnsParams()
		addons.with_implot = True
		immapp.run(params, addons)
		self.chart.close()

	# -- frame -----------------------------------------------------------------------------

	@staticmethod
	def _fonts() -> None:
		"""Roboto (imgui_bundle's assets, Apache License 2.0) instead of Hello ImGui's default font."""
		hello_imgui.load_font(FONT_FILE, FONT_SIZE)

	@staticmethod
	def _style() -> None:
		"""After the theme: the font size (ImGui >= 1.92 scales its fonts to it), as the Brackfast Gateway's. The check
		marks grey instead of the theme's blue (the only blue in the grey theme), a checked box as an unchecked one."""
		style = imgui.get_style()
		style.font_size_base = FONT_SIZE
		look.apply(style)                        # flat buttons, no border shadow, 2 px corners, 20 px controls (look.py)
		style.set_color_(imgui.Col_.check_mark, imgui.ImVec4(0.88, 0.88, 0.88, 1.0))
		style.set_color_(imgui.Col_.checkbox_selected_bg, style.color_(imgui.Col_.frame_bg))
		# the selected row of lists, combos and tables (the chart's symbol among the positions, a combo's current
		# entry) in Brackfast's blue (#3B6EF5, the logo's), lighter while hovered; as Chartfast's
		blue = (0x3B / 255, 0x6E / 255, 0xF5 / 255)
		style.set_color_(imgui.Col_.header, imgui.ImVec4(*blue, 0.60))
		style.set_color_(imgui.Col_.header_hovered, imgui.ImVec4(*blue, 0.35))
		style.set_color_(imgui.Col_.header_active, imgui.ImVec4(*blue, 0.75))

	@staticmethod
	def _pre_new_frame() -> None:
		"""Before each frame: the OS windows' rounded corners, and no docking (a window dragged onto another
		became tabs of one window that could not be separated again). Each frame, as hello_imgui switches it on
		after post_init; off, imgui also undocks what was docked. On Linux: imgui takes the OS windows' real places
		(``follow_os_windows``)."""
		imgui.get_io().config_flags &= ~imgui.ConfigFlags_.docking_enable
		round_corners()
		follow_os_windows()

	@staticmethod
	def _post_init() -> None:
		io = imgui.get_io()
		io.config_viewports_no_auto_merge = True    # never into the hidden main window
		io.config_windows_move_from_title_bar_only = True    # no imgui title bar: only our bar moves it
		implot.get_style().plot_padding = imgui.ImVec2(PLOT_PADDING, PLOT_PADDING)    # around each chart pane

	def gui(self) -> None:
		if OS_WINDOW:                                # the whole OS window; the system moves and sizes it. Alone: a later
			vp = imgui.get_main_viewport()           # set_next_window_* replaces these (the first_use_ever below did,
			imgui.set_next_window_pos(vp.work_pos, imgui.Cond_.always)    # and the .ini's old place won)
			imgui.set_next_window_size(vp.work_size, imgui.Cond_.always)
			self.place = None
		else:
			imgui.set_next_window_pos(imgui.ImVec2(80, 60), imgui.Cond_.first_use_ever)
			imgui.set_next_window_size(imgui.ImVec2(1000, 1000), imgui.Cond_.first_use_ever)
		if self.place is not None:                   # maximize / restore: the window's new place this frame
			imgui.set_next_window_pos(self.place[0], imgui.Cond_.always)
			imgui.set_next_window_size(self.place[1], imgui.Cond_.always)
			self.place = None
		imgui.push_style_var(imgui.StyleVar_.window_padding, imgui.ImVec2(0, 0))
		if self.starter is not None:                 # the gateway gone for a while: start one again (now and then)
			self.starter.connection(self.session.connected)
		imgui.begin("Brackfast Orders###brackfast", None, imgui.WindowFlags_.no_title_bar | imgui.WindowFlags_.no_collapse
			| imgui.WindowFlags_.no_scrollbar | imgui.WindowFlags_.no_scroll_with_mouse)
		imgui.pop_style_var()
		wp, ws = imgui.get_window_pos(), imgui.get_window_size()
		self.center = imgui.ImVec2(wp.x + ws.x / 2, wp.y + ws.y / 2)
		self.panel.center = self.center
		set_window_icon(imgui.get_window_viewport())    # once per OS window: Brackfast's icon
		if OS_WINDOW:                                # the system's frame has the rest; our bar keeps the gear
			clicked = title_bar(edition.name(), ("settings",), movable=False)
		else:
			clicked = None if self.fullscreen else title_bar(edition.name(), ("settings", "minimize", "maximize", "close"), maximized=self.maximized)
		self._hotkeys(wp, ws)
		if clicked == "close":
			hello_imgui.get_runner_params().app_shall_exit = True
		elif clicked == "maximize":
			self._toggle_maximized(wp, ws)
		elif clicked == "settings":
			self.settings_requested = True
		imgui.push_style_var(imgui.StyleVar_.window_padding, imgui.ImVec2(BODY_PADDING, BODY_PADDING))
		imgui.begin_child("body", imgui.ImVec2(0, 0), imgui.ChildFlags_.always_use_window_padding)
		imgui.pop_style_var()
		self._body()
		self._settings_popup()
		self._alerts_popup()
		self._quick_switch()
		imgui.end_child()
		imgui.end()

	def _body(self) -> None:
		self.session.daily_loss_limit = self.settings.daily_loss_limit
		with self.session.lock:
			self.partial.advance()
			qtyedit.follow_up(self.session)          # a bracket placed again with a new quantity (Alpaca), once cancelled
			self._top_bar()
			avail = imgui.get_content_region_avail()
			panel_w = panel_width() + (imgui.get_style().scrollbar_size if self.panel_scrolls else 0.0)
			chart_w = max(200.0, avail.x - panel_w - 8)
			spacing = imgui.get_style().item_spacing.y
			bottom_h = max(60.0, min(self.settings.bottom_height, avail.y - 150.0 - SPLITTER - 2 * spacing))
			chart_h = max(150.0, avail.y - bottom_h - SPLITTER - 2 * spacing)
			imgui.begin_group()
			imgui.push_font(None, CHART_FONT_SIZE)
			self._update_notice()                    # a newer version: a note in the chart (no popup)
			self.chart.draw(imgui.ImVec2(chart_w, chart_h))
			if self.chart.notice_clicked:
				self.chart.notice_clicked = False
				self._update_action()
			if self.chart.save_settings:             # the trading hours switched on the chart
				self.chart.save_settings = False
				settings_mod.save(self.settings)
			imgui.pop_font()
			imgui.end_group()
			imgui.same_line()
			self._trade_request()
			imgui.begin_child("panel", imgui.ImVec2(panel_w, chart_h), imgui.ChildFlags_.borders)
			self._panel_tabs()
			self.panel_scrolls = imgui.get_scroll_max_y() > 0     # its content taller than it: the scrollbar
			imgui.end_child()
			self._splitter(avail.x, bottom_h, avail.y - 150.0 - SPLITTER - 2 * spacing)
			# framed as the panel and the chart (1 px outline, look.py's corners, the window padding inside)
			imgui.begin_child("bottom", imgui.ImVec2(0, 0), imgui.ChildFlags_.borders)
			self._bottom()
			imgui.end_child()

	def _panel_tabs(self) -> None:
		"""The panel's tabs: Bracket (BracketPanel) and Order (the ticket, ticket.py); the ticket's tab comes to the
		front when the "+" menu opens one. The confirmation after both (either tab's orders)."""
		self.ticket.follow(self.chart.symbol)
		front = self.ticket.opened
		self.ticket.opened = False
		if imgui.begin_tab_bar("panel_tabs"):
			if imgui.begin_tab_item("Bracket###bracket-tab")[0]:
				self.panel_tab = "bracket"
				self.panel.draw()
				imgui.end_tab_item()
			flags = imgui.TabItemFlags_.set_selected if front else 0
			if imgui.begin_tab_item("Order###order-tab", None, flags)[0]:
				self.panel_tab = "order"
				self.panel._advance_split()              # (a Split Bracket under way goes on)
				if self.chart.close_request is not None:     # (the Bracket tab hands these on while it is shown)
					cmds, text, ask = self.chart.close_request
					self.chart.close_request = None
					self.panel._confirm(cmds, text, ask=ask)
				self.ticket.draw(self.chart.symbol)
				imgui.end_tab_item()
			imgui.end_tab_bar()
		self.panel._confirm_popup()

	def _send_ticket(self, cmds: list, text: str, ask: bool) -> None:
		"""The ticket's / the "+" menu's orders: through the panel's confirmation (asked first as ``ask`` says, and
		on a live account as its setting says)."""
		live = self.session.environment == "live"
		self.panel._confirm(cmds, text, ask=ask or (live and self.settings.confirm_live))

	def _trade_request(self) -> None:
		"""The chart's "+" menu: an order sent (confirmed as set), or the ticket opened in the Order tab."""
		request = self.chart.trade_request
		self.chart.trade_request = None
		if request is None:
			return
		if request[0] == "ticket":
			self.ticket.open(request[1])
			return
		_kind, cmds, text, marketable = request
		ticket_mod.remember(cmds)
		self._send_ticket(cmds, text, bool(self.settings.confirm_menu) or bool(marketable))

	def _splitter(self, width: float, bottom_h: float, most: float) -> None:
		"""The bar between the chart (with the panel) and the tabs: dragged, it moves their border; the height is
		kept in the settings (saved when let go). Double-click: the default height."""
		imgui.invisible_button("##splitter", imgui.ImVec2(width, SPLITTER))
		hovered, active = imgui.is_item_hovered(), imgui.is_item_active()
		if hovered or active:
			imgui.set_mouse_cursor(imgui.MouseCursor_.resize_ns)
		if active:
			delta = imgui.get_io().mouse_delta.y
			if delta:
				self.settings.bottom_height = max(60.0, min(bottom_h - delta, most))
		if imgui.is_item_deactivated():
			settings_mod.save(self.settings)
		if hovered and imgui.is_mouse_double_clicked(imgui.MouseButton_.left):
			self.settings.bottom_height = BOTTOM_HEIGHT
			settings_mod.save(self.settings)
		p0, p1 = imgui.get_item_rect_min(), imgui.get_item_rect_max()
		y = round((p0.y + p1.y) / 2) + 0.5
		color = imgui.Col_.separator_active if active else (imgui.Col_.separator_hovered if hovered else imgui.Col_.separator)
		imgui.get_window_draw_list().add_line(imgui.ImVec2(p0.x, y), imgui.ImVec2(p1.x, y), imgui.get_color_u32(color),
			2.0 if hovered or active else 1.0)

	@staticmethod
	def _monitor(pos: imgui.ImVec2, size: imgui.ImVec2):
		"""The monitor the window's middle is on (else the first one; None without any)."""
		center = imgui.ImVec2(pos.x + size.x / 2, pos.y + size.y / 2)
		monitors = list(imgui.get_platform_io().monitors)
		return next((m for m in monitors if m.main_pos.x <= center.x < m.main_pos.x + m.main_size.x
			and m.main_pos.y <= center.y < m.main_pos.y + m.main_size.y), monitors[0] if monitors else None)

	def _toggle_fullscreen(self, pos: imgui.ImVec2, size: imgui.ImVec2) -> None:
		"""Fullscreen (F11): the window covers its whole monitor, taskbar included, without the title bar;
		again: back to where it was (maximized or not)."""
		if self.fullscreen:
			self.fullscreen = False
			if self.fs_restore is not None:
				self.place = self.fs_restore
			return
		monitor = self._monitor(pos, size)
		if monitor is None:
			return
		self.fs_restore = (imgui.ImVec2(pos.x, pos.y), imgui.ImVec2(size.x, size.y))
		self.place = (imgui.ImVec2(monitor.main_pos.x, monitor.main_pos.y),
			imgui.ImVec2(monitor.main_size.x, monitor.main_size.y))
		self.fullscreen = True

	def _toggle_maximized(self, pos: imgui.ImVec2, size: imgui.ImVec2) -> None:
		"""Maximize: the window fills the work area of the monitor it is on (the taskbar stays visible);
		again: back to where it was."""
		if self.maximized and self.restore is not None:
			self.place, self.maximized = self.restore, False
			return
		monitor = self._monitor(pos, size)
		if monitor is None:
			return
		self.restore = (imgui.ImVec2(pos.x, pos.y), imgui.ImVec2(size.x, size.y))
		self.place = (imgui.ImVec2(monitor.work_pos.x, monitor.work_pos.y),
			imgui.ImVec2(monitor.work_size.x, monitor.work_size.y))
		self.maximized = True

	def _alerts_popup(self) -> None:
		"""Orders the broker or the gateway refused, with the reason; one dialog for all of them until closed."""
		if self.session.alerts and not imgui.is_popup_open("Order rejected"):
			imgui.open_popup("Order rejected")
		in_this_window()
		imgui.set_next_window_pos(self.center, imgui.Cond_.appearing, imgui.ImVec2(0.5, 0.5))
		imgui.set_next_window_size_constraints(imgui.ImVec2(320, 0), imgui.ImVec2(640, 600))
		if not begin_dialog("Order rejected", imgui.WindowFlags_.always_auto_resize):
			return
		imgui.push_text_wrap_pos(imgui.get_font_size() * 34)
		for text in list(self.session.alerts.values()):
			imgui.text_colored(RED, text)
		imgui.pop_text_wrap_pos()
		imgui.spacing()
		if (look.button("OK", imgui.ImVec2(90, 0)) or imgui.is_key_pressed(imgui.Key.enter)
				or imgui.is_key_pressed(imgui.Key.escape) or clicked_outside()):
			self.session.alerts.clear()
			imgui.close_current_popup()
		imgui.end_popup()

	RESTART_NOTE = "Brackfast Orders closes and starts again in a few seconds; orders and positions stay at the broker."

	def _why_no_install(self) -> str:
		"""updates.why_not_installable, once per newer version (it tries to write next to the program)."""
		u = self.updates
		if getattr(self, "_install_check", ("", ""))[0] != u.latest:
			self._install_check = (u.latest, u.why_not_installable())
		return self._install_check[1]

	def _update_notice(self) -> None:
		"""The chart's note for the update: available (Update and restart, or the download page), downloading,
		ready (Restart now), failed."""
		u, c = self.updates, self.chart
		c.notice_id = u.latest
		if u.state == updates.AVAILABLE:
			why = self._why_no_install()
			c.notice = f"Brackfast Orders {u.latest} is available" + ("" if why else ": Update and restart")
			c.notice_tip = f"Open the download page ({why})" if why else ("Downloads it (checked and signed); then a click "
				"restarts into it.")
		elif u.state == updates.DOWNLOADING:
			c.notice, c.notice_tip = f"Downloading Brackfast {u.latest} ... {u.progress * 100:.0f}%", ""
		elif u.state == updates.READY:
			c.notice, c.notice_tip = f"Brackfast Orders {u.latest} is ready: Restart now", self.RESTART_NOTE
		elif u.state == updates.INSTALL_FAILED:
			c.notice, c.notice_tip = "The update failed: open the download page", u.text
		else:
			c.notice = ""

	def _update_action(self) -> None:
		"""A click on the note (or About's button): download, restart, or the download page, as the state asks."""
		u = self.updates
		if u.state == updates.AVAILABLE and not self._why_no_install():
			u.start_download()
		elif u.state == updates.READY:
			if u.restart():
				hello_imgui.get_runner_params().app_shall_exit = True       # the helper swaps the folders once we ended
		elif u.state in (updates.AVAILABLE, updates.INSTALL_FAILED):
			import webbrowser
			webbrowser.open(updates.DOWNLOAD_PAGE)

	def _updates_section(self) -> None:
		"""Settings -> About: the update check's result, Check now, Update and restart / Restart now, the download
		page, and the check at start."""
		u, s = self.updates, self.settings
		imgui.begin_disabled(u.state in (updates.CHECKING, updates.DOWNLOADING, updates.READY))
		if look.button("Check for updates", imgui.ImVec2(imgui.get_font_size() * 9, 0)):
			u.start()
		imgui.end_disabled()
		imgui.same_line()
		if u.state == updates.AVAILABLE and not self._why_no_install():
			if look.button("Update and restart"):
				u.start_download()
			if imgui.is_item_hovered():
				imgui.set_tooltip("Downloads it, checks its signature, then asks to restart.\n" + self.RESTART_NOTE)
			imgui.same_line()
		elif u.state == updates.READY:
			if look.button("Restart now"):
				self._update_action()
			if imgui.is_item_hovered():
				imgui.set_tooltip(self.RESTART_NOTE)
			imgui.same_line()
		elif u.state == updates.DOWNLOADING:
			imgui.progress_bar(u.progress, imgui.ImVec2(imgui.get_font_size() * 8, 0))
			imgui.same_line()
		if u.state in (updates.AVAILABLE, updates.INSTALL_FAILED):
			if look.button("Download page"):
				import webbrowser
				webbrowser.open(updates.DOWNLOAD_PAGE)
			imgui.same_line()
		imgui.align_text_to_frame_padding()
		color = {updates.AVAILABLE: LED_GREEN, updates.READY: LED_GREEN, updates.FAILED: WARN,
			updates.INSTALL_FAILED: WARN}.get(u.state, GREY)
		imgui.text_colored(color, u.text or "Not checked yet in this run.")
		if u.state == updates.AVAILABLE and self._why_no_install():
			imgui.text_colored(GREY, self._why_no_install())
		_, s.check_updates = imgui.checkbox("Check for updates at start", s.check_updates)
		if imgui.is_item_hovered():
			imgui.set_tooltip("Asks the website which version is the newest (nothing about you or your account is\n"
				"sent). A newer one: a note in the chart.")

	def _about_tab(self) -> None:
		"""Settings -> About: version, copyright, updates, and where the third-party licenses are (Open the licenses:
		THIRD-PARTY-LICENSES.txt in the system's viewer)."""
		style = imgui.get_style()
		# the pane's width (the other tabs set it): the About tab never widens the dialog
		width = max(imgui.get_font_size() * 20, self.settings_pane.x - 2 * style.window_padding.x)
		imgui.text(about.title())
		imgui.text_colored(GREY, about.COPYRIGHT)
		imgui.push_text_wrap_pos(imgui.get_cursor_pos_x() + width)
		imgui.text_colored(GREY, about.DISCLAIMER)
		imgui.pop_text_wrap_pos()
		imgui.spacing()
		self._updates_section()
		imgui.spacing()
		imgui.separator()
		imgui.spacing()
		# the third-party licenses: they ship as THIRD-PARTY-LICENSES.txt next to the program (what their licenses ask);
		# the tab only points there
		imgui.push_text_wrap_pos(imgui.get_cursor_pos_x() + width)
		imgui.text_colored(GREY, "Brackfast Orders uses third-party software (Python, Dear ImGui, ImPlot, numpy and others). "
			f"Their licenses: {about.LICENSES_FILE} next to the program.")
		imgui.pop_text_wrap_pos()
		if look.button("Open the licenses"):
			try:
				about.open_licenses()
			except OSError as exc:
				logging.getLogger("brackfast_orders").warning("cannot open the licenses: %s", exc)

	def _settings_popup(self) -> None:
		"""Tabs: chart look, the style of every line, orders, hotkeys; applied at once, saved when the dialog
		closes."""
		if self.settings_requested:
			self.settings_requested = False
			self.settings_inside = True
			imgui.open_popup("Settings")
		imgui.set_next_window_pos(self.center, imgui.Cond_.appearing, imgui.ImVec2(0.5, 0.5))
		host = imgui.get_window_viewport()
		if self.settings_inside:                     # in Brackfast's OS window while it fits there
			in_this_window()
		else:                                        # moved past its edge: an OS window of its own
			own = imgui.WindowClass()
			own.viewport_flags_override_set = imgui.ViewportFlags_.no_task_bar_icon
			imgui.set_next_window_class(own)
		bg = imgui.ImVec4(imgui.get_style_color_vec4(imgui.Col_.popup_bg))
		bg.w = 1.0                                   # the theme's popups are see-through
		imgui.push_style_color(imgui.Col_.popup_bg, bg)
		opened = begin_dialog("Settings", imgui.WindowFlags_.always_auto_resize)
		imgui.pop_style_color()
		if not opened:
			return
		pos, size = imgui.get_window_pos(), imgui.get_window_size()
		self.settings_inside = (pos.x >= host.pos.x and pos.y >= host.pos.y and pos.x + size.x <= host.pos.x + host.size.x
			and pos.y + size.y <= host.pos.y + host.size.y)
		s = self.settings
		capturing = False
		tab = ""
		# one frame around the tabs and the open tab's settings, as the Positions / Orders / Log area (the tabs sat
		# above a framed pane before, as if in the air)
		imgui.begin_child("settings_frame", imgui.ImVec2(0, 0), imgui.ChildFlags_.borders | imgui.ChildFlags_.auto_resize_x
			| imgui.ChildFlags_.auto_resize_y | imgui.ChildFlags_.always_use_window_padding)
		if imgui.begin_tab_bar("settings_tabs"):
			if imgui.begin_tab_item("Connection")[0]:
				tab = "Connection"
				self._pane_begin()
				self._connection_tab()
				self._pane_end()
				imgui.end_tab_item()
			if imgui.begin_tab_item("Chart")[0]:
				tab = "Chart"
				self._pane_begin()
				self._color_field("Up candles", s, "up_color")
				self._color_field("Down candles", s, "down_color")
				self._color_field("Background", s, "background")
				self._color_field("Axis background", s, "axis_background")
				_, s.show_watermark = imgui.checkbox("Show symbol and timeframe as watermark", s.show_watermark)
				_, s.show_ohlcv = imgui.checkbox("Show OHLCV of the hovered candle", s.show_ohlcv)
				sessions = ["extended", "regular"]
				imgui.set_next_item_width(imgui.get_font_size() * 8)
				changed, i = imgui.combo("Trading hours", sessions.index(s.session) if s.session in sessions else 0,
					["Extended (4:00 - 20:00)", "Regular (9:30 - 16:00)"])
				if changed:
					s.session = sessions[i]                  # the chart reloads in the new hours
				_, s.show_session_badge = imgui.checkbox("Show trading hours on the chart (EXT / REG, click to switch)",
					s.show_session_badge)
				_, s.show_sessions = imgui.checkbox("Highlight pre- and post-market", s.show_sessions)
				imgui.begin_disabled(not s.show_sessions)
				self._color_field("Pre-market", s, "premarket_color")
				self._color_field("Post-market", s, "postmarket_color")
				imgui.end_disabled()
				imgui.spacing()
				_, s.show_volume = imgui.checkbox("Show volume pane", s.show_volume)
				imgui.begin_disabled(not s.show_volume)
				self._color_field("Volume, up candles", s, "volume_up")
				self._color_field("Volume, down candles", s, "volume_down")
				imgui.end_disabled()
				self._pane_end()
				imgui.end_tab_item()
			if imgui.begin_tab_item("Lines")[0]:
				tab = "Lines"
				self._pane_begin()
				self._lines_table()
				self._pane_end()
				imgui.end_tab_item()
			if imgui.begin_tab_item("Orders")[0]:
				tab = "Orders"
				self._pane_begin()
				_, s.confirm_cancel = imgui.checkbox("Confirm before cancelling an order (x on its label)", s.confirm_cancel)
				_, s.confirm_close = imgui.checkbox("Confirm before closing the position (x on its label)", s.confirm_close)
				_, s.warn_marketable = imgui.checkbox("Warn when a dragged order would fill or trigger at once",
					s.warn_marketable)
				if imgui.is_item_hovered():
					imgui.set_tooltip("An order line dropped through the current price (a sell limit below the bid, a\n"
						"buy limit above the ask, a stop already passed): asks before the order is moved.")
				_, s.confirm_orders = imgui.checkbox("Confirm orders from the order ticket", s.confirm_orders)
				if imgui.is_item_hovered():
					imgui.set_tooltip("Before an order from the ticket is sent. A limit that would fill at once is\n"
						"always asked.")
				_, s.confirm_menu = imgui.checkbox("Confirm orders from the \"+\" menu", s.confirm_menu)
				if imgui.is_item_hovered():
					imgui.set_tooltip("Before an order picked in the menu of the \"+\" at the price axis is sent. A\n"
						"limit that would fill at once is always asked.")
				imgui.set_next_item_width(imgui.get_font_size() * 6)
				changed, qty = imgui.input_int("Order ticket's quantity (shares)", s.default_qty, 0, 0)
				if changed:
					s.default_qty = max(1, qty)
				if imgui.is_item_hovered():
					imgui.set_tooltip("What a new ticket and the \"+\" menu start with; then the last quantity sent for\n"
						"the symbol (until Brackfast Orders is closed).")
				_, s.link_orders = imgui.checkbox("Connect the lines of orders that belong together", s.link_orders)
				if imgui.is_item_hovered():
					imgui.set_tooltip("A bracket's entry, take profit and stop loss, and an OCO's take profit and\n"
						"stop loss: joined by a vertical line near the price axis, a dot on each order line.")
				_, s.show_partial_levels = imgui.checkbox("Show Partial Level Tags", s.show_partial_levels)
				if imgui.is_item_hovered():
					imgui.set_tooltip("The \"Cx Partial\" tag (percentage and x) on each bracket's Cancel Partial line.\n"
						"Off, only the tags are hidden: the lines, their links to the take profits and\n"
						"dragging them stay.")
				imgui.set_next_item_width(imgui.get_font_size() * 6)
				changed, value = imgui.input_float("Risk per Trade $ (at most)", s.max_risk, 0.0, 0.0, "%.0f")
				if changed:
					s.max_risk = max(1.0, value)
					s.risk = min(s.risk, s.max_risk)
				if imgui.is_item_hovered():
					imgui.set_tooltip("The panel's Risk per Trade $ never goes above this (a typo can't risk 10 times\n"
						"as much).")
				imgui.set_next_item_width(imgui.get_font_size() * 6)
				changed, value = imgui.input_float("Daily loss limit $ (0: off)", s.daily_loss_limit, 0.0, 0.0, "%.0f")
				if changed:
					s.daily_loss_limit = max(0.0, value)
				if imgui.is_item_hovered():
					imgui.set_tooltip("When the account has lost this much today (its equity against the previous\n"
						"close, open positions included), no new positions can be opened until the next\n"
						"New York day. Cancel, change, Close and Add Bracket still work.")
				_, s.show_day_pl = imgui.checkbox("Show today's profit / loss in the top bar", s.show_day_pl)
				if imgui.is_item_hovered():
					imgui.set_tooltip("The account's equity against the previous close. With the daily loss limit\n"
						"reached it is shown anyway.")
				_, s.show_position_pl = imgui.checkbox("Show a position's open profit / loss", s.show_position_pl)
				if imgui.is_item_hovered():
					imgui.set_tooltip("In the panel, the Positions tab and on the chart's position line.")
				imgui.set_next_item_width(imgui.get_font_size() * 6)
				_, s.max_entries = imgui.slider_int("Entry levels (at most)", s.max_entries, 1, 8)
				if imgui.is_item_hovered():
					imgui.set_tooltip(f"{settings_mod.binding_label(s.binding('entry'))} sets up to this many entry levels, "
						"one bracket each;\n"
						"with all of them set, the nearest one moves.")
				_, s.stop_entries = imgui.checkbox("Enable stop limit orders for entries beyond the price", s.stop_entries)
				if imgui.is_item_hovered():
					imgui.set_tooltip("On: entry levels beyond the current price (breakouts) go in as stop orders.\n"
						"Off: only entry levels better than the current price (pullbacks), as limit orders;\n"
						"one beyond it makes no orders (as a limit order it would fill at once).")
				self._pane_end()
				imgui.end_tab_item()
			if imgui.begin_tab_item("Hotkeys")[0]:
				tab = "Hotkeys"
				self._pane_begin()
				capturing = self._hotkeys_table()
				self._pane_end()
				imgui.end_tab_item()
			if imgui.begin_tab_item("About")[0]:
				tab = "About"
				self._pane_begin()
				self._about_tab()
				self._pane_end()
				imgui.end_tab_item()
			imgui.end_tab_bar()
		imgui.end_child()                        # settings_frame
		imgui.spacing()
		imgui.begin_disabled(tab not in SETTINGS_TABS)          # About: nothing to set back
		defaults_clicked = look.button("Defaults", imgui.ImVec2(90, 0))
		imgui.end_disabled()
		if defaults_clicked:                                      # the open tab's settings only
			defaults = settings_mod.Settings()
			for name in SETTINGS_TABS.get(tab, ()):
				setattr(s, name, getattr(defaults, name))
			s.risk = min(s.risk, s.max_risk)
			self.capturing = None
		if imgui.is_item_hovered():
			imgui.set_tooltip(f"Sets the settings in {tab} back to their defaults")
		imgui.same_line()
		if (look.button("Close", imgui.ImVec2(90, 0)) or (imgui.is_key_pressed(imgui.Key.escape) and not capturing)
				or clicked_outside()):
			self.capturing = None
			self._connect()
			settings_mod.save(s)
			imgui.close_current_popup()
		imgui.end_popup()

	def _connect(self) -> None:
		"""Settings -> Connection changed: connect there (the old connection is closed)."""
		s = self.settings
		if not s.gateway_host.strip():
			s.gateway_host = "127.0.0.1"
		starter = gateway_starter(s)
		if starter is not None:
			starter.ensure()
			self.starters.append(starter)
		self.starter = starter
		if connection(s) != self.connected_to:
			self.connected_to = connection(s)
			self.session.switch(make_connector(s))
			settings_mod.save(s)

	def stop_gateways(self) -> None:
		"""At the end: a gateway this app started ends once nobody uses it (the gateway's --owner); others stay."""
		for starter in self.starters:
			starter.stop()
		self.starters.clear()

	def _connection_tab(self) -> None:
		"""The Brackfast Gateway Brackfast connects to: its host and port, and whether it is started here."""
		s = self.settings
		imgui.text_wrapped("Brackfast Orders connects to the Brackfast Gateway on this computer (or another one in your "
			"network). On this computer it starts the gateway itself when none is running; log in there. The broker "
			"(Alpaca or Interactive Brokers) is chosen in the gateway's settings.")
		imgui.spacing()
		w = imgui.get_font_size() * 12
		imgui.set_next_item_width(w)
		_, s.gateway_host = imgui.input_text("Host", s.gateway_host)
		imgui.set_next_item_width(w)
		changed, port = imgui.input_int("Port", s.gateway_port, 0, 0)
		if changed:
			s.gateway_port = max(1, min(port, 65535))
		_, s.start_gateway = imgui.checkbox("Start the Brackfast Gateway when it is not running", s.start_gateway)
		if imgui.is_item_hovered():
			imgui.set_tooltip("Only on this computer (host 127.0.0.1). The gateway started so ends once no program\n"
				"uses it any more; a gateway you started yourself is never stopped.")
		imgui.spacing()
		pending = connection(s) != self.connected_to
		imgui.begin_disabled(not pending)
		if look.button("Connect", imgui.ImVec2(90, 0)):
			self._connect()
		imgui.end_disabled()
		imgui.same_line()
		with self.session.lock:
			up, text = self.session.connected, self.session.connection_text
		if pending:
			imgui.text_colored(GREY, "Connects when you click Connect or close Settings")
		else:
			imgui.text_colored(LED_GREEN if up else LED_RED, f"connected to {self.session.connector.endpoint}" if up else text)

	def _pane_begin(self) -> None:
		"""The open tab's settings in a pane (the frame around it and the tabs: settings_frame), as large as the largest tab: the dialog keeps its size when
		the tab changes, and the tallest tab (Lines) fits without a scroll bar."""
		style = imgui.get_style()
		row = imgui.get_frame_height() + 2 * style.cell_padding.y              # Lines: a table row of frames
		lines_h = (imgui.get_text_line_height() + 2 * style.cell_padding.y + len(settings_mod.LINES) * row
			+ 3 * imgui.get_frame_height_with_spacing() + style.item_spacing.y + 2 * style.window_padding.y)
		min_size = imgui.ImVec2(max(self.settings_pane.x, imgui.get_font_size() * 34), max(self.settings_pane.y, lines_h))
		imgui.set_next_window_size_constraints(min_size, imgui.ImVec2(1e6, 1e6))
		imgui.begin_child("pane", imgui.ImVec2(0, 0), imgui.ChildFlags_.auto_resize_x | imgui.ChildFlags_.auto_resize_y)

	def _pane_end(self) -> None:
		imgui.end_child()
		size = imgui.get_item_rect_size()                 # a tab larger than the estimate: the pane grows for all
		self.settings_pane = imgui.ImVec2(max(self.settings_pane.x, size.x), max(self.settings_pane.y, size.y))

	def _hotkeys_table(self) -> bool:
		"""One row per keyboard action: click its key, then press the new one (Escape keeps the old one;
		"none" takes it away). Returns whether a key was being waited for."""
		s = self.settings
		waiting = self.capturing is not None
		if waiting:
			if imgui.is_key_pressed(imgui.Key.escape):
				self.capturing = None
			else:
				for name in HOTKEY_KEYS:
					if imgui.is_key_pressed(getattr(imgui.Key, name), False):
						for action in settings_mod.HOTKEY_ACTIONS:     # one key, one action
							if s.hotkey(action) == name:
								s.hotkeys[action] = ""
						s.hotkeys[self.capturing] = name
						self.capturing = None
						break
		flags = imgui.TableFlags_.sizing_fixed_fit | imgui.TableFlags_.borders_inner_h
		if imgui.begin_table("hotkeys", 3, flags):
			for action, (label, _default) in settings_mod.HOTKEY_ACTIONS.items():
				imgui.push_id(action)
				imgui.table_next_row()
				imgui.table_next_column()
				imgui.align_text_to_frame_padding()
				imgui.text(label)
				imgui.table_next_column()
				text = "press a key ..." if self.capturing == action else key_label(s.hotkey(action))
				if look.button(f"{text}###key", imgui.ImVec2(imgui.get_font_size() * 7, 0)):
					self.capturing = action
				imgui.table_next_column()
				if look.button("none###clear"):
					s.hotkeys[action], self.capturing = "", None
				imgui.pop_id()
			imgui.end_table()
		imgui.text_colored(GREY, "F1 - F12, Insert, Delete, Home, End, Page Up / Down, Pause. Mouse actions: [Hotkeys]")
		imgui.spacing()
		imgui.separator()
		imgui.text("On the chart")
		self._level_bindings_table()
		return waiting

	def _level_bindings_table(self) -> None:
		"""The level actions: a key held (or none) and a click (or none); a key alone acts where the mouse is.
		Bindings that can not work or clash (with another one, or a keyboard hotkey) are shown in red."""
		s = self.settings
		keys = ["", *settings_mod.MODIFIER_KEYS, "escape", *HOTKEY_KEYS]       # Escape: e.g. clear the levels
		key_names = ["no key", *(k.upper() for k in settings_mod.MODIFIER_KEYS), "Esc", *(key_label(k) for k in HOTKEY_KEYS)]
		buttons = ["", *settings_mod.BUTTONS]
		button_names = ["no click", "Left click", "Right click"]
		hotkeys = {s.hotkey(a) for a in settings_mod.HOTKEY_ACTIONS if s.hotkey(a)}
		bindings = {a: s.binding(a) for a in settings_mod.LEVEL_ACTIONS}
		flags = imgui.TableFlags_.sizing_fixed_fit | imgui.TableFlags_.borders_inner_h
		if not imgui.begin_table("levels", 4, flags):
			return
		for action, (label, _default) in settings_mod.LEVEL_ACTIONS.items():
			b = bindings[action]
			imgui.push_id(action)
			imgui.table_next_row()
			imgui.table_next_column()
			imgui.align_text_to_frame_padding()
			imgui.text(label)
			imgui.table_next_column()
			imgui.set_next_item_width(imgui.get_font_size() * 7)
			changed, i = imgui.combo("##key", keys.index(b.key) if b.key in keys else 0, key_names)
			if changed:
				b.key = keys[i]
			imgui.table_next_column()
			imgui.set_next_item_width(imgui.get_font_size() * 7)
			changed, i = imgui.combo("##button", buttons.index(b.button) if b.button in buttons else 0, button_names)
			if changed:
				b.button = buttons[i]
			imgui.table_next_column()
			imgui.align_text_to_frame_padding()
			problem = settings_mod.binding_problem(b)
			if not problem and any(o != action and (ob.key, ob.button) == (b.key, b.button) for o, ob in bindings.items()):
				problem = "the same as another action"
			if not problem and not b.button and b.key in hotkeys:
				problem = "a keyboard hotkey's key"
			if problem:
				imgui.text_colored(RED, problem)
			imgui.pop_id()
		imgui.end_table()
		imgui.text_colored(GREY, "A key held plus a click, or a key alone (where the mouse is). Letters and digits\n"
			"type a symbol or timeframe over the chart.")

	def _hotkeys(self, wp: imgui.ImVec2, ws: imgui.ImVec2) -> None:
		"""The keyboard actions (Settings: Hotkeys); not while a text field or a dialog has the keyboard."""
		if imgui.get_io().want_text_input or \
				imgui.is_popup_open("", imgui.PopupFlags_.any_popup_id | imgui.PopupFlags_.any_popup_level):
			return
		for action in settings_mod.HOTKEY_ACTIONS:
			key = getattr(imgui.Key, self.settings.hotkey(action), None)
			if key is None or not imgui.is_key_pressed(key, False):
				continue
			if action == "reload":
				self.chart.reload()
			elif action == "fullscreen":
				self._toggle_fullscreen(wp, ws)

	def _lines_table(self) -> None:
		"""One row per chart line: shown, color, style, width."""
		flags = imgui.TableFlags_.sizing_fixed_fit | imgui.TableFlags_.borders_inner_h
		if not imgui.begin_table("lines", 5, flags):
			return
		for name in ("Show", "Line", "Color", "Style", "Width"):
			imgui.table_setup_column(name)
		imgui.table_headers_row()
		styles = list(settings_mod.LINE_STYLES)
		for key, (label, _default) in settings_mod.LINES.items():
			line = self.settings.line(key)
			imgui.push_id(key)
			imgui.table_next_row()
			imgui.table_next_column()
			_, line.show = imgui.checkbox("##show", line.show)
			imgui.table_next_column()
			imgui.align_text_to_frame_padding()
			imgui.text(label)
			imgui.begin_disabled(not line.show)
			imgui.table_next_column()
			self._color_field("##color", line, "color", no_label=True)
			imgui.table_next_column()
			if key in settings_mod.ORDER_LINES or key in settings_mod.PLAN_LINES:    # set below the table
				imgui.align_text_to_frame_padding()
				imgui.text_colored(GREY, "by status" if key in settings_mod.ORDER_LINES else "as planned")
			else:
				imgui.set_next_item_width(imgui.get_font_size() * 6)
				changed, i = imgui.combo("##style", styles.index(line.style) if line.style in styles else 0, styles)
				if changed:
					line.style = styles[i]
			imgui.table_next_column()
			imgui.set_next_item_width(imgui.get_font_size() * 7)
			_, line.width = imgui.slider_float("##width", line.width, 0.5, 4.0, "%.1f px")
			imgui.end_disabled()
			imgui.pop_id()
		imgui.end_table()
		s = self.settings
		for label, name in (("Planned lines (target, entry, stop, stop limit)", "plan_style"),
				("Active orders (open, partly filled)", "order_active_style"),
				("Inactive orders (held, pending)", "order_inactive_style")):
			imgui.set_next_item_width(imgui.get_font_size() * 6)
			value = getattr(s, name)
			changed, i = imgui.combo(f"{label}##{name}", styles.index(value) if value in styles else 0, styles)
			if changed:
				setattr(s, name, styles[i])

	@staticmethod
	def _color_field(label: str, owner: object, name: str, *, no_label: bool = False) -> None:
		"""A color attribute of ``owner`` ("#RRGGBB", "#RRGGBBAA" when transparent) with imgui's color
		picker: alpha slider, the preview half checkered when transparent."""
		value = getattr(owner, name)
		try:
			c = rgba(value)
		except (ValueError, IndexError):
			c = rgba("#B2B5BE")
		flags = imgui.ColorEditFlags_.display_hex | imgui.ColorEditFlags_.alpha_bar | imgui.ColorEditFlags_.alpha_preview_half
		if no_label:
			flags |= imgui.ColorEditFlags_.no_inputs | imgui.ColorEditFlags_.no_label
		changed, rgba_values = imgui.color_edit4(label if not no_label else f"##{name}", [c.x, c.y, c.z, c.w], flags)
		if changed:
			setattr(owner, name, to_hex(rgba_values))

	def _quick_switch(self) -> None:
		"""Typing while no text field is active opens a box with that character: starting with a digit a
		timeframe (5, 15, 60, 1h, 1d), with a letter a symbol. Enter switches the chart, Escape cancels."""
		io = imgui.get_io()
		popup_open = imgui.is_popup_open("", imgui.PopupFlags_.any_popup_id | imgui.PopupFlags_.any_popup_level)
		if not popup_open and not io.want_text_input and not (io.key_ctrl or io.key_alt or io.key_super) \
				and imgui.is_window_focused(imgui.FocusedFlags_.root_and_child_windows):
			typed = _typed_character()
			if typed:
				self.quick_text, self.quick_open, self.quick_cursor_frames = typed, True, 2
				imgui.open_popup("##quick")
		imgui.set_next_window_pos(self.center, imgui.Cond_.appearing, imgui.ImVec2(0.5, 0.5))
		# in Brackfast Orders' OS window, not one of its own (io.config_viewports_no_auto_merge): the first time after
		# the start it got one that did not show; the keys went into the unseen box (2026-11-27, as Brackfast Charts)
		in_this_window()
		if not imgui.begin_popup("##quick"):
			return
		if self.quick_open:                           # the field takes the keyboard, the cursor after the character
			imgui.set_keyboard_focus_here()
		flags = imgui.InputTextFlags_.enter_returns_true | imgui.InputTextFlags_.callback_always
		timeframe = self.quick_text[:1].isdigit()
		if not timeframe:
			flags |= imgui.InputTextFlags_.chars_uppercase
		imgui.set_next_item_width(imgui.get_font_size() * LIST_WIDTH)
		entered, self.quick_text = imgui.input_text("##quick_text", self.quick_text, flags, self._quick_cursor)
		if self.quick_open:
			self.quick_open = False
		text = self.quick_text.strip()
		if timeframe:
			tf = parse_timeframe(text)
			imgui.text_colored(GREY if tf else WARN, f"Timeframe {tf}" if tf else
				"a timeframe: minutes (7, 45m), hours (2h) or 1d")
		else:
			tf = None
			imgui.text_colored(GREY, "Symbol")
			picked = self._symbol_list(text)          # the market's symbols matching it: a click or Enter on one
			if picked or (entered and self.symbol_list.highlighted):
				text, entered = picked or self.symbol_list.highlighted, True
		if entered:
			if timeframe and tf:
				self._show(self.chart.symbol or self.settings.symbol, tf)
			elif not timeframe and text:
				self._show(text.upper(), self.settings.timeframe)
			if not timeframe or tf:
				imgui.close_current_popup()
		if imgui.is_key_pressed(imgui.Key.escape) or not text:
			imgui.close_current_popup()
		imgui.end_popup()

	def _symbol_list(self, query: str) -> str:
		"""Under a symbol box: the market's symbols matching ``query`` (symbols.SymbolList, the gateway's assets);
		returns the one clicked ("": none)."""
		self.session.want_assets()
		return self.symbol_list.draw(query, self.session.search_assets(query), self.session.list_waiting(query))

	def _bar_symbol_list(self, pos: imgui.ImVec2, active: bool, edited: bool) -> str:
		"""The top bar's symbol field: once something is typed into it, the list in a window under it, kept while
		the field has the keyboard or the mouse is on the list (a click on a row deactivates the field first)."""
		if edited:
			self.bar_typed = True
		if not active and not (self.bar_list_shown and self.bar_list_hovered):
			self.bar_typed = False
		self.bar_list_shown = False
		query = self.symbol_input.strip()
		if not self.bar_typed or not query:
			return ""
		self.session.want_assets()
		found = self.session.search_assets(query)
		if not found and not self.session.list_waiting(query):
			return ""
		imgui.set_next_window_pos(pos)
		in_this_window()
		flags = (imgui.WindowFlags_.no_title_bar | imgui.WindowFlags_.no_move | imgui.WindowFlags_.no_resize
			| imgui.WindowFlags_.always_auto_resize | imgui.WindowFlags_.no_saved_settings
			| imgui.WindowFlags_.no_focus_on_appearing | imgui.WindowFlags_.no_nav | imgui.WindowFlags_.no_docking)
		picked = ""
		if imgui.begin("##symbol_list", None, flags):
			imgui.internal.bring_window_to_display_front(imgui.internal.get_current_window())   # over the chart
			picked = self.bar_list.draw(query, found, self.session.list_waiting(query))
			# (the click's first frame the field is still active: without the flag imgui says not hovered, the list
			# closed before the release and the click was lost)
			self.bar_list_hovered = imgui.is_window_hovered(imgui.HoveredFlags_.allow_when_blocked_by_active_item)
			self.bar_list_shown = True
		imgui.end()
		if picked:
			self.bar_typed = False
		return picked

	def _quick_cursor(self, data: imgui.InputTextCallbackData) -> int:
		"""Focused from code, the field selects its text: the next key would replace the first character.
		The cursor goes after it instead (the first frames)."""
		if self.quick_cursor_frames > 0:
			self.quick_cursor_frames -= 1
			data.clear_selection()
			data.cursor_pos = data.buf_text_len
		return 0

	def _top_bar(self) -> None:
		# connection and account: the two LEDs at the end of this line (names and details in their tooltips)
		imgui.set_next_item_width(110)
		entered, self.symbol_input = imgui.input_text("##symbol", self.symbol_input.upper(),
			imgui.InputTextFlags_.enter_returns_true | imgui.InputTextFlags_.chars_uppercase
			| imgui.InputTextFlags_.auto_select_all)
		active, edited = imgui.is_item_active(), imgui.is_item_edited()
		below = imgui.ImVec2(imgui.get_item_rect_min().x, imgui.get_item_rect_max().y + 2)
		listed = self.bar_list_shown                  # (Enter deactivates the field: the list is not drawn that frame)
		picked = self._bar_symbol_list(below, active, edited)
		if entered and listed and self.bar_list.highlighted:
			picked = self.bar_list.highlighted
		if picked:
			self.symbol_input, entered = picked, True
		if entered and self.symbol_input.strip():
			self.bar_typed = False
			self._show(self.symbol_input.strip(), self.settings.timeframe)
		imgui.same_line(0, 0)
		if imgui.begin_combo("##recent", "", imgui.ComboFlags_.no_preview | imgui.ComboFlags_.popup_align_left):
			for symbol in list(self.recent):          # the symbols shown in this run, newest first
				if imgui.selectable(symbol, symbol == self.chart.symbol)[0]:
					self._show(symbol, self.settings.timeframe)
			imgui.end_combo()
		if imgui.is_item_hovered() and not imgui.is_popup_open("##recent"):
			imgui.set_tooltip("Symbols of this session")
		imgui.same_line()
		imgui.set_next_item_width(imgui.get_font_size() * 5)
		current = self.settings.timeframe
		if imgui.begin_combo("##timeframe", current):
			# the standard ones and those typed in this run, shortest first
			for tf in sorted({*CHART_TIMEFRAMES, *self.timeframes, current}, key=timeframe_seconds):
				if imgui.selectable(tf, tf == current)[0]:
					self._show(self.chart.symbol or self.settings.symbol, tf)
			imgui.end_combo()
		self._account_bar()

	def _account_bar(self) -> None:
		"""At the right end of the line: the account (PAPER blue / LIVE orange / OFFLINE), then a small LED: the
		gateway (the connection to it); their details in the tooltips."""
		s = self.session
		if not s.connected:
			gw, gw_tip = LED_RED, f"Gateway: {s.connection_text}"
		elif s.ready and s.status.trading_connected:
			gw, gw_tip = LED_GREEN, f"Gateway: connected to {s.connector.endpoint}"
		else:
			state = s.status.state if s.status is not None else "starting"
			gw, gw_tip = LED_AMBER, f"Gateway: connected to {s.connector.endpoint}, gateway {state}"
			if s.status is not None and not s.status.trading_connected:
				gw_tip += " (its order updates are down)"
		env = s.environment
		account = s.welcome.account if s.welcome is not None and env else ""
		if env:
			color, tip = LED_LIVE if env == "live" else LED_PAPER, f"{env.title()} account {account}".rstrip()
		else:
			color, tip = LED_OFF, "Account: offline (no gateway)"
		size = imgui.get_frame_height()
		# today's P/L (red with the daily loss limit reached), the account as its name in its color (PAPER blue,
		# LIVE orange, OFFLINE grey), then the gateway's LED
		label = env.upper() if env else "OFFLINE"
		label_w = imgui.calc_text_size(label).x
		gap = imgui.get_style().item_spacing.x
		pl, limited = s.day_pl, s.loss_blocked()
		# optional (Settings, Orders), but always with the daily loss limit reached: it says why orders are refused
		day = f"Day {pl:+,.2f}" if pl is not None and (self.settings.show_day_pl or limited) else ""
		day_w = imgui.calc_text_size(day).x + 2 * gap if day else 0
		imgui.same_line()
		x = imgui.get_cursor_pos_x() + imgui.get_content_region_avail().x - day_w - label_w - gap - size
		imgui.set_cursor_pos_x(max(imgui.get_cursor_pos_x(), x))
		imgui.align_text_to_frame_padding()
		if day:
			imgui.text_colored(LED_RED if limited or pl < 0 else LED_GREEN, day)
			if imgui.is_item_hovered():
				limit = self.settings.daily_loss_limit
				imgui.set_tooltip("Profit / loss today: the account's equity against the previous close\n"
					+ (limited if limited else f"Daily loss limit: {limit:,.0f}" if limit > 0
					else "No daily loss limit (Settings, Orders)"))
			imgui.same_line(0, 2 * gap)
		imgui.text_colored(color if env else GREY, label)
		if imgui.is_item_hovered():
			imgui.set_tooltip(tip)
		imgui.same_line()
		self._led("gateway", gw, size, gw_tip)

	@staticmethod
	def _led(id: str, color: imgui.ImVec4, size: float, tooltip: str) -> None:
		"""A small round LED in ``color``, centred in a ``size`` square: a dark bezel, the lit body with a soft glow
		(none when off) and a highlight at its top left; ``tooltip`` while hovered."""
		pos = imgui.get_cursor_screen_pos()
		imgui.dummy(imgui.ImVec2(size, size))
		c = imgui.ImVec2(pos.x + size / 2, pos.y + size / 2)
		r = size * 0.24
		dl = imgui.get_window_draw_list()
		lit = color is not LED_OFF
		if lit:
			for k, alpha in ((2.1, 0.10), (1.6, 0.18)):          # the glow, fading outwards
				dl.add_circle_filled(c, r * k, imgui.get_color_u32(imgui.ImVec4(color.x, color.y, color.z, alpha)), 24)
		dl.add_circle_filled(c, r + 1.5, imgui.get_color_u32(imgui.ImVec4(0.05, 0.06, 0.08, 1.0)), 24)    # the bezel
		dl.add_circle_filled(c, r, imgui.get_color_u32(color), 24)
		dl.add_circle_filled(imgui.ImVec2(c.x - r * 0.35, c.y - r * 0.35), r * 0.38,
			imgui.get_color_u32(imgui.ImVec4(1, 1, 1, 0.45 if lit else 0.12)), 16)                           # the highlight
		if tooltip and imgui.is_item_hovered():
			imgui.set_tooltip(tooltip)

	def _show(self, symbol: str, timeframe: str) -> None:
		self.timeframes.add(timeframe)
		self.recent = [symbol] + [x for x in self.recent if x != symbol][:RECENT_SYMBOLS - 1]
		self.settings.symbol, self.settings.timeframe = symbol, timeframe
		self.symbol_input = symbol
		settings_mod.save(self.settings)
		self.chart.show(symbol, timeframe)

	def _bottom(self) -> None:
		if imgui.begin_tab_bar("bottom_tabs"):
			if imgui.begin_tab_item(f"Positions ({len(self.session.positions)})###positions")[0]:
				self._positions()
				imgui.end_tab_item()
			if imgui.begin_tab_item(f"Orders ({len(self.session.working_orders())})###orders")[0]:
				self._orders()
				imgui.end_tab_item()
			if imgui.begin_tab_item("Log")[0]:
				self._log()
				imgui.end_tab_item()
			imgui.end_tab_bar()

	def _positions(self) -> None:
		flags = imgui.TableFlags_.borders_inner_h | imgui.TableFlags_.scroll_y
		pl = self.settings.show_position_pl          # Settings, Orders: without it no Unrealized column
		if not imgui.begin_table("positions", 7 if pl else 6, flags):
			return
		imgui.table_setup_column("", imgui.TableColumnFlags_.width_fixed, imgui.get_text_line_height())    # the x
		for name in ("Symbol", "Qty", "Avg price", "Price", "Value", "Unrealized")[:6 if pl else 5]:
			imgui.table_setup_column(name)
		imgui.table_headers_row()
		for p in sorted(self.session.positions.values(), key=lambda p: p.symbol):
			imgui.table_next_row()
			imgui.table_next_column()
			if self.session.ready and _x_button(p.symbol):    # as the x on the position's line
				self.chart.close_request = ([ClosePosition(symbol=p.symbol)],
					f"Close the {p.symbol} position ({p.qty:g}) at market?", self.settings.confirm_close)
			imgui.table_next_column()
			if imgui.selectable(p.symbol, p.symbol == self.chart.symbol)[0]:
				self._show(p.symbol, self.settings.timeframe)
			imgui.table_next_column(); imgui.text_colored(GREEN if p.qty > 0 else RED, f"{p.qty:g}")
			imgui.table_next_column(); imgui.text(fmt_price(p.avg_price))
			imgui.table_next_column(); imgui.text(fmt_price(p.current_price))
			imgui.table_next_column(); imgui.text(f"{p.market_value:,.2f}")
			if pl:
				imgui.table_next_column(); imgui.text_colored(GREEN if p.unrealized_pl >= 0 else RED, f"{p.unrealized_pl:+,.2f}")
		imgui.end_table()

	def _orders(self) -> None:
		_, self.working_only = imgui.checkbox("Working only", self.working_only)
		imgui.same_line()
		_, self.active_only = imgui.checkbox("Active Orders only", self.active_only)
		if imgui.is_item_hovered():
			imgui.set_tooltip("Only orders open or partly filled at the broker: no held legs, no pending orders.")
		orders = sorted(self.session.orders.values(), key=lambda o: (o.created_at is None, o.created_at), reverse=True)
		ids = {o.id: o for o in orders}
		shown = []
		for o in orders:                          # entries with their legs below them
			if o.parent_id and o.parent_id in ids:
				continue
			shown.append(o)
			shown.extend(sorted((l for l in orders if l.parent_id == o.id), key=lambda l: l.role))
		shown = [o for o in shown if not (self.working_only and o.status in FINAL)
			and not (self.active_only and o.status not in settings_mod.ACTIVE_STATUSES)]
		# each column as wide as its widest text at least (a long id whole): the room left is shared out by those
		# widths, and when the tab is narrower than their sum it scrolls sideways
		names = ("Time", "Symbol", "Role", "Side", "Type", "Qty", "Price", "TIF", "Ext", "Status", "Origin", "Id")
		cells = [names] + [(_ny(o.created_at), "   " + o.symbol if o.parent_id else o.symbol, o.role, o.side, o.type,
			_qty_text(o), _price_text(o), (o.tif or "").upper(), _ext_text(o), o.status, o.origin, self._broker_id(o))
			for o in shown]
		pad = imgui.get_style().cell_padding.x * 2 + 8
		widths = [max(imgui.calc_text_size(row[i]).x for row in cells) + pad for i in range(len(names))]
		x_width = imgui.get_text_line_height() + imgui.get_style().cell_padding.x * 2
		inner = max(imgui.get_content_region_avail().x, sum(widths) + x_width)
		flags = imgui.TableFlags_.borders_inner_h | imgui.TableFlags_.scroll_y | imgui.TableFlags_.scroll_x
		if not imgui.begin_table("orders", len(names) + 1, flags, imgui.ImVec2(0, 0), inner):
			return
		imgui.table_setup_column("", imgui.TableColumnFlags_.width_fixed, imgui.get_text_line_height())    # the x
		for name, width in zip(names, widths):
			imgui.table_setup_column(name, imgui.TableColumnFlags_.width_stretch, width)
		imgui.table_setup_scroll_freeze(0, 1)
		imgui.table_headers_row()
		for o in shown:
			final = o.status in FINAL
			imgui.table_next_row()
			imgui.table_next_column()
			parent = ids.get(o.parent_id)
			if not final and not (parent is not None and parent.status not in FINAL) and self.session.ready:
				if _x_button(o.id):                     # as the x on its line: the panel asks first per the setting
					price = o.limit_price if o.limit_price is not None else o.stop_price
					self.chart.close_request = ([CancelOrder(id=o.id)], f"Cancel {o.side} {o.qty - o.filled_qty:g} "
						f"{o.symbol} {o.type.replace('_', ' ')}" + (f" @ {fmt_price(price)}?" if price else "?"),
						self.settings.confirm_cancel)
			imgui.table_next_column(); imgui.text(_ny(o.created_at))
			imgui.table_next_column()
			if imgui.selectable(("   " if o.parent_id else "") + f"{o.symbol}##{o.id}", False)[0]:
				self._show(o.symbol, self.settings.timeframe)
			imgui.table_next_column(); imgui.text(o.role)
			imgui.table_next_column(); imgui.text_colored(BUY if o.side == "buy" else SELL, o.side)
			imgui.table_next_column(); imgui.text(o.type)
			imgui.table_next_column(); imgui.text(_qty_text(o))
			imgui.table_next_column(); imgui.text(_price_text(o))
			imgui.table_next_column(); imgui.text((o.tif or "").upper())         # (TIF and Ext asked for 2026-12-08)
			imgui.table_next_column(); imgui.text(_ext_text(o))
			if _ext_text(o) and imgui.is_item_hovered():
				imgui.set_tooltip("Extended hours: may also trade outside 9:30 - 16:00 New York")
			imgui.table_next_column()
			imgui.text_colored(GREY if final else WARN if o.status == "held" else GREEN, o.status)
			if o.reason and imgui.is_item_hovered():
				imgui.set_tooltip(o.reason)
			imgui.table_next_column(); imgui.text(o.origin)
			imgui.table_next_column(); imgui.text_colored(GREY, self._broker_id(o))
			if imgui.is_item_hovered() and o.id != self._broker_id(o):
				imgui.set_tooltip(f"{edition.name()}'s id: {o.id}")
		imgui.end_table()

	def _broker_id(self, o) -> str:
		"""The Orders tab's Id: the order's id at the broker, as its own pages show it (IB: the permanent id, before IB
		gave one client.order id; Alpaca: its order id); the simulated account has none: the protocol's id. "": the
		broker has not taken the order yet."""
		if o.broker_id:
			return o.broker_id
		welcome = self.session.welcome
		return o.id if welcome is not None and welcome.broker == "simulated" else ""

	def _log(self) -> None:
		imgui.begin_child("log")
		for line in self.session.log:
			imgui.text_colored(GREY, _ny(line.ts))
			imgui.same_line()
			color = LEVEL_COLORS.get(line.level)
			if color is None:
				imgui.text_unformatted(line.text)
			else:
				imgui.text_colored(color, line.text)
		if imgui.get_scroll_y() >= imgui.get_scroll_max_y() - 5:
			imgui.set_scroll_here_y(1.0)
		imgui.end_child()


def _ext_text(o) -> str:
	"""The Orders tab's Ext: "yes" for an order of the extended hours too (``Order.extended_hours``; an older gateway
	sends none), else ""."""
	return "yes" if getattr(o, "extended_hours", False) else ""


def _qty_text(o) -> str:
	"""The Orders tab's Qty: filled / ordered once something filled."""
	return f"{o.filled_qty:g}/{o.qty:g}" if o.filled_qty else f"{o.qty:g}"


def _price_text(o) -> str:
	"""The Orders tab's Price: limit / stop (a stop limit both)."""
	return " / ".join(fmt_price(p) for p in (o.limit_price, o.stop_price) if p is not None)


_TYPE_KEYS = [(getattr(imgui.Key, k), c) for k, c in
	[(chr(c), chr(c)) for c in range(ord("a"), ord("z") + 1)]
	+ [(f"_{d}", str(d)) for d in range(10)] + [(f"keypad{d}", str(d)) for d in range(10)]]


def _typed_character() -> str:
	"""The letter or digit pressed this frame (letters upper case), or ""."""
	for key, char in _TYPE_KEYS:
		if imgui.is_key_pressed(key, False):
			return char.upper()
	return ""


def parse_timeframe(text: str) -> str | None:
	"""A typed timeframe: N minutes ("7", "45m", "90min"; whole hours as hours: "60" = 1h, "240" = 4h),
	"2h", "1d". None: not one."""
	m = re.fullmatch(r"(\d+)\s*(m|min|h|d)?", text.strip().lower())
	if m is None:
		return None
	n, unit = int(m.group(1)), m.group(2) or "m"
	if unit in ("m", "min"):
		tf = f"{n // 60}h" if n >= 60 and n % 60 == 0 else f"{n}m"
	elif unit == "h":
		tf = "1D" if n == 24 else f"{n}h"
	elif n == 1:
		tf = "1D"                                # (one day: series.py has N days since 2026-12-10, Brackfast Charts' charts)
	else:
		return None
	try:
		timeframe_seconds(tf)
	except ValueError:
		return None
	return tf


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
	p = argparse.ArgumentParser(prog="brackfast-orders", description=f"{edition.name()} {__version__}")
	p.add_argument("--beta", action="store_true", help="run as the beta (its name and its updates; every build is paper only)")
	p.add_argument("--update", action="store_true", help="update without the window: check, download, verify, restart")
	p.add_argument("--no-restart", action="store_true", help="with --update: swap the folders, but start nothing")
	return p.parse_args(argv)


def update_now(restart: bool = True) -> int:
	"""``--update``: the window's "Update and restart" without the window (for scripts and the build's test): 0 when a
	newer version was staged and the helper started (it swaps the folders once this process has ended), 1 when
	there is none, 2 when it can not or did not work."""
	log = logging.getLogger("brackfast_orders")
	u = updates.UpdateCheck()
	u.run()
	log.info("update: %s", u.text)
	if u.state != updates.AVAILABLE:
		return 1 if u.state == updates.NEWEST else 2
	why = u.why_not_installable()
	if why:
		log.warning("update: %s", why)
		return 2
	u.state = updates.DOWNLOADING
	u.download()
	log.info("update: %s", u.text)
	return 0 if u.restart(restart) else 2


def connection(settings: settings_mod.Settings) -> tuple:
	"""What the connector is made of: a change in Settings -> Connection reconnects."""
	return ("brackfast-gateway", settings.gateway_host.strip(), settings.gateway_port)


def gateway_starter(settings: settings_mod.Settings) -> GatewayStarter | None:
	"""What starts the Brackfast Gateway when none runs: only on this computer, with the setting on
	(brackfast_gateway.autostart)."""
	if not settings.start_gateway:
		return None
	starter = GatewayStarter(settings.gateway_host.strip(), settings.gateway_port, "brackfast-orders")
	return starter if starter.local else None


def make_connector(settings: settings_mod.Settings) -> Connector:
	_kind, host, port = connection(settings)
	return GatewayConnector(f"ws://{host}:{port}/")


def hand_ib_to_gateway(moved: dict) -> str:
	"""Settings of an older Brackfast Orders connecting to IB Gateway / TWS (settings.moved_ib): IB is now the Brackfast
	Gateway's. IB's host, port and client id go to the gateway's paper settings where those are still the defaults
	(the client id keeps the orders placed before changeable: IB lets only the placing id change them); the broker
	there stays the user's choice. Returns the note for the Log."""
	from brackfast_gateway.gateway import settings as gw_settings
	host, port, cid = moved["host"], moved["port"], moved["client_id"]
	carried = ""
	try:
		gs, default = gw_settings.load("paper"), gw_settings.GatewaySettings()
		if (gs.ib_host, gs.ib_port, gs.ib_client_id) == (default.ib_host, default.ib_port, default.ib_client_id):
			gs.ib_host, gs.ib_port, gs.ib_client_id = host, port, cid
			gw_settings.save("paper", gs)
			carried = f" IB Gateway / TWS at {host}:{port} and the client id {cid} were carried over."
	except Exception as exc:
		logging.getLogger("brackfast_orders").warning("IB settings not carried over to the gateway: %s", exc)
	return ("Interactive Brokers now goes through the Brackfast Gateway: in its settings (the gear, Gateway tab) choose "
		f"Broker \"Interactive Brokers\".{carried}")


def setup_logging() -> None:
	folder = settings_mod.folder()
	folder.mkdir(parents=True, exist_ok=True)
	handler = RotatingFileHandler(folder / "brackfast-orders.log", maxBytes=10_000_000, backupCount=3, encoding="utf-8")
	handler.setFormatter(logging.Formatter("%(asctime)s.%(msecs)03d | %(name)-18s | %(levelname)-7s | %(message)s",
		"%Y-%m-%d %H:%M:%S"))
	root = logging.getLogger()
	root.setLevel(logging.INFO)
	root.addHandler(handler)
	console = logging.StreamHandler()
	console.setFormatter(logging.Formatter("%(asctime)s %(name)-18s %(levelname)-7s %(message)s", "%H:%M:%S"))
	root.addHandler(console)
	redact.install(handler, console)              # no full account number in the log


def main(argv: list[str] | None = None) -> int:
	args = parse_args(argv)
	edition.BETA = edition.BUILT_BETA or args.beta
	try:
		taken = settings_mod.take_over_old_folder()   # Brackfast's settings, once (the rename, 2026-11)
	except OSError as exc:
		taken = exc
	setup_logging()
	if taken:
		logging.getLogger("brackfast_orders").log(logging.WARNING if isinstance(taken, OSError) else logging.INFO,
			"Brackfast's folder %s: %s", settings_mod.folder().with_name(settings_mod.OLD_FOLDER),
			f"not taken over ({taken})" if isinstance(taken, OSError) else "taken over")
	logging.getLogger("brackfast_orders").info("%s %s: paper accounts only", edition.name(), __version__)
	if args.update:
		return update_now(restart=not args.no_restart)
	settings = settings_mod.load()
	moved_ib = hand_ib_to_gateway(settings_mod.moved_ib) if settings_mod.moved_ib else ""
	settings_mod.save(settings)
	starter = gateway_starter(settings)
	if starter is not None:
		starter.ensure()                         # none running: started, its own process (the keys stay there)
	session = Session(make_connector(settings))
	if moved_ib:
		session.note("warning", moved_ib)        # once: the next start's settings have no IB connection

	def network() -> None:
		try:
			asyncio.run(session.run())
		except Exception:
			logging.getLogger("brackfast_orders").exception("network thread stopped")

	thread = threading.Thread(target=network, name="network", daemon=True)
	thread.start()
	app = BrackfastApp(session, settings, starter)
	try:
		app.run()
	finally:
		session.stop()
		thread.join(timeout=3)
		app.stop_gateways()
	return 0


if __name__ == "__main__":
	sys.exit(main())
