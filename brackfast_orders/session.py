"""Session: the state of one gateway connection, shared by the network thread and the UI.

The connector runs on an asyncio loop in its own thread and feeds protocol messages into the
session. The UI runs on the main thread and holds ``lock`` while it reads the state for a frame.
Commands from the UI go to the loop with ``send`` (thread-safe).
"""
from __future__ import annotations

import asyncio
import itertools
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from brackfast_gateway.protocol import (
	Assets, Bar, Bars, Event, GetAssets, GetBars, Quote, SearchSymbols, Status, Subscribe, Symbols, Unsubscribe, Welcome,
)

from . import edition, redact
from .account import AccountState
from .connectors import Connector
from .series import Series, lookback_limit, timeframe_seconds
from .symbols import SEARCH_LIMIT, AssetSearch

log = logging.getLogger("brackfast_orders")
SEARCH_PAUSE = 0.15                              # s typing paused before a symbol search goes to the gateway
SEARCH_KEEP = 200                                # symbol searches' answers kept
FIRST_BARS = 400                                 # bars of the first load: a screenful, quick; the rest follows


def _now() -> datetime:
	return datetime.now(timezone.utc)


@dataclass
class LogLine:
	ts: datetime
	level: str                                   # info | warning | error
	text: str


class Session(AccountState):
	"""The account's part (orders, positions, the account, the checks before a trading command): account.py."""

	def __init__(self, connector: Connector) -> None:
		self.connector = connector
		self.refused = ""                        # a live account (paper only, edition.py): why nothing of it is shown or sent
		self.lock = threading.RLock()
		self.loop: asyncio.AbstractEventLoop | None = None
		self.connected = False
		self._state_seen = False
		self.connection_text = "connecting ..."
		self.welcome: Welcome | None = None
		self.status: Status | None = None
		self.init_account()
		self.quotes: dict[str, Quote] = {}
		self.log: deque[LogLine] = deque(maxlen=1000)
		self.series: dict[tuple[str, str], Series] = {}
		self._refs: dict[tuple[str, str], int] = {}
		self._watched: set[str] = set()          # symbols subscribed without a chart (watch: Cancel Partial's quotes)
		self._requests: dict[int, tuple[str, str]] = {}
		self._request_ids = itertools.count(1)
		self.assets: list | None = None          # GetAssets' answer: the symbol boxes' list (None: not asked / answered)
		self._assets_asked: object = None        # the Welcome they were asked under (once per connection)
		self._search = AssetSearch()
		self._searched: dict[str, list] = {}     # SearchSymbols: query -> the gateway's answer
		self._search_sent = ""                   # the query sent last
		self._search_typed: tuple[str, float] = ("", 0.0)    # the query typed and since when (the pause)
		self._search_shown: tuple[str, list] = ("", [])    # the last answer shown (query, assets): filtered meanwhile

	# -- running ------------------------------------------------------------------

	async def run(self) -> None:
		"""Runs the connector until ``stop``; after ``switch`` the new one (another gateway, host or port)."""
		self.loop = asyncio.get_running_loop()
		while True:
			connector = self.connector
			# a replaced connector's last messages are dropped: only the current one's reach the state
			await connector.run(lambda m, c=connector: self._on_message(m) if c is self.connector else None,
				lambda up, text, c=connector: self._on_state(up, text) if c is self.connector else None)
			if connector is self.connector:          # stopped, not replaced
				return

	def stop(self) -> None:
		"""Thread-safe."""
		if self.loop is not None:
			self.loop.call_soon_threadsafe(lambda: self.loop.create_task(self.connector.stop()))

	def switch(self, connector: Connector) -> None:
		"""Connect through another connector (thread-safe): the old one is stopped, the state cleared as on a
		disconnect; the new one's Welcome brings it back and the series are requested again."""
		with self.lock:
			old, self.connector = self.connector, connector
			self.welcome = None
			self.assets = None                       # another gateway: its own market
			self._searched.clear()
			self._search_sent, self._search_shown = "", ("", [])
			self.refused = ""
			self._state_seen = False                 # logs the switch
		self._on_state(False, f"connecting to {connector.endpoint} ...")
		if self.loop is not None:
			self.loop.call_soon_threadsafe(lambda: self.loop.create_task(old.stop()))

	# -- the market's symbols (the symbol boxes' list, symbols.py) ----------------------------------

	@property
	def has_assets(self) -> bool:
		"""The gateway answers GetAssets (``Welcome.features``; the gateway on IB and older gateways do not)."""
		return self.welcome is not None and self.connected and "assets" in (getattr(self.welcome, "features", None) or ())

	@property
	def has_symbol_search(self) -> bool:
		"""The gateway answers SearchSymbols (IB, the Brackfast Gateway with a list of assets): asked as one types."""
		return (self.welcome is not None and self.connected
			and "symbol_search" in (getattr(self.welcome, "features", None) or ()))

	def want_assets(self) -> None:
		"""The assets asked once per connection while they are not there (not with the gateway's symbol search: it
		has the list, no need to send it all)."""
		with self.lock:
			if self.assets is not None or not self.has_assets or self.has_symbol_search or self.refused or self._assets_asked is self.welcome:
				return
			self._assets_asked = self.welcome
			rid = next(self._request_ids)
		self.send(GetAssets(request_id=rid))

	def search_assets(self, query: str, limit: int = SEARCH_LIMIT) -> list:
		"""The symbols matching what is typed (a symbol box asks every frame): from the gateway's symbol search where
		it has one, else from its list of assets."""
		if not self.has_symbol_search:
			return self._search(self.assets, query, limit)
		key = query.strip().upper()
		if not key or self.refused:
			return []
		found = self._searched.get(key)
		if found is not None:
			self._search_shown = (key, found)
			return found[:limit]
		now = time.monotonic()
		if self._search_typed[0] != key:
			self._search_typed = (key, now)
		if key != self._search_sent and now - self._search_typed[1] >= SEARCH_PAUSE:
			self._search_sent = key                  # (typed on: the next pause sends the newer one)
			self.send(SearchSymbols(request_id=next(self._request_ids), query=key, limit=limit))
		# meanwhile the last answer filtered, when what is typed goes on from its query (else matches of another word)
		shown_query, shown = self._search_shown
		return self._search(shown, key, limit) if shown_query and key.startswith(shown_query) else []

	def list_waiting(self, query: str) -> str:
		"""The symbol list's line while it has nothing to show ("": none): the assets or the search on their way."""
		if self.has_symbol_search:
			return "searching ..." if query.strip() and query.strip().upper() not in self._searched else ""
		return "loading the market's symbols ..." if self.assets is None and self.has_assets else ""

	@property
	def assets_loading(self) -> bool:
		return self.assets is None and self.has_assets

	@property
	def ready(self) -> bool:
		return self.connected and self.status is not None and self.status.state == "ready"

	# -- from the UI (thread-safe) ---------------------------------------------------

	def send(self, command: Any) -> None:
		if self.loop is None:
			return
		data = isinstance(command, (GetBars, GetAssets, SearchSymbols, Subscribe, Unsubscribe))
		if data and self.refused:
			return                               # data: requested again after the next Welcome
		if not data and self.trading_refused(command, self.refused):
			return
		self.loop.call_soon_threadsafe(self._send, command)

	def _send(self, command: Any) -> None:
		if not self.connector.send(command) and not isinstance(command, (GetBars, GetAssets, SearchSymbols, Subscribe,
				Unsubscribe)):
			self.note("warning", f"not connected: {type(command).__name__} not sent")    # data: requested again on connect

	def open_series(self, symbol: str, timeframe: str, regular: bool = False) -> Series:
		"""The series for a chart (``regular``: regular trading hours only); history is requested and the
		symbol subscribed. Pair with close_series."""
		key = (symbol, timeframe, regular)
		with self.lock:
			self._refs[key] = self._refs.get(key, 0) + 1
			series = self.series.get(key)
			if series is None:
				if not self._subscribed(symbol):
					self.send(Subscribe(symbols=[symbol]))
				series = self.series[key] = Series(symbol, timeframe, regular)
				self._request(series)
			return series

	def close_series(self, symbol: str, timeframe: str, regular: bool = False) -> None:
		key = (symbol, timeframe, regular)
		with self.lock:
			n = self._refs.get(key, 0) - 1
			if n > 0:
				self._refs[key] = n
				return
			self._refs.pop(key, None)
			self.series.pop(key, None)
			if not self._subscribed(symbol):
				self.send(Unsubscribe(symbols=[symbol]))

	def _subscribed(self, symbol: str) -> bool:
		"""A chart's series or a watch has the symbol: one Subscribe for both, Unsubscribe once neither has it (the
		gateway's Unsubscribe drops the symbol for the client, whoever asked)."""
		return symbol in self._watched or any(k[0] == symbol for k in self.series)

	def watch(self, symbols: set[str]) -> None:
		"""Quotes for these symbols whether a chart shows them or not (Cancel Partial: a partly filled entry's
		symbol); the ones no longer given are unsubscribed unless a chart has them."""
		with self.lock:
			for symbol in sorted(symbols - self._watched):
				if not self._subscribed(symbol):
					self.send(Subscribe(symbols=[symbol]))
				self._watched.add(symbol)
			for symbol in sorted(self._watched - symbols):
				self._watched.discard(symbol)
				if not self._subscribed(symbol):
					self.send(Unsubscribe(symbols=[symbol]))

	def reload(self, series: Series) -> None:
		"""History again (F5): the answers still open for it are dropped; the chart shows "loading" meanwhile."""
		key = (series.symbol, series.timeframe, series.regular)
		with self.lock:
			for rid in [rid for rid, (k, _more) in self._requests.items() if k == key]:
				del self._requests[rid]
			series.loaded = False
			self._request(series)

	def _request(self, series: Series, *, more: bool = False) -> None:
		"""History in two steps: first a screenful (FIRST_BARS: quick, the chart shows at once), then the rest
		(``more``: the bars before the first one), put in front of them in the background."""
		rid = next(self._request_ids)
		key = (series.symbol, series.timeframe, series.regular)
		limit = lookback_limit(series.timeframe) if more else FIRST_BARS
		# in bars of the interval requested: several of them per bar when the bars are built from shorter ones;
		# regular hours keep about 2 / 5 of them
		ratio = timeframe_seconds(series.timeframe) // timeframe_seconds(series.source_timeframe)
		limit = min(limit * ratio * (3 if series.regular else 1), 20_000)
		end = None
		if more:
			if not series.ts:
				return
			end = series.ts[0] - timedelta(seconds=1)    # before the first bar's bucket
		self._requests[rid] = (key, more)
		self.send(GetBars(request_id=rid, symbol=series.symbol, timeframe=series.source_timeframe, limit=limit, end=end))

	def note(self, level: str, text: str) -> None:
		with self.lock:
			self.log.append(LogLine(_now(), level, text))
		log.log({"warning": logging.WARNING, "error": logging.ERROR}.get(level, logging.INFO), text)

	# -- views for the UI (call with the lock held) -----------------------------------------

	def price(self, symbol: str, side: str) -> float | None:
		"""Price for a market entry: the ask for a buy, the bid for a sell, else the last close."""
		q = self.quotes.get(symbol)
		if q is not None:
			p = q.ask if side == "buy" else q.bid
			if p > 0:
				return p
		closes = [s.last_close for key, s in self.series.items() if key[0] == symbol and s.last_close]
		return closes[0] if closes else None

	# -- from the connector (loop thread) -----------------------------------------------

	def _on_state(self, connected: bool, text: str) -> None:
		with self.lock:
			was = self.connected if self._state_seen else not connected
			self._state_seen = True
			self.connected = connected
			self.connection_text = text
			if not connected:
				# the state belongs to the gateway: gone with it, sent again after a reconnect
				self.status = None
				self.clear_account()
				self.quotes.clear()
				# the charts too: their bars would stand still (and miss what happens meanwhile); Welcome requests
				# the history again
				self._requests.clear()
				for series in self.series.values():
					series.clear()
		if connected != was:                       # not every failed reconnect
			self.note("info" if connected else "warning", text)

	def _on_message(self, m: Any) -> None:
		with self.lock:
			if self.refused and not isinstance(m, (Welcome, Status, Event)):
				return                               # nothing of a live account (paper only)
			if self.account_message(m):
				return
			match m:
				case Bar():
					for key, series in self.series.items():
						if key[0] == m.symbol:
							series.add(m)
				case Quote():
					self.quotes[m.symbol] = m
				case Status():
					self.status = m
				case Bars():
					key, more = self._requests.pop(m.request_id, (None, False))
					series = self.series.get(key) if key else None
					if series is not None:
						if m.name:
							series.name = m.name                # older gateways send none
						if more:
							series.prepend(m.bars)
						else:
							series.set_history(m.bars, _now(), m.text)
							self._request(series, more=True)    # the rest, in the background
						if m.text:
							self.note("warning", f"bars {m.symbol} {m.timeframe}: {m.text}")
				case Event():
					if m.level != "info" and (not m.client or m.client == self.connector_client):
						self.note(m.level, f"gateway: {m.text}")
				case Symbols():
					if m.text:
						self.note("warning", f"symbol search {m.query!r}: {m.text}")
					if len(self._searched) >= SEARCH_KEEP:
						self._searched.pop(next(iter(self._searched)))
					self._searched[m.query.strip().upper()] = m.assets
				case Assets():
					if m.text:
						self.note("warning", f"assets: {m.text}")
					else:
						self.assets = m.assets
				case Welcome():
					self._welcome(m)

	@property
	def connector_client(self) -> str:
		return getattr(self.connector, "client", "")

	def _welcome(self, m: Welcome) -> None:
		self.welcome = m
		self.account_welcome(m)
		redact.account(m.account)                  # shortened in every log line from now on
		self.note("info", f"{m.gateway}: {m.broker} {m.environment} account {redact.mask_account(m.account)}")
		self.refused = ""
		if m.environment != "paper":
			self.refused = f"{edition.PAPER_ONLY}: {m.gateway} is logged in to a {m.environment} account"
			self.quotes.clear()
			for series in self.series.values():
				series.clear()                     # an account's bars from before (Settings: another gateway)
			self.note("error", self.refused)
			return                                 # no subscription, no history
		symbols = sorted({key[0] for key in self.series} | self._watched)
		if symbols:
			self.send(Subscribe(symbols=symbols))
		for series in self.series.values():   # after a reconnect: history again (bars were missed)
			self._request(series)
