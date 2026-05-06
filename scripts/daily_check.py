"""Daily health-check orchestrator.

Run this from the scheduled task at 08:00. End-to-end flow:
  1. Load .env credentials
  2. Load config/accounts.json (account names + Gmail subject patterns)
  3. For each account:
     a. Search Gmail for today's report
     b. Download CSV attachment
     c. Parse → today's metrics
     d. Load last 7 snapshots → 7d-avg
     e. Apply anomaly rules
     f. Save snapshot
  4. Compose & send summary email (always sent — even if all clear)
  5. Write run log

Exit codes:
  0  — success (mail sent)
  1  — partial failure (some accounts errored, mail still sent with errors listed)
  2  — fatal failure (couldn't send mail at all — check log)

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
from parse_csv import parse_metrics_csv
from storage import (
    cleanup_old_snapshots,
    load_history,
    save_snapshot,
    slugify,
    write_run_log,
)


def load_accounts_config() -> list[dict]:
    """Load accounts.json. Each entry: {name, subject_pattern, currency, thresholds}."""
    config_path = _THIS_DIR.parent / "config" / "accounts.json"
    if not config_path.exists():
        raise FileNotFoundError(
            f"accounts.json not found at {config_path}. "
            f"Run setup.py to create it from accounts.example.json."
        )
    return json.loads(config_path.read_text(encoding="utf-8"))


def process_account(conn, creds: dict, account: dict, run_date: date) -> dict:
    """Process one account end-to-end. Returns a result dict."""
    name = account["name"]
    slug = slugify(name)
    subject_pattern = account["subject_pattern"]
    thresholds = account.get("thresholds")  # None = use defaults

    result = {
        "account_name": name,
        "anomalies": [],
        "error": None,
        "today_metrics": None,
        "history_days": 0,
    }

    # 1. Find today's report email
    try:
        msg_ids = search_for_report(conn, subject_pattern, after_date=run_date)
    except Exception as e:
        result["error"] = f"IMAP search failed: {e}"
        return result

    if not msg_ids:
        result["error"] = (
            f"No email found matching subject \"{subject_pattern}\" since "
            f"{run_date.isoformat()}. Check Google Ads scheduled report config."
        )
        return result

    # 2. Fetch most recent message
    try:
        msg = fetch_message(conn, msg_ids[0])
        subj = get_subject(msg)
    except Exception as e:
        result["error"] = f"Failed to fetch email: {e}"
        return result

    # 3. Extract CSV attachment
    attachment = extract_csv_attachment(msg)
    if attachment is None:
        result["error"] = (
            f"No CSV attachment in email \"{subj[:50]}\". "
            f"Make sure the Google Ads scheduled report is set to Format=CSV."
        )
        return result

    filename, csv_bytes = attachment

    # 4. Parse the CSV
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", suffix="_" + filename, delete=False
        ) as tf:
            tf.write(csv_bytes)
            csv_path = tf.name
        metrics = parse_metrics_csv(csv_path)
        Path(csv_path).unlink(missing_ok=True)
    except Exception as e:
        result["error"] = f"CSV parse failed: {e}"
        return result

    if metrics["rows"] == 0:
        result["error"] = "CSV had no data rows. Empty report?"
        return result

    result["today_metrics"] = metrics

    # 5. Load history and evaluate anomalies
    history = load_history(slug, end_date=run_date, days=7)
    result["history_days"] = len(history)
    result["anomalies"] = evaluate_account(metrics, history, thresholds=thresholds)

    # 6. Save today's snapshot
    save_snapshot(slug, run_date, metrics, source_email=subj[:200])

    return result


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

    log_lines = [f"=== Daily health check: {run_date.isoformat()} ==="]

    # Load credentials
    try:
        creds = load_env()
    except Exception as e:
        log_lines.append(f"FATAL: {e}")
        write_run_log(run_date, "\n".join(log_lines))
        print("\n".join(log_lines), file=sys.stderr)
        sys.exit(2)

    # Load accounts config
    try:
        accounts = load_accounts_config()
    except Exception as e:
        log_lines.append(f"FATAL: {e}")
        write_run_log(run_date, "\n".join(log_lines))
        print("\n".join(log_lines), file=sys.stderr)
        sys.exit(2)

    log_lines.append(f"Loaded {len(accounts)} accounts")

    # Connect IMAP once for all accounts
    try:
        conn = imap_connect(creds)
    except Exception as e:
        log_lines.append(f"FATAL: IMAP connect failed: {e}")
        write_run_log(run_date, "\n".join(log_lines))
        print("\n".join(log_lines), file=sys.stderr)
        sys.exit(2)

    # Process each account
    results = []
    for acct in accounts:
        try:
            r = process_account(conn, creds, acct, run_date)
        except Exception as e:
            r = {
                "account_name": acct.get("name", "(unknown)"),
                "anomalies": [],
                "error": f"Unexpected error: {e}\n{traceback.format_exc()}",
            }
        results.append(r)
        log_lines.append(
            f"  {r['account_name']:30} | "
            f"history={r.get('history_days', 0)}d | "
            f"anomalies={len(r['anomalies'])} | "
            f"error={r.get('error', 'none')[:60] if r.get('error') else 'none'}"
        )

    try:
        conn.close()
        conn.logout()
    except Exception:
        pass  # connection may already be closed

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

    # Exit 1 if any accounts had errors, else 0
    has_errors = any(r.get("error") for r in results)
    sys.exit(1 if has_errors else 0)


if __name__ == "__main__":
    main()
