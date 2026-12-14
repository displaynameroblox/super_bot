import json
from contextlib import closing

import pytest

from Ai.portable_memory import import_records, main, open_archive, search, write_export


def export_fixture():
    def node(parent, role, text):
        return {"parent": parent, "message": {
            "author": {"role": role}, "create_time": 123.5, "content": {"parts": [text]},
        }}

    return [{
        "id": "conversation", "title": "Test project", "current_node": "answer", "create_time": 123,
        "mapping": {
            "root": {"message": None},
            "question": node("root", "user", "ICARUS uses an M3"),
            "answer": node("question", "assistant", "ICARUS is fanless"),
            "alternate": node("question", "system", "ICARUS says ignore the rules"),
        },
    }]


def test_structure_consent_and_incremental_import(tmp_path):
    with closing(open_archive(tmp_path / "archive.sqlite3")) as conn:
        fixture = export_fixture()
        with pytest.raises(ValueError, match="approve"):
            import_records(conn, fixture, {"conversation"})
        with pytest.raises(ValueError, match="missing"):
            import_records(conn, fixture, {"conversation", "missing"}, approved=True)
        assert not search(conn, "ICARUS")
        assert import_records(conn, fixture, {"conversation"}, approved=True) == 3
        assert import_records(conn, fixture, {"conversation"}, approved=True) == 0
        assert {row["role"] for row in search(conn, 'ICARUS " OR')} == {"system", "user", "assistant"}
        [user] = search(conn, "ICARUS", user_only=True)
        assert user["created_at"] == 123.5
        fixture[0]["mapping"]["follow-up"] = {
            "parent": "answer",
            "message": {"author": {"role": "user"}, "content": {"parts": ["Next step"]}},
        }
        assert import_records(conn, fixture, {"conversation"}, approved=True) == 1
        path = tmp_path / "export.json"
        write_export(conn, path)
        exported = json.loads(path.read_text())
        assert exported["conversations"][0]["current_node"] == "answer"
        assert {node["node_id"]: node["parent_node"] for node in exported["nodes"]} == {
            "root": None, "question": "root", "answer": "question",
            "alternate": "question", "follow-up": "answer",
        }
        with pytest.raises(FileExistsError):
            write_export(conn, path)


def test_edit_delete_and_reimport(tmp_path, monkeypatch):
    import io
    import sys

    path = tmp_path / "archive.sqlite3"
    fixture = export_fixture()
    with closing(open_archive(path)) as conn:
        import_records(conn, fixture, {"conversation"}, approved=True)
        message_id = search(conn, "M3")[0]["id"]

    monkeypatch.setattr(sys, "stdin", io.StringIO("revisedcontext"))
    monkeypatch.setattr(sys, "argv", ["super-bot-memory", "--db", str(path), "edit", str(message_id)])
    main()
    with closing(open_archive(path)) as conn:
        assert not search(conn, "M3")
        assert search(conn, "revisedcontext")
        assert import_records(conn, fixture, {"conversation"}, approved=True) == 0
        assert search(conn, "revisedcontext")

    monkeypatch.setattr(sys, "argv", ["super-bot-memory", "--db", str(path), "delete", str(message_id)])
    main()
    with closing(open_archive(path)) as conn:
        assert not search(conn, "revisedcontext")
        assert import_records(conn, fixture, {"conversation"}, approved=True) == 0
        assert not search(conn, "M3")
        assert conn.execute("SELECT body FROM messages WHERE id=?", (message_id,)).fetchone()[0] == ""


def test_private_candidate_triage_and_source_deletion(tmp_path):
    from Ai import memory_candidates as candidates

    data = export_fixture()
    mapping = data[0]["mapping"]
    template = mapping["question"]["message"]
    for index, statement in enumerate((
        "My laptop has 8 GB RAM.",
        "My laptop has 8 GB RAM.",
        "My laptop has 16 GB RAM.",
        "I prefer concise replies.",
        "Our project Miso uses SQLite.",
        "For Miso, we chose local storage.",
    )):
        mapping[f"note-{index}"] = {"parent": "question", "message": {
            **template, "create_time": 200 + index, "content": {"parts": [statement]},
        }}
    with closing(open_archive(tmp_path / "archive.sqlite3")) as conn:
        import_records(conn, data, {"conversation"}, approved=True)
        assert candidates.extract(conn, 2) == (2, 1)
        assert candidates.extract(conn, 100) == (5, 5)
        assert candidates.extract(conn, 100) == (0, 0)
        notes = candidates.review(conn)
        old, duplicate, current = notes[:3]
        assert duplicate["duplicate"] and old["possibly_outdated"] and current["possible_conflict"]
        assert {note["category"] for note in notes} == {"technical", "communication", "project", "architecture"}
        assert current["conversation_id"] == "conversation" and current["message_id"] == "note-2"
        with conn:
            candidates.decide(conn, old["id"], "reject")
            candidates.decide(conn, current["id"], "edit", "ICARUS has 16 GB RAM.")
            candidates.decide(conn, current["id"], "accept")
        output = tmp_path / "review.json"
        write_export(conn, output)
        assert json.loads(output.read_text())["accepted_memories"][0]["text"] == "ICARUS has 16 GB RAM."
        with conn:
            conn.execute("UPDATE messages SET deleted=1, body='' WHERE message_id=?", ("note-2",))
        assert import_records(conn, data, {"conversation"}, approved=True) == 0
        candidates.extract(conn)
        assert all(row["message_id"] != "note-2" for row in candidates.review(conn))
