import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from scinet_events import parse_event, ObservationStore, ingest
from scinet_core import Candidate, DryRunReservation, eligible

def sample(doi="10.1234/Example", **extra):
    return json.dumps({"request":{"doi":doi,"request":{"state":"example"}},**extra})

class EventTests(unittest.TestCase):
    def test_event(self):
        self.assertEqual(parse_event(sample()).doi,"10.1234/example")
    def test_bytes(self):
        self.assertIsNotNone(parse_event(sample().encode()))
    def test_heartbeat(self):
        for data in ('{"ping":true}','{"pong":"ok"}'):
            self.assertIsNone(parse_event(data))
    def test_wrong_envelope(self):
        for data in ('null','[]','{"doi":"10.1234/example"}','{"request":[]}','{"request":{"doi":1}}'):
            self.assertIsNone(parse_event(data))
    def test_malformed(self):
        for data in ('{', b'\xff', 'x'*1000001):
            self.assertIsNone(parse_event(data))
    def test_invalid_doi(self):
        for doi in ("invalid","10.1234/a b","10.1234/a\nline","10.1234/"):
            self.assertIsNone(parse_event(sample(doi)))
    def test_persistent_deduplication(self):
        with TemporaryDirectory() as temp:
            db=Path(temp)/"observations.sqlite"
            with ObservationStore(db) as store:
                self.assertEqual(ingest(sample(),store),"first_seen")
                self.assertEqual(ingest(sample("10.1234/EXAMPLE"),store),"repeat_seen")
                self.assertEqual(ingest('{"ping":true}',store),"ignored")
                self.assertEqual(store.count(),1)
            with ObservationStore(db) as store:
                self.assertEqual(ingest(sample(),store),"repeat_seen")
                self.assertEqual(store.sightings("10.1234/example"),3)
                self.assertEqual(ingest(sample("10.1234/other"),store),"first_seen")
                self.assertEqual(store.count(),2)

class ReservationPolicyTests(unittest.TestCase):
    def test_policy(self):
        self.assertTrue(eligible(Candidate("a","10.1234/example","cc-by-4.0",True)))
        for license_id,verified in (("unknown",True),("cc-by-4.0",False),("all-rights-reserved",True)):
            self.assertFalse(eligible(Candidate("a","10.1234/example",license_id,verified)))
    def test_dry_run(self):
        now=[0]
        r=DryRunReservation(clock=lambda:now[0])
        a=Candidate("a","10.1234/a","cc0-1.0",True)
        b=Candidate("b","10.1234/b","cc0-1.0",True)
        self.assertTrue(r.reserve(a))
        self.assertFalse(r.reserve(b))
        now[0]=1800
        self.assertTrue(r.reserve(b))
        r.release()
        self.assertIsNone(r.active())

if __name__=="__main__":
    unittest.main()
