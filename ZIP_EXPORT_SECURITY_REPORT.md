# ZIP Export Security Report

- scripts/export_source_zip.py creates source-only archive.
- Excludes .env, .git, logs, state, journals, locks, instrument CSVs.
- Secret scan runs before export; aborts on detected credentials.