"""Fingerprint probes: what identifies an artifact's content (reproflow hashes the return value)."""
import sqlite3


def notes(path: str) -> list[str]:
    """The notes' texts, sorted: neither row order nor timestamps."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    return sorted(text for (text,) in db.execute("SELECT text FROM notes"))
