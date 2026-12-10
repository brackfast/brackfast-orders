"""Bar series of one symbol and timeframe: history from the gateway, then live 1m bars folded in.

The gateway sends live 1m bars only (forming and complete). A higher timeframe bucket is built
from its minutes; the newest history bar (the bucket that was forming when the history came)
stays the base, and only minutes from the moment the history arrived are added to it, so its
earlier minutes are not counted twice.
"""
from __future__ import annotations

import re
from bisect import bisect_left
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

from brackfast_gateway.protocol import Bar, BarData

NY = ZoneInfo("America/New_York")
CHART_TIMEFRAMES = ("1m", "5m", "15m", "1h", "1D")     # the chart's buttons; any N minutes / N hours works too
SOURCE_MINUTES = (60, 30, 15, 5, 1)                    # intervals the gateways deliver (minutes); others are built
REGULAR_OPEN = (9 * 60 + 30) * 60                      # 9:30 New York, seconds after midnight
CORRECTABLE = timedelta(minutes=5)                      # complete bars (and corrections) still change bars this far back
DAYS = ("1D", "1W", "1M")                              # a day, a week (from Monday), a month: built from daily bars
DAY_UNITS = {"D": 365, "W": 52, "M": 12}               # N days (trading days), weeks, months: N up to these
_MONDAY = 4                                             # 1970-01-05, a Monday, as days since 1970-01-01


def day_unit(timeframe: str) -> tuple[int, str] | None:
	"""(N, "D" / "W" / "M") for a timeframe of N days, weeks or months ("2D", "3W", "6M"); None for others."""
	m = re.fullmatch(r"(\d+)([DWM])", timeframe)
	if m is None or not 1 <= int(m.group(1)) <= DAY_UNITS[m.group(2)]:
		return None
	return int(m.group(1)), m.group(2)


def is_days(timeframe: str) -> bool:
	"""Whether a timeframe is built from daily bars (N days, weeks or months): no trading hours, dates only."""
	return day_unit(timeframe) is not None


def timeframe_seconds(timeframe: str) -> int:
	"""Length of a timeframe: "<N>m" (1 - 1440), "<N>h" (1 - 24), "<N>D" (1 - 365), "<N>W" (1 - 52) or "<N>M"
	(1 - 12; a month: 31 days, its longest). ValueError for anything else."""
	unit = day_unit(timeframe)
	if unit is not None:
		return unit[0] * {"D": 86400, "W": 7 * 86400, "M": 31 * 86400}[unit[1]]
	m = re.fullmatch(r"(\d+)(m|h)", timeframe)
	if m is not None:
		n, unit_ = int(m.group(1)), m.group(2)
		if unit_ == "m" and 1 <= n <= 1440:
			return n * 60
		if unit_ == "h" and 1 <= n <= 24:
			return n * 3600
	raise ValueError(f"timeframe {timeframe!r}: <N>m, <N>h, <N>D, <N>W or <N>M")


def source_timeframe(timeframe: str, regular: bool = False) -> str:
	"""The interval to request for a timeframe: the largest one the gateways deliver that divides it (and,
	for regular hours, 9:30): 45m from 15m bars, 7m from 1m bars, 4h from 1h bars."""
	if is_days(timeframe):
		return "1D"
	minutes = timeframe_seconds(timeframe) // 60
	for c in SOURCE_MINUTES:
		if minutes % c == 0 and (not regular or REGULAR_OPEN // 60 % c == 0):
			return "1h" if c == 60 else f"{c}m"
	return "1m"


REGULAR, PRE, POST = 0, 1, 2
_NY_OFFSETS: dict[int, int] = {}                 # UTC day -> New York's UTC offset that day (seconds)


def ny_offset(epoch: float) -> int:
	"""New York's UTC offset (seconds) on the UTC day of ``epoch``."""
	day = int(epoch // 86400)
	off = _NY_OFFSETS.get(day)
	if off is None:
		noon = datetime.fromtimestamp(day * 86400 + 43200, timezone.utc)
		off = _NY_OFFSETS[day] = int(noon.astimezone(NY).utcoffset().total_seconds())
	return off


def session_kinds(t: np.ndarray) -> np.ndarray:
	"""Per bar start (epoch seconds): REGULAR, PRE (before 9:30 New York) or POST (from 16:00)."""
	days = (t // 86400).astype(np.int64)
	offsets = np.empty(len(t))
	for day in np.unique(days):
		offsets[days == day] = ny_offset(int(day) * 86400)
	minute = ((t + offsets) % 86400) // 60
	return np.where(minute < 9 * 60 + 30, PRE, np.where(minute >= 16 * 60, POST, REGULAR))


def bucket(ts: datetime, timeframe: str, regular: bool = False) -> datetime:
	"""Start of the bar ``ts`` belongs to. Intraday: counted from New York midnight (for the gateway's
	intervals the same as UTC, the offset being whole hours), with regular hours from 9:30, so the
	session's first bar starts at the open (hourly: 9:30, 10:30, ...). Daily: New York midnight; weekly: Monday's,
	monthly: the first day's. N of them counted from a fixed start, so a bar's start depends on its time alone: N
	months from January 1970 (3M: quarters, 12M: years), N weeks from Monday 5 Jan 1970, N days as N weekdays from
	then (holidays are not known: such a bar has fewer days)."""
	unit = day_unit(timeframe)
	if unit is not None:
		n, kind = unit
		ny = ts.astimezone(NY).date()
		if (n, kind) == (1, "D"):
			start = ny                                         # a day: its date (a weekend's too)
		elif kind == "M":
			k = (ny.year - 1970) * 12 + ny.month - 1
			k -= k % n
			start = date(1970 + k // 12, k % 12 + 1, 1)
		else:
			days = (ny - date(1970, 1, 1)).days - _MONDAY       # days since that Monday
			if kind == "W":
				weeks = days // 7
				start = date(1970, 1, 5) + timedelta(weeks=weeks - weeks % n)
			else:
				week, wd = divmod(days, 7)
				k = week * 5 + min(wd, 4)                      # weekdays since then (a weekend: its Friday)
				k -= k % n
				start = date(1970, 1, 5) + timedelta(days=k // 5 * 7 + k % 5)
		return datetime(start.year, start.month, start.day, tzinfo=NY).astimezone(timezone.utc)
	step = timeframe_seconds(timeframe)
	epoch = int(ts.timestamp())
	offset = ny_offset(epoch)
	local = epoch + offset
	start = local - local % 86400 + (REGULAR_OPEN if regular else 0)    # counted from that day's midnight (or 9:30):
	start += (local - start) // step * step                             # steps not dividing a day must not drift
	return datetime.fromtimestamp(start - offset, timezone.utc)


def is_regular(ts: datetime) -> bool:
	return int(session_kinds(np.array([ts.timestamp()]))[0]) == REGULAR


class Series:
	"""``regular``: regular trading hours only (9:30 - 16:00 New York) for intraday timeframes; hourly
	bars are then built from 30-minute bars, starting at 9:30."""

	def __init__(self, symbol: str, timeframe: str, regular: bool = False) -> None:
		timeframe_seconds(timeframe)             # ValueError for an unknown one
		self.symbol = symbol
		self.timeframe = timeframe
		self.regular = regular and not is_days(timeframe)
		self.name = ""                          # the instrument's name from the gateway (Bars.name), "" unknown
		self.ts: list[datetime] = []
		self.rows: list[list[float]] = []        # [open, high, low, close, volume]
		self.loaded = False
		self.error = ""
		self.version = 0
		self.loads = 0                           # set_history calls: a new load (the chart fits again)
		self.prepended = 0                       # bars put in front since the last load (the chart's view moves)
		self._cutoff: datetime | None = None     # minutes before this are in the history already
		self._base: dict[datetime, list[float]] = {}     # bucket -> its history bar
		self._minutes: dict[datetime, dict[datetime, Bar]] = {}
		self._arrays: tuple[int, dict[str, np.ndarray]] | None = None

	@property
	def source_timeframe(self) -> str:
		"""The interval to request (the bars are built from it when it is shorter)."""
		return source_timeframe(self.timeframe, self.regular)

	def _buckets(self, bars: list[BarData]) -> tuple[list[datetime], list[list[float]]]:
		"""Bars of the source timeframe into this one's buckets (regular hours: the others left out)."""
		if self.regular:
			bars = [b for b in bars if is_regular(b.ts)]
		ts: list[datetime] = []
		rows: list[list[float]] = []
		for b in bars:
			key = bucket(b.ts, self.timeframe, self.regular)
			if ts and ts[-1] == key:
				r = rows[-1]
				r[1], r[2], r[3], r[4] = max(r[1], b.high), min(r[2], b.low), b.close, r[4] + b.volume
			else:
				ts.append(key)
				rows.append([b.open, b.high, b.low, b.close, b.volume])
		return ts, rows

	def set_history(self, bars: list[BarData], received: datetime, error: str = "") -> None:
		"""The newest bars (the first load, or again after a reconnect); older ones follow with prepend."""
		self.ts, self.rows = self._buckets(bars)
		self.loads += 1
		self.prepended = 0
		self.error = error
		self.loaded = True
		self._cutoff = received.replace(second=0, microsecond=0)
		self._base = {self.ts[-1]: list(self.rows[-1])} if self.ts else {}
		early, self._minutes = self._minutes, {}
		for minutes in early.values():           # arrived before the history: folded in now
			for bar in minutes.values():
				self.add(bar)
		self.version += 1

	def clear(self) -> None:
		"""No bars, not loaded (the beta on a live account: the bars of an account before it go too)."""
		self.ts, self.rows = [], []
		self.loaded, self.error = False, ""
		self._base, self._minutes = {}, {}
		self.version += 1

	def prepend(self, bars: list[BarData]) -> int:
		"""Older bars, loaded after the first screenful: put before the ones there (only buckets that
		end before the first one). Returns how many bars were added; ``prepended`` counts them all."""
		ts, rows = self._buckets(bars)
		if self.ts:
			keep = [i for i, t in enumerate(ts) if t < self.ts[0]]
			ts, rows = [ts[i] for i in keep], [rows[i] for i in keep]
		if not ts:
			return 0
		self.ts = ts + self.ts
		self.rows = rows + self.rows
		self.prepended += len(ts)
		self.version += 1
		return len(ts)

	def add(self, bar: Bar) -> None:
		"""A live 1m bar: forming (the trades so far) or complete (the broker's own bar, sent just after the minute,
		and its corrections). A complete bar replaces the minute's forming bars also when the next minute (or bucket)
		has begun already, up to ``CORRECTABLE`` back; a forming bar never replaces a complete one."""
		if self.regular and not is_regular(bar.ts):
			return                               # pre- / post-market: not on a regular hours chart
		if self.loaded and self._cutoff is not None and bar.ts < self._cutoff:
			# in the history already. 1m: the official bar of the history's last minute, and corrections of the last
			# minutes, replace their row (the minute whole); a higher timeframe's history bucket has no minutes to redo
			if self.timeframe != "1m" or not self.ts or (bar.ts < self.ts[-1] and not bar.complete):
				return
		key = bucket(bar.ts, self.timeframe, self.regular)
		known = self._minutes.get(key, {}).get(bar.ts)
		if known is not None and known.complete and not bar.complete:
			return                               # a late forming bar after the official one
		if not self.loaded:
			self._minutes.setdefault(key, {})[bar.ts] = bar
			return
		if not self.ts or key > self.ts[-1]:
			self._minutes.setdefault(key, {})[bar.ts] = bar
			self.ts.append(key)
			self.rows.append(self._build(key))
			keep = bucket(bar.ts - CORRECTABLE, self.timeframe, self.regular)
			for old in [k for k in self._minutes if k < keep]:
				del self._minutes[old]           # finished buckets keep their row; the recent ones stay correctable
			self._base = {k: v for k, v in self._base.items() if k >= keep}
		elif key == self.ts[-1]:
			self._minutes.setdefault(key, {})[bar.ts] = bar
			self.rows[-1] = self._build(key)
		else:
			# an earlier bucket: Alpaca's bar of the minute before arrives a few seconds into the next one, after
			# that one's first forming bar (and corrections come later still)
			if bar.ts < self.ts[-1] - CORRECTABLE or (key not in self._minutes and not (self.timeframe == "1m"
					and bar.complete)):
				return                           # too old, or a bucket from the history: ignored
			i = bisect_left(self.ts, key)
			if i == len(self.ts) or self.ts[i] != key:
				return
			self._minutes.setdefault(key, {})[bar.ts] = bar
			self.rows[i] = self._build(key)
		self.version += 1

	def _build(self, key: datetime) -> list[float]:
		minutes = [self._minutes[key][t] for t in sorted(self._minutes[key])]
		base = self._base.get(key)
		if self.timeframe == "1m":
			m = minutes[-1]                      # the newest state of the minute replaces the row
			if base is None or m.complete:       # complete: the broker's bar of the whole minute
				return [m.open, m.high, m.low, m.close, m.volume]
			# the history's last minute, live from the subscription on (mid-minute): its open and extremes stay,
			# the volume the larger (the history counted the minute from its start)
			return [base[0], max(base[1], m.high), min(base[2], m.low), m.close, max(base[4], m.volume)]
		o = base[0] if base else minutes[0].open
		h = max([m.high for m in minutes] + ([base[1]] if base else []))
		l = min([m.low for m in minutes] + ([base[2]] if base else []))
		v = sum(m.volume for m in minutes) + (base[4] if base else 0.0)
		return [o, h, l, minutes[-1].close, v]

	@property
	def last_close(self) -> float | None:
		return self.rows[-1][3] if self.rows else None

	def arrays(self) -> dict[str, np.ndarray]:
		"""numpy arrays (x = bar index; t = epoch seconds), rebuilt only when the series changed."""
		if self._arrays is None or self._arrays[0] != self.version:
			data = np.array(self.rows, dtype=np.float64).reshape(-1, 5)
			self._arrays = (self.version, {
				"x": np.arange(len(self.rows), dtype=np.float64),
				"t": np.array([t.timestamp() for t in self.ts], dtype=np.float64),
				"open": data[:, 0].copy(), "high": data[:, 1].copy(), "low": data[:, 2].copy(),
				"close": data[:, 3].copy(), "volume": data[:, 4].copy(),
			})
		return self._arrays[1]


def lookback_limit(timeframe: str) -> int:
	"""How many bars a chart loads."""
	seconds = timeframe_seconds(timeframe)
	return 2000 if seconds <= 300 else 1500 if seconds < 86400 else 1000
