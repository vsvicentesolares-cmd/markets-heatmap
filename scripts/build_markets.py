#!/usr/bin/env python3
"""Daily market data for the Daily Markets Brief (written to data/markets.json).

- Indices, FX, commodities: Yahoo Finance daily closes (yfinance). Changes vs the last close
  on or before the same calendar date 1, 3, 6 and 12 months earlier; YTD vs last close of prior year.
- Cross-asset (xasset): equities, government bonds, IG and high-yield credit, real estate, listed private
  markets, listed infrastructure, commodities and bitcoin on one basis (1D/1M/3M/6M/1Y/YTD, local currency),
  with total return (Yahoo adjusted close) for ETFs and stocks; currency returns vs USD so the page can show
  USD returns; VIX, MOVE and DXY levels; ICE BofA option-adjusted spreads from FRED.
- US Treasury par yield curve (home.treasury.gov CSV, FRED H.15 series as fallback and for missing look-backs):
  latest + 1M/3M/6M/1Y-ago curves.
- US inflation: CPI and core CPI from FRED (BLS data; NSA for y/y, SA for m/m), BLS public API as fallback;
  PCE and core PCE from FRED (SA, BEA basis). 13 months of y/y plus latest m/m.
- FRED goes through the official API when the FRED_API_KEY secret is set.
- UK 5Y and 10Y par yields (Bank of England IADB): latest + 1M/3M/6M/1Y ago.
- Money markets, daily: SOFR (New York Fed API, FRED fallback), 12M Euribor (EMMI fixings via
  euribor-rates.eu), TIIE 28 days and TIIE de Fondeo (Banxico SIE).
Each block is independent: a failure is recorded in "errors" and the rest still builds.
"""
import datetime as dt
import io
import json
import os
import re
import sys
import time

import pandas as pd
import requests
import yfinance as yf
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
UA = {"User-Agent": "Mozilla/5.0 (compatible; markets-brief/1.0; personal dashboard)"}

INDICES = [("S&P 500", "^GSPC"), ("Nasdaq 100", "^NDX"), ("Dow Jones", "^DJI"), ("IBEX 35", "^IBEX"),
           ("FTSE 100", "^FTSE"), ("S&P/BMV IPC", "^MXX"), ("Euro Stoxx 50", "^STOXX50E"), ("Nikkei 225", "^N225")]
FX = [("USD/MXN", "MXN=X"), ("EUR/USD", "EURUSD=X"), ("GBP/USD", "GBPUSD=X"), ("DXY (context)", "DX-Y.NYB")]
CMD = [("Brent", "BZ=F", "USD/bbl, front-month future"), ("WTI", "CL=F", "USD/bbl, front-month future"),
("Gold", "GC=F", "USD/oz, front-month future"),
       ("Copper", "HG=F", "USD/lb, front-month future")]
UST_COLS = [("3M", "3 Mo"), ("6M", "6 Mo"), ("1Y", "1 Yr"), ("2Y", "2 Yr"), ("5Y", "5 Yr"), ("10Y", "10 Yr"), ("30Y", "30 Yr")]
HORIZONS = [("1M", 1), ("3M", 3), ("6M", 6), ("1Y", 12)]


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def months_back(d, n):
    y, m = d.year, d.month - n
    while m <= 0:
        m += 12
        y -= 1
    day = min(d.day, [31, 29 if (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)) else 28,
                      31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1])
    return dt.date(y, m, day)


def on_or_before(series, d):
    """Last value of a date-indexed Series on or before date d -> (date, value) or (None, None)."""
    s = series[series.index <= pd.Timestamp(d)]
    if s.empty:
        return None, None
    return s.index[-1].date(), float(s.iloc[-1])


# Exchange time zone and local close (plus a 20 min buffer) per Yahoo symbol. A bar dated today is only
# kept once that session has closed; bars dated after today's local date (Yahoo labels overnight FX and
# futures sessions with the next date) are always dropped. This keeps intraday snapshots out of "closes".
SESSION = {"^GSPC": ("America/New_York", 16, 20), "^NDX": ("America/New_York", 16, 20),
           "^DJI": ("America/New_York", 16, 20), "^MXX": ("America/Mexico_City", 15, 20),
           "^IBEX": ("Europe/Madrid", 17, 55), "^FTSE": ("Europe/London", 16, 55),
           "^STOXX50E": ("Europe/Berlin", 17, 50), "^N225": ("Asia/Tokyo", 15, 50)}
DEFAULT_SESSION = ("America/New_York", 17, 20)  # FX day and CME/ICE futures settle by ~17:00 New York
SUFFIX_SESSION = {".DE": ("Europe/Berlin", 17, 55), ".AS": ("Europe/Amsterdam", 17, 55),
                  ".MC": ("Europe/Madrid", 17, 55), ".ST": ("Europe/Stockholm", 17, 50),
                  ".L": ("Europe/London", 16, 55), ".MX": ("America/Mexico_City", 15, 20)}


def complete_sessions(s, sym, now=None):
    suf = "." + sym.rsplit(".", 1)[1] if "." in sym and not sym.startswith("^") else ""
    tz, hh, mm = SESSION.get(sym) or SUFFIX_SESSION.get(suf, DEFAULT_SESSION)
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(ZoneInfo(tz))
    today = now.date()
    closed = (now.hour, now.minute) >= (hh, mm)
    keep = [(d.date() < today) or (d.date() == today and closed) for d in s.index]
    return s[keep]


def pct(a, b):
    return round((a / b - 1) * 100, 2) if (a is not None and b) else None


RET_KEYS = (("m1", 1), ("m3", 3), ("m6", 6), ("y1", 12))


def clean_series(col, sym, weekdays=True):
    s = col[sym].dropna() if sym in col.columns else pd.Series(dtype=float)
    s.index = pd.to_datetime(s.index).tz_localize(None) if getattr(s.index, "tz", None) else pd.to_datetime(s.index)
    if weekdays:
        s = s[s.index.dayofweek < 5]  # Yahoo sometimes adds a Sunday bar for FX
    return complete_sessions(s, sym)


def series_stats(s, last_d=None):
    """Returns over 1D/1M/3M/6M/1Y/YTD from a date-indexed Series (anchors: last close on or before the
    same calendar date; null if none within 7 days). last_d pins the end date (default: last bar)."""
    if last_d is not None:
        s = s[s.index <= pd.Timestamp(last_d)]
    if len(s) < 2:
        return None
    last_d, last = s.index[-1].date(), float(s.iloc[-1])
    rec = {"d": last_d.isoformat(), "last": last, "d1": pct(last, float(s.iloc[-2])), "anchors": {}, "vals": {}}
    for key, n in RET_KEYS:
        tgt = months_back(last_d, n)
        ad, av = on_or_before(s, tgt)
        ok = ad and (tgt - ad).days <= 7
        rec[key] = pct(last, av) if ok else None
        rec["anchors"][key] = ad.isoformat() if ad else None
        rec["vals"][key] = av if ok else None
    ad, av = on_or_before(s, dt.date(last_d.year - 1, 12, 31))
    ok = ad and ad.year == last_d.year - 1
    rec["ytd"] = pct(last, av) if ok else None
    rec["anchors"]["ytd"] = ad.isoformat() if ad else None
    rec["vals"]["ytd"] = av if ok else None
    rec["vals"]["d1"] = float(s.iloc[-2])
    return rec


def yf_download(syms):
    return yf.download(sorted(set(syms)), period="2y", interval="1d", auto_adjust=False, group_by="column",
                       threads=True, progress=False)


def quote_block(rows, dec_map=None):
    df = yf_download([r[1] for r in rows])
    close = df["Close"]
    out = []
    for r in rows:
        name, sym = r[0], r[1]
        rec = {"n": name, "sym": sym}
        if len(r) > 2:
            rec["unit"] = r[2]
        st = series_stats(clean_series(close, sym))
        if not st:
            rec["error"] = "no data"
            out.append(rec)
            continue
        last = st["last"]
        rec.update({"d": st["d"], "lvl": round(last, (dec_map or {}).get(name, 4 if last < 50 else 2)),
                    "d1": st["d1"], "anchors": st["anchors"]})
        for k in ("m1", "m3", "m6", "y1", "ytd"):
            rec[k] = st[k]
        out.append(rec)
    return out


# US Treasury par curve: Treasury's own CSV first (same-day), FRED's H.15 constant-maturity series as fallback and
# for look-backs Treasury's files lack. FRED carries the same par yields, published one business day later.
FRED_UST = [("3M", "DGS3MO"), ("6M", "DGS6MO"), ("1Y", "DGS1"), ("2Y", "DGS2"), ("5Y", "DGS5"), ("10Y", "DGS10"),
            ("30Y", "DGS30")]


def ust_frame_fred():
    start = dt.date.today() - dt.timedelta(days=430)
    df = pd.DataFrame({t: fred_series(sid, start=start) for t, sid in FRED_UST})
    return df.dropna(how="all").sort_index()


def curve_at(df, cols, d):
    sub = df[df.index <= pd.Timestamp(d)]
    if sub.empty:
        return None, None
    row = sub.iloc[-1]
    pts = [{"t": t, "y": (round(float(row[c]), 2) if c in row and pd.notna(row[c]) else None)} for t, c in cols]
    return sub.index[-1].date(), pts


def treasury():
    today = dt.date.today()
    frames, missing = [], []
    for y in (today.year - 1, today.year):
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
               f"{y}/all?type=daily_treasury_yield_curve&field_tdr_date_value={y}&page&_format=csv")
        try:  # both years returned 404 on 3 Dec 2026; FRED covers what is missing
            r = get_retry(url, tries=2, timeout=60)
            frames.append(pd.read_csv(io.StringIO(r.text)))
        except Exception as e:
            missing.append(f"{y}: {repr(e)[:120]}")
            log("treasury: file failed", y)
    fred_cols = [(t, t) for t, _ in FRED_UST]
    if not any(f"{today.year}:" in m for m in missing):
        df = pd.concat(frames)
        df["Date"] = pd.to_datetime(df["Date"], format="%m/%d/%Y")
        df = df.set_index("Date").sort_index()
        cols, via = UST_COLS, "Treasury"
    else:
        df, cols, via = ust_frame_fred(), fred_cols, "FRED"
    last_d, pts = curve_at(df, cols, df.index[-1])
    hist, fdf = [], None
    for k, n in HORIZONS:
        d, p = curve_at(df, cols, months_back(last_d, n))
        if not d and via == "Treasury":  # prior-year file missing: take the look-back from FRED
            try:
                fdf = ust_frame_fred() if fdf is None else fdf
                d, p = curve_at(fdf, fred_cols, months_back(last_d, n))
            except Exception as e:
                missing.append(f"FRED look-back {k}: {repr(e)[:80]}")
        if d:
            hist.append({"k": k, "d": d.isoformat(), "pts": p})
    src = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_yield_curve"
           if via == "Treasury" else "https://fred.stlouisfed.org/series/DGS10 (H.15, DGS3MO to DGS30)")
    return {"asOf": last_d.isoformat(), "curve": pts, "hist": hist, "via": via, "missing": missing, "src": src}


def get_retry(url, tries=4, timeout=120):
    last = None
    for i in range(tries):
        try:
            r = requests.get(url, headers=UA, timeout=timeout)
            r.raise_for_status()
            return r
        except Exception as e:
            last = e
            log("retry", i + 1, url[:80], repr(e)[:120])
            time.sleep(10 * (i + 1))
    raise last


# FRED: the official API (free key in the FRED_API_KEY secret) first, then the fredgraph.csv download with one
# short attempt. fredgraph.csv often hangs from GitHub Actions, so after its first failure every later FRED call in
# the same run fails at once instead of waiting through retries (3 Dec 2026: runs stalled for many minutes).
FRED_STATE = {"csv_down": None}


def fred_series(sid, start=None, **_):
    errs = []
    key = os.environ.get("FRED_API_KEY")
    if key:
        params = {"series_id": sid, "api_key": key, "file_type": "json"}
        if start:
            params["observation_start"] = start.isoformat()
        for i in range(2):
            try:
                r = requests.get("https://api.stlouisfed.org/fred/series/observations", params=params,
                                 headers=UA, timeout=30)
                r.raise_for_status()
                obs = r.json().get("observations", [])
                s = pd.Series({pd.Timestamp(o["date"]): pd.to_numeric(o["value"], errors="coerce") for o in obs},
                              dtype=float).sort_index()
                if s.dropna().empty:
                    raise ValueError("no observations")
                return s
            except Exception as e:
                errs.append(f"API: {repr(e)[:100]}".replace(key, "***"))
                time.sleep(5)
    if FRED_STATE["csv_down"]:
        raise RuntimeError("; ".join(errs + [f"fredgraph.csv skipped (failed earlier this run: {FRED_STATE['csv_down']})"]))
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}" + (f"&cosd={start.isoformat()}" if start else "")
    try:
        r = requests.get(url, headers=UA, timeout=(10, 25))
        r.raise_for_status()
    except Exception as e:
        FRED_STATE["csv_down"] = repr(e)[:80]
        msg = "; ".join(errs + [f"fredgraph.csv: {repr(e)[:100]}"])
        raise RuntimeError(msg.replace(key, "***") if key else msg)
    df = pd.read_csv(io.StringIO(r.text))
    dcol = df.columns[0]
    s = pd.to_numeric(df[sid], errors="coerce")
    s.index = pd.to_datetime(df[dcol])
    return s


def bls_series(sid):
    """BLS public API v1 (no key): monthly index levels for the last ~3 years."""
    r = get_retry(f"https://api.bls.gov/publicAPI/v1/timeseries/data/{sid}", tries=3, timeout=60)
    js = r.json()
    if js.get("status") != "REQUEST_SUCCEEDED":
        raise ValueError(f"BLS {sid}: {js.get('status')} {js.get('message')}")
    vals = {}
    for row in js["Results"]["series"][0]["data"]:
        if not row["period"].startswith("M") or row["period"] == "M13":
            continue
        try:
            v = float(row["value"])
        except ValueError:
            continue  # "-" for months BLS did not publish
        vals[pd.Timestamp(int(row["year"]), int(row["period"][1:]), 1)] = v
    s = pd.Series(vals).sort_index()
    full = pd.date_range(s.index.min(), s.index.max(), freq="MS")
    return s.reindex(full)


def infl_from(s, sm, labels):
    valid = s.dropna()
    last = valid.index[-1]
    months = [last - pd.DateOffset(months=i) for i in range(12, -1, -1)]
    pts = []
    for m in months:
        a, b = s.get(m), s.get(m - pd.DateOffset(months=12))
        y = round((a / b - 1) * 100, 2) if (a is not None and b is not None and pd.notna(a) and pd.notna(b)) else None
        pts.append({"m": m.strftime("%Y-%m"), "y": y})
    a, b = sm.get(last), sm.get(last - pd.DateOffset(months=1))
    mom = round((a / b - 1) * 100, 2) if (a is not None and b is not None and pd.notna(a) and pd.notna(b)) else None
    return dict(labels, latest=last.strftime("%Y-%m"), pts=pts, mom=mom)


def cpi_block():
    """FRED (BLS data, NSA for y/y and SA for m/m) first; the BLS public API as fallback."""
    out = {}
    try:
        start = dt.date.today() - dt.timedelta(days=900)
        for key, nsa, sa in (("CPI", "CPIAUCNS", "CPIAUCSL"), ("Core CPI", "CPILFENS", "CPILFESL")):
            out[key] = infl_from(fred_series(nsa, start=start), fred_series(sa, start=start),
                                 {"source": "FRED (BLS data)", "yoySeries": nsa, "momSeries": sa})
        return out
    except Exception as e:
        log("CPI via FRED failed, using BLS:", repr(e)[:120])
        out = {}
    for key, nsa, sa in (("CPI", "CUUR0000SA0", "CUSR0000SA0"), ("Core CPI", "CUUR0000SA0L1E", "CUSR0000SA0L1E")):
        out[key] = infl_from(bls_series(nsa), bls_series(sa),
                             {"source": "BLS", "yoySeries": nsa, "momSeries": sa})
    return out


def pce_block():
    out = {}
    for key, sid in (("PCE", "PCEPI"), ("Core PCE", "PCEPILFE")):
        s = fred_series(sid, start=dt.date.today() - dt.timedelta(days=900))
        out[key] = infl_from(s, s, {"source": "FRED", "yoySeries": sid, "momSeries": sid})
    return out


def fred_block():
    out = {}
    for key, yoy_id, mom_id in (("CPI", "CPIAUCNS", "CPIAUCSL"), ("Core CPI", "CPILFENS", "CPILFESL"),
                                ("PCE", "PCEPI", "PCEPI"), ("Core PCE", "PCEPILFE", "PCEPILFE")):
        s = fred_series(yoy_id)
        valid = s.dropna()
        last = valid.index[-1]
        months = [last - pd.DateOffset(months=i) for i in range(12, -1, -1)]
        pts = []
        for m in months:
            a = s.get(m)
            b = s.get(m - pd.DateOffset(months=12))
            y = round((a / b - 1) * 100, 2) if (a is not None and b is not None and pd.notna(a) and pd.notna(b)) else None
            pts.append({"m": m.strftime("%Y-%m"), "y": y})
        sm = fred_series(mom_id) if mom_id != yoy_id else s
        a, b = sm.get(last), sm.get(last - pd.DateOffset(months=1))
        mom = round((a / b - 1) * 100, 2) if (a is not None and b is not None and pd.notna(a) and pd.notna(b)) else None
        out[key] = {"yoySeries": yoy_id, "momSeries": mom_id, "latest": last.strftime("%Y-%m"), "pts": pts, "mom": mom}
    return out


def boe_block(anchor=None):
    end = dt.date.today()
    start = end - dt.timedelta(days=400)
    f = lambda d: d.strftime("%d/%b/%Y")
    url = ("https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?csv.x=yes"
           f"&Datefrom={f(start)}&Dateto={f(end)}&SeriesCodes=IUDSNPY,IUDMNPY&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N")
    r = get_retry(url)
    df = pd.read_csv(io.StringIO(r.text))
    df["DATE"] = pd.to_datetime(df["DATE"], format="%d %b %Y")
    df = df.set_index("DATE").sort_index()
    last_d = df.index[-1].date()

    def at(d):
        sub = df[df.index <= pd.Timestamp(d)]
        if sub.empty:
            return None
        row = sub.iloc[-1]
        return {"d": sub.index[-1].date().isoformat(), "5Y": round(float(row["IUDSNPY"]), 2),
                "10Y": round(float(row["IUDMNPY"]), 2)}

    base = anchor or last_d
    return {"latest": at(last_d), "hist": {k: at(months_back(base, n)) for k, n in HORIZONS},
            "src": "Bank of England IADB, IUDSNPY (5Y) and IUDMNPY (10Y) nominal par yields"}


# ECB Data Portal (no key): euro area HICP and core HICP y/y (ex energy, food, alcohol, tobacco) and policy rates.
ECB_URL = "https://data-api.ecb.europa.eu/service/data/{flow}/{key}"
# The old ICP dataflow stopped at Dec 2025 (ECB replaced it with the HICP dataflow on 4 Feb 2026).
ECB_HICP = [("HICP", "M.U2.N.000000.4D0.ANR"), ("Core HICP", "M.U2.N.XEF000.4D0.ANR")]
ECB_RATES = [("DFR", "D.U2.EUR.4F.KR.DFR.LEV"), ("MRO", "D.U2.EUR.4F.KR.MRR_FR.LEV")]


def ecb_csv(flow, key, params):
    last = None
    for i in range(3):
        try:
            r = requests.get(ECB_URL.format(flow=flow, key=key), params={"format": "csvdata", **params},
                             headers={"Accept": "text/csv", **UA}, timeout=60)
            r.raise_for_status()
            break
        except Exception as e:
            last = e
            log("retry", i + 1, "ECB", flow, repr(e)[:120])
            time.sleep(10 * (i + 1))
    else:
        raise last
    df = pd.read_csv(io.StringIO(r.text))
    need = {"KEY", "TIME_PERIOD", "OBS_VALUE"}
    if not need <= set(df.columns):
        raise RuntimeError(f"ECB {flow} CSV columns {list(df.columns)[:12]}")
    return df


def ecb_block():
    out = {"src": "ECB Data Portal: HICP " + ", ".join(k for _, k in ECB_HICP) + "; FM " + ", ".join(k for _, k in ECB_RATES)}
    start = (dt.date.today().replace(day=1) - dt.timedelta(days=500)).strftime("%Y-%m")
    for name, key in ECB_HICP:
        df = ecb_csv("HICP", key, {"startPeriod": start})
        df = df[df["KEY"] == "HICP." + key].dropna(subset=["OBS_VALUE"]).sort_values("TIME_PERIOD")
        pts = [{"m": str(m)[:7], "y": round(float(v), 2)} for m, v in zip(df["TIME_PERIOD"], df["OBS_VALUE"])]
        if not pts:
            raise RuntimeError(f"ECB {name}: no data")
        if pts[-1]["m"] < (dt.date.today() - dt.timedelta(days=75)).strftime("%Y-%m"):
            raise RuntimeError(f"ECB {name}: latest month {pts[-1]['m']} looks stale (series discontinued?)")
        out[name] = {"latest": pts[-1]["m"], "pts": pts[-13:]}
    rates = {}
    for name, key in ECB_RATES:
        df = ecb_csv("FM", key, {"lastNObservations": 1})
        df = df.dropna(subset=["OBS_VALUE"]).sort_values("TIME_PERIOD")
        if len(df):
            rates[name] = {"d": str(df["TIME_PERIOD"].iloc[-1])[:10], "v": round(float(df["OBS_VALUE"].iloc[-1]), 2)}
    out["rates"] = rates
    return out


# Euribor 12M daily fixing (EMMI, free with a one-day delay): euribor-rates.eu, with global-rates.com (same table)
# as fallback; the previous full month's average comes from the ECB Data Portal (FM, monthly). Tested from Actions
# on 23 Nov 2026: both pages list the last ~10 fixings as dd/mm/yyyy (mm-dd-yyyy on global-rates) and "3.372 %".
EURIBOR_PAGES = [("euribor-rates.eu", "https://www.euribor-rates.eu/en/current-euribor-rates/4/euribor-rate-12-months/", "%d/%m/%Y"),
                 ("global-rates.com", "https://www.global-rates.com/en/interest-rates/euribor/euribor-interest-12-months.aspx", "%m-%d-%Y")]
ECB_EURIBOR12M = "M.U2.EUR.RT.MM.EURIBOR1YD_.HSTA"


def euribor_block():
    pts, src, errs = None, None, []
    today = dt.date.today().isoformat()
    for name, url, fmt in EURIBOR_PAGES:
        try:
            r = get_retry(url, tries=2, timeout=45)
            seen = {}
            for d, v in re.findall(r"(\d{1,2}[/-]\d{1,2}[/-]\d{4})[^0-9]{1,200}?(-?\d\.\d{3})\s*%", r.text):
                try:
                    k = dt.datetime.strptime(d, fmt).date().isoformat()
                except ValueError:
                    continue
                if k <= today:
                    seen.setdefault(k, float(v))
            if len(seen) >= 3:
                pts, src = sorted(seen.items())[-15:], (name, url)
                break
            errs.append(f"{name}: only {len(seen)} fixings parsed")
        except Exception as e:
            errs.append(f"{name}: {repr(e)[:120]}")
    if not pts:
        raise RuntimeError("; ".join(errs))
    d, v = pts[-1]
    wk = next((p for p in reversed(pts) if p[0] <= (dt.date.fromisoformat(d) - dt.timedelta(days=7)).isoformat()), None)
    out = {"d": d, "v": v, "prev": {"d": pts[-2][0], "v": pts[-2][1]},
           "wk": {"d": wk[0], "v": wk[1]} if wk else None,
           "pts": [{"d": a, "v": b} for a, b in pts], "src": src[0], "url": src[1], "notes": errs}
    try:  # official monthly average for the note; optional
        df = ecb_csv("FM", ECB_EURIBOR12M, {"lastNObservations": 2}).dropna(subset=["OBS_VALUE"]).sort_values("TIME_PERIOD")
        out["mAvg"] = {"m": str(df["TIME_PERIOD"].iloc[-1])[:7], "v": round(float(df["OBS_VALUE"].iloc[-1]), 3)}
    except Exception as e:
        out["notes"].append(f"ECB monthly average: {repr(e)[:120]}")
    return out


# Banxico SIE: weekly Cetes primary auction yields (series IDs per the SIE catalogue; titles are logged so a
# wrong ID shows up in the run). Needs a free SIE token in the BANXICO_TOKEN repository secret.
SIE_CETES = [("28d", "SF43936"), ("91d", "SF43939"), ("182d", "SF43942"), ("1Y", "SF43945")]
SIE_URL = "https://www.banxico.org.mx/SieAPIRest/service/v1/series/{ids}/datos/{start}/{end}"


def sie_parse_date(x):
    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(x, fmt).date()
        except ValueError:
            pass
    return None


def sie_series(ids, start, end, token):
    url = SIE_URL.format(ids=",".join(ids), start=start.isoformat(), end=end.isoformat())
    last = None
    for i in range(3):
        try:
            r = requests.get(url, headers={"Bmx-Token": token, "Accept": "application/json", **UA}, timeout=60)
            r.raise_for_status()
            break
        except Exception as e:
            last = e
            log("retry", i + 1, "Banxico SIE", repr(e)[:120])
            time.sleep(10 * (i + 1))
    else:
        raise last
    out = {}
    for ser in r.json().get("bmx", {}).get("series", []):
        pts = {}
        for row in ser.get("datos") or []:
            d = sie_parse_date(str(row.get("fecha", "")))
            try:
                v = float(str(row.get("dato", "")).replace(",", ""))
            except ValueError:  # "N/E" = not available
                continue
            if d:
                pts[pd.Timestamp(d)] = v
        out[ser.get("idSerie")] = {"title": ser.get("titulo"), "s": pd.Series(pts, dtype=float).sort_index()}
    return out


def sie_cetes_block(anchor=None):
    token = os.environ.get("BANXICO_TOKEN")
    if not token:
        raise RuntimeError("BANXICO_TOKEN secret not set; Cetes stay on the manual auction search")
    end = dt.date.today()
    data = sie_series([i for _, i in SIE_CETES], end - dt.timedelta(days=420), end, token)
    base = anchor or end

    def at(sid, d, max_days):
        ser = data.get(sid, {}).get("s")
        if ser is None or ser.empty:
            return None
        ad, av = on_or_before(ser, d)
        if not ad or (d - ad).days > max_days:
            return None
        return {"d": ad.isoformat(), "y": round(av, 2)}

    latest = {t: at(sid, end, 21) for t, sid in SIE_CETES}
    hist = {k: {t: at(sid, months_back(base, n), 7) for t, sid in SIE_CETES} for k, n in HORIZONS}
    return {"latest": latest, "hist": hist, "titles": {sid: data.get(sid, {}).get("title") for _, sid in SIE_CETES},
            "src": "Banxico SIE, Cetes primary auction yields " + ", ".join(f"{t} {sid}" for t, sid in SIE_CETES),
            "note": "Weekly auctions (Tuesdays); 182d and 364d alternate weeks, so each tenor carries its own date"}


# SOFR (New York Fed reference rate, published ~08:00 ET for the previous business day): NY Fed Markets API,
# no key needed; FRED's SOFR series as fallback.
NYFED_SOFR = "https://markets.newyorkfed.org/api/rates/secured/sofr/last/40.json"


def rate_summary(pts, nd=2):
    """pts: sorted [(iso date, value)] -> latest, previous, ~1 week and ~1 month earlier."""
    d, v = pts[-1]
    dd = dt.date.fromisoformat(d)

    def back(days):
        p = next((p for p in reversed(pts) if p[0] <= (dd - dt.timedelta(days=days)).isoformat()), None)
        return {"d": p[0], "v": round(p[1], nd)} if p else None
    return {"d": d, "v": round(v, nd), "prev": {"d": pts[-2][0], "v": round(pts[-2][1], nd)} if len(pts) > 1 else None,
            "wk": back(7), "m1": back(28)}


def sofr_block():
    errs = []
    try:
        r = get_retry(NYFED_SOFR, tries=3, timeout=45)
        rows = [x for x in r.json().get("refRates", []) if x.get("percentRate") is not None]
        pts = sorted((x["effectiveDate"], float(x["percentRate"])) for x in rows)
        if len(pts) >= 2:
            out = rate_summary(pts)
            last = max(rows, key=lambda x: x["effectiveDate"])
            out.update({"p1": last.get("percentPercentile1"), "p99": last.get("percentPercentile99"),
                        "vol": last.get("volumeInBillions"), "src": "New York Fed",
                        "url": "https://www.newyorkfed.org/markets/reference-rates/sofr"})
            return out
        errs.append(f"NY Fed: {len(pts)} rows")
    except Exception as e:
        errs.append(f"NY Fed: {repr(e)[:120]}")
    try:
        s = fred_series("SOFR", start=dt.date.today() - dt.timedelta(days=90))
        pts = [(i.date().isoformat(), float(v)) for i, v in s.dropna().iloc[-40:].items()]
        out = rate_summary(pts)
        out.update({"src": "FRED (NY Fed data)", "url": "https://fred.stlouisfed.org/series/SOFR", "notes": errs})
        return out
    except Exception as e:
        errs.append(f"FRED: {repr(e)[:120]}")
    raise RuntimeError("; ".join(errs))


# TIIE 28 days (Banxico, determined daily on banking days and published in the DOF) plus the overnight TIIE de
# Fondeo for context. Candidate SIE IDs are tried in order and the title must match, so a wrong or retired ID
# shows up in the run instead of feeding the wrong rate.
SIE_TIIE28 = ["SF43783", "SF60648"]
SIE_FONDEO = ["SF331451"]


def sie_tiie_block():
    token = os.environ.get("BANXICO_TOKEN")
    if not token:
        raise RuntimeError("BANXICO_TOKEN secret not set")
    end = dt.date.today()
    data = sie_series(SIE_TIIE28 + SIE_FONDEO, end - dt.timedelta(days=60), end, token)
    titles = {k: v.get("title") for k, v in data.items()}

    def pick(ids, must):
        for sid in ids:
            x = data.get(sid)
            if x and not x["s"].empty and must(str(x.get("title") or "").lower()):
                return sid, [(i.date().isoformat(), float(v)) for i, v in x["s"].items()]
        return None, None
    sid, pts = pick(SIE_TIIE28, lambda t: "28" in t and "fondeo" not in t)
    if not pts or len(pts) < 2:
        raise RuntimeError(f"no TIIE 28 series matched; titles {titles}")
    if (end - dt.date.fromisoformat(pts[-1][0])).days > 10:
        raise RuntimeError(f"TIIE 28 {sid} latest {pts[-1][0]} looks stale; titles {titles}")
    out = rate_summary(pts, nd=4)
    out.update({"id": sid, "titles": titles, "src": "Banxico SIE",
                "url": "https://www.banxico.org.mx/SieInternet/consultarDirectorioInternetAction.do?accion=consultarCuadroAnalitico&idCuadro=CA51&locale=es"})
    fid, fpts = pick(SIE_FONDEO, lambda t: "fondeo" in t)
    if fpts:
        out["fondeo"] = {"d": fpts[-1][0], "v": round(fpts[-1][1], 2), "id": fid}
    return out


# ---------------------------------------------------------------- cross-asset
# id, name, Yahoo candidates (first with data wins; EUR lines for UCITS ETFs), asset class, region, market
# (DM/EM/Global), basis (TR = adjusted close incl. distributions, P = price), currency.
XASSET = [
    ("spx", "S&P 500", ["^GSPC"], "Equities", "US", "DM", "P", "USD"),
    ("sx5e", "Euro Stoxx 50", ["^STOXX50E"], "Equities", "Europe", "DM", "P", "EUR"),
    ("ibex", "IBEX 35", ["^IBEX"], "Equities", "Spain", "DM", "P", "EUR"),
    ("ftse", "FTSE 100", ["^FTSE"], "Equities", "UK", "DM", "P", "GBP"),
    ("ipc", "S&P/BMV IPC", ["^MXX"], "Equities", "Mexico", "EM", "P", "MXN"),
    ("n225", "Nikkei 225", ["^N225"], "Equities", "Japan", "DM", "P", "JPY"),
    ("ust", "US Treasuries (GOVT)", ["GOVT"], "Government bonds", "US", "DM", "TR", "USD"),
    ("egb", "Euro govt bonds (IEGA)", ["EUNH.DE", "IEGA.AS"], "Government bonds", "Europe", "DM", "TR", "EUR"),
    ("usig", "US IG corporates (LQD)", ["LQD"], "IG credit", "US", "DM", "TR", "USD"),
    ("euig", "Euro IG corporates (IEAC)", ["EUN5.DE", "IEAC.AS"], "IG credit", "Europe", "DM", "TR", "EUR"),
    ("ushy", "US high yield (HYG)", ["HYG"], "High yield", "US", "DM", "TR", "USD"),
    ("euhy", "Euro high yield (IHYG)", ["EUNW.DE", "IHYG.AS"], "High yield", "Europe", "DM", "TR", "EUR"),
    ("usre", "US REITs (VNQ)", ["VNQ"], "Real estate", "US", "DM", "TR", "USD"),
    ("eure", "European property (IPRP)", ["IQQP.DE", "IPRP.AS"], "Real estate", "Europe", "DM", "TR", "EUR"),
    ("mrl", "Merlin Properties (MRL)", ["MRL.MC"], "Real estate", "Spain", "DM", "TR", "EUR"),
    ("funo", "Fibra Uno (FUNO11)", ["FUNO11.MX"], "Real estate", "Mexico", "EM", "TR", "MXN"),
    ("bx", "Blackstone (BX)", ["BX"], "Listed private markets", "US", "DM", "TR", "USD"),
    ("kkr", "KKR", ["KKR"], "Listed private markets", "US", "DM", "TR", "USD"),
    ("apo", "Apollo (APO)", ["APO"], "Listed private markets", "US", "DM", "TR", "USD"),
    ("eqt", "EQT", ["EQT.ST"], "Listed private markets", "Europe", "DM", "TR", "SEK"),
    ("psp", "Global listed PE (PSP)", ["PSP"], "Listed private markets", "Global", "Global", "TR", "USD"),
    ("igf", "Global listed infra (IGF)", ["IGF"], "Listed infrastructure", "Global", "Global", "TR", "USD"),
    ("brent", "Brent", ["BZ=F"], "Commodities", "Global", "Global", "P", "USD"),
    ("wti", "WTI", ["CL=F"], "Commodities", "US", "Global", "P", "USD"),
    ("gold", "Gold", ["GC=F"], "Commodities", "Global", "Global", "P", "USD"),
    ("btc", "Bitcoin", ["BTC-USD"], "Crypto", "Global", "Global", "P", "USD"),
]
# Currency returns vs USD for the page's USD view; "inv" = quoted as USD/XXX.
XFX = [("EUR", "EURUSD=X", False), ("GBP", "GBPUSD=X", False), ("MXN", "MXN=X", True),
       ("JPY", "JPY=X", True), ("SEK", "SEK=X", True)]
XGAUGE = [("vix", "VIX", "^VIX", "pts"), ("move", "MOVE", "^MOVE", "pts"), ("dxy", "DXY", "DX-Y.NYB", "pct")]
# ICE BofA option-adjusted spreads (FRED, % -> bp)
XOAS = [("usig", "US IG OAS", "BAMLC0A0CM"), ("ushy", "US HY OAS", "BAMLH0A0HYM2"),
        ("euhy", "Euro HY OAS", "BAMLHE00EHYIOAS")]
RKEYS = ("d1", "m1", "m3", "m6", "y1", "ytd")


def xasset_block():
    syms = [c for r in XASSET for c in r[2]] + [x[1] for x in XFX] + [g[2] for g in XGAUGE]
    df = yf_download(syms)
    close, adj = df["Close"], df["Adj Close"] if "Adj Close" in df.columns.get_level_values(0) else df["Close"]
    rows, errs = [], []
    for rid, name, cands, ac, reg, mkt, basis, ccy in XASSET:
        rec = {"id": rid, "n": name, "ac": ac, "reg": reg, "mkt": mkt, "basis": basis, "ccy": ccy}
        for sym in cands:
            wk = not sym.endswith("-USD")  # bitcoin trades every day
            st = series_stats(clean_series(adj if basis == "TR" else close, sym, weekdays=wk))
            if not st:
                continue
            rec.update({"sym": sym, "d": st["d"], "lvl": round(st["last"], 2)})
            for k in RKEYS:
                rec[k] = st[k]
            if basis == "TR":  # price-only 1Y for a check that distributions are in the adjusted close
                px = series_stats(clean_series(close, sym, weekdays=wk), st["d"])
                rec["y1px"] = px["y1"] if px else None
            break
        else:
            rec["error"] = "no data for " + ", ".join(cands)
            errs.append(name)
        rows.append(rec)
    fx = {"USD": {k: 0.0 for k in RKEYS}}
    for ccy, sym, inv in XFX:
        st = series_stats(clean_series(close, sym))
        if not st:
            errs.append("FX " + ccy)
            continue
        fx[ccy] = {"d": st["d"]}
        for k in RKEYS:
            v = st[k]
            fx[ccy][k] = None if v is None else (round((1 / (1 + v / 100) - 1) * 100, 2) if inv else v)
    gauges = []
    for gid, name, sym, unit in XGAUGE:
        st = series_stats(clean_series(close, sym))
        if not st:
            errs.append(name)
            gauges.append({"id": gid, "n": name, "sym": sym, "error": "no data"})
            continue
        g = {"id": gid, "n": name, "sym": sym, "unit": unit, "d": st["d"], "lvl": round(st["last"], 2)}
        for k in RKEYS:
            if unit == "pct":
                g[k] = st[k]
            else:
                b = st["vals"].get(k)
                g[k] = round(st["last"] - b, 2) if b is not None else None
        gauges.append(g)
    oas = []
    start = dt.date.today() - dt.timedelta(days=420)
    for oid, name, sid in XOAS:
        try:
            s = fred_series(sid, start=start).dropna()
            st = series_stats(s)
            if not st:
                raise ValueError("too few points")
            o = {"id": oid, "n": name, "sid": sid, "d": st["d"], "bp": round(st["last"] * 100)}
            for k in RKEYS:
                b = st["vals"].get(k)
                o[k] = round((st["last"] - b) * 100) if b is not None else None
            oas.append(o)
        except Exception as e:
            errs.append(f"{name}: {repr(e)[:80]}")
            oas.append({"id": oid, "n": name, "sid": sid, "error": repr(e)[:120]})
    return {"rows": rows, "fx": fx, "gauges": gauges, "oas": oas, "errors": errs,
            "method": "Yahoo Finance daily closes in local currency; TR rows use the adjusted close (distributions "
                      "reinvested), P rows are price only (equity indices exclude dividends). 1M/3M/6M/1Y vs the last "
                      "close on or before the same date 1, 3, 6 and 12 months earlier (null if none within 7 days); "
                      "YTD vs the last close of the prior year. Spreads: ICE BofA OAS via FRED, changes in bp."}


def main():
    os.makedirs(DATA, exist_ok=True)
    out = {"v": 1, "generatedAt": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "errors": [],
           "method": "Yahoo Finance daily closes; 1M/3M/6M/1Y vs last close on or before the same date 1/3/6/12 months "
                     "earlier (null if no close within 7 days); YTD vs last close of the prior year."}
    blocks = [("indices", lambda: quote_block(INDICES, {n: 2 for n, _ in INDICES})),
              ("fx", lambda: quote_block(FX, {"USD/MXN": 4, "EUR/USD": 5, "GBP/USD": 5, "DXY (context)": 3})),
              ("cmd", lambda: quote_block(CMD, {"Copper": 3})),
              ("ust", treasury),
              ("ukBoE", lambda: boe_block(dt.date.fromisoformat(out["ust"]["asOf"]) if "ust" in out else None)),
              ("usCPI", cpi_block), ("usPCE", pce_block), ("ezECB", ecb_block), ("esEuribor", euribor_block),
              ("usSOFR", sofr_block), ("mxTIIE", sie_tiie_block), ("xasset", xasset_block),
              ("mxCetes", lambda: sie_cetes_block(dt.date.fromisoformat(out["ust"]["asOf"]) if "ust" in out else None))]
    for key, fn in blocks:
        try:
            out[key] = fn()
            log(key, "ok")
        except Exception as e:
            log(key, "failed:", repr(e))
            out["errors"].append(f"{key}: {repr(e)[:200]}")
    if "usCPI" in out or "usPCE" in out:  # one combined block for the brief
        out["usInflation"] = dict(out.get("usCPI", {}), **out.get("usPCE", {}))
    with open(os.path.join(DATA, "markets.json"), "w") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    if len(out["errors"]) == len(blocks):
        sys.exit(1)


if __name__ == "__main__":
    main()
