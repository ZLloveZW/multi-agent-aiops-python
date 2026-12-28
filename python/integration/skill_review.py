"""Staged guide revisions. Only a local operator can publish or undo a revision."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager

from integration.skill_store import Rejected, SkillStore, atomic_write, parse


def contents(guide):
    return guide.header + guide.body if guide else ""


def revision(name, before, after):
    return hashlib.sha256(json.dumps([name, before, after]).encode()).hexdigest()


class ReviewStore(SkillStore):
    @contextmanager
    def journal(self):
        path = self.overlay / "reviews.sqlite"
        if path.is_symlink():
            raise Rejected("invalid review journal")
        with closing(sqlite3.connect(path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("""CREATE TABLE IF NOT EXISTS revisions(
                id TEXT PRIMARY KEY, name TEXT, previous TEXT, candidate TEXT,
                had_override INTEGER, state TEXT DEFAULT 'pending',
                created TEXT DEFAULT CURRENT_TIMESTAMP, updated TEXT DEFAULT CURRENT_TIMESTAMP)""")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def commit(self, name, previous, text):
        guide = parse(name, text, require_category=previous is None)
        before, after = contents(previous), contents(guide)
        key = revision(name, before, after)
        with self._lock, self.journal() as db:
            if previous != self._load(name):
                raise Rejected("skill changed since snapshot")
            db.execute(
                """INSERT OR IGNORE INTO revisions(id,name,previous,candidate,had_override)
                          VALUES (?,?,?,?,?)""",
                (key, name, before, after, self._path(name).exists()),
            )
            if self.get(db, key)["state"] != "pending":
                raise Rejected("revision already reviewed")
        return key

    @staticmethod
    def get(db, key):
        row = db.execute("SELECT * FROM revisions WHERE id=?", (key,)).fetchone()
        if not row or revision(row["name"], row["previous"], row["candidate"]) != key:
            raise Rejected("unknown or corrupt revision")
        return row

    def preview(self, key):
        with self.journal() as db:
            row = self.get(db, key)
            if row["state"] != "pending" or contents(self._load(row["name"])) != row["previous"]:
                raise Rejected("stale revision")
            guides = self.session().guides
            guides[row["name"]] = parse(row["name"], row["candidate"], require_category=not row["previous"])
            return row["name"], {k: contents(g) for k, g in guides.items()}

    def publish(self, key, tested):
        with self._lock, self.journal() as db:
            row = self.get(db, key)
            name = row["name"]
            current = self.session().guides
            if (
                row["state"] != "pending"
                or contents(current.get(name)) != row["previous"]
                or {**{k: contents(g) for k, g in current.items()}, name: row["candidate"]} != tested
            ):
                raise Rejected("stale or untested revision")
            super().commit(name, current.get(name), row["candidate"])
            db.execute("UPDATE revisions SET state='published',updated=CURRENT_TIMESTAMP WHERE id=?", (key,))

    def rollback(self, key):
        with self._lock, self.journal() as db:
            row = self.get(db, key)
            name = row["name"]
            if row["state"] != "published" or contents(self._load(name)) != row["candidate"]:
                raise Rejected("not the current revision")
            path = self._path(name)
            if row["had_override"]:
                parse(name, row["previous"], require_category=not (self.seeds / name / "SKILL.md").exists())
                atomic_write(path, row["previous"])
            else:
                seed = self.seeds / name / "SKILL.md"
                if (seed.read_text(encoding="utf-8") if seed.exists() else "") != row["previous"]:
                    raise Rejected("seed changed since publication")
                path.unlink()
            self._cache.pop(name, None)
            db.execute("UPDATE revisions SET state='reverted',updated=CURRENT_TIMESTAMP WHERE id=?", (key,))
