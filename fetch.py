"""Download the FRED series listed in config.toml into data/<ID>.csv.

Values are copied as the strings FRED returns: no arithmetic, no interpolation.
Blank cells (market holidays) stay blank. One bundled request is sent for all
series; FRED answers a multi-series request with a zip of CSV files grouped by
frequency, and a single-series request with a plain CSV. Both shapes are handled.
"""
from __future__ import annotations

import csv
import io
import sys
import time
import tomllib
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={ids}"
BLANK = {"", "."}


def series_ids(cfg: dict) -> list[str]:
    ids: list[str] = []
    for card in cfg["cards"]:
        for sid in card.get("series", []):
            if sid not in ids:
                ids.append(sid)
    return ids


def download(ids: list[str], attempts: int = 3) -> bytes:
    # Keep Python's default User-Agent. FRED left a custom one ("macro-dashboard")
    # hanging until timeout on 2026-12-15, while the default was answered.
    url = URL.format(ids=",".join(ids))
    last: Exception | None = None
    for i in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=120) as resp:
                return resp.read()
        except Exception as exc:  # network errors are retried, then reported
            last = exc
            if i < attempts - 1:
                time.sleep(20)
    raise SystemExit(f"FRED download failed after {attempts} attempts: {last}")


def csv_texts(payload: bytes) -> list[str]:
    if payload[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            return [
                zf.read(name).decode("utf-8-sig")
                for name in zf.namelist()
                if name.lower().endswith(".csv")
            ]
    return [payload.decode("utf-8-sig")]


def parse(payload: bytes) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {}
    for text in csv_texts(payload):
        rows = list(csv.reader(io.StringIO(text)))
        if not rows or rows[0][0] != "observation_date":
            raise SystemExit(f"Unexpected FRED response: {text[:120]!r}")
        for col, sid in enumerate(rows[0][1:], start=1):
            out[sid] = [
                (r[0], "" if r[col].strip() in BLANK else r[col].strip())
                for r in rows[1:]
                if len(r) > col
            ]
    return out


def trim(rows: list[tuple[str, str]], start: str) -> list[tuple[str, str]]:
    """Keep rows from `start`, then drop blank rows before the first and after the last value."""
    rows = [r for r in rows if r[0] >= start]
    filled = [i for i, r in enumerate(rows) if r[1] != ""]
    return rows[filled[0] : filled[-1] + 1] if filled else []


def last_date(path: Path) -> str:
    if not path.exists():
        return ""
    with path.open(encoding="utf-8", newline="") as fh:
        dates = [r[0] for r in csv.reader(fh)][1:]
    return dates[-1] if dates else ""


def main() -> None:
    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    ids = series_ids(cfg)
    parsed = parse(download(ids))

    cleaned: dict[str, list[tuple[str, str]]] = {}
    for sid in ids:
        if sid not in parsed:
            raise SystemExit(f"{sid}: missing from the FRED response")
        rows = trim(parsed[sid], cfg["start_date"])
        if not rows:
            raise SystemExit(f"{sid}: no values on or after {cfg['start_date']}")
        old = last_date(DATA / f"{sid}.csv")
        if old and rows[-1][0] < old:
            raise SystemExit(f"{sid}: FRED ends {rows[-1][0]}, older than saved {old}")
        cleaned[sid] = rows

    # Write only after every series has passed the checks above.
    DATA.mkdir(exist_ok=True)
    for sid, rows in cleaned.items():
        with (DATA / f"{sid}.csv").open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh, lineterminator="\n")
            writer.writerow(["observation_date", "value"])
            writer.writerows(rows)
        blanks = sum(1 for r in rows if r[1] == "")
        print(f"{sid}: {len(rows)} rows, {blanks} blank, {rows[0][0]} ~ {rows[-1][0]}")


if __name__ == "__main__":
    sys.exit(main())
