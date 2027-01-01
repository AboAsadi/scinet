# Sci-Net bot — consolidated version

The latest workflow logic now lives in ordinary Python modules, independent of GitHub Actions:

- `scinet_bot.py`: CLI, WebSocket events, initial baseline, durable DOI deduplication, bounded reconnect with backoff, one-shot orchestration and duplicate cleanup.
- `scinet_browser_reservation.py`: the browser reservation adapter (the previously demonstrated hand-icon click), exact-link verification and account-specific confirmation.
- `scinet_link_resolution.py`: exact DOI-to-visible-detail-link resolution.
- `scinet_recovery.py`: explicit creation-event classification plus recovery policy.
- `scinet_live_monitor.py`: existing authenticated session and diagnostic monitor.
- `scinet_reservation.py`: existing independent local simulation.
- `.github/workflows/six-hour-monitor.yml`: a manual six-hour live runner that listens for explicit new-request events and continuously applies reserve, duplicate-check, release and next-candidate logic.

The historical `requests.md` and `reservation-results.md` are preserved. The new program seeds its history from the former, stores observations and reservation outcomes in local `state/scinet.sqlite`, and writes successful claims to `reservation-list.json`. A DOI already in that list is still reserved first; after the site confirms the claim, the bot uses the visible return/cancel control to release it and records `duplicate_released`. A confirmed release frees the one-account slot so the monitor can continue with the next candidate.

## Ubuntu setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install --with-deps chromium
python -m unittest discover -s tests -v
```

Set `SCINET_USERNAME` and `SCINET_PASSWORD` in the local process environment (do not put them in the repository). For read-only monitoring:

```bash
python -u scinet_bot.py --duration 3600
```

The default duration is 350 minutes. The monitor exits if the session cannot be confirmed; reconnects for transport failures use bounded backoff. Event labels are conservative candidates, not an official protocol contract. A new DOI is not a guarantee of availability.

## One-shot live reservation

A real reservation is explicitly opt-in. The PDF manifest is optional. When it is absent, the bot reserves the request first and records confirmed_needs_upload; you can then upload the article manually. If a manifest is present, its reviewed file and redistribution permission are checked after a successful reservation and never block the reservation itself. Use only a file you are authorized to redistribute.

```json
{
  "10.1234/example": {
    "path": "/private/papers/example.pdf",
    "sha256": "<actual SHA-256>",
    "reviewed": true,
    "permission": "<documented authorization to redistribute this specific file>"
  }
}
```

To select an exact known DOI from the visible list, use --reserve-once --doi DOI. To test one current request without waiting for a new event, use --reserve-once --first-existing. Without either selector, live mode waits for an explicit creation event. A duplicate is reserved first, then released only after the site confirms the reservation; a confirmed release lets the monitor continue with the next candidate. An uncertain release keeps the local slot blocked. After independently confirming the account has no active reservation, `--reconcile-released` clears the local slot; it does not change anything on Sci-Net. Do not run multiple instances against the same account.

`reservation-list.json` is the durable duplicate list. Each entry contains the DOI, status, timestamp and (when known) the detail URL. The GitHub Actions workflow commits only this DOI/status list after a run; it never writes credentials or PDF files.

## Continuous six-hour runner

Start `Sci-Net six-hour request reserver` from the Actions page and leave `duration` at `21000` for 350 minutes. It does not scan the old baseline as if it were new. It waits for an explicit `new_candidate` WebSocket event, attempts the reservation immediately, then compares the DOI with `reservation-list.json`. A confirmed duplicate is released and the next queued candidate is attempted. A non-duplicate remains reserved for manual PDF upload; the runner keeps the connection alive but does not take a second request while the account slot is occupied.

The readiness check verifies a PDF signature, SHA-256 and locally reviewed evidence. It does not independently establish a file's contents, completeness or license.

## CI

GitHub Actions runs offline regression tests on push, without account credentials or live reservation. The manual monitoring workflow can run a short read-only observation. Historic experimental workflows remain for reference. The integrated program has not yet been deployed to the VPS; the latest refactor uses mocked browser objects in regression tests, and live reservation in the refactored adapter still needs an end-to-end verification with a prepared article.
