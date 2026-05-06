"""Snapshot storage — save & load daily metrics per account.

Layout:
  ~/.claude/state/google-ads-daily-health-check/
    snapshots/
      <account_slug>/
        2026-05-06.json
        2026-05-07.json
        ...
    runs/
      2026-05-07.log

Snapshot format (JSON):
  {
    "date": "2026-05-07",
    "account_slug": "ewals",
    "metrics": {"cost": 278.5, "conversions": 1.4, "clicks": 142, "impressions": 8200, "conv_value": 1240.0, "rows": 1},
    "source_email": "Subject of the email it was extracted from"
  }

`load_history(account_slug)` returns the last 7 days of snapshots, excluding today.
"""
import json
import re
from datetime import date, timedelta
from pathlib import Path


STATE_ROOT = Path.home() / ".claude" / "state" / "google-ads-daily-health-check"
SNAPSHOTS_DIR = STATE_ROOT / "snapshots"
RUNS_DIR = STATE_ROOT / "runs"


def slugify(name: str) -> str:
    """Account name → safe filename slug. 'Ewals Cargo Care' → 'ewals_cargo_care'."""
    s = name.lower().strip()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"[\s-]+", "_", s)
    return s


def _account_dir(account_slug: str) -> Path:
    d = SNAPSHOTS_DIR / account_slug
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_snapshot(account_slug: str, snapshot_date: date,
                  metrics: dict, source_email: str = "") -> Path:
    """Write one daily snapshot to disk. Overwrites if exists (idempotent)."""
    d = _account_dir(account_slug)
    path = d / f"{snapshot_date.isoformat()}.json"
    payload = {
        "date": snapshot_date.isoformat(),
        "account_slug": account_slug,
        "metrics": metrics,
        "source_email": source_email,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def load_snapshot(account_slug: str, snapshot_date: date) -> dict | None:
    """Load one snapshot, or None if doesn't exist."""
    path = SNAPSHOTS_DIR / account_slug / f"{snapshot_date.isoformat()}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def load_history(account_slug: str, end_date: date, days: int = 7) -> list[dict]:
    """
    Return list of metric dicts for the `days` days BEFORE `end_date`.
    Skips missing dates silently. Used to compute the rolling 7d average.
    """
    history = []
    for offset in range(1, days + 1):
        d = end_date - timedelta(days=offset)
        snap = load_snapshot(account_slug, d)
        if snap is not None:
            history.append(snap["metrics"])
    return history


def cleanup_old_snapshots(account_slug: str, keep_days: int = 30):
    """Delete snapshots older than keep_days. Run weekly to prevent unbounded growth."""
    cutoff = date.today() - timedelta(days=keep_days)
    d = SNAPSHOTS_DIR / account_slug
    if not d.exists():
        return
    for f in d.glob("*.json"):
        try:
            f_date = date.fromisoformat(f.stem)
            if f_date < cutoff:
                f.unlink()
        except ValueError:
            continue  # filename not a date — leave alone


def write_run_log(run_date: date, content: str) -> Path:
    """Append to today's run log. Useful for debugging scheduled runs."""
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    path = RUNS_DIR / f"{run_date.isoformat()}.log"
    with path.open("a", encoding="utf-8") as f:
        f.write(content + "\n")
    return path
