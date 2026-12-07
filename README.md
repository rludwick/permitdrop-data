# permitdrop-data

Code only: pull scripts, schemas and workflows for open city data.

- Workflows run on a schedule or by hand from the default branch, and write their output to private storage. No data from any source is committed, attached or printed here.
- Logs print counts only (`lake/safe_run.py` drops every other line).
- No third-party actions; Python packages are installed from `requirements-lock.txt` with hashes.
- Pulls are polite to city servers: paged, throttled, incremental, normal schedules.
- Each source's terms and required credit will be listed here as its puller is added.

Layout: `lake/` builds, checks, publishes and restores the private store; `tests/` uses made-up fixture rows only.
