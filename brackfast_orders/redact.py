"""Nothing secret in the log: the license key and account numbers are taken out of every log line.

The log (brackfast-orders.log, and brackfast-orders.err.txt next to the exe) is meant to be sent along with a question, so it
must not hold what identifies or unlocks an account. ``install`` puts the filter on the log handlers; the license
key (``secret``) and every account number seen (``account``) are registered as they become known. Account numbers
are shortened (PA3…X1Y), the key is replaced completely. The places that write them use ``mask_account`` too.
"""
from __future__ import annotations

import logging
import threading

_lock = threading.Lock()
_values: dict[str, str] = {}                        # what is taken out -> what is written instead


def mask_account(account: str) -> str:
	"""An account number shortened to tell accounts apart without giving it away: PA3QXYZ123 -> PA…123."""
	account = account.strip()
	return f"{account[:2]}…{account[-3:]}" if len(account) > 6 else "…"


def secret(value: str, name: str = "secret") -> None:
	"""A value never to be logged (the license key): replaced by ``<name>``."""
	_add(value, f"<{name}>")


def account(value: str) -> None:
	"""An account number: shortened wherever it shows up."""
	_add(value, mask_account(value))


def _add(value: str, replacement: str) -> None:
	value = (value or "").strip()
	if len(value) >= 6:                              # short strings would take out ordinary words and numbers
		with _lock:
			_values[value] = replacement


def clean(text: str) -> str:
	with _lock:
		values = sorted(_values.items(), key=lambda kv: -len(kv[0]))    # longer first: one may contain another
	for value, replacement in values:
		if value in text:
			text = text.replace(value, replacement)
	return text


class Redactor(logging.Filter):
	"""On a handler: the record's message (its arguments filled in) and exception text cleaned."""

	def filter(self, record: logging.LogRecord) -> bool:
		if _values:
			message = clean(record.getMessage())
			record.msg, record.args = message, None
			if record.exc_info and not record.exc_text:
				record.exc_text = clean(logging.Formatter().formatException(record.exc_info))
			elif record.exc_text:
				record.exc_text = clean(record.exc_text)
		return True


def install(*handlers: logging.Handler) -> None:
	for handler in handlers:
		handler.addFilter(Redactor())
