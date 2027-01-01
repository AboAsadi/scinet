import os
import sys
import re
import json
import time
import tempfile
from pathlib import Path
from scinet_events import ObservationStore, ingest
from scinet_recovery import classify
from collections import Counter
from playwright.sync_api import sync_playwright
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlencode
from urllib.request import Request, build_opener, HTTPCookieProcessor, HTTPRedirectHandler
from http.cookiejar import CookieJar
BASE = "https://sci-net.xyz/"
def same_origin(url):
    u = urlsplit(url)
    return u.scheme == "https" and u.netloc == "sci-net.xyz"
class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not same_origin(newurl):
            raise ValueError("Cross-origin redirect blocked")
        return super().redirect_request(req, fp, code, msg, headers, newurl)
class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []
        self.current = None
        self.logout = False
        self.challenge = False
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if any(x in str(a.get("class","")).lower() + " " + str(a.get("src","")).lower() for x in ("captcha","turnstile")):
            self.challenge = True
        if tag == "form":
            self.current = (a, [])
            self.forms.append(self.current)
        if tag == "input" and self.current is not None:
            self.current[1].append(a)
        if tag == "a" and str(a.get("href","")).split("?")[0].rstrip("/").endswith(("/logout","/signout")):
            self.logout = True
    def handle_endtag(self, tag):
        if tag == "form":
            self.current = None
def read_page(opener, url, data=None):
    if not same_origin(url):
        raise ValueError("Cross-origin request blocked")
    headers = {"User-Agent":"SciNet-OpenAccess-Bot/0.1"}
    if data is not None:
        headers.update({"Origin":BASE.rstrip("/"),"Referer":BASE})
    with opener.open(Request(url,data=data,headers=headers),timeout=20) as resp:
        p = Page()
        p.feed(resp.read(1000000).decode("utf-8",errors="replace"))
        return resp.status, resp.url, p
def login_forms(p):
    return [(a, inputs) for a, inputs in p.forms if any(i.get("type","").lower()=="password" for i in inputs)]
def observe(jar, final_url):
    counts = Counter()
    shapes = Counter()
    protocols = Counter()
    t0 = time.monotonic()
    temp = tempfile.TemporaryDirectory()
    store = ObservationStore(Path(temp.name)/"live.sqlite")
    known_keys = {"event","type","action","data","payload","request","requests","doi","id","status","reservation","reserved","timestamp","count","message","result","ping","pong","method","params","jsonrpc"}
    def shape(v, depth=0):
        if depth >= 3:
            return type(v).__name__
        if isinstance(v,dict):
            keys = sorted(k for k in v if k in known_keys)
            parts = [k+":"+shape(v[k],depth+1) for k in keys]
            if len(keys)!=len(v):
                parts.append("other_fields")
            return "{"+",".join(parts)+"}"
        if isinstance(v,list):
            return "["+(shape(v[0],depth+1) if v else "")+"]"
        return type(v).__name__
    def inspect(payload, direction):
        counts[direction] += 1
        if direction == "received":
            result = ingest(payload,store)
            counts["ingest_"+result] += 1
            if result != "ignored":
                counts["classification_"+classify(payload)] += 1
        if isinstance(payload,bytes):
            counts[direction+"_binary"] += 1
            return
        if len(payload)>1000000:
            counts[direction+"_oversize"] += 1
            return
        if payload.strip().lower() in ("ping","pong","2","3"):
            counts[direction+"_heartbeat_candidate"] += 1
        if re.search(r"\b(?:request|requests|reservation|reserved)\b",payload,re.I):
            counts[direction+"_request_marker"] += 1
        if re.search(r"10\.\d{4,9}/[^\s\"<>]+",payload,re.I):
            counts[direction+"_doi_marker"] += 1
        try:
            value=json.loads(payload)
            shapes[(direction,shape(value))]+=1
            counts[direction+"_json"]+=1
        except (ValueError,TypeError,RecursionError):
            m=re.match(r"^(?:42|43)(\[.*)$",payload,re.S)
            if m:
                try:
                    value=json.loads(m.group(1))
                    shapes[(direction,"socketio_candidate:"+shape(value))]+=1
                    counts[direction+"_socketio_candidate"]+=1
                except (ValueError,TypeError,RecursionError):
                    counts[direction+"_other"]+=1
            else:
                counts[direction+"_other"]+=1
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        context=browser.new_context(service_workers="block")
        entries=[]
        for c in jar:
            if c.domain.lstrip(".")!="sci-net.xyz":
                continue
            entry={"name":c.name,"value":c.value,"domain":c.domain,"path":c.path,"secure":c.secure}
            if c.expires is not None:
                entry["expires"]=c.expires
            entries.append(entry)
        context.add_cookies(entries)
        def http_guard(route):
            req=route.request
            if not same_origin(req.url) or req.method not in ("GET","HEAD"):
                counts["blocked_http"]+=1
                route.abort()
            else:
                route.continue_()
        context.route("**/*",http_guard)
        page=context.new_page()
        def ws_guard(route):
            u=urlsplit(route.url)
            if u.scheme!="wss" or u.netloc!="sci-net.xyz":
                counts["blocked_ws"]+=1
                route.close()
                return
            route.connect_to_server()
        page.route_web_socket("**/*",ws_guard)
        def attach(ws):
            u=urlsplit(ws.url)
            if u.scheme!="wss" or u.netloc!="sci-net.xyz":
                return
            counts["connections"]+=1
            protocols["socketio_path_candidate" if "socket.io" in u.path.lower() else "other_path"]+=1
            ws.on("framereceived",lambda payload:inspect(payload,"received"))
            ws.on("framesent",lambda payload:inspect(payload,"sent"))
            ws.on("close",lambda _:counts.update(["closed"]))
        page.on("websocket",attach)
        def on_response(resp):
            typ=resp.request.resource_type
            if typ in ("xhr","fetch","eventsource"):
                counts[typ]+=1
        page.on("response",on_response)
        resp=page.goto(final_url,wait_until="domcontentloaded",timeout=25000)
        print("Browser page HTTP:",resp.status if resp else "unknown",flush=True)
        if page.locator("input[type=password]").count():
            raise ValueError("Browser authentication unavailable")
        # Stop early only after an inbound article-like event and enough
        # observation to compare against the initial connection.
        for _ in range(8):
            page.wait_for_timeout(5000)
            if counts["received_doi_marker"] and counts["received_request_marker"] and time.monotonic()-t0>=20:
                break
        print("DIAG seconds:",round(time.monotonic()-t0,1))
        for k in ("connections","closed","sent","received","sent_json","received_json","sent_binary","received_binary","sent_heartbeat_candidate","received_heartbeat_candidate","sent_socketio_candidate","received_socketio_candidate","sent_request_marker","received_request_marker","received_doi_marker","xhr","fetch","eventsource","blocked_http","blocked_ws"):
            print("DIAG",k+":",counts[k])
        for k,n in protocols.items():
            print("PROTOCOL MARKER:",k,n)
        for (direction,pattern),n in shapes.most_common(12):
            print("SCHEMA:",direction,pattern,"COUNT:",n)
        print("No raw payloads, URLs with parameters, or private content logged.")
        print("LIVE ingestion:",{k:v for k,v in counts.items() if k.startswith(("ingest_","classification_"))})
        print("LIVE stored unique:",store.count())
        browser.close()
    store.close()
    temp.cleanup()
def main(observer=None):
    user = os.environ.get("SCINET_USERNAME","")
    password = os.environ.get("SCINET_PASSWORD","")
    print("Username configured:", bool(user))
    print("Password configured:", bool(password))
    if not user or not password:
        return 1
    jar = CookieJar()
    opener = build_opener(SafeRedirect(), HTTPCookieProcessor(jar))
    status, url, page = read_page(opener, BASE)
    print("Public page HTTP:", status)
    forms = login_forms(page)
    print("Password forms:",len(forms))
    if page.challenge or len(forms)!=1:
        print("STOP: challenge or ambiguous login form; no credentials submitted")
        return 2
    attrs, inputs = forms[0]
    target = urljoin(url, attrs.get("action") or url)
    if attrs.get("method","get").lower()!="post" or not same_origin(target):
        print("STOP: unsupported login form")
        return 2
    users = [i for i in inputs if i.get("name") and i.get("type","text").lower() in ("text","email") and not i.get("disabled") and "disabled" not in i]
    passwords = [i for i in inputs if i.get("name") and i.get("type","").lower()=="password"]
    if len(users)!=1 or len(passwords)!=1:
        print("STOP: ambiguous login fields")
        return 2
    data = {i["name"]:i.get("value","") for i in inputs if i.get("name") and i.get("type","").lower()=="hidden" and "disabled" not in i}
    data[users[0]["name"]] = user
    data[passwords[0]["name"]] = password
    print("Submitting one same-origin login attempt")
    status, final_url, page = read_page(opener,target,urlencode(data).encode())
    print("Login response HTTP:",status)
    print("Password form remains:",bool(login_forms(page)))
    print("Logout link detected:",page.logout)
    if page.challenge:
        print("AUTH: challenge detected; stopped")
        return 3
    if page.logout and not login_forms(page):
        print("AUTH: confirmed by logout link")
        if observer is not None:
            return observer(jar, final_url)
        observe(jar,final_url)
        print("No article buttons clicked or article HTTP writes permitted.")
        return 0
    print("AUTH: not confirmed; no further attempts")
    return 3
if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        print('AUTH: stopped due to',type(exc).__name__)
        sys.exit(4)
