"""Tests for SQLite research history storage."""

from datetime import datetime, timezone

from droidtree.database.history import HistoryStore
from droidtree.models.dependency import DependencyKind
from droidtree.models.report import ResearchReport, SelectedRepository
from droidtree.models.repository import DeviceInfo, Repository


def sample_report(codename: str = "garnet", when: datetime | None = None) -> ResearchReport:
    when = when or datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    repo = Repository(
        id=1,
        full_name="LineageOS/android_device_xiaomi_garnet",
        name="android_device_xiaomi_garnet",
        owner="LineageOS",
        html_url="https://github.com/LineageOS/android_device_xiaomi_garnet",
    )
    return ResearchReport(
        generated_at=when,
        codename=codename,
        device=DeviceInfo(codename=codename, manufacturer="Xiaomi"),
        summary=f"summary for {codename}",
        selected_repositories=[
            SelectedRepository(
                role=DependencyKind.DEVICE,
                repository=repo,
                branch="lineage-24.0",
                dependency_status="device tree",
            )
        ],
    )


def test_list_on_missing_database_is_empty_without_creating_file(tmp_path) -> None:
    db_path = tmp_path / "nested" / "research.db"
    store = HistoryStore(db_path)
    assert store.list() == []
    assert store.get(1) is None
    assert not db_path.exists()


def test_save_list_get_roundtrip(tmp_path) -> None:
    db_path = tmp_path / "nested" / "research.db"
    store = HistoryStore(db_path)
    report = sample_report()
    report_id = store.save(report)
    assert report_id == 1
    assert db_path.exists()

    entries = store.list()
    assert len(entries) == 1
    entry = entries[0]
    assert entry.id == 1
    assert entry.codename == "garnet"
    assert entry.device_tree == "LineageOS/android_device_xiaomi_garnet"
    assert entry.summary == "summary for garnet"
    assert entry.created_at == report.generated_at

    loaded = store.get(1)
    assert loaded is not None
    assert loaded == report
    assert store.get(99) is None


def test_history_ordering_codename_filter_and_limit(tmp_path) -> None:
    store = HistoryStore(tmp_path / "research.db")
    older = sample_report("garnet", datetime(2025, 1, 1, tzinfo=timezone.utc))
    newer = sample_report("garnet", datetime(2026, 1, 1, tzinfo=timezone.utc))
    other = sample_report("spacewar", datetime(2026, 6, 1, tzinfo=timezone.utc))
    store.save(older)
    store.save(newer)
    store.save(other)

    all_entries = store.list()
    assert [entry.codename for entry in all_entries] == ["spacewar", "garnet", "garnet"]
    assert all_entries[1].created_at == newer.generated_at

    filtered = store.list(codename="GARNET")
    assert len(filtered) == 2
    assert all(entry.codename == "garnet" for entry in filtered)

    limited = store.list(limit=1)
    assert len(limited) == 1
    assert limited[0].codename == "spacewar"


def test_same_timestamp_sorted_by_id_desc(tmp_path) -> None:
    store = HistoryStore(tmp_path / "research.db")
    when = datetime(2026, 12, 18, tzinfo=timezone.utc)
    store.save(sample_report("first", when))
    store.save(sample_report("second", when))
    entries = store.list()
    assert [entry.codename for entry in entries] == ["second", "first"]
