"""Local, explicitly approved ChatGPT transcript archive."""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from Ai import memory_candidates

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    created_at REAL,
    current_node TEXT
);
CREATE TABLE IF NOT EXISTS nodes (
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    node_id TEXT NOT NULL,
    parent_node TEXT,
    message_id TEXT,
    PRIMARY KEY (conversation_id, node_id)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    title TEXT NOT NULL,
    role TEXT NOT NULL,
    created_at REAL,
    body TEXT NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0,
    UNIQUE (conversation_id, message_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(title, body);
CREATE TRIGGER IF NOT EXISTS index_insert AFTER INSERT ON messages WHEN NOT new.deleted BEGIN
    INSERT INTO search_index(rowid, title, body) VALUES (new.id, new.title, new.body);
END;
CREATE TRIGGER IF NOT EXISTS index_update AFTER UPDATE ON messages BEGIN
    DELETE FROM search_index WHERE rowid=old.id;
    INSERT INTO search_index(rowid, title, body)
        SELECT new.id, new.title, new.body WHERE NOT new.deleted;
END;
"""
COLUMNS = "id, conversation_id, message_id, title, role, created_at, body"
MAX_BYTES = 64 * 1024 * 1024


def open_archive(path):
    path = Path(path).expanduser()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags, 0o600), "rb") as file:
        if os.name != "nt" and os.fstat(file.fileno()).st_mode & 0o077:
            raise ValueError("Archive permissions must be owner-only (chmod 600).")
    conn = sqlite3.connect(path)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(SCHEMA + memory_candidates.SCHEMA)
    except BaseException:
        conn.close()
        raise
    return conn


def read_export(path):
    with Path(path).expanduser().open("rb") as source:
        data = source.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Import a conversations JSON file of at most 64 MiB.")
    conversations = json.loads(data)
    if not isinstance(conversations, list):
        raise ValueError("Expected a ChatGPT conversations JSON array.")
    return conversations


def timestamp(value):
    if value is not None and (type(value) not in (float, int) or not math.isfinite(value)):
        raise ValueError("Invalid export timestamp.")
    return value


def import_records(conn, conversations, selected, *, approved=False):
    if not approved or not selected:
        raise ValueError("Select reviewed conversations and explicitly approve their import.")
    found = set()
    count = 0
    with conn:
        for conversation in conversations:
            cid = conversation.get("conversation_id") or conversation.get("id")
            if not isinstance(cid, str) or not cid:
                raise ValueError("Missing conversation ID.")
            if cid not in selected:
                continue
            found.add(cid)
            title = conversation.get("title") or ""
            active_node = conversation.get("current_node")
            if not isinstance(title, str) or (active_node is not None and not isinstance(active_node, str)):
                raise ValueError("Invalid conversation title or active node.")
            conn.execute("""
                INSERT INTO conversations VALUES (?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET current_node=excluded.current_node
            """, (cid, timestamp(conversation.get("create_time")), active_node))
            for node_id, node in conversation["mapping"].items():
                message = node.get("message")
                mid = (message.get("id") or node_id) if message else None
                parent = node.get("parent")
                if parent is not None and not isinstance(parent, str):
                    raise ValueError("Invalid parent node.")
                conn.execute("""
                    INSERT INTO nodes VALUES (?, ?, ?, ?)
                    ON CONFLICT(conversation_id, node_id) DO NOTHING
                """, (cid, node_id, parent, mid))
                if message:
                    count += import_message(conn, cid, mid, title, message)
        if selected - found:
            raise ValueError("A selected conversation ID was missing from the export.")
    return count


def import_message(conn, cid, mid, title, message):
    content = message.get("content") or {}
    parts = content.get("parts") or []
    if not isinstance(parts, list):
        raise ValueError("Invalid message parts.")
    body = "\n".join(part for part in parts if isinstance(part, str))
    if not body and isinstance(content.get("text"), str):
        body = content["text"]
    role = message["author"]["role"]
    if not all(isinstance(value, str) and value for value in (mid, role)):
        raise ValueError("Invalid message ID or role.")
    return conn.execute("""
        INSERT INTO messages(conversation_id, message_id, title, role, created_at, body)
        VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(conversation_id, message_id) DO NOTHING
    """, (cid, mid, title, role, timestamp(message.get("create_time")), body)).rowcount


def search(conn, query, *, user_only=False):
    words = list(dict.fromkeys(re.findall(r"[^\W_]+", query)))[:12]
    if not words:
        return []
    match = " OR ".join(f'"{word}"' for word in words)
    return conn.execute("""
        SELECT messages.id, conversation_id, message_id, messages.title, role, created_at, messages.body
        FROM search_index JOIN messages ON messages.id=search_index.rowid
        WHERE search_index MATCH ? AND NOT deleted AND (NOT ? OR role='user')
        ORDER BY rank, messages.id LIMIT 30
    """, (match, user_only)).fetchall()


def write_export(conn, path):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
        out.write("{")
        separator = "\n"
        for name, query in (
            ("conversations", "SELECT * FROM conversations ORDER BY id"),
            ("nodes", "SELECT * FROM nodes ORDER BY conversation_id, node_id"),
            ("messages", f"SELECT {COLUMNS} FROM messages WHERE NOT deleted ORDER BY id"),
            ("accepted_memories", """
                SELECT c.category, c.text, m.conversation_id, m.message_id, m.created_at
                FROM memory_candidates c JOIN messages m ON m.id=c.message_row
                WHERE c.status='accepted' AND NOT m.deleted ORDER BY c.id
            """),
        ):
            out.write(separator + json.dumps(name) + ": [")
            row_separator = "\n"
            for row in conn.execute(query):
                out.write(row_separator + json.dumps(dict(row), ensure_ascii=True))
                row_separator = ",\n"
            out.write("\n]")
            separator = ",\n"
        out.write("\n}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path.home() / ".super-bot" / "chatgpt-archive.sqlite3")
    commands = parser.add_subparsers(dest="action", required=True)
    preview = commands.add_parser("preview")
    preview.add_argument("source", type=Path)
    importer = commands.add_parser("import")
    importer.add_argument("source", type=Path)
    importer.add_argument("conversation_ids", nargs="+")
    importer.add_argument("--approve-sensitive", action="store_true")
    finder = commands.add_parser("search")
    finder.add_argument("query")
    finder.add_argument("--user-only", action="store_true", help="Find project and preference candidates in your own messages")
    for action in ("show", "edit", "delete"):
        commands.add_parser(action).add_argument("id", type=int)
    commands.add_parser("export").add_argument("destination", type=Path)
    commands.add_parser("extract").add_argument("--batch", type=int, default=100)
    commands.add_parser("candidates").add_argument("--after", type=int, default=0)
    for action in ("edit", "accept", "reject"):
        commands.add_parser(f"candidate-{action}").add_argument("id", type=int)
    args = parser.parse_args()
    try:
        if args.action == "preview":
            for item in read_export(args.source):
                print(json.dumps({"id": item.get("conversation_id") or item.get("id"),
                                  "title": item.get("title")}, ensure_ascii=True))
            return
        if args.action == "import" and not args.approve_sensitive:
            raise ValueError("Review selected conversations and explicitly pass --approve-sensitive.")
        with closing(open_archive(args.db)) as conn, conn:
            if args.action == "extract":
                scanned, added = memory_candidates.extract(conn, args.batch)
                print(f"Scanned {scanned} messages. Added {added} candidates.")
            elif args.action == "candidates":
                for row in memory_candidates.review(conn, args.after):
                    print(json.dumps(dict(row), ensure_ascii=True))
            elif args.action.startswith("candidate-"):
                import sys
                action = args.action.removeprefix("candidate-")
                replacement = sys.stdin.read(601) if action == "edit" else ""
                memory_candidates.decide(conn, args.id, action, replacement)
            elif args.action == "import":
                selected = set(args.conversation_ids)
                print(f"Imported {import_records(conn, read_export(args.source), selected, approved=True)} messages.")
            elif args.action == "search":
                for row in search(conn, args.query, user_only=args.user_only):
                    print(json.dumps(dict(row), ensure_ascii=True))
            elif args.action == "show":
                row = conn.execute(f"SELECT {COLUMNS} FROM messages WHERE id=? AND NOT deleted", (args.id,)).fetchone()
                if row is None:
                    raise ValueError("Message was not found.")
                print(json.dumps(dict(row), ensure_ascii=True))
            elif args.action == "edit":
                import sys
                body = sys.stdin.read(MAX_BYTES + 1)
                if not body.strip() or len(body) > MAX_BYTES:
                    raise ValueError("Supply nonempty replacement text on stdin (up to 64 MiB).")
                if not conn.execute("UPDATE messages SET body=? WHERE id=? AND NOT deleted", (body, args.id)).rowcount:
                    raise ValueError("Message was not found.")
            elif args.action == "delete":
                if not conn.execute("""
                    UPDATE messages SET deleted=1, title='', role='', created_at=NULL, body=''
                    WHERE id=? AND NOT deleted
                """, (args.id,)).rowcount:
                    raise ValueError("Message was not found.")
            else:
                write_export(conn, args.destination)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.exit(1, f"Archive operation failed ({type(exc).__name__}).\n" if not isinstance(exc, ValueError)
                    else f"{exc}\n")


if __name__ == "__main__":
    main()
