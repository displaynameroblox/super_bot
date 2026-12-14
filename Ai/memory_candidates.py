"""Bounded, offline suggestions from explicit statements in archived user messages."""
import re

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_row INTEGER NOT NULL REFERENCES messages(id),
    category TEXT NOT NULL,
    subject TEXT NOT NULL,
    original TEXT NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    UNIQUE(message_row, category, original)
);
CREATE INDEX IF NOT EXISTS candidate_subject ON memory_candidates(category, subject);
CREATE TABLE IF NOT EXISTS extraction_progress (singleton INTEGER PRIMARY KEY CHECK(singleton=1), cursor INTEGER NOT NULL);
INSERT OR IGNORE INTO extraction_progress VALUES (1, 0);
CREATE TRIGGER IF NOT EXISTS invalidate_candidates AFTER UPDATE OF body, deleted ON messages
WHEN new.body IS NOT old.body OR new.deleted IS NOT old.deleted
BEGIN
    DELETE FROM memory_candidates WHERE message_row=old.id;
    UPDATE extraction_progress SET cursor=MIN(cursor, old.id-1) WHERE singleton=1;
END;
"""

PATTERNS = {
    "project": re.compile(r"^((?:my|our) project [\w -]+?) (?:uses|runs|targets|is)\s+.+", re.I),
    "technical": re.compile(r"^((?:my|our) (?:laptop|desktop|server|phone|editor|shell|os|gpu|hardware)) (?:uses|has|runs|is)\s+.+", re.I),
    "architecture": re.compile(r"^((?:for|in) [\w -]+?),? (?:we|I) (?:decided|chose|will use|use)\s+.+", re.I),
    "communication": re.compile(r"^I prefer (short|concise|detailed|English|Arabic) (?:answers|replies|responses)[.!]?", re.I),
}


def extract(conn, limit=100):
    if not 1 <= limit <= 250:
        raise ValueError("Batch size must be between 1 and 250.")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute("SELECT cursor FROM extraction_progress WHERE singleton=1").fetchone()[0]
        rows = conn.execute("""
            SELECT id, substr(body, 1, 8192) AS body FROM messages
            WHERE id>? AND role='user' AND NOT deleted ORDER BY id LIMIT ?
        """, (cursor, limit)).fetchall()
        count = 0
        for row in rows:
            for sentence in re.split(r"(?<=[.!?])\s+|\n", row["body"]):
                sentence = " ".join(sentence.split())
                if not 4 <= len(sentence) <= 600 or sentence.endswith("?"):
                    continue
                for category, pattern in PATTERNS.items():
                    match = pattern.fullmatch(sentence)
                    if match:
                        subject = match[1].casefold() if category != "communication" else "reply style"
                        count += conn.execute("""
                            INSERT INTO memory_candidates(message_row, category, subject, original, text)
                            VALUES (?,?,?,?,?) ON CONFLICT(message_row, category, original) DO NOTHING
                        """, (row["id"], category, subject, sentence, sentence)).rowcount
            conn.execute("UPDATE extraction_progress SET cursor=? WHERE singleton=1", (row["id"],))
    return len(rows), count


def review(conn, after=0):
    return conn.execute("""
        SELECT c.id, c.category, c.subject, c.text, c.status, m.conversation_id, m.message_id, m.created_at,
            EXISTS(SELECT 1 FROM memory_candidates q WHERE q.category=c.category AND q.subject=c.subject
                AND q.id<c.id AND lower(q.text)=lower(c.text) AND q.status<>'rejected') AS duplicate,
            EXISTS(SELECT 1 FROM memory_candidates q WHERE q.category=c.category AND q.subject=c.subject
                AND lower(q.text)<>lower(c.text) AND q.status<>'rejected') AS possible_conflict,
            EXISTS(SELECT 1 FROM memory_candidates q JOIN messages n ON n.id=q.message_row
                WHERE q.category=c.category AND q.subject=c.subject AND lower(q.text)<>lower(c.text)
                  AND n.created_at>m.created_at AND q.status<>'rejected') AS possibly_outdated
        FROM memory_candidates c JOIN messages m ON m.id=c.message_row
        WHERE NOT m.deleted AND c.id>? ORDER BY c.id LIMIT 50
    """, (after,)).fetchall()


def decide(conn, candidate, action, replacement=""):
    if action == "edit":
        replacement = replacement.strip()
        if not 1 <= len(replacement) <= 600:
            raise ValueError("Supply replacement text of 1 to 600 characters.")
        result = conn.execute("UPDATE memory_candidates SET text=? WHERE id=? AND status='pending'",
                              (replacement, candidate))
    else:
        statuses = {"accept": "accepted", "reject": "rejected"}
        result = conn.execute("UPDATE memory_candidates SET status=? WHERE id=? AND status='pending'",
                              (statuses[action], candidate))
    if not result.rowcount:
        raise ValueError("Pending candidate was not found.")
