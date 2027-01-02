import csv
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.backtest import load_bars, run_backtest
from app.config import Config

IST = ZoneInfo("Asia/Kolkata")


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["timestamp", "open", "high", "low", "close", "volume", "symbol"])
        writer.writerows(rows)


def test_load_bars_sorts_and_groups_symbols(tmp_path):
    path = tmp_path / "bars.csv"
    write_csv(path, [
        ["2027-01-04T09:20:00+05:30", 101, 103, 100, 102, 120, "ABC"],
        ["2027-01-04T09:15:00+05:30", 100, 102, 99, 101, 100, "ABC"],
        ["2027-01-04T09:15:00+05:30", 200, 202, 199, 201, 80, "XYZ"],
    ])
    groups = load_bars(path)
    assert list(groups) == ["ABC", "XYZ"]
    assert [bar.start.minute for bar in groups["ABC"]] == [15, 20]
    assert groups["ABC"][0].values == (100.0, 102.0, 99.0, 101.0, 100.0)


@pytest.mark.parametrize("bad", [
    ["2027-01-04T09:16:00+05:30", 100, 102, 99, 101, 100, "ABC"],
    ["2027-01-04T09:15:00+05:30", 100, 99, 98, 101, 100, "ABC"],
    ["2027-01-04T09:15:00+05:30", 100, 102, 99, 101, -1, "ABC"],
])
def test_load_bars_rejects_invalid_rows(tmp_path, bad):
    path = tmp_path / "bad.csv"
    write_csv(path, [bad])
    with pytest.raises(ValueError):
        load_bars(path)


def test_load_bars_rejects_duplicate_symbol_candle(tmp_path):
    path = tmp_path / "duplicates.csv"
    row = ["2027-01-04T09:15:00+05:30", 100, 102, 99, 101, 100, "ABC"]
    write_csv(path, [row, row])
    with pytest.raises(ValueError, match="duplicate candle"):
        load_bars(path)


def test_backtest_report_records_cost_assumptions_and_empty_results(cfg):
    stamp = datetime(2027, 1, 4, 9, 15, tzinfo=IST)
    from app.backtest import Bar

    groups = {"ABC": [Bar(stamp, "ABC", (100, 101, 99, 100, 100))]}
    report = run_backtest(groups, cfg, cost_bps=4, slippage_bps=3)
    assert report["data"]["bars"] == 1
    assert report["assumptions"]["timeframe"] == "5m"
    assert report["assumptions"]["cost_bps_per_side"] == 4
    assert report["assumptions"]["slippage_bps_per_side"] == 3
    assert report["overall"]["trades"] == 0
