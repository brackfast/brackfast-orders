"""The account part of a gateway connection: orders, positions, the account, the replies to commands, and the checks a
trading command passes before it goes out (paper only, the daily loss limit).

A mix-in: Brackfast Orders' ``Session`` is one, and Brackfast Charts' ``DataSession`` (which sends no orders unless
asked to: its Settings) takes it too. The host gives ``lock`` (held around ``account_message``), ``note(level,
text)``, ``connected`` and ``welcome``; it calls ``init_account`` in its ``__init__``, ``account_welcome`` on a
Welcome, ``clear_account`` on a disconnect and ``account_message`` for every message. No imgui, no network.
"""
from __future__ import annotations

import re
import time
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from brackfast_gateway.protocol import FINAL, Account, Fill, Order, Position, Reply, Welcome

from . import edition

NY = ZoneInfo("America/New_York")
OPENING = ("SubmitBracket", "SubmitOrder")      # commands that can open a position (the daily loss limit)
TRADING = ("SubmitBracket", "SubmitOco", "SubmitOrder", "ReplaceOrder", "CancelOrder", "CancelAll", "ClosePosition",
	"FlattenAll")
NO_REASON = "no reason given"


def reason(text: str) -> str:
	"""A broker's rejection text, readable: IB's "Order rejected - reason:" and its HTML line breaks taken out."""
	text = re.sub(r"<br\s*/?>", " ", text or "", flags=re.I)
	text = re.sub(r"^\s*Order rejected\s*-\s*reason:\s*", "", text, flags=re.I)
	return " ".join(text.split())


def is_trading(command: Any) -> bool:
	"""A command that places, changes or cancels orders or closes positions."""
	return type(command).__name__ in TRADING


class AccountState:
	def init_account(self) -> None:
		self.account: Account | None = None
		self.positions: dict[str, Position] = {}
		self.orders: dict[str, Order] = {}
		self.replies: dict[str, Reply] = {}      # newest reply per order id / symbol
		self.refused_moves: dict[str, float] = {}    # order id -> when a ReplaceOrder for it was refused (monotonic)
		self.alerts: dict[str, str] = {}         # order id -> why it was refused / rejected (the UI shows, then clears)
		self._sent: set[str] = set()             # ids of the orders submitted in this run: their rejections are shown
		self.daily_loss_limit = 0.0              # dollars (the settings); 0: none
		self._loss_hit: tuple[date, float] | None = None    # (New York day, limit) when the limit was reached

	# -- what the account allows --------------------------------------------------------

	@property
	def environment(self) -> str:
		return self.welcome.environment if self.welcome is not None and self.connected else ""

	@property
	def open_blocked(self) -> str:
		"""Why new positions can't be opened on this account ("" when they can): the daily loss limit reached."""
		return self.loss_blocked()

	@property
	def day_pl(self) -> float | None:
		"""The account's profit / loss today: its equity against the previous close (None: not known)."""
		a = self.account
		if not self.connected or a is None or a.last_equity <= 0:
			return None
		return a.equity - a.last_equity

	def loss_blocked(self, today: date | None = None) -> str:
		"""Why the daily loss limit blocks new positions ("" when it does not). Reached once, it holds for the rest
		of the New York day, even if the loss shrinks again; a changed limit is looked at anew."""
		limit = self.daily_loss_limit
		if limit <= 0:
			return ""
		today = today or datetime.now(NY).date()
		pl = self.day_pl
		if pl is not None and pl <= -limit and self._loss_hit != (today, limit):
			self._loss_hit = (today, limit)
			self.note("warning", f"daily loss limit reached: {pl:+,.2f} today (limit {limit:,.0f}); no new positions "
				"until tomorrow")
		if self._loss_hit == (today, limit):
			return f"Daily loss limit {limit:,.0f} reached: no new positions today (exits still go)"
		return ""

	def trading_refused(self, command: Any, refused: str = "") -> bool:
		"""Checks a trading command before it goes out: True when it must not (noted, and shown as the order's alert):
		not a paper account (``refused``: the host's own reason, else edition's), or an opening one with the daily loss
		limit reached. A submit that passes is remembered: its rejection is shown."""
		name = type(command).__name__
		if refused or self.environment != "paper":
			why = refused or f"{edition.PAPER_ONLY}: not connected to a paper account"
			if hasattr(command, "id"):
				with self.lock:
					self.alerts[command.id] = f"not sent: {why}"
			self.note("error", f"{name} not sent: {why}")
			return True
		if name in OPENING and (why := self.loss_blocked()):
			with self.lock:
				self.alerts[command.id] = f"not sent: {why}"
			self.note("error", f"{name} {command.id} not sent: {why}")
			return True
		if name.startswith("Submit"):
			with self.lock:
				self._sent.add(command.id)
		return False

	# -- views (call with the lock held) ------------------------------------------------

	def working_orders(self, symbol: str | None = None) -> list[Order]:
		return [o for o in self.orders.values() if o.status not in FINAL and (symbol is None or o.symbol == symbol)]

	# -- from the connector (loop thread, the lock held) --------------------------------

	def account_welcome(self, m: Welcome) -> None:
		"""A Welcome: the gateway sends its orders and positions again."""
		self.positions.clear()
		self.orders.clear()
		if m.environment != "paper":
			self.account = None

	def clear_account(self) -> None:
		"""Disconnected: the state belongs to the gateway, sent again after a reconnect."""
		self.account = None
		self.positions.clear()
		self.orders.clear()

	def account_message(self, m: Any) -> bool:
		"""The account's messages (orders, positions, the account, fills, replies); False for any other."""
		match m:
			case Order():
				old = self.orders.get(m.id)
				self.orders[m.id] = m
				# rejected, or its reason after the status (IB sends it a moment later)
				if m.status == "rejected" and (old is None or old.status != "rejected" or (m.reason and not old.reason)):
					self._rejected(m.id, f"{m.side} {m.qty:g} {m.symbol} {m.type.replace('_', ' ')} "
						f"({m.role.replace('_', ' ')})" if m.role != "simple" else
						f"{m.side} {m.qty:g} {m.symbol} {m.type.replace('_', ' ')}", reason(m.reason) or NO_REASON)
			case Position():
				if m.qty == 0:
					self.positions.pop(m.symbol, None)
				else:
					self.positions[m.symbol] = m
			case Account():
				self.account = m
			case Fill():
				self.note("info", f"fill: {m.side} {m.qty:g} {m.symbol} @ {m.price:g} ({m.role})")
			case Reply():
				self.replies[m.id] = m
				if not m.ok:
					if m.command.startswith("submit"):
						self._rejected(m.id, m.command.replace("submit_", "").replace("_", " ") + " " + m.id, m.text,
							"refused")
					else:
						self.note("warning", f"{m.command} {m.id} refused: {m.text}")
					if m.command == "replace_order":
						self.refused_moves[m.id] = time.monotonic()    # the chart's line back to the order's price
			case _:
				return False
		return True

	def _rejected(self, order_id: str, what: str, why: str, word: str = "rejected") -> None:
		"""An order the broker or the gateway refused: in the log, and shown (alerts) when this run sent it; one
		message per order (a bracket's legs and the refusal's reply count as their order)."""
		base = order_id.rsplit(".", 1)[0] if order_id.endswith((".tp", ".sl")) else order_id
		self.note("error", f"{word}: {what}: {why}")
		shown = self.alerts.get(base)
		# the order's own late reason replaces "no reason given"; a leg's (IB: ParentCancel) does not
		if base in self._sent and (shown is None or order_id == base and shown.endswith(NO_REASON) and why != NO_REASON):
			self.alerts[base] = f"{what}: {why}"
