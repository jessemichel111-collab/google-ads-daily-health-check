"""Compose the daily summary HTML email body.

Takes the per-account anomaly results and renders an HTML body + plain-text
fallback. Color-coded per severity, sections per account.
"""
from datetime import date

from anomaly_rules import Anomaly


# ── Inline CSS for email clients (most strip <style>, so use inline styles) ──

_BASE_STYLE = "font-family: -apple-system, Segoe UI, Roboto, sans-serif; font-size: 14px; line-height: 1.5; color: #222;"
_H2_STYLE = f"{_BASE_STYLE} margin-top: 24px; margin-bottom: 8px; padding-bottom: 4px; border-bottom: 1px solid #ddd;"
_LI_STYLE = f"{_BASE_STYLE} margin: 4px 0;"

_SEVERITY_BADGE = {
    "ALERT": '<span style="color:#fff; background:#c0392b; padding:2px 6px; border-radius:3px; font-weight:600; font-size:12px;">ALERT</span>',
    "WATCH": '<span style="color:#222; background:#f1c40f; padding:2px 6px; border-radius:3px; font-weight:600; font-size:12px;">WATCH</span>',
}


def _account_status_emoji(anomalies: list[Anomaly]) -> str:
    """Return ✅ / 🟡 / 🔴 based on highest severity in the account's anomalies."""
    if not anomalies:
        return "✅"
    if any(a.severity == "ALERT" for a in anomalies):
        return "🔴"
    return "🟡"


def compose_subject(run_date: date, results: list[dict]) -> str:
    """
    Compose the subject line summarizing the day's findings.

    `results` is a list of {"account_name": str, "anomalies": list[Anomaly], "error": str|None}
    """
    n_alert = sum(
        1 for r in results
        for a in r.get("anomalies", [])
        if a.severity == "ALERT"
    )
    n_watch = sum(
        1 for r in results
        for a in r.get("anomalies", [])
        if a.severity == "WATCH"
    )
    n_errors = sum(1 for r in results if r.get("error"))

    parts = []
    if n_alert:
        parts.append(f"{n_alert} alert{'s' if n_alert != 1 else ''}")
    if n_watch:
        parts.append(f"{n_watch} watch{'es' if n_watch != 1 else ''}")
    if n_errors:
        parts.append(f"{n_errors} error{'s' if n_errors != 1 else ''}")
    if not parts:
        parts.append("all clear")

    return f"Google Ads daily check — {run_date.isoformat()} — {', '.join(parts)}"


def compose_html_body(run_date: date, results: list[dict]) -> str:
    """
    Compose the full HTML body. `results` shape:
      [
        {
          "account_name": "Ewals",
          "anomalies": [Anomaly(...), ...],
          "error": None | str,        # if set, fetch/parse failed
          "today_metrics": {...},
          "history_days": 7,
        },
        ...
      ]
    """
    n_alert = sum(1 for r in results for a in r.get("anomalies", []) if a.severity == "ALERT")
    n_watch = sum(1 for r in results for a in r.get("anomalies", []) if a.severity == "WATCH")
    n_errors = sum(1 for r in results if r.get("error"))
    n_clean = sum(1 for r in results if not r.get("anomalies") and not r.get("error"))

    intro_color = "#c0392b" if n_alert > 0 else ("#f39c12" if n_watch > 0 else "#27ae60")
    intro_msg = (
        f"<b>{n_alert} alerts</b>, <b>{n_watch} watches</b>, "
        f"<b>{n_errors} errors</b>, <b>{n_clean}</b> accounts clean"
    )

    parts = [
        f'<div style="{_BASE_STYLE} max-width: 720px;">',
        f'<p style="{_BASE_STYLE} color: {intro_color};">{intro_msg}</p>',
    ]

    # Order: ALERTS first, then WATCH, then errors, then clean
    def severity_rank(r):
        ans = r.get("anomalies") or []
        if r.get("error"):
            return 1
        if any(a.severity == "ALERT" for a in ans):
            return 0
        if any(a.severity == "WATCH" for a in ans):
            return 2
        return 3

    sorted_results = sorted(results, key=lambda r: (severity_rank(r), r.get("account_name", "")))

    for r in sorted_results:
        name = r.get("account_name", "(unknown)")
        emoji = _account_status_emoji(r.get("anomalies") or [])
        if r.get("error"):
            emoji = "⚠️"

        parts.append(f'<h2 style="{_H2_STYLE}">{emoji} {name}</h2>')

        if r.get("error"):
            parts.append(
                f'<p style="{_BASE_STYLE} color: #c0392b;">Error: {r["error"]}</p>'
            )
            continue

        anomalies = r.get("anomalies") or []
        if not anomalies:
            today = r.get("today_metrics") or {}
            cost = today.get("cost", 0)
            conv = today.get("conversions", 0)
            parts.append(
                f'<p style="{_BASE_STYLE} color: #555;">'
                f'Binnen thresholds — kost €{cost:.0f}, {conv:.1f} conv vandaag.'
                f'</p>'
            )
            continue

        parts.append('<ul style="margin: 4px 0 0 0; padding-left: 20px;">')
        for a in anomalies:
            badge = _SEVERITY_BADGE.get(a.severity, a.severity)
            parts.append(f'<li style="{_LI_STYLE}">{badge} {a.message}</li>')
        parts.append("</ul>")

    parts.append(
        f'<p style="{_BASE_STYLE} color: #888; font-size: 12px; margin-top: 32px;">'
        f'Daily health check ran at {run_date.isoformat()} 08:00. '
        f'Thresholds: cost +50% ALERT / +25% WATCH, conv −50% ALERT / −25% WATCH, '
        f'CPC +30%, CTR −30%, impr −50%.'
        f'</p>'
    )
    parts.append("</div>")
    return "\n".join(parts)


def compose_plain_body(run_date: date, results: list[dict]) -> str:
    """Plain-text fallback for clients that don't render HTML."""
    n_alert = sum(1 for r in results for a in r.get("anomalies", []) if a.severity == "ALERT")
    n_watch = sum(1 for r in results for a in r.get("anomalies", []) if a.severity == "WATCH")
    lines = [
        f"Google Ads daily check — {run_date.isoformat()}",
        f"{n_alert} alerts, {n_watch} watches",
        "",
    ]

    def severity_rank(r):
        ans = r.get("anomalies") or []
        if r.get("error"):
            return 1
        if any(a.severity == "ALERT" for a in ans):
            return 0
        if any(a.severity == "WATCH" for a in ans):
            return 2
        return 3

    for r in sorted(results, key=lambda r: (severity_rank(r), r.get("account_name", ""))):
        name = r.get("account_name", "(unknown)")
        if r.get("error"):
            lines.append(f"## {name}  ERROR")
            lines.append(f"  {r['error']}")
            lines.append("")
            continue
        anomalies = r.get("anomalies") or []
        if not anomalies:
            lines.append(f"## {name}  OK")
            lines.append("")
            continue
        lines.append(f"## {name}")
        for a in anomalies:
            lines.append(f"  [{a.severity}] {a.message}")
        lines.append("")

    return "\n".join(lines)
