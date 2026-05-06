"""Interactive setup walkthrough for the daily health check skill.

Run from the skill root directory:
    python setup.py

Walks through:
  1. Generating a Gmail App Password (opens browser)
  2. Saving credentials to .env in Downloads
  3. Building accounts.json (account name + Gmail subject pattern per account)
  4. Testing IMAP/SMTP connectivity
  5. Optional dry-run

Idempotent — re-running with existing files lets you update or skip steps.
"""
import getpass
import json
import sys
import webbrowser
from pathlib import Path

_THIS_DIR = Path(__file__).parent
sys.path.insert(0, str(_THIS_DIR / "scripts"))


DEFAULT_ENV_PATH = Path.home() / "Downloads" / "daily-health-check.env"
CONFIG_DIR = _THIS_DIR / "config"
EXAMPLE_CONFIG = CONFIG_DIR / "accounts.example.json"
ACCOUNTS_CONFIG = CONFIG_DIR / "accounts.json"


def step_1_app_password() -> dict:
    """Walkthrough for Gmail App Password creation."""
    print()
    print("=" * 60)
    print("STEP 1 / 4 — Gmail App Password")
    print("=" * 60)
    print()
    print("This skill needs a Gmail App Password to read your inbox (for")
    print("Google Ads scheduled reports) and to send the daily summary.")
    print()
    print("App Passwords are scoped to mail only — NOT the same as Google")
    print("Ads API access. You can revoke at any time from your Google account.")
    print()

    if DEFAULT_ENV_PATH.exists():
        print(f".env already exists at: {DEFAULT_ENV_PATH}")
        choice = input("(o)verwrite, (k)eep, or (s)kip step? [k] ").strip().lower() or "k"
        if choice == "k":
            from email_client import load_env
            return load_env(DEFAULT_ENV_PATH)
        if choice == "s":
            return {}

    print("Opening https://myaccount.google.com/apppasswords ...")
    print("(If browser doesn't open, navigate there manually.)")
    print()
    try:
        webbrowser.open("https://myaccount.google.com/apppasswords")
    except Exception:
        pass

    print("Steps in your browser:")
    print("  1. Sign in if prompted")
    print("  2. App name: 'Daily Health Check' (or anything)")
    print("  3. Click 'Create' — Google shows a 16-character password")
    print("  4. Copy it (no spaces) and paste below")
    print()

    gmail_user = input("Your Gmail address: ").strip()
    if not gmail_user or "@" not in gmail_user:
        raise ValueError("Invalid Gmail address")

    app_pw = getpass.getpass("App Password (input hidden): ").strip().replace(" ", "")
    if len(app_pw) != 16:
        print(f"Warning: expected 16 chars, got {len(app_pw)}. Continuing anyway.")

    recipient = input(f"Recipient address [default {gmail_user}]: ").strip() or gmail_user

    DEFAULT_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    env_content = (
        f"# Daily Health Check credentials — DO NOT COMMIT\n"
        f"GMAIL_USER={gmail_user}\n"
        f"GMAIL_APP_PASSWORD={app_pw}\n"
        f"RECIPIENT={recipient}\n"
    )
    DEFAULT_ENV_PATH.write_text(env_content, encoding="utf-8")
    print(f"\n✓ Saved credentials to: {DEFAULT_ENV_PATH}")

    return {
        "GMAIL_USER": gmail_user,
        "GMAIL_APP_PASSWORD": app_pw,
        "RECIPIENT": recipient,
    }


def step_2_accounts_config():
    """Build accounts.json interactively (MCC flow)."""
    print()
    print("=" * 60)
    print("STEP 2 / 4 — Account configuration (MCC flow)")
    print("=" * 60)
    print()
    print("This skill expects ONE Google Ads MCC scheduled report email per day,")
    print("containing data for all accounts grouped by 'Account name'.")
    print()
    print("We need:")
    print("  1. The Gmail subject pattern of that single MCC report email")
    print("  2. For each account: a short display name and (optionally) a CSV-match")
    print("     substring (e.g. CSV says 'Ewals Cargo Care 1', display as 'Ewals')")
    print()

    if ACCOUNTS_CONFIG.exists():
        print(f"accounts.json already exists at: {ACCOUNTS_CONFIG}")
        choice = input("(r)eplace, (k)eep, or (e)dit manually? [k] ").strip().lower() or "k"
        if choice == "k":
            return json.loads(ACCOUNTS_CONFIG.read_text(encoding="utf-8"))
        if choice == "e":
            print(f"Open {ACCOUNTS_CONFIG} in your editor, then re-run setup.")
            return None

    print()
    subject_pattern = input(
        "MCC report subject pattern (e.g. 'MCC daily metrics'): "
    ).strip()
    if not subject_pattern:
        print("No subject pattern given. Skipping config — you can edit accounts.json manually later.")
        return None

    accounts = []
    n = 1
    print()
    print("Now enter each account. Display name is what shows in the daily email.")
    print("CSV-match is optional — if blank, the display name is used to find rows in the CSV.")
    print()
    while True:
        print(f"--- Account {n} ---")
        name = input(f"Display name (or blank to finish): ").strip()
        if not name:
            break
        csv_match = input(
            f"CSV-match substring [default: '{name}']: "
        ).strip()
        entry: dict = {"name": name, "thresholds": None}
        if csv_match and csv_match != name:
            entry["csv_match"] = csv_match
        accounts.append(entry)
        print()
        n += 1

    if not accounts:
        print("No accounts entered. Exiting step 2.")
        return None

    cfg = {
        "subject_pattern": subject_pattern,
        "accounts": accounts,
    }
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    ACCOUNTS_CONFIG.write_text(
        json.dumps(cfg, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"\n✓ Saved {len(accounts)} accounts to: {ACCOUNTS_CONFIG}")
    print(f"  Subject pattern: \"{subject_pattern}\"")
    return cfg


def step_3_test_connection(creds: dict):
    """Verify IMAP and SMTP both work."""
    print()
    print("=" * 60)
    print("STEP 3 / 4 — Test Gmail connectivity")
    print("=" * 60)

    if not creds:
        print("Skipping — no credentials available.")
        return

    from email_client import imap_connect, send_html_email

    print("\nTesting IMAP login...")
    try:
        conn = imap_connect(creds)
        conn.select("INBOX")
        status, data = conn.search(None, "ALL")
        n_msgs = len(data[0].split()) if status == "OK" and data and data[0] else 0
        conn.close()
        conn.logout()
        print(f"✓ IMAP login OK ({n_msgs} messages in inbox)")
    except Exception as e:
        print(f"✗ IMAP failed: {e}")
        return

    choice = input("\nSend a test email to verify SMTP? [Y/n] ").strip().lower()
    if choice in ("", "y", "yes", "j", "ja"):
        try:
            send_html_email(
                creds,
                subject="Daily Health Check — setup test",
                html_body=(
                    "<p>If you see this, SMTP is working.</p>"
                    "<p>You can safely delete this email.</p>"
                ),
                plain_body="If you see this, SMTP is working.",
            )
            print(f"✓ Test email sent to {creds['RECIPIENT']}")
        except Exception as e:
            print(f"✗ SMTP failed: {e}")


def step_4_dry_run():
    """Optional: do a full dry-run of the daily check."""
    print()
    print("=" * 60)
    print("STEP 4 / 4 — Optional dry-run")
    print("=" * 60)
    print()
    print("This runs daily_check.py with --dry-run, which does everything")
    print("except sending the final email. Useful for verifying that:")
    print("  - The Gmail subject patterns match incoming reports")
    print("  - CSV parsing works on your reports")
    print("  - First-run snapshots get saved")
    print()
    choice = input("Run dry-run now? [Y/n] ").strip().lower()
    if choice not in ("", "y", "yes", "j", "ja"):
        print("Skipping. You can run later with: python scripts/daily_check.py --dry-run")
        return

    import subprocess
    cmd = [sys.executable, str(_THIS_DIR / "scripts" / "daily_check.py"), "--dry-run"]
    subprocess.run(cmd)


def main():
    print()
    print("╔══════════════════════════════════════════════════════════╗")
    print("║  Google Ads Daily Health Check — Setup                  ║")
    print("╚══════════════════════════════════════════════════════════╝")

    creds = step_1_app_password()
    accounts = step_2_accounts_config()
    if creds and accounts:
        step_3_test_connection(creds)
        step_4_dry_run()

    print()
    print("=" * 60)
    print("Setup complete!")
    print("=" * 60)
    print()
    print("Next steps:")
    print("  1. Configure Google Ads scheduled email reports per account:")
    print("     Reports → Custom report → metrics: Impr, Clicks, Cost,")
    print("     Conversions, Conv. value → Save → Schedule daily 07:00 →")
    print("     Format: CSV → To: your Gmail address")
    print()
    print("  2. Wait for reports to arrive (next day after 07:00).")
    print()
    print("  3. The scheduled task at 08:00 will then run automatically.")
    print()
    print("Manual run:  python scripts/daily_check.py")
    print("Dry-run:     python scripts/daily_check.py --dry-run")
    print()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\nAborted.")
        sys.exit(130)
