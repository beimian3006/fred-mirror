# FRED mirror

Public macroeconomic time series from [FRED](https://fred.stlouisfed.org/) are
refreshed at 10:15 and 22:15 UTC. Find daily snapshots in `data/fred/`,
month-end GDP vintages in `data/alfred/`, 4 public global equity index daily
CSV files (`date,close`) in `data/index/`, and refresh results in `data/manifest.json`.

Run `python3 fetch_fred.py` with Python 3.9+ and an optional `FRED_API_KEY`.
CSV downloads are used when the API is unavailable. Check the manifest for
failed updates before using cached data. Consult the original providers for
attribution and reuse terms.
