import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from dataclasses import replace
from scinet_reservation import ReadyPaper, ReservationManager, ready
from scinet_recovery import Recovery, classify

class ReservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name)
        self.path=root/"fixture.pdf"
        # Header-only synthetic fixture; this test does not validate real PDF content.
        self.path.write_bytes(b"%PDF-1.4\nsynthetic test data\n")
        self.paper=ReadyPaper("10.1234/example",self.path,hashlib.sha256(self.path.read_bytes()).hexdigest(),"cc-by-4.0","synthetic evidence",True)
        self.db=root/"state.sqlite"
        self.now=0
        self.m=ReservationManager(self.db,clock=lambda:self.now)
        self.addCleanup(self.m.close)
    def test_readiness(self):
        self.assertTrue(ready(self.paper))
        for paper in (replace(self.paper,reviewed=False),replace(self.paper,evidence=""),replace(self.paper,license_id="unknown"),replace(self.paper,sha256="bad")):
            self.assertFalse(ready(paper))
    def test_unconfirmed(self):
        self.assertEqual(self.m.plan("a",self.paper.doi,False,self.paper),"unconfirmed")
    def test_wrong_paper(self):
        self.assertEqual(self.m.plan("a","10.1234/other",True,self.paper),"not_ready")
    def test_one_slot_and_expiry(self):
        self.assertEqual(self.m.plan("a",self.paper.doi,True,self.paper),"dry_run_reserved")
        self.assertEqual(self.m.plan("b",self.paper.doi,True,self.paper),"busy")
        self.now=1800
        self.assertEqual(self.m.plan("b",self.paper.doi,True,self.paper),"dry_run_reserved")
    def test_restart_and_uncertain(self):
        self.m.plan("a",self.paper.doi,True,self.paper)
        self.m.mark_uncertain()
        self.now=9999
        m=ReservationManager(self.db,clock=lambda:self.now)
        try:
            self.assertEqual(m.plan("b",self.paper.doi,True,self.paper),"busy")
            self.assertFalse(m.reconcile(False))
            self.assertTrue(m.reconcile(True))
            self.assertEqual(m.plan("b",self.paper.doi,True,self.paper),"dry_run_reserved")
        finally:
            m.close()
    def test_file_changed(self):
        self.path.write_bytes(b"%PDF-other")
        self.assertFalse(ready(self.paper))
    def test_recovery(self):
        r=Recovery()
        self.assertEqual(r.next_delay(1),2)
        self.assertEqual(r.next_delay(1),4)
        self.assertTrue(r.renew_session())
        self.assertFalse(r.renew_session())
        r.healthy()
        self.assertTrue(r.renew_session())
    def test_ambiguous_event(self):
        self.assertEqual(classify('{"event":"created","request":{"doi":"10.1234/example","status":"reserved"}}'),"unknown")
