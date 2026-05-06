"""Threshold-based anomaly detection for Google Ads daily metrics.

Pure logic, no I/O. Importable for testing.

Default thresholds:
  - Cost spike   : +50% (ALERT) / +25% (WATCH) vs 7d-avg
  - Conv drop    : -50% (ALERT) / -25% (WATCH) vs 7d-avg
  - Zero conv    : 0 today AND 7d-avg >= 0.5/day → ALERT (broken tracking?)
  - Conv value   : -70% drop while count stable → WATCH
  - CPC spike    : +30% vs 7d-avg → WATCH
  - CTR drop     : -30% vs 7d-avg → WATCH
  - Impr drop    : -50% vs 7d-avg → WATCH

A row with insufficient history (<3 historical snapshots) gets a single
"first-runs" notice and otherwise no anomalies — comparison would be noisy.
"""
from dataclasses import dataclass
from typing import Optional


# ── Default thresholds (tunable per-account via accounts.json overrides) ──────
DEFAULT_THRESHOLDS = {
    "cost_alert_pct":        0.50,   # +50% vs 7d → ALERT
    "cost_watch_pct":        0.25,   # +25% vs 7d → WATCH
    "conv_alert_pct":       -0.50,   # -50% vs 7d → ALERT
    "conv_watch_pct":       -0.25,   # -25% vs 7d → WATCH
    "conv_value_drop_pct":  -0.70,   # -70% conv-value while conv-count stable
    "cpc_watch_pct":         0.30,   # +30% vs 7d → WATCH
    "ctr_watch_pct":        -0.30,   # -30% vs 7d → WATCH
    "impr_watch_pct":       -0.50,   # -50% vs 7d → WATCH
    "zero_conv_min_avg":     0.5,    # only flag zero-conv if 7d-avg >= 0.5/day
    "min_history_days":      3,      # need at least 3 days of history to flag anomalies
    "min_cost_for_compare":  5.0,    # accounts spending <€5/day get fewer flags (noise floor)
}


@dataclass
class Anomaly:
    """A single anomaly detected on a metric for one account."""
    metric: str          # "cost", "conversions", "cpc", "ctr", "impressions", "conv_value", "zero_conv"
    severity: str        # "ALERT" or "WATCH"
    today_value: float
    avg_value: float
    pct_change: Optional[float]   # signed fraction (0.5 = +50%) ; None for zero-conv special case
    message: str         # short human-readable description


def _pct_change(today: float, avg: float) -> Optional[float]:
    """Signed % change today vs avg. Returns None if avg==0 (would be div-by-zero)."""
    if avg == 0:
        return None
    return (today - avg) / avg


def evaluate_account(today: dict, history: list[dict],
                     thresholds: Optional[dict] = None) -> list[Anomaly]:
    """
    Compare today's metrics vs the rolling average of `history` (list of past
    daily snapshots). Returns a list of Anomaly objects, possibly empty.

    `today` and each entry in `history` should have at minimum:
      - cost (float)
      - conversions (float)
      - clicks (int)
      - impressions (int)
      - conv_value (float, optional, default 0)

    Derived metrics (CPC, CTR) are computed inside this function — don't pre-compute.
    """
    t = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    out: list[Anomaly] = []

    # Need history to compare
    if len(history) < t["min_history_days"]:
        # Skip — not enough data for stable averages
        return out

    # Compute 7d averages
    n = len(history)
    avg_cost = sum(h.get("cost", 0) for h in history) / n
    avg_conv = sum(h.get("conversions", 0) for h in history) / n
    avg_clicks = sum(h.get("clicks", 0) for h in history) / n
    avg_impr = sum(h.get("impressions", 0) for h in history) / n
    avg_cv = sum(h.get("conv_value", 0) for h in history) / n

    today_cost = today.get("cost", 0)
    today_conv = today.get("conversions", 0)
    today_clicks = today.get("clicks", 0)
    today_impr = today.get("impressions", 0)
    today_cv = today.get("conv_value", 0)

    # Skip if account spends too little (noise floor — small accounts have wild day-to-day variance)
    if avg_cost < t["min_cost_for_compare"] and today_cost < t["min_cost_for_compare"]:
        return out

    # ── Cost ───────────────────────────────────────────────────────────────
    cost_pct = _pct_change(today_cost, avg_cost)
    if cost_pct is not None:
        if cost_pct >= t["cost_alert_pct"]:
            out.append(Anomaly(
                metric="cost", severity="ALERT",
                today_value=today_cost, avg_value=avg_cost, pct_change=cost_pct,
                message=f"Kost €{today_cost:.0f} ({_fmt_pct(cost_pct)} vs 7d-avg €{avg_cost:.0f})",
            ))
        elif cost_pct >= t["cost_watch_pct"]:
            out.append(Anomaly(
                metric="cost", severity="WATCH",
                today_value=today_cost, avg_value=avg_cost, pct_change=cost_pct,
                message=f"Kost €{today_cost:.0f} ({_fmt_pct(cost_pct)} vs 7d-avg €{avg_cost:.0f})",
            ))

    # ── Conversions ────────────────────────────────────────────────────────
    # Zero-conv special case: today=0 but history shows ≥0.5/day avg
    if today_conv == 0 and avg_conv >= t["zero_conv_min_avg"]:
        out.append(Anomaly(
            metric="zero_conv", severity="ALERT",
            today_value=0, avg_value=avg_conv, pct_change=None,
            message=f"0 conversies vandaag (7d-avg {avg_conv:.1f}/dag) — tracking check?",
        ))
    else:
        conv_pct = _pct_change(today_conv, avg_conv)
        if conv_pct is not None:
            if conv_pct <= t["conv_alert_pct"]:
                out.append(Anomaly(
                    metric="conversions", severity="ALERT",
                    today_value=today_conv, avg_value=avg_conv, pct_change=conv_pct,
                    message=f"Conversies {today_conv:.1f} ({_fmt_pct(conv_pct)} vs 7d-avg {avg_conv:.1f})",
                ))
            elif conv_pct <= t["conv_watch_pct"]:
                out.append(Anomaly(
                    metric="conversions", severity="WATCH",
                    today_value=today_conv, avg_value=avg_conv, pct_change=conv_pct,
                    message=f"Conversies {today_conv:.1f} ({_fmt_pct(conv_pct)} vs 7d-avg {avg_conv:.1f})",
                ))

    # ── Conv value (only flag if conv-count is stable but value crashed) ──
    if avg_cv > 0 and today_conv > 0 and avg_conv > 0:
        cv_pct = _pct_change(today_cv, avg_cv)
        # Conv count is "stable" if within ±25% of avg
        conv_count_pct = _pct_change(today_conv, avg_conv) or 0
        is_count_stable = abs(conv_count_pct) < 0.25
        if cv_pct is not None and cv_pct <= t["conv_value_drop_pct"] and is_count_stable:
            out.append(Anomaly(
                metric="conv_value", severity="WATCH",
                today_value=today_cv, avg_value=avg_cv, pct_change=cv_pct,
                message=f"Conv-value €{today_cv:.0f} ({_fmt_pct(cv_pct)} vs 7d-avg €{avg_cv:.0f}, conv-count stabiel) — value tracking issue?",
            ))

    # ── CPC ────────────────────────────────────────────────────────────────
    today_cpc = (today_cost / today_clicks) if today_clicks > 0 else 0
    avg_cpc = (avg_cost / avg_clicks) if avg_clicks > 0 else 0
    cpc_pct = _pct_change(today_cpc, avg_cpc)
    if cpc_pct is not None and cpc_pct >= t["cpc_watch_pct"]:
        out.append(Anomaly(
            metric="cpc", severity="WATCH",
            today_value=today_cpc, avg_value=avg_cpc, pct_change=cpc_pct,
            message=f"CPC €{today_cpc:.2f} ({_fmt_pct(cpc_pct)} vs 7d-avg €{avg_cpc:.2f})",
        ))

    # ── CTR ────────────────────────────────────────────────────────────────
    today_ctr = (today_clicks / today_impr) if today_impr > 0 else 0
    avg_ctr = (avg_clicks / avg_impr) if avg_impr > 0 else 0
    ctr_pct = _pct_change(today_ctr, avg_ctr)
    if ctr_pct is not None and ctr_pct <= t["ctr_watch_pct"]:
        out.append(Anomaly(
            metric="ctr", severity="WATCH",
            today_value=today_ctr, avg_value=avg_ctr, pct_change=ctr_pct,
            message=f"CTR {today_ctr*100:.2f}% ({_fmt_pct(ctr_pct)} vs 7d-avg {avg_ctr*100:.2f}%)",
        ))

    # ── Impressions ───────────────────────────────────────────────────────
    impr_pct = _pct_change(today_impr, avg_impr)
    if impr_pct is not None and impr_pct <= t["impr_watch_pct"]:
        out.append(Anomaly(
            metric="impressions", severity="WATCH",
            today_value=today_impr, avg_value=avg_impr, pct_change=impr_pct,
            message=f"Impressies {today_impr:.0f} ({_fmt_pct(impr_pct)} vs 7d-avg {avg_impr:.0f})",
        ))

    return out


def _fmt_pct(pct: float) -> str:
    """Format signed fraction as +X% / -X% with no decimal."""
    return f"{pct*100:+.0f}%"
