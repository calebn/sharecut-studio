"""The show store: one YAML file per show, written atomically under a lock."""

from __future__ import annotations

import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest
import yaml

from podcast_mcp.feed.model import Person
from podcast_mcp.feed.show_store import ShowFile, ShowStore, show_id_for
from podcast_mcp.models.feed import Pin
from podcast_mcp.util.coded_error import CodedValueError


@pytest.fixture
def store(tmp_path: Path) -> ShowStore:
    return ShowStore(tmp_path / "shows")


def test_a_machine_with_no_shows_directory_has_no_shows(store: ShowStore) -> None:
    assert list(store.shows()) == []
    assert store.profile("long-river") is None


def test_creating_a_show_names_it_and_writes_one_yaml_file(
    store: ShowStore, tmp_path: Path
) -> None:
    created = store.create("The Long River")

    assert created.id == "the-long-river"
    assert created.pins["channel.title"].value == "The Long River"
    assert [(s.id, s.title) for s in store.shows()] == [("the-long-river", "The Long River")]
    raw = yaml.safe_load((tmp_path / "shows" / "the-long-river.yaml").read_text(encoding="utf-8"))
    assert raw["id"] == "the-long-river"
    assert raw["pins"]["channel.title"]["value"] == "The Long River"


def test_creating_a_show_that_exists_is_refused_and_changes_nothing(store: ShowStore) -> None:
    store.create("The Long River")
    store.update("the-long-river", lambda show: show.pins.pop("channel.title"))

    with pytest.raises(CodedValueError) as raised:
        store.create("The Long River")

    assert raised.value.code == "feed_show_exists"
    assert "channel.title" not in store.profile("the-long-river").pins


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("The Long River", "the-long-river"),
        ("  Café  Nöir!! ", "cafe-noir"),
        ("field-notes", "field-notes"),
        ("A" * 64, "a" * 64),
    ],
)
def test_a_title_becomes_a_safe_file_name(title: str, slug: str) -> None:
    assert show_id_for(title) == slug


def test_names_that_ascii_cannot_spell_keep_their_own_shows() -> None:
    names = [
        *("\u6771\u4eac FM", "\u5927\u962a FM", "FM", "\u6771\u4eac", "\u0439\u043e\u0433\u0430"),
        *("\u0643\u062a\u0628", "\u00d8st", "St", "A" * 90, "A" * 89 + "B"),
    ]
    ids = [show_id_for(name) for name in names]
    assert len(set(ids)) == len(names)
    assert all(len(show_id) <= 64 for show_id in ids)
    assert ids[2] == "fm"
    assert ids[3].startswith("show-")
    assert show_id_for("\uff26\uff2d \u6771\u4eac ") == show_id_for("fm \u6771\u4eac")


def test_a_show_is_found_by_its_id_its_title_now_or_the_name_it_was_made_with(
    store: ShowStore,
) -> None:
    def rename(show_id: str, title: str) -> None:
        pin = Pin(value=title, by="person")
        store.update(show_id, lambda show: show.pins.update({"channel.title": pin}))

    store.create("The Long River")
    rename("the-long-river", "Big Lake")
    for name in ("the-long-river", "BIG  lake", "The Long River"):
        assert store.named(name) == "the-long-river"
    assert store.named("Big Lakes") == "big-lakes"

    store.create("Pond")
    rename("pond", "Big Lake")
    with pytest.raises(CodedValueError, match="pond, the-long-river") as raised:
        store.named("Big Lake")
    assert raised.value.code == "feed_show_ambiguous"
    store.create("Big Lake")
    assert store.named("Big Lake") == "big-lake"
    assert store.named("pond") == "pond"


@pytest.mark.parametrize("title", ["", "   ", "!!!", "../../etc"])
def test_a_name_with_nothing_to_spell_a_file_from_is_refused(title: str) -> None:
    if title == "../../etc":
        assert show_id_for(title) == "etc"
        return
    with pytest.raises(CodedValueError) as raised:
        show_id_for(title)
    assert raised.value.code == "feed_show_name_invalid"


def test_a_profile_round_trips_pins_roster_hosting_and_ledger(store: ShowStore) -> None:
    store.create("The Long River")

    def fill(show: object) -> None:
        show.pins["channel.author"] = Pin(value="Ana Reyes", by="agent")
        show.roster.append(Person("Ana Reyes", role="host", href="https://ana.example.test"))
        show.media_url = "https://cdn.example.test/long-river/{file}"
        show.ledger["urn:uuid:1"] = 1

    store.update("the-long-river", fill)
    again = ShowStore(store.directory).profile("the-long-river")

    assert again is not None
    assert again.pins["channel.author"].by == "agent"
    assert again.roster == [Person("Ana Reyes", role="host", href="https://ana.example.test")]
    assert again.media_url == "https://cdn.example.test/long-river/{file}"
    assert dict(again.ledger) == {"urn:uuid:1": 1}


def test_an_update_that_changes_nothing_writes_nothing(store: ShowStore) -> None:
    store.create("The Long River")
    path = store.directory / "the-long-river.yaml"
    before = path.stat().st_mtime_ns

    store.update("the-long-river", lambda show: None)

    assert path.stat().st_mtime_ns == before


def test_updating_a_show_that_does_not_exist_is_refused(store: ShowStore) -> None:
    with pytest.raises(CodedValueError) as raised:
        store.update("nope", lambda show: None)

    assert raised.value.code == "feed_show_unknown"


def test_a_failing_update_leaves_the_file_and_the_lock_alone(store: ShowStore) -> None:
    store.create("The Long River")

    def boom(show: object) -> None:
        show.pins["channel.author"] = Pin(value="half")
        raise RuntimeError("stop")

    with pytest.raises(RuntimeError):
        store.update("the-long-river", boom)

    assert "channel.author" not in store.profile("the-long-river").pins
    store.update("the-long-river", lambda show: show.ledger.update({"g": 1}))
    assert store.profile("the-long-river").ledger == {"g": 1}


def test_a_corrupt_file_is_named_not_treated_as_a_missing_show(store: ShowStore) -> None:
    store.create("The Long River")
    (store.directory / "the-long-river.yaml").write_text("pins: [not, a, mapping", encoding="utf-8")

    with pytest.raises(CodedValueError) as raised:
        store.profile("the-long-river")

    assert raised.value.code == "feed_show_unreadable"
    assert "the-long-river.yaml" in str(raised.value)
    assert store.shows() == []


def test_a_file_whose_id_disagrees_with_its_name_is_unreadable(store: ShowStore) -> None:
    store.create("The Long River")
    path = store.directory / "the-long-river.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("id: the-long", "id: other-long"))

    with pytest.raises(CodedValueError) as raised:
        store.profile("the-long-river")

    assert raised.value.code == "feed_show_unreadable"


def test_ledger_numbers_count_up_per_show_and_never_repeat(store: ShowStore) -> None:
    store.create("The Long River")
    store.create("Field Notes")

    assert store.number_for("the-long-river", "urn:uuid:a") == 1
    assert store.number_for("the-long-river", "urn:uuid:b") == 2
    assert store.number_for("the-long-river", "urn:uuid:a") == 1
    assert store.number_for("field-notes", "urn:uuid:a") == 1


def test_two_writers_in_one_process_lose_no_update(tmp_path: Path) -> None:
    ShowStore(tmp_path / "shows").create("The Long River")
    errors: list[BaseException] = []

    def work(name: str) -> None:
        local = ShowStore(tmp_path / "shows")  # a second store object, as a second request has
        try:
            for index in range(25):
                local.update(
                    "the-long-river",
                    lambda show, key=f"{name}{index}": show.pins.update(
                        {f"channel.x-{key}": Pin(value=key)}
                    ),
                )
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    pins = ShowStore(tmp_path / "shows").profile("the-long-river").pins
    assert errors == []
    assert len([k for k in pins if k.startswith("channel.x-")]) == 50


def test_two_processes_number_their_episodes_without_a_repeat(tmp_path: Path) -> None:
    ShowStore(tmp_path / "shows").create("The Long River")
    script = textwrap.dedent(
        """
        import sys
        from pathlib import Path
        from podcast_mcp.feed.show_store import ShowStore

        store = ShowStore(Path(sys.argv[1]))
        for index in range(15):
            store.number_for("the-long-river", f"urn:uuid:{sys.argv[2]}-{index}")
        """
    )
    procs = [
        subprocess.Popen([sys.executable, "-I", "-c", script, str(tmp_path / "shows"), name])
        for name in ("a", "b")
    ]
    assert [p.wait(timeout=120) for p in procs] == [0, 0]

    ledger = ShowStore(tmp_path / "shows").profile("the-long-river").ledger
    assert sorted(ledger.values()) == list(range(1, 31))


def test_a_busy_show_file_is_a_coded_refusal_not_a_raw_timeout(
    store: ShowStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import contextmanager

    from filelock import Timeout

    store.create("The Long River")

    @contextmanager
    def busy(lock_path, *, timeout):
        raise Timeout(str(lock_path))
        yield

    monkeypatch.setattr("podcast_mcp.feed.show_store.hold_shared_file_lock", busy)

    with pytest.raises(CodedValueError) as raised:
        store.number_for("the-long-river", "urn:uuid:a")

    assert raised.value.code == "feed_show_busy"


def test_a_corrupt_show_file_is_skipped_by_the_list_and_named_as_a_problem(
    store: ShowStore,
) -> None:
    store.create("The Long River")
    store.create("Field Notes")
    (store.directory / "field-notes.yaml").write_text("pins: [broken", encoding="utf-8")

    assert [s.id for s in store.shows()] == ["the-long-river"]
    problems = store.problems()
    assert len(problems) == 1 and "field-notes.yaml" in problems[0]


def test_a_hand_edited_ledger_ignores_numbers_that_are_not_unique_and_positive(
    store: ShowStore,
) -> None:
    store.create("The Long River")
    store.update(
        "the-long-river",
        lambda show: show.ledger.update({"zero": 0, "neg": -3, "a": 4, "dup": 4, "b": 5}),
    )

    assert store.number_for("the-long-river", "a") == 4
    assert store.number_for("the-long-river", "dup") == 6
    assert store.number_for("the-long-river", "zero") == 7
    assert store.number_for("the-long-river", "new") == 8
    assert store.profile("the-long-river").ledger["neg"] == -3


def test_a_pinned_number_is_taken_when_free_and_never_given_twice(store: ShowStore) -> None:
    store.create("The Long River")

    assert store.number_for("the-long-river", "a", pinned=3) == 3
    assert store.number_for("the-long-river", "b", pinned=3) == 4
    assert store.number_for("the-long-river", "c") == 5
    assert store.number_for("the-long-river", "a", pinned=9) == 3


FUTURE_KEYS = {
    "future_scalar": "kept",
    "future_list": ["alpha", "beta", 3],
    "future_map": {"words": ["x", "y"], "nested": {"on": True, "n": 2}},
}

V016_SHOW_FILE = """\
id: the-long-river
pins:
  channel.title:
    value: The Long River
    basis: null
    by: person
roster:
- name: Ana Reyes
  role: host
  group: cast
  img: null
  href: https://ana.example.test
media_url: https://cdn.example.test/long-river/{file}
ledger:
  urn:uuid:a: 1
  urn:uuid:b: 2
"""


def _write_raw(store: ShowStore, body: str, name: str = "the-long-river") -> Path:
    store.directory.mkdir(parents=True, exist_ok=True)
    path = store.directory / f"{name}.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def _with_future_keys(store: ShowStore) -> Path:
    store.create("The Long River")
    path = store.directory / "the-long-river.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw.update(FUTURE_KEYS)
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path


def test_unknown_top_level_keys_are_read_and_kept(store: ShowStore) -> None:
    _with_future_keys(store)

    assert store.profile("the-long-river") is not None
    assert store.problems() == []
    assert [s.id for s in store.shows()] == ["the-long-river"]


def test_update_round_trips_unknown_keys(store: ShowStore) -> None:
    path = _with_future_keys(store)

    assert store.number_for("the-long-river", "urn:uuid:a") == 1

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert {key: raw[key] for key in FUTURE_KEYS} == FUTURE_KEYS
    assert raw["ledger"] == {"urn:uuid:a": 1}


def test_update_with_unknown_keys_that_changes_nothing_writes_nothing(store: ShowStore) -> None:
    path = _with_future_keys(store)
    before = path.stat().st_mtime_ns
    text = path.read_text(encoding="utf-8")

    store.update("the-long-river", lambda show: None)

    assert path.stat().st_mtime_ns == before
    assert path.read_text(encoding="utf-8") == text


def test_a_file_a_shipped_build_wrote_opens_and_rewrites_identically(store: ShowStore) -> None:
    path = _write_raw(store, V016_SHOW_FILE)
    before = path.stat().st_mtime_ns

    show = store.profile("the-long-river")
    assert show is not None
    assert show.roster == [Person("Ana Reyes", role="host", href="https://ana.example.test")]
    store.update("the-long-river", lambda show: None)
    assert path.stat().st_mtime_ns == before

    assert store.number_for("the-long-river", "urn:uuid:c") == 3
    rewritten = yaml.safe_load(path.read_text(encoding="utf-8"))
    expected = yaml.safe_load(V016_SHOW_FILE)
    expected["ledger"]["urn:uuid:c"] = 3
    assert rewritten == expected
    assert list(rewritten) == list(expected)
    assert path.read_text(encoding="utf-8") == yaml.safe_dump(
        expected, sort_keys=False, allow_unicode=True, width=100
    )


def test_a_show_with_no_extras_dumps_the_same_keys() -> None:
    dumped = ShowFile(id="the-long-river").model_dump(mode="json")

    assert list(dumped) == ["id", "pins", "roster", "media_url", "ledger"]


@pytest.mark.parametrize(
    "body",
    [
        "- id: the-long-river\n",
        "id: the-long-river\n1: numeric key\n",
        "id: the-long-river\nledger:\n  a: x\n",
        "id: the-long-river\npins: 3\n",
        "id: other-river\nfuture_scalar: kept\n",
    ],
    ids=["list", "non-string-key", "bad-ledger", "bad-pins", "id-mismatch"],
)
def test_a_file_that_is_not_a_show_file_is_still_unreadable(store: ShowStore, body: str) -> None:
    _write_raw(store, body)

    with pytest.raises(CodedValueError) as raised:
        store.profile("the-long-river")

    assert raised.value.code == "feed_show_unreadable"
    assert len(store.problems()) == 1


def test_an_unknown_key_inside_a_pin_is_dropped_on_the_next_write_as_today(
    store: ShowStore,
) -> None:
    path = _write_raw(
        store,
        "id: the-long-river\npins:\n  channel.title:\n    value: T\n    future: x\n",
    )

    assert store.profile("the-long-river").pins["channel.title"].value == "T"
    store.update("the-long-river", lambda show: show.ledger.update({"g": 1}))

    pin = yaml.safe_load(path.read_text(encoding="utf-8"))["pins"]["channel.title"]
    assert "future" not in pin


def test_an_unknown_key_inside_a_roster_entry_is_dropped_on_the_next_write_as_today(
    store: ShowStore,
) -> None:
    path = _write_raw(store, "id: the-long-river\nroster:\n- name: Ana\n  future: x\n")

    assert store.profile("the-long-river").roster == [Person("Ana")]
    store.update("the-long-river", lambda show: show.ledger.update({"g": 1}))

    entry = yaml.safe_load(path.read_text(encoding="utf-8"))["roster"][0]
    assert "future" not in entry
