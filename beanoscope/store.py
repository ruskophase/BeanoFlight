"""Atomic publication of compact numeric artifacts and searchable metadata."""

import json
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import numpy as np


class Store:
    def __init__(self, path):
        self.root = Path(path)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "experiments.sqlite3"
        with closing(sqlite3.connect(self.db)) as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS experiments (id TEXT PRIMARY KEY, created TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, notes TEXT NOT NULL, metadata TEXT NOT NULL)"
            )
            con.commit()

    def save(self, kind, name, notes, meta, arrays):
        key = uuid.uuid4().hex
        created = datetime.now(timezone.utc).isoformat(timespec="seconds")
        target = self.root / (key + ".npz")
        tmp = target.with_suffix(".partial")
        try:
            with tmp.open("xb") as out:
                np.savez_compressed(out, **arrays)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, target)
            with closing(sqlite3.connect(self.db)) as con:
                con.execute(
                    "INSERT INTO experiments VALUES(?,?,?,?,?,?)",
                    (
                        key,
                        created,
                        kind,
                        name,
                        notes,
                        json.dumps(meta, allow_nan=False),
                    ),
                )
                con.commit()
        except BaseException:
            tmp.unlink(missing_ok=True)
            target.unlink(missing_ok=True)
            raise
        return key

    def list(self, q=""):
        with closing(sqlite3.connect(self.db)) as con:
            con.row_factory = sqlite3.Row
            return [
                dict(r)
                for r in con.execute(
                    "SELECT id,created,kind,name,notes FROM experiments WHERE name LIKE ? OR notes LIKE ? ORDER BY created DESC,rowid DESC LIMIT 250",
                    (f"%{q}%", f"%{q}%"),
                )
            ]

    def get(self, key):
        with closing(sqlite3.connect(self.db)) as con:
            con.row_factory = sqlite3.Row
            row = con.execute("SELECT * FROM experiments WHERE id=?", (key,)).fetchone()
            if not row:
                raise KeyError("Experiment not found")
            item = dict(row)
            item["metadata"] = json.loads(item["metadata"])
            return item

    def arrays(self, key):
        self.get(key)
        return np.load(self.root / (key + ".npz"), allow_pickle=False)

    def edit(self, key, name, notes):
        self.get(key)
        with closing(sqlite3.connect(self.db)) as con:
            con.execute(
                "UPDATE experiments SET name=?,notes=? WHERE id=?", (name, notes, key)
            )
            con.commit()
