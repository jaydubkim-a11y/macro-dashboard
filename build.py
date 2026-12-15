"""Build docs/index.html from data/*.csv, config.toml and rmp.toml.

    python build.py             # write docs/index.html
    python build.py --backtest  # print how the warning rules behaved in past data

Numbers shown on the page are the FRED values; the only arithmetic is the
SOFR - IORB subtraction and unit conversion for display (raw value is printed
next to every converted one). Every threshold comes from config.toml.
"""
from __future__ import annotations

import csv
import html
import json
import sys
import tomllib
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
OUT = ROOT / "docs" / "index.html"
KST = timezone(timedelta(hours=9))
FRED_PAGE = "https://fred.stlouisfed.org/series/{sid}"

Obs = list[tuple[date, Decimal]]


# ── data ────────────────────────────────────────────────────────────────
def load(sid: str) -> Obs:
    """Non-blank observations of one series, oldest first."""
    with (DATA / f"{sid}.csv").open(encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh))[1:]
    return [(date.fromisoformat(d), Decimal(v)) for d, v in rows if v != ""]


# ── business-day calendar ───────────────────────────────────────────────
def easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (b - (b + 8) // 25 + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(year, month, day + 1)


def us_holidays(year: int) -> set[date]:
    """US federal holidays plus Good Friday. Used only to guess business days
    that have no data yet (the rest of the current month). [assumption]"""

    def nth(month: int, weekday: int, n: int) -> date:
        first = date(year, month, 1)
        return first + timedelta((weekday - first.weekday()) % 7 + 7 * (n - 1))

    def last_monday(month: int) -> date:
        d = date(year, month + 1, 1) - timedelta(1)
        return d - timedelta(d.weekday())

    def observed(d: date, friday_if_saturday: bool) -> date | None:
        if d.weekday() == 5:
            return d - timedelta(1) if friday_if_saturday else None
        if d.weekday() == 6:
            return d + timedelta(1)
        return d

    # Checked against SOFR publication days 2018-2026: when New Year's Day or
    # Veterans Day fell on a Saturday, the Friday before still had data
    # (2021-12-31, 2023-11-10); for July 4 and Christmas it did not.
    fixed = [
        (date(year, 1, 1), False), (date(year, 6, 19), True), (date(year, 7, 4), True),
        (date(year, 11, 11), False), (date(year, 12, 25), True),
    ]
    floating = [
        nth(1, 0, 3), nth(2, 0, 3), last_monday(5), nth(9, 0, 1),
        nth(10, 0, 2), nth(11, 3, 4), easter(year) - timedelta(2),
    ]
    return {o for d, fri in fixed if (o := observed(d, fri)) is not None} | set(floating)


def guessed_bdays(start: date, end: date) -> list[date]:
    """Weekdays in [start, end] that are not holidays."""
    holidays: set[date] = set()
    for y in range(start.year, end.year + 1):
        holidays |= us_holidays(y)
    days, d = [], start
    while d <= end:
        if d.weekday() < 5 and d not in holidays:
            days.append(d)
        d += timedelta(1)
    return days


def calendar(known: list[date]) -> list[date]:
    """Business days: the dates that actually have data, then guessed days
    through the end of the following month."""
    last = known[-1]
    y, m = (last.year, last.month + 2) if last.month <= 10 else (last.year + 1, last.month - 10)
    return known + guessed_bdays(last + timedelta(1), date(y, m, 1) - timedelta(1))


def month_end_window(bdays: list[date], n: int) -> set[date]:
    """Last business day of each month, the n business days before it and the n after it."""
    by_month: dict[tuple[int, int], list[date]] = {}
    for d in bdays:
        by_month.setdefault((d.year, d.month), []).append(d)
    window: set[date] = set()
    for days in by_month.values():
        window.update(days[-(n + 1):])
        window.update(days[:n])
    return window


def bdays_between(bdays: list[date], after: date, before: date) -> int:
    return sum(1 for d in bdays if after < d < before)


# ── rules ───────────────────────────────────────────────────────────────
def spread_series(sofr: Obs, iorb: Obs) -> Obs:
    rate = dict(iorb)
    return [(d, (v - rate[d]) * 100) for d, v in sofr if d in rate]


def spread_runs(spread: Obs, window: set[date], threshold: Decimal) -> list[tuple[date, Decimal, bool, int]]:
    """(date, bp, in month-end window, consecutive out-of-window days above threshold)."""
    out, run = [], 0
    for d, bp in spread:
        inside = d in window
        run = run + 1 if (not inside and bp > threshold) else 0
        out.append((d, bp, inside, run))
    return out


def evaluate(cfg: dict, series: dict[str, Obs]) -> dict:
    rules = cfg["rules"]
    known = sorted({d for sid in ("SOFR", "RPONTTLD") for d, _ in series[sid]})
    bdays = calendar(known)
    window = month_end_window(bdays, rules["month_end_window_bdays"])
    runs = spread_runs(
        spread_series(series["SOFR"], series["IORB"]), window, Decimal(str(rules["spread_threshold_bp"]))
    )
    srf_min = Decimal(str(rules["srf_min_usage_bn"]))
    srf = [(d, v, d in window, (d not in window) and v >= srf_min) for d, v in series["RPONTTLD"]]
    return {"bdays": bdays, "window": window, "runs": runs, "srf": srf}


# ── number formatting ───────────────────────────────────────────────────
def trim_num(x: Decimal, places: int) -> str:
    return f"{x:,.{places}f}"


def fmt_usd(value: Decimal, unit: str) -> str:
    """Display in 만/억/조 달러. unit: 'bn' (billions) or 'mn' (millions)."""
    eok = value * 10 if unit == "bn" else value / 100
    if eok == 0:
        return "0달러"
    if abs(eok) >= 10000:
        return f"{trim_num(eok / 10000, 2)}조 달러"
    if abs(eok) >= 100:
        return f"{trim_num(eok, 0)}억 달러"
    if abs(eok) >= 1:
        return f"{trim_num(eok, 1).removesuffix('.0')}억 달러"
    return f"{trim_num(eok * 10000, 0)}만 달러"


def fmt_bp(bp: Decimal) -> str:
    q = bp.quantize(Decimal(1)) if bp == bp.to_integral_value() else bp.normalize()
    return f"{'+' if q > 0 else ''}{q}bp".replace("-", "−")


def fmt_signed_usd(diff: Decimal, unit: str) -> str:
    if diff == 0:
        return "변동 없음"
    return ("+" if diff > 0 else "−") + fmt_usd(abs(diff), unit)


RAW_UNIT = {"bn": "십억 달러", "mn": "백만 달러", "percent": "%"}


def esc(s: object) -> str:
    return html.escape(str(s))


def md(d: date) -> str:
    return f"{d.month}/{d.day}"


# ── charts (inline SVG) ─────────────────────────────────────────────────
W, H, PAD = 320, 72, 6


def chart(points: list[tuple[date, Decimal, str]], *, bars: bool = False, zero: bool = False,
          bands: list[tuple[date, date]] | None = None, ref: Decimal | None = None,
          start: date, end: date, label: str) -> str:
    """Sparkline (line or bars) for points = (date, value, display text)."""
    if not points:
        return '<p class="empty">표시할 값이 없습니다.</p>'
    vals = [float(v) for _, v, _ in points]
    lo, hi = min(vals), max(vals)
    if zero or bars:
        lo, hi = min(lo, 0.0), max(hi, 0.0)
    if hi == lo:
        hi, lo = hi + 1, lo - 1
    span_days = max((end - start).days, 1)

    def x(d: date) -> float:
        return round(PAD + (d - start).days / span_days * (W - 2 * PAD), 1)

    def y(v: float) -> float:
        return round(H - PAD - (v - lo) / (hi - lo) * (H - 2 * PAD), 1)

    parts = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{esc(label)}">']
    for b0, b1 in bands or []:
        if b1 < start or b0 > end:
            continue
        x0, x1 = x(max(b0, start)) - 2, x(min(b1, end)) + 2
        parts.append(f'<rect class="band" x="{x0}" y="0" width="{round(x1 - x0, 1)}" height="{H}"/>')
    if zero or bars:
        parts.append(f'<line class="axis" x1="0" x2="{W}" y1="{y(0)}" y2="{y(0)}"/>')
    if ref is not None and lo <= float(ref) <= hi:
        parts.append(f'<line class="ref" x1="0" x2="{W}" y1="{y(float(ref))}" y2="{y(float(ref))}"/>')
    if bars:
        for d, v, _ in points:
            h = round(y(0) - y(float(v)), 1)
            if h > 0:
                parts.append(f'<rect class="bar" x="{x(d) - 1.5}" y="{y(float(v))}" width="3" height="{h}" rx="1"/>')
    else:
        path = " ".join(f"{x(d)},{y(float(v))}" for d, v, _ in points)
        parts.append(f'<polyline class="line" points="{path}"/>')
        ld, lv, _ = points[-1]
        parts.append(f'<circle class="dot" cx="{x(ld)}" cy="{y(float(lv))}" r="4"/>')
    parts.append(f'<line class="cur" x1="0" x2="0" y1="0" y2="{H}" visibility="hidden"/>')
    parts.append("</svg>")
    pts = json.dumps([[x(d), d.isoformat(), t] for d, _, t in points], ensure_ascii=False)
    return f'<div class="spark" data-pts="{esc(pts)}">{"".join(parts)}<p class="tip"></p></div>'


def window_bands(window: set[date], start: date, end: date) -> list[tuple[date, date]]:
    """Group consecutive window business days into (first, last) bands."""
    days = sorted(d for d in window if start - timedelta(7) <= d <= end + timedelta(7))
    bands: list[tuple[date, date]] = []
    for d in days:
        if bands and (d - bands[-1][1]).days <= 4:
            bands[-1] = (bands[-1][0], d)
        else:
            bands.append((d, d))
    return bands


def recent_table(rows: list[tuple[str, str]], head: tuple[str, str]) -> str:
    body = "".join(f"<tr><td>{esc(a)}</td><td>{esc(b)}</td></tr>" for a, b in rows)
    return (f'<details><summary>최근 값 {len(rows)}개 보기</summary><table><thead><tr><th>{esc(head[0])}</th>'
            f'<th>{esc(head[1])}</th></tr></thead><tbody>{body}</tbody></table></details>')


# ── cards ───────────────────────────────────────────────────────────────
def card_html(card: dict, value: str, sub: list[str], body: str, as_of: str, sources: list[tuple[str, str]],
              flag: str = "") -> str:
    links = " · ".join(f'<a href="{esc(u)}" rel="noopener">{esc(n)}</a>' for n, u in sources)
    subs = "".join(f"<p class=\"sub\">{s}</p>" for s in sub)
    return f"""
<section class="card">
  <header><h2>{esc(card['title'])}</h2><span class="nick">{esc(card['nickname'])}</span></header>
  <p class="value">{value}{flag}</p>
  {subs}
  {body}
  <p class="desc">{esc(card['desc'])}</p>
  <p class="meta">기준일 {esc(as_of)} · 출처 {links}</p>
</section>"""


def spread_card(card: dict, cfg: dict, ev: dict, start_days: int) -> tuple[str, dict]:
    rules = cfg["rules"]
    runs = ev["runs"]
    d, bp, inside, run = runs[-1]
    prev = runs[-2][1]
    need = rules["spread_consecutive_bdays"]
    level = 2 if run >= need else 0
    if run >= need:
        state = f"월말 창 밖에서 {rules['spread_threshold_bp']}bp 초과가 {run}영업일째 이어지고 있습니다."
    elif run > 0:
        state = f"월말 창 밖에서 {rules['spread_threshold_bp']}bp 초과 {run}영업일째입니다. {need}영업일이 되면 경고입니다."
    elif inside and bp > rules["spread_threshold_bp"]:
        state = "0bp를 넘었지만 월말 창 안이라 월말 효과로 봅니다."
    else:
        state = f"월말 창 밖에서 {rules['spread_threshold_bp']}bp를 넘은 날이 이어지고 있지 않습니다."
    start = d - timedelta(start_days)
    pts = [(x, v, fmt_bp(v) + (" (월말 창)" if w else "")) for x, v, w, _ in runs if x >= start]
    body = chart(pts, zero=True, bands=window_bands(ev["window"], start, d), start=start, end=d,
                 label=f"SOFR−IORB 스프레드 최근 {start_days}일")
    body += '<p class="legend">가로선 = 0bp · 회색 띠 = 월말 창(말일 전후 2영업일)</p>'
    body += recent_table([(x.isoformat(), fmt_bp(v) + (" · 월말 창" if w else "")) for x, v, w, _ in runs[-10:]][::-1],
                         ("날짜", "SOFR − IORB"))
    sofr, iorb = dict(ev["sofr"]), dict(ev["iorb"])
    sub = [f"전 영업일 대비 {fmt_bp(bp - prev)} · SOFR {sofr[d]}% − IORB {iorb[d]}%", esc(state)]
    out = card_html(card, fmt_bp(bp), sub, body, d.isoformat(),
                    [("FRED SOFR", FRED_PAGE.format(sid="SOFR")), ("FRED IORB", FRED_PAGE.format(sid="IORB"))])
    return out, {"level": level, "text": f"SOFR−IORB {fmt_bp(bp)} ({md(d)}). {state}", "date": d}


def srf_card(card: dict, cfg: dict, ev: dict, start_days: int) -> tuple[str, dict]:
    rules = cfg["rules"]
    d, v, inside, hit = ev["srf"][-1]
    prev = ev["srf"][-2][1]
    floor = fmt_usd(Decimal(str(rules["srf_min_usage_bn"])), "bn")
    if hit:
        state = f"월말 창 밖인데 사용액이 기준({floor}) 이상입니다."
    elif inside and v >= Decimal(str(rules["srf_min_usage_bn"])):
        state = f"사용액이 기준({floor}) 이상이지만 월말 창 안이라 월말 효과로 봅니다."
    else:
        state = f"사용액이 기준({floor}) 미만입니다."
    start = d - timedelta(start_days)
    pts = [(x, val, fmt_usd(val, "bn") + (" (월말 창)" if w else "")) for x, val, w, _ in ev["srf"] if x >= start]
    body = chart(pts, bars=True, bands=window_bands(ev["window"], start, d), start=start, end=d,
                 label=f"SRF 사용액 최근 {start_days}일")
    peak = max(pts, key=lambda p: p[1])
    body += f'<p class="legend">회색 띠 = 월말 창 · {start_days}일 최고 {esc(fmt_usd(peak[1], "bn"))} ({md(peak[0])})</p>'
    body += recent_table([(x.isoformat(), f"{val} · {fmt_usd(val, 'bn')}" + (" · 월말 창" if w else ""))
                          for x, val, w, _ in ev["srf"][-10:]][::-1], ("날짜", "원본(십억 달러) · 환산"))
    sub = [f"전 영업일 대비 {fmt_signed_usd(v - prev, 'bn')} · 원본 {v} (십억 달러)", esc(state)]
    out = card_html(card, fmt_usd(v, "bn"), sub, body, d.isoformat(),
                    [("FRED RPONTTLD", FRED_PAGE.format(sid="RPONTTLD"))])
    return out, {"level": 1 if hit else 0, "text": f"SRF 사용 {fmt_usd(v, 'bn')} ({md(d)}). {state}", "date": d}


def next_tax_date(cfg: dict, today: date) -> date:
    tax = cfg["tax_dates"]
    for year in (today.year, today.year + 1):
        for month in tax["months"]:
            d = date(year, month, tax["day"])
            while d.weekday() >= 5 or d in us_holidays(d.year):
                d += timedelta(1)
            if d >= today:
                return d
    raise ValueError("no tax date found")


def level_card(card: dict, cfg: dict, obs: Obs, start_days: int, today: date) -> str:
    rules, unit, sid = cfg["rules"], card["unit"], card["series"][0]
    weekly = card.get("freq") == "weekly"
    d, v = obs[-1]
    prev = obs[-2][1]
    sub = [f"{'전주' if weekly else '전 영업일'} 대비 {fmt_signed_usd(v - prev, unit)} · 원본 {v:,} ({RAW_UNIT[unit]})"]
    flag, ref = "", None
    if card.get("reference") == "reserves":
        ref = Decimal(rules["reserves_reference_mn"])
        gap = v - ref
        side = "많습니다" if gap >= 0 else "적습니다"
        sub.append(f"2019년 9월 레포 위기 때 수준({fmt_usd(ref, 'mn')})보다 {fmt_usd(abs(gap), 'mn')} {side}.")
    if card.get("reference") == "rrp" and v < Decimal(str(rules["rrp_depleted_bn"])):
        flag = '<span class="tag">완충재 소진 상태</span>'
        sub.append(f"잔액이 {fmt_usd(Decimal(str(rules['rrp_depleted_bn'])), 'bn')} 밑입니다. 충격을 대신 받아 줄 여력이 없습니다. 신호등 계산에는 넣지 않습니다.")
    if card.get("show_events"):
        nxt = next_tax_date(cfg, today)
        when = "오늘" if nxt == today else f"{(nxt - today).days}일 뒤"
        sub.append(f'다음 {esc(cfg["tax_dates"]["label"])}: {nxt.isoformat()} ({when}) · '
                   f'<a href="{esc(cfg["tax_dates"]["source"])}" rel="noopener">IRS 기준</a>')
    start = d - timedelta(start_days)
    pts = [(x, val, fmt_usd(val, unit)) for x, val in obs if x >= start]
    body = chart(pts, ref=ref, start=start, end=d, label=f"{card['title']} 최근 {start_days}일")
    lo, hi = min(pts, key=lambda p: p[1]), max(pts, key=lambda p: p[1])
    body += (f'<p class="legend">{start_days}일 범위 {esc(fmt_usd(lo[1], unit))} ({md(lo[0])}) ~ '
             f'{esc(fmt_usd(hi[1], unit))} ({md(hi[0])})</p>')
    body += recent_table([(x.isoformat(), f"{val:,} · {fmt_usd(val, unit)}") for x, val in obs[-10:]][::-1],
                         ("날짜", f"원본({RAW_UNIT[unit]}) · 환산"))
    return card_html(card, fmt_usd(v, unit), sub, body, d.isoformat(),
                     [(f"FRED {sid}", FRED_PAGE.format(sid=sid))], flag)


def rmp_card(card: dict, rmp: dict, today: date) -> str:
    sched = sorted(rmp["schedule"], key=lambda s: s["period_start"])
    cur = next((s for s in reversed(sched) if s["period_start"] <= today), sched[-1])
    i = sched.index(cur)
    prev = sched[i - 1] if i > 0 else None
    amount = Decimal(str(cur["rmp_bn"]))
    flag, sub = "", []
    if prev is not None:
        before = Decimal(str(prev["rmp_bn"]))
        if amount > before:
            flag = f'<span class="tag up">{"재개" if before == 0 else "증액"}</span>'
        was = "매입 없음" if before == 0 else fmt_usd(before, "bn")
        change = "변동 없음" if amount == before else f"{was} → {fmt_usd(amount, 'bn')}"
        sub.append(f"직전 기간({md(prev['period_start'])}~{md(prev['period_end'])}) 대비 {change}")
    sub.append(f"같은 기간 재투자 매입 약 {fmt_usd(Decimal(str(cur['reinvest_bn'])), 'bn')}")
    if today > cur["period_end"]:
        sub.append("<strong>이 기간은 끝났습니다. 뉴욕연은의 새 일정을 rmp.toml에 적어야 합니다.</strong>")
    rows = [(f"{s['period_start']} ~ {s['period_end']}",
             f"RMP {fmt_usd(Decimal(str(s['rmp_bn'])), 'bn')} · 재투자 {fmt_usd(Decimal(str(s['reinvest_bn'])), 'bn')}")
            for s in sched[::-1]]
    body = recent_table(rows, ("기간", "매입 예정액(약)"))
    value = f"약 {fmt_usd(amount, 'bn')}" if amount > 0 else "매입 없음"
    as_of = f"{cur['period_start']} ~ {cur['period_end']} (원문 확인 {cur['checked']})"
    return card_html(card, value, sub, body, as_of, [("뉴욕연은 일정표", rmp["source"])], flag)


# ── page ────────────────────────────────────────────────────────────────
LEVELS = [("ok", "●", "정상"), ("warn", "▲", "주의"), ("crit", "■", "경고")]

CSS = """
:root{color-scheme:light;--page:#f9f9f9;--surface:#fff;--ink:#191919;--ink2:#666;--grid:#e7e7e7;--axis:#c2c2c2;
--series:#257de0;--border:rgba(11,11,11,.10);--good:#0aac23;--warning:#fbb315;--critical:#dc3c3d;--band:rgba(11,11,11,.06)}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--page:#0b0b0b;--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;
--grid:#303030;--axis:#474747;--series:#338ced;--border:rgba(255,255,255,.10);--band:rgba(255,255,255,.08)}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:16px/1.55 system-ui,-apple-system,"Segoe UI","Apple SD Gothic Neo","Malgun Gothic",sans-serif;
-webkit-text-size-adjust:100%}
main{max-width:560px;margin:0 auto;padding:20px 14px 48px}
h1{font-size:20px;margin:0 0 2px}
.q{color:var(--ink2);margin:0 0 16px;font-size:14px}
.top,.card{background:var(--surface);border:1px solid var(--border);border-radius:14px;padding:16px;margin-bottom:12px}
.pill{display:inline-flex;align-items:center;gap:8px;font-size:22px;font-weight:700;border-radius:999px;padding:6px 16px 6px 12px;color:#fff}
.pill.ok{background:var(--good)}.pill.warn{background:var(--warning);color:#0b0b0b}.pill.crit{background:var(--critical)}
.reasons{margin:12px 0 0;padding:0;list-style:none;font-size:14px}
.reasons li{padding:6px 0;border-top:1px solid var(--grid)}
.reasons b{margin-right:6px}
.stamp{color:var(--ink2);font-size:13px;margin:12px 0 0}
.banner{background:var(--warning);color:#0b0b0b;border-radius:10px;padding:10px 12px;margin:0 0 12px;font-size:14px;font-weight:600}
.banner[hidden]{display:none}
h2{font-size:16px;margin:0}
.card header{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 8px}
.nick{color:var(--ink2);font-size:13px}
.value{font-size:30px;font-weight:650;margin:6px 0 2px;display:flex;flex-wrap:wrap;align-items:center;gap:8px;line-height:1.2}
.tag{font-size:12px;font-weight:600;border:1px solid var(--axis);border-radius:999px;padding:2px 10px;color:var(--ink)}
.tag.up::before{content:"▲ "}
.sub{margin:2px 0;font-size:14px;color:var(--ink2)}
.sub strong{color:var(--ink)}
.spark{margin-top:10px;touch-action:pan-y}
.spark svg{display:block;width:100%;height:auto;overflow:visible}
.line{fill:none;stroke:var(--series);stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.dot{fill:var(--series);stroke:var(--surface);stroke-width:2}
.bar{fill:var(--series)}
.axis{stroke:var(--axis);stroke-width:1}
.ref{stroke:var(--axis);stroke-width:1;stroke-dasharray:4 3}
.band{fill:var(--band)}
.cur{stroke:var(--ink2);stroke-width:1}
.tip{min-height:20px;margin:4px 0 0;font-size:13px;color:var(--ink);font-variant-numeric:tabular-nums}
.legend{margin:0;font-size:12px;color:var(--ink2)}
.desc{font-size:14px;margin:10px 0 6px}
.meta{font-size:12px;color:var(--ink2);margin:0}
a{color:inherit}
details{margin-top:8px;font-size:13px}
summary{cursor:pointer;color:var(--ink2);padding:6px 0}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:5px 4px;border-top:1px solid var(--grid);font-weight:400}
th{color:var(--ink2)}
.empty{color:var(--ink2);font-size:13px}
footer{color:var(--ink2);font-size:12px;margin-top:20px}
footer p{margin:6px 0}
"""

JS = """
(function(){
  var built = new Date(document.body.dataset.built), hours = (Date.now() - built) / 36e5;
  if (hours > 36) {
    var b = document.getElementById('old');
    b.textContent = '이 화면은 ' + Math.floor(hours / 24) + '일 전에 만들어졌습니다. 자동 갱신이 멈췄을 수 있습니다.';
    b.hidden = false;
  }
  document.querySelectorAll('.spark').forEach(function(el){
    var pts = JSON.parse(el.dataset.pts), svg = el.querySelector('svg'), cur = svg.querySelector('.cur'),
        tip = el.querySelector('.tip'), last = pts[pts.length - 1], rest = last[1] + ' · ' + last[2];
    tip.textContent = rest;
    function show(ev){
      var r = svg.getBoundingClientRect(), x = (ev.clientX - r.left) / r.width * %d, best = pts[0];
      pts.forEach(function(p){ if (Math.abs(p[0] - x) < Math.abs(best[0] - x)) best = p; });
      cur.setAttribute('x1', best[0]); cur.setAttribute('x2', best[0]); cur.setAttribute('visibility', 'visible');
      tip.textContent = best[1] + ' · ' + best[2];
    }
    function hide(){ cur.setAttribute('visibility', 'hidden'); tip.textContent = rest; }
    svg.addEventListener('pointermove', show); svg.addEventListener('pointerdown', show);
    svg.addEventListener('pointerleave', hide); svg.addEventListener('pointercancel', hide);
  });
})();
""" % W


def stale_notes(cfg: dict, series: dict[str, Obs], bdays: list[date], today: date) -> list[str]:
    rules, notes, seen = cfg["rules"], [], set()
    for card in cfg["cards"]:
        for sid in card.get("series", []):
            if sid in seen or sid == "IORB":
                continue
            seen.add(sid)
            last = series[sid][-1][0]
            if card.get("freq") == "weekly":
                late = (today - last).days > rules["stale_weekly_days"]
            else:
                late = bdays_between(bdays, last, today) > rules["stale_daily_bdays"]
            if late:
                notes.append(f"{sid} 마지막 값 {last.isoformat()}")
    return notes


def build(cfg: dict, rmp: dict, series: dict[str, Obs], now: datetime) -> str:
    today = now.astimezone(timezone.utc).date()
    ev = evaluate(cfg, series)
    ev["sofr"], ev["iorb"] = series["SOFR"], series["IORB"]
    days = cfg["sparkline_days"]
    cards, signals = [], []
    for card in cfg["cards"]:
        kind = card["kind"]
        if kind == "spread":
            out, sig = spread_card(card, cfg, ev, days)
            signals.append(sig)
        elif kind == "srf":
            out, sig = srf_card(card, cfg, ev, days)
            signals.append(sig)
        elif kind == "rmp":
            out = rmp_card(card, rmp, today)
        else:
            out = level_card(card, cfg, series[card["series"][0]], days, today)
        cards.append(out)

    level = max(s["level"] for s in signals)
    cls, icon, name = LEVELS[level]
    reasons = "".join(
        f"<li><b>{LEVELS[s['level']][1]} {LEVELS[s['level']][2]}</b>{esc(s['text'])}</li>" for s in signals
    )
    stale = stale_notes(cfg, series, ev["bdays"], today)
    stale_html = (f'<p class="banner">데이터 지연 — {esc(" / ".join(stale))}</p>' if stale else "")
    as_of = min(s["date"] for s in signals)
    kst = now.astimezone(KST)
    r = cfg["rules"]
    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex">
<title>매크로 대시보드 — 달러 유동성 배관</title>
<style>{CSS}</style>
</head>
<body data-built="{kst.isoformat(timespec='seconds')}">
<main>
<h1>매크로 대시보드 · 달러 유동성 배관</h1>
<p class="q">지금 미국 단기자금시장에 돈이 모자란가?</p>
<p class="banner" id="old" hidden></p>
{stale_html}
<section class="top">
  <span class="pill {cls}"><span aria-hidden="true">{icon}</span>{name}</span>
  <ul class="reasons">{reasons}</ul>
  <p class="stamp">갱신 {kst:%Y-%m-%d %H:%M} KST · 데이터 기준일 {as_of.isoformat()} (미국 날짜)</p>
</section>
{''.join(cards)}
<footer>
<p>신호등은 SOFR−IORB 스프레드와 SRF 사용액 두 가지로만 정합니다. 경고: 월말 창 밖에서 스프레드가 {r['spread_threshold_bp']}bp를 넘는 날이 {r['spread_consecutive_bdays']}영업일 이어질 때. 주의: 월말 창 밖에서 SRF 사용액이 {esc(fmt_usd(Decimal(str(r['srf_min_usage_bn'])), 'bn'))} 이상일 때. 월말 창은 그 달 마지막 영업일과 앞뒤 {r['month_end_window_bdays']}영업일입니다.</p>
<p>이 기준은 검증되지 않은 가정입니다. 투자 권유가 아니며 사고파는 신호로 쓰지 않습니다.</p>
<p>수치는 FRED(세인트루이스 연준)와 뉴욕연은 공개 자료를 그대로 옮긴 것입니다. 억·조 단위 환산값 옆에 원본 값을 함께 적었습니다. SOFR은 거래일 다음 영업일에 발표되어 하루 늦습니다.</p>
</footer>
</main>
<script>{JS}</script>
</body>
</html>
"""


# ── backtest ────────────────────────────────────────────────────────────
def backtest(cfg: dict, series: dict[str, Obs]) -> None:
    rules = cfg["rules"]
    ev = evaluate(cfg, series)
    need = rules["spread_consecutive_bdays"]
    runs = ev["runs"]
    print(f"[스프레드] 자료 {runs[0][0]} ~ {runs[-1][0]}, {len(runs)}영업일")
    print(f"규칙: 월말 창 밖 {rules['spread_threshold_bp']}bp 초과 {need}영업일 연속 = 경고\n")
    print("연도  영업일  경고일  비율   월말창밖>0bp  월말창안>0bp")
    for year in sorted({d.year for d, *_ in runs}):
        ys = [r for r in runs if r[0].year == year]
        warn = sum(1 for r in ys if r[3] >= need)
        out_pos = sum(1 for r in ys if not r[2] and r[1] > 0)
        in_pos = sum(1 for r in ys if r[2] and r[1] > 0)
        print(f"{year}  {len(ys):5d}  {warn:5d}  {warn / len(ys):5.0%}  {out_pos:10d}  {in_pos:10d}")
    print("\n경고 구간(2025-01 이후): 시작 ~ 끝, 영업일 수, 최고 bp")
    start = None
    for i, (d, bp, _, run) in enumerate(runs):
        if run == 1:
            start, peak = d, bp
        if run >= 1:
            peak = max(peak, bp)
        ended = run >= need and (i == len(runs) - 1 or runs[i + 1][3] == 0)
        if ended and d >= date(2025, 1, 1):
            print(f"  {start} ~ {d}  {run:3d}일  최고 {fmt_bp(peak)}")
    print("\n10bp 이상이었던 날(2025-01 이후)과 분류")
    for d, bp, inside, run in runs:
        if d >= date(2025, 1, 1) and bp >= 10:
            tag = "월말 효과(창 안)" if inside else f"창 밖, 연속 {run}일째" + (" → 경고" if run >= need else "")
            print(f"  {d}  {fmt_bp(bp):>6}  {tag}")
    print("\n[SRF] 월말 창 밖 사용일 수")
    print("연도  영업일  >0   >=기준  (기준 = srf_min_usage_bn)")
    for year in sorted({d.year for d, *_ in ev["srf"] if d.year >= 2021}):
        ys = [s for s in ev["srf"] if s[0].year == year]
        any_use = sum(1 for s in ys if not s[2] and s[1] > 0)
        print(f"{year}  {len(ys):5d}  {any_use:4d}  {sum(1 for s in ys if s[3]):5d}")
    known = sorted({d for sid in ("SOFR", "RPONTTLD") for d, _ in series[sid]})
    guess = set(guessed_bdays(known[0], known[-1]))
    print(f"\n[영업일 추정 검증] 실제 {len(known)}일 / 추정에만 있음 {sorted(guess - set(known))[-5:]} "
          f"({len(guess - set(known))}건) / 실제에만 있음 {len(set(known) - guess)}건")


def main() -> None:
    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    rmp = tomllib.loads((ROOT / "rmp.toml").read_text(encoding="utf-8"))
    ids = {sid for card in cfg["cards"] for sid in card.get("series", [])}
    series = {sid: load(sid) for sid in sorted(ids)}
    if "--backtest" in sys.argv:
        backtest(cfg, series)
        return
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(build(cfg, rmp, series, datetime.now(timezone.utc)), encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
