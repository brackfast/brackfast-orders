"""Cancel Partial: a bracket's entry partly filled, the price gone a part of the way from the entry to the target
(the setting ``partial_cancel_pct``, or the level dragged on the chart) -> the rest of the entry is cancelled and the
filled shares get exits of their own: an OCO with the bracket's take profit, stop loss and time in force for exactly
the shares bought. Without it the bracket's exits wait for shares that may never come, and the shares bought have
none until the entry fills completely.

Cancelled first, sent after (as Split Bracket): the broker refuses exits for shares other exits still hold. The
entry's cancel takes its legs along (Alpaca). A broker that keeps both legs, each for exactly the shares bought
(Interactive Brokers sizes them to the filled quantity and keeps them: IB-PARTIAL-BRACKETS.md in brackfast-gateway),
has already done the job: they stay, and no OCO is sent (it would come on top of them: twice the shares in stops).
Legs still working ``LEGS_WAIT`` after the entry is final with another quantity are cancelled, then exits sent. Nothing is sent when an exit filled meanwhile, the entry filled completely
(its bracket stays as it is), the connection dropped or ``WAIT`` passed. No imgui: the app calls ``advance`` each
frame, the chart draws ``levels`` and calls ``set_pct``."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from brackfast_gateway.protocol import FINAL, CancelOrder, Order, SubmitOco

from . import bracket

def _price(p: float) -> str:
	return f"{p:,.2f}" if p >= 1 else f"{p:.4f}"               # (as chart.fmt_price; this module without imgui)


WAIT = 15.0                                      # s: the entry and its legs must be final by then, else nothing is sent
LEGS_WAIT = 1.5                                  # s after the entry is final: legs still working are cancelled too


@dataclass
class Bracket:
	"""A working entry with its take profit and stop loss."""
	entry: Order
	take_profit: Order
	stop_loss: Order

	@property
	def entry_price(self) -> float | None:
		e = self.entry
		return e.limit_price if e.limit_price is not None else e.stop_price

	@property
	def partly_filled(self) -> bool:
		return 0 < self.entry.filled_qty < self.entry.qty and self.entry.status not in FINAL


def brackets(orders, symbol: str | None = None) -> list[Bracket]:
	"""The working entries that have a take profit and a stop loss (Brackfast Orders' brackets), of ``symbol``."""
	legs: dict[str, dict[str, Order]] = {}
	entries = []
	for o in orders:
		if symbol is not None and o.symbol != symbol:
			continue
		if o.role == "entry" and o.status not in FINAL and o.filled_qty < o.qty:
			entries.append(o)                    # (filled completely: done, even before its status says filled)
		elif o.parent_id and o.role in ("take_profit", "stop_loss"):
			legs.setdefault(o.parent_id, {})[o.role] = o
	out = []
	for e in entries:
		pair = legs.get(e.id, {})
		tp, sl = pair.get("take_profit"), pair.get("stop_loss")
		if tp is not None and sl is not None and tp.limit_price is not None and sl.stop_price is not None:
			out.append(Bracket(e, tp, sl))
	return out


def level_at(entry: float, target: float, pct: float) -> float:
	"""The price ``pct`` percent of the way from the entry to the target."""
	return bracket.round_price(entry + (target - entry) * pct / 100.0)


def pct_of(entry: float, target: float, level: float) -> float:
	"""How far ``level`` is from the entry to the target, in percent."""
	return (level - entry) / (target - entry) * 100.0 if target != entry else 0.0


def reached(side: str, level: float, bid: float | None, ask: float | None) -> bool:
	"""The price at the level: a long entry (buy) when the bid is at or above it, a short one when the ask is at or
	below it (what the shares bought could be sold / bought back at)."""
	if side == "buy":
		return bid is not None and bid > 0 and bid >= level
	return ask is not None and ask > 0 and ask <= level


def exits(b: Bracket, qty: float, order_id: str) -> SubmitOco:
	"""The filled shares' exits: the bracket's take profit and stop loss as an OCO for ``qty``."""
	sl = b.stop_loss
	return SubmitOco(id=order_id, symbol=b.entry.symbol, side=b.take_profit.side, qty=float(qty),
		take_profit=b.take_profit.limit_price, stop_loss=sl.stop_price,
		stop_loss_limit=sl.limit_price if sl.type == "stop_limit" else None, tif=b.take_profit.tif)


@dataclass
class SetLevel:
	"""A level dropped where the price already is, for a partly filled entry: set once the user confirms (the panel's
	popup; set, the job starts at once). ``pct``: what is kept (the level follows the take profit), ``level`` the
	price it is now."""
	entry_id: str
	pct: float
	level: float


def triggers_now(b: Bracket, level: float, bid: float | None, ask: float | None) -> bool:
	"""``level`` would start the job at once: the entry partly filled and the price already at the level."""
	return b.partly_filled and reached(b.entry.side, level, bid, ask)


@dataclass
class Job:
	bracket: Bracket
	deadline: float
	entry_final_at: float | None = None      # when the entry was seen final
	legs_cancelled: bool = False


class PartialWatch:
	"""The brackets' Cancel Partial levels and the jobs under way. ``session``: Session (its lock held by the
	caller); ``pct``: the setting (0: off)."""

	def __init__(self, session, pct: Callable[[], float], clock: Callable[[], float] = time.monotonic) -> None:
		self.session = session
		self.pct = pct
		self.clock = clock
		# entry id -> its percentage of the way entry -> take profit: fixed when first asked (the setting's then), or
		# its line dragged on the chart; a later value in the setting is for brackets without one. A percentage, not a
		# price: the level moves along with the take profit (and the entry) when those move
		self.pcts: dict[str, float] = {}
		self.jobs: dict[str, Job] = {}           # entry id -> a cancel under way
		self.done: set[str] = set()              # entries handled (once each)
		self.off: set[str] = set()               # entries whose line was removed (its x): no Cancel Partial for them

	def pct_for(self, b: Bracket) -> float | None:
		"""The bracket's percentage (fixed at the setting's the first time; None while the setting is off and it has
		none yet)."""
		pct = self.pcts.get(b.entry.id)
		if pct is None:
			setting = self.pct()
			if setting <= 0:
				return None
			pct = self.pcts[b.entry.id] = setting
		return pct

	def level(self, b: Bracket, target: float | None = None) -> float | None:
		"""The bracket's level: its percentage of the way from the entry to the take profit (``target``: another take
		profit price, the chart's while its line is dragged)."""
		e, pct = b.entry_price, self.pct_for(b)
		if e is None or pct is None:
			return None
		return level_at(e, b.take_profit.limit_price if target is None else target, pct)

	def levels(self, symbol: str) -> list[tuple[Bracket, float]]:
		"""The chart's lines: each working bracket of ``symbol`` (not one being handled) and its level; none while
		the setting is off."""
		if self.pct() <= 0:
			return []
		out = []
		for b in brackets(self.session.orders.values(), symbol):
			if not bracket.own(b.entry.id):
				continue                         # another program's bracket (Brackfast Charts' / Orders'): its line there
			level = self.level(b)
			if level is not None and not self._skip(b):
				out.append((b, level))
		return out

	def set_pct(self, entry_id: str, pct: float, note: str = "") -> None:
		"""A bracket's percentage (its line dropped on the chart, or confirmed: SetLevel)."""
		self.pcts[entry_id] = pct
		if note:
			self.session.note("info", note)

	def restore(self) -> None:
		"""The lines removed with their x back, at their levels (the panel's field used)."""
		if self.off:
			self.session.note("info", f"cancel partial back for {len(self.off)} bracket(s) whose line was removed")
		self.off.clear()

	def _skip(self, b: Bracket) -> bool:
		"""Being handled, handled, or its line removed: no line, no trigger."""
		e = b.entry.id
		return e in self.jobs or e in self.done or e in self.off

	def advance(self) -> None:
		"""Each frame: partly filled entries at their level -> their job starts; the jobs move on; the symbols with a
		partly filled entry keep their quotes (Session.watch), the chart may show another one."""
		session = self.session
		now = self.clock()
		watch = {job.bracket.entry.symbol for job in self.jobs.values()}
		if self.pct() > 0 and session.ready:
			for b in brackets(session.orders.values()):
				if not b.partly_filled or self._skip(b) or not bracket.own(b.entry.id):
					continue
				watch.add(b.entry.symbol)
				level = self.level(b)
				q = session.quotes.get(b.entry.symbol)
				if level is not None and q is not None and reached(b.entry.side, level, q.bid, q.ask):
					self._start(b, level, now)
		session.watch(watch)
		for entry_id in list(self.jobs):
			self._step(entry_id, now)
		live = {o.id for o in session.orders.values()}
		self.pcts = {k: v for k, v in self.pcts.items() if k in live}
		self.off &= live

	def _start(self, b: Bracket, level: float, now: float) -> None:
		e = b.entry
		self.jobs[e.id] = Job(b, now + WAIT)
		self.session.send(CancelOrder(id=e.id))
		self.session.note("info", f"{e.symbol}: cancel partial at {_price(level)}: {e.filled_qty:g} of "
			f"{e.qty:g} filled, the rest of {e.id} cancelled; exits for {e.filled_qty:g} follow")

	def _step(self, entry_id: str, now: float) -> None:
		job = self.jobs[entry_id]
		session = self.session
		b = job.bracket
		entry = session.orders.get(entry_id, b.entry)
		legs = [session.orders.get(o.id, o) for o in (b.take_profit, b.stop_loss)]
		stop = ""
		if not session.ready:
			stop = "the connection to the gateway was lost"
		elif any(o.filled_qty or o.status == "filled" for o in legs):
			stop = "an exit filled meanwhile"
		elif entry.status == "filled":
			self._finish(entry_id)
			session.note("info", f"{entry.symbol}: {entry_id} filled completely before its cancel: its bracket stays")
			return
		elif entry.status in FINAL:
			if job.entry_final_at is None:
				job.entry_final_at = now
			working = [o for o in legs if o.status not in FINAL]
			if (not job.legs_cancelled and entry.filled_qty > 0 and len(working) == 2
					and all(o.qty == entry.filled_qty for o in working)):
				self._finish(entry_id)           # the broker kept the exits, sized to the shares bought
				session.note("info", f"{entry.symbol}: the rest of {entry_id} cancelled; its take profit and stop "
					f"loss stay, kept by the broker for the {entry.filled_qty:g} shares bought")
				return
			if not working:
				self._finish(entry_id)
				if entry.filled_qty <= 0:
					session.note("info", f"{entry.symbol}: {entry_id} cancelled, nothing filled: no exits needed")
					return
				oco = exits(b, entry.filled_qty, bracket.new_id())
				session.send(oco)
				session.note("info", f"{entry.symbol}: exits for the {entry.filled_qty:g} shares filled: take profit "
					f"{_price(oco.take_profit)}, stop loss {_price(oco.stop_loss)} ({oco.id})")
				return
			if not job.legs_cancelled and now - job.entry_final_at >= LEGS_WAIT:
				job.legs_cancelled = True        # (once) the broker kept them for the shares bought
				for o in working:
					session.send(CancelOrder(id=o.id))
				session.note("info", f"{entry.symbol}: {', '.join(o.id for o in working)} still working, cancelled too")
		if not stop and now > job.deadline:
			stop = f"the entry and its exits were not final within {WAIT:g} s"
		if stop:
			self._finish(entry_id)
			session.note("warning", f"{entry.symbol}: cancel partial stopped, no exits sent: {stop}. Check the "
				"position's exits (Add Bracket protects shares without exits).")

	def _finish(self, entry_id: str) -> None:
		self.jobs.pop(entry_id, None)
		self.done.add(entry_id)
