"""The IB connector's translation of ibkrio orders and fills into protocol messages (no gateway)."""
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

from ibkrio.models import Order as IBOrder, TradeUpdate

from brackfast_gateway.protocol import Fill, Order

from brackfast_orders.connectors.ib_gateway import IBGatewayConnector

T0 = datetime(2026, 10, 28, 14, 0, tzinfo=timezone.utc)


def ib_order(id, ref, type="limit", status="new", parent=None, client_id=31, **kw):
	return IBOrder(id=id, client_order_id=ref, symbol="SPY", status=status, side=kw.pop("side", "buy"), type=type,
		time_in_force="gtc", created_at=T0, qty=Decimal(1), parent_id=parent, client_id=client_id, **kw)


def connector():
	conn = IBGatewayConnector()
	conn.ibkr = SimpleNamespace(client=SimpleNamespace(client_id=31))
	sent = []
	conn._emit = sent.append
	return conn, sent


def test_bracket_roles_links_and_fills():
	conn, sent = connector()
	conn._publish(ib_order("900", "b1", limit_price=Decimal("600")))
	conn._publish(ib_order("901", "b1.tp", parent="900", side="sell", status="held", limit_price=Decimal("650")))
	conn._publish(ib_order("902", "b1.sl", type="stop", parent="900", side="sell", status="held", stop_price=Decimal("580")))
	orders = {m.id: m for m in sent if isinstance(m, Order)}
	assert orders["b1"].role == "entry" and orders["b1"].leg_ids == ["b1.tp", "b1.sl"]
	assert (orders["b1.tp"].role, orders["b1.tp"].parent_id, orders["b1.tp"].status) == ("take_profit", "b1", "held")
	assert orders["b1.sl"].role == "stop_loss" and orders["b1.sl"].stop_price == 580
	assert conn._ib_id("b1.sl") == "902"

	n = len(sent)
	conn._publish(ib_order("900", "b1", limit_price=Decimal("600")))         # unchanged: nothing sent
	assert len(sent) == n

	filled = ib_order("900", "b1", status="filled", limit_price=Decimal("600"), filled_qty=Decimal(1),
		filled_avg_price=Decimal("599.9"))
	update = TradeUpdate(event="fill", order=filled, timestamp=T0, execution_id="e1", price=Decimal("599.9"), qty=Decimal(1))
	conn._refresh_positions_soon = lambda: None
	conn._on_update(update)
	conn._on_update(update)                                                    # the same execution again
	fills = [m for m in sent if isinstance(m, Fill)]
	assert len(fills) == 1 and fills[0].order_id == "b1" and fills[0].role == "entry" and fills[0].price == 599.9
	conn._publish(ib_order("900", "b1", status="new", limit_price=Decimal("600")))    # late older state: ignored
	assert conn._orders["b1"].status == "filled"


def test_other_clients_orders_are_external():
	conn, sent = connector()
	conn._publish(ib_order("777", "", client_id=0))
	o = sent[-1]
	assert o.id == "777" and o.origin == "external"


def test_bracket_request_entry_types():
	from brackfast_gateway.protocol import SubmitBracket
	from ibkrio.orders import build_orders
	from brackfast_orders.connectors.ib_gateway import bracket_request
	types = []
	for kw in ({}, {"limit_price": 100.0}, {"stop_price": 101.0}, {"stop_price": 101.0, "limit_price": 101.05}):
		cmd = SubmitBracket(id="b1", symbol="spy", side="buy", qty=5, take_profit=110, stop_loss=95, tif="day", **kw)
		parent, tp, sl = build_orders(bracket_request(cmd), "DU1")
		types.append((parent.order_type, parent.lmt_price, parent.aux_price))
		assert (tp.order_ref, sl.order_ref, sl.transmit) == ("b1.tp", "b1.sl", True)
	assert types == [("MKT", None, None), ("LMT", Decimal("100.0"), None), ("STP", None, Decimal("101.0")),
		("STP LMT", Decimal("101.05"), Decimal("101.0"))]


def test_oco_request():
	from brackfast_gateway.protocol import SubmitOco
	from ibkrio.orders import build_orders
	from brackfast_orders.connectors.ib_gateway import oco_request
	req = oco_request(SubmitOco(id="x1", symbol="spy", side="sell", qty=5, take_profit=610, stop_loss=590))
	tp, sl = build_orders(req, "DU1")
	assert (tp.action, tp.order_type, tp.lmt_price, tp.order_ref) == ("SELL", "LMT", Decimal("610"), "x1")
	assert (sl.action, sl.order_type, sl.aux_price, sl.order_ref) == ("SELL", "STP", Decimal("590"), "x1.sl")
	assert tp.oca_group == sl.oca_group == "oca-x1" and tp.oca_type == sl.oca_type == 1
	assert tp.transmit and sl.transmit                  # an OCA group has no parent: each order transmits


def test_oco_roles_links_and_cancel_both():
	import asyncio
	conn, sent = connector()
	conn._publish(ib_order("950", "x1", side="sell", order_class="oco", limit_price=Decimal("610")))
	conn._publish(ib_order("951", "x1.sl", type="stop", side="sell", order_class="oco", stop_price=Decimal("590")))
	conn._publish(ib_order("950", "x1", side="sell", order_class="oco", limit_price=Decimal("611")))
	orders = {m.id: m for m in sent if isinstance(m, Order)}
	assert (orders["x1"].role, orders["x1"].leg_ids) == ("take_profit", ["x1.sl"])
	assert (orders["x1.sl"].role, orders["x1.sl"].parent_id) == ("stop_loss", "x1")
	cancelled = []
	async def cancel_order(ib_id):
		cancelled.append(ib_id)
	conn.ibkr.trading = SimpleNamespace(cancel_order=cancel_order)
	asyncio.run(conn._cancel("x1.sl"))
	assert cancelled == ["951", "950"]
	assert [o.id for o in conn._cancelable("SPY")] == ["x1", "x1.sl"]


def test_flatten_cancels_first_then_closes_every_position():
	import asyncio
	from brackfast_gateway.protocol import Position
	conn, sent = connector()
	conn._publish(ib_order("960", "f1", limit_price=Decimal("600")))
	conn._positions = {"SPY": Position(symbol="SPY", qty=2), "QQQ": Position(symbol="QQQ", qty=-1),
		"IWM": Position(symbol="IWM", qty=0)}
	calls = []

	async def cancel_all_orders():
		calls.append("cancel_all")
		conn._publish(ib_order("960", "f1", status="canceled", limit_price=Decimal("600")))   # IB confirms

	async def close_position(symbol):
		calls.append(f"close {symbol}")
		if symbol == "QQQ":
			raise ValueError("no shares to borrow")

	conn.ibkr.trading = SimpleNamespace(cancel_all_orders=cancel_all_orders, close_position=close_position)
	try:
		asyncio.run(conn._flatten())
	except RuntimeError as exc:
		assert "QQQ: no shares to borrow" in str(exc)
	else:
		raise AssertionError("the failed close is reported")
	assert calls == ["cancel_all", "close SPY", "close QQQ"]                 # a failure does not stop the others


async def test_symbol_search_paced_newest_wins_us_stocks_only():
	import asyncio
	from brackfast_gateway.protocol import SearchSymbols, Symbols
	from ibkrio.models.ib import Contract, SymbolSample
	from brackfast_orders.connectors import ib_gateway

	asked = []

	async def search(pattern):
		asked.append((pattern, asyncio.get_running_loop().time()))
		return [SymbolSample(Contract(con_id=1, symbol="AAPL", sec_type="STK", primary_exchange="NASDAQ", currency="USD"),
				[], "APPLE INC"),
			SymbolSample(Contract(con_id=2, symbol="AAPL", sec_type="STK", primary_exchange="MEXI", currency="MXN"), [], "APPLE"),
			SymbolSample(Contract(con_id=3, symbol="AAPL", sec_type="IND", currency="USD"), [], "an index"),
			SymbolSample(Contract(con_id=4, symbol="BRK B", sec_type="STK", primary_exchange="NYSE", currency="USD"), [],
				"BERKSHIRE HATHAWAY INC-CL B"),
			SymbolSample(Contract(con_id=5, symbol="AA", sec_type="STK", primary_exchange="NYSE", currency="USD"), [], "ALCOA")]

	conn, sent = connector()
	conn.ibkr.contracts = SimpleNamespace(search=search)
	ib_gateway.SEARCH_GAP = 0.2
	try:
		await conn._command(SearchSymbols(request_id=1, query="a"))
		await asyncio.sleep(0.05)
		answers = [m for m in sent if isinstance(m, Symbols)]
		# US stocks only, once per symbol: the symbol starting with it first (shorter first), then IB's order
		assert answers[-1].request_id == 1 and [a.symbol for a in answers[-1].assets] == ["AA", "AAPL", "BRK.B"]
		assert answers[-1].assets[1].name == "APPLE INC" and answers[-1].assets[1].exchange == "NASDAQ"
		for rid, q in ((2, "ap"), (3, "app"), (4, "appl")):       # typed fast: only the newest asked, after the gap
			await conn._command(SearchSymbols(request_id=rid, query=q))
		await asyncio.sleep(0.4)
		answers = [m for m in sent if isinstance(m, Symbols)]
		assert [m.request_id for m in answers] == [1, 4] and [p for p, _ in asked] == ["A", "APPL"]
		assert asked[1][1] - asked[0][1] >= 0.19
		await conn._command(SearchSymbols(request_id=5, query="A "))       # asked before: kept, no search
		await asyncio.sleep(0.05)
		assert len(asked) == 2 and [m.request_id for m in sent if isinstance(m, Symbols)][-1] == 5
	finally:
		ib_gateway.SEARCH_GAP = 1.1


def test_symbol_search_us_listings_and_share_classes_first():
	from ibkrio.models.ib import Contract, SymbolSample
	from brackfast_orders.connectors.ib_gateway import _us_stocks

	def stk(symbol, exchange, name=""):
		return SymbolSample(Contract(symbol=symbol, sec_type="STK", primary_exchange=exchange, currency="USD"), [], name)

	found = _us_stocks([stk("BRKR", "NASDAQ"), stk("BRKY", "LSEETF"), stk("BRK B", "NYSE", "BERKSHIRE HATHAWAY INC-CL B"),
		stk("AAPLUSD", "EBS"), stk("BRK A", "NYSE"), stk("BRKH", "NASDAQ")], "BRK")
	assert [a.symbol for a in found] == ["BRK.B", "BRK.A", "BRKR", "BRKH"]      # London's ETF, EBS' token left out


def test_history_requests_at_once_by_port():
	"""IB Gateway answers several history requests at a time, TWS (its own ports) one."""
	from ibkrio import IBKR
	from brackfast_orders.connectors.ib_gateway import HISTORY_AT_ONCE, history_at_once
	assert history_at_once(4002) == history_at_once(4001) == HISTORY_AT_ONCE > 1
	assert history_at_once(7497) == history_at_once(7496) == 1
	conn = IBGatewayConnector(port=4002)
	assert IBKR(conn.config, history_at_once=history_at_once(conn.config.port)).data.max_concurrent == HISTORY_AT_ONCE
	assert IBKR(conn.config).data.max_concurrent == 1


class _FakeData:
	"""ibkrio's get_stock_bars over made-up 5m bars: the newest ``limit`` within start .. end, oldest first."""
	def __init__(self, bars):
		self.bars, self.asked, self.error, self.rth = bars, [], None, []

	async def get_stock_bars(self, params, **_kw):
		self.asked.append((params.start, params.end, params.limit))
		self.rth.append(params.rth)
		if self.error:
			raise self.error
		rows = [b for b in self.bars if params.start <= b.timestamp <= params.end]
		return {params.symbols[0]: rows[-params.limit:]}


def _history_connector(tmp_path, bar_cache="here"):
	from datetime import timedelta
	from brackfast_gateway.barcache import BarCache
	from brackfast_orders.connectors import ib_gateway
	now = ib_gateway._now().replace(second=0, microsecond=0)
	now -= timedelta(minutes=now.minute % 5)
	bars = [SimpleNamespace(timestamp=now - timedelta(minutes=5 * i), open=100.0 + i, high=101.0 + i, low=99.0 + i,
		close=100.5 + i, volume=1000.0) for i in range(3000, -1, -1)]
	cache = BarCache(tmp_path, clock=lambda: ib_gateway._now() - ib_gateway.CACHE_SETTLE) if bar_cache == "here" else bar_cache
	conn = IBGatewayConnector(bar_cache=cache)
	data = _FakeData(bars)
	conn.ibkr = SimpleNamespace(client=SimpleNamespace(client_id=31), data=data)

	async def name(_symbol):
		return "Test Inc"
	conn._name = name
	return conn, data, bars


async def test_history_comes_from_the_bar_cache_the_second_time(tmp_path):
	from datetime import timedelta
	from brackfast_gateway.protocol import GetBars
	conn, data, bars = _history_connector(tmp_path)
	first = await conn._bars(GetBars(request_id=1, symbol="spy", timeframe="5m", limit=500))
	assert [b.ts for b in first.bars] == [b.timestamp for b in bars[-500:]] and first.name == "Test Inc"
	assert len(data.asked) == 1
	# an older page: asked once, then from the file, the same bars
	end = first.bars[0].ts - timedelta(seconds=1)
	older = await conn._bars(GetBars(request_id=2, symbol="SPY", timeframe="5m", limit=1500, end=end))
	asked = len(data.asked)
	again = await conn._bars(GetBars(request_id=3, symbol="SPY", timeframe="5m", limit=1500, end=end))
	assert len(older.bars) == 1500 and older.bars[-1].ts < first.bars[0].ts
	assert again.bars == older.bars and len(data.asked) == asked
	# the first page again: IB is asked only for the newest bars, not kept yet (the last 45 minutes and the bar forming)
	data.asked.clear()
	newest = await conn._bars(GetBars(request_id=4, symbol="SPY", timeframe="5m", limit=500))
	assert newest.bars == first.bars and len(data.asked) == 1
	lo, hi, _n = data.asked[0]
	assert hi - lo < timedelta(hours=2)
	conn.bar_cache.close()


async def test_history_errors_and_a_broken_cache(tmp_path):
	from brackfast_gateway.barcache import BarCache
	from brackfast_gateway.protocol import GetBars
	# IB's own error: its text, and IB is not asked a second time
	conn, data, bars = _history_connector(tmp_path)
	data.error = RuntimeError("No market data permissions")
	out = await conn._bars(GetBars(request_id=1, symbol="SPY", timeframe="5m", limit=500))
	assert out.bars == [] and "permissions" in out.text and len(data.asked) == 1
	conn.bar_cache.close()
	# a cache that cannot be used (its folder is a file): the bars come from IB all the same
	blocked = tmp_path / "file"
	blocked.write_text("x")
	conn, data, bars = _history_connector(tmp_path, BarCache(blocked))
	out = await conn._bars(GetBars(request_id=2, symbol="SPY", timeframe="5m", limit=500))
	assert len(out.bars) == 500 and not out.text
	# no cache at all
	conn, data, bars = _history_connector(tmp_path, None)
	out = await conn._bars(GetBars(request_id=3, symbol="SPY", timeframe="5m", limit=500))
	assert len(out.bars) == 500 and len(data.asked) == 1


async def test_no_history_request_before_1980():
	"""IB answers a request ending before 1980 with an error ("Invalid end time"): none is sent, there are no bars."""
	from ibkrio.market_data import MarketDataClient
	from ibkrio.models import BarsParams

	class Contracts:
		async def contract(self, symbol):
			return SimpleNamespace(sec_type="STK")
	data = MarketDataClient(None, Contracts())
	asked = []

	async def history(contract, end, span, size, what, rth):
		asked.append((end, span))
		return SimpleNamespace(bars=[])
	data._history = history
	early = BarsParams(symbols=["MMM"], timeframe="1Day", start=datetime(1973, 1, 1, tzinfo=timezone.utc),
		end=datetime(1979, 6, 1, tzinfo=timezone.utc), limit=1500, feed=None)
	assert await data.get_stock_bars(early) == {"MMM": []} and asked == []
	across = BarsParams(symbols=["MMM"], timeframe="1Day", start=datetime(1973, 1, 1, tzinfo=timezone.utc),
		end=datetime(1983, 6, 1, tzinfo=timezone.utc), limit=1500, feed=None)
	await data.get_stock_bars(across)
	assert asked and all(end - span >= datetime(1980, 1, 1, tzinfo=timezone.utc) for end, span in asked)


async def test_daily_pages_go_on_from_the_oldest_bar_that_came():
	"""IB gives no daily bars across 1996-12-10 in one request: the bars before it are asked from there, no hole."""
	from datetime import timedelta
	from ibkrio.market_data import MarketDataClient
	from ibkrio.models import BarsParams

	class Contracts:
		async def contract(self, symbol):
			return SimpleNamespace(sec_type="STK")
	wall = datetime(1996, 12, 10, 5, tzinfo=timezone.utc)      # (the day's bar: New York's midnight)
	days = [datetime(1990, 1, 1, 5, tzinfo=timezone.utc) + timedelta(days=i) for i in range(4000)]
	data = MarketDataClient(None, Contracts())
	asked = []

	async def history(contract, end, span, size, what, rth):
		asked.append(end)
		lo = max(end - span, wall) if end > wall else end - span      # nothing across the wall
		return SimpleNamespace(bars=[SimpleNamespace(date=d.strftime("%Y%m%d"), open=1.0, high=2.0, low=0.5, close=1.5,
			volume=10, count=1, wap=1.2) for d in days if lo <= d <= end])
	data._history = history
	start, end = datetime(1994, 6, 1, tzinfo=timezone.utc), datetime(2000, 6, 1, tzinfo=timezone.utc)
	out = (await data.get_stock_bars(BarsParams(symbols=["MMM"], timeframe="1Day", start=start, end=end, feed=None)))["MMM"]
	got = [b.timestamp.date() for b in out]
	assert len(asked) >= 2 and len(got) == len(set(got))
	assert got == [d.date() for d in days if start <= d <= end]


async def test_fewer_intraday_bars_are_checked_before_the_cache_keeps_them(tmp_path):
	"""IB answering with less than it has: the time before the oldest bar is asked too, the cache has no hole."""
	from brackfast_gateway.protocol import GetBars
	conn, data, bars = _history_connector(tmp_path)
	inner = data.get_stock_bars
	wall = bars[-200].timestamp

	async def short(params, **kw):
		out = await inner(params, **kw)
		if params.end > wall:                            # nothing across the wall in one answer
			out = {s: [b for b in rows if b.timestamp >= wall] for s, rows in out.items()}
		return out
	data.get_stock_bars = short
	first = await conn._bars(GetBars(request_id=1, symbol="SPY", timeframe="5m", limit=500))
	assert [b.ts for b in first.bars] == [b.timestamp for b in bars[-500:]] and len(data.asked) == 2
	again = await conn._bars(GetBars(request_id=2, symbol="SPY", timeframe="5m", limit=500))
	assert again.bars == first.bars
	conn.bar_cache.close()


async def test_daily_bars_of_the_regular_session_and_kept_apart(tmp_path):
	"""Bars of a day or longer from IB's regular session (useRTH), as Alpaca's: IB's daily bar of all hours runs 4:00 -
	20:00 and moves a screen's gap; intraday bars of all hours. In the cache the regular ones under "1D rth": daily
	bars of all hours kept before are not read again."""
	from datetime import timedelta
	from brackfast_gateway.protocol import BarData, GetBars
	from brackfast_orders.connectors import ib_gateway
	assert ib_gateway.regular_only(timedelta(days=1)) and ib_gateway.regular_only(timedelta(days=7))
	assert not ib_gateway.regular_only(timedelta(hours=1))
	conn, data, bars = _history_connector(tmp_path)
	await conn._bars(GetBars(request_id=1, symbol="SPY", timeframe="5m", limit=10))
	assert data.rth == [False]
	# daily bars of all hours in the cache from before: not used, IB is asked for the regular session's
	cache = conn.bar_cache
	day = bars[-1].timestamp.replace(hour=5, minute=0) - timedelta(days=30)
	old = [BarData(day + timedelta(days=k), 1.0, 1.0, 1.0, 1.0, 1.0) for k in range(20)]
	await cache.get("ib", "SPY", "1D", timedelta(days=1), old[0].ts, old[-1].ts, 20, lambda lo, hi, n: _old(old, n))
	data.rth.clear()
	data.bars = [SimpleNamespace(timestamp=b.ts, open=2.0, high=2.0, low=2.0, close=2.0, volume=2.0) for b in old]
	out = await conn._bars(GetBars(request_id=2, symbol="SPY", timeframe="1D", start=old[0].ts, end=old[-1].ts, limit=20))
	assert data.rth and all(data.rth) and out.bars and {b.close for b in out.bars} == {2.0}
	conn.bar_cache.close()


async def _old(rows, n):
	return list(reversed(rows))[:n]
