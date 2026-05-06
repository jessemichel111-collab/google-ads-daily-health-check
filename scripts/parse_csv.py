"""Parse a Google Ads daily-metrics CSV export into a normalized metrics dict.

Handles:
  - UTF-16 LE/BE BOM, UTF-8 BOM, plain UTF-8
  - Tab vs comma delimiter auto-detection
  - Google Ads header rows (report title + date range) — skipped
  - "Total:" trailing rows — skipped
  - Multi-language column names (NL/EN at minimum)
  - European number formats (1.234,56 → 1234.56)

Output: a dict with keys cost, conversions, clicks, impressions, conv_value (all float).
For an account-level daily report there will be 1 data row; this function aggregates
in case the report is at campaign level and has multiple rows.
"""
import csv
import re
from pathlib import Path


# Header alias sets — value seen anywhere in the header (case-insensitive substring) wins
COL_ALIASES = {
    "cost":         ["cost", "kosten", "uitgaven", "spend"],
    "conversions":  ["conversions", "conversies", "conv."],
    "clicks":       ["clicks", "klikken", "interactions", "interaction"],
    "impressions":  ["impressions", "impr.", "impr", "vertoningen"],
    "conv_value":   ["conv. value", "conversion value", "conversiewaarde", "conv value"],
}

# Account-name column aliases (used for MCC reports that group by account)
ACCOUNT_COL_ALIASES = ["account name", "account", "klant", "customer name", "customer", "client"]


def _detect_encoding(path: str | Path) -> str:
    """Sniff BOM to pick encoding. Falls back to utf-8."""
    raw = open(path, "rb").read(4)
    if raw[:2] == b"\xff\xfe" or raw[:2] == b"\xfe\xff":
        return "utf-16"
    if raw[:3] == b"\xef\xbb\xbf":
        return "utf-8-sig"
    return "utf-8"


def _detect_delimiter(line: str) -> str:
    """Tab vs comma — pick whichever has more occurrences in the header line."""
    return "\t" if line.count("\t") > line.count(",") else ","


def _parse_number(val: str) -> float:
    """Parse a number from Google Ads format. Handles '1,234', '1.234,56', '€1,23', quoted values."""
    if val is None:
        return 0.0
    s = str(val).strip().strip('"').replace(" ", " ").replace(" ", "")
    s = re.sub(r"[€$£¥]", "", s)  # currency symbols
    s = re.sub(r"[<>%]", "", s)   # impr-share annotations like "<10%"
    if not s or s == "--":
        return 0.0
    if "," in s and "." in s:
        # Determine which is decimal — the rightmost
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        # "1,234" (US thousands) vs "1,23" (EU decimal) — heuristic on parts length
        if len(parts) == 2 and len(parts[1]) == 3:
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def _find_column(headers: list[str], aliases: list[str]) -> int:
    """Return 0-based index of first header matching any alias (case-insensitive substring). -1 if none."""
    for i, h in enumerate(headers):
        if not h:
            continue
        h_lower = str(h).lower()
        if any(a.lower() in h_lower for a in aliases):
            return i
    return -1


def _parse_csv_to_rows(csv_path: str | Path) -> tuple[list[str], list[list[str]]]:
    """
    Internal: returns (headers, data_rows). Handles encoding/delimiter/preamble/totals.
    """
    encoding = _detect_encoding(csv_path)
    with open(csv_path, encoding=encoding) as f:
        lines = f.readlines()
    if not lines:
        return [], []

    # Find header row — first line with a recognized metric column AND a separator
    header_idx = 0
    for i, line in enumerate(lines[:8]):
        low = line.lower()
        has_sep = ("\t" in line) or (line.count(",") >= 2)
        if has_sep and any(
            any(a.lower() in low for a in aliases)
            for aliases in COL_ALIASES.values()
        ):
            header_idx = i
            break

    delimiter = _detect_delimiter(lines[header_idx])
    relevant = lines[header_idx:]
    reader = csv.reader(relevant, delimiter=delimiter)

    rows = []
    for row in reader:
        # Skip blank rows and Total: rows
        if not row or not any(c.strip() for c in row):
            continue
        if row and row[0].strip().lower().startswith("total"):
            continue
        rows.append(row)

    if len(rows) < 2:
        return [], []

    return rows[0], rows[1:]


def parse_metrics_csv(csv_path: str | Path) -> dict:
    """
    Parse Google Ads daily report CSV into aggregated metrics (single-account).

    Returns: {"cost": float, "conversions": float, "clicks": float,
              "impressions": float, "conv_value": float, "rows": int}

    Use this for single-account reports. For MCC reports with multiple accounts,
    use parse_metrics_by_account() instead.
    """
    headers, data = _parse_csv_to_rows(csv_path)
    if not headers:
        return {"cost": 0, "conversions": 0, "clicks": 0, "impressions": 0, "conv_value": 0, "rows": 0}

    col_idx = {key: _find_column(headers, aliases) for key, aliases in COL_ALIASES.items()}

    totals = {k: 0.0 for k in COL_ALIASES}
    for row in data:
        for key, idx in col_idx.items():
            if 0 <= idx < len(row):
                totals[key] += _parse_number(row[idx])

    totals["rows"] = len(data)
    return totals


def parse_metrics_by_account(csv_path: str | Path) -> dict[str, dict]:
    """
    Parse an MCC-level Google Ads CSV that contains multiple accounts.

    Groups rows by the "Account name" column (or alias). Returns:
      {
        "Ewals Cargo Care": {"cost": ..., "conversions": ..., "rows": N},
        "Smartgyro": {"cost": ..., ...},
        ...
      }

    Returns empty dict if the CSV doesn't have an Account column (caller should
    fall back to parse_metrics_csv() if you expected single-account).
    """
    headers, data = _parse_csv_to_rows(csv_path)
    if not headers:
        return {}

    account_col = _find_column(headers, ACCOUNT_COL_ALIASES)
    if account_col < 0:
        return {}

    col_idx = {key: _find_column(headers, aliases) for key, aliases in COL_ALIASES.items()}

    by_account: dict[str, dict] = {}
    for row in data:
        if account_col >= len(row):
            continue
        account_name = str(row[account_col]).strip()
        if not account_name:
            continue
        if account_name not in by_account:
            by_account[account_name] = {k: 0.0 for k in COL_ALIASES}
            by_account[account_name]["rows"] = 0
        for key, idx in col_idx.items():
            if 0 <= idx < len(row):
                by_account[account_name][key] += _parse_number(row[idx])
        by_account[account_name]["rows"] += 1

    return by_account
