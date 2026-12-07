"""Brackfast Orders starts the Brackfast Gateway when none runs (brackfast_gateway.autostart): only for the Brackfast
Gateway on this computer, with the setting on."""
from brackfast_orders import settings as settings_mod
from brackfast_orders.app import gateway_starter


def test_gateway_starter():
	s = settings_mod.Settings()
	starter = gateway_starter(s)
	assert starter is not None and (starter.host, starter.port, starter.client) == ("127.0.0.1", 4102, "brackfast-orders")
	s.gateway_port = 4200
	assert gateway_starter(s).port == 4200
	s.gateway_host = "192.168.1.20"
	assert gateway_starter(s) is None                    # another computer's gateway: not ours to start
	s.gateway_host = "localhost"
	assert gateway_starter(s) is not None
	s.start_gateway = False
	assert gateway_starter(s) is None
	s.start_gateway, s.connector = True, "ib-gateway"
	assert gateway_starter(s) is None
