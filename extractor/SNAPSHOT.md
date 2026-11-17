# extractor/: a snapshot of pyfac-12's resume_extractor

Don't edit it here, and pyfac-12 isn't changed for the fog: layers in pyfac_fog/ change what the fog needs.
Refresh with `python tools/sync_extractor.py` (copies pyfac-12's last commit, never its working tree).

- Commit: `9a58c7d7`
- Synced: 2026-11-17 00:01 UTC, 206 files
- Not copied: 4 uncommitted change(s) in pyfac-12 at the time (resume_extractor/orchestrator/__main__.py, resume_extractor/orchestrator/api.py, resume_extractor/orchestrator/settings.py, resume_extractor/orchestrator/migrations/0031_nodes_off.sql)
- Left out: eval/ (real CVs), bench/, the data API (data_api/) and the tests that need them (test_bench_metrics.py, test_custom_match.py, test_data_api.py, test_match.py, test_relevant.py), the ESCO zips (data/ontology/esco, 19 MB: only needed to build the index from scratch), keys and .env files.
