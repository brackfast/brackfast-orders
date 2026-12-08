"""Bracket planning: entry and stop levels clicked into a chart become 1 to max_entries bracket orders that
together risk a dollar amount.

	SHIFT+Click   an entry level (up to max_entries, a setting; with all set, the nearest one moves)
	CTRL+Click    the stop level (one, shared by all entries)
	Esc           clears the levels

Entries above the stop are a long trade, below it a short one (mixed: no orders). The risk is
split equally: each bracket risks risk / n, qty = floor(risk / n / |entry - stop|) whole shares.
Each take profit lies ``r_multiple`` times the bracket's own risk per share beyond its entry.
From Levels: one bracket per entry level. A level better than the current price (below the ask
for a long, above the bid for a short) is a limit entry; one beyond it a stop entry, the breakout
(a stop limit when ``stop_offset`` is set: the limit that many dollars beyond the stop, or with
``offset_percent`` that percentage of the bracket's risk per share). Without a current price
every level is a limit entry. One entry level can also be split into up to max_entries brackets with
the same entry, stop and take profit (``parts``: the panel's Limit Buy [1] [2] [3] ...). ``market_price``:
as many brackets as entry levels, all entered now and sized from the current price instead of the levels
(the panel no longer offers it: its market buttons need a stop alone). A stop alone (no entry
levels): ``stop_market_plan``, entered now, long when the bid is above the stop, short when the ask is
below it, sized from the current price; split into 1 to max_entries brackets with the same stop and take
profit (the panel's Market Buy [1] [2] [3] ...).

Add bracket (``exit_plan``): exits for an open position, one cancelling the other. The stop is the stop
level, the take profit ``r_multiple`` times |average price - stop| beyond the position's average price.

No imgui and no network here: ``plan`` calculates, ``commands`` builds the protocol messages.
"""
from __future__ import annotations

import itertools
import math
import time
from dataclasses import dataclass, field, replace

from brackfast_gateway.protocol import SubmitBracket, SubmitOco

MAX_ENTRIES = 4                          # entry levels at most, by default (Settings: max_entries)
_ids = itertools.count(1)


def tick(price: float) -> float:
	"""US stock price increment: 0.01 from $1, 0.0001 below."""
	return 0.01 if price >= 1.0 else 0.0001


def round_price(price: float) -> float:
	t = tick(price)
	return round(round(price / t) * t, 4 if t < 0.01 else 2)


ENTRY_KINDS = {"market": "Market", "limit": "Limit", "stop": "Stop", "stop_limit": "Stop Limit"}


@dataclass
class Bracket:
	entry: float                         # the level (limit or stop price), or the current price for a market entry
	stop: float
	take_profit: float
	qty: int
	risk: float                          # qty * |entry - stop|
	kind: str = "limit"                  # the entry: market | limit | stop | stop_limit
	limit: float | None = None           # a stop limit entry's limit price

	@property
	def reward(self) -> float:
		return self.qty * abs(self.take_profit - self.entry)


@dataclass
class Plan:
	side: str | None                     # "buy" | "sell"
	market: bool
	brackets: list[Bracket] = field(default_factory=list)
	problem: str = ""                    # why there are no orders ("" = ok)

	@property
	def ok(self) -> bool:
		return not self.problem and bool(self.brackets) and all(b.qty > 0 for b in self.brackets)

	@property
	def qty(self) -> int:
		return sum(b.qty for b in self.brackets)

	@property
	def risk(self) -> float:
		return sum(b.risk for b in self.brackets)

	@property
	def reward(self) -> float:
		return sum(b.reward for b in self.brackets)

	@property
	def kind(self) -> str:
		"""The entries' type when they share one (limit, stop, ...), else "entry"."""
		kinds = {b.kind for b in self.brackets}
		return kinds.pop() if len(kinds) == 1 else "entry"

	@property
	def value(self) -> float:
		"""Position value when every entry fills."""
		return sum(b.qty * b.entry for b in self.brackets)


def side_of(entries: list[float], stop: float) -> str | None:
	"""Long when every entry is above the stop, short when every one is below, else None."""
	if entries and all(e > stop for e in entries):
		return "buy"
	if entries and all(e < stop for e in entries):
		return "sell"
	return None


def plan(entries: list[float], stop: float | None, risk: float, r_multiple: float, *,
		market_price: float | None = None, price: float | None = None, stop_offset: float = 0.0,
		offset_percent: bool = False, limit_offsets: dict[int, float] | None = None, parts: int | None = None,
		current: float | None = None, stop_entries: bool = True) -> Plan:
	"""The brackets for the levels; with ``market_price`` market entries at that price. ``price`` (ask for a
	long, bid for a short) makes the levels beyond it stop entries, stop limit with ``stop_offset`` > 0.
	``limit_offsets``: entry index -> its stop limit's limit beyond the entry (a dragged limit line) instead of
	``stop_offset``, in its unit: with ``offset_percent`` a percentage of the risk per share, else dollars.
	``parts``: that many brackets. One entry level is split into them (the same entry, stop and take profit, the
	quantities adding up to the level's, ``split_qty``); several levels make one bracket each, so ``parts`` must
	be their number. None: one bracket per level.
	``current``: the current price (ask for a long, bid for a short); entry levels above it and below it at once make
	no orders (a pullback and a breakout entry in one trade). Without ``stop_entries`` (the setting off) levels beyond
	``current`` make no orders either: as limit orders they would fill at once."""
	market = market_price is not None
	if stop is None and not entries:
		return Plan(None, market, problem="SHIFT+Click for Entry, CTRL+Click for Stop Loss")
	if stop is None:
		return Plan(None, market, problem="no position size without a stop loss: CTRL+Click the stop")
	if not entries:
		return Plan(None, market, problem="no entry: SHIFT+Click an entry level")
	stop = round_price(stop)
	if not risk > 0:
		return Plan(None, market, problem="risk must be > 0")
	if not r_multiple > 0:
		return Plan(None, market, problem="Target Reward/Risk must be > 0")
	side = side_of(entries, stop)
	if side is None:
		return Plan(None, market, problem="entries on both sides of the stop")
	if not market and current is not None and any(e > current for e in entries) and any(e < current for e in entries):
		return Plan(side, market, problem=f"entries above and below the current price {_fmt(current)}: "
			"put them all on one side")
	if not market and current is not None and not stop_entries:
		beyond = [e for e in entries if (e > current if side == "buy" else e < current)]
		if beyond:
			return Plan(side, market, problem=f"entry {'above' if side == 'buy' else 'below'} the current price "
				f"{_fmt(current)}: a limit order would fill at once (Settings, Orders: Enable stop limit orders for "
				"entries beyond the price)")
	prices = [round_price(market_price)] * len(entries) if market else [round_price(e) for e in entries]
	if market and side_of(prices, stop) != side:
		return Plan(side, market, problem=f"the market price {prices[0]:,.2f} is beyond the stop")
	sign = 1.0 if side == "buy" else -1.0
	out = Plan(side, market)
	share = risk / len(prices)
	for i, e in enumerate(prices):
		per_share = abs(e - stop)
		qty = int(math.floor(share / per_share + 1e-9)) if per_share > 0 else 0
		tp = round_price(e + sign * r_multiple * per_share)
		b = Bracket(e, stop, tp, qty, qty * per_share, kind="market" if market else "limit")
		if not market and price is not None and sign * (e - price) > 0:      # beyond the price: the breakout
			b.kind = "stop"
			value = limit_offsets[i] if limit_offsets and i in limit_offsets else stop_offset
			if value > 0 or (limit_offsets and i in limit_offsets):
				offset = value / 100 * per_share if offset_percent else value
				b.kind, b.limit = "stop_limit", round_price(e + sign * offset)
		out.brackets.append(b)
	if parts is not None and parts != len(out.brackets):
		if len(out.brackets) > 1:
			out.problem = f"{len(out.brackets)} entry levels make {len(out.brackets)} brackets"
			return out
		b = out.brackets[0]
		if b.qty >= parts >= 1:
			out.brackets = [replace(b, qty=q, risk=q * abs(b.entry - b.stop)) for q in split_qty(b.qty, parts)]
		elif b.qty >= 1:
			out.problem = f"risk too small for {parts} brackets"
			return out
	if any(b.qty <= 0 for b in out.brackets):
		out.problem = "risk too small for one share"
	elif any(b.take_profit <= 0 for b in out.brackets):
		out.problem = "take profit below zero"
	return out


def stop_market_plan(stop: float | None, risk: float, r_multiple: float, *, ask: float | None, bid: float | None,
		parts: int = 1) -> Plan:
	"""A stop level alone, no entry levels: entered now at market. Long when the bid is above the stop (entered at
	the ask), short when the ask is below it (at the bid); a stop between them: no orders. qty = floor(risk / |price - stop|) whole shares, split
	into ``parts`` brackets with the same stop and take profit (``r_multiple`` x |price - stop| beyond the price),
	their quantities adding up to qty exactly (``split_qty``)."""
	if stop is None:
		return Plan(None, True, problem="no position size without a stop loss: CTRL+Click the stop")
	stop = round_price(stop)
	if ask is None or bid is None:
		return Plan(None, True, problem="no current price for the symbol yet")
	if bid > stop:                                   # the whole spread above the stop: long, at the ask
		side, price = "buy", round_price(ask)
	elif ask < stop:                                 # below it: short, at the bid
		side, price = "sell", round_price(bid)
	else:                                            # between bid and ask: the stop would be through the market
		return Plan(None, True, problem="the stop is at the current price (between bid and ask)")
	if not risk > 0:
		return Plan(side, True, problem="risk must be > 0")
	if not r_multiple > 0:
		return Plan(side, True, problem="Target Reward/Risk must be > 0")
	sign = 1.0 if side == "buy" else -1.0
	per_share = abs(price - stop)
	qty = int(math.floor(risk / per_share + 1e-9)) if per_share > 0 else 0
	tp = round_price(price + sign * r_multiple * per_share)
	out = Plan(side, True)
	if qty < max(parts, 1):
		out.problem = "risk too small for one share" if qty < 1 else f"risk too small for {parts} brackets"
		out.brackets = [Bracket(price, stop, tp, qty, qty * per_share, kind="market")]
		return out
	out.brackets = [Bracket(price, stop, tp, q, q * per_share, kind="market") for q in split_qty(qty, parts)]
	if tp <= 0:
		out.problem = "take profit below zero"
	return out


def _fmt(price: float) -> str:
	return f"{price:,.2f}" if price >= 1 else f"{price:.4f}"


def triggers_now(side: str, order_type: str, price: float, bid: float | None, ask: float | None) -> str:
	"""Why an order of ``side`` and ``order_type`` (limit, stop, stop_limit) at ``price`` would fill or trigger at once
	at the current ``bid`` / ``ask`` (a dragged order line dropped through the market), "" when it would not or there is
	no quote. A buy limit at or above the ask fills, a sell limit at or below the bid; a buy stop at or below the ask
	triggers, a sell stop at or above the bid."""
	ask = ask if ask is not None and ask > 0 else None
	bid = bid if bid is not None and bid > 0 else None
	if order_type == "limit":
		if side == "buy" and ask is not None and price >= ask:
			return f"at or above the ask {_fmt(ask)}: it would fill at once"
		if side == "sell" and bid is not None and price <= bid:
			return f"at or below the bid {_fmt(bid)}: it would fill at once"
	elif order_type in ("stop", "stop_limit"):
		if side == "buy" and ask is not None and price <= ask:
			return f"at or below the ask {_fmt(ask)}: the stop would trigger at once"
		if side == "sell" and bid is not None and price >= bid:
			return f"at or above the bid {_fmt(bid)}: the stop would trigger at once"
	return ""


def parse_offset(text: str) -> tuple[float, bool] | None:
	"""A typed stop limit offset: "0.05" (dollars) or "10%" (of the risk per share) -> (value, percent).
	None: not a number >= 0."""
	text = text.strip().replace(",", ".").replace("$", "")
	percent = text.endswith("%")
	try:
		value = float(text.rstrip("%").strip())
	except ValueError:
		return None
	return (value, percent) if value >= 0 and math.isfinite(value) else None


def fmt_offset(value: float, percent: bool) -> str:
	return f"{value:g}%" if percent else f"{value:.2f}"


ID_PREFIX = "bf"                 # this program's order ids (Brackfast Charts sets "bc"): what runs on its own (Cancel
                                 # Partial) acts on brackets of its own prefix only


def new_id() -> str:
	"""Order id, unique across runs: <prefix>-<ms since epoch>-<n> (bf-...: Brackfast Orders', bc-...: Charts')."""
	return f"{ID_PREFIX}-{int(time.time() * 1000)}-{next(_ids)}"


def own(order_id: str) -> bool:
	"""An order id of this program (its prefix)."""
	return order_id.startswith(ID_PREFIX + "-")


def commands(p: Plan, symbol: str, *, tif: str = "day") -> list[SubmitBracket]:
	"""One SubmitBracket per bracket of a plan that is ok."""
	if not p.ok or p.side is None:
		return []
	out = []
	for b in p.brackets:
		limit = {"limit": b.entry, "stop_limit": b.limit}.get(b.kind)
		stop = b.entry if b.kind in ("stop", "stop_limit") else None
		out.append(SubmitBracket(id=new_id(), symbol=symbol, side=p.side, qty=float(b.qty), take_profit=b.take_profit,
			stop_loss=b.stop, limit_price=limit, stop_price=stop, tif=tif))
	return out


@dataclass
class ExitPlan:
	"""Add bracket: take profit and stop loss for an open position (one cancels the other)."""
	side: str                            # the exits' side: "sell" for a long position
	qty: int
	avg_price: float
	stop: float | None
	take_profit: float | None
	problem: str = ""                    # why no orders ("" = ok)

	@property
	def ok(self) -> bool:
		return not self.problem

	@property
	def risk(self) -> float:
		"""Loss when the stop fills, from the average price (negative: a stop in profit)."""
		if self.stop is None:
			return 0.0
		return self.qty * (self.avg_price - self.stop if self.side == "sell" else self.stop - self.avg_price)

	@property
	def reward(self) -> float:
		return self.qty * abs(self.take_profit - self.avg_price) if self.take_profit is not None else 0.0


def exit_plan(position_qty: float, avg_price: float, stop: float | None, r_multiple: float,
		price: float | None) -> ExitPlan:
	"""Exits for a position of ``position_qty`` (negative: short) at ``avg_price``: the stop at ``stop``, the take
	profit ``r_multiple`` x |avg_price - stop| beyond the average price. ``price``: the current price of the exits'
	side (the bid for a long); the stop must not be through it yet, nor the take profit."""
	long = position_qty > 0
	side = "sell" if long else "buy"
	qty = int(abs(position_qty))
	p = ExitPlan(side=side, qty=qty, avg_price=avg_price, stop=stop, take_profit=None)
	if qty < 1:
		p.problem = "no whole shares in the position"
	elif stop is None:
		p.problem = "Set Stop Loss (CTRL+Click)"
	elif stop == avg_price:
		p.problem = "the stop is at the position's price"
	elif not r_multiple > 0:
		p.problem = "Target Reward/Risk must be > 0"
	else:
		sign = 1 if long else -1
		p.take_profit = round_price(avg_price + sign * r_multiple * abs(avg_price - stop))
		if price is not None and (stop >= price if long else stop <= price):
			p.problem = f"the stop must be {'below' if long else 'above'} the current price"
		elif price is not None and (p.take_profit <= price if long else p.take_profit >= price):
			p.problem = "the target is already passed"
	return p


def covered_qty(working: list, exit_side: str) -> float:
	"""Shares of a position its working exit orders (``exit_side``) already cover. The orders that belong together
	(an OCO, a bracket's take profit and stop loss) cover the same shares: counted once, the larger. Not counted:
	entries, and the legs of an entry still working (they are for shares not bought yet)."""
	ids = {o.id: o for o in working}
	groups: dict[str, float] = {}
	for o in working:
		if o.side != exit_side or o.role == "entry":
			continue
		parent = ids.get(o.parent_id)
		if parent is not None and parent.role == "entry":
			continue
		key = o.parent_id or o.id
		groups[key] = max(groups.get(key, 0.0), o.qty - o.filled_qty)
	return sum(groups.values())


def split_qty(qty: int, parts: int) -> list[int]:
	"""``qty`` shares in ``parts`` whole parts that add up to it exactly, the larger ones first (100 / 3: 34 33 33)."""
	base, extra = divmod(qty, parts)
	return [base + 1 if i < extra else base for i in range(parts)]


def exit_commands(p: ExitPlan, symbol: str, *, tif: str = "day", parts: int = 1) -> list[SubmitOco]:
	"""The position's exits as ``parts`` brackets (OCOs) with the same stop and take profit, their quantities
	adding up to the position's exactly. None while a part would have no share."""
	if not p.ok or p.stop is None or p.take_profit is None or not 1 <= parts <= p.qty:
		return []
	return [SubmitOco(id=new_id(), symbol=symbol, side=p.side, qty=float(q), take_profit=p.take_profit,
		stop_loss=p.stop, tif=tif) for q in split_qty(p.qty, parts)]


@dataclass
class SplitPlan:
	"""Split Bracket: a position whose exits are one bracket (a take profit and a stop loss, one cancelling the other)
	for all its shares. The bracket is cancelled, then sent again as several with the same prices (``split_commands``)."""
	side: str                            # the exits' side: "sell" for a long position
	qty: int
	take_profit: float
	stop: float
	stop_limit: float | None             # a stop limit stop loss's limit
	tif: str
	cancel: list[str]                    # the bracket's two working orders


def split_plan(working: list, position_qty: float) -> SplitPlan | None:
	"""The position's exits when they are exactly one bracket for all its shares (whole shares, 2 at least): its take
	profit and stop loss, each for the whole position and not partly filled. None otherwise (no exits, several, ones
	for only part of the position, ...). ``working``: the symbol's working orders; groups as ``covered_qty``."""
	qty = abs(position_qty)
	if qty < 2 or qty != int(qty):
		return None
	side = "sell" if position_qty > 0 else "buy"
	ids = {o.id: o for o in working}
	groups: dict[str, list] = {}
	for o in working:
		if o.side != side or o.role == "entry":
			continue
		parent = ids.get(o.parent_id)
		if parent is not None and parent.role == "entry":
			continue                         # legs of an entry still working: for shares not bought yet
		groups.setdefault(o.parent_id or o.id, []).append(o)
	if len(groups) != 1:
		return None
	orders = next(iter(groups.values()))
	tps = [o for o in orders if o.role == "take_profit"]
	sls = [o for o in orders if o.role == "stop_loss"]
	if len(orders) != 2 or len(tps) != 1 or len(sls) != 1:
		return None
	tp, sl = tps[0], sls[0]
	if any(o.qty != qty or o.filled_qty for o in orders) or tp.limit_price is None or sl.stop_price is None:
		return None
	return SplitPlan(side=side, qty=int(qty), take_profit=tp.limit_price, stop=sl.stop_price,
		stop_limit=sl.limit_price if sl.type == "stop_limit" else None, tif=tp.tif, cancel=[tp.id, sl.id])


def split_commands(p: SplitPlan, symbol: str, parts: int) -> list[SubmitOco]:
	"""The new brackets of a split: ``parts`` OCOs with the bracket's prices and time in force, the quantities adding
	up to the position's exactly (``split_qty``). None for fewer than 2 parts or more parts than shares."""
	if not 2 <= parts <= p.qty:
		return []
	return [SubmitOco(id=new_id(), symbol=symbol, side=p.side, qty=float(q), take_profit=p.take_profit,
		stop_loss=p.stop, stop_loss_limit=p.stop_limit, tif=p.tif) for q in split_qty(p.qty, parts)]


def place_entry(entries: list[float], price: float, max_entries: int = MAX_ENTRIES) -> list[float]:
	"""SHIFT+Click: add an entry level; with ``max_entries`` set, the nearest one moves."""
	if len(entries) < max_entries:
		return [*entries, price]
	nearest = min(range(len(entries)), key=lambda i: abs(entries[i] - price))
	return [price if i == nearest else e for i, e in enumerate(entries)]
