from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.core.datadir import (
    DEFAULT_DIRNAME,
    ENV_VAR,
    KINDS,
    PARTITION_SPAN,
    DataDir,
    partition_index,
    resolve_data_dir,
)

REPO = Path(__file__).resolve().parents[3]


def test_the_data_directory_resolves_from_the_environment(tmp_path: Path) -> None:
    assert resolve_data_dir({ENV_VAR: str(tmp_path / "d")}) == tmp_path / "d"


def test_a_tilde_in_the_environment_value_is_expanded() -> None:
    assert resolve_data_dir({ENV_VAR: "~/somewhere"}) == Path.home() / "somewhere"


@pytest.mark.parametrize("environ", [{}, {ENV_VAR: ""}, {ENV_VAR: "  "}])
def test_the_default_is_stockpicker_data_in_the_home_directory(
    environ: dict[str, str], tmp_path: Path
) -> None:
    assert (
        resolve_data_dir(environ, home=tmp_path)
        == tmp_path / DEFAULT_DIRNAME
        == tmp_path / ("stockpicker-data")
    )


def test_the_default_is_outside_the_repo() -> None:
    default = resolve_data_dir({})
    assert REPO not in default.parents
    assert default != REPO


def test_the_process_environment_is_used_by_default(data_dir: Path) -> None:
    """The suite points $STOCKPICKER_DATA at a temporary directory for every test."""
    assert resolve_data_dir() == data_dir
    assert REPO not in data_dir.parents


def test_ensure_creates_one_directory_per_kind(tmp_path: Path) -> None:
    data = DataDir(tmp_path / "root").ensure()
    assert sorted(p.name for p in data.root.iterdir()) == sorted(KINDS)
    assert DataDir(tmp_path / "root").ensure() == data  # safe to repeat


def test_partition_paths_hold_an_index_and_the_kinds_format(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    instant = datetime(2026, 12, 3, 21, 15, tzinfo=UTC)
    index = partition_index(instant)
    assert data.partition_path("events", instant) == tmp_path / "events" / f"{index:08d}.jsonl"
    assert data.partition_path("bars", instant).suffix == ".csv"
    assert data.index_path == tmp_path / "index.sqlite"
    with pytest.raises(ValueError, match="unknown kind"):
        data.partition_path("ledger", instant)


def test_partitions_are_stretches_of_time_not_calendar_dates() -> None:
    """A partition key is an integer count of spans since the epoch, whatever the cadence."""
    start = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    same_day = [start + timedelta(hours=h) for h in range(24)]
    # With a short span, one calendar date spans many partitions...
    hourly = {partition_index(t, timedelta(hours=1)) for t in same_day}
    assert len(hourly) == 24
    # ...and with the real span, one partition spans many calendar dates.
    week = [start + timedelta(days=d) for d in range(30)]
    keys = [partition_index(t) for t in week]
    assert all(isinstance(k, int) for k in keys)
    assert len(set(keys)) < len({t.date() for t in week})
    assert keys == sorted(keys)
    assert timedelta(days=1) < PARTITION_SPAN


def test_partition_boundaries_are_exact() -> None:
    boundary = datetime(1970, 1, 1, tzinfo=UTC) + PARTITION_SPAN * 100
    assert partition_index(boundary - timedelta(microseconds=1)) == 99
    assert partition_index(boundary) == 100


def test_partition_file_names_are_the_index_not_a_date(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    instant = datetime(2026, 12, 3, tzinfo=UTC)
    for kind in KINDS:
        assert data.partition_path(kind, instant).stem == f"{partition_index(instant):08d}"
    assert partition_index(instant) < 10_000  # a count of weeks, far from any yyyymmdd


def test_partition_index_needs_a_utc_instant() -> None:
    with pytest.raises(ValueError, match="UTC"):
        partition_index(datetime(2026, 1, 1))


def test_a_relative_data_directory_is_rejected() -> None:
    with pytest.raises(ValueError, match="must be an absolute path"):
        resolve_data_dir({ENV_VAR: "stockpicker-data"})


def test_instants_before_the_epoch_have_no_partition() -> None:
    with pytest.raises(ValueError, match="before the Unix epoch"):
        partition_index(datetime(1969, 12, 31, 23, 59, tzinfo=UTC))
    assert partition_index(datetime(1970, 1, 1, tzinfo=UTC)) == 0
