import json
import sqlite3
from contextlib import contextmanager

from .common import now, private_dir, require

DDL = """
CREATE TABLE repos(id TEXT PRIMARY KEY, path TEXT UNIQUE NOT NULL, base TEXT NOT NULL, format TEXT NOT NULL);
CREATE TABLE tasks(id TEXT PRIMARY KEY, repo TEXT NOT NULL REFERENCES repos(id),
 state TEXT NOT NULL, reason TEXT, data TEXT NOT NULL);
CREATE UNIQUE INDEX active_repo ON tasks(repo) WHERE state NOT IN ('DONE','FAILED','CANCELLED');
CREATE TABLE runs(id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id), epoch INTEGER NOT NULL,
 profile TEXT NOT NULL, path TEXT NOT NULL, token_hash TEXT UNIQUE, started REAL NOT NULL,
 stopped REAL, UNIQUE(task,epoch));
CREATE TABLE leases(task TEXT PRIMARY KEY REFERENCES tasks(id), run TEXT UNIQUE REFERENCES runs(id),
 epoch INTEGER NOT NULL, expires REAL NOT NULL);
CREATE TABLE checkpoints(id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id),
 run TEXT REFERENCES runs(id), manifest TEXT NOT NULL, handoff TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE handoffs(id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id), checkpoint TEXT NOT NULL
 REFERENCES checkpoints(id), path TEXT NOT NULL, opened REAL NOT NULL, returned REAL, action TEXT, result TEXT);
CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT REFERENCES tasks(id),
 kind TEXT NOT NULL, at REAL NOT NULL, data TEXT NOT NULL);
CREATE TABLE requests(task TEXT NOT NULL REFERENCES tasks(id), request TEXT NOT NULL, fingerprint TEXT NOT NULL,
 result TEXT NOT NULL, PRIMARY KEY(task,request));
CREATE TABLE gate_results(id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id), candidate TEXT NOT NULL,
 contract TEXT NOT NULL, config TEXT NOT NULL, status TEXT NOT NULL, artifact TEXT NOT NULL);
CREATE TABLE decisions(id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id), kind TEXT NOT NULL,
 version INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'pending', data TEXT NOT NULL);
CREATE TABLE integration_ops(id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id), old TEXT NOT NULL,
 candidate TEXT NOT NULL, contract TEXT NOT NULL, gate TEXT NOT NULL REFERENCES gate_results(id), status TEXT NOT NULL);
CREATE UNIQUE INDEX one_intent ON integration_ops(task) WHERE status='intent';
PRAGMA user_version=1;
"""


CONTROL_DDL = """CREATE TABLE control_requests(scope TEXT NOT NULL, request TEXT NOT NULL,
 fingerprint TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(scope,request));"""


class Store:
    def __init__(self, root):
        self.root = private_dir(root)
        self.db = sqlite3.connect(root / "state.sqlite3", isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        require(version in (0, 1, 2), "UNSUPPORTED_SCHEMA", str(version))
        if not version:
            self.db.executescript("BEGIN IMMEDIATE;\n" + DDL + "\nCOMMIT;")

        if version < 2:
            self.db.executescript(
                "BEGIN IMMEDIATE;\n" + CONTROL_DDL + "\nPRAGMA user_version=2; COMMIT;"
            )

    def one(self, sql, *args):
        row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def rows(self, sql, *args):
        return [dict(r) for r in self.db.execute(sql, args)]

    def put(self, sql, *args):
        return self.db.execute(sql, args)

    @contextmanager
    def tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def event(self, task, kind, **data):
        self.put(
            "INSERT INTO events(task,kind,at,data) VALUES(?,?,?,?)", task, kind, now(), json.dumps(data)
        )
