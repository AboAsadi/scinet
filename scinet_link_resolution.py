"""Conservative DOI-to-visible-detail-link resolver; does not reserve requests."""
import re
from urllib.parse import urlsplit, unquote, urljoin
from collections import defaultdict

BASE = "https://sci-net.xyz/"
DOI = re.compile(r"10\.\d{4,9}/[a-z0-9._;()/+:-]+", re.I)
DETAIL = re.compile(r"(?:^|/)(?:paper|article|request|doi)(?:/|$)", re.I)
ACTION = re.compile(r"(?:^|/)(?:take|reserve|claim|release|solve|upload|delete|logout|cancel|signout)(?:/|$)", re.I)

def doi_value(value):
    if not isinstance(value, str):
        return None
    value = re.sub(r"^\s*(?:doi:\s*|https://doi\.org/)", "", value, flags=re.I)
    value = value.strip().casefold()
    return value if DOI.fullmatch(value) else None

def link_evidence(href, text, base=BASE):
    """Return (URL, DOI, evidence) only for an observed same-origin read link."""
    if not isinstance(href, str) or not href or href.startswith("#"):
        return None
    try:
        url = urljoin(base, href)
        u = urlsplit(url)
        path = unquote(u.path)
    except (ValueError, UnicodeError):
        return None
    if u.scheme != "https" or u.netloc != "sci-net.xyz" or u.query or u.fragment:
        return None
    if url == base or ACTION.search(path):
        return None
    # Only accept a DOI at a path segment boundary, never a substring of a DOI.
    match = re.search(r"(?:^|/)(10\.\d{4,9}/[a-z0-9._;()/+:-]+)$", path, re.I)
    path_doi = doi_value(match.group(1)) if match else None
    text_doi = doi_value(text)
    if path_doi and text_doi and path_doi != text_doi:
        return None
    if path_doi:
        return url, path_doi, "path"
    if text_doi and DETAIL.search(path):
        return url, text_doi, "anchor"
    return None

def build_index(anchors, base=BASE):
    links = defaultdict(set)
    sources = defaultdict(set)
    for href, text in anchors:
        evidence = link_evidence(href, text, base)
        if evidence:
            url, doi, source = evidence
            links[doi].add(url)
            sources[doi].add(source)
    return dict(links), dict(sources)

def resolve(index, doi):
    options = index.get(doi_value(doi), set())
    if len(options) == 1:
        return next(iter(options)), "unique"
    return None, "ambiguous" if options else "missing"
