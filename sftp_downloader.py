import os
import sys
import subprocess
import logging
import fnmatch
from datetime import datetime
from logging.handlers import RotatingFileHandler

import paramiko
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Load environment variables
# ---------------------------------------------------------------------------
load_dotenv("B1PDI.env")

SFTP_HOST        = os.getenv("SFTP_HOST")
SFTP_PORT        = int(os.getenv("SFTP_PORT", 22))
SFTP_USER        = os.getenv("SFTP_USER")
SFTP_PASSWORD    = os.getenv("SFTP_PASSWORD")
SFTP_REMOTE_DIR  = os.getenv("SFTP_REMOTE_DIR", "/")
SFTP_FILENAME    = os.getenv("SFTP_FILENAME")
LOCAL_TARGET_DIR = os.getenv("LOCAL_TARGET_DIR")
LOG_FILENAME     = os.getenv("SFTP_LOG_FILE", "sftp_downloader.log")


def resolve_log_path() -> str:
    """
    Resolve the final log file path:
      1. If SFTP_LOG_FILE is an absolute path — use it directly, creating
         any missing parent directories first.
      2. If it is a bare filename — place it inside LOCAL_TARGET_DIR.
      3. Fall back to the script's own directory if the target is unreachable.
    """
    is_absolute = os.path.isabs(LOG_FILENAME) or LOG_FILENAME.startswith("\\\\")

    if is_absolute:
        log_dir = os.path.dirname(LOG_FILENAME)
        try:
            os.makedirs(log_dir, exist_ok=True)
            return LOG_FILENAME
        except OSError:
            pass  # network path unreachable — fall back

    if LOCAL_TARGET_DIR:
        try:
            os.makedirs(LOCAL_TARGET_DIR, exist_ok=True)
            return os.path.join(LOCAL_TARGET_DIR, LOG_FILENAME)
        except OSError:
            pass  # target unreachable — fall back to script dir

    script_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(script_dir, os.path.basename(LOG_FILENAME))


LOG_FILE = resolve_log_path()


# ---------------------------------------------------------------------------
# Logging setup — rotating file (5 MB x 5 backups) + console
# ---------------------------------------------------------------------------
def setup_logging() -> logging.Logger:
    logger = logging.getLogger("sftp_downloader")
    logger.setLevel(logging.DEBUG)

    fmt = logging.Formatter(
        "%(asctime)s  [%(levelname)-8s]  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(fmt)

    rotating = RotatingFileHandler(
        LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    rotating.setLevel(logging.DEBUG)
    rotating.setFormatter(fmt)

    logger.addHandler(console)
    logger.addHandler(rotating)
    logger.info("Log file      : %s", LOG_FILE)
    return logger


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def rename_with_date(filename: str) -> str:
    """
    Insert _MMDDYYYY before the file extension.
    e.g. GLDJ_Export_98.csv  ->  GLDJ_Export_98_05182026.csv
    """
    date_stamp = datetime.now().strftime("%m%d%Y")
    name, ext = os.path.splitext(filename)
    return f"{name}_{date_stamp}{ext}"


def validate_env(logger: logging.Logger) -> bool:
    """Ensure all required env vars are present before connecting."""
    required = {
        "SFTP_HOST": SFTP_HOST,
        "SFTP_USER": SFTP_USER,
        "SFTP_PASSWORD": SFTP_PASSWORD,
        "SFTP_FILENAME": SFTP_FILENAME,
        "LOCAL_TARGET_DIR": LOCAL_TARGET_DIR,
    }
    missing = [k for k, v in required.items() if not v]
    if missing:
        logger.error("Missing required environment variables: %s", ", ".join(missing))
        return False
    return True


# ---------------------------------------------------------------------------
# Parser launcher
# ---------------------------------------------------------------------------
def run_parser(logger: logging.Logger) -> bool:
    """
    Launch gldj_parser.py as a subprocess (keeps its own B1PDI.env fully
    independent).  Every line the parser prints is relayed to this logger.
    Returns True if the parser exits with code 0, False otherwise.
    """
    parser_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gldj_parser.py")

    if not os.path.isfile(parser_script):
        logger.error("Parser script not found: %s — skipping parse step", parser_script)
        return False

    logger.info("-" * 70)
    logger.info("STEP 2: Launching parser  ->  %s", parser_script)

    try:
        result = subprocess.run(
            [sys.executable, parser_script],
            capture_output=True,
            text=True,
            cwd=os.path.dirname(os.path.abspath(__file__)),
        )

        # Relay parser stdout to this log
        for line in result.stdout.splitlines():
            if line.strip():
                logger.info("  [PARSER] %s", line)

        # Relay parser stderr as warnings
        for line in result.stderr.splitlines():
            if line.strip():
                logger.warning("  [PARSER-ERR] %s", line)

        if result.returncode == 0:
            logger.info("STEP 2: Parser completed SUCCESSFULLY (exit 0)")
            return True
        else:
            logger.error(
                "STEP 2: Parser exited with code %s — check GLDJparserlog.txt for details",
                result.returncode,
            )
            return False

    except Exception as exc:  # noqa: BLE001
        logger.exception("STEP 2: Failed to launch parser: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Main download routine
# ---------------------------------------------------------------------------
def run(logger: logging.Logger) -> bool:
    logger.info("=" * 70)
    logger.info("SFTP Download job started")
    logger.info("Host        : %s:%s", SFTP_HOST, SFTP_PORT)
    logger.info("Remote dir  : %s", SFTP_REMOTE_DIR)
    logger.info("File pattern: %s", SFTP_FILENAME)
    logger.info("Local dir   : %s", LOCAL_TARGET_DIR)

    if not validate_env(logger):
        return False

    transport = None
    sftp      = None
    success   = False

    try:
        # -- Connect --------------------------------------------------------
        logger.info("Connecting to %s:%s ...", SFTP_HOST, SFTP_PORT)
        transport = paramiko.Transport((SFTP_HOST, SFTP_PORT))
        transport.connect(username=SFTP_USER, password=SFTP_PASSWORD)
        sftp = paramiko.SFTPClient.from_transport(transport)
        logger.info("SFTP connection established")

        # -- Ensure local target directory exists ---------------------------
        if not os.path.isdir(LOCAL_TARGET_DIR):
            logger.error(
                "Local target directory does not exist or is unreachable: %s",
                LOCAL_TARGET_DIR,
            )
            return False

        # -- List remote directory and match files by pattern ---------------
        remote_entries = sftp.listdir(SFTP_REMOTE_DIR)
        matched_files  = fnmatch.filter(remote_entries, SFTP_FILENAME)

        if not matched_files:
            logger.warning(
                "No files matched pattern '%s' in %s — skipping parser",
                SFTP_FILENAME,
                SFTP_REMOTE_DIR,
            )
            return False

        logger.info(
            "STEP 1: Found %d file(s) matching '%s': %s",
            len(matched_files),
            SFTP_FILENAME,
            matched_files,
        )

        # -- Download each matched file ------------------------------------
        downloaded_count = 0

        for filename in matched_files:
            remote_path      = SFTP_REMOTE_DIR.rstrip("/") + "/" + filename
            local_temp_path  = os.path.join(LOCAL_TARGET_DIR, filename)
            renamed_filename = rename_with_date(filename)
            local_final_path = os.path.join(LOCAL_TARGET_DIR, renamed_filename)

            try:
                file_attr = sftp.stat(remote_path)
                logger.info(
                    "Downloading  %s  (%s bytes)", remote_path, file_attr.st_size
                )
                sftp.get(remote_path, local_temp_path)
                local_size = os.path.getsize(local_temp_path)
                logger.info(
                    "Download complete  : %s  (%s bytes)", local_temp_path, local_size
                )

                if os.path.exists(local_final_path):
                    logger.warning(
                        "Destination file already exists and will be overwritten: %s",
                        local_final_path,
                    )
                    os.remove(local_final_path)

                os.rename(local_temp_path, local_final_path)
                logger.info("Renamed to   : %s", local_final_path)

                sftp.remove(remote_path)
                logger.info("Remote file deleted: %s", remote_path)

                downloaded_count += 1

            except Exception as exc:  # noqa: BLE001
                logger.error("Failed to process '%s': %s — skipping", filename, exc)
                continue

        success = downloaded_count > 0
        logger.info(
            "STEP 1: Downloaded %d of %d matched file(s)",
            downloaded_count,
            len(matched_files),
        )

        # -- Launch parser only if at least one file was downloaded (Step 2) -
        if success:
            parser_ok = run_parser(logger)
            if not parser_ok:
                logger.warning(
                    "Download succeeded but parser reported a failure — "
                    "check GLDJparserlog.txt and GLDJaudit.log for details."
                )
            logger.info(
                "Job completed  (downloaded=%d  parser=%s)", downloaded_count, parser_ok
            )
        else:
            logger.error(
                "No files were successfully downloaded — skipping parser"
            )

    except paramiko.AuthenticationException:
        logger.error("Authentication failed — check SFTP_USER / SFTP_PASSWORD in .env")
    except paramiko.SSHException as exc:
        logger.error("SSH/SFTP error: %s", exc)
    except OSError as exc:
        logger.error("File system error: %s", exc)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Unexpected error: %s", exc)

    finally:
        if sftp:
            sftp.close()
            logger.debug("SFTP client closed")
        if transport:
            transport.close()
            logger.debug("Transport closed")
        logger.info("=" * 70)

    return success


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    log = setup_logging()
    ok  = run(log)
    sys.exit(0 if ok else 1)
