"""Connector: how Brackfast reaches a broker. Always through a gateway, never the broker's API.

Brackfast's model is the gateway protocol (``brackfast_gateway.protocol``): every connector delivers
protocol messages (Welcome, Status, Account, Position, Order, Fill, Reply, Bars, Bar, Quote,
Event) and takes protocol commands (SubmitBracket, ReplaceOrder, CancelOrder, ...). The one connector is
GatewayConnector (the Brackfast Gateway, for Alpaca and Interactive Brokers; until 2026-12-07 there was an IB
Gateway connector here too, now the gateway's ib.py).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable

OnMessage = Callable[[Any], None]
OnState = Callable[[bool, str], None]          # (connected, text)


class Connector(ABC):
	kind: str = ""                             # "brackfast-gateway"

	def __init__(self, address: str) -> None:
		self.address = address
		self.connected = False

	@property
	def endpoint(self) -> str:
		"""Where it connects, as shown to the user (the gateway's ws:// address; IB: host:port, not its config file)."""
		return self.address

	@abstractmethod
	async def run(self, on_message: OnMessage, on_state: OnState) -> None:
		"""Connect and stay connected (reconnecting) until ``stop``; messages go to on_message."""

	@abstractmethod
	def send(self, command: Any) -> bool:
		"""Queue a command; False when not connected."""

	@abstractmethod
	async def stop(self) -> None:
		...
