"""Consolidated Sci-Net monitor and one-shot reservation adapter.

Default mode is observation only. Live reservations require an explicit one-shot
flag. A PDF manifest is optional: the bot can reserve first and leave the upload
to the account owner. Successful reservations and duplicate releases are written
to a small JSON ledger; the workflow may commit that ledger to the repository.
"""
import argparse
import hashlib
import json
from pathlib import Path
import random
import signal
import sqlite3
import time
from urllib.parse import quote, unquote, urljoin, urlsplit

from scinet_events import parse_event_value, MAX_FRAME
from scinet_recovery import event_kind_value, Recovery
from scinet_link_resolution import build_index, resolve, doi_value, ACTION


EVENT_POLL_MS = 5


def decode_frame(frame):
    """Decode one WebSocket frame once for all monitor decisions."""
    if not isinstance(frame, (str, bytes)) or len(frame) > MAX_FRAME:
        return None, None, "unknown"
    try:
        value = json.loads(frame)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return None, None, "unknown"
    event = parse_event_value(value)
    if event is None and isinstance(value, dict):
        request = value.get("request")
        nested = request.get("request") if isinstance(request, dict) else None
        if isinstance(nested, dict):
            try:
                event = parse_event_value({"request": nested})
            except (ValueError, TypeError, RecursionError):
                event = None
    return value, event, event_kind_value(value)


def event_doi(frame):
    _, event, _ = decode_frame(frame)
    return doi_value(event.doi) if event else None


def event_key(frame, value=None):
    """Return a stable key for one WebSocket event, independent of DOI history."""
    if value is None:
        if not isinstance(frame, (str, bytes)) or len(frame) > MAX_FRAME:
            return None
        try:
            value = json.loads(frame)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return None
    if not isinstance(value, dict):
        return None
    request = value.get("request")
    if isinstance(request, dict) and isinstance(request.get("request"), dict):
        request = request["request"]
    if isinstance(request, dict):
        for key in ("id", "request_id", "uuid", "pk"):
            identifier = request.get(key)
            if isinstance(identifier, (str, int)) and str(identifier):
                return f"id:{identifier}"
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "frame:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class State:
    """Durably deduplicated observations and one account-wide reservation slot."""
    def __init__(self, path, clock=time.time):
        self.clock = clock
        self.db = sqlite3.connect(path, timeout=5)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS events (
                doi TEXT PRIMARY KEY, label TEXT NOT NULL, observed REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS active_claim (
                slot INTEGER PRIMARY KEY CHECK(slot=1), doi TEXT NOT NULL,
                status TEXT NOT NULL, expires REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS results (
                doi TEXT NOT NULL, result TEXT NOT NULL, observed REAL NOT NULL
            );
        """)
        self.db.commit()

    def add(self, doi, label):
        with self.db:
            cur = self.db.execute("INSERT OR IGNORE INTO events VALUES(?,?,?)",
                                  (doi, label, self.clock()))
        return cur.rowcount == 1

    def seed(self, path):
        if not path or not path.is_file():
            return
        for line in path.read_text().splitlines():
            if line.startswith("| 20"):
                fields = line.split("|")
                if len(fields) >= 5 and (doi := doi_value(fields[2])):
                    self.add(doi, "Historical")

    def record(self, doi, result):
        with self.db:
            self.db.execute("INSERT INTO results VALUES(?,?,?)",
                            (doi, result, self.clock()))
        print("RESERVATION:", doi, result, flush=True)

    def begin(self, doi):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT status,expires FROM active_claim").fetchone()
            if row and (row[0] != "confirmed" or row[1] > self.clock()):
                return False
            self.db.execute("DELETE FROM active_claim")
            self.db.execute("INSERT INTO active_claim VALUES(1,?,?,?)",
                            (doi, "pending", self.clock()+1800))
        return True

    def finish(self, doi, result):
        with self.db:
            self.db.execute("UPDATE active_claim SET status=?,expires=? WHERE doi=?",
                            (result, self.clock()+1800, doi))
            self.db.execute("INSERT INTO results VALUES(?,?,?)",
                            (doi, result, self.clock()))
        print("RESERVATION:", doi, result, flush=True)

    def release(self, doi, result):
        """Clear the local active slot only after the site confirmed release."""
        with self.db:
            self.db.execute("DELETE FROM active_claim WHERE doi=?", (doi,))
            self.db.execute("INSERT INTO results VALUES(?,?,?)",
                            (doi, result, self.clock()))
        print("RESERVATION:", doi, result, flush=True)

    def reconcile(self):
        with self.db:
            self.db.execute("DELETE FROM active_claim")

    def close(self):
        self.db.close()


def load_manifest(path):
    entries = json.loads(path.read_text())
    if not isinstance(entries, dict):
        raise ValueError("Manifest must be an object keyed by DOI")
    return {doi_value(k): v for k, v in entries.items() if doi_value(k) and isinstance(v, dict)}


def verified_paper(doi, entries, base):
    """Check a reviewed local file and recorded redistribution permission."""
    item = entries.get(doi)
    if not item or item.get("reviewed") is not True:
        return False
    if not isinstance(item.get("permission"), str) or not item["permission"].strip():
        return False
    if not isinstance(item.get("path"), str) or not isinstance(item.get("sha256"), str):
        return False
    try:
        path = (base / item["path"]).resolve()
        with path.open("rb") as f:
            if f.read(5) != b"%PDF-":
                return False
            f.seek(0)
            return hashlib.file_digest(f, "sha256").hexdigest() == item["sha256"].lower()
    except OSError:
        return False


class ReservationLedger:
    """A repository-friendly history of successful claims and duplicate releases."""

    DUPLICATE_STATUSES = frozenset({
        "confirmed", "confirmed_needs_upload", "uploaded", "duplicate_released",
    })

    def __init__(self, path, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self.entries = []
        if self.path.is_file():
            value = json.loads(self.path.read_text())
            if isinstance(value, dict):
                value = value.get("reservations", [])
            if not isinstance(value, list):
                raise ValueError("Reservation list must contain an array")
            self.entries = [item for item in value if isinstance(item, dict)]

    def contains(self, doi):
        normalized = doi_value(doi)
        return any(
            doi_value(item.get("doi", "")) == normalized
            and item.get("status") in self.DUPLICATE_STATUSES
            for item in self.entries
        )

    def record(self, doi, status, detail_url=None, reason=None):
        item = {
            "doi": doi_value(doi),
            "status": status,
            "observed": self.clock(),
        }
        if detail_url:
            item["detail_url"] = detail_url
        if reason:
            item["reason"] = reason
        self.entries.append(item)
        self.save()

    def save(self):
        self.path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        payload = {"version": 1, "reservations": self.entries}
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        temporary.replace(self.path)


def current_index(page):
    anchors = page.locator("a[href]").evaluate_all(
        "(els)=>els.map(e=>[e.href,e.innerText||e.textContent||''])")
    return build_index(anchors, page.url)[0]


class Monitor:
    def __init__(self, args, state, manifest, ledger=None):
        self.args = args
        self.state = state
        self.manifest = manifest
        self.ledger = ledger
        self.stopped = False
        self.initialized = False
        self.buffer = []
        self.queue = []
        self.candidate_keys = set()
        self.attempted = False
        self.outcome = None
        self.allowed_action = None
        self.recovery = Recovery()

    def stop(self, *_):
        self.stopped = True

    def receive(self, frame):
        if not self.initialized:
            if len(self.buffer) < 1000 and isinstance(frame, (str, bytes)) and len(frame) <= 100000:
                self.buffer.append(frame)
            return
        value, event, kind = decode_frame(frame)
        doi = doi_value(event.doi) if event else None
        if not doi:
            return
        label = "New candidate" if kind == "new_candidate" else (
            "Unverified first seen" if kind == "unknown" else "Existing event")
        first_seen = self.state.add(doi, label)
        if first_seen or kind == "new_candidate":
            print("OBSERVED DOI:", doi, label, flush=True)
        candidate_signal = kind == "new_candidate"
        if getattr(self.args, "continuous_reserve", False) and kind == "unknown":
            # A request-shaped frame received after the baseline can be a real
            # creation event whose server envelope omitted the creation marker.
            # The live runner reserves first and lets the ledger/release step
            # decide whether it is a duplicate.
            candidate_signal = True
        if not candidate_signal or not self.args.reserve_once or self.args.doi:
            return
        key = event_key(frame, value)
        if not key or key in self.candidate_keys:
            return
        self.candidate_keys.add(key)
        can_queue = getattr(self.args, "continuous_reserve", False) or not self.attempted
        if can_queue and len(self.queue) < 100 and not any(item[0] == doi for item in self.queue):
            self.queue.append((doi, time.monotonic()))
            print("CANDIDATE queued:", doi, label, flush=True)

    def permit(self, url):
        self.allowed_action = url

    def trial(self, ctx, landing, monitor_page, doi, received_at):
        from scinet_browser_reservation import reserve_direct, reserve_request, release_request, own_state, state_snapshot
        import scinet_live_monitor as live
        if self.attempted or not self.args.reserve_once:
            return
        duplicate = bool(self.ledger and self.ledger.contains(doi))
        # A paper file is optional at reservation time. If a reviewed manifest is
        # present, it is checked after the reservation succeeds; it never blocks
        # the user's chance to claim the request.
        paper_ready = bool(
            self.args.manifest
            and self.manifest
            and verified_paper(doi, self.manifest, self.args.manifest.parent)
        )
        page = ctx.new_page()
        page.set_default_timeout(5000)
        page.set_default_navigation_timeout(12000)
        print("EVENT to trial elapsed ms:", round((time.monotonic()-received_at)*1000), flush=True)
        def begin():
            self.attempted = True  # Never try a different article after a mutation is possible.
            return self.state.begin(doi)
        try:
            if getattr(self.args, "direct_reserve", False):
                action_url = urljoin(landing, "/take/" + quote(doi, safe="/"))
                print("DIRECT endpoint:", action_url, flush=True)
                direct_meta = {}
                result = reserve_direct(page, action_url,
                                        None,
                                        live.same_origin, self.permit, begin,
                                        referer=landing, metadata=direct_meta)
                target = direct_meta.get("verify_url")
                status = "unique" if target and target != landing else "missing"
                if result == "confirmed" and duplicate:
                    if status == "unique" and page.url != target:
                        response = page.goto(target, wait_until="domcontentloaded")
                        if not response or response.status != 200 or page.url != target:
                            status = "unavailable"
                    if status != "unique":
                        target, status = resolve(current_index(monitor_page), doi)
                        if status == "unique":
                            response = page.goto(target, wait_until="domcontentloaded")
                            if not response or response.status != 200 or page.url != target:
                                status = "unavailable"
                    if not target or target == landing:
                        result = "duplicate_release_unavailable"
                        self.state.finish(doi, result)
                    elif status != "unique":
                        result = "duplicate_release_unavailable"
                        self.state.finish(doi, result)
                    else:
                        released = release_request(page, target, live.same_origin, self.permit)
                        if released == "released":
                            result = "duplicate_released"
                            self.state.release(doi, result)
                            if self.ledger:
                                self.ledger.record(doi, result, target,
                                                  "DOI was already present in reservation-list.json")
                            print("DUPLICATE:", doi, "released; continuing", flush=True)
                            self.attempted = False
                        elif released == "not_available":
                            result = "duplicate_release_unavailable"
                            self.state.finish(doi, result)
                        else:
                            result = "duplicate_release_uncertain"
                            self.state.finish(doi, result)
                elif result == "confirmed" and not paper_ready:
                    result = "confirmed_needs_upload"
                if result in ("confirmed", "confirmed_needs_upload"):
                    self.state.finish(doi, result)
                    if self.ledger:
                        self.ledger.record(doi, result, target)
                elif result not in ("duplicate_released", "duplicate_release_unavailable", "duplicate_release_uncertain"):
                    self.state.record(doi, result)
                self.outcome = result
                if (result == "not_available"
                        and getattr(self.args, "continuous_reserve", False)):
                    # No own state and no visible take control means this
                    # candidate is gone; clear only the pending local slot and
                    # continue listening for the next event.
                    self.state.reconcile()
                    self.attempted = False
                if result in ("already_owned", "busy"):
                    self.attempted = True
                return
            target, status = resolve(current_index(monitor_page), doi)
            if status == "missing":
                response = page.goto(landing, wait_until="domcontentloaded")
                if not response or response.status != 200 or page.locator("input[type=password]").count():
                    self.state.record(doi, "listing_unavailable")
                    return
                if own_state(page) or state_snapshot(page)[0]:
                    self.attempted = True
                    self.state.record(doi, "existing_reservation_suspected")
                    return
                target, status = resolve(current_index(page), doi)
            if status != "unique":
                self.state.record(doi, "detail_" + status)
                return
            response = page.goto(target, wait_until="domcontentloaded")
            if not response or response.status != 200 or page.url != target or page.locator("input[type=password]").count():
                self.state.record(doi, "detail_unavailable")
                return

            print("DETAIL resolved elapsed ms:", round((time.monotonic()-received_at)*1000), flush=True)
            result = reserve_request(page, target, live.same_origin, self.permit, begin)
            if result == "confirmed" and duplicate:
                released = release_request(page, target, live.same_origin, self.permit)
                if released == "released":
                    result = "duplicate_released"
                    self.state.release(doi, result)
                    if self.ledger:
                        self.ledger.record(doi, result, target,
                                          "DOI was already present in reservation-list.json")
                    print("DUPLICATE:", doi, "released; continuing", flush=True)
                    # The site confirmed that the slot is free, so another
                    # candidate may safely be attempted in this run.
                    self.attempted = False
                elif released == "not_available":
                    result = "duplicate_release_unavailable"
                    self.state.finish(doi, result)
                else:
                    result = "duplicate_release_uncertain"
                    self.state.finish(doi, result)
            else:
                if result == "confirmed" and not paper_ready:
                    result = "confirmed_needs_upload"
                if result in ("confirmed", "confirmed_needs_upload", "uncertain"):
                    self.state.finish(doi, result)
                else:
                    self.state.record(doi, result)
                if result in ("confirmed", "confirmed_needs_upload") and self.ledger:
                    self.ledger.record(doi, result, target)
            self.outcome = result
            if result in ("already_owned", "busy"):
                self.attempted = True
        except Exception as exc:
            self.state.record(doi, "uncertain" if self.attempted else "read_failed")
            print("Trial stopped:", type(exc).__name__, flush=True)
        finally:
            self.permit(None)
            page.close()

    def observe(self, jar, url):
        from playwright.sync_api import sync_playwright
        import scinet_live_monitor as live
        deadline = time.monotonic() + self.args.duration
        success = ("confirmed", "confirmed_needs_upload", "duplicate_released")
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(service_workers="block", accept_downloads=False)
                cookies = []
                for c in jar:
                    if c.domain.lstrip(".") == "sci-net.xyz":
                        entry = {"name": c.name, "value": c.value, "domain": c.domain,
                                 "path": c.path, "secure": c.secure}
                        if c.expires is not None:
                            entry["expires"] = c.expires
                        cookies.append(entry)
                ctx.add_cookies(cookies)

                def guard(route):
                    req = route.request
                    if self.allowed_action and req.url == self.allowed_action and req.method == "GET":
                        self.permit(None)
                        route.continue_()
                    elif (not live.same_origin(req.url) or req.method not in ("GET", "HEAD")
                          or ACTION.search(unquote(urlsplit(req.url).path))):
                        route.abort()
                    else:
                        route.continue_()

                ctx.route("**/*", guard)

                def ws_guard(route):
                    u = urlsplit(route.url)
                    if u.scheme == "wss" and u.netloc == "sci-net.xyz":
                        route.connect_to_server()
                    else:
                        route.close()

                ctx.route_web_socket("**/*", ws_guard)
                while not self.stopped and time.monotonic() < deadline:
                    page = ctx.new_page()
                    active = set()

                    def attach(ws):
                        active.add(ws)
                        ws.on("framereceived", self.receive)
                        ws.on("close", lambda _: active.discard(ws))

                    page.on("websocket", attach)
                    try:
                        response = page.goto(url, wait_until="domcontentloaded", timeout=25000)
                        if not response or response.status != 200 or page.locator("input[type=password]").count():
                            print("STOP: session unavailable; fresh login required", flush=True)
                            return 3
                        baseline = set(current_index(page))
                        if not self.initialized:
                            if not baseline:
                                print("STOP: baseline unavailable", flush=True)
                                return 2
                            for doi in sorted(baseline):
                                self.state.add(doi, "Existing")
                            self.initialized = True
                            for frame in self.buffer:
                                self.receive(frame)
                            self.buffer.clear()
                            self.queue.clear()  # Startup messages are not proof of new requests.
                            self.candidate_keys.clear()
                            print("BASELINE DOI count:", len(baseline), flush=True)
                            if self.args.doi:
                                self.trial(ctx, url, page, self.args.doi, time.monotonic())
                                return 0 if self.outcome in success else 3
                            if self.args.first_existing:
                                for doi in sorted(baseline):
                                    self.trial(ctx, url, page, doi, time.monotonic())
                                    if self.attempted:
                                        return 0 if self.outcome in success else 3
                                return 3
                        connected = time.monotonic()
                        while not self.stopped and time.monotonic() < deadline:
                            page.wait_for_timeout(EVENT_POLL_MS)
                            if self.queue and not self.attempted:
                                doi, ts = self.queue.pop(0)
                                self.trial(ctx, url, page, doi, ts)
                            if self.attempted:
                                if not (getattr(self.args, "continuous_reserve", False)
                                        and self.outcome in success):
                                    return 0 if self.outcome in success else 3
                            if not active and time.monotonic()-connected > 30:
                                break
                            if active and time.monotonic()-connected > 60:
                                self.recovery.healthy()
                    except Exception as exc:
                        print("Monitor reconnect:", type(exc).__name__, flush=True)
                    finally:
                        page.close()
                    delay = min(self.recovery.next_delay(random.random()), max(0, deadline-time.monotonic()))
                    if not self.stopped and delay:
                        time.sleep(delay)
                return 0
            finally:
                browser.close()


def parse_doi_arg(value):
    doi = doi_value(value)
    if not doi:
        raise argparse.ArgumentTypeError("invalid DOI")
    return doi


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", type=int, default=350*60, help="maximum observation seconds")
    parser.add_argument("--state-dir", type=Path, default=Path("state"))
    parser.add_argument("--history", type=Path, default=Path("requests.md"))
    parser.add_argument("--reservation-list", type=Path, default=Path("reservation-list.json"),
                        help="persistent JSON list used to detect previously reserved DOIs")
    parser.add_argument("--reserve-once", action="store_true", help="enable one real reservation; paper may be uploaded afterward")
    parser.add_argument("--manifest", type=Path, help="local DOI-keyed reviewed PDF manifest")
    parser.add_argument("--doi", type=parse_doi_arg, help="test an exact existing DOI instead of waiting")
    parser.add_argument("--first-existing", action="store_true",
                        help="try the first available existing request once")
    parser.add_argument("--continuous-reserve", action="store_true",
                        help="stay connected and reserve each new candidate event")
    parser.add_argument("--direct-reserve", action="store_true",
                        help="use the observed same-origin /take/<DOI> endpoint before detail navigation")
    parser.add_argument("--reconcile-released", action="store_true", help="clear local slot only after checking account has no active reservation")
    args = parser.parse_args(argv)
    if args.duration < 1:
        parser.error("--duration must be positive")
    if args.doi is not None and not args.reserve_once:
        parser.error("--doi requires --reserve-once")
    if args.first_existing and not args.reserve_once:
        parser.error("--first-existing requires --reserve-once")
    if args.continuous_reserve and not args.reserve_once:
        parser.error("--continuous-reserve requires --reserve-once")
    if args.continuous_reserve and (args.doi is not None or args.first_existing):
        parser.error("--continuous-reserve cannot be combined with --doi or --first-existing")
    if args.direct_reserve and not args.reserve_once:
        parser.error("--direct-reserve requires --reserve-once")
    if args.doi is not None and args.first_existing:
        parser.error("--doi and --first-existing are mutually exclusive")
    args.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = State(args.state_dir / "scinet.sqlite")
    try:
        if args.reconcile_released:
            state.reconcile()
            print("Local slot cleared; no site action sent.")
            return 0
        state.seed(args.history)
        manifest = load_manifest(args.manifest) if args.manifest else {}
        ledger = ReservationLedger(args.reservation_list)
        monitor = Monitor(args, state, manifest, ledger)
        signal.signal(signal.SIGINT, monitor.stop)
        signal.signal(signal.SIGTERM, monitor.stop)
        import scinet_live_monitor as live
        return live.main(observer=monitor.observe)
    finally:
        state.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print("STOP:", type(exc).__name__, flush=True)
        raise SystemExit(4)
