"""Browser UI adapter extracted from the confirmed one-shot reservation workflow."""
import re
import time
from urllib.parse import urljoin

LOCATOR = "a,button,input[type=submit],input[type=button],[role=button]"
CLICK_SETTLE_MS = 120
VERIFY_RETRY_DELAYS_MS = (0, 120, 250, 500)
OWN_STATE_PHRASES = (
    "you have taken this request", "you took this request", "you have reserved",
    "reserved by you", "you are solving", "you are currently solving",
    "you have this request", "request is reserved by you", "taken by you",
    "you have 30 minutes", "you have taken the request",
)

def controls(page):
    return page.evaluate("""() => {
      const text = x => (x||'').replace(/\\s+/g,' ').trim().toLowerCase();
      const all = [...document.querySelectorAll('a,button,input[type=submit],input[type=button],[role=button]')];
      const help = [...document.querySelectorAll('body *')].filter(e=>text(e.textContent).includes('take request for solving') && ![...e.children].some(c=>text(c.textContent).includes('take request for solving')));
      return all.map((e,i)=>{
        const form=e.closest('form');
        const imgs=[...e.querySelectorAll('img')].map(x=>[x.getAttribute('src'),x.alt,x.title].join(' ')).join(' ');
        const label=[e.textContent,e.getAttribute('title'),e.getAttribute('aria-label'),e.getAttribute('name'),e.getAttribute('value'),e.getAttribute('id'),e.className,imgs].join(' ').toLowerCase();
        const action=e.getAttribute('href')||(form&&form.getAttribute('action'))||'';
        let near=false;
        for(const h of help) {
          let a=e;
          for(let d=0;d<3&&a;d++,a=a.parentElement) {
            if(a.contains(h) || (a.nextElementSibling && a.nextElementSibling.contains(h)) || (a.previousElementSibling && a.previousElementSibling.contains(h))) {near=true;break;}
          }
        }
        const release=/\\b(unreserve|release request|cancel|give up|drop request|stop solving|untake|return request|return)\\b/i.test(label+' '+action);
        const take=/\\b(take|reserve|claim|grab|hand|fist)\\b/i.test(label+' '+action)||/take[_-]?request|reserve[_-]?request|claim[_-]?request/i.test(label+' '+action);
        const exclude=/\\b(upload|logout|delete|download|search)\\b/i.test(action+' '+label);
        const visible=!!e.getClientRects().length&&!e.disabled&&e.getAttribute('aria-disabled')!=='true';
        return {i,tag:e.tagName.toLowerCase(),near,take,release,exclude,visible,image:!!imgs,form:!!form,method:form?(form.getAttribute('method')||'get').toUpperCase():'LINK',action,handler:e.hasAttribute('onclick'),href:e.getAttribute('href')||''};
      });
    }""")
def own_state(page):
    return own_state_text(page.locator("body").inner_text(timeout=8000))

def own_state_text(value):
    text = " ".join(str(value or "").lower().split())
    return (any(x in text for x in OWN_STATE_PHRASES)
            or bool(re.search(r"\byou(?:\s|['’])[^.!?]{0,85}\bsolving this request until\b", text)))

def has_take_markup(value):
    """Detect the server-rendered take link without constructing an action."""
    return bool(re.search(
        r"<a\b[^>]*\bhref\s*=\s*['\"][^'\"]*/take(?:/|['\"])",
        str(value or ""), re.I
    ))
def release_controls(rows):
    return [r for r in rows if r["release"] and r["visible"] and not r["exclude"]]

def select_release(rows, url, same_origin):
    """Return one explicit release control; never guess a cancellation URL."""
    valid = [r for r in rows if r["release"] and r["visible"] and not r["exclude"]
             and r["tag"] in ("a", "button", "input") and (r["href"] or r["action"])]
    if len(valid) != 1:
        return None
    row = valid[0]
    dest = urljoin(url, row["href"] or row["action"])
    if not same_origin(dest) or row["handler"]:
        return None
    return row, dest
def state_snapshot(page):
    text=" ".join(page.locator("body").inner_text(timeout=5000).lower().split())
    # The earlier audit observed "you ... solving this request until".
    patterns=(
        r"\byou(?:\s|['’])[^.!?]{0,85}\bsolving this request until\b",
        r"\b(?:you have taken (?:this|the) request|you have reserved|reserved by you|taken by you|you are currently solving)\b",
    )
    matches=[m.group(0) for pattern in patterns for m in re.finditer(pattern,text)]
    words=set("you your ve re are have been assigned responsible tasked in charge of for now currently solving this request until time must need supposed to can reserved taken took the a an if want give up release cancel return it will be engaged busy allowed selected".split())
    safe=[" ".join(t if t in words else "…" for t in re.findall(r"[a-z]+",m)) for m in matches]
    return bool(matches),safe[:4]

def select_take(rows, url, same_origin):
    """Return one positively identified control, or None; never infer an action URL."""
    valid = [r for r in rows if r["near"] and r["visible"] and r["take"]
             and not r["release"] and not r["exclude"] and r["tag"] == "a"
             and r["image"] and r["href"]]
    if len(valid) != 1:
        return None
    row = valid[0]
    dest = urljoin(url, row["href"])
    if not same_origin(dest) or dest == url or row["handler"]:
        return None
    return row, dest


def reserve_request(page, target, same_origin, permit, before_attempt):
    """Perform at most one browser click, then independently verify the same detail.

    Caller must verify eligibility and hold the persistent one-reservation slot.
    permit sets/clears the network allowlist. before_attempt must durably record
    the pending operation before the click. No retries on uncertain outcomes.
    """
    if page.url != target or not same_origin(target):
        return "detail_unavailable"
    if own_state(page) or state_snapshot(page)[0] or release_controls(controls(page)):
        return "already_owned"
    selected = select_take(controls(page), page.url, same_origin)
    if selected is None:
        return "not_available"
    row, dest = selected
    if not before_attempt():
        return "busy"
    started = time.monotonic()
    verification_started = None
    action_status = []
    def on_response(response):
        if response.url == dest:
            action_status.append((response.request.method, response.status))
    page.on("response", on_response)
    def dialog_handler(dialog):
        if dialog.type == "confirm" and re.search(r"\b(take|reserve|reservation)\b", dialog.message.lower()):
            dialog.accept()
        else:
            dialog.dismiss()
    page.on("dialog", dialog_handler)
    try:
        try:
            permit(dest)
            page.locator(LOCATOR).nth(row["i"]).click(timeout=5000, no_wait_after=True)
            page.wait_for_timeout(CLICK_SETTLE_MS)
        except Exception:
            pass  # The server may have accepted the action even if the click timed out.
        finally:
            permit(None)
        print("Reservation click elapsed ms:", round((time.monotonic()-started)*1000), flush=True)
        print("Action responses:", action_status, flush=True)
        verify = page.context.new_page()
        try:
            response = verify.goto(target, wait_until="domcontentloaded", timeout=12000)
            for delay in VERIFY_RETRY_DELAYS_MS:
                if delay:
                    verify.wait_for_timeout(delay)
                    response = verify.reload(wait_until="domcontentloaded", timeout=12000)
                if (response and response.status == 200 and verify.url == target
                    and not verify.locator("input[type=password]").count()
                    and (state_snapshot(verify)[0] or own_state(verify))):
                    return "confirmed"
            return "uncertain"
        finally:
            verify.close()
    except Exception:
        return "uncertain"
    finally:
        permit(None)


def reserve_direct(page, action_url, verify_url, same_origin, permit, before_attempt,
                   referer=None, metadata=None):
    """Send the observed /take/<DOI> GET before opening the detail page.

    The endpoint pattern is grounded in live, read-only control inspection. The
    server remains authoritative: the response is followed by an independent
    account-state verification, and no retry is sent after an uncertain result.
    """
    if (not same_origin(action_url)
            or (verify_url and not same_origin(verify_url))
            or (referer and not same_origin(referer))):
        return "detail_unavailable"
    if not before_attempt():
        return "busy"
    started = time.monotonic()
    verification_started = None
    action_status = []
    redirect_target = None
    try:
        try:
            permit(action_url)
            # The audit found a same-origin GET anchor at /take/<DOI>. Use the
            # browser context request API so a redirect cannot cause an extra
            # page request or be blocked by the navigation allowlist. The
            # context shares the authenticated browser cookies.
            options = {"timeout": 12000, "max_redirects": 0}
            if referer:
                options["headers"] = {"Referer": referer}
            response = page.context.request.get(action_url, **options)
            headers = getattr(response, "headers", {}) or {}
            location = headers.get("location") if isinstance(headers, dict) else None
            if location:
                redirect_target = urljoin(action_url, location)
            action_status.append(("GET", response.status, location or ""))
        except Exception:
            pass  # The server may have accepted the GET before the client timed out.
        finally:
            permit(None)
        print("Direct action elapsed ms:", round((time.monotonic()-started)*1000), flush=True)
        print("Direct action responses:", action_status, flush=True)
        verify_target = verify_url or redirect_target
        if not verify_target or not same_origin(verify_target):
            return "uncertain"
        if metadata is not None:
            metadata["verify_url"] = verify_target
        verification_started = time.monotonic()

        # Fast path: fetch the post-action HTML through the authenticated
        # context and inspect its server-rendered state. This avoids opening a
        # browser page for the common confirmed/non-available outcomes.
        try:
            verify_response = page.context.request.get(
                verify_target, timeout=12000, max_redirects=5,
                headers={"Referer": referer or action_url},
            )
            if verify_response.status == 200 and verify_response.url == verify_target:
                body = verify_response.text()
                if re.search(r"<input\b[^>]*\btype\s*=\s*['\"]?password\b", body, re.I):
                    return "detail_unavailable"
                if own_state_text(body):
                    return "confirmed"
                if not has_take_markup(body):
                    return "not_available"
        except Exception:
            pass  # Fall back to the visible-page verifier below.

        # Keep the original page on the verified detail so a duplicate claim
        # can be released immediately without a second navigation or another
        # reservation attempt.
        response = page.goto(verify_target, wait_until="domcontentloaded", timeout=12000)
        for delay in VERIFY_RETRY_DELAYS_MS:
            if delay:
                page.wait_for_timeout(delay)
                response = page.reload(wait_until="domcontentloaded", timeout=12000)
            if not response or response.status != 200 or page.url != verify_target:
                continue
            if page.locator("input[type=password]").count():
                return "detail_unavailable"
            if state_snapshot(page)[0] or own_state(page):
                return "confirmed"
            if not select_take(controls(page), page.url, same_origin):
                return "not_available"
        return "uncertain"
    except Exception:
        return "uncertain"
    finally:
        if verification_started is not None:
            print("Direct verification elapsed ms:",
                  round((time.monotonic()-verification_started)*1000), flush=True)
        print("Direct reservation elapsed ms:",
              round((time.monotonic()-started)*1000), flush=True)
        permit(None)


def release_request(page, verify_url, same_origin, permit):
    """Release the current reservation once and verify that it is gone.

    The page is expected to show the account's active reservation. A release is
    only attempted when exactly one visible control is positively labelled as a
    return/cancel action. There are no retries after an uncertain click.
    """
    if not same_origin(page.url) or not same_origin(verify_url):
        return "detail_unavailable"
    selected = select_release(controls(page), page.url, same_origin)
    if selected is None:
        return "not_available"
    row, dest = selected
    started = time.monotonic()
    action_status = []
    def on_response(response):
        if response.url == dest:
            action_status.append((response.request.method, response.status))
    page.on("response", on_response)
    def dialog_handler(dialog):
        if dialog.type == "confirm" and re.search(r"\\b(return|release|cancel|give up)\\b", dialog.message.lower()):
            dialog.accept()
        else:
            dialog.dismiss()
    page.on("dialog", dialog_handler)
    try:
        try:
            permit(dest)
            page.locator(LOCATOR).nth(row["i"]).click(timeout=5000, no_wait_after=True)
            page.wait_for_timeout(CLICK_SETTLE_MS)
        except Exception:
            pass
        finally:
            permit(None)
        print("Release click elapsed ms:", round((time.monotonic()-started)*1000), flush=True)
        print("Release responses:", action_status, flush=True)
        verify = page.context.new_page()
        try:
            response = verify.goto(verify_url, wait_until="domcontentloaded", timeout=12000)
            for delay in VERIFY_RETRY_DELAYS_MS:
                if delay:
                    verify.wait_for_timeout(delay)
                    response = verify.reload(wait_until="domcontentloaded", timeout=12000)
                if (response and response.status == 200 and verify.url == verify_url
                    and not verify.locator("input[type=password]").count()
                    and not (state_snapshot(verify)[0] or own_state(verify))
                    and not release_controls(controls(verify))):
                    return "released"
            return "uncertain"
        finally:
            verify.close()
    except Exception:
        return "uncertain"
    finally:
        permit(None)
