"""Read-only event handling based on the observed JSON envelope.

A request-shaped event is not proof that a request is new, available or reserved.
No site requests or reservations are made here.
"""
from dataclasses import dataclass
import json
import re
import sqlite3
import time

MAX_FRAME = 1_000_000
DOI = re.compile(r"10\.\d{4,9}/[^\s<>\x00-\x1f]+", re.I)

@dataclass(frozen=True)
class Observation:
    doi: str

def parse_event_value(value) -> Observation | None:
    if not isinstance(value, dict) or "ping" in value or "pong" in value:
        return None
    request = value.get("request")
    if not isinstance(request, dict):
        return None
    doi = request.get("doi")
    if not isinstance(doi, str):
        return None
    doi = doi.strip()
    if len(doi) > 1024 or not DOI.fullmatch(doi):
        return None
    return Observation(doi.casefold())

def parse_event(frame: str | bytes) -> Observation | None:
    if not isinstance(frame, (str, bytes)) or len(frame) > MAX_FRAME:
        return None
    try:
        value = json.loads(frame)
    except (ValueError, UnicodeError, RecursionError):
        return None
    return parse_event_value(value)

class ObservationStore:
    """Persistent DOI observations, not a queue of available reservations."""
    def __init__(self, path, clock=time.time):
        self.clock = clock
        self.db = sqlite3.connect(path, timeout=5)
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS observations (
                doi TEXT PRIMARY KEY,
                first_seen REAL NOT NULL,
                last_seen REAL NOT NULL,
                sightings INTEGER NOT NULL CHECK(sightings > 0)
            )
        """)
        self.db.commit()

    def record(self, event: Observation) -> bool:
        """True for first recorded DOI, not necessarily a new site request."""
        now = self.clock()
        with self.db:
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO observations VALUES (?, ?, ?, 1)",
                (event.doi, now, now),
            )
            first = cursor.rowcount == 1
            if not first:
                self.db.execute(
                    "UPDATE observations SET last_seen=MAX(last_seen, ?), "
                    "sightings=sightings+1 WHERE doi=?", (now, event.doi)
                )
        return first

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0]

    def sightings(self, doi: str) -> int:
        row = self.db.execute(
            "SELECT sightings FROM observations WHERE doi=?", (doi.casefold(),)
        ).fetchone()
        return row[0] if row else 0

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

def ingest(frame, store: ObservationStore) -> str:
    event = parse_event(frame)
    if event is None:
        return "ignored"
    return "first_seen" if store.record(event) else "repeat_seen"
