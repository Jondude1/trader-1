from __future__ import annotations

import io
from pathlib import Path

import pandas as pd
import pytest

from tests.conftest import make_bars
from trader import data as d


def write(tmp_path: Path, name: str, text: str) -> Path:
    p = tmp_path / name
    p.write_text(text)
    return p


GOOD = """Date,Open,High,Low,Close,Volume
2024-01-02,10,11,9.5,10.5,100
2024-01-03,10.5,10.8,10.1,10.2,200
2024-01-04,10.2,10.9,10.0,10.7,150
"""


def test_reads_mixed_case_columns(tmp_path: Path) -> None:
    df = d.read_bars_csv(write(tmp_path, "X.csv", GOOD), "X")
    assert list(df.columns) == list(d.FIELDS)
    assert df.index.name == "date" and len(df) == 3
    assert df["close"].iloc[-1] == 10.7


def test_missing_high_low_filled_from_open_close() -> None:
    text = "date,open,close\n2024-01-02,10,11\n2024-01-03,11,10\n"
    df = d.read_bars_csv(io.StringIO(text), "X")
    assert df["high"].tolist() == [11, 11] and df["low"].tolist() == [10, 10]
    assert df["volume"].tolist() == [0, 0]


@pytest.mark.parametrize(
    ("text", "msg"),
    [
        ("", "could not parse"),
        ("foo,open,close\n1,2,3\n", "no date column"),
        ("date,open,close\nnot-a-date,1,2\n", "unreadable dates"),
        ("date,open\n2024-01-02,1\n", "missing columns"),
        ("date,open,close\n2024-01-02,1,2\n2024-01-02,1,2\n", "duplicate"),
        ("date,open,close\n2024-01-02,1,\n", "missing open/close"),
        ("date,open,close\n2024-01-02,0,2\n", "above zero"),
        ("date,open,high,low,close\n2024-01-02,10,10.5,9,12\n", "outside"),
        ("date,open,close\n", "no rows"),
    ],
)
def test_bad_csv_rejected(text: str, msg: str) -> None:
    with pytest.raises(d.DataError, match=msg):
        d.read_bars_csv(io.StringIO(text), "X")


def test_unsorted_dates_rejected() -> None:
    df = make_bars(5).iloc[::-1]
    with pytest.raises(d.DataError, match="increasing"):
        d.validate_bars(df, "X")


def test_non_date_index_rejected() -> None:
    with pytest.raises(d.DataError, match="dates"):
        d.validate_bars(pd.DataFrame({"open": [1.0], "close": [1.0]}), "X")


def test_timezone_dropped() -> None:
    df = make_bars(3)
    df.index = df.index.tz_localize("America/New_York")
    assert d.validate_bars(df, "X").index.tz is None


def test_price_data_aligns_on_shared_dates() -> None:
    a = make_bars(10, seed=1)
    b = make_bars(10, seed=2).drop(index=a.index[3])
    pdata = d.PriceData.from_bars({"a": a, "b": b})
    assert pdata.tickers == ["A", "B"]
    assert len(pdata.dates) == 9 and a.index[3] not in pdata.dates
    assert pdata.slice(a.index[5], None).close.shape == (5, 2)
    assert pdata.select(["b"]).tickers == ["B"]


def test_price_data_needs_overlap() -> None:
    with pytest.raises(d.DataError, match="no tickers"):
        d.PriceData.from_bars({})
    a = make_bars(5, start="2010-01-04")
    b = make_bars(5, start="2015-01-05")
    with pytest.raises(d.DataError, match="fewer than 2"):
        d.PriceData.from_bars({"a": a, "b": b})


def test_load_csv_source(tmp_path: Path) -> None:
    write(tmp_path, "SPY.csv", GOOD)
    pdata = d.load_prices(["spy", "SPY"], source="csv", data_dir=tmp_path)
    assert pdata.tickers == ["SPY"]
    with pytest.raises(d.DataError, match="no file"):
        d.load_ticker("QQQ", source="csv", data_dir=tmp_path)
    with pytest.raises(d.DataError, match="unknown source"):
        d.load_ticker("QQQ", source="nope", data_dir=tmp_path)


class FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text

    def read(self) -> bytes:
        return self.text.encode()

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *a: object) -> None:
        return None


def test_stooq_parsing_and_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_open(url: str, timeout: int) -> FakeResponse:
        calls.append(url)
        return FakeResponse(GOOD)

    monkeypatch.setattr(d.urllib.request, "urlopen", fake_open)
    bars = d.load_ticker("spy", source="stooq", cache_dir=tmp_path)
    assert calls == ["https://stooq.com/q/d/l/?s=spy.us&i=d"]
    assert (tmp_path / "stooq" / "SPY.csv").exists()
    again = d.load_ticker("SPY", source="stooq", cache_dir=tmp_path)
    assert len(calls) == 1  # served from cache
    pd.testing.assert_frame_equal(bars, again, check_freq=False)
    d.load_ticker("SPY", source="stooq", cache_dir=tmp_path, refresh=True)
    assert len(calls) == 2


def test_stooq_errors() -> None:
    with pytest.raises(d.DataError, match="no data"):
        d.fetch_stooq("ZZZ", opener=lambda url, timeout: FakeResponse("No data"))

    def boom(url: str, timeout: int) -> FakeResponse:
        raise OSError("offline")

    with pytest.raises(d.DataError, match="download failed"):
        d.fetch_stooq("SPY", opener=boom)
    assert d._stooq_symbol("^spx") == "^spx"
    assert d._stooq_symbol("vod.uk") == "vod.uk"
