"""Gmail client — IMAP fetch + SMTP send.

Uses Gmail App Password (NOT OAuth). Credentials loaded from .env.
Read-only on inbox (we never delete or move). Sends via SMTP.

The .env file location is configurable; default search order:
  1. $DAILY_HEALTH_ENV (env var)
  2. ~/Downloads/daily-health-check.env
  3. ~/.claude/state/google-ads-daily-health-check/.env

Required keys:
  GMAIL_USER          — full email address (sender + IMAP login)
  GMAIL_APP_PASSWORD  — 16-char Gmail App Password
  RECIPIENT           — recipient address (usually same as GMAIL_USER)
"""
import email
import imaplib
import os
import re
import smtplib
import ssl
from datetime import date, timedelta
from email.message import EmailMessage
from pathlib import Path


IMAP_SERVER = "imap.gmail.com"
IMAP_PORT = 993
SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 465  # SSL


# ── Config loading ───────────────────────────────────────────────────────────

def _candidate_env_paths() -> list[Path]:
    paths = []
    if os.environ.get("DAILY_HEALTH_ENV"):
        paths.append(Path(os.environ["DAILY_HEALTH_ENV"]))
    paths.append(Path.home() / "Downloads" / "daily-health-check.env")
    paths.append(Path.home() / ".claude" / "state" / "google-ads-daily-health-check" / ".env")
    return paths


def find_env_file() -> Path:
    """Return the first existing .env path. Raises FileNotFoundError if none found."""
    for p in _candidate_env_paths():
        if p.exists():
            return p
    raise FileNotFoundError(
        "No .env file found. Searched:\n  " +
        "\n  ".join(str(p) for p in _candidate_env_paths()) +
        "\n\nRun setup.py to create one."
    )


def load_env(env_path: Path | None = None) -> dict:
    """Parse a simple KEY=VALUE .env file. Returns dict of credentials."""
    path = env_path or find_env_file()
    creds = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        creds[key.strip()] = val.strip().strip('"').strip("'")

    required = {"GMAIL_USER", "GMAIL_APP_PASSWORD", "RECIPIENT"}
    missing = required - creds.keys()
    if missing:
        raise ValueError(f"Missing required keys in {path}: {', '.join(sorted(missing))}")
    return creds


# ── IMAP fetch ───────────────────────────────────────────────────────────────

def imap_connect(creds: dict) -> imaplib.IMAP4_SSL:
    conn = imaplib.IMAP4_SSL(IMAP_SERVER, IMAP_PORT)
    conn.login(creds["GMAIL_USER"], creds["GMAIL_APP_PASSWORD"])
    return conn


def search_for_report(conn: imaplib.IMAP4_SSL, subject_pattern: str,
                      after_date: date, before_date: date | None = None) -> list[bytes]:
    """
    Find emails matching subject containing `subject_pattern`, between dates.
    Returns list of message IDs (most recent first).

    Gmail IMAP date format: DD-Mon-YYYY (e.g. "07-May-2026")
    """
    conn.select("INBOX")

    after_str = after_date.strftime("%d-%b-%Y")
    criteria = [f'SUBJECT "{subject_pattern}"', f'SINCE {after_str}']
    if before_date:
        before_str = before_date.strftime("%d-%b-%Y")
        criteria.append(f'BEFORE {before_str}')

    query = ' '.join(criteria)
    status, msg_ids = conn.search(None, query)
    if status != "OK":
        return []
    ids = msg_ids[0].split() if msg_ids[0] else []
    # Most recent first
    return list(reversed(ids))


def fetch_message(conn: imaplib.IMAP4_SSL, msg_id: bytes) -> email.message.Message:
    """Download a full message (headers + body + attachments)."""
    status, data = conn.fetch(msg_id, "(RFC822)")
    if status != "OK" or not data or not data[0]:
        raise RuntimeError(f"Failed to fetch message {msg_id!r}")
    raw = data[0][1]
    return email.message_from_bytes(raw)


def extract_csv_attachment(msg: email.message.Message) -> tuple[str, bytes] | None:
    """
    Walk message parts and return (filename, bytes) of the first .csv attachment.
    Returns None if no CSV found.
    """
    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        disp = str(part.get("Content-Disposition", ""))
        filename = part.get_filename()
        if not filename:
            continue
        if filename.lower().endswith((".csv", ".csv.gz", ".tsv")):
            payload = part.get_payload(decode=True)
            if payload:
                return filename, payload
        # Some emails put CSV as application/octet-stream — sniff by extension
        if "attachment" in disp.lower() and filename:
            payload = part.get_payload(decode=True)
            if payload and (b"," in payload[:200] or b"\t" in payload[:200]):
                return filename, payload
    return None


def get_subject(msg: email.message.Message) -> str:
    """Decode and return the email subject as a plain string."""
    subj = msg.get("Subject", "")
    parts = email.header.decode_header(subj)
    out = []
    for text, charset in parts:
        if isinstance(text, bytes):
            try:
                out.append(text.decode(charset or "utf-8", errors="replace"))
            except (LookupError, TypeError):
                out.append(text.decode("utf-8", errors="replace"))
        else:
            out.append(text)
    return "".join(out)


# ── SMTP send ────────────────────────────────────────────────────────────────

def send_html_email(creds: dict, subject: str, html_body: str,
                    plain_body: str = "") -> None:
    """Send an HTML email (with plain-text fallback) to creds['RECIPIENT']."""
    msg = EmailMessage()
    msg["From"] = creds["GMAIL_USER"]
    msg["To"] = creds["RECIPIENT"]
    msg["Subject"] = subject

    if plain_body:
        msg.set_content(plain_body)
    else:
        # Fall back to a stripped-tags version of the HTML
        plain = re.sub(r"<[^>]+>", "", html_body)
        plain = re.sub(r"\s+\n", "\n", plain)
        msg.set_content(plain)
    msg.add_alternative(html_body, subtype="html")

    context = ssl.create_default_context()
    with smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, context=context) as smtp:
        smtp.login(creds["GMAIL_USER"], creds["GMAIL_APP_PASSWORD"])
        smtp.send_message(msg)
