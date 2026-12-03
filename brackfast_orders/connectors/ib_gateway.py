"""Connector to Interactive Brokers' IB Gateway (or TWS), through ibkrio (TWS API socket protocol).

IB Gateway speaks IB's own protocol, so this connector is a small gateway of its own, inside
Brackfast: it turns ibkrio's orders, fills, account, positions, bars and quotes into protocol
messages and the protocol's commands into ibkrio calls. Host, port and client id come from the settings (no
config file); IB Gateway / TWS does the login, which decides paper or live. Market data type "delayed": live
where the account has a subscription, else 15 minutes delayed.

Order ids: Brackfast's ids travel as IB's order reference; ibkrio names the legs of a bracket
``<id>.tp`` / ``<id>.sl``, as the protocol does. Orders of other clients / TWS keep their order
reference, else IB's permanent id. Only the client that placed an order may change or cancel it
(IB's rule): orders placed elsewhere are shown, but read-only for IB.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import msgspec

from brackfast_gateway.protocol import (
	FINAL, NEWS_MAX, PROTOCOL_VERSION, Account, AssetData, Bar, BarData, Bars, CancelAll, CancelOrder, ClosePosition,
	Event, Fill, FlattenAll, GetBars, GetNews, News, NewsItem, Order, Position, Quote, ReplaceOrder, Reply, SearchSymbols, Status, SubmitBracket, SubmitOco,
	SubmitOrder, Subscribe, Symbols, Unsubscribe, Welcome,
)
from ibkrio import IBKR
from ibkrio.config import MARKET_DATA_TYPES, IBKRConfig
from ibkrio.contracts import US_PRIMARY, symbol_of
from ibkrio.models import (
	Bar as IBBar, BarsParams, FormingBar, GetOrdersParams, OrderClass, OrderRequest, OrderType, QueryOrderStatus,
	Quote as IBQuote, ReplaceOrderRequest, StopLoss, StreamDisconnected, TakeProfit, TradeUpdate,
)
from ibkrio.models.stream import Error as IBStreamError

from .base import Connector, OnMessage, OnState

log = logging.getLogger("brackfast_orders.ib")

STATUS = {
	"new": "open", "accepted": "open", "pending_new": "pending", "accepted_for_bidding": "open",
	"pending_cancel": "open", "pending_replace": "open", "calculated": "open", "stopped": "open",
	"suspended": "open", "held": "held", "partially_filled": "partially_filled", "filled": "filled",
	"canceled": "canceled", "expired": "expired", "done_for_day": "expired", "rejected": "rejected",
	"replaced": "canceled",
}
TIMEFRAMES = {"1m": "1Min", "2m": "2Min", "5m": "5Min", "15m": "15Min", "30m": "30Min", "1h": "1Hour",
	"1D": "1Day", "1W": "1Week", "1M": "1Month"}
PNL_WAIT = 5.0                                   # s after connecting for IB's day P/L before the account is sent again
SEARCH_GAP = 1.1                                # s between IB's symbol searches (IB allows about one a second)
SEARCH_KEEP = 200                                # searches' answers kept (Backspace, typing the same again)
STEP = {"1m": 60, "2m": 120, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "1D": 86400, "1W": 604800,
	"1M": 2678400}


HISTORY_AT_ONCE = 6                             # history requests open at a time on IB Gateway (IB allows 50)
TWS_PORTS = (7496, 7497)                        # TWS's own ports: it answers history requests one after the other


def history_at_once(port: int) -> int:
	"""How many history requests may be open at a time: several on IB Gateway, one on TWS (told by its port: the
	API does not say which of the two answers)."""
	return 1 if port in TWS_PORTS else HISTORY_AT_ONCE


CACHE_SOURCE = "ib"                             # the bar cache's file for IB's history (ib.sqlite)
CACHE_SETTLE = timedelta(minutes=30)            # bars newer than this (and the cache's own 15 min) are always asked from
                                                # IB: an account without live data has its history later too
CACHE_ALIGNED = timedelta(minutes=30)           # IB's bars up to this length start at multiples of it (UTC)
CACHE_RTH = " rth"                               # after the cache's timeframe of bars of the regular session only


def regular_only(step: timedelta) -> bool:
	"""Whether bars of this length are of the regular session only (IB's useRTH; 2026-12-02): a day or longer, as
	Alpaca's and the charts' daily bars (open at 9:30, close at 16:00; a screen's gap is against that close). IB's
	daily bars outside RTH run 4:00 - 20:00: another open and close. Intraday bars: all hours, the session is the
	client's choice."""
	return step >= timedelta(days=1)


def _now() -> datetime:
	return datetime.now(timezone.utc)


def _f(x: Any) -> float | None:
	return None if x is None else float(x)


def _dec(x: float | None) -> Decimal | None:
	return None if x is None else Decimal(str(x))


def bracket_request(cmd: SubmitBracket) -> OrderRequest:
	"""ibkrio's bracket for a SubmitBracket. The entry: market, limit, stop (stop_price) or stop limit (both)."""
	if cmd.stop_price is None:
		kind = OrderType.MARKET if cmd.limit_price is None else OrderType.LIMIT
	else:
		kind = OrderType.STOP if cmd.limit_price is None else OrderType.STOP_LIMIT
	return OrderRequest(symbol=cmd.symbol.upper(), side=cmd.side, type=kind, time_in_force=cmd.tif, qty=_dec(cmd.qty),
		limit_price=_dec(cmd.limit_price), stop_price=_dec(cmd.stop_price), client_order_id=cmd.id,
		order_class=OrderClass.BRACKET, take_profit=TakeProfit(limit_price=_dec(cmd.take_profit)),
		stop_loss=StopLoss(stop_price=_dec(cmd.stop_loss), limit_price=_dec(cmd.stop_loss_limit)))


def oco_request(cmd: SubmitOco) -> OrderRequest:
	"""ibkrio's OCO for a SubmitOco: take profit (order reference ``id``) and stop loss (``id.sl``) in one OCA
	group, the exits' side."""
	return OrderRequest(symbol=cmd.symbol.upper(), side=cmd.side, type=OrderType.LIMIT, time_in_force=cmd.tif,
		qty=_dec(cmd.qty), client_order_id=cmd.id, order_class=OrderClass.OCO,
		take_profit=TakeProfit(limit_price=_dec(cmd.take_profit)),
		stop_loss=StopLoss(stop_price=_dec(cmd.stop_loss), limit_price=_dec(cmd.stop_loss_limit)))


class IBGatewayConnector(Connector):
	kind = "ib-gateway"

	def __init__(self, host: str = "127.0.0.1", port: int = 4002, client_id: int = 31, *, refresh: float = 5.0,
			quote_interval: float = 0.1, bar_cache: Any = True) -> None:
		super().__init__(f"{host}:{port}")
		# history kept on disk (the gateway's BarCache, in its folder, file "ib"): IB is asked only for what is
		# missing. True: that one, made at the first request; None / False: none; or a BarCache
		self.bar_cache = bar_cache
		self.config = IBKRConfig(path=Path(), host=host, port=port, client_id=client_id,
			market_data_type=MARKET_DATA_TYPES["delayed"])
		self.client = "brackfast-orders"
		self.refresh = refresh
		self.quote_interval = quote_interval
		self.ibkr: IBKR | None = None
		self._emit: OnMessage = lambda m: None
		self._state: OnState = lambda c, t: None
		self._closing = asyncio.Event()
		self._ib_ids: dict[str, str] = {}        # protocol id -> ibkrio order id (IB permanent id)
		self._proto_ids: dict[str, str] = {}     # ibkrio order id -> protocol id
		self._orders: dict[str, Order] = {}      # protocol id -> the last Order sent
		self._executions: set[str] = set()
		self._positions: dict[str, Position] = {}
		self._account: Account | None = None
		self._quotes: dict[str, IBQuote] = {}
		self._subs: dict[str, int] = {}          # symbol -> subscriptions (the session sends one per symbol)
		self._tasks: set[asyncio.Task] = set()
		self._positions_soon: asyncio.TimerHandle | None = None
		self._search_wanted: SearchSymbols | None = None    # the newest symbol search not yet answered
		self._search_task: asyncio.Task | None = None
		self._search_at = -SEARCH_GAP                       # (loop time) the last search sent to IB
		self._searched: dict[str, list[AssetData]] = {}     # query -> IB's US stocks for it

	# -- lifecycle ----------------------------------------------------------------------

	async def run(self, on_message: OnMessage, on_state: OnState) -> None:
		self._emit, self._state = on_message, on_state
		self.ibkr = ibkr = IBKR(self.config, history_at_once=history_at_once(self.config.port))
		ibkr.client.add_listener(self._on_client)
		ibkr.orders.on_trade_update(self._on_update)
		ibkr.stocks.on(IBQuote, self._on_quote)
		ibkr.stocks.on(IBBar, self._on_bar)
		ibkr.stocks.on(FormingBar, self._on_bar)
		ibkr.stocks.on(IBStreamError, lambda e: self._event("warning", f"{e.symbol or ''} market data: {e.msg} ({e.code})"))
		backoff = 1.0
		while not self._closing.is_set():
			try:
				await ibkr.open()
				break
			except Exception as exc:
				on_state(False, f"cannot reach IB Gateway at {ibkr.client.url}: {exc}")
				try:
					await asyncio.wait_for(self._closing.wait(), backoff)
				except TimeoutError:
					pass
				backoff = min(backoff * 2, 10.0)
		if self._closing.is_set():
			return
		# ibkrio reconnects by itself and subscribes its streams again; the orders stream's ready
		# event (again) then brings the state to the session
		await ibkr.orders.start()
		await ibkr.stocks.start()
		await self._snapshot()
		ibkr.orders.on_ready(lambda _m: None if self.connected else self._spawn(self._snapshot()))
		loops = [self._spawn(self._refresh_loop()), self._spawn(self._quote_loop())]
		await self._closing.wait()
		for task in loops:
			task.cancel()
		await ibkr.close()
		if self.bar_cache not in (None, False, True):
			self.bar_cache.close()

	async def stop(self) -> None:
		self._closing.set()

	def _spawn(self, coro) -> asyncio.Task:
		task = asyncio.get_running_loop().create_task(coro)
		self._tasks.add(task)
		task.add_done_callback(self._done)
		return task

	def _done(self, task: asyncio.Task) -> None:
		self._tasks.discard(task)
		if not task.cancelled() and task.exception() is not None:
			log.error("IB task failed", exc_info=task.exception())

	def _on_client(self, msg: Any) -> None:
		if type(msg) is StreamDisconnected and self.connected and not self._closing.is_set():
			self.connected = False
			self._state(False, f"IB Gateway disconnected ({self.ibkr.client.url}); reconnecting")

	async def _snapshot(self) -> None:
		"""Connected (again): Welcome and the whole state, as a gateway would send it."""
		if self.connected:
			return
		ibkr = self.ibkr
		self.connected = True
		self._orders.clear()
		self._positions.clear()
		self._account = None
		ibkr.trading.daily_pnl()                     # asked now: the day P/L (last_equity) ready sooner
		self._state(True, f"connected to IB Gateway at {ibkr.client.url}")
		features = ["symbol_search"]
		try:                                         # news: only where the account has a provider
			if await ibkr.data.get_news_providers(timeout=5.0):
				features.append("news")
		except Exception as exc:
			log.info("news providers: %s", exc)
		self._emit(Welcome(protocol=PROTOCOL_VERSION, gateway="IB Gateway (ibkrio)", broker="ibkr",
			environment=ibkr.environment, account=ibkr.account, features=features))
		self._emit(self._status())
		try:
			await self._refresh()
			if self._account is not None and self._account.last_equity <= 0:
				self._spawn(self._account_with_pnl())
			for top in await ibkr.trading.get_orders(GetOrdersParams(status=QueryOrderStatus.OPEN, nested=True, limit=500)):
				for o in (top, *(top.legs or ())):
					self._publish(o)
		except Exception as exc:
			self._event("warning", f"IB state: {exc}")

	async def _account_with_pnl(self) -> None:
		"""The account again as soon as IB's day P/L has settled (its last_equity without IB's previous-day equity:
		ibkrio's daily_pnl), not only at the next refresh: Day in the top bar about 1 s after connecting, not 5 - 6."""
		try:
			if await self.ibkr.trading.wait_daily_pnl(PNL_WAIT) is not None and self.connected:
				await self._refresh()
		except asyncio.CancelledError:
			raise
		except Exception as exc:
			log.info("day P/L: %s", exc)

	def _status(self) -> Status:
		ibkr = self.ibkr
		return Status(state="ready" if self.connected else "starting", trading_connected=ibkr.orders.is_ready,
			market_data_connected=ibkr.stocks.is_ready, clients=[self.client])

	def _event(self, level: str, text: str) -> None:
		self._emit(Event(ts=_now(), level=level, text=text, client=self.client))

	# -- account / positions -------------------------------------------------------------

	async def _refresh_loop(self) -> None:
		while True:
			await asyncio.sleep(self.refresh)
			if not self.connected:
				continue
			try:
				await self._refresh()
			except asyncio.CancelledError:
				raise
			except Exception as exc:
				log.warning("IB account / positions refresh failed: %s", exc)

	async def _refresh(self) -> None:
		acc = await self.ibkr.trading.get_account()
		account = Account(account=acc.account_number, currency=acc.currency, equity=float(acc.equity or 0),
			last_equity=float(acc.last_equity or 0), cash=float(acc.cash or 0), buying_power=float(acc.buying_power or 0))
		if self._account is None or msgspec.structs.replace(self._account, ts=None) != account:
			account.ts = _now()
			self._account = account
			self._emit(account)
		await self._refresh_positions()

	async def _refresh_positions(self) -> None:
		fresh = {}
		for p in await self.ibkr.trading.get_positions():
			qty = float(p.qty)
			fresh[p.symbol] = Position(symbol=p.symbol, qty=-abs(qty) if p.side == "short" else qty,
				avg_price=float(p.avg_entry_price or 0), current_price=float(p.current_price or 0),
				market_value=float(p.market_value or 0), unrealized_pl=float(p.unrealized_pl or 0))
		for symbol in self._positions.keys() - fresh.keys():
			self._emit(Position(symbol=symbol, qty=0.0))
		for symbol, p in fresh.items():
			if self._positions.get(symbol) != p:
				self._emit(p)
		self._positions = fresh

	def _refresh_positions_soon(self) -> None:
		if self._positions_soon is None:
			def run() -> None:
				self._positions_soon = None
				self._spawn(self._refresh_positions())
			self._positions_soon = asyncio.get_running_loop().call_later(0.5, run)

	# -- orders ---------------------------------------------------------------------------

	def _proto_id(self, o: Any) -> str:
		pid = self._proto_ids.get(o.id)
		if pid is None:
			pid = o.client_order_id or o.id
			self._proto_ids[o.id] = pid
			self._ib_ids[pid] = o.id
		return pid

	def _publish(self, o: Any) -> None:
		"""ibkrio's Order -> the protocol's Order (sent when it changed)."""
		pid = self._proto_id(o)
		role, parent, legs = "simple", "", []
		if o.order_class == "oco":                # exits in an OCA group: take profit id, stop loss id.sl
			role = "take_profit" if o.type == "limit" else "stop_loss"
			if role == "stop_loss" and pid.endswith(".sl"):
				parent = pid[:-3]
			elif role == "take_profit":
				legs = [lid for lid in (f"{pid}.sl",) if lid in self._orders]
				legs += [leg_pid for leg in (o.legs or ()) if (leg_pid := self._proto_id(leg)) not in legs]
		elif o.parent_id:
			parent = self._proto_ids.get(o.parent_id, o.parent_id)
			role = "take_profit" if o.type == "limit" else "stop_loss"
		else:
			legs = [lid for lid, lo in self._orders.items() if lo.parent_id == pid]
			legs += [leg_pid for leg in (o.legs or ()) if (leg_pid := self._proto_id(leg)) not in legs]
			if legs:
				role = "entry"
		status = STATUS.get(o.status, "open")
		old = self._orders.get(pid)
		if old is not None and old.status in FINAL and status not in FINAL:
			return                               # an older state, late
		order = Order(id=pid, symbol=o.symbol, side=o.side, type=o.type, qty=float(o.qty or 0), status=status,
			role=role, parent_id=parent, leg_ids=legs, limit_price=_f(o.limit_price), stop_price=_f(o.stop_price),
			tif=o.time_in_force, filled_qty=float(o.filled_qty or 0), avg_fill_price=_f(o.filled_avg_price),
			origin=self.client if o.client_id == self.ibkr.client.client_id else "external", reason=o.reason or "",
			broker_id=o.id, created_at=o.created_at, updated_at=o.updated_at or _now())
		if old is not None and _comparable(old) == _comparable(order):
			return
		self._orders[pid] = order
		self._emit(order)
		if parent and parent in self._orders and pid not in self._orders[parent].leg_ids:
			entry = self._orders[parent]                 # a leg seen after its entry: the entry gets its link
			entry.leg_ids = [*entry.leg_ids, pid]
			if entry.role == "simple":
				entry.role = "entry"
			self._emit(entry)

	def _on_update(self, u: TradeUpdate) -> None:
		self._publish(u.order)
		if u.event in ("fill", "partial_fill") and u.qty and u.price is not None:
			key = u.execution_id or f"{u.order.id}:{u.order.filled_qty}"
			if key not in self._executions:
				self._executions.add(key)
				pid = self._proto_id(u.order)
				order = self._orders.get(pid)
				self._emit(Fill(order_id=pid, symbol=u.order.symbol, side=u.order.side, qty=float(u.qty),
					price=float(u.price), ts=u.timestamp or _now(), role=order.role if order else "simple"))
				self._refresh_positions_soon()

	# -- commands -------------------------------------------------------------------------

	def send(self, command: Any) -> bool:
		if not self.connected or self.ibkr is None:
			return False
		self._spawn(self._command(command))
		return True

	async def _command(self, cmd: Any) -> None:
		match cmd:
			case SubmitBracket():
				await self._submit("submit_bracket", cmd.id, bracket_request(cmd))
			case SubmitOco():
				await self._submit("submit_oco", cmd.id, oco_request(cmd))
			case SubmitOrder():
				kw = dict(time_in_force=cmd.tif, client_order_id=cmd.id, extended_hours=cmd.extended_hours)
				symbol = cmd.symbol.upper()
				req = {
					"market": lambda: OrderRequest.market(symbol, cmd.side, cmd.qty, **kw),
					"limit": lambda: OrderRequest.limit(symbol, cmd.side, cmd.qty, cmd.limit_price, **kw),
					"stop": lambda: OrderRequest.stop(symbol, cmd.side, cmd.qty, cmd.stop_price, **kw),
					"stop_limit": lambda: OrderRequest.stop_limit(symbol, cmd.side, cmd.qty, cmd.stop_price,
						cmd.limit_price, **kw),
				}[cmd.type]()
				await self._submit("submit_order", cmd.id, req)
			case ReplaceOrder():
				await self._guard("replace_order", cmd.id, self.ibkr.trading.replace_order(self._ib_id(cmd.id),
					ReplaceOrderRequest(qty=_dec(cmd.qty), limit_price=_dec(cmd.limit_price),
					stop_price=_dec(cmd.stop_price))))
			case CancelOrder():
				await self._guard("cancel_order", cmd.id, self._cancel(cmd.id))
			case CancelAll():
				await self._guard("cancel_all", cmd.symbol or "*", self._cancel_symbol(cmd.symbol.upper()))
			case ClosePosition():
				await self._guard("close_position", cmd.symbol, self._close(cmd.symbol.upper()))
			case FlattenAll():
				await self._guard("flatten_all", "*", self._flatten())
			case GetBars():
				self._emit(await self._bars(cmd))
			case GetNews():
				self._emit(await self._news(cmd))
			case SearchSymbols():
				self._search_wanted = cmd                # (one searching at a time: the newest query wins)
				if self._search_task is None or self._search_task.done():
					self._search_task = self._spawn(self._search_loop())
			case Subscribe():
				self._subscribe([s.upper() for s in cmd.symbols], cmd.quotes, cmd.bars, +1)
			case Unsubscribe():
				self._subscribe([s.upper() for s in cmd.symbols], True, True, -1)

	async def _news(self, cmd: GetNews) -> News:
		"""Headlines of the account's IB news providers (Briefing.com, Dow Jones, ...): per symbol, or without
		symbols the providers' broad tapes. IB has no summary or link; the source is the provider's code."""
		try:
			found = await self.ibkr.data.get_news([s.upper() for s in cmd.symbols], limit=max(1, min(cmd.limit, NEWS_MAX)),
				start=cmd.start)
		except Exception as exc:
			return News(request_id=cmd.request_id, text=str(exc))
		return News(request_id=cmd.request_id, items=[NewsItem(id=n.id, time=n.created_at, headline=n.headline,
			source=n.source, symbols=n.symbols) for n in found])

	def _ib_id(self, pid: str) -> str:
		return self._ib_ids.get(pid, pid)

	async def _submit(self, command: str, id: str, req: OrderRequest) -> None:
		if id in self._ib_ids:
			self._emit(Reply(command=command, id=id, ok=False, text="id already used"))
			return
		try:
			top = await self.ibkr.trading.submit_order(req)
		except Exception as exc:
			self._emit(Reply(command=command, id=id, ok=False, text=str(exc)))
			return
		for o in (top, *(top.legs or ())):
			self._publish(o)
		self._emit(Reply(command=command, id=id, ok=True))

	async def _guard(self, command: str, id: str, coro) -> None:
		try:
			await coro
		except Exception as exc:
			self._emit(Reply(command=command, id=id, ok=False, text=str(exc)))
			return
		self._emit(Reply(command=command, id=id, ok=True))

	async def _cancel(self, pid: str) -> None:
		"""An order; an order of an OCO with its partner (IB cancels an OCA group's orders one by one)."""
		for p in self._oco_pair(pid):
			if p == pid or self._orders[p].status not in FINAL:
				await self.ibkr.trading.cancel_order(self._ib_id(p))

	def _oco_pair(self, pid: str) -> list[str]:
		o = self._orders.get(pid)
		if o is None:
			return [pid]
		if o.role == "take_profit" and not o.parent_id:
			return [pid, *(l for l in o.leg_ids if l in self._orders)]
		parent = self._orders.get(o.parent_id)
		if o.role == "stop_loss" and parent is not None and parent.role == "take_profit":
			return [pid, parent.id]
		return [pid]

	def _cancelable(self, symbol: str) -> list[Order]:
		working = [o for o in self._orders.values() if o.status not in FINAL and (not symbol or o.symbol == symbol)]
		ids = {o.id for o in working}
		# a bracket's legs go with their entry; an OCO's orders are cancelled one by one
		return [o for o in working if not (o.parent_id in ids and self._orders[o.parent_id].role == "entry")]

	async def _cancel_symbol(self, symbol: str) -> None:
		for o in self._cancelable(symbol):
			await self.ibkr.trading.cancel_order(self._ib_id(o.id))

	async def _close(self, symbol: str) -> None:
		orders = self._cancelable(symbol)
		for o in orders:
			await self.ibkr.trading.cancel_order(self._ib_id(o.id))
		await self._until_final(orders)
		await self.ibkr.trading.close_position(symbol)

	async def _flatten(self) -> None:
		"""Every order cancelled (IB's global cancel: other clients' and TWS's too), then, once IB confirmed the
		cancels, every position closed at market; a symbol that fails does not stop the others."""
		working = [o for o in self._orders.values() if o.status not in FINAL]
		if working:
			await self.ibkr.trading.cancel_all_orders()
			await self._until_final(working)
		failed = []
		for symbol, p in list(self._positions.items()):
			if not p.qty:
				continue
			try:
				await self.ibkr.trading.close_position(symbol)
			except Exception as exc:
				failed.append(f"{symbol}: {exc}")
		if failed:
			raise RuntimeError("; ".join(failed))

	async def _until_final(self, orders: list[Order], tries: int = 50) -> None:
		"""Until IB confirmed the orders' cancels, at most ``tries`` x 0.2 s (IB rejects a close meanwhile)."""
		for _ in range(tries):
			if all(self._orders[o.id].status in FINAL for o in orders):
				return
			await asyncio.sleep(0.2)

	# -- market data ------------------------------------------------------------------------

	async def _bars(self, cmd: GetBars) -> Bars:
		symbol = cmd.symbol.upper()
		if cmd.timeframe not in TIMEFRAMES:
			return Bars(request_id=cmd.request_id, symbol=symbol, timeframe=cmd.timeframe, bars=[],
				text=f"unknown timeframe {cmd.timeframe!r}")
		end = cmd.end or _now()
		step = timedelta(seconds=STEP[cmd.timeframe])
		if "/" in symbol and step < timedelta(days=1):     # crypto trades around the clock: no nights, no weekends
			start = cmd.start or end - step * cmd.limit * 1.1
		else:
			start = cmd.start or end - (max(step * cmd.limit * 3, timedelta(days=5)) if step < timedelta(days=1)
				else step * cmd.limit * 1.6 + timedelta(days=7))
		failed: list[Exception] = []
		rth = regular_only(step)

		async def ask(lo: datetime, hi: datetime, n: int) -> list[BarData]:
			try:
				out = await self.ibkr.data.get_stock_bars(BarsParams(symbols=[symbol], timeframe=TIMEFRAMES[cmd.timeframe],
					start=lo, end=hi, limit=n, feed=None, rth=rth))
			except Exception as exc:
				failed.append(exc)
				raise
			rows = [BarData(b.timestamp, b.open, b.high, b.low, b.close, b.volume) for b in out.get(symbol, ())]
			rows.reverse()
			return rows[:n]

		async def fetch(lo: datetime, hi: datetime, n: int) -> list[BarData]:
			"""IB's newest ``n`` bars with lo <= ts <= hi, newest first; fewer: there are no more. The cache keeps
			"no more" for good, and IB may answer with less than it has (daily bars: ibkrio goes on from the oldest
			that came), so fewer intraday bars than asked are believed only once a request for the time before
			the oldest one came back empty."""
			rows = await ask(lo, hi, n)
			while rows and len(rows) < n and step < timedelta(days=1):
				below = rows[-1].ts - timedelta(seconds=1)
				more = await ask(lo, below, n - len(rows)) if below > lo else []
				if not more:
					break
				rows += more
			return rows

		try:
			cache = self._bar_cache()
			if cache is None:
				rows = await fetch(start, end, cmd.limit)
			else:
				try:
					# (bars of the regular session under a timeframe of their own: those of all hours kept before
					# 2026-12-02 are not read again, and go when the file is pruned)
					rows = await cache.get(CACHE_SOURCE, symbol, cmd.timeframe + (CACHE_RTH if rth else ""), step, start, end, cmd.limit, fetch,
						aligned=step <= CACHE_ALIGNED)
				except Exception as exc:
					if failed:                           # IB's own error: not asked a second time
						raise
					log.warning("bar cache: %s; asking IB", exc)     # the cache must never cost a chart its bars
					rows = await fetch(start, end, cmd.limit)
		except Exception as exc:
			return Bars(request_id=cmd.request_id, symbol=symbol, timeframe=cmd.timeframe, bars=[], text=str(exc))
		rows.reverse()
		return Bars(request_id=cmd.request_id, symbol=symbol, timeframe=cmd.timeframe, bars=rows[-cmd.limit:],
			name=await self._name(symbol))

	def _bar_cache(self) -> Any:
		"""The bar cache, made at the first history request (None: none, or it cannot be made)."""
		if self.bar_cache is True:
			try:
				from brackfast_gateway.barcache import BarCache, folder
				self.bar_cache = BarCache(folder(), clock=lambda: _now() - CACHE_SETTLE, log=log)
				log.info("bar cache: %s", self.bar_cache.file(CACHE_SOURCE))
			except Exception as exc:
				log.warning("no bar cache: %s", exc)
				self.bar_cache = None
		return self.bar_cache or None

	async def _search_loop(self) -> None:
		"""The symbol searches, one at a time and SEARCH_GAP apart (IB's limit): a query sent while waiting replaces
		the one waiting, which gets no answer (PROTOCOL.md). Answers are kept: asking again costs no search."""
		loop = asyncio.get_running_loop()
		while self._search_wanted is not None:
			cmd, self._search_wanted = self._search_wanted, None
			query = cmd.query.strip().upper()
			found = self._searched.get(query)
			if found is None and query:
				wait = self._search_at + SEARCH_GAP - loop.time()
				if wait > 0:
					await asyncio.sleep(wait)
					if self._search_wanted is not None:  # typed on meanwhile: the newer one instead
						continue
				self._search_at = loop.time()
				try:
					samples = await self.ibkr.contracts.search(query)
				except Exception as exc:
					log.info("symbol search %r: %s", query, exc)
					self._emit(Symbols(request_id=cmd.request_id, query=cmd.query, assets=[], text=str(exc)))
					continue
				found = _us_stocks(samples, query)
				if len(self._searched) >= SEARCH_KEEP:
					self._searched.pop(next(iter(self._searched)))
				self._searched[query] = found
			self._emit(Symbols(request_id=cmd.request_id, query=cmd.query, assets=(found or [])[:max(1, cmd.limit)]))

	async def _name(self, symbol: str) -> str:
		"""The contract's long name (ibkrio keeps resolved contracts: no second request); "" when IB has none."""
		try:
			return (await self.ibkr.trading.get_asset(symbol)).name or ""
		except Exception as exc:
			log.info("asset %s: %s", symbol, exc)
			return ""

	def _subscribe(self, symbols: list[str], quotes: bool, bars: bool, delta: int) -> None:
		stocks = self.ibkr.stocks
		for s in symbols:
			n = self._subs.get(s, 0) + delta
			if delta > 0 and n == 1:
				if quotes:
					stocks.subscribe("quotes", s)
				if bars:
					stocks.subscribe("bars", s)
			elif delta < 0 and n <= 0:
				stocks.unsubscribe("quotes", s)
				stocks.unsubscribe("bars", s)
				self._quotes.pop(s, None)
			if n > 0:
				self._subs[s] = n
			else:
				self._subs.pop(s, None)

	def _on_quote(self, q: IBQuote) -> None:
		if q.symbol in self._subs:
			self._quotes[q.symbol] = q           # sent by _quote_loop, the newest only

	async def _quote_loop(self) -> None:
		while True:
			await asyncio.sleep(self.quote_interval)
			quotes, self._quotes = self._quotes, {}
			for symbol, q in quotes.items():
				self._emit(Quote(symbol=symbol, ts=q.timestamp, bid=q.bid_price, bid_size=q.bid_size, ask=q.ask_price,
					ask_size=q.ask_size))

	def _on_bar(self, b: IBBar | FormingBar) -> None:
		if b.symbol in self._subs:
			self._emit(Bar(symbol=b.symbol, ts=b.timestamp, open=b.open, high=b.high, low=b.low, close=b.close,
				volume=b.volume, complete=type(b) is IBBar))


def _us_stocks(samples: list, query: str) -> list[AssetData]:
	"""IB's matches as the protocol's assets: US stocks and ETFs (STK in USD listed in the US; not London's ETFs in
	USD, EBS' tokens) only, once per symbol; the symbol typed first (its classes too: BRK -> BRK.A, BRK.B), then
	symbols starting with it (shorter first), then IB's order (names)."""
	seen: dict[str, AssetData] = {}
	for sample in samples:
		c = sample.contract
		if c.sec_type != "STK" or c.currency != "USD" or c.primary_exchange not in US_PRIMARY:
			continue
		symbol = symbol_of(c)
		if symbol not in seen:
			seen[symbol] = AssetData(symbol=symbol, name=sample.description, exchange=c.primary_exchange)
	found = list(seen.values())
	order = {a.symbol: i for i, a in enumerate(found)}
	return sorted(found, key=lambda a: (0 if a.symbol.split(".")[0] == query else 1 if a.symbol.startswith(query) else 2,
		len(a.symbol) if a.symbol.startswith(query) else 0, order[a.symbol]))


def _comparable(o: Order) -> dict:
	"""An Order without its update time: was there a change?"""
	return {f: getattr(o, f) for f in o.__struct_fields__ if f != "updated_at"}
