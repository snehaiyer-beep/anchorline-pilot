import itertools
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
_ids = itertools.count(1)


class FakeDB:
    """In-memory stand-in for worker.db.DB (filters are ignored; enough for logic tests)."""

    def __init__(self):
        self.t = {}

    def select(self, table, **p):
        return list(self.t.get(table, []))

    def insert(self, table, rows, on_conflict=None, ignore=False, merge=False):
        rows = rows if isinstance(rows, list) else [rows]
        out = []
        for r in rows:
            r = dict(r)
            tbl = self.t.setdefault(table, [])
            if on_conflict:
                keys = on_conflict.split(",")
                dup = next((x for x in tbl if all(x.get(k) == r.get(k) for k in keys)), None)
                if dup is not None:
                    if merge:
                        dup.update(r)
                        out.append(dup)
                    continue
            r.setdefault("id", f"id{next(_ids):08d}")
            tbl.append(r)
            out.append(r)
        return out

    def delete(self, table, **p):
        self.t[table] = []

    def update(self, table, match, values):
        for r in self.t.get(table, []):
            if all(r.get(k) == v for k, v in match.items()):
                r.update(values)
