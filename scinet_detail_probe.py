import os
import sys
import re
from collections import Counter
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
        self.links = []
        self.anchor = None
        self.control_count = 0
        self.take_marker = False
        self.svg_count = 0
        self.text_parts = []
        self.nodes = []
        self.help_positions = []
        self.script_refs = []
        self.inline_scripts = []
        self.in_script = False
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.nodes.append((tag,a))
        if tag == "script":
            self.in_script = True
            if a.get("src"):
                self.script_refs.append(a["src"])
        if any("take request for solving" in str(v).lower() for v in a.values()):
            self.help_positions.append(len(self.nodes)-1)
        if tag == "a" and a.get("href"):
            self.anchor = [a["href"], []]
            self.links.append(self.anchor)
        if tag in ("button","a","input") or a.get("role") == "button":
            self.control_count += 1
        if tag == "svg":
            self.svg_count += 1
        if any("take request for solving" in str(v).lower() for v in a.values()):
            self.take_marker = True
        if any(x in str(a.get("class","")).lower() + " " + str(a.get("src","")).lower() for x in ("captcha","turnstile")):
            self.challenge = True
        if tag == "form":
            self.current = (a, [])
            self.forms.append(self.current)
        if tag == "input" and self.current is not None:
            self.current[1].append(a)
        if tag == "a" and str(a.get("href","")).split("?")[0].rstrip("/").endswith(("/logout","/signout")):
            self.logout = True
    def handle_data(self, data):
        self.text_parts.append(data)
        if self.in_script:
            self.inline_scripts.append(data)
        elif "take request for solving" in " ".join(data.lower().split()):
            self.help_positions.append(len(self.nodes)-1)
        if self.anchor is not None:
            self.anchor[1].append(data)
    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False
        if tag == "a":
            self.anchor = None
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
def report_control(detail, opener, url):
    marker_count = len(detail.help_positions)
    print("CONTROL help anchors:",marker_count)
    nearby = set()
    for pos in detail.help_positions[:4]:
        nearby.update(range(max(0,pos-8),min(len(detail.nodes),pos+5)))
    possible = []
    for index in sorted(nearby):
        tag,a = detail.nodes[index]
        if tag in ("button","a","input","img","form") or a.get("role")=="button" or "onclick" in a or any(k.startswith("data-") for k in a):
            possible.append((tag,a))
    print("CONTROL nearby candidates:",len(possible))
    for tag,a in possible:
        if tag == "form":
            target=urljoin(url,a.get("action") or url)
            method=(a.get("method") or "get").upper()
            print("CONTROL form method:",method if method in ("GET","POST") else "other")
            print("CONTROL form same origin:",same_origin(target))
            print("CONTROL form explicit action:",bool(a.get("action")))
            print("CONTROL form query present:",bool(urlsplit(target).query))
    allowed = {"id","class","role","type","name","title","aria-label","disabled","href","src","onclick","onmousedown","data-action","data-toggle","method","action","tabindex"}
    for tag,a in possible[:15]:
        names = sorted(set(a) & allowed)
        known = []
        for field in ("id","class","title","aria-label","name","src","onclick","data-action"):
            value = a.get(field) or ""
            for token in ("take","hand","reserve","reservation","solve","request","button","icon","upload"):
                if token in value.lower():
                    known.append(field+":"+token)
        print("CONTROL element:",tag,"attributes:",",".join(names),"markers:",",".join(sorted(set(known))),"disabled:","disabled" in a or a.get("aria-disabled")=="true")
    print("CONTROL inline script blocks:",len(detail.inline_scripts))
    print("CONTROL external script references:",len(detail.script_refs))
    sources = ["\n".join(detail.inline_scripts)]
    for ref in list(dict.fromkeys(detail.script_refs))[:5]:
        target = urljoin(url,ref)
        if not same_origin(target) or not urlsplit(target).path.lower().endswith(".js"):
            continue
        try:
            with opener.open(Request(target,headers={"User-Agent":"SciNet-OpenAccess-Bot/0.1"}),timeout=10) as resp:
                sources.append(resp.read(1000000).decode("utf-8",errors="replace"))
        except Exception:
            print("CONTROL script unavailable")
    for token in ("take","reserve","claim","solve","WebSocket","XMLHttpRequest","fetch","onclick"):
        print("CONTROL code marker:",token,sum(len(re.findall(r"\b"+token+r"\b",v,re.I)) for v in sources))
    print("CONTROL no actions invoked; attribute values and private identifiers omitted.")
def inspect_details(opener, url, page):
    doi_pattern = re.compile(r"10\.\d{4,9}/[^\s\"<>]+", re.I)
    from urllib.parse import unquote
    candidates = []
    for href, parts in page.links:
        target = urljoin(url, href)
        u = urlsplit(target)
        if not same_origin(target) or u.fragment:
            continue
        path = unquote(u.path)
        text = " ".join(parts)
        if re.search(r"(?:^|/)(?:logout|reserve|take|claim|upload|delete|release|solve|unreserve)(?:/|$)",path,re.I):
            continue
        if u.query:
            continue
        if target != url and (doi_pattern.search(path) or (doi_pattern.search(text) and re.search(r"/(?:paper|article|request|doi)(?:/|$)",path,re.I))):
            if target not in candidates:
                candidates.append(target)
    print("Article detail link candidates:",len(candidates))
    for target in candidates[:2]:
        try:
            status, final, detail = read_page(opener,target)
            if login_forms(detail) or detail.challenge:
                print("DETAIL: session or challenge issue")
                continue
            full_text = " ".join(" ".join(detail.text_parts).lower().split())
            marker = detail.take_marker or "take request for solving" in full_text
            print("DETAIL HTTP:",status)
            print("DETAIL take-request help detected:",marker)
            print("DETAIL 30 minute wording:",bool(re.search(r"\b30\s*(?:min|minutes)",full_text)))
            print("DETAIL single-request wording:","only one request" in full_text)
            print("DETAIL interactive element count:",detail.control_count)
            print("DETAIL SVG count:",detail.svg_count)
            if marker:
                report_control(detail,opener,final)
                break
        except Exception as exc:
            print("DETAIL unavailable:",type(exc).__name__)
    print("No take request controls clicked; no article identifiers logged.")
def main():
    user = os.environ.get("SCINET_USERNAME","")
    password = os.environ.get("SCINET_PASSWORD","")
    print("Username configured:", bool(user))
    print("Password configured:", bool(password))
    if not user or not password:
        return 1
    opener = build_opener(SafeRedirect(), HTTPCookieProcessor(CookieJar()))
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
        inspect_details(opener,final_url,page)
        return 0
    print("AUTH: not confirmed; no further attempts")
    return 3
if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        print('AUTH: stopped due to',type(exc).__name__)
        sys.exit(4)
