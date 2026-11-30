"""IB news (2026-11-28): ibkrio's news providers and historical news (paged backwards, repeats left out, the broad
tape for the whole market) and the IB connector's answer to GetNews. No gateway."""
from datetime import datetime, timezone
from types import SimpleNamespace

from brackfast_gateway.protocol import GetNews, News
from ibkrio.decoder import Decoder
from ibkrio.market_data import MarketDataClient, headline_of, news_text, news_time
from ibkrio.models import NewsArticle
from ibkrio.models.ib import (
	Contract, ContractDetails, HistoricalNews, HistoricalNewsEnd, NewsProvider, NewsProviders,
)
from ibkrio.protocol import In, Out

from test_ib_connector import connector

UTC = timezone.utc


def test_decoding_the_news_messages():
	d = Decoder(178)
	assert d.decode([str(In.NEWS_PROVIDERS), "2", "BRFG", "Briefing.com General Market Columns", "DJ-N", "Dow Jones"]) == \
		NewsProviders([NewsProvider("BRFG", "Briefing.com General Market Columns"), NewsProvider("DJ-N", "Dow Jones")])
	news = d.decode([str(In.HISTORICAL_NEWS), "7", "2026-11-27 18:09:00.0", "DJ-N", "DJ-N$1fe8e136", "{A:800015:L:en}Apple up"])
	assert news == HistoricalNews(7, "2026-11-27 18:09:00.0", "DJ-N", "DJ-N$1fe8e136", "{A:800015:L:en}Apple up")
	assert d.decode([str(In.HISTORICAL_NEWS_END), "7", "1"]) == HistoricalNewsEnd(7, True)
	assert headline_of(news.headline) == "Apple up" and headline_of("No metadata {x}") == "No metadata {x}"
	assert news_time(news.time) == datetime(2026, 11, 27, 18, 9, tzinfo=UTC)
	assert news_text(datetime(2026, 11, 27, 13, 9, tzinfo=timezone.utc)) == "2026-11-27 13:09:00.0"


class FakeClient:
	"""Answers reqHistoricalNews from ``pages`` (one list of (time, id, headline) per request; ("more", list): IB
	says it has more) and reqNewsProviders with ``providers``."""

	def __init__(self, pages, providers=("BRFG", "DJ-N")):
		self.pages = list(pages)
		self.providers = providers
		self.sent: list[tuple] = []

	def send(self, *fields):
		self.sent.append(fields)

	async def collect(self, send, item=(), end=(), **kw):
		send(1)
		page = self.pages.pop(0) if self.pages else []
		more = isinstance(page, tuple)
		page = page[1] if more else page
		return [HistoricalNews(1, t, "DJ-N", i, h) for t, i, h in page] + [HistoricalNewsEnd(1, more)]

	async def collect_global(self, fields, item=(), end=(), **kw):
		self.sent.append(fields)
		return [NewsProviders([NewsProvider(c, c) for c in self.providers])]


def market(client, contracts=None) -> MarketDataClient:
	return MarketDataClient(client, contracts or SimpleNamespace())


async def test_history_paged_backwards_without_repeats():
	client = FakeClient([
		("more", [("2026-11-27 18:00:00.0", "a", "{A:1}Third"), ("2026-11-27 17:00:00.0", "b", "Second"),
			("2026-11-27 17:00:00.0", "b2", "{A:2}Second")]),                      # the same story under another id
		("more", [("2026-11-27 17:00:00.0", "b", "Second"), ("2026-11-26 12:00:00.0", "c", "First")]),
		("more", [("2026-11-20 12:00:00.0", "d", "Too old")]),
		[("2026-11-19 12:00:00.0", "e", "Never asked")],
	])
	start = datetime(2026, 11, 26, 5, tzinfo=UTC)
	found = await market(client).historical_news(42, ["BRFG", "DJ-N"], start=start, limit=50)
	assert [m.article_id for m in found] == ["a", "b", "c"]                       # newest first, b2 and d left out
	first, second = client.sent[0], client.sent[1]
	assert first[:3] == (Out.REQ_HISTORICAL_NEWS, 1, 42) and first[3] == "BRFG+DJ-N"
	assert first[4] == "" and first[5] == ""                                      # no start: IB answers newest first
	assert second[5] == "2026-11-27 17:00:00.0"                                   # the next page ends at the oldest
	assert len(client.sent) == 3                                                  # past the start: no fourth request
	limited = await market(FakeClient([("more", [("2026-11-27 18:00:00.0", "a", "A"), ("2026-11-27 17:00:00.0", "b", "B")])])
		).historical_news(42, ["BRFG"], limit=1)
	assert [m.article_id for m in limited] == ["a"]


async def test_news_per_symbol_and_from_the_broad_tape():
	def details(con_id, symbol, sec_type="STK"):
		return ContractDetails(contract=Contract(con_id=con_id, symbol=symbol, sec_type=sec_type))

	async def resolve_many(symbols):
		return {s: details(100 + k, s) for k, s in enumerate(symbols)}

	asked_tapes = []

	async def contract_details(contract):
		asked_tapes.append(contract.symbol)
		return [details(900, contract.symbol, "NEWS")] if contract.symbol == "BRFG:BRFG_ALL" else []

	contracts = SimpleNamespace(resolve_many=resolve_many, details=contract_details)
	client = FakeClient([[("2026-11-27 18:00:00.0", "x", "{A:1}Both"), ("2026-11-27 16:00:00.0", "y", "Apple only")],
		[("2026-11-27 18:00:00.0", "x", "Both")]])
	data = market(client, contracts)
	found = await data.get_news(["AAPL", "NVDA"], limit=10)
	assert [(n.id, n.headline, n.symbols) for n in found] == [("x", "Both", ["AAPL", "NVDA"]), ("y", "Apple only", ["AAPL"])]
	assert isinstance(found[0], NewsArticle) and found[0].source == "DJ-N"
	assert found[0].created_at == datetime(2026, 11, 27, 18, tzinfo=UTC)
	client.pages = [[("2026-11-27 19:00:00.0", "t", "Market wrap")]]
	tape = await data.get_news([], limit=10)                                      # none: the providers' broad tapes
	assert [(n.id, n.symbols) for n in tape] == [("t", [])]
	assert asked_tapes == ["BRFG:BRFG_ALL", "DJ-N:DJ-N_ALL"]                      # DJ-N has none: left out
	assert client.sent[-1][2] == 900 and client.sent[-1][3] == "BRFG"
	await data.get_news([], limit=10)
	assert len(asked_tapes) == 2                                                   # the tapes' conIds kept
	try:
		await market(FakeClient([], providers=())).get_news(["AAPL"])
		raise AssertionError("no providers: an error")
	except Exception as exc:
		assert "no news providers" in str(exc)


async def test_the_connector_answers_get_news():
	conn, sent = connector()
	asked = []

	async def get_news(symbols, limit=50, start=None):
		asked.append((symbols, limit, start))
		if symbols == ["BAD"]:
			raise RuntimeError("IB: no permission")
		return [NewsArticle(id="x", headline="Both", created_at=datetime(2026, 11, 27, 18, tzinfo=UTC),
			symbols=symbols, source="DJ-N")]

	conn.ibkr.data = SimpleNamespace(get_news=get_news)
	start = datetime(2026, 11, 25, 5, tzinfo=UTC)
	await conn._command(GetNews(request_id=3, symbols=["aapl"], limit=9999, start=start))
	answer = sent[-1]
	assert isinstance(answer, News) and answer.request_id == 3 and not answer.text
	assert (answer.items[0].id, answer.items[0].headline, answer.items[0].source, answer.items[0].symbols) == \
		("x", "Both", "DJ-N", ["AAPL"])
	assert asked[-1] == (["AAPL"], 500, start)                                    # NEWS_MAX at most
	await conn._command(GetNews(request_id=4, symbols=["BAD"]))
	assert sent[-1].items == [] and sent[-1].text == "IB: no permission"
