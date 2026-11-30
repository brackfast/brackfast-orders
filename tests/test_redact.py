"""Nothing secret in the log: the license key and account numbers are taken out of every line."""
import logging

from brackfast_orders import redact
from ibkrio.config import mask_account as ib_mask


def test_mask_account():
	assert redact.mask_account("PA3QXYZ12345") == "PA…345" and redact.mask_account("abc") == "…"
	assert ib_mask("DU1234567") == "DU…567" and ib_mask("") == ""


def test_log_lines_cleaned(caplog):
	logger = logging.getLogger("test_redact")
	handler = logging.Handler()
	lines = []
	handler.emit = lambda record: lines.append(handler.format(record))
	redact.install(handler)
	logger.addHandler(handler)
	try:
		redact.secret("LS-KEY-0123-4567-89AB", "license key")
		redact.account("PA3QXYZ12345")
		redact.account("ab")                                     # too short to take out: words would go
		logger.warning("activate %s for %s", "LS-KEY-0123-4567-89AB", "PA3QXYZ12345")
		try:
			raise ValueError("account PA3QXYZ12345 refused")
		except ValueError:
			logger.exception("failed")
		logger.warning("about the stable lab")
	finally:
		logger.removeHandler(handler)
	assert lines[0] == "activate <license key> for PA…345"
	assert "PA3QXYZ12345" not in "\n".join(lines)
	assert lines[2] == "about the stable lab"


def test_welcome_logs_the_account_shortened():
	import asyncio
	from brackfast_gateway.protocol import Welcome
	from brackfast_orders.session import Session
	from brackfast_orders.connectors.base import Connector

	class Conn(Connector):
		def __init__(self):
			super().__init__("fake://")

		async def run(self, on_message, on_state):
			pass

		def send(self, command):
			return True

		async def stop(self):
			pass

	session = Session(Conn())
	session._on_message(Welcome(protocol=1, gateway="g", broker="alpaca", environment="paper", account="PA3QXYZ98765"))
	assert any("PA…765" in line.text for line in session.log)
	assert not any("PA3QXYZ98765" in line.text for line in session.log)
