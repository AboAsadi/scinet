"""Merge the runner's reservation ledger into the current GitHub file safely."""
import base64
import json
import os
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen


def api_request(method, url, token, payload=None):
    body = None if payload is None else json.dumps(payload).encode()
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=headers, method=method)
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def normalize(document):
    if isinstance(document, list):
        document = {"version": 1, "reservations": document}
    if not isinstance(document, dict):
        raise ValueError("reservation-list.json must be an object or array")
    return document


def merge(remote, local):
    entries = {}
    for document in (remote, local):
        for item in document.get("reservations", []):
            if not isinstance(item, dict) or not item.get("doi"):
                continue
            key = (item.get("doi"), item.get("status"), item.get("observed"))
            entries[key] = item
    reservations = sorted(
        entries.values(),
        key=lambda item: (item.get("observed", 0), item.get("doi", ""), item.get("status", "")),
    )
    return {"version": 1, "reservations": reservations}


def main():
    token = os.environ["GH_TOKEN"]
    repo = os.environ["GITHUB_REPOSITORY"]
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    path = "reservation-list.json"
    api = f"https://api.github.com/repos/{repo}/contents/{quote(path, safe='/')}"
    with open(path, encoding="utf-8") as handle:
        local = normalize(json.load(handle))

    for attempt in range(1, 6):
        remote_file = api_request("GET", f"{api}?ref={quote(branch)}", token)
        encoded = "".join(remote_file.get("content", "").split())
        remote = normalize(json.loads(base64.b64decode(encoded).decode("utf-8")))
        merged = merge(remote, local)
        content = json.dumps(merged, indent=2, sort_keys=True) + "\n"
        payload = {
            "message": "Update Sci-Net reservation list [skip ci]",
            "content": base64.b64encode(content.encode()).decode(),
            "sha": remote_file["sha"],
            "branch": branch,
        }
        try:
            result = api_request("PUT", api, token, payload)
            print("RESERVATION LIST COMMIT:", result.get("commit", {}).get("sha", "unknown"))
            return 0
        except HTTPError as exc:
            if exc.code not in (409, 422) or attempt == 5:
                raise
            print("Reservation list changed concurrently; retry", attempt, flush=True)
            time.sleep(attempt)
    raise RuntimeError("reservation list update did not complete")


if __name__ == "__main__":
    raise SystemExit(main())
