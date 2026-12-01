from src.store import fmt_time


def test_meeting_lifecycle(store):
    mid = store.new_meeting()
    m = store.meeting(mid)
    assert m["title"].startswith("Riunione ")
    store.update(mid, title="Kickoff", duration_s=65.4, user_notes="nota", notes_md="# x")
    m = store.meeting(mid)
    assert (m["title"], m["duration_s"], m["user_notes"], m["notes_md"]) == ("Kickoff", 65.4, "nota", "# x")


def test_update_ignores_unknown_columns(store):
    mid = store.new_meeting()
    store.update(mid, id=999, started_at="hack")
    assert store.meeting(mid)["id"] == mid


def test_segments_ordered_and_transcript(store):
    mid = store.new_meeting()
    store.add_segment(mid, "Altri", "secondo", 5.0, 6.0)
    store.add_segment(mid, "Io", "primo", 1.0, 2.0)
    assert [s["text"] for s in store.segments(mid)] == ["primo", "secondo"]
    assert store.transcript(mid) == "[00:01] Io: primo\n[00:05] Altri: secondo"


def test_delete_cascades_segments(store):
    mid = store.new_meeting()
    store.add_segment(mid, "Io", "x", 0, 1)
    store.delete(mid)
    assert store.meeting(mid) is None
    assert store.segments(mid) == []


def test_meetings_newest_first(store):
    a = store.new_meeting()
    store._run("UPDATE meetings SET started_at='2000-01-01T00:00:00' WHERE id=?", (a,))
    b = store.new_meeting()
    assert [m["id"] for m in store.meetings()] == [b, a]


def test_persists_across_instances(tmp_path):
    from src.store import Store

    path = tmp_path / "p.db"
    from conftest import TEST_KEY

    s1 = Store(path, TEST_KEY)
    mid = s1.new_meeting()
    s1.close()
    assert Store(path, TEST_KEY).meeting(mid) is not None


def test_fmt_time():
    assert fmt_time(0) == "00:00"
    assert fmt_time(65.9) == "01:05"
    assert fmt_time(3725) == "1:02:05"
