"""Daily health-check orchestrator (MCC flow).

Run this from the scheduled task at 08:00. End-to-end flow:
  1. Load .env credentials
  2. Load config/accounts.json (single subject_pattern + list of accounts)
  3. Search Gmail for today's MCC report email
  4. Download CSV attachment
  5. Parse → dict of {account_name: metrics}
  6. For each configured account:
     a. Find its row in the parsed CSV (case-insensitive substring match on csv_match)
     b. Load last 7 snapshots → 7d-avg
     c. Apply anomaly rules
     d. Save snapshot
  7. Compose & send summary email (always sent — even if all clear)
  8. Write run log

accounts.json schema (MCC flow):
  {
    "subject_pattern": "MCC daily metrics",
    "accounts": [
      {"name": "Ewals", "csv_match": "Ewals Cargo Care", "thresholds": null},
      {"name": "Smartgyro", "thresholds": null},     // csv_match defaults to name
      ...
    ]
  }

Exit codes:
  0  — success (mail sent, no errors)
  1  — partial failure (some accounts errored or report missing, mail sent)
  2  — fatal failure (couldn't send mail at all)

Run with --dry-run to do everything except sending the email (prints to stdout).
"""
import argparse
import json
import sys
import tempfile
import traceback
from datetime import date
from pathlib import Path

# Allow imports from same directory when run as script
_THIS_DIR = Path(__file__).parent
sys.path.insert(0, str(_THIS_DIR))

from anomaly_rules import evaluate_account
from compose_report import compose_html_body, compose_plain_body, compose_subject
from email_client import (
    extract_csv_attachment,
    fetch_message,
    get_subject,
    imap_connect,
    load_env,
    search_for_report,
    send_html_email,
)
from parse_csv import parse_metrics_by_account, parse_metrics_csv
from storage import (
    cleanup_old_snapshots,
    load_history,
    save_snapshot,
    slugify,
    write_run_log,
)


def load_accounts_config() -> dict:
    """Load accounts.json (MCC schema). Returns dict with subject_pattern + accounts."""
    config_path = _THIS_DIR.parent / "config" / "accounts.json"
    if not config_path.exists():
        raise FileNotFoundError(
            f"accounts.json not found at {config_path}. "
            f"Run setup.py to create it from accounts.example.json."
        )
    cfg = json.loads(config_path.read_text(encoding="utf-8"))

    # Validate schema
    if isinstance(cfg, list):
        # Old per-account schema — reject with helpful message
        raise ValueError(
            "accounts.json uses the old per-account schema. The skill now expects "
            "MCC flow: { 'subject_pattern': '...', 'accounts': [...] }. "
            "See accounts.example.json for the new format."
        )
    if "subject_pattern" not in cfg or "accounts" not in cfg:
        raise ValueError(
            "accounts.json missing required keys 'subject_pattern' and/or 'accounts'."
        )
    if not cfg["accounts"]:
        raise ValueError("accounts.json has empty 'accounts' list.")
    return cfg


def find_csv_account(csv_metrics: dict[str, dict], match_pattern: str) -> tuple[str, dict] | None:
    """
    Find the account in csv_metrics whose name matches `match_pattern` (case-insensitive
    substring). Returns (csv_account_name, metrics) or None if no match.
    """
    needle = match_pattern.lower().strip()
    for csv_name, metrics in csv_metrics.items():
        if needle in csv_name.lower():
            return csv_name, metrics
    return None


def fetch_and_parse_mcc_report(creds: dict, subject_pattern: str,
                                run_date: date) -> tuple[dict[str, dict], str] | tuple[None, str]:
    """
    Connect IMAP, find today's MCC report email, parse the CSV.
    Returns (csv_metrics_by_account, source_email_subject) or (None, error_msg).
    """
    try:
        conn = imap_connect(creds)
    except Exception as e:
        return None, f"IMAP connect failed: {e}"

    try:
        msg_ids = search_for_report(conn, subject_pattern, after_date=run_date)
        if not msg_ids:
            return None, (
                f"No email found matching subject \"{subject_pattern}\" since "
                f"{run_date.isoformat()}. Check Google Ads scheduled report config."
            )

        msg = fetch_message(conn, msg_ids[0])
        subj = get_subject(msg)

        attachment = extract_csv_attachment(msg)
        if attachment is None:
            return None, (
                f"No CSV attachment in email \"{subj[:60]}\". "
                f"Make sure the Google Ads scheduled report is set to Format=CSV."
            )

        filename, csv_bytes = attachment
        with tempfile.NamedTemporaryFile(
            mode="wb", suffix="_" + filename, delete=False
        ) as tf:
            tf.write(csv_bytes)
            csv_path = tf.name

        # Try MCC parse first (multiple accounts in CSV)
        by_account = parse_metrics_by_account(csv_path)

        if not by_account:
            # CSV doesn't have an Account column — fall back to single-account parse
            single = parse_metrics_csv(csv_path)
            if single["rows"] > 0:
                # Treat as single account; user probably mis-configured the report.
                # We use the email's subject-derived name as the "account" key.
                by_account = {"(single account, no Account col)": single}

        Path(csv_path).unlink(missing_ok=True)
        return by_account, subj
    finally:
        try:
            conn.close()
            conn.logout()
        except Exception:
            pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Don't send email — print HTML and stats to stdout."
    )
    parser.add_argument(
        "--date", type=str, default=None,
        help="Override run date (YYYY-MM-DD). For backfill or testing."
    )
    args = parser.parse_args()

    run_date = date.fromisoformat(args.date) if args.date else date.today()

    log_lines = [f"=== Daily health check (MCC flow): {run_date.isoformat()} ==="]

    # Load credentials + config
    try:
        creds = load_env()
    except Exception as e:
        log_lines.append(f"FATAL: {e}")
        write_run_log(run_date, "\n".join(log_lines))
        print("\n".join(log_lines), file=sys.stderr)
        sys.exit(2)

    try:
        cfg = load_accounts_config()
    except Exception as e:
        log_lines.append(f"FATAL: {e}")
        write_run_log(run_date, "\n".join(log_lines))
        print("\n".join(log_lines), file=sys.stderr)
        sys.exit(2)

    accounts = cfg["accounts"]
    subject_pattern = cfg["subject_pattern"]
    log_lines.append(f"Loaded {len(accounts)} accounts; subject_pattern='{subject_pattern}'")

    # Fetch + parse the single MCC report
    csv_metrics, source = fetch_and_parse_mcc_report(creds, subject_pattern, run_date)

    if csv_metrics is None:
        # Fatal-ish: report missing or unparseable. Still send a mail with the error
        # so the user knows the system is running but the report didn't arrive.
        results = [{
            "account_name": a.get("name", "(unknown)"),
            "anomalies": [],
            "error": source,  # source is the error message in this branch
        } for a in accounts]
        log_lines.append(f"REPORT FETCH FAILED: {source}")
    else:
        log_lines.append(f"Fetched MCC report: {source[:80]}")
        log_lines.append(f"CSV contained {len(csv_metrics)} accounts: {list(csv_metrics.keys())}")
        results = []
        for acct in accounts:
            display_name = acct["name"]
            csv_match = acct.get("csv_match", display_name)
            slug = slugify(display_name)
            thresholds = acct.get("thresholds")

            r = {
                "account_name": display_name,
                "anomalies": [],
                "error": None,
                "today_metrics": None,
                "history_days": 0,
            }

            try:
                found = find_csv_account(csv_metrics, csv_match)
                if not found:
                    r["error"] = (
                        f"Account '{csv_match}' not found in MCC CSV. "
                        f"Available: {list(csv_metrics.keys())[:5]}{'...' if len(csv_metrics) > 5 else ''}"
                    )
                else:
                    csv_account_name, metrics = found
                    r["today_metrics"] = metrics
                    history = load_history(slug, end_date=run_date, days=7)
                    r["history_days"] = len(history)
                    r["anomalies"] = evaluate_account(metrics, history, thresholds=thresholds)
                    save_snapshot(slug, run_date, metrics, source_email=source[:200])
            except Exception as e:
                r["error"] = f"Unexpected error: {e}\n{traceback.format_exc()}"

            results.append(r)
            log_lines.append(
                f"  {display_name:30} | "
                f"history={r.get('history_days', 0)}d | "
                f"anomalies={len(r['anomalies'])} | "
                f"error={r.get('error', 'none')[:60] if r.get('error') else 'none'}"
            )

    # Cleanup old snapshots once a week (Mondays)
    if run_date.weekday() == 0:
        for acct in accounts:
            cleanup_old_snapshots(slugify(acct["name"]), keep_days=30)

    # Compose & send
    subject = compose_subject(run_date, results)
    html_body = compose_html_body(run_date, results)
    plain_body = compose_plain_body(run_date, results)

    log_lines.append(f"Subject: {subject}")

    if args.dry_run:
        print(f"\n=== DRY RUN — NOT SENDING ===\n")
        print(f"Subject: {subject}\n")
        print("=== HTML body ===")
        print(html_body)
        print("\n=== Plain body ===")
        print(plain_body)
        log_lines.append("DRY RUN: skipped sending email")
    else:
        try:
            send_html_email(creds, subject, html_body, plain_body)
            log_lines.append("Email sent successfully")
        except Exception as e:
            log_lines.append(f"FATAL: SMTP send failed: {e}")
            write_run_log(run_date, "\n".join(log_lines))
            print("\n".join(log_lines), file=sys.stderr)
            sys.exit(2)

    write_run_log(run_date, "\n".join(log_lines))
    print("\n".join(log_lines))

    has_errors = any(r.get("error") for r in results)
    sys.exit(1 if has_errors else 0)


if __name__ == "__main__":
    main()
