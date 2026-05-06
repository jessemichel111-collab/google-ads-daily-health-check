---
name: google-ads-daily-health-check
description: Daily anomaly detector across multiple Google Ads accounts. Reads scheduled CSV reports from Gmail, compares vs 7d-avg, sends summary email at 08:00. Use when invoked by the scheduled task at 08:00, or when the user manually asks to run a daily health check / check today's accounts / check for anomalies.
---

# Google Ads Daily Health Check

Detects anomalies across the user's Google Ads accounts and sends a summary email each morning. Combines:
- **C1 anomaly detector** — kost-spike, conversion drop, CPC/CTR/impression shifts vs 7d-avg
- **C2 conversion tracking health** — zero-conv detection (broken tracking heuristic), conv-value drops while count stable

## What this skill does when invoked

You are the agent that runs at 08:00 daily (or on-demand). Your job is to invoke the Python orchestrator and report the result.

### Default flow — just run the script

```bash
python ~/.claude/skills/google-ads-daily-health-check/scripts/daily_check.py
```

The script handles everything end-to-end:
1. Loads `.env` (credentials) from `~/Downloads/daily-health-check.env` (or `$DAILY_HEALTH_ENV`, or `~/.claude/state/google-ads-daily-health-check/.env`)
2. Loads `config/accounts.json` (account names + Gmail subject patterns)
3. For each account:
   - Searches Gmail (IMAP) for today's report matching the subject pattern
   - Downloads CSV attachment
   - Parses metrics (cost, conv, clicks, impr, conv_value)
   - Compares vs last 7 daily snapshots
   - Computes anomalies via threshold rules
   - Saves today's snapshot to `~/.claude/state/google-ads-daily-health-check/snapshots/<account>/`
4. Composes summary HTML email
5. Sends via SMTP to recipient

After it finishes, look at the exit code:
- `0` → success, all accounts processed cleanly. Report `Daily check complete; mail sent` to user.
- `1` → partial failure (some accounts errored, mail still sent with errors listed). Report which accounts errored and what the issues were.
- `2` → fatal failure (no mail sent). Report the error from stderr; user needs to fix config/credentials.

### When the user asks for a manual check / dry-run

```bash
python ~/.claude/skills/google-ads-daily-health-check/scripts/daily_check.py --dry-run
```

Dry-run does everything except sending the email. Useful for verifying:
- Subject patterns match incoming emails
- CSV parsing works
- Anomaly thresholds make sense

### Backfill / specific date

```bash
python ~/.claude/skills/google-ads-daily-health-check/scripts/daily_check.py --date 2026-05-06
```

Override the run date. Used when the user asks to "rerun yesterday" or backfill a missing day.

## When to NOT just run the script

If the user says they're new to this skill (no `.env` exists, no `accounts.json`, no Google Ads scheduled reports configured), DON'T run `daily_check.py` — it'll just fail. Instead:

1. Run setup: `python ~/.claude/skills/google-ads-daily-health-check/setup.py`
2. Walk them through the steps interactively
3. Tell them they also need to configure Google Ads scheduled email reports per account (see README)

Detection: if `~/Downloads/daily-health-check.env` and `config/accounts.json` both exist → run the script. Otherwise → run setup.py.

## Architecture (for debugging) — MCC flow

```
Google Ads MCC (Manager account)
  ↓ ONE scheduled daily CSV email, grouped by Account name
Gmail inbox
  ↓ IMAP fetch via Gmail App Password (one search per day)
daily_check.py
  ├─ parse_csv.py          → parse_metrics_by_account() → dict {account_name: metrics}
  ├─ storage.py            → load 7d history per account, save today's snapshot
  ├─ anomaly_rules.py      → threshold-based anomaly detection per account
  └─ compose_report.py     → HTML email body (sections per account)
  ↓ SMTP send via Gmail App Password
User's inbox
```

The user has manager (MCC) access to all client accounts, so we use ONE
scheduled report at MCC level rather than 6 separate per-account reports.
Saves setup time and uses only one Gmail subject pattern.

## Files

- `scripts/daily_check.py` — main orchestrator (the thing you call)
- `scripts/parse_csv.py` — handles UTF-16/UTF-8, tab/comma, multi-language headers
- `scripts/anomaly_rules.py` — pure logic, evaluate_account(today, history)
- `scripts/storage.py` — JSON snapshots in ~/.claude/state/
- `scripts/email_client.py` — IMAP read + SMTP send
- `scripts/compose_report.py` — HTML/plain email body
- `setup.py` — first-time interactive walkthrough
- `config/accounts.example.json` — template (`accounts.json` is per-user, gitignored)

## Default thresholds (override per-account in accounts.json)

| Signal | ALERT | WATCH |
|---|---|---|
| Cost spike | +50% vs 7d-avg | +25% |
| Conversions drop | −50% | −25% |
| Zero conv today (with non-zero history) | always ALERT (broken tracking?) | — |
| Conv value drop while count stable | — | −70% |
| CPC spike | — | +30% |
| CTR drop | — | −30% |
| Impressions drop | — | −50% |

Account-level overrides go in `accounts.json` under each entry's `thresholds` key. See `accounts.example.json`.

## Reporting back to the user

Keep it brief — the daily mail itself is the deliverable. Just confirm:
- What the script reported (X alerts / Y watches / N errors)
- The mail subject + recipient
- Path to today's run log if there were issues

If errors → tell user to check `~/.claude/state/google-ads-daily-health-check/runs/<DATE>.log` for the full traceback.
