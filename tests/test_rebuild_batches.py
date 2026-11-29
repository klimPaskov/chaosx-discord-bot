"""Full rebuilds write in short batches and only touch changed documents (2026-11-29)."""

from pathlib import Path

from chaosx_bot.indexer import _DocWriter, connect


def _rows(conn):
    return dict(conn.execute("SELECT path, content FROM source_docs"))


def test_doc_writer_skips_unchanged_updates_changed_and_drops_vanished(tmp_path: Path):
    conn = connect(tmp_path / "db.sqlite")
    first = _DocWriter(conn, "c1", 1.0)
    first.add("a.md", "repo_doc", "md", 1.0, "alpha")
    first.add("b.md", "repo_doc", "md", 1.0, "beta")
    assert first.finish() == 0 and first.written == 2

    second = _DocWriter(conn, "c2", 2.0)
    second.add("a.md", "repo_doc", "md", 1.0, "alpha")  # unchanged: skipped
    second.add("c.md", "repo_doc", "md", 2.0, "gamma")  # new
    removed = second.finish()  # b.md vanished
    assert second.written == 1 and removed == 1
    assert _rows(conn) == {"a.md": "alpha", "c.md": "gamma"}
    # search stays in step through the triggers
    hits = [row[0] for row in conn.execute("SELECT path FROM source_docs_fts WHERE source_docs_fts MATCH 'gamma'")]
    assert hits == ["c.md"]


def test_doc_writer_releases_the_lock_between_batches(tmp_path: Path):
    conn = connect(tmp_path / "db.sqlite")
    writer = _DocWriter(conn, "c1", 1.0)
    writer.BATCH = 5
    for i in range(12):
        writer.add(f"d{i}.md", "repo_doc", "md", 1.0, f"text {i}")
        if writer.pending == 0:
            assert not conn.in_transaction
    writer.finish()
    assert not conn.in_transaction
