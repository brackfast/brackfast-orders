"""Our own title bar, as the Brackfast Gateway's: the OS window has none (the app's window is a Dear ImGui
window in an OS window of its own, multi-viewports). The name on the left, minimize and close on the
right; dragging the bar moves the window and with it its OS window."""
from __future__ import annotations

import ctypes
import logging
import math
import os
import sys
from typing import Any

import imgui_bundle
from imgui_bundle import imgui

TITLE_BG = imgui.ImVec4(0.0, 0.0, 0.0, 1.0)                       # black
TITLE_HEIGHT = 1.75                                 # the bar: times the frame height
TITLE_FONT = 1.2                                    # the title: times the font size
TITLE_TEXT = imgui.ImVec4(0.80, 0.82, 0.85, 1.0)
BUTTON_HOVER = imgui.ImVec4(1.0, 1.0, 1.0, 0.10)
CLOSE_HOVER = imgui.ImVec4(0.77, 0.17, 0.11, 1.0)     # Windows' close button red
BUTTON_HOVER_SOLID = imgui.ImVec4(0.10, 0.10, 0.10, 1.0)  # TITLE_BG under BUTTON_HOVER (for covering lines)
LOGO_BACKGROUND = imgui.ImVec4(0x0C / 255, 0x0E / 255, 0x15 / 255, 1.0)   # the logo's colors (assets/logo.svg)
LOGO_BLUE = imgui.ImVec4(0x3B / 255, 0x6E / 255, 0xF5 / 255, 1.0)
LOGO_GREEN = imgui.ImVec4(0x22 / 255, 0xAB / 255, 0x94 / 255, 1.0)                # take profit teal

log = logging.getLogger("brackfast_orders.window")
_glfw_lib: Any = None


def title_bar(title: str, buttons: tuple[str, ...] = ("info", "settings", "minimize", "maximize", "close"),
		maximized: bool = False, movable: bool = True) -> str | None:
	"""Draw the bar at the top of the current window (window padding 0); returns the button clicked
	("info", "settings", "maximize", "close"; minimize is handled here). A double-click on the bar is "maximize"
	too, as in Windows. ``movable`` False: dragging the bar does not move the window (an OS window with the system's
	frame: the system moves it)."""
	height = round(imgui.get_frame_height() * TITLE_HEIGHT)
	button_w = round(height * 1.4)
	pos = imgui.get_cursor_screen_pos()
	width = imgui.get_window_width()
	dl = imgui.get_window_draw_list()
	dl.add_rect_filled(pos, imgui.ImVec2(pos.x + width, pos.y + height), imgui.get_color_u32(TITLE_BG))
	text_h = round(imgui.get_font_size() * TITLE_FONT)
	logo = round(height * 0.78)
	_logo(dl, pos.x + 10, pos.y + (height - logo) / 2, logo)
	dl.add_text(imgui.get_font(), text_h, imgui.ImVec2(pos.x + 10 + logo + 8, pos.y + (height - text_h) / 2),
		imgui.get_color_u32(TITLE_TEXT), title)

	imgui.set_cursor_screen_pos(pos)
	imgui.invisible_button("##drag", imgui.ImVec2(max(1.0, width - len(buttons) * button_w), height))
	double_clicked = imgui.is_item_hovered() and imgui.is_mouse_double_clicked(imgui.MouseButton_.left)
	if movable and imgui.is_item_active() and imgui.is_mouse_dragging(imgui.MouseButton_.left, 0.0) and not maximized:
		delta = imgui.get_io().mouse_delta
		wp = imgui.get_window_pos()
		imgui.set_window_pos(imgui.ImVec2(wp.x + delta.x, wp.y + delta.y))

	result = None
	for i, name in enumerate(buttons):
		x = pos.x + width - (len(buttons) - i) * button_w
		imgui.set_cursor_screen_pos(imgui.ImVec2(x, pos.y))
		clicked = imgui.invisible_button(f"##{name}", imgui.ImVec2(button_w, height))
		hovered = imgui.is_item_hovered()
		if hovered:
			dl.add_rect_filled(imgui.ImVec2(x, pos.y), imgui.ImVec2(x + button_w, pos.y + height),
				imgui.get_color_u32(CLOSE_HOVER if name == "close" else BUTTON_HOVER))
		cx, cy, s = x + button_w / 2, pos.y + height / 2, round(height * 0.16)
		col = imgui.get_color_u32(imgui.ImVec4(1, 1, 1, 1) if hovered else TITLE_TEXT)
		if name == "info":
			_info_icon(dl, cx, cy, s * 1.25, col)
			if hovered:
				imgui.set_tooltip("About")
		elif name == "settings":
			_gear(dl, cx, cy, s * 1.25, col)
			if hovered:
				imgui.set_tooltip("Settings")
		elif name == "minimize":
			dl.add_line(imgui.ImVec2(cx - s, cy), imgui.ImVec2(cx + s, cy), col, 1.0)
		elif name == "maximize":
			if maximized:                            # restore: two overlapping squares
				o = round(s * 0.45)
				dl.add_rect(imgui.ImVec2(cx - s + o, cy - s), imgui.ImVec2(cx + s, cy + s - o), col, 0.0, 1.0)
				dl.add_rect_filled(imgui.ImVec2(cx - s, cy - s + o), imgui.ImVec2(cx + s - o, cy + s),
					imgui.get_color_u32(TITLE_BG if not hovered else BUTTON_HOVER_SOLID))
				dl.add_rect(imgui.ImVec2(cx - s, cy - s + o), imgui.ImVec2(cx + s - o, cy + s), col, 0.0, 1.0)
			else:
				dl.add_rect(imgui.ImVec2(cx - s, cy - s), imgui.ImVec2(cx + s, cy + s), col, 0.0, 1.0)
			if hovered:
				imgui.set_tooltip("Restore" if maximized else "Maximize")
		else:
			dl.add_line(imgui.ImVec2(cx - s, cy - s), imgui.ImVec2(cx + s, cy + s), col, 1.0)
			dl.add_line(imgui.ImVec2(cx - s, cy + s), imgui.ImVec2(cx + s, cy - s), col, 1.0)
		if clicked:
			if name == "minimize":
				minimize_os_window(imgui.get_window_viewport())
			else:
				result = name
	imgui.set_cursor_screen_pos(imgui.ImVec2(pos.x, pos.y + height))
	if result is None and double_clicked and "maximize" in buttons:
		result = "maximize"
	return result


def _info_icon(dl: imgui.ImDrawList, cx: float, cy: float, r: float, col: int) -> None:
	"""An "i" in a circle."""
	dl.add_circle(imgui.ImVec2(cx, cy), r, col, 0, max(1.2, r * 0.16))
	dl.add_circle_filled(imgui.ImVec2(cx, cy - r * 0.45), max(1.0, r * 0.14), col)
	dl.add_line(imgui.ImVec2(cx, cy - r * 0.12), imgui.ImVec2(cx, cy + r * 0.55), col, max(1.5, r * 0.2))


def _logo(dl: imgui.ImDrawList, x: float, y: float, size: float) -> None:
	"""Brackfast's logo (assets/logo.svg: its 256-unit drawing) at (x, y), ``size`` px square, as vector shapes."""
	s = size / 256
	p = lambda px, py: imgui.ImVec2(x + px * s, y + py * s)
	blue, green = imgui.get_color_u32(LOGO_BLUE), imgui.get_color_u32(LOGO_GREEN)
	dl.add_rect_filled(p(0, 0), p(256, 256), imgui.get_color_u32(LOGO_BACKGROUND), 52 * s)    # the dark tile
	width = max(1.5, 34 * s)
	for inner, outer in ((88, 42), (168, 214)):          # the brackets: [ and ], round joins and ends (as the SVG)
		points = [p(inner, 36), p(outer, 36), p(outer, 220), p(inner, 220)]
		dl.add_polyline(points, blue, width, imgui.ImDrawFlags_.none)
		for q in points:
			dl.add_circle_filled(q, width / 2, blue)
	dl.add_line(p(128, 50), p(128, 206), green, max(1.2, 18 * s))      # the candle: wick and body
	dl.add_rect_filled(p(98, 82), p(158, 174), green, 8 * s)


def _gear(dl: imgui.ImDrawList, cx: float, cy: float, r: float, col: int) -> None:
	"""A settings gear: 8 teeth around a ring."""
	for k in range(8):
		a = k * math.pi / 4
		c, s = math.cos(a), math.sin(a)
		dl.add_line(imgui.ImVec2(cx + c * r * 0.7, cy + s * r * 0.7), imgui.ImVec2(cx + c * r * 1.15, cy + s * r * 1.15),
			col, max(1.5, r * 0.32))
	dl.add_circle(imgui.ImVec2(cx, cy), r * 0.68, col, 0, max(1.2, r * 0.24))


def _glfw() -> Any:
	"""The GLFW library the window runs on: imgui_bundle ships it next to its module (the same library,
	so the same GLFW state). None when it is not there."""
	global _glfw_lib
	if _glfw_lib is None:
		_glfw_lib = False
		names = {"win32": "glfw3.dll", "darwin": "libglfw.3.dylib"}
		folder = os.path.dirname(imgui_bundle.__file__)
		for name in (names.get(sys.platform, "libglfw.so.3"), "libglfw.so", "libglfw.dylib"):
			path = os.path.join(folder, name)
			if os.path.exists(path):
				try:
					lib = ctypes.CDLL(path)
					lib.glfwIconifyWindow.argtypes = [ctypes.c_void_p]
					lib.glfwIconifyWindow.restype = None
					lib.glfwSetWindowIcon.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
					lib.glfwSetWindowIcon.restype = None
					_glfw_lib = lib
					break
				except (OSError, AttributeError) as exc:
					log.debug("GLFW library %s: %s", path, exc)
	return _glfw_lib or None


def _pointer(handle: Any) -> int:
	"""A viewport's platform handle (the GLFW backend's GLFWwindow*) as an address; imgui_bundle hands
	it over as a PyCapsule."""
	if handle is None or isinstance(handle, int):
		return handle or 0
	get = ctypes.pythonapi.PyCapsule_GetPointer
	get.restype, get.argtypes = ctypes.c_void_p, [ctypes.py_object, ctypes.c_char_p]
	name = ctypes.pythonapi.PyCapsule_GetName
	name.restype, name.argtypes = ctypes.c_char_p, [ctypes.py_object]
	return get(handle, name(handle)) or 0


# Rounded corners of the OS windows (Windows 11), as pardus: imgui draws its windows square, so the Desktop Window
# Manager rounds each OS window (a dialog moved out of the window has its own). ROUND_SMALL (~4 px); square for a
# window covering a monitor or its work area (fullscreen, maximized), as Windows does. Windows 10 refuses it: no change.
DWMWA_WINDOW_CORNER_PREFERENCE = 33
CORNERS_ROUND_SMALL = 3
CORNERS_SQUARE = 1
_corners: dict[int, int] = {}                       # HWND -> the preference set
_corners_failed = False


def round_corners() -> None:
	"""Before every frame (callbacks.pre_new_frame): each OS window's corner preference, set when it changes."""
	global _corners_failed
	if sys.platform != "win32" or _corners_failed:
		return
	try:
		rects = []
		for m in imgui.get_platform_io().monitors:
			rects += [(m.main_pos, m.main_size), (m.work_pos, m.work_size)]
		now = {}
		for viewport in imgui.get_platform_io().viewports:
			hwnd = _pointer(viewport.platform_handle_raw) if viewport.platform_window_created else 0
			if not hwnd:
				continue
			p, s = viewport.pos, viewport.size
			full = any(abs(p.x - mp.x) < 1 and abs(p.y - mp.y) < 1 and abs(s.x - ms.x) < 1 and abs(s.y - ms.y) < 1
				for mp, ms in rects)
			want = CORNERS_SQUARE if full else CORNERS_ROUND_SMALL
			now[hwnd] = want
			if _corners.get(hwnd) != want:
				value = ctypes.c_int(want)
				ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), DWMWA_WINDOW_CORNER_PREFERENCE,
					ctypes.byref(value), ctypes.sizeof(value))
		_corners.clear()                                # closed windows out: a new one may get the same handle
		_corners.update(now)
	except Exception as exc:                            # never break a frame over this
		_corners_failed = True
		log.debug("rounded corners: %s", exc)


# Linux (X11): the window manager may put an OS window elsewhere than asked. imgui's GLFW backend makes every
# window of ours a "dialog" (_NET_WM_WINDOW_TYPE_DIALOG, ImGui_ImplGlfw_SetWindowFloating), which Cinnamon / Muffin
# keeps wholly inside the work area: a title bar dragged so that the window would reach under the panel, or F11
# asking for the whole monitor, ends with the OS window clamped. The backend ignores the move the window manager
# reports right after its own (IgnoreWindowPosEventFrame), so imgui kept its own place and every click landed off by
# the difference (found in the Linux test, 2026-12-14). Before each frame, an OS window whose place has differed
# from imgui's for FOLLOW_FRAMES frames, with no mouse button down, is taken as it is: imgui moves its window there.
FOLLOW_FRAMES = 3                                   # a move of ours still on its way is not undone
_follow: dict[int, tuple[tuple[int, int, int, int], int]] = {}   # viewport id -> (OS rect seen, frames seen)
_follow_ready = False                               # glfwGetWindowPos / Size given their types


def follow_os_windows() -> None:
	"""Before every frame (callbacks.pre_new_frame), Linux only: imgui takes each OS window's real place and size."""
	if not sys.platform.startswith("linux"):
		return
	global _follow_ready
	lib = _glfw()
	if lib is None:
		return
	try:
		if not _follow_ready:
			for name in ("glfwGetWindowPos", "glfwGetWindowSize"):
				f = getattr(lib, name)
				f.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
				f.restype = None
			_follow_ready = True
		if any(imgui.is_mouse_down(b) for b in range(3)):    # a drag of ours: once it ends
			return
		main = imgui.get_main_viewport().id_
		seen = {}
		for viewport in imgui.get_platform_io().viewports:
			if viewport.id_ == main or not viewport.platform_window_created:
				continue
			if viewport.flags & imgui.ViewportFlags_.is_minimized:
				continue
			handle = _pointer(viewport.platform_handle)
			if not handle:
				continue
			x, y, w, h = ctypes.c_int(), ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
			lib.glfwGetWindowPos(handle, ctypes.byref(x), ctypes.byref(y))
			lib.glfwGetWindowSize(handle, ctypes.byref(w), ctypes.byref(h))
			rect = (x.value, y.value, w.value, h.value)
			if w.value <= 0 or h.value <= 0:
				continue
			p, s = viewport.pos, viewport.size
			moved = abs(p.x - rect[0]) >= 1 or abs(p.y - rect[1]) >= 1
			resized = abs(s.x - rect[2]) >= 1 or abs(s.y - rect[3]) >= 1
			if not (moved or resized):
				continue
			last, count = _follow.get(viewport.id_, (None, 0))
			count = count + 1 if last == rect else 1
			seen[viewport.id_] = (rect, count)
			if count >= FOLLOW_FRAMES:
				viewport.platform_request_move = moved
				viewport.platform_request_resize = resized
				log.debug("OS window %08X: imgui had %s, the OS %s", viewport.id_, (p.x, p.y, s.x, s.y), rect)
				del seen[viewport.id_]
		_follow.clear()
		_follow.update(seen)
	except Exception as exc:                            # never break a frame over this
		log.debug("follow OS windows: %s", exc)


def minimize_os_window(viewport: imgui.ImGuiViewport) -> None:
	"""Minimize the OS window an imgui window lives in (restored from the taskbar)."""
	lib = _glfw()
	handle = _pointer(viewport.platform_handle) if lib is not None else 0
	if handle:
		lib.glfwIconifyWindow(handle)
	else:
		log.warning("minimize: no GLFW window handle")


class _GLFWimage(ctypes.Structure):
	_fields_ = [("width", ctypes.c_int), ("height", ctypes.c_int), ("pixels", ctypes.c_void_p)]


# OS windows (GLFWwindow*) that have the icon -> the viewport they were set for: a closed window's GLFWwindow* is
# given again to a new one (the splash's to the first layout window, which then had no icon: the Linux test,
# 2026-12-14), so a pointer counts as done only for the same viewport
_icon_set: dict[int, int] = {}
_icon_images: Any = None                            # the GLFWimage array and its pixel buffers (kept alive)


def set_app_id() -> None:
	"""Windows: Brackfast's own taskbar group. Without it the taskbar groups Brackfast with every program that
	runs on the same python.exe (the Brackfast Gateway, for one) and shows that group's icon instead of ours."""
	if sys.platform != "win32":
		return
	try:
		ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Brackfast.Orders")
	except (OSError, AttributeError) as exc:
		log.debug("app id: %s", exc)


def set_window_icon(viewport: imgui.ImGuiViewport) -> None:
	"""Brackfast's icon (brackfast_orders/icon_data.py) on the OS window an imgui window lives in: its title and taskbar
	button. Once per window; Windows and X11 (Wayland ignores window icons)."""
	global _icon_images
	lib = _glfw()
	handle = _pointer(viewport.platform_handle) if lib is not None else 0
	if not handle or _icon_set.get(handle) == viewport.id_:
		return
	_icon_set[handle] = viewport.id_
	if _icon_images is None:
		import base64
		import zlib
		from .icon_data import ICONS
		buffers = [(n, ctypes.create_string_buffer(zlib.decompress(base64.b64decode("".join(data)))))
			for n, data in ICONS]
		images = (_GLFWimage * len(buffers))(*(_GLFWimage(n, n, ctypes.addressof(b)) for n, b in buffers))
		_icon_images = (images, buffers)
	images = _icon_images[0]
	try:
		lib.glfwSetWindowIcon(handle, len(images), ctypes.addressof(images))
	except (OSError, AttributeError) as exc:
		log.debug("window icon: %s", exc)
