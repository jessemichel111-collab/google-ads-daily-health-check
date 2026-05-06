# Google Ads Daily Health Check

Daily anomaly detection across multiple Google Ads accounts. Detects sudden cost spikes, conversion drops, and broken conversion tracking. Sends one daily summary email at 08:00.

## What it detects

| Signal | Default threshold | Severity |
|---|---|---|
| Cost spike | +50% vs 7d-avg | ALERT |
| Cost spike | +25% vs 7d-avg | WATCH |
| Conversions drop | −50% vs 7d-avg | ALERT |
| Zero conversions today (with non-zero history) | broken tracking heuristic | ALERT |
| Conv. value drop while count stable | −70% | WATCH |
| CPC spike | +30% | WATCH |
| CTR drop | −30% | WATCH |
| Impressions drop | −50% | WATCH |

The skill produces *candidates* for review, never auto-pauses or auto-changes anything. Human reviews the daily email and decides what to do.

## Architecture

```
Google Ads (per account)
  ↓ scheduled daily CSV email report
Gmail inbox (jessemichel111@gmail.com)
  ↓ IMAP fetch via App Password
daily_check.py
  ↓ parse + compare vs 7d snapshots
SMTP send to jessemichel111@gmail.com
  → Daily summary email arrives in inbox
```

State (snapshots, logs) is stored in `~/.claude/state/google-ads-daily-health-check/`, never committed.

## Setup

See `setup.py` for an interactive walkthrough that:
1. Generates the `.env` file from your Gmail App Password
2. Helps build `config/accounts.json` with your accounts and their email subject patterns
3. Optionally tests Gmail connection + first dry-run

Then in Google Ads UI per account:
1. Reports → custom report → metrics: Impressions, Clicks, Cost, Conversions, Conv. value, Avg. CPC, CTR, Conv. rate
2. Save → Schedule → Daily at ~07:00 → Format CSV → To: your Gmail

The scheduled task runs at 08:00, after the Google Ads emails arrive.

## Files

- `scripts/daily_check.py` — main entry point
- `scripts/parse_csv.py` — Google Ads CSV parser
- `scripts/anomaly_rules.py` — threshold logic (importable for testing)
- `scripts/storage.py` — snapshot read/write
- `scripts/email_client.py` — IMAP/SMTP wrapper
- `scripts/compose_report.py` — HTML email body
- `setup.py` — first-time setup walkthrough
- `config/accounts.example.json` — template, copy to `accounts.json` and fill in
- `SKILL.md` — instructions for the AI when invoked via scheduled task
