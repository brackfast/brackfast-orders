"""Connector to the Brackfast Gateway (or any gateway speaking the protocol natively)."""
from __future__ import annotations

import asyncio
import logging

import aiohttp

from brackfast_gateway.protocol import PROTOCOL_VERSION, Hello, decode_gateway, encode

from .base import Connector, OnMessage, OnState

log = logging.getLogger("brackfast_orders.gateway")


class GatewayConnector(Connector):
	kind = "brackfast-gateway"

	def __init__(self, address: str, *, client: str = "brackfast-orders", min_backoff: float = 1.0,
			max_backoff: float = 10.0) -> None:
		super().__init__(address)
		self.client = client
		self._min_backoff = min_backoff
		self._max_backoff = max_backoff
		self._outbox: asyncio.Queue[bytes] | None = None
		self._ws: aiohttp.ClientWebSocketResponse | None = None
		self._closing = False

	def send(self, command) -> bool:
		if self._outbox is None:
			return False
		self._outbox.put_nowait(encode(command))
		return True

	async def stop(self) -> None:
		self._closing = True
		if self._ws is not None:
			await self._ws.close()

	async def run(self, on_message: OnMessage, on_state: OnState) -> None:
		backoff = self._min_backoff
		async with aiohttp.ClientSession() as session:
			while not self._closing:
				try:
					ws = await session.ws_connect(self.address, heartbeat=20.0, max_msg_size=64 * 1024 * 1024)
				except asyncio.CancelledError:
					raise
				except Exception as exc:
					on_state(False, f"cannot reach {self.address}: {exc.__class__.__name__}")
				else:
					backoff = self._min_backoff
					await self._serve(ws, on_message, on_state)
				if self._closing:
					break
				await asyncio.sleep(backoff)
				backoff = min(backoff * 2, self._max_backoff)

	async def _serve(self, ws: aiohttp.ClientWebSocketResponse, on_message: OnMessage, on_state: OnState) -> None:
		self._ws, self._outbox = ws, asyncio.Queue()
		writer = asyncio.create_task(self._write(ws, self._outbox))
		await ws.send_bytes(encode(Hello(protocol=PROTOCOL_VERSION, client=self.client)))
		self.connected = True
		on_state(True, f"connected to {self.address}")
		reason = ""
		try:
			while True:
				msg = await ws.receive()
				if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED,
						aiohttp.WSMsgType.ERROR):
					reason = msg.extra if isinstance(msg.extra, str) and msg.extra else ""
					break
				if msg.type != aiohttp.WSMsgType.BINARY:
					continue
				try:
					message = decode_gateway(msg.data)
				except Exception as exc:
					log.warning("undecodable message from the gateway: %s", exc)
					continue
				try:
					on_message(message)
				except Exception:
					log.exception("handling %s failed", type(message).__name__)
		finally:
			writer.cancel()
			self._ws = self._outbox = None
			self.connected = False
			if not ws.closed:
				await ws.close()
			on_state(False, f"disconnected from {self.address}{f' ({reason})' if reason else ''}")

	@staticmethod
	async def _write(ws: aiohttp.ClientWebSocketResponse, outbox: asyncio.Queue[bytes]) -> None:
		while True:
			await ws.send_bytes(await outbox.get())
