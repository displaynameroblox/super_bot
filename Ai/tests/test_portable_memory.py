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
