"""Local-only policy core; no network calls or real reservations."""
from dataclasses import dataclass
import re
import time

ALLOWED_LICENSES = {"cc0-1.0", "cc-by-4.0"}

@dataclass(frozen=True)
class Candidate:
    request_id: str
    doi: str
    license_id: str
    license_verified: bool

def eligible(candidate: Candidate) -> bool:
    return bool(
        candidate.request_id
        and re.fullmatch(r"10\.\d{4,9}/\S+", candidate.doi, re.I)
        and candidate.license_verified
        and candidate.license_id.strip().lower() in ALLOWED_LICENSES
    )

class DryRunReservation:
    """Single-process simulation; no claim is made against Sci-Net."""
    def __init__(self, ttl=1800, clock=time.monotonic):
        self.ttl = ttl
        self.clock = clock
        self.active_id = None
        self.expires_at = 0.0

    def active(self):
        if self.active_id is not None and self.clock() >= self.expires_at:
            self.release()
        return self.active_id

    def reserve(self, candidate: Candidate) -> bool:
        if self.active() is not None or not eligible(candidate):
            return False
        self.active_id = candidate.request_id
        self.expires_at = self.clock() + self.ttl
        return True

    def release(self):
        self.active_id = None
        self.expires_at = 0.0
