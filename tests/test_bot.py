import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from scinet_bot import State, Monitor, ReservationLedger, event_doi, verified_paper, main
from scinet_recovery import event_kind
from scinet_browser_reservation import select_take, select_release, reserve_request, reserve_direct

DOI = "10.1234/example"
URL = "https://sci-net.xyz/paper/10.1234/example"
DEST = "https://sci-net.xyz/take/fixture"
def origin(url):
    return url.startswith("https://sci-net.xyz/")
def row(**overrides):
    v = dict(i=0, near=True, visible=True, take=True, release=False, exclude=False,
             tag="a", image=True, href=DEST, handler=False)
    return dict(v, **overrides)

class ParserTests(unittest.TestCase):
    def test_explicit_events(self):
        for payload, expected in [
            ({"event":"request_created","request":{"doi":DOI}}, "new_candidate"),
            ({"request":{"event":"created","request":{"doi":DOI,"status":"new"}}}, "new_candidate"),
            ({"request":{"doi":DOI,"status":"new"}}, "unknown"),
            ({"request":{"doi":DOI}}, "unknown"),
            ({"event":"created","request":{"doi":DOI,"status":"released"}}, "unknown"),
            ({"event":"released","request":{"doi":DOI}}, "released_candidate"),
            ({"type":"request_reserved","request":{"doi":DOI}}, "reserved_candidate"),
        ]:
            with self.subTest(payload=payload):
                self.assertEqual(event_kind(json.dumps(payload)), expected)
    def test_nested_doi(self):
        self.assertEqual(event_doi(json.dumps({"request":{"request":{"doi":DOI}}})), DOI)
        self.assertIsNone(event_doi('{"ping":true}'))
        self.assertIsNone(event_doi("x"*1000001))
        self.assertIsNone(event_doi('{"request":{"doi":"10.1234/x y"}}'))

class StateTests(unittest.TestCase):
    def test_reservation_ledger_roundtrip_and_duplicate_lookup(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "reservation-list.json"
            ledger = ReservationLedger(path, clock=lambda: 123.0)
            self.assertFalse(ledger.contains(DOI))
            ledger.record(DOI, "confirmed_needs_upload")
            loaded = ReservationLedger(path)
            self.assertTrue(loaded.contains(DOI))
            self.assertEqual(loaded.entries[-1]["status"], "confirmed_needs_upload")

    def test_dedup_and_pending_survives_restart(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)/"state.sqlite"
            now = [0]
            s = State(path, clock=lambda:now[0])
            self.assertTrue(s.add(DOI, "New candidate"))
            self.assertFalse(s.add(DOI, "Existing"))
            self.assertTrue(s.begin(DOI))
            s.close()
            now[0] = 9999
            s = State(path, clock=lambda:now[0])
            self.assertFalse(s.begin("10.1234/next"))
            s.reconcile()
            self.assertTrue(s.begin("10.1234/next"))
            s.finish("10.1234/next", "confirmed")
            self.assertFalse(s.begin(DOI))
            now[0] += 1800
            self.assertTrue(s.begin(DOI))
            s.close()
    def test_manifest_file_integrity(self):
        with TemporaryDirectory() as temp:
            base = Path(temp)
            pdf = base/"sample.pdf"
            pdf.write_bytes(b"%PDF-1.4\nsynthetic")
            item = {"path":pdf.name, "sha256":hashlib.sha256(pdf.read_bytes()).hexdigest(),
                    "reviewed":True, "permission":"synthetic fixture"}
            self.assertTrue(verified_paper(DOI,{DOI:item},base))
            self.assertFalse(verified_paper(DOI,{DOI:dict(item,permission="")},base))
            self.assertFalse(verified_paper(DOI,{DOI:dict(item,reviewed=False)},base))
            pdf.write_bytes(b"%PDF-1.4\nchanged")
            self.assertFalse(verified_paper(DOI,{DOI:item},base))
    def test_monitor_readonly_and_dedup(self):
        with TemporaryDirectory() as temp:
            s = State(Path(temp)/"state.sqlite")
            frame = json.dumps({"event":"created","request":{"doi":DOI}})
            m = Monitor(SimpleNamespace(reserve_once=False,doi=None),s,{DOI:{}})
            m.initialized = True
            m.receive(frame)
            self.assertEqual(m.queue,[])
            self.assertFalse(s.add(DOI,"Duplicate"))
            s.close()
    def test_only_explicit_creation_queued(self):
        with TemporaryDirectory() as temp:
            s = State(Path(temp)/"state.sqlite")
            m = Monitor(SimpleNamespace(reserve_once=True,doi=None),s,{DOI:{}})
            m.initialized = True
            frame = json.dumps({"event":"created","request":{"doi":DOI}})
            m.receive(frame); m.receive(frame)
            self.assertEqual([x[0] for x in m.queue],[DOI])
            m.receive(json.dumps({"request":{"doi":"10.1234/other","status":"new"}}))
            self.assertEqual(len(m.queue),1)
            s.close()
    def test_cli_allows_reservation_without_manifest(self):
        with TemporaryDirectory() as temp, patch("scinet_live_monitor.main", return_value=0):
            self.assertEqual(
                main(["--reserve-once", "--doi", DOI, "--duration", "1",
                      "--state-dir", str(Path(temp) / "state")]),
                0,
            )

    def test_cli_allows_first_existing_without_manifest(self):
        with TemporaryDirectory() as temp, patch("scinet_live_monitor.main", return_value=0):
            self.assertEqual(
                main(["--reserve-once", "--first-existing", "--duration", "1",
                      "--state-dir", str(Path(temp) / "state")]),
                0,
            )

    def test_cli_allows_continuous_reservation_without_manifest(self):
        with TemporaryDirectory() as temp, patch("scinet_live_monitor.main", return_value=0):
            self.assertEqual(
                main(["--reserve-once", "--continuous-reserve", "--duration", "1",
                      "--state-dir", str(Path(temp) / "state"),
                      "--reservation-list", str(Path(temp) / "reservation-list.json")]),
                0,
            )

    def test_cli_rejects_conflicting_selection_modes(self):
        with self.assertRaises(SystemExit) as ex:
            main(["--reserve-once", "--first-existing", "--doi", DOI])
        self.assertEqual(ex.exception.code, 2)

    def test_explicit_creation_queues_without_manifest(self):
        with TemporaryDirectory() as temp:
            s = State(Path(temp) / "state.sqlite")
            m = Monitor(SimpleNamespace(reserve_once=True, doi=None), s, {})
            m.initialized = True
            m.receive(json.dumps({"event":"request_created","request":{"doi":DOI}}))
            self.assertEqual([x[0] for x in m.queue], [DOI])
            s.close()

    def test_continuous_mode_queues_new_event_even_if_doi_was_observed(self):
        with TemporaryDirectory() as temp:
            s = State(Path(temp) / "state.sqlite")
            args = SimpleNamespace(reserve_once=True, doi=None, continuous_reserve=True)
            m = Monitor(args, s, {})
            m.initialized = True
            s.add(DOI, "Historical")
            frame = json.dumps({"event": "request_created", "request": {"doi": DOI}})
            m.receive(frame)
            self.assertEqual([x[0] for x in m.queue], [DOI])
            s.close()

    def test_continuous_mode_queues_unverified_event_for_reserve_first(self):
        with TemporaryDirectory() as temp:
            s = State(Path(temp) / "state.sqlite")
            args = SimpleNamespace(reserve_once=True, doi=None, continuous_reserve=True)
            m = Monitor(args, s, {})
            m.initialized = True
            frame = json.dumps({"request": {"doi": DOI}})
            m.receive(frame)
            self.assertEqual([x[0] for x in m.queue], [DOI])
            s.close()

    def test_confirmed_without_manifest_is_marked_needs_upload(self):
        with TemporaryDirectory() as temp:
            s = State(Path(temp) / "state.sqlite")
            args = SimpleNamespace(reserve_once=True, doi=DOI, manifest=None,
                                   continuous_reserve=True)
            m = Monitor(args, s, {})
            ctx, page = Mock(), Mock()
            page.url = URL
            page.goto.return_value.status = 200
            page.locator.return_value.count.return_value = 0
            ctx.new_page.return_value = page
            def reserve_stub(*call_args):
                self.assertTrue(call_args[-1]())
                return "confirmed"
            with patch("scinet_bot.current_index", return_value={DOI: {URL}}), \
                 patch("scinet_bot.resolve", return_value=(URL, "unique")), \
                 patch("scinet_browser_reservation.reserve_request", side_effect=reserve_stub):
                m.trial(ctx, URL, page, DOI, 0)
            row = s.db.execute("SELECT status FROM active_claim WHERE slot=1").fetchone()
            self.assertEqual(row[0], "confirmed_needs_upload")
            s.close()

    def test_duplicate_is_released_and_slot_becomes_available(self):
        with TemporaryDirectory() as temp:
            base = Path(temp)
            s = State(base / "state.sqlite")
            ledger = ReservationLedger(base / "reservation-list.json")
            ledger.record(DOI, "confirmed")
            args = SimpleNamespace(reserve_once=True, doi=DOI, manifest=None,
                                   continuous_reserve=True)
            m = Monitor(args, s, {}, ledger)
            ctx, page = Mock(), Mock()
            page.url = URL
            page.goto.return_value.status = 200
            page.locator.return_value.count.return_value = 0
            ctx.new_page.return_value = page
            def reserve_stub(*call_args):
                self.assertTrue(call_args[-1]())
                return "confirmed"
            with patch("scinet_bot.current_index", return_value={DOI: {URL}}), \
                 patch("scinet_bot.resolve", return_value=(URL, "unique")), \
                 patch("scinet_browser_reservation.reserve_request", side_effect=reserve_stub), \
                 patch("scinet_browser_reservation.release_request", return_value="released"):
                m.trial(ctx, URL, page, DOI, 0)
            self.assertEqual(m.outcome, "duplicate_released")
            self.assertFalse(m.attempted)
            self.assertIsNone(s.db.execute("SELECT * FROM active_claim").fetchone())
            self.assertEqual(ledger.entries[-1]["status"], "duplicate_released")
            s.close()

    def test_monitor_direct_endpoint_marks_confirmed_needs_upload(self):
        with TemporaryDirectory() as temp:
            s = State(Path(temp) / "state.sqlite")
            args = SimpleNamespace(reserve_once=True, doi=DOI, manifest=None,
                                   continuous_reserve=True, direct_reserve=True)
            m = Monitor(args, s, {})
            ctx, page = Mock(), Mock()
            page.url = URL
            ctx.new_page.return_value = page
            def reserve_stub(*call_args, **call_kwargs):
                self.assertTrue(call_args[5]())
                return "confirmed"
            with patch("scinet_bot.current_index", return_value={DOI: {URL}}), \
                 patch("scinet_bot.resolve", return_value=(URL, "unique")), \
                 patch("scinet_browser_reservation.reserve_direct", side_effect=reserve_stub):
                m.trial(ctx, URL, page, DOI, 0)
            self.assertEqual(m.outcome, "confirmed_needs_upload")
            row = s.db.execute("SELECT status FROM active_claim WHERE slot=1").fetchone()
            self.assertEqual(row[0], "confirmed_needs_upload")
            s.close()

class BrowserAdapterTests(unittest.TestCase):
    def test_select_unambiguous(self):
        self.assertEqual(select_take([row()], URL, origin)[1], DEST)
        for rows in ([row(),row(i=1)], [row(visible=False)], [row(release=True)],
                     [row(href="https://elsewhere.test/take")], [row(handler=True)]):
            self.assertIsNone(select_take(rows, URL, origin))

    def test_select_release_requires_one_same_origin_control(self):
        release = row(release=True, take=False, href=DEST)
        self.assertEqual(select_release([release], URL, origin)[1], DEST)
        self.assertIsNone(select_release([release, dict(release, i=1)], URL, origin))
        self.assertIsNone(select_release([row(release=True, href="https://elsewhere.test/release")], URL, origin))
    def run_adapter(self, owned, grant=True, crash=False):
        page, verify = Mock(), Mock()
        page.url = verify.url = URL
        page.context.new_page.return_value = verify
        verify.goto.return_value.status = 200
        verify.locator.return_value.count.return_value = 0
        click = page.locator.return_value.nth.return_value.click
        if crash:
            click.side_effect = TimeoutError
        permit, begin = Mock(), Mock(return_value=grant)
        with patch("scinet_browser_reservation.controls",return_value=[row()]), \
             patch("scinet_browser_reservation.own_state",return_value=False), \
             patch("scinet_browser_reservation.state_snapshot",side_effect=[(False,[]),(owned,[])]):
            result = reserve_request(page, URL, origin, permit, begin)
        return result,click,permit,begin
    def test_confirmed(self):
        result,click,permit,begin = self.run_adapter(True)
        self.assertEqual(result,"confirmed")
        click.assert_called_once()
        begin.assert_called_once()
        self.assertEqual(permit.call_args_list[-1].args,(None,))
    def test_uncertain_timeout_no_retry(self):
        result,click,_,_ = self.run_adapter(False,crash=True)
        self.assertEqual(result,"uncertain")
        click.assert_called_once()
    def test_busy_no_click(self):
        result,click,_,_ = self.run_adapter(False,grant=False)
        self.assertEqual(result,"busy")
        click.assert_not_called()

    def run_direct(self, owned, grant=True):
        page = Mock()
        page.url = URL
        action = Mock(status=302, headers={"location": URL}, url=DEST)
        verify = Mock(status=200, headers={}, url=URL)
        verify.text.return_value = "You have reserved this request"
        page.context.request.get.side_effect = [action, verify]
        page.goto.return_value.status = 200
        page.locator.return_value.count.return_value = 0
        permit, begin = Mock(), Mock(return_value=grant)
        with patch("scinet_browser_reservation.controls", return_value=[row()]), \
             patch("scinet_browser_reservation.own_state", return_value=False), \
             patch("scinet_browser_reservation.state_snapshot", return_value=(owned, [])):
            result = reserve_direct(page, DEST, URL, origin, permit, begin, referer=URL)
        return result, page, permit, begin

    def test_direct_confirmed_uses_one_context_get(self):
        result, page, permit, begin = self.run_direct(True)
        self.assertEqual(result, "confirmed")
        page.context.request.get.assert_any_call(
            DEST, timeout=12000, max_redirects=0, headers={"Referer": URL})
        page.context.request.get.assert_any_call(
            URL, timeout=12000, max_redirects=5, headers={"Referer": URL})
        page.goto.assert_not_called()
        begin.assert_called_once()
        self.assertEqual(permit.call_args_list[-1].args, (None,))

    def test_direct_busy_sends_no_request(self):
        result, page, _, begin = self.run_direct(False, grant=False)
        self.assertEqual(result, "busy")
        page.context.request.get.assert_not_called()
        begin.assert_called_once()
