"""Tests for the persistent branch selection store."""

from droidtree.core.selections import SelectionStore


def test_set_get_clear_roundtrip(tmp_path) -> None:
    store = SelectionStore(tmp_path / "selections.json")
    assert store.get("LineageOS/device") is None
    store.set("LineageOS/device", "lineage-22.2")
    assert store.get("LineageOS/device") == "lineage-22.2"
    # Case-insensitive repository lookup.
    assert store.get("lineageos/DEVICE") == "lineage-22.2"
    assert store.clear("LINEAGEOS/device") is True
    assert store.get("LineageOS/device") is None
    assert store.clear("LineageOS/device") is False


def test_persists_across_instances(tmp_path) -> None:
    path = tmp_path / "nested" / "selections.json"
    SelectionStore(path).set("owner/repo", "main")
    assert SelectionStore(path).get("owner/repo") == "main"


def test_case_insensitive_overwrite_keeps_latest(tmp_path) -> None:
    store = SelectionStore(tmp_path / "selections.json")
    store.set("Owner/Repo", "main")
    store.set("owner/repo", "dev")
    assert store.get("owner/repo") == "dev"
    assert len(store.all()) == 1


def test_all_sorted_and_contains_metadata(tmp_path) -> None:
    store = SelectionStore(tmp_path / "selections.json")
    store.set("z/repo", "main")
    store.set("a/repo", "dev")
    entries = store.all()
    assert [entry.repository for entry in entries] == ["a/repo", "z/repo"]
    assert entries[0].selected_at is not None


def test_corrupt_file_is_treated_as_empty(tmp_path) -> None:
    path = tmp_path / "selections.json"
    path.write_text("not json", encoding="utf-8")
    store = SelectionStore(path)
    assert store.get("o/r") is None
    assert store.all() == []
    store.set("o/r", "main")
    assert store.get("o/r") == "main"


def test_invalid_entries_are_skipped(tmp_path) -> None:
    path = tmp_path / "selections.json"
    path.write_text(
        '{"o/good": {"repository": "o/good", "branch": "main", "selected_at": "2024-01-01T00:00:00Z"},'
        ' "o/bad": {"branch": 123}}',
        encoding="utf-8",
    )
    store = SelectionStore(path)
    assert store.get("o/good") == "main"
    assert store.get("o/bad") is None
