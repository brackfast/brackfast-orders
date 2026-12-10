from datetime import datetime, timedelta, timezone

import pytest

from brackfast_gateway.protocol import Bar, BarData

from brackfast_orders.series import Series, bucket


def ts(h, m, s=0, day=28):
	return datetime(2026, 10, day, h, m, s, tzinfo=timezone.utc)


def bar(t, o, h, l, c, v, complete=False):
	return Bar(symbol="SPY", ts=t, open=o, high=h, low=l, close=c, volume=v, complete=complete)


def test_buckets():
	assert bucket(ts(14, 37, 12), "5m") == ts(14, 35)
	assert bucket(ts(14, 37), "1h") == ts(14, 0)
	assert bucket(ts(3, 0), "1D") == ts(4, 0, day=27)        # 23:00 New York, Oct 27 (EDT)
	assert bucket(ts(15, 0), "1D") == ts(4, 0)
	assert bucket(ts(15, 0), "1W") == ts(4, 0, day=26)          # Wednesday Oct 28 -> Monday Oct 26, New York midnight
	assert bucket(ts(3, 0, day=26), "1W") == ts(4, 0, day=19)   # Sunday 23:00 New York: the week before
	assert bucket(ts(15, 0), "1M") == datetime(2026, 10, 1, 4, 0, tzinfo=timezone.utc)
	assert bucket(datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc), "1M") == datetime(2026, 11, 1, 4, 0, tzinfo=timezone.utc)  # Nov 30, 22:00 EST


def test_weekly_from_daily_bars_and_live_minutes():
	from brackfast_orders.series import source_timeframe
	assert source_timeframe("1W") == source_timeframe("1M") == "1D" and source_timeframe("3h") == "1h"
	s = Series("SPY", "1W", regular=True)
	assert not s.regular                                         # as daily bars: no regular hours
	days = [BarData(ts(4, 0, day=d), 10 + d, 20 + d, 5, 11 + d, 100) for d in (19, 20, 21, 22, 23, 26, 27, 28)]
	s.set_history(days, received=ts(15, 0, 30))
	assert s.ts == [ts(4, 0, day=19), ts(4, 0, day=26)]
	assert s.rows[0] == [29, 43, 5, 34, 500] and s.rows[1] == [36, 48, 5, 39, 300]
	s.add(bar(ts(15, 1), 39, 60, 4, 50, 7))                       # a live minute: into this week's bar
	assert s.rows[1] == [36, 60, 4, 50, 307]


def test_five_minutes_from_history_and_minutes():
	s = Series("SPY", "5m")
	s.add(bar(ts(14, 36), 10, 11, 9, 10.5, 100))               # before the history: kept for later
	s.set_history([BarData(ts(14, 30), 9, 10, 8, 9.5, 1000), BarData(ts(14, 35), 9.5, 10.2, 9.4, 10, 500)],
		received=ts(14, 36, 20))
	# 14:35 bucket: history base (minute 14:35) + the forming minute 14:36
	assert s.rows[-1] == [9.5, 11, 9, 10.5, 600]
	s.add(bar(ts(14, 36), 10, 11.5, 9, 11.2, 150))             # the forming minute changes: no double counting
	assert s.rows[-1] == [9.5, 11.5, 9, 11.2, 650]
	s.add(bar(ts(14, 35), 1, 99, 0, 1, 1, True))               # a minute in the history already: ignored
	assert s.rows[-1][1] == 11.5
	s.add(bar(ts(14, 40), 11, 12, 10.8, 11.9, 70))             # next bucket
	assert s.ts[-1] == ts(14, 40) and s.rows[-1] == [11, 12, 10.8, 11.9, 70]
	assert len(s.rows) == 3


def test_one_minute_upsert():
	s = Series("SPY", "1m")
	s.set_history([BarData(ts(14, 35), 9.5, 10.2, 9.4, 10, 500)], received=ts(14, 36, 5))
	s.add(bar(ts(14, 35), 9.5, 10.3, 9.4, 10.1, 520, True))   # the official bar of the last history minute
	assert s.rows == [[9.5, 10.3, 9.4, 10.1, 520]]
	s.add(bar(ts(14, 36), 10, 10, 10, 10, 5))
	s.add(bar(ts(14, 36), 10, 10.4, 10, 10.3, 9))
	assert s.rows[-1] == [10, 10.4, 10, 10.3, 9] and len(s.rows) == 2
	a = s.arrays()
	assert list(a["x"]) == [0, 1] and a["close"][-1] == pytest.approx(10.3)
	assert s.arrays() is a                                      # cached while unchanged


def test_regular_hours_hourly_from_30m():
	# summer: 9:00 / 9:30 / 10:00 / 10:30 / 16:00 New York = 13:00 / 13:30 / 14:00 / 14:30 / 20:00 UTC
	s = Series("SPY", "1h", regular=True)
	assert s.source_timeframe == "30m"
	bars = [BarData(ts(13, 0), 1, 1, 1, 1, 5),          # pre-market: left out
		BarData(ts(13, 30), 10, 12, 9, 11, 100), BarData(ts(14, 0), 11, 13, 10, 12, 50),     # 9:30 bar
		BarData(ts(14, 30), 12, 12, 11, 11.5, 70),       # 10:30 bar
		BarData(ts(20, 0), 1, 1, 1, 1, 5)]               # post-market: left out
	s.set_history(bars, received=ts(14, 40))
	assert s.ts == [ts(13, 30), ts(14, 30)]
	assert s.rows[0] == [10, 13, 9, 12, 150]
	s.add(bar(ts(20, 5), 1, 1, 1, 1, 9))                  # a post-market minute: not on the chart
	assert len(s.rows) == 2


def test_extended_hours_hourly_on_the_hour():
	s = Series("SPY", "1h")
	assert s.source_timeframe == "1h"
	assert bucket(ts(13, 45), "1h") == ts(13, 0) and bucket(ts(13, 45), "1h", regular=True) == ts(13, 30)


def test_prepend_older_bars():
	s = Series("SPY", "5m")
	s.set_history([BarData(ts(14, 30), 9, 10, 8, 9.5, 1000), BarData(ts(14, 35), 9.5, 10.2, 9.4, 10, 500)],
		received=ts(14, 36, 20))
	added = s.prepend([BarData(ts(14, 20), 1, 2, 0.5, 1.5, 10), BarData(ts(14, 25), 2, 3, 1, 2.5, 20),
		BarData(ts(14, 30), 99, 99, 99, 99, 99)])         # overlaps the first bar: left out
	assert added == 2 and s.prepended == 2
	assert s.ts == [ts(14, 20), ts(14, 25), ts(14, 30), ts(14, 35)]
	assert s.rows[2] == [9, 10, 8, 9.5, 1000]
	s.set_history([BarData(ts(14, 35), 1, 1, 1, 1, 1)], received=ts(14, 36))    # a new load: counts start again
	assert s.prepended == 0 and s.loads == 2


def test_any_minutes_built_from_shorter_bars():
	from brackfast_orders.series import source_timeframe
	assert (source_timeframe("7m"), source_timeframe("45m"), source_timeframe("4h")) == ("1m", "15m", "1h")
	# 7m from 1m bars, counted from New York midnight (summer: 04:00 UTC); 14:00 UTC = 10:00 NY = 600 min
	s = Series("SPY", "7m")
	bars = [BarData(ts(14, m), 10 + m, 11 + m, 9 + m, 10.5 + m, 1) for m in range(0, 10)]
	s.set_history(bars, received=ts(14, 30))
	# 600 / 7 = 85 rest 5: the bucket of 10:00 started at 9:55 (13:55 UTC), the next at 14:02
	assert s.ts == [ts(13, 55), ts(14, 2), ts(14, 9)]
	assert s.rows[0][4] == 2 and s.rows[1][4] == 7 and s.rows[0][0] == 10 and s.rows[1][0] == 12


def test_one_minute_partial_live_minute_keeps_the_history():
	"""The subscription starts mid-minute: the live bar of the history's last minute is partial; the history's
	open, extremes and volume stay, the close comes live."""
	s = Series("SPY", "1m")
	s.set_history([BarData(ts(14, 35), 9.5, 10.2, 9.4, 10.0, 500)], received=ts(14, 35, 40))
	s.add(bar(ts(14, 35), 9.9, 10.0, 9.8, 9.95, 30))           # live from 14:35:40 on
	assert s.rows == [[9.5, 10.2, 9.4, 9.95, 500]]
	s.add(bar(ts(14, 35), 9.9, 10.4, 9.3, 10.1, 60))           # beyond the history's extremes
	assert s.rows == [[9.5, 10.4, 9.3, 10.1, 500]]


def test_official_bar_after_the_next_minute_began_replaces_the_forming_one():
	"""Alpaca's bar of a minute comes a few seconds into the next one, after that one's first forming bar: it still
	replaces the minute (a forming bar from odd lots had drawn a wick); a late forming bar does not undo it."""
	s = Series("NVDA", "1m")
	s.set_history([BarData(ts(14, 35), 157.0, 157.1, 156.9, 157.0, 500)], received=ts(14, 36, 1))
	s.add(bar(ts(14, 36), 157.0, 157.2, 153.11, 157.1, 900))           # forming, with a wick to 153.11
	s.add(bar(ts(14, 37), 157.1, 157.1, 157.1, 157.1, 10))             # the next minute begins
	s.add(bar(ts(14, 36), 157.0, 157.2, 156.71, 157.09, 950, True))    # Alpaca's bar of 14:36
	assert s.ts[-2:] == [ts(14, 36), ts(14, 37)] and s.rows[-2] == [157.0, 157.2, 156.71, 157.09, 950]
	s.add(bar(ts(14, 36), 157.0, 157.2, 150.0, 157.09, 960))           # a late forming bar: ignored
	assert s.rows[-2][2] == 156.71
	s.add(bar(ts(14, 35), 157.0, 157.1, 156.95, 157.0, 510, True))     # a correction of a history minute
	assert s.rows[0] == [157.0, 157.1, 156.95, 157.0, 510]
	s.add(bar(ts(14, 44), 158, 158, 158, 158, 1))
	s.add(bar(ts(14, 36), 1, 1, 1, 1, 1, True))                        # more than 5 minutes back: ignored
	assert s.rows[1][0] == 157.0


def test_official_bar_of_the_last_minute_of_a_bucket_after_the_next_bucket_began():
	s = Series("NVDA", "5m")
	s.set_history([BarData(ts(14, 30), 157.0, 157.1, 156.9, 157.0, 500)], received=ts(14, 34, 1))
	s.add(bar(ts(14, 34), 157.0, 157.3, 153.11, 157.2, 100))           # 14:30 bucket's last minute, with a wick
	s.add(bar(ts(14, 35), 157.2, 157.2, 157.2, 157.2, 10))             # the 14:35 bucket begins
	assert s.rows[0][2] == 153.11
	s.add(bar(ts(14, 34), 157.0, 157.3, 156.95, 157.2, 120, True))     # Alpaca's bar of 14:34
	assert s.rows[0] == [157.0, 157.3, 156.9, 157.2, 620]
	assert s.rows[1] == [157.2, 157.2, 157.2, 157.2, 10]


def test_n_days_weeks_and_months():
	from datetime import date
	from brackfast_orders.series import NY, day_unit, is_days, source_timeframe, timeframe_seconds

	def start(day: date, tf: str) -> date:
		return bucket(datetime(day.year, day.month, day.day, 15, tzinfo=timezone.utc), tf).astimezone(NY).date()

	assert day_unit("3W") == (3, "W") and day_unit("12M") == (12, "M") and day_unit("1m") is None
	assert is_days("2D") and not is_days("13M") and not is_days("0D") and not is_days("2h")
	assert timeframe_seconds("2W") == 14 * 86400 and timeframe_seconds("3M") == 93 * 86400
	assert source_timeframe("6M") == "1D"
	with pytest.raises(ValueError):
		timeframe_seconds("53W")
	assert start(date(2026, 3, 15), "1D") == date(2026, 3, 15)            # a day: its date, a weekend's too
	assert start(date(2026, 11, 14), "3M") == date(2026, 10, 1)           # quarters, halves, years
	assert start(date(2026, 5, 31), "6M") == date(2026, 1, 1) and start(date(2026, 7, 1), "6M") == date(2026, 7, 1)
	assert start(date(1962, 8, 9), "12M") == date(1962, 1, 1)             # before 1970 too
	assert start(date(2026, 12, 10), "2W") == start(date(2026, 12, 20), "2W") == date(2026, 12, 7) != start(date(2026, 12, 2), "2W")
	# N days: N weekdays, a weekend in the bar before it; every bar starts on a weekday and holds N of them
	starts = [start(date(2026, 11, 2) + timedelta(days=k), "3D") for k in range(28)]
	assert all(d.weekday() < 5 for d in starts)
	weekdays = [date(2026, 11, 2) + timedelta(days=k) for k in range(28) if (date(2026, 11, 2) + timedelta(days=k)).weekday() < 5]
	groups = [s for s in sorted(set(start(d, "3D") for d in weekdays))]
	counts = [sum(1 for d in weekdays if start(d, "3D") == g) for g in groups]
	assert set(counts[1:-1]) == {3}


def test_two_week_series_from_daily_bars():
	s = Series("SPY", "2W")
	days = [BarData(datetime(2026, 11, d, 5, tzinfo=timezone.utc), 10, 20, 5, 11, 100) for d in range(2, 28) if datetime(2026, 11, d).weekday() < 5]
	s.set_history(days, received=datetime(2026, 11, 28, 15, tzinfo=timezone.utc))
	assert len(s.ts) in (2, 3) and sum(r[4] for r in s.rows) == 100 * len(days)
	assert all((b - a).days == 14 for a, b in zip(s.ts, s.ts[1:]))
