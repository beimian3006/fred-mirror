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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=Path("data"))
    parser.add_argument("--today", type=date.fromisoformat, default=datetime.now(SHANGHAI).date())
    parser.add_argument("--api-base", default="https://api.stlouisfed.org")
    parser.add_argument("--csv-base", default="https://fred.stlouisfed.org/graph/fredgraph.csv")
    parser.add_argument("--alfred-csv-base", default="https://alfred.stlouisfed.org/graph/alfredgraph.csv")
    args = parser.parse_args()
    fred = {sid: refresh(args, sid) for sid in SERIES}
    alfred = {f"GDPC1_{v}": refresh(args, "GDPC1", v) for v in month_ends(args.today)}
    failed = sum(not r["ok"] for r in fred.values())
    summary = dict(total=len(fred), ok=len(fred) - failed, failed=failed,
                   preserved=sum(r["source"] == "preserved" for r in fred.values()),
                   alfred_total=len(alfred),
                   alfred_ok=sum(r["source"] in ("api", "csv") for r in alfred.values()),
                   alfred_failed=sum(not r["ok"] for r in alfred.values()),
                   alfred_skipped=sum(r["source"] == "skipped" for r in alfred.values()))
    now = datetime.now(timezone.utc)
    manifest = dict(utc=now.isoformat(), asia_shanghai=now.astimezone(SHANGHAI).isoformat(),
                    summary=summary, fred=fred, alfred=alfred)
    atomic(args.out / "manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())
    print(json.dumps(summary))
    return int(failed * 2 > len(fred) or any(not fred[sid]["rows"] for sid in CORE))


if __name__ == "__main__":
    raise SystemExit(main())
