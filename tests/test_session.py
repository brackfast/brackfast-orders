import asyncio
from datetime import datetime, timedelta, timezone

from brackfast_gateway.protocol import (
	Bar, BarData, Bars, GetBars, Order, Position, Quote, Reply, Status, Subscribe, Unsubscribe, Welcome,
)

from brackfast_orders.connectors.base import Connector
from brackfast_orders.series import bucket
from brackfast_orders.session import Session


class FakeConnector(Connector):
	def __init__(self):
		super().__init__("fake://")
		self.sent = []
		self.on_message = self.on_state = None
		self.stopped = asyncio.Event()

	async def run(self, on_message, on_state):
		self.on_message, self.on_state = on_message, on_state
		await self.stopped.wait()

	def send(self, command):
		if not self.connected:
			return False
		self.sent.append(command)
		return True

	async def stop(self):
		self.stopped.set()

	def connect(self):
		self.connected = True
		self.on_state(True, "connected")
		self.on_message(Welcome(protocol=1, gateway="fake", broker="alpaca", environment="paper", account="PA1"))
		self.on_message(Status(state="ready", trading_connected=True))


async def started():
	conn = FakeConnector()
	session = Session(conn)
	task = asyncio.create_task(session.run())
	await asyncio.sleep(0)
	return conn, session, task


async def test_series_requested_on_connect_and_filled():
	conn, session, task = await started()
	series = session.open_series("SPY", "5m")       # before the connection: requested once connected
	await asyncio.sleep(0)
	conn.connect()
	await asyncio.sleep(0)
	assert any(isinstance(c, Subscribe) and c.symbols == ["SPY"] for c in conn.sent)
	req = next(c for c in conn.sent if isinstance(c, GetBars))
	now = datetime.now(timezone.utc)
	t = bucket(now, "5m") - timedelta(minutes=5)          # the history's last bar: the previous 5 minutes
	conn.on_message(Bars(request_id=req.request_id, symbol="SPY", timeframe="5m", bars=[BarData(t, 1, 2, 0.5, 1.5, 10)],
		name="SPDR S&P 500 ETF Trust"))
	assert series.loaded and series.last_close == 1.5 and series.name == "SPDR S&P 500 ETF Trust"
	await asyncio.sleep(0)                                              # sent through the loop
	more = [c for c in conn.sent if isinstance(c, GetBars)][-1]          # the rest, before the first bar
	assert more.request_id != req.request_id and more.end is not None and more.end < t and more.limit > req.limit
	conn.on_message(Bar(symbol="SPY", ts=t + timedelta(minutes=10), open=2, high=2, low=2, close=2, volume=1))    # a later bucket
	assert len(series.rows) == 2
	assert session.ready and session.environment == "paper"

	session.close_series("SPY", "5m")
	await asyncio.sleep(0)
	assert isinstance(conn.sent[-1], Unsubscribe)
	await conn.stop()
	await task


async def test_state_cleared_on_disconnect():
	conn, session, task = await started()
	conn.connect()
	conn.on_message(Order(id="o1", symbol="SPY", side="buy", type="limit", qty=1, status="open", limit_price=1))
	conn.on_message(Position(symbol="SPY", qty=5, avg_price=500))
	conn.on_message(Quote(symbol="SPY", ts=datetime.now(timezone.utc), bid=499, bid_size=1, ask=501, ask_size=1))
	assert session.working_orders("SPY") and session.price("SPY", "buy") == 501
	conn.on_message(Position(symbol="SPY", qty=0))
	assert "SPY" not in session.positions
	conn.on_message(Reply(command="submit_bracket", id="x", ok=False, text="no"))
	assert any("refused" in line.text for line in session.log)
	conn.connected = False
	conn.on_state(False, "gone")
	assert not session.orders and not session.ready and session.environment == ""
	await conn.stop()
	await task


async def test_rejections_of_sent_orders_are_alerts():
	from brackfast_gateway.protocol import SubmitOco
	conn, session, task = await started()
	conn.connect()
	session.send(SubmitOco(id="x9", symbol="SPY", side="sell", qty=5, take_profit=510, stop_loss=490))
	conn.on_message(Order(id="old", symbol="SPY", side="buy", type="limit", qty=1, status="rejected", reason="old one"))
	conn.on_message(Reply(command="submit_oco", id="x9", ok=False, text="insufficient qty available"))
	conn.on_message(Order(id="x9", symbol="SPY", side="sell", type="limit", qty=5, status="rejected", role="take_profit",
		reason="insufficient qty available"))
	conn.on_message(Order(id="x9.sl", symbol="SPY", side="sell", type="stop", qty=5, status="rejected", role="stop_loss",
		reason="entry rejected"))
	assert list(session.alerts) == ["x9"] and "insufficient qty available" in session.alerts["x9"]
	assert sum("rejected" in line.text or "refused" in line.text for line in session.log) == 4    # all in the log
	await conn.stop()
	await task


async def test_late_rejection_reason_replaces_no_reason():
	"""IB: the rejected status first, its reason a moment later; the legs' ParentCancel does not replace it."""
	from brackfast_gateway.protocol import SubmitBracket
	conn, session, task = await started()
	conn.connect()
	session.send(SubmitBracket(id="b7", symbol="AAPL", side="buy", qty=10, take_profit=360, stop_loss=340, limit_price=350))
	mk = lambda id, role, reason="": Order(id=id, symbol="AAPL", side="buy" if role == "entry" else "sell", type="limit",
		qty=10, status="rejected", role=role, reason=reason)
	for o in (mk("b7", "entry"), mk("b7.tp", "take_profit"), mk("b7.sl", "stop_loss")):
		conn.on_message(o)
	assert session.alerts["b7"].endswith("no reason given")
	conn.on_message(mk("b7", "entry", "Order rejected - reason:Your Available Funds are in sufficient to cover the <br>margin"))
	conn.on_message(mk("b7.tp", "take_profit", "ParentCancel"))
	assert session.alerts["b7"].endswith("Your Available Funds are in sufficient to cover the margin")
	await conn.stop()
	await task


async def test_switch_runs_the_new_connector_and_drops_the_old_ones_messages():
	old, session, task = await started()
	session.open_series("SPY", "5m")
	old.connect()
	await asyncio.sleep(0)
	assert session.connected and session.environment == "paper"
	new = FakeConnector()
	session.switch(new)                                  # Settings -> Connection: another gateway
	assert not session.connected and session.welcome is None and session.orders == {}
	for _ in range(3):
		await asyncio.sleep(0)
	assert old.stopped.is_set() and new.on_message is not None
	old.on_message(Position(symbol="SPY", qty=1, avg_price=1.0))    # late, from the replaced gateway: dropped
	assert session.positions == {}
	new.connect()
	await asyncio.sleep(0)
	assert session.connected and any(isinstance(c, GetBars) and c.symbol == "SPY" for c in new.sent)
	session.stop()
	await asyncio.wait_for(task, 1)                      # stop ends the run (the new connector, not a switch)


async def test_daily_loss_limit_blocks_opening_for_the_day():
	from datetime import date
	from brackfast_gateway.protocol import Account, ClosePosition, SubmitBracket
	conn, session, task = await started()
	conn.connect()
	await asyncio.sleep(0)
	session.daily_loss_limit = 500
	bracket = SubmitBracket(id="b1", symbol="SPY", side="buy", qty=1, limit_price=600, take_profit=610, stop_loss=595)
	conn.on_message(Account(account="PA1", equity=99_600, last_equity=100_000))      # -400: under the limit
	assert session.day_pl == -400 and session.open_blocked == ""
	conn.on_message(Account(account="PA1", equity=99_400, last_equity=100_000))      # -600: reached
	assert "Daily loss limit 500" in session.open_blocked
	conn.on_message(Account(account="PA1", equity=100_200, last_equity=100_000))     # back up: still blocked today
	assert session.loss_blocked()
	session.send(bracket)
	session.send(ClosePosition(symbol="SPY"))                                         # exits always go
	await asyncio.sleep(0)
	assert [type(c).__name__ for c in conn.sent if not isinstance(c, (GetBars, Subscribe))] == ["ClosePosition"]
	assert "not sent" in session.alerts["b1"]
	tomorrow = date.fromordinal(session._loss_hit[0].toordinal() + 1)
	assert session.loss_blocked(tomorrow) == ""                                     # the next New York day
	session.daily_loss_limit = 1000                                                  # a new limit: looked at anew
	assert session.loss_blocked() == ""
	session.daily_loss_limit = 0
	conn.on_message(Account(account="PA1", equity=50_000, last_equity=100_000))
	assert session.loss_blocked() == ""                                              # off
	await conn.stop()
	await task


async def test_day_pl_unknown_without_previous_close():
	from brackfast_gateway.protocol import Account
	conn, session, task = await started()
	conn.connect()
	await asyncio.sleep(0)
	session.daily_loss_limit = 100
	conn.on_message(Account(account="PA1", equity=1_000))
	assert session.day_pl is None and session.loss_blocked() == ""
	await conn.stop()
	await task


async def test_a_live_account_is_refused():
	"""Paper accounts only, in every build: a live account's Welcome is refused; nothing of it is kept, nothing
	sent. A paper account's Welcome after it works as always."""
	from brackfast_gateway.protocol import Account, CancelOrder, SubmitBracket
	conn = FakeConnector()
	session = Session(conn)
	task = asyncio.create_task(session.run())
	await asyncio.sleep(0)
	session.open_series("SPY", "5m")
	conn.connected = True
	conn.on_state(True, "connected")
	conn.on_message(Welcome(protocol=1, gateway="fake", broker="alpaca", environment="live", account="1A"))
	conn.on_message(Status(state="ready", trading_connected=True))
	conn.on_message(Account(account="1A", equity=10_000, last_equity=10_000))
	conn.on_message(Position(symbol="SPY", qty=10, avg_price=600))
	assert "paper accounts only" in session.refused and session.status is not None
	assert session.account is None and not session.positions
	await asyncio.sleep(0)                          # the chart's requests from before the Welcome: sent (answers dropped)
	sent_before = len(conn.sent)
	session.send(SubmitBracket(id="b1", symbol="SPY", side="buy", qty=1, limit_price=600, take_profit=610, stop_loss=595))
	session.send(CancelOrder(id="x"))
	await asyncio.sleep(0)
	assert len(conn.sent) == sent_before and "paper accounts only" in session.alerts["b1"]
	assert not any(isinstance(c, GetBars) for c in conn.sent[sent_before:])
	conn.on_message(Welcome(protocol=1, gateway="fake", broker="alpaca", environment="paper", account="PA1"))
	await asyncio.sleep(0)
	assert session.refused == "" and session.environment == "paper"
	assert any(isinstance(c, GetBars) for c in conn.sent[sent_before:])                  # the history again
	conn.on_message(Account(account="PA1", equity=10_000, last_equity=10_000))
	session.send(CancelOrder(id="y"))
	await asyncio.sleep(0)
	assert session.account is not None and isinstance(conn.sent[-1], CancelOrder)
	await conn.stop()
	await task


async def test_charts_cleared_when_the_connection_is_lost():
	"""A lost gateway clears the charts' bars (they would stand still); the Welcome after the reconnect requests the
	history again."""
	conn, session, task = await started()
	series = session.open_series("SPY", "5m")
	conn.connect()
	await asyncio.sleep(0)
	req = [c for c in conn.sent if isinstance(c, GetBars)][-1]
	t = bucket(datetime.now(timezone.utc), "5m") - timedelta(minutes=5)
	conn.on_message(Bars(request_id=req.request_id, symbol="SPY", timeframe="5m", bars=[BarData(t, 1, 2, 0.5, 1.5, 10)]))
	assert series.loaded and len(series.rows) == 1
	conn.connected = False
	conn.on_state(False, "disconnected from fake://")
	assert not series.loaded and series.rows == [] and session.connection_text.startswith("disconnected")
	conn.on_message(Bars(request_id=req.request_id, symbol="SPY", timeframe="5m", bars=[BarData(t, 9, 9, 9, 9, 9)]))
	assert series.rows == []                                    # a late answer of before: dropped
	n = len([c for c in conn.sent if isinstance(c, GetBars)])
	conn.connect()
	await asyncio.sleep(0)
	assert len([c for c in conn.sent if isinstance(c, GetBars)]) > n        # requested again
	await conn.stop()
	await task


async def test_assets_asked_once_per_connection_and_searched():
	from brackfast_gateway.protocol import AssetData, Assets, GetAssets
	conn, session, task = await started()
	conn.connect()                                  # a Welcome without "assets": not asked
	session.want_assets()
	await asyncio.sleep(0)
	assert not any(isinstance(c, GetAssets) for c in conn.sent) and not session.assets_loading
	conn.on_message(Welcome(protocol=3, gateway="fake", broker="alpaca", environment="paper", account="PA1",
		features=["assets"]))
	session.want_assets()
	session.want_assets()
	await asyncio.sleep(0)
	asked = [c for c in conn.sent if isinstance(c, GetAssets)]
	assert len(asked) == 1 and session.assets_loading
	conn.on_message(Assets(request_id=asked[0].request_id, assets=[AssetData("AAPL", "Apple Inc."),
		AssetData("A", "Agilent Technologies"), AssetData("PINE", "Alpine Income Property Trust")]))
	assert not session.assets_loading
	assert [a.symbol for a in session.search_assets("a")] == ["A", "AAPL"]
	assert [a.symbol for a in session.search_assets("apple")] == ["AAPL"]
	assert [a.symbol for a in session.search_assets("PINE")] == ["PINE"]
	other = FakeConnector()
	session.switch(other)                           # another gateway: its own market
	assert session.assets is None
	await asyncio.sleep(0)
	await other.stop()
	await asyncio.wait_for(task, 5)


async def test_symbol_search_asked_after_a_pause_and_kept():
	from brackfast_gateway.protocol import AssetData, GetAssets, SearchSymbols, Symbols
	from brackfast_orders import session as session_mod
	conn, session, task = await started()
	conn.connect()
	conn.on_message(Welcome(protocol=3, gateway="IB", broker="ibkr", environment="paper", account="DU1",
		features=["symbol_search"]))
	session_mod.SEARCH_PAUSE = 0.05
	try:
		session.want_assets()                               # the search instead: no list asked
		assert session.has_symbol_search and session.search_assets("a") == [] and session.list_waiting("a")
		await asyncio.sleep(0.06)
		session.search_assets("ap")                         # typed on: its own pause first
		await asyncio.sleep(0)
		assert not any(isinstance(c, SearchSymbols) for c in conn.sent)
		await asyncio.sleep(0.06)
		session.search_assets("ap")
		await asyncio.sleep(0)
		sent = [c for c in conn.sent if isinstance(c, SearchSymbols)]
		assert [c.query for c in sent] == ["AP"] and not any(isinstance(c, GetAssets) for c in conn.sent)
		conn.on_message(Symbols(request_id=sent[0].request_id, query="AP", assets=[AssetData("APP", "AppLovin"),
			AssetData("AAPL", "Apple Inc.")]))
		assert [a.symbol for a in session.search_assets("ap")] == ["APP", "AAPL"] and session.list_waiting("ap") == ""
		# typing on: the last answer filtered until the next one is there
		assert [a.symbol for a in session.search_assets("apple")] == ["AAPL"]
		assert session.list_waiting("apple") == "searching ..."
	finally:
		session_mod.SEARCH_PAUSE = 0.15
	await conn.stop()
	await asyncio.wait_for(task, 5)


async def test_watch_and_charts_share_one_subscription_per_symbol():
	conn, session, task = await started()
	conn.connect()
	await asyncio.sleep(0)

	def subs():
		return [(type(c).__name__, c.symbols) for c in conn.sent if isinstance(c, (Subscribe, Unsubscribe))]

	session.open_series("SPY", "5m")
	session.watch({"SPY", "QQQ"})                   # SPY has a chart: only QQQ subscribed
	await asyncio.sleep(0)
	assert subs() == [("Subscribe", ["SPY"]), ("Subscribe", ["QQQ"])]
	session.close_series("SPY", "5m")               # watched: kept
	session.watch({"SPY"})                          # QQQ no longer: unsubscribed
	await asyncio.sleep(0)
	assert subs()[2:] == [("Unsubscribe", ["QQQ"])]
	session.watch(set())                            # SPY: neither chart nor watch any more
	await asyncio.sleep(0)
	assert subs()[3:] == [("Unsubscribe", ["SPY"])]
	await conn.stop()
	await task


async def test_a_refused_move_is_noted_for_the_chart():
	conn, session, task = await started()
	conn.connect()
	conn.on_message(Reply(command="replace_order", id="b1", ok=False, text="stop_loss.stop_price must be <= base_price - 0.01"))
	conn.on_message(Reply(command="cancel_order", id="b2", ok=False, text="x"))
	assert "b1" in session.refused_moves and "b2" not in session.refused_moves
	await conn.stop()
	await task
