# Unified verification

Run offline tests with `python3 -m unittest discover -s tests -v`.

The live monitor is read-only and bounded. It uses the site's normal browser connection, stores observations temporarily and logs aggregates only. The detail probe does not submit the reservation form.

The reservation manager is a **local simulation** with one persistent slot, verified-file manifest checks, 30-minute expiry and an uncertain state that requires reconciliation. A PDF header and hash do not prove the document is complete or the license is valid; a human-reviewed evidence record is required. Never commit private papers, credentials or SQLite data to this public repository.

A production live adapter is not enabled until the site interface, available-state semantics, success response and legitimate fulfillment are confirmed. No reservation is attempted by the CI workflow.
