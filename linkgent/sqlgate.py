"""A portable read-only SQLite query gate with a trusted schema and test vectors."""

import json
import sqlite3
import sys


def checks(config, statement):
    con = sqlite3.connect(":memory:")
    try:
        con.execute("PRAGMA trusted_schema=OFF")

        def setup_authorizer(op, first, second, database, source):
            allowed = {
                sqlite3.SQLITE_CREATE_TABLE,
                sqlite3.SQLITE_CREATE_INDEX,
                sqlite3.SQLITE_INSERT,
                sqlite3.SQLITE_READ,
                sqlite3.SQLITE_UPDATE,
                sqlite3.SQLITE_TRANSACTION,
                sqlite3.SQLITE_SELECT,
            }
            return (
                sqlite3.SQLITE_OK
                if op in allowed and database in (None, "main")
                else sqlite3.SQLITE_DENY
            )

        con.set_authorizer(setup_authorizer)
        for setup in config["setup"]:
            con.execute(setup)
        con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
        con.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 65536)
        con.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)

        def authorize(op, first, second, database, source):
            if op == sqlite3.SQLITE_SELECT or (op == sqlite3.SQLITE_READ and database == "main"):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        con.set_authorizer(authorize)
        results = []
        for case in config["cases"]:
            budget = iter(range(1000))
            con.set_progress_handler(lambda: next(budget, None) is None, 100)
            try:
                rows = con.execute(statement, case["args"]).fetchmany(len(case["rows"]) + 1)
                passed = [list(row) for row in rows] == case["rows"]
                results.append({"name": case["name"], "passed": passed, "rowCount": len(rows)})
            except sqlite3.Error:
                results.append({"name": case["name"], "passed": False, "error": "QUERY_REJECTED"})
        return results
    finally:
        con.close()


if __name__ == "__main__":
    payload = json.load(sys.stdin)
    results = checks(payload["config"], payload["statement"])
    print(json.dumps(results))
    sys.exit(0 if all(c["passed"] for c in results) else 1)
