"""Add a batch of notes to a SQLite database and print how many it holds."""
import argparse
import sqlite3
import time
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="notes.db")
    parser.add_argument("--batch", type=int, default=1)
    args = parser.parse_args()

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(args.db)
    db.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, text TEXT, created_at REAL)")
    for i in range(3):
        db.execute("INSERT INTO notes (text, created_at) VALUES (?, ?)", (f"note {args.batch}-{i}", time.time()))
    db.commit()
    (count,) = db.execute("SELECT count(*) FROM notes").fetchone()
    print(f"notes={count}")
    return 0
