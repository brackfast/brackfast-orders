import msgspec

from brackfast_orders import settings


def test_old_gateway_address_becomes_host_and_port(tmp_path, monkeypatch):
	file = tmp_path / "settings.json"
	file.write_bytes(msgspec.json.encode({"gateway": "ws://192.168.1.5:4101/", "token": "", "symbol": "AAPL"}))
	monkeypatch.setattr(settings, "path", lambda: file)
	s = settings.load()
	assert (s.gateway_host, s.gateway_port, s.symbol) == ("192.168.1.5", 4101, "AAPL")
	settings.save(s)
	saved = msgspec.json.decode(file.read_bytes())
	assert not {"gateway", "token", "alpaca"} & saved.keys() and saved["gateway_port"] == 4101


def test_alpaca_gateway_settings_become_the_brackfast_gateways(tmp_path, monkeypatch):
	"""Version 5: the connector and host / port under the Alpaca Gateway's name (renamed 2026-11-25)."""
	file = tmp_path / "settings.json"
	file.write_bytes(msgspec.json.encode({"version": 5, "connector": "alpaca-gateway", "alpaca_host": "10.0.0.7",
		"alpaca_port": 4111}))
	monkeypatch.setattr(settings, "path", lambda: file)
	s = settings.load()
	assert (s.gateway_host, s.gateway_port, s.version) == ("10.0.0.7", 4111, settings.VERSION)
	assert settings.moved_ib is None
	settings.save(s)
	saved = msgspec.json.decode(file.read_bytes())
	assert not {"alpaca_host", "alpaca_port"} & saved.keys() and saved["gateway_port"] == 4111
	assert (tmp_path / "settings.v5.json").is_file()


def test_old_ib_config_file_becomes_host_port_and_client_id(tmp_path, monkeypatch):
	"""Version 4: IB Gateway as an ibkrio config file; since version 7 (2026-12-07) IB is the Brackfast Gateway's:
	host, port and client id are handed over (moved_ib), the file keeps no IB connection."""
	cfg = tmp_path / "ibkr.cfg"
	cfg.write_text("[ibkr]\nhost = 10.0.0.2\nport = 7497\nclient_id = 12\n", encoding="utf-8")
	file = tmp_path / "settings.json"
	file.write_bytes(msgspec.json.encode({"version": 4, "connector": "ib-gateway", "ib_config": str(cfg)}))
	monkeypatch.setattr(settings, "path", lambda: file)
	s = settings.load()
	assert settings.moved_ib == {"host": "10.0.0.2", "port": 7497, "client_id": 12}
	settings.save(s)
	saved = msgspec.json.decode(file.read_bytes())
	assert not {"connector", "ib_host", "ib_port", "ib_client_id", "ib_config"} & saved.keys()
	settings.load()
	assert settings.moved_ib is None                      # once


def test_ib_connection_handed_to_the_gateway(tmp_path, monkeypatch):
	"""Version 6 with IB Gateway / TWS: its host, port and client id; gone config file: the defaults."""
	file = tmp_path / "settings.json"
	monkeypatch.setattr(settings, "path", lambda: file)
	file.write_bytes(msgspec.json.encode({"version": 6, "connector": "ib-gateway", "ib_host": "127.0.0.1",
		"ib_port": 4002, "ib_client_id": 78}))
	settings.load()
	assert settings.moved_ib == {"host": "127.0.0.1", "port": 4002, "client_id": 78}
	file.write_bytes(msgspec.json.encode({"connector": "ib-gateway", "ib_config": str(tmp_path / "gone.cfg")}))
	settings.load()
	assert settings.moved_ib == {"host": "127.0.0.1", "port": 4002, "client_id": 31}


def test_ib_settings_go_to_the_gateways_settings_once(tmp_path, monkeypatch):
	from brackfast_gateway import autostart
	from brackfast_gateway.gateway import settings as gw_settings
	from brackfast_orders.app import hand_ib_to_gateway
	monkeypatch.setattr(autostart, "folder", lambda: tmp_path)
	note = hand_ib_to_gateway({"host": "10.0.0.2", "port": 7497, "client_id": 78})
	gs = gw_settings.load("paper")
	assert (gs.ib_host, gs.ib_port, gs.ib_client_id, gs.data_source) == ("10.0.0.2", 7497, 78, "alpaca")
	assert "Interactive Brokers" in note and "78" in note
	note = hand_ib_to_gateway({"host": "10.0.0.3", "port": 4002, "client_id": 5})   # set there already: kept
	assert gw_settings.load("paper").ib_client_id == 78 and "carried" not in note


def test_old_bid_ask_colors_become_line_styles(tmp_path, monkeypatch):
	file = tmp_path / "settings.json"
	file.write_bytes(msgspec.json.encode({"bid_color": "#112233", "ask_color": "#445566", "show_bid_ask": False}))
	monkeypatch.setattr(settings, "path", lambda: file)
	s = settings.load()
	assert (s.line("bid").color, s.line("bid").show) == ("#112233", False)
	assert s.line("ask").color == "#445566"
	assert s.line("grid_horizontal") == settings.LINES["grid_horizontal"][1]       # the others: defaults


def test_parse_typed_timeframe():
	from brackfast_orders.app import parse_timeframe
	assert [parse_timeframe(t) for t in ("1", "5", "15", "5m", "15min", "60", "1h", "1d", "1D")] == \
		["1m", "5m", "15m", "5m", "15m", "1h", "1h", "1D", "1D"]
	assert [parse_timeframe(t) for t in ("2", "7", "45", "90", "240", "4h", "24h")] == 		["2m", "7m", "45m", "90m", "4h", "4h", "1D"]                     # any minutes / hours
	assert [parse_timeframe(t) for t in ("0", "1500", "25h", "2d", "abc", "")] == [None] * 6


def test_version_1_order_lines_become_solid_and_the_stop_loss_orange(tmp_path, monkeypatch):
	file = tmp_path / "settings.json"
	file.write_bytes(msgspec.json.encode({"lines": {
		"order_stop_loss": {"show": True, "color": "#F23645", "style": "dashed", "width": 1.0},
		"order_buy": {"show": True, "color": "#123456", "style": "dotted", "width": 2.0},    # changed: stays
		"order_sell": {"show": True, "color": "#F23645", "style": "dashed", "width": 1.0},
		"order_stop": {"show": True, "color": "#FF9800", "style": "dashed", "width": 1.0}}}))
	monkeypatch.setattr(settings, "path", lambda: file)
	s = settings.load()
	assert (s.line("order_stop_loss").color, s.line("order_stop_loss").style) == ("#FF9800", "solid")
	assert (s.line("order_buy").color, s.line("order_buy").style) == ("#123456", "dotted")
	assert (s.line("order_sell").color, s.line("order_sell").style) == ("#F23645", "solid")
	assert "order_stop" not in s.lines and s.version == settings.VERSION
	settings.save(s)
	s.lines["order_sell"].style = "dashed"                     # chosen after the update: kept
	settings.save(s)
	assert settings.load().line("order_sell").style == "dashed"


def test_version_2_planned_entry_and_stop_become_blue(tmp_path, monkeypatch):
	file = tmp_path / "settings.json"
	file.write_bytes(msgspec.json.encode({"version": 2, "lines": {
		"plan_entry": {"show": True, "color": "#B0BEC5", "style": "dashed", "width": 1.0},
		"plan_stop": {"show": True, "color": "#00FF00", "style": "dashed", "width": 1.0},    # changed: stays
		"order_buy": {"show": True, "color": "#2962FF", "style": "dashed", "width": 1.0}}}))  # chosen in version 2
	monkeypatch.setattr(settings, "path", lambda: file)
	s = settings.load()
	assert s.line("plan_entry").color == "#2962FF" and s.line("plan_stop").color == "#00FF00"
	assert s.line("order_buy").style == "dashed"


def test_version_3_planned_stop_orange_again(tmp_path, monkeypatch):
	file = tmp_path / "settings.json"
	file.write_bytes(msgspec.json.encode({"version": 3, "lines": {
		"plan_stop": {"show": True, "color": "#2962FF", "style": "dashed", "width": 1.0},
		"plan_entry": {"show": True, "color": "#2962FF", "style": "dashed", "width": 1.0}}}))
	monkeypatch.setattr(settings, "path", lambda: file)
	s = settings.load()
	assert s.line("plan_stop").color == "#FF9800" and s.line("plan_entry").color == "#2962FF"


def test_level_bindings(tmp_path, monkeypatch):
	b = settings.LevelBinding
	assert [settings.binding_label(x) for x in (b(key="shift", button="left"), b(key="ctrl", button="right"),
		b(button="right"), b(key="alt"))] == ["SHIFT+Click", "CTRL+Right click", "Right click", "ALT"]
	assert settings.binding_problem(b(button="left")) and settings.binding_problem(b(key="alt"))
	assert not settings.binding_problem(b(button="right")) and not settings.binding_problem(b(key="f2"))
	file = tmp_path / "settings.json"
	monkeypatch.setattr(settings, "path", lambda: file)
	s = settings.load()
	assert (s.binding("entry").key, s.binding("entry").button) == ("shift", "left")       # the defaults
	s.binding("entry").key, s.binding("entry").button = "", "right"
	settings.save(s)
	assert settings.load().binding("entry") == b(button="right") and settings.load().binding("stop") == b(key="ctrl", button="left")


# -- across versions: an update keeps the file (it is in the user's folder) --------------------------------------

def _use(tmp_path, monkeypatch, data) -> "Path":
	file = tmp_path / "settings.json"
	file.write_bytes(msgspec.json.encode(data))
	monkeypatch.setattr(settings, "path", lambda: file)
	return file


def test_a_newer_versions_file_keeps_what_this_version_does_not_know(tmp_path, monkeypatch):
	"""Back to an older Brackfast (<folder>.old after an update): its first save must not lose the newer settings,
	and must not lower "version" (the newer one would run its old steps again)."""
	file = _use(tmp_path, monkeypatch, {"version": settings.VERSION + 3, "symbol": "NVDA", "gateway_host": "host-1",
		"future_setting": {"a": 1}, "lines": {"bid": {"show": False, "color": "#112233", "style": "solid", "width": 1.0},
		"future_line": {"show": True, "color": "#445566", "style": "solid", "width": 2.0}}})
	s = settings.load()
	assert (s.symbol, s.gateway_host, s.line("bid").color) == ("NVDA", "host-1", "#112233")
	settings.save(s)
	saved = msgspec.json.decode(file.read_bytes())
	assert saved["future_setting"] == {"a": 1} and saved["version"] == settings.VERSION + 3
	assert saved["lines"]["future_line"]["color"] == "#445566"                   # an unknown line kept too
	assert not file.with_name("settings.json.tmp").exists()                       # written through it, then replaced


def test_one_bad_value_costs_only_that_value(tmp_path, monkeypatch):
	"""Before, one value that did not fit gave every setting its default (and the save at start made it final)."""
	_use(tmp_path, monkeypatch, {"symbol": "AAPL", "gateway_host": "host-2", "risk": "a lot", "timeframe": "15m",
		"lines": {"bid": {"color": 7}, "ask": {"show": True, "color": "#ABCDEF", "style": "dotted", "width": 1.5}}})
	s = settings.load()
	assert (s.symbol, s.gateway_host, s.timeframe) == ("AAPL", "host-2", "15m")
	assert s.risk == settings.Settings().risk                                    # only the bad one: its default
	assert s.line("ask").color == "#ABCDEF" and s.line("bid") == settings.LINES["bid"][1]     # the bad line: default


def test_an_unreadable_file_is_kept_aside(tmp_path, monkeypatch):
	file = tmp_path / "settings.json"
	file.write_text("{ not json", encoding="utf-8")
	monkeypatch.setattr(settings, "path", lambda: file)
	assert settings.load() == settings.Settings()
	assert (tmp_path / "settings.unreadable.json").read_text(encoding="utf-8") == "{ not json"


def test_an_older_file_is_copied_before_it_changes(tmp_path, monkeypatch):
	file = _use(tmp_path, monkeypatch, {"version": 2, "symbol": "QQQ"})
	original = file.read_bytes()
	s = settings.load()
	settings.save(s)
	assert (tmp_path / "settings.v2.json").read_bytes() == original              # as the older version left it
	assert msgspec.json.decode(file.read_bytes())["version"] == settings.VERSION and s.symbol == "QQQ"


def test_every_setting_survives_a_save_and_load(tmp_path, monkeypatch):
	file = tmp_path / "settings.json"
	monkeypatch.setattr(settings, "path", lambda: file)
	s = settings.Settings(symbol="TSLA", timeframe="1h", risk=250.0, gateway_host="host-3", session="regular",
		show_day_pl=False, show_position_pl=False, check_updates=False, gateway_port=4200, start_gateway=False, daily_loss_limit=800.0)
	s.line("bid").color = "#010203"
	settings.save(s)
	assert settings.load() == s


def test_brackfast_folder_taken_over_once(tmp_path):
	"""Brackfast's folder (up to the rename to Brackfast Orders): copied, logs and the window layout renamed; once."""
	old = tmp_path / "Brackfast"
	old.mkdir()
	(old / "settings.json").write_text('{"symbol": "NVDA"}', encoding="utf-8")
	(old / "license.json").write_text("{}", encoding="utf-8")
	(old / "brackfast.log").write_text("x", encoding="utf-8")
	(old / "brackfast.ini").write_text("y", encoding="utf-8")
	new = tmp_path / "Brackfast Orders"
	assert settings.take_over_old_folder(new)
	assert {p.name for p in new.iterdir()} == {"settings.json", "license.json", "brackfast-orders.log",
		"brackfast-orders.ini"}
	assert (old / "settings.json").is_file()                       # copied, the old one stays
	(old / "settings.json").write_text('{"symbol": "AAPL"}', encoding="utf-8")
	assert not settings.take_over_old_folder(new)                  # once only
	assert "NVDA" in (new / "settings.json").read_text(encoding="utf-8")
	assert not settings.take_over_old_folder(tmp_path / "x" / "Brackfast Orders")
