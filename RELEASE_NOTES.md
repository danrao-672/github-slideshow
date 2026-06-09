# Release Notes — sftp_downloader.py

## Version 1.1.0 — 2026-06-09

### Summary
Extended the SFTP downloader to support wildcard glob patterns for `SFTP_FILENAME`,
enabling batch download of all files matching `GLDJ_Export*.csv` (or any pattern)
in a single job run. The downstream parser is invoked once after all files are
successfully downloaded, and is skipped entirely if no files are downloaded.

---

### Changes

#### `B1PDI.env`
| Setting | Before | After |
|---|---|---|
| `SFTP_FILENAME` | `GLDJ_Export_98.csv` | `GLDJ_Export*.csv` |

The value now accepts any glob pattern supported by Python's `fnmatch` module
(e.g. `GLDJ_Export*.csv`, `GLDJ_Export_??.csv`).

---

#### `sftp_downloader.py`

| # | Location | Change |
|---|---|---|
| 1 | Top-level imports | Added `import fnmatch` |
| 2 | `build_remote_path()` helper | **Removed** — path construction inlined into the per-file loop |
| 3 | `run()` — startup log block | Updated log line to print `File pattern` instead of `Remote file` |
| 4 | `run()` — remote file existence check | **Removed** — replaced by directory listing + pattern filter |
| 5 | `run()` — download block | **Replaced** single-file download with a multi-file loop using `sftp.listdir()` + `fnmatch.filter()` |
| 6 | `run()` — per-file error handling | Each file failure is caught individually; remaining files continue processing |
| 7 | `run()` — parser invocation | Parser runs **once** after the full loop, **only** if at least one file was downloaded; skipped with a warning if `downloaded_count == 0` |

---

### Behaviour Details

- **No matches found:** logs a warning and exits with code `1`; parser is not invoked.
- **Partial failures:** files that fail mid-download (stat, get, rename, remote delete) are logged as errors and skipped; the loop continues with remaining files. Parser still runs if at least one file succeeded.
- **Overwrite protection:** if a date-stamped destination file already exists locally it is removed before rename, with a warning logged.
- **Remote cleanup:** remote file is deleted only after the local rename is confirmed, preserving the original safety guarantee.

---

### Migration Steps

1. Open `B1PDI.env` and update:
   ```
   SFTP_FILENAME=GLDJ_Export*.csv
   ```
2. Replace `sftp_downloader.py` with the updated file.
3. No other configuration or dependency changes required.
