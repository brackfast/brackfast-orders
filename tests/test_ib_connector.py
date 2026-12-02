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
