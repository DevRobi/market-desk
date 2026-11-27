"""End-of-day report: one self-contained HTML file (email-safe, no JS) + Excel."""
from __future__ import annotations

import math
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from jinja2 import Environment, FileSystemLoader, select_autoescape

from .checks import CheckResult, overall_status

TEMPLATES = Path(__file__).parent / "templates"


def _nan(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v)) or (not isinstance(v, (list, str)) and pd.isna(v))


def fmt_change(v, unit: str = "price") -> str:
    if _nan(v):
        return "–"
    if unit == "yield":
        return "0 bp" if round(v) == 0 else f"{v:+.0f} bp"
    return "0.0%" if abs(v) < 0.0005 else f"{v:+.1%}"


def fmt_level(v, unit: str = "price") -> str:
    if _nan(v):
        return "–"
    if unit == "yield":
        return f"{v:.2f}%"
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    if abs(v) >= 10:
        return f"{v:,.2f}"
    return f"{v:,.4f}"


def fmt_usd(v, signed: bool = False) -> str:
    if _nan(v):
        return "–"
    return f"{v:+,.0f}" if signed else f"{v:,.0f}"


def tone(v) -> str:
    if _nan(v) or v == 0:
        return "flat"
    return "up" if v > 0 else "down"


def sparkline_svg(values, width: int = 96, height: int = 24) -> str:
    vals = [v for v in (values or []) if not _nan(v)]
    if len(vals) < 2:
        return ""
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    step = (width - 2) / (len(vals) - 1)
    pts = " ".join(f"{1 + i * step:.1f},{height - 2 - (v - lo) / span * (height - 4):.1f}" for i, v in enumerate(vals))
    end_x, end_y = pts.split(" ")[-1].split(",")
    return (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="3-month trend">'
        f'<polyline points="{pts}" fill="none" stroke="#64748b" stroke-width="1.5" stroke-linejoin="round"/>'
        f'<circle cx="{end_x}" cy="{end_y}" r="2" fill="#1e293b"/></svg>'
    )


def range_bar(pos) -> str:
    if _nan(pos):
        return ""
    pct = max(0.0, min(1.0, float(pos))) * 100
    return (
        f'<div class="range" title="{pct:.0f}% of 52-week range"><div class="range-dot" style="left:{pct:.0f}%"></div></div>'
    )


def build_context(snap: pd.DataFrame, pos: pd.DataFrame, totals: dict, checks: list[CheckResult],
                  ingest: pd.DataFrame, as_of: date, unusual: pd.DataFrame) -> dict:
    groups = []
    visible = snap[~snap["group"].isin(["FX (conversion)", "Macro catalog"])]
    first = ["Holdings", "Watchlist"]
    order = [g for g in first if g in set(visible["group"])] + [
        g for g in dict.fromkeys(visible["group"]) if g not in first]
    order.sort(key=lambda g: visible.loc[visible["group"] == g, "section"].iloc[0] == "macro")  # stable: equity first
    for gname in order:
        g = visible[visible["group"] == gname]
        rows = []
        for r in g.to_dict("records"):
            u = r["unit"]
            rows.append({
                "name": r["name"], "symbol": r["symbol"], "last": fmt_level(r.get("last"), u),
                "date": r["last_date"].date().isoformat() if not _nan(r.get("last_date")) else "–",
                **{k: fmt_change(r.get(f"chg_{k}"), u) for k in ("1d", "1w", "1m", "ytd")},
                **{f"t_{k}": tone(r.get(f"chg_{k}")) for k in ("1d", "1w", "1m", "ytd")},
                "spark": sparkline_svg(r.get("spark")), "range": range_bar(r.get("range_pos")),
            })
        groups.append({"name": gname, "rows": rows, "section": g["section"].iloc[0]})

    positions = []
    for r in (pos.to_dict("records") if not pos.empty else []):
        positions.append({
            "name": r["name"], "symbol": r["symbol"], "currency": r["currency"], "qty": f"{r['quantity']:,.0f}",
            "last": fmt_level(r["last"]), "day": fmt_change(r["day_chg"]), "t_day": tone(r["day_chg"]),
            "day_usd": fmt_usd(r["day_pnl_usd"], True), "mv": fmt_usd(r["mv_usd"]),
            "weight": "–" if _nan(r["weight"]) else f"{r['weight']:.1%}",
            "ret": fmt_change(r["return_local"]), "t_ret": tone(r["return_local"]),
            "unreal": fmt_usd(r["unrealized_usd"], True),
        })

    unusual = unusual[unusual["section"] == "equity"] if "section" in unusual else unusual
    movers = [
        {"name": r["name"], "symbol": r["symbol"], "chg": fmt_change(r["chg_1d"], r["unit"]),
         "t": tone(r["chg_1d"]), "z": f"{r['z_1d']:+.1f}σ"}
        for r in unusual.to_dict("records")
    ]
    counts = {s: sum(1 for c in checks if c.severity == s) for s in ("FAIL", "WARN", "PASS")}
    ing = ingest.head(5).to_dict("records") if not ingest.empty else []
    return {
        "as_of": as_of.isoformat(), "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "status": overall_status(checks), "counts": counts,
        "checks": [c.__dict__ for c in checks], "groups": groups, "positions": positions,
        "totals": {
            "mv": fmt_usd(totals.get("mv_usd")), "day": fmt_usd(totals.get("day_pnl_usd"), True),
            "day_pct": fmt_change(totals.get("day_chg")), "t_day": tone(totals.get("day_chg")),
            "unreal": fmt_usd(totals.get("unrealized_usd"), True),
            "ret": fmt_change(totals.get("return_on_cost")), "t_ret": tone(totals.get("return_on_cost")),
        } if totals else None,
        "movers": movers, "ingest": ing,
    }


def render_html(context: dict, out: Path) -> Path:
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html"]))
    env.filters["safe_svg"] = lambda s: s  # sparkline/range markup is generated here, not user input
    html = env.get_template("eod_report.html").render(**context)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out


def write_excel(snap: pd.DataFrame, pos: pd.DataFrame, checks: list[CheckResult], out: Path) -> Path:
    """Analyst-friendly workbook: raw numbers (not strings) so formulas still work."""
    out.parent.mkdir(parents=True, exist_ok=True)
    cols = ["group", "name", "symbol", "unit", "last_date", "last", "chg_1d", "chg_1w", "chg_1m", "chg_ytd",
            "chg_1y", "hi_52w", "lo_52w", "range_pos", "vol_20d", "z_1d"]
    market = snap[[c for c in cols if c in snap.columns]].copy()
    if "last_date" in market:
        market["last_date"] = pd.to_datetime(market["last_date"]).dt.date
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        market.to_excel(xw, sheet_name="Markets", index=False)
        if not pos.empty:
            pos.to_excel(xw, sheet_name="Positions", index=False)
        pd.DataFrame([c.__dict__ for c in checks]).to_excel(xw, sheet_name="Data checks", index=False)
        for ws in xw.book.worksheets:
            ws.freeze_panes = "A2"
            for col in ws.columns:
                width = max(len(str(c.value)) if c.value is not None else 0 for c in col)
                ws.column_dimensions[col[0].column_letter].width = min(max(10, width + 2), 60)
        notes = xw.book.create_sheet("Notes")
        notes.append(["Changes for unit=yield are in basis points; all other changes are fractions (0.01 = 1%)."])
        notes.append(["Position cost is converted at today's FX, so unrealized P&L excludes FX moves since entry."])
    return out
