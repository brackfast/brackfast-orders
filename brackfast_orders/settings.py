"""User settings, kept as JSON in the user's config folder (%APPDATA%\\Brackfast Orders on Windows; up to 2026-11
%APPDATA%\\Brackfast, taken over at the first start: ``take_over_old_folder``)."""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import msgspec

log = logging.getLogger("brackfast_orders.settings")


class LineStyle(msgspec.Struct, kw_only=True):
	"""How a chart line is drawn."""
	show: bool = True
	color: str = "#B2B5BE"                      # "#RRGGBB"
	style: str = "solid"                        # solid | dashed | dotted
	width: float = 1.0                          # pixels


LINE_STYLES = ("solid", "dashed", "dotted")
VERSION = 7                                     # 2: order lines solid, the stop loss orange; 3: planned entry and
                                                # stop blue; 4: the planned stop orange again (all 2026-10-29);
                                                # 5: host / port instead of the address and the IB config file;
                                                # 6: the Alpaca Gateway renamed the Brackfast Gateway (2026-11-25);
                                                # 7: IB through the Brackfast Gateway, no connector (2026-12-07)

# keyboard actions: name -> (label in the settings dialog, default key: an imgui.Key member name)
HOTKEY_ACTIONS: dict[str, tuple[str, str]] = {
	"reload": ("Reload the chart", "f5"),
	"fullscreen": ("Fullscreen", "f11"),
}
HOTKEY_DEFAULTS = {name: key for name, (_label, key) in HOTKEY_ACTIONS.items()}


class LevelBinding(msgspec.Struct, kw_only=True):
	"""How a bracket level is set on the chart: a key held ("shift", "ctrl", "alt", or a hotkey key such as "f2")
	plus a mouse click ("left", "right"), or the key alone (pressed with the mouse over the chart). Letters and
	digits are not keys here: they type a symbol / timeframe."""
	key: str = ""
	button: str = ""                            # "" | "left" | "right"


MODIFIER_KEYS = ("shift", "ctrl", "alt")
BUTTONS = ("left", "right")
# the chart's level actions: name -> (label in the settings dialog, default binding)
LEVEL_ACTIONS: dict[str, tuple[str, LevelBinding]] = {
	"entry": ("Set an entry level", LevelBinding(key="shift", button="left")),
	"stop": ("Set Stop Loss", LevelBinding(key="ctrl", button="left")),
	"clear": ("Clear the levels", LevelBinding(key="escape")),
}


def default_bindings() -> dict[str, LevelBinding]:
	return {name: msgspec.structs.replace(b) for name, (_label, b) in LEVEL_ACTIONS.items()}


def binding_label(b: LevelBinding) -> str:
	"""As the app names it: "SHIFT+Click", "CTRL+Right click", "Right click", "F2", "Esc", "none"."""
	key = b.key.upper() if b.key in MODIFIER_KEYS else "Esc" if b.key == "escape" else _key_name(b.key) if b.key else ""
	click = {"left": "Click", "right": "Right click"}.get(b.button, "")
	if key and click:
		return f"{key}+{click}"
	return key or (click[0].upper() + click[1:] if click else "none")


def _key_name(name: str) -> str:
	"""A hotkey key's name ("F2", "Page Up"): from imgui where it runs, else the setting's own name."""
	try:
		from imgui_bundle import imgui
		key = getattr(imgui.Key, name, None)
		return imgui.get_key_name(key) if key is not None else name
	except Exception:
		return name.replace("_", " ").title()


def binding_problem(b: LevelBinding) -> str:
	"""Why a binding can not work ("" when it can)."""
	if not b.key and not b.button:
		return "no key, no click"
	if not b.key and b.button == "left":
		return "a plain click moves the chart"
	if b.key in MODIFIER_KEYS and not b.button:
		return f"{b.key.upper()} alone needs a click"
	return ""

# every line of the chart: name -> (label in the settings dialog, default style)
LINES: dict[str, tuple[str, LineStyle]] = {
	"last_price": ("Last price", LineStyle(color="#B2B5BE", style="dotted")),
	"bid": ("Bid", LineStyle(color="#2962FF", style="dotted")),
	"ask": ("Ask", LineStyle(color="#F23645", style="dotted")),
	"grid_horizontal": ("Grid, horizontal", LineStyle(show=False, color="#2A2E39")),
	"grid_vertical": ("Grid, vertical", LineStyle(show=False, color="#2A2E39")),
	# orders as TradingView colors them: bracket legs by purpose, other orders by side
	"order_buy": ("Buy orders", LineStyle(color="#2962FF")),
	"order_sell": ("Sell orders", LineStyle(color="#F23645")),
	"order_take_profit": ("Take profit", LineStyle(color="#089981")),
	"order_stop_loss": ("Stop loss", LineStyle(color="#FF9800")),
	"position_long": ("Position, long", LineStyle(color="#2962FF", width=1.5)),
	"position_short": ("Position, short", LineStyle(color="#F23645", width=1.5)),
	"plan_target": ("Planned target", LineStyle(color="#26A69A", style="dashed")),
	"plan_entry": ("Planned entry", LineStyle(color="#2962FF", style="dashed")),
	"plan_stop": ("Planned stop", LineStyle(color="#FF9800", style="dashed")),
	"plan_limit": ("Planned stop limit", LineStyle(color="#B0BEC5", style="dotted")),
	"partial_cancel": ("Cancel partial", LineStyle(color="#FFD54F", style="dotted")),
}


# order lines: color and width their own, the style by the order's status (Settings: order_active_style / ...)
ORDER_LINES = ("order_buy", "order_sell", "order_take_profit", "order_stop_loss")
ACTIVE_STATUSES = ("open", "partially_filled")      # working at the broker; else held (a leg waiting) or pending
# planned lines: color and width their own, one style for all (Settings: plan_style)
PLAN_LINES = ("plan_target", "plan_entry", "plan_stop", "plan_limit")


def default_lines() -> dict[str, LineStyle]:
	return {name: msgspec.structs.replace(style) for name, (_, style) in LINES.items()}


# the lines of orders, positions and plans (OrderSettings.lines)
ORDER_LAYER_LINES = (*ORDER_LINES, "position_long", "position_short", *PLAN_LINES, "partial_cancel")


def order_lines() -> dict[str, LineStyle]:
	return {name: msgspec.structs.replace(LINES[name][1]) for name in ORDER_LAYER_LINES}


class OrderSettings(msgspec.Struct, kw_only=True):
	"""What placing and showing orders needs: the panel, the order layer (orderlayer.py), Cancel Partial. Brackfast
	Orders' Settings is one (its fields flat in settings.json, as before 2026-12-07); Brackfast Charts keeps one of its
	own."""
	risk: float = 100.0                         # dollars per trade (entry to stop, all brackets together)
	max_risk: float = 500.0                     # the Risk field never goes above this
	daily_loss_limit: float = 0.0               # $ lost today (equity vs the previous close): no new positions; 0: off
	show_day_pl: bool = True                    # "Day +x" in the top bar (shown anyway with the limit reached)
	show_position_pl: bool = True               # a position's open profit / loss: panel, Positions tab, chart line
	r_multiple: float = 2.0                     # take profit = R x the risk per share beyond the entry
	tif: str = "day"
	partial_cancel_pct: float = 0.0             # Cancel Partial: % of the way entry -> target (partial.py); 0: off
	show_partial_levels: bool = True            # the chart's Cx Partial tags, lines and links (it works either way)
	confirm_live: bool = True                   # ask before sending orders to a live account
	confirm_paper: bool = False
	confirm_cancel: bool = False               # the x on an order's label in the chart: ask before cancelling
	confirm_close: bool = True                 # the x on the position's label: ask before closing at market
	warn_marketable: bool = True               # an order line dropped through the market (fills / triggers at once): ask
	confirm_orders: bool = True                # an order from the ticket (ticket.py): ask before sending
	confirm_menu: bool | None = None           # one from the "+" menu (a setting of its own since 2026-12-08; None: an
	                                           # older file's, as its confirm_orders, which was for both)
	default_qty: int = 100                     # shares a new ticket / the "+" menu starts with (then the last one sent)
	plan_style: str = "dashed"                  # the planned lines (target, entry, stop, stop limit)
	order_active_style: str = "solid"           # order lines of open / partly filled orders
	order_inactive_style: str = "dotted"        # order lines of held (a leg waiting) / pending orders
	link_orders: bool = True                   # a bracket's / an OCO's order lines joined near the price axis
	level_bindings: dict[str, LevelBinding] = msgspec.field(default_factory=lambda: default_bindings())
	max_entries: int = 4                       # entry levels at most (SHIFT+Click); then the nearest one moves
	stop_entries: bool = True                  # entry levels beyond the price as stop orders (off: such levels no orders)
	offset_percent: bool = False               # stop_offset is a percentage of the risk per share, else dollars
	stop_offset: float = 0.05                  # stop entries (levels beyond the price): stop limit this far beyond
	                                           # the stop ($); 0: plain stop
	# the order, position and planned lines (the chart's other lines: Settings.lines)
	lines: dict[str, LineStyle] = msgspec.field(default_factory=lambda: order_lines())

	def line(self, name: str) -> LineStyle:
		"""The style of a chart line (the default one if the settings file has none)."""
		style = self.lines.get(name)
		if style is None:
			style = self.lines[name] = default_lines()[name]
		return style

	def __post_init__(self) -> None:
		if self.confirm_menu is None:
			self.confirm_menu = self.confirm_orders

	def binding(self, action: str) -> LevelBinding:
		"""How a level action is set on the chart (the default one if the settings file has none)."""
		b = self.level_bindings.get(action)
		if b is None:
			b = self.level_bindings[action] = default_bindings()[action]
		return b


class Settings(OrderSettings, kw_only=True):
	version: int = VERSION                      # of the defaults the file was written with (load updates older ones)
	gateway_host: str = "127.0.0.1"             # the Brackfast Gateway
	gateway_port: int = 4102                    # the Brackfast Gateway's port, paper and live
	start_gateway: bool = True                  # none running on this computer: start the Brackfast Gateway (autostart)
	check_updates: bool = True                  # at start: a newer version on the website? (updates.py)
	symbol: str = "SPY"
	timeframe: str = "5m"
	hotkeys: dict[str, str] = msgspec.field(default_factory=lambda: dict(HOTKEY_DEFAULTS))   # action -> imgui key
	bottom_height: float = 285.0                # the Positions / Orders / Log tabs (the bar above them moves it)
	# chart look ("#RRGGBB" or "#RRGGBBAA")
	up_color: str = "#2ED73F"                   # candles closing above their open
	down_color: str = "#DB2926"
	background: str = "#0C0E15"
	axis_background: str = "#0C0E15"            # the price and time axes (the frame around the chart)
	show_watermark: bool = True                 # symbol and timeframe, large and faint, behind the candles
	show_ohlcv: bool = True                     # O H L C and change of the hovered candle, top left of the chart
	session: str = "extended"                   # trading hours: regular (9:30 - 16:00 New York) | extended
	show_session_badge: bool = True             # EXT / REG right of the time labels; a click switches them
	show_sessions: bool = True                  # pre- and post-market shaded (intraday charts)
	premarket_color: str = "#002C8012"          # 4:00 - 9:30 New York
	postmarket_color: str = "#F7640914"         # 16:00 - 20:00 New York
	show_volume: bool = True                    # volume pane under the candles
	volume_up: str = "#2ED73F"                  # volume bars of candles closing above their open
	volume_down: str = "#DB2926"
	lines: dict[str, LineStyle] = msgspec.field(default_factory=lambda: default_lines())

	def hotkey(self, action: str) -> str:
		"""The key of a keyboard action (an imgui.Key member name, "" = none), the default one if unset."""
		key = self.hotkeys.get(action)
		if key is None:
			key = self.hotkeys[action] = HOTKEY_DEFAULTS[action]
		return key


def folder() -> Path:
	if sys.platform == "win32":
		base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
	elif sys.platform == "darwin":
		base = Path.home() / "Library" / "Application Support"
	else:
		base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
	return base / "Brackfast Orders"


OLD_FOLDER = "Brackfast"                         # the folder's name up to the rename to Brackfast Orders (2026-11)


def take_over_old_folder(new: Path | None = None) -> bool:
	"""Brackfast's folder (``Brackfast``, next to ours) taken over once, at start, while ours does not exist yet: its
	files copied (settings, the license, the window layout; the logs too, under the new name), complete or not at all.
	A Brackfast started again later finds its own folder as it was. True when taken over."""
	new = new or folder()
	old = new.with_name(OLD_FOLDER)
	if new.exists() or not old.is_dir():
		return False
	import shutil
	tmp = new.with_name(new.name + ".new")
	shutil.rmtree(tmp, ignore_errors=True)
	shutil.copytree(old, tmp)
	for item in list(tmp.iterdir()):                 # brackfast.log(.1 ...), brackfast.ini -> brackfast-orders.*
		if item.name.startswith("brackfast."):
			item.rename(item.with_name("brackfast-orders." + item.name[len("brackfast."):]))
	os.replace(tmp, new)
	return True


def path() -> Path:
	return folder() / "settings.json"


# Settings across versions (an update keeps the file: it is in the user's folder, not the program's):
# - older files: the _older_* steps by their "version"; settings added since: their defaults;
# - newer files (back to an older Brackfast, e.g. <folder>.old after an update): what this version does not know is
#   kept (_unknown) and written back by save, and "version" is never lowered (a newer Brackfast must not run its old
#   steps again);
# - a value that does not fit (a newer version's, a damaged file): only that setting gets its default, not all;
# - before a version's first save the file is copied (settings.v<old>.json); save writes through a temporary file.
_unknown: dict = {}                               # the file's keys this version does not know: saved again
# settings older versions had and a later one removed (dropped, not kept as a newer version's): add a removed one here
RETIRED = {"license_key", "token", "gateway", "alpaca", "ib_config", "bid_color", "ask_color", "show_bid_ask", "alpaca_host",
	"alpaca_port", "connector", "ib_host", "ib_port", "ib_client_id"}
# IB Gateway / TWS of an older version's settings (version 6 and older, connector "ib-gateway"): {"host", "port",
# "client_id"} for the app to hand to the Brackfast Gateway's settings once (load sets it; the next save drops them)
moved_ib: dict | None = None


def load() -> Settings:
	global _unknown, moved_ib
	_unknown, moved_ib = {}, None
	p = path()
	if not p.is_file():
		return Settings()
	try:
		data = msgspec.json.decode(p.read_bytes())
		if not isinstance(data, dict):
			raise ValueError("not a JSON object")
	except Exception as exc:                   # not JSON at all: kept aside, not overwritten
		_keep_copy(p, p.with_name("settings.unreadable.json"))
		log.warning("%s unreadable (%s): defaults used, the file kept as settings.unreadable.json", p, exc)
		return Settings()
	written = data.get("version", 1) if isinstance(data.get("version", 1), int) else 1
	if written < VERSION:
		_keep_copy(p, p.with_name(f"settings.v{written}.json"))     # the file as the older version left it
	if "gateway" in data:
		data.setdefault("alpaca", data.pop("gateway"))    # its name before 2026-10-28
	_older_lines(data)
	if written < 2:
		_older_order_lines(data)
	if written < 3:
		_older_plan_colors(data)
	if written < 4:
		_older_plan_stop(data)
	_older_connection(data)
	_older_gateway_name(data)
	moved_ib = _older_ib(data)
	data["version"] = max(written, VERSION)           # never lowered: a newer Brackfast's file stays newer
	settings, dropped = _convert(data)
	if dropped:
		log.warning("%s: %s did not fit and got the default", p, ", ".join(dropped))
	known = {f.encode_name for f in msgspec.structs.fields(Settings)}
	_unknown = {k: v for k, v in data.items() if k not in known and k not in RETIRED}
	for name, style in default_lines().items():          # lines added since the file was written
		settings.lines.setdefault(name, style)
	return settings


def _convert(data: dict) -> tuple[Settings, list[str]]:
	"""The settings from the file's dict; a value that does not fit gets its default (in a dict of them, such as the
	lines: only that entry). Returns them and the names of what was dropped."""
	try:
		return msgspec.convert(data, Settings), []
	except msgspec.ValidationError:
		pass
	values, dropped = {}, []
	for f in msgspec.structs.fields(Settings):
		if f.encode_name not in data:
			continue
		value = data[f.encode_name]
		try:
			values[f.name] = msgspec.convert(value, f.type)
			continue
		except msgspec.ValidationError:
			pass
		args = getattr(f.type, "__args__", ())
		if isinstance(value, dict) and getattr(f.type, "__origin__", None) is dict and len(args) == 2:
			kept = {}
			for k, v in value.items():                   # a dict of styles / bindings: the entries that fit
				try:
					kept[msgspec.convert(k, args[0])] = msgspec.convert(v, args[1])
				except msgspec.ValidationError:
					dropped.append(f"{f.name}.{k}")
			values[f.name] = kept
		else:
			dropped.append(f.name)
	return Settings(**values), dropped


def _keep_copy(source: Path, target: Path) -> None:
	"""A copy of the settings file before it changes (once: an existing copy stays)."""
	try:
		if not target.exists():
			target.write_bytes(source.read_bytes())
	except OSError as exc:
		log.warning("cannot keep a copy of %s: %s", source, exc)


def _older_connection(data: dict) -> None:
	"""Settings before 2026-11-16: the Alpaca Gateway as a ws:// address, IB Gateway as an ibkrio config file.
	Both become host and port (and IB's client id, read from that file once)."""
	from urllib.parse import urlsplit
	url = data.pop("alpaca", None)
	if isinstance(url, str) and url:
		try:
			parts = urlsplit(url)
			data.setdefault("gateway_host", parts.hostname or "127.0.0.1")
			if parts.port:
				data.setdefault("gateway_port", parts.port)
		except ValueError:
			pass
	cfg = data.pop("ib_config", None)
	if isinstance(cfg, str) and cfg:
		try:
			from brackfast_gateway.ibkrio.config import load_config
			ib = load_config(cfg)
			data.setdefault("ib_host", ib.host)
			data.setdefault("ib_port", ib.port)
			data.setdefault("ib_client_id", ib.client_id)
		except Exception as exc:                 # gone or unreadable: the defaults
			log.info("old IB config %s not taken over (%s)", cfg, exc)


def _older_ib(data: dict) -> dict | None:
	"""Settings before 2026-12-07 (version 6 and older) connecting to IB Gateway / TWS: IB is now the Brackfast
	Gateway's (its Broker setting; the apps connect only to the gateway). IB's host, port and client id, for the app to
	hand them to the gateway's settings; None when the connection was the gateway."""
	if data.get("connector") != "ib-gateway":
		return None
	host, port, cid = data.get("ib_host"), data.get("ib_port"), data.get("ib_client_id")
	return {"host": host.strip() if isinstance(host, str) and host.strip() else "127.0.0.1",
		"port": port if isinstance(port, int) and 0 < port < 65536 else 4002,
		"client_id": cid if isinstance(cid, int) and cid >= 0 else 31}


def _older_gateway_name(data: dict) -> None:
	"""Settings before 2026-11-25 (version 5 and older): the Alpaca Gateway's connector and its host / port under
	Alpaca's name. Not by version: a file an older Brackfast saved again (after going back to it) has them too."""
	if data.get("connector") == "alpaca-gateway":
		data["connector"] = "brackfast-gateway"
	for old, new in (("alpaca_host", "gateway_host"), ("alpaca_port", "gateway_port")):
		if old in data:
			data.setdefault(new, data.pop(old))


def _older_order_lines(data: dict) -> None:
	"""Settings before 2026-10-29 (version 1): order lines dashed and the stop loss red by default. Styles still at
	those defaults get the new ones (solid, an orange stop loss); changed ones stay."""
	lines = data.get("lines") or {}
	lines.pop("order_stop", None)                       # a line name of an older version
	for name in ("order_buy", "order_sell", "order_take_profit", "order_stop_loss"):
		style = lines.get(name)
		if not isinstance(style, dict):
			continue
		if style.get("style") == "dashed":
			style["style"] = "solid"
		if name == "order_stop_loss" and str(style.get("color", "")).upper() == "#F23645":
			style["color"] = LINES["order_stop_loss"][1].color


def _older_plan_colors(data: dict) -> None:
	"""Settings before version 3: the planned entry grey, the planned stop orange by default; still so, they get
	the new default (blue, as buy orders)."""
	lines = data.get("lines") or {}
	for name, old in (("plan_entry", "#B0BEC5"), ("plan_stop", "#FF9800")):
		style = lines.get(name)
		if isinstance(style, dict) and str(style.get("color", "")).upper() == old:
			style["color"] = LINES[name][1].color


def _older_plan_stop(data: dict) -> None:
	"""Version 3 made the planned stop blue by default; still so, it is orange again."""
	style = (data.get("lines") or {}).get("plan_stop")
	if isinstance(style, dict) and str(style.get("color", "")).upper() == "#2962FF":
		style["color"] = LINES["plan_stop"][1].color


def _older_lines(data: dict) -> None:
	"""bid / ask colors and bid / ask on-off of the settings before the line styles (2026-10-28)."""
	lines = data.setdefault("lines", {})
	for name in ("bid", "ask"):
		color = data.pop(f"{name}_color", None)
		if color and name not in lines:
			lines[name] = {"color": color, "show": data.get("show_bid_ask", True)}
	data.pop("show_bid_ask", None)


def save(settings: Settings) -> None:
	"""The settings, plus what the file had that this version does not know (a newer version's: kept for it).
	Through a temporary file: a crash while writing leaves the old file, never half a new one."""
	p = path()
	try:
		p.parent.mkdir(parents=True, exist_ok=True)
		data = {**_unknown, **msgspec.to_builtins(settings)}
		tmp = p.with_name(p.name + ".tmp")
		tmp.write_bytes(msgspec.json.format(msgspec.json.encode(data)))
		os.replace(tmp, p)
	except OSError as exc:
		log.warning("cannot save %s: %s", p, exc)
