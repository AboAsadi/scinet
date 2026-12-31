"""Reservation decision engine. Real site mutations intentionally not implemented."""
from dataclasses import dataclass
from pathlib import Path
import hashlib
import re
import sqlite3
import time
from scinet_core import ALLOWED_LICENSES

@dataclass(frozen=True)
class ReadyPaper:
    doi: str
    path: Path
    sha256: str
    license_id: str
    evidence: str
    reviewed: bool

def ready(paper: ReadyPaper) -> bool:
    if not paper.reviewed or not paper.evidence.strip():
        return False
    if paper.license_id.strip().lower() not in ALLOWED_LICENSES:
        return False
    if not re.fullmatch(r"10\.\d{4,9}/\S+",paper.doi,re.I):
        return False
    try:
        with paper.path.open("rb") as f:
            if f.read(5) != b"%PDF-":
                return False
            f.seek(0)
            h=hashlib.file_digest(f,"sha256").hexdigest()
        return h == paper.sha256.lower()
    except OSError:
        return False

class ReservationManager:
    """Persistent single-claim simulation with fail-closed uncertain outcomes."""
    def __init__(self, db_path, clock=time.time):
        self.clock=clock
        self.db=sqlite3.connect(db_path,timeout=5)
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute("""CREATE TABLE IF NOT EXISTS dry_claim (
            slot INTEGER PRIMARY KEY CHECK(slot=1), request_id TEXT NOT NULL,
            expires REAL NOT NULL, state TEXT NOT NULL
        )""")
        self.db.commit()

    def plan(self, request_id, doi, confirmed_available, paper):
        if not request_id or confirmed_available is not True:
            return "unconfirmed"
        if not isinstance(paper,ReadyPaper) or paper.doi.casefold()!=doi.casefold() or not ready(paper):
            return "not_ready"
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row=self.db.execute("SELECT expires,state FROM dry_claim WHERE slot=1").fetchone()
            if row and (row[1]=="uncertain" or row[0]>self.clock()):
                return "busy"
            self.db.execute("DELETE FROM dry_claim WHERE slot=1")
            self.db.execute("INSERT INTO dry_claim VALUES(1,?,?,?)",(request_id,self.clock()+1800,"simulated"))
        return "dry_run_reserved"

    def mark_uncertain(self):
        with self.db:
            self.db.execute("UPDATE dry_claim SET state='uncertain' WHERE slot=1")

    def reconcile(self, confirmed_released):
        if confirmed_released is not True:
            return False
        with self.db:
            self.db.execute("DELETE FROM dry_claim WHERE slot=1")
        return True

    def close(self):
        self.db.close()
