"""Refresh public economic series and month-end GDP vintages."""
import argparse
import csv
import io
import json
import math
import os
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

SERIES = """
BAA BAA10Y CANCPIALLMINMEI CPIAUCNS DBAA DEUCPIALLMINMEI DFF DGS10 DGS2 DGS30
DGS3MO DTB3 FEDFUNDS GBRCPIALLMINMEI GDPC1 GS10 GS2 IR3TIB01CAM156N
IR3TIB01DEM156N IR3TIB01GBM156N IRSTCI01GBM156N IRSTCI01JPM156N JPNRGDPEXP
NAEXKP01DEQ657S NGDPRSAXDCCAQ NGDPRSAXDCGBQ NNCABIS NNDEBIS NNGBBIS NNJPBIS
NNUSBIS RRPONTSYD TB3MS WALCL WTREGEN
""".split()
CORE = {"DGS3MO", "FEDFUNDS", "BAA10Y"}
INDICES = {
    "GDAXI":  {"ft_xid": "596850", "cnbc": ".GDAXI",  "fred": None},
    "N225":   {"ft_xid": "576473", "cnbc": ".N225",   "fred": "NIKKEI225"},
    "FTSE":   {"ft_xid": "572009", "cnbc": ".FTSE",   "fred": None},
    "GSPTSE": {"ft_xid": "593253", "cnbc": ".GSPTSE", "fred": None},
}
FT_URL = "https://markets.ft.com/data/chartapi/series"
CNBC_BASE = "https://ts-api.cnbc.com/harmony/app/charts/1Y.json"
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
              "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
SHANGHAI = ZoneInfo("Asia/Shanghai")


def month_ends(today):
    end = date(2026, 11, 30)
    while end < today:
        yield end.isoformat()
        end = (end + timedelta(days=32)).replace(day=1) - timedelta(days=1)


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(data)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def validate(data, sid, vintage):
    reader = csv.reader(io.StringIO(data.decode("utf-8")), strict=True)
    headers = {sid}
    if vintage:
        headers.add(sid + "_" + vintage.replace("-", ""))
    if not data.startswith(b"observation_date,") or next(reader) not in [
        ["observation_date", name] for name in headers
    ]:
        raise ValueError("invalid header")
    latest = ""
    count = 0
    for day, value in reader:
        if date.fromisoformat(day).isoformat() != day or day <= latest:
            raise ValueError("invalid date")
        if value not in ("", ".") and not math.isfinite(float(value)):
            raise ValueError("invalid value")
        latest = day
        count += 1
    if not count:
        raise ValueError("empty series")
    return latest, count


def api_csv(data, sid):
    obs = json.loads(data)["observations"]
    rows = []
    for item in obs:
        day, value = item["date"], item["value"]
        if not isinstance(value, (str, int, float)):
            raise ValueError("invalid observation")
        rows.append((day, value))
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["observation_date", sid])
    writer.writerows(sorted(rows))
    return buf.getvalue().encode("utf-8")


def sources(args, sid, vintage):
    key = os.environ.get("FRED_API_KEY", "").strip()
    if key:
        params = dict(series_id=sid, api_key=key, file_type="json")
        if vintage:
            params.update(realtime_start=vintage, realtime_end=vintage)
        yield "api", args.api_base.rstrip("/") + "/fred/series/observations", params
    if vintage:
        yield "csv", args.alfred_csv_base, dict(id=sid, vintage_date=vintage)
    else:
        yield "csv", args.csv_base, dict(id=sid)


def refresh(args, sid, vintage=None):
    path = (args.out / "alfred" / f"{sid}_{vintage}.csv" if vintage
            else args.out / "fred" / f"{sid}.csv")
    try:
        latest, count = validate(path.read_bytes(), sid, vintage)
    except (OSError, ValueError, csv.Error):
        latest, count = None, 0
    if vintage and count:
        return dict(ok=True, source="skipped", latest_date=latest, rows=count, err="")
    errors = []
    for source, base, params in sources(args, sid, vintage):
        try:
            url = base + "?" + urllib.parse.urlencode(params)
            req = urllib.request.Request(url, headers={"User-Agent": "curl/8.5"})
            with urllib.request.urlopen(req, timeout=30) as res:
                if res.status != 200:
                    raise ValueError("unexpected status")
                data = res.read()
            if source == "api":
                data = api_csv(data, sid)
            new_date, rows = validate(data, sid, vintage)
            atomic(path, data)
            return dict(ok=True, source=source, latest_date=new_date, rows=rows, err="; ".join(errors))
        except Exception as exc:
            # Never include a URL, reason phrase or server-provided text in diagnostics.
            reason = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
            errors.append(f"{source}: {reason}")
    return dict(ok=False, source="preserved" if count else "none",
                latest_date=latest, rows=count, err="; ".join(errors))


def validate_index(data):
    reader = csv.reader(io.StringIO(data.decode("utf-8")), strict=True)
    if next(reader, None) != ["date", "close"]:
        raise ValueError("invalid index header")
    latest = ""
    count = 0
    for day, value in reader:
        if date.fromisoformat(day).isoformat() != day or day <= latest:
            raise ValueError("invalid index date")
        num = float(value)
        if not math.isfinite(num) or num <= 0:
            raise ValueError("invalid index close")
        latest = day
        count += 1
    if count < 20:
        raise ValueError("too few index rows")
    return latest, count


def _pairs_to_index_csv(pairs):
    by_date = {}
    for raw_day, raw_val in pairs:
        if raw_val is None or raw_val in ("", "."):
            continue
        num = float(raw_val)
        if not math.isfinite(num) or num <= 0:
            continue
        day = date.fromisoformat(raw_day).isoformat()
        by_date[day] = raw_val if isinstance(raw_val, str) else repr(num)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["date", "close"])
    for day in sorted(by_date):
        writer.writerow([day, by_date[day]])
    return buf.getvalue().encode("utf-8")


def _ft_index_csv(data):
    payload = json.loads(data)
    dates = payload.get("Dates") or []
    elements = payload.get("Elements") or [{}]
    comp = elements[0].get("ComponentSeries") or []
    closes = next((c["Values"] for c in comp if c.get("Type") == "Close"), [])
    return _pairs_to_index_csv((str(d)[:10], v) for d, v in zip(dates, closes))


def _cnbc_index_csv(data):
    bars = (json.loads(data).get("barData") or {}).get("priceBars") or []
    pairs = []
    for bar in bars:
        raw = str(bar.get("tradeTime") or "")[:8]
        if len(raw) != 8 or not raw.isdigit():
            continue
        pairs.append((f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}", bar.get("close")))
    return _pairs_to_index_csv(pairs)


def _fred_to_index_csv(data):
    reader = csv.reader(io.StringIO(data.decode("utf-8")), strict=True)
    next(reader, None)
    return _pairs_to_index_csv((day, val) for day, val in reader)


def refresh_index(args, sym):
    cfg = INDICES[sym]
    path = args.out / "index" / f"{sym}.csv"
    try:
        latest, count = validate_index(path.read_bytes())
    except (OSError, ValueError, csv.Error):
        latest, count = None, 0
    errors = []

    def try_source(name, make_req, convert):
        try:
            with urllib.request.urlopen(make_req(), timeout=30) as res:
                if res.status != 200:
                    raise ValueError("unexpected status")
                data = convert(res.read())
            new_date, rows = validate_index(data)
            if latest and new_date < latest:
                raise ValueError("stale index data")
            atomic(path, data)
            return dict(ok=True, source=name, latest_date=new_date, rows=rows, err="; ".join(errors))
        except Exception as exc:
            reason = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
            errors.append(f"{name}: {reason}")
            return None

    ft_body = json.dumps({
        "days": 760, "dataNormalized": False, "dataPeriod": "Day", "dataInterval": 1,
        "realtime": False, "yFormat": "0.###", "timeServiceFormat": "JSON",
        "rulerIntradayStart": 26, "rulerIntradayStop": 3,
        "rulerInterdayStart": 10957, "rulerInterdayStop": 365,
        "returnDateType": "ISO8601",
        "elements": [{"Label": sym, "Type": "price", "Symbol": cfg["ft_xid"],
                      "OverlayIndicators": [], "Params": {}}],
    }).encode("utf-8")
    ft_headers = {
        "User-Agent": BROWSER_UA, "Content-Type": "application/json",
        "Origin": "https://markets.ft.com", "Referer": "https://markets.ft.com/",
    }
    res = try_source("ft", lambda: urllib.request.Request(args.ft_url, data=ft_body, headers=ft_headers),
                     _ft_index_csv)
    if res:
        return res

    cnbc_url = args.cnbc_base + "?" + urllib.parse.urlencode({"symbol": cfg["cnbc"]})
    res = try_source("cnbc", lambda: urllib.request.Request(cnbc_url, headers={"User-Agent": BROWSER_UA}),
                     _cnbc_index_csv)
    if res:
        return res

    if cfg["fred"]:
        for source, base, params in sources(args, cfg["fred"], None):
            url = base + "?" + urllib.parse.urlencode(params)
            convert = (lambda b, sid=cfg["fred"]: _fred_to_index_csv(api_csv(b, sid))) if source == "api" else _fred_to_index_csv
            res = try_source(f"fred_{source}",
                             lambda u=url: urllib.request.Request(u, headers={"User-Agent": "curl/8.5"}),
                             convert)
            if res:
                return res

    return dict(ok=False, source="preserved" if count else "none",
                latest_date=latest, rows=count, err="; ".join(errors))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=Path("data"))
    parser.add_argument("--today", type=date.fromisoformat, default=datetime.now(SHANGHAI).date())
    parser.add_argument("--api-base", default="https://api.stlouisfed.org")
    parser.add_argument("--csv-base", default="https://fred.stlouisfed.org/graph/fredgraph.csv")
    parser.add_argument("--alfred-csv-base", default="https://alfred.stlouisfed.org/graph/alfredgraph.csv")
    parser.add_argument("--ft-url", default=FT_URL)
    parser.add_argument("--cnbc-base", default=CNBC_BASE)
    args = parser.parse_args()
    fred = {sid: refresh(args, sid) for sid in SERIES}
    alfred = {f"GDPC1_{v}": refresh(args, "GDPC1", v) for v in month_ends(args.today)}
    index = {sym: refresh_index(args, sym) for sym in INDICES}
    failed = sum(not r["ok"] for r in fred.values())
    index_failed = sum(not r["ok"] for r in index.values())
    summary = dict(total=len(fred), ok=len(fred) - failed, failed=failed,
                   preserved=sum(r["source"] == "preserved" for r in fred.values()),
                   alfred_total=len(alfred),
                   alfred_ok=sum(r["source"] in ("api", "csv") for r in alfred.values()),
                   alfred_failed=sum(not r["ok"] for r in alfred.values()),
                   alfred_skipped=sum(r["source"] == "skipped" for r in alfred.values()),
                   index_total=len(index),
                   index_ok=len(index) - index_failed,
                   index_failed=index_failed,
                   index_preserved=sum(r["source"] == "preserved" for r in index.values()))
    now = datetime.now(timezone.utc)
    manifest = dict(utc=now.isoformat(), asia_shanghai=now.astimezone(SHANGHAI).isoformat(),
                    summary=summary, fred=fred, alfred=alfred, index=index)
    atomic(args.out / "manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())
    print(json.dumps(summary))
    return int(failed * 2 > len(fred) or any(not fred[sid]["rows"] for sid in CORE))


if __name__ == "__main__":
    raise SystemExit(main())
