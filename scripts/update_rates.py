"""
Download central-bank policy rates and Singapore SORA, and write data/rates.json.

Every source is tried on its own. If one fails, that currency keeps the history already saved in
data/rates.json, and the failure is written to data/rates_status.json, so the rest still update.
History only grows: new downloads are merged with what is already saved.

Rates are stored as change points ("steps"): [date the new rate took effect, rate in %].
SORA is stored daily.

Sources
  USD  Fed funds target, upper bound   FRED DFEDTARU (from Dec 2008), DFEDTAR before that
  EUR  ECB deposit facility rate       ECB data API, series FM.D.U2.EUR.4F.KR.DFR.LEV
  GBP  Bank of England Bank Rate        BoE database, series IUDBEDR
  AUD  RBA cash rate target            RBA statistics table F1.1
  CAD  Bank of Canada target rate      Bank of Canada Valet API, series V39079
  JPY  Bank of Japan policy rate        seeded below; new decisions read from the BoJ's statements
  CNY  1-year Loan Prime Rate           China Foreign Exchange Trade System (chinamoney.com.cn); seeded below
  HKD  HKMA Base Rate                   derived from the Fed: upper bound + 0.25 (lower bound + 0.50) under the peg
  SGD  SORA, daily                      MAS statistics API
"""
import csv
import os
import io
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "rates.json"
STATUS = ROOT / "data" / "rates_status.json"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "*/*"}

META = {
    "USD": {"name": "USD (Fed funds, upper bound)", "bank": "Federal Reserve (FOMC)"},
    "EUR": {"name": "EUR (ECB deposit rate)", "bank": "European Central Bank"},
    "GBP": {"name": "GBP (BoE Bank Rate)", "bank": "Bank of England (MPC)"},
    "JPY": {"name": "JPY (BoJ policy rate)", "bank": "Bank of Japan"},
    "AUD": {"name": "AUD (RBA cash rate)", "bank": "Reserve Bank of Australia"},
    "CAD": {"name": "CAD (BoC overnight rate)", "bank": "Bank of Canada"},
    "CNY": {"name": "CNY (PBoC 1Y LPR / benchmark)", "bank": "People's Bank of China (LPR fixing)"},
    "HKD": {"name": "HKD (HKMA Base Rate)", "bank": "Hong Kong Monetary Authority"},
    "SGD": {"name": "SGD overnight SORA", "bank": "Monetary Authority of Singapore"},
}

# Decisions with no simple data feed. Dates are announcement dates.
SEED = {
    # BoJ: -0.1% from 29 Jan 2016 (applied from 16 Feb 2016); range 0-0.1% from Mar 2024 (shown as 0.1)
    "JPY": [["2016-01-29", -0.10], ["2024-03-19", 0.10], ["2024-07-31", 0.25], ["2025-01-24", 0.50],
            ["2025-12-19", 0.75], ["2026-06-16", 1.00], ["2026-09-18", 1.25]],
    # PBoC 1-year benchmark lending rate until the LPR reform, then the 1-year LPR (fixed on the 20th)
    "CNY": [["2015-10-24", 4.35], ["2019-08-20", 4.25], ["2019-09-20", 4.20], ["2019-11-20", 4.15],
            ["2020-02-20", 4.05], ["2020-04-20", 3.85], ["2021-12-20", 3.80], ["2022-01-20", 3.70],
            ["2022-08-22", 3.65], ["2023-06-20", 3.55], ["2023-08-21", 3.45], ["2024-07-22", 3.35],
            ["2024-10-21", 3.10], ["2025-05-20", 3.00]],
}

status = {}


def get(url, data=None, headers=None, timeout=60):
    h = dict(UA)
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h)
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3 * (attempt + 1))
    raise last


def num(x):
    try:
        v = float(str(x).strip())
        return v
    except ValueError:
        return None


def to_steps(points):
    """[[date, value], ...] daily or irregular -> change points only, sorted."""
    out = []
    for d, v in sorted(points):
        if v is None:
            continue
        v = round(v, 4)
        if not out or abs(out[-1][1] - v) > 1e-9:
            out.append([d, v])
    return out


# ---------------- sources ----------------

def fred(series):
    raw = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}", timeout=120).decode("utf-8", "replace")
    rows = list(csv.reader(io.StringIO(raw)))
    pts = []
    for r in rows[1:]:
        if len(r) >= 2 and re.match(r"\d{4}-\d{2}-\d{2}$", r[0]):
            pts.append([r[0], num(r[1])])
    return pts


def nyfed():
    """Daily target range from the New York Fed (effective fed funds rate records carry the target range)."""
    end = date.today().isoformat()
    js = json.loads(get("https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?"
                        f"startDate=2000-01-01&endDate={end}", timeout=120))
    pts = []
    for r in js.get("refRates", []):
        hi = num(r.get("targetRateTo")) if r.get("targetRateTo") is not None else None
        if r.get("effectiveDate") and hi is not None:
            pts.append([r["effectiveDate"], hi])
    if not pts:
        raise RuntimeError("no target range in New York Fed data")
    return pts


def usd():
    errs = []
    try:
        pts = fred("DFEDTARU")
        try:
            old = [p for p in fred("DFEDTAR") if p[0] < "2008-12-16"]
        except Exception:  # noqa: BLE001
            old = []
        return to_steps(old + pts)
    except Exception as e:  # noqa: BLE001
        errs.append(f"FRED {e.__class__.__name__}")
    try:
        return to_steps(nyfed())
    except Exception as e:  # noqa: BLE001
        errs.append(f"NY Fed {e.__class__.__name__}: {e}")
    raise RuntimeError("; ".join(errs))


def eur():
    raw = get("https://data-api.ecb.europa.eu/service/data/FM/D.U2.EUR.4F.KR.DFR.LEV?format=csvdata",
              headers={"Accept": "text/csv"}).decode("utf-8", "replace")
    rd = csv.DictReader(io.StringIO(raw))
    return to_steps([[r["TIME_PERIOD"], num(r["OBS_VALUE"])] for r in rd if r.get("TIME_PERIOD")])


def gbp():
    q = urllib.parse.urlencode({"csv.x": "yes", "Datefrom": "01/Jan/1975", "Dateto": "now", "SeriesCodes": "IUDBEDR",
                                "CSVF": "TN", "UsingCodes": "Y", "VPD": "Y", "VFD": "N"})
    raw = get("https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?" + q,
              headers={"Referer": "https://www.bankofengland.co.uk/boeapps/database/"}).decode("utf-8", "replace")
    pts = []
    for r in csv.reader(io.StringIO(raw)):
        if len(r) >= 2:
            try:
                d = datetime.strptime(r[0].strip(), "%d %b %Y").date().isoformat()
            except ValueError:
                continue
            pts.append([d, num(r[1])])
    if not pts:
        raise RuntimeError("no rows in BoE CSV: " + raw[:200].replace("\n", " "))
    return to_steps(pts)


AUD_NOTE = []


def aud():
    """Cash rate target: RBA's cash-rate page (every change since 1990), else the daily table F1."""
    try:
        s = aud_page()
        AUD_NOTE.append("from RBA cash-rate page")
        return s
    except Exception as e:  # noqa: BLE001
        first = f"cash-rate page: {e.__class__.__name__}: {str(e)[:150]}"
        AUD_NOTE.append(first)
    s = aud_table("f1-data.csv", first)   # F1 = daily money-market rates; F1.1 is monthly averages
    AUD_NOTE.append("used daily table F1")
    return s


def aud_table(name, first):
    raw = get("https://www.rba.gov.au/statistics/tables/csv/" + name).decode("utf-8-sig", "replace")
    rows = list(csv.reader(io.StringIO(raw)))
    col = None
    for r in rows[:15]:
        for i, c in enumerate(r):
            if c.strip() == "FIRMMCRTD":
                col = i
        if col is not None:
            break
    if col is None:
        raise RuntimeError(first + "; F1.1: cash rate column not found; first rows: "
                           + " | ".join(",".join(r[:4]) for r in rows[:6])[:300])
    pts = []
    for r in rows:
        if len(r) > col:
            for fmt in ("%d-%b-%Y", "%d/%m/%Y"):
                try:
                    d = datetime.strptime(r[0].strip(), fmt).date().isoformat()
                    break
                except ValueError:
                    d = None
            if d:
                pts.append([d, num(r[col])])
    return to_steps(pts)


def aud_page():
    """RBA's cash rate target page: a table of every change since 1990 (effective date, change, new rate)."""
    html = get("https://www.rba.gov.au/statistics/cash-rate/").decode("utf-8", "replace")
    pts = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        cells = [re.sub(r"<[^>]+>|&nbsp;", " ", c).strip() for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)]
        if len(cells) >= 3:
            try:
                d = datetime.strptime(cells[0], "%d %b %Y").date().isoformat()
            except ValueError:
                continue
            v = num(cells[-1].split()[0]) if cells[-1] else None
            if v is not None:
                pts.append([d, v])
    if len(pts) < 20:
        raise RuntimeError(f"only {len(pts)} rows read")
    return to_steps(pts)


def cad():
    js = json.loads(get("https://www.bankofcanada.ca/valet/observations/V39079/json"))
    return to_steps([[o["d"], num(o["V39079"]["v"])] for o in js["observations"] if "V39079" in o])


def jpy(prev):
    """Seed + the newest decision found in the BoJ's "Monetary Policy Releases" list for this year (or last year)."""
    steps = to_steps(SEED["JPY"] + (prev or []))
    note = "seed"
    try:
        yr = date.today().year
        links = []
        for y in (yr, yr - 1):
            try:
                html = get(f"https://www.boj.or.jp/en/mopo/mpmdeci/mpr_{y}/index.htm").decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                continue
            links += [(y, m) for m in set(re.findall(r'k(\d{6})a\.pdf', html))]
            if links:
                break
        note = f"BoJ releases page read, {len(links)} PDF links found"
        tried = 0
        for y, ymd in sorted(links, key=lambda t: t[1], reverse=True):
            if tried >= 6:
                break
            tried += 1
            text = pdf_text(get(f"https://www.boj.or.jp/en/mopo/mpmdeci/mpr_{y}/k{ymd}a.pdf"))
            m = re.search(r"at around\s+([0-9.]+)\s*percent", text)
            if not m or "Monetary Policy Meeting" not in text:
                continue           # not a policy statement (e.g. an operations timetable)
            d = f"20{ymd[:2]}-{ymd[2:4]}-{ymd[4:6]}"
            rate = float(m.group(1))
            if d > steps[-1][0] and abs(rate - steps[-1][1]) > 1e-9:
                steps.append([d, rate])
            note = f"read BoJ statement {d}: {rate}%"
            break
        else:
            if links:
                note += "; no policy statement with a rate in the newest PDFs"
    except Exception as e:  # noqa: BLE001
        note = f"BoJ page not read ({e.__class__.__name__}: {e}); kept saved values"
    return to_steps(steps), note


def pdf_text(b):
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    r = PdfReader(io.BytesIO(b))
    return " ".join((p.extract_text() or "") for p in r.pages[:3])


def cny(prev):
    steps = to_steps(SEED["CNY"] + (prev or []))
    note = "seed"
    try:
        end = date.today().isoformat()
        url = ("https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/LprHis?lang=EN&strStartDate=2019-08-20"
               f"&strEndDate={end}")
        raw = get(url, data=b"", headers={"Referer": "https://www.chinamoney.com.cn/english/bmklpr/",
                                          "X-Requested-With": "XMLHttpRequest"})
        try:
            js = json.loads(raw)
        except ValueError:
            raise RuntimeError("not JSON: " + raw[:150].decode("utf-8", "replace"))
        recs = (js or {}).get("records") or ((js or {}).get("data") or {}).get("records") or []
        if not recs:
            raise RuntimeError("no records; reply starts: " + json.dumps(js)[:250])
        pts = []
        for rec in recs:
            d = None
            for k, v in rec.items():
                s = str(v)
                if re.match(r"\d{4}-\d{2}-\d{2}$", s):
                    d = s
                elif re.match(r"\d{2}/\d{2}/\d{4}$", s):
                    d = datetime.strptime(s, "%d/%m/%Y").date().isoformat()
            v1 = next((num(v) for k, v in rec.items() if k.upper().replace("_", "") in ("1Y", "LPR1Y", "SHIBOR1Y")), None)
            if d and v1 is not None:
                pts.append([d, v1])
        if pts:
            steps = to_steps([p for p in SEED["CNY"] if p[0] < "2019-08-20"] + pts)
            note = f"read {len(pts)} LPR fixings"
        else:
            note = "LPR page read but no fixings found; kept saved values. Keys: " + ",".join(list(recs[0].keys())[:8]) if recs else "LPR page returned no records"
    except Exception as e:  # noqa: BLE001
        note = f"LPR history not read ({e.__class__.__name__}: {str(e)[:300]})"
        try:  # the latest fixing alone
            js = json.loads(get("https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/currency/bk-lpr.json",
                                headers={"Referer": "https://www.chinamoney.com.cn/english/bmklpr/"}))
            d = str(((js.get("data") or {}).get("showDateCN") or ""))[:10]
            v1 = None
            for rec in js.get("records") or []:
                if str(rec.get("termCode", "")).upper() == "1Y":
                    v1 = num(rec.get("shibor") or rec.get("lpr") or rec.get("rate"))
            if re.match(r"\d{4}-\d{2}-\d{2}$", d) and v1 is not None:
                steps = to_steps(steps + [[d, v1]])
                note += f"; latest fixing read: {v1}% on {d}"
            else:
                note += "; latest file: " + json.dumps(js)[:250]
        except Exception as e2:  # noqa: BLE001
            note += f"; latest fixing not read ({e2.__class__.__name__}: {str(e2)[:150]}); kept saved values"
    return steps, note


def hkd(usd_steps):
    # Base Rate = Fed funds lower bound + 0.50 (= upper bound + 0.25) since 26 Mar 2009; announced the day after the Fed
    out = []
    for d, v in usd_steps:
        if d < "2009-03-26":
            continue
        dd = (date.fromisoformat(d) + timedelta(days=1)).isoformat()
        out.append([dd, round(v + 0.25, 4)])
    return to_steps(out)


def find_records(js):
    """Return the first list of dicts found in a JSON reply."""
    if isinstance(js, list) and js and isinstance(js[0], dict):
        return js
    if isinstance(js, dict):
        for v in js.values():
            r = find_records(v)
            if r:
                return r
    return []


def sgd_gateway(key):
    base = ("https://eservices.mas.gov.sg/apimg-gw/server/monthly_statistical_bulletin_non610mssql/"
            "domestic_interest_rates_daily/views/domestic_interest_rates_daily")
    pts = {}
    shape = ""
    for q in ("?limit=10000&offset=0", "?pageSize=10000", ""):
        raw = get(base + q, headers={"KeyId": key, "Accept": "application/json"}, timeout=120)
        js = json.loads(raw)
        recs = find_records(js)
        shape = json.dumps(js)[:300]
        for rec in recs:
            low = {k.lower(): v for k, v in rec.items()}
            d = next((str(v)[:10] for k, v in low.items() if ("end_of_day" in k or k in ("date", "value_date", "end_of_period"))
                      and re.match(r"\d{4}-\d{2}-\d{2}", str(v))), None)
            v = next((num(v) for k, v in low.items() if k in ("sora", "sora_overnight", "sora_rate")), None)
            if d and v is not None:
                pts[d] = v
        if pts:
            return sorted([[d, v] for d, v in pts.items()])
    raise RuntimeError("MAS gateway reply had no SORA records; starts: " + shape)


def sgd():
    """Daily SORA from MAS: the API gateway with a free key (secret MAS_API_KEY), else the old keyless API."""
    tried = []
    key = os.environ.get("MAS_API_KEY", "").strip()
    if key:
        try:
            return sgd_gateway(key)
        except Exception as e:  # noqa: BLE001
            tried.append(f"gateway: {e.__class__.__name__}: {str(e)[:300]}")
    else:
        tried.append("no MAS_API_KEY secret set")
    for url in (
        "https://eservices.mas.gov.sg/api/action/datastore/search.json?resource_id=9a0bf149-308c-4bd2-832d-76c8e6cb47ed"
        "&limit=1000&fields=end_of_day,sora&sort=end_of_day%20desc&offset={off}",
    ):
        try:
            pts, off = [], 0
            while True:
                js = json.loads(get(url.format(off=off)))
                recs = js.get("result", {}).get("records", [])
                for rec in recs:
                    v = num(rec.get("sora"))
                    if rec.get("end_of_day") and v is not None:
                        pts.append([rec["end_of_day"][:10], v])
                if len(recs) < 1000 or off > 20000:
                    break
                off += 1000
            if pts:
                return sorted(pts)
            tried.append(url[:60] + ": no records")
        except Exception as e:  # noqa: BLE001
            tried.append(f"{url[:60]}: {e.__class__.__name__}: {e}")
    raise RuntimeError("; ".join(tried))


# ---------------- main ----------------

def merge_steps(old, new):
    """History only grows: keep old points before the first new date, then the new series."""
    if not new:
        return old or []
    first = new[0][0]
    return to_steps([p for p in (old or []) if p[0] < first] + new)


def main():
    prev = {}
    if OUT.exists():
        try:
            prev = json.loads(OUT.read_text())
        except Exception:  # noqa: BLE001
            prev = {}
    psteps = prev.get("steps", {})
    if prev.get("v", 1) < 2:       # v1 saved monthly AUD averages by mistake: start AUD again
        psteps.pop("AUD", None)
    steps = {}
    for k, fn in (("USD", usd), ("EUR", eur), ("GBP", gbp), ("AUD", aud), ("CAD", cad)):
        try:
            s = fn()
            steps[k] = merge_steps(psteps.get(k), s)
            status[k] = f"ok: {len(s)} rate changes, latest {s[-1][1]}% from {s[-1][0]}" + (
                f" ({'; '.join(AUD_NOTE)})" if k == "AUD" else "")
        except Exception as e:  # noqa: BLE001
            steps[k] = psteps.get(k, [])
            status[k] = f"FAILED ({e.__class__.__name__}: {str(e)[:200]}); kept {len(steps[k])} saved points"
    steps["JPY"], status["JPY"] = jpy(psteps.get("JPY"))
    steps["CNY"], status["CNY"] = cny(psteps.get("CNY"))
    steps["HKD"] = hkd(steps.get("USD", [])) or psteps.get("HKD", [])
    status["HKD"] = f"derived from USD: {len(steps['HKD'])} points"
    try:
        s = sgd()
        old = prev.get("sora", [])
        first = s[0][0]
        sora = sorted({d: v for d, v in ([p for p in old if p[0] < first] + s)}.items())
        sora = [[d, v] for d, v in sora]
        status["SGD"] = f"ok: {len(s)} daily SORA values, latest {s[-1][1]}% on {s[-1][0]}"
    except Exception as e:  # noqa: BLE001
        sora = prev.get("sora", [])
        status["SGD"] = f"FAILED ({e.__class__.__name__}: {str(e)[:300]}); kept {len(sora)} saved values"

    out = {"v": 2, "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "meta": META,
           "steps": steps, "sora": sora}
    OUT.write_text(json.dumps(out, separators=(",", ":")))
    STATUS.write_text(json.dumps({"generated": out["generated"], "status": status}, indent=1))
    for k, v in status.items():
        print(f"{k}: {v}")
    # Meeting calendar (data/rate_calendar.json): its own script; a failure here never affects the rates
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import update_calendar
        update_calendar.main()
    except Exception as e:  # noqa: BLE001
        print(f"calendar update failed: {e.__class__.__name__}: {e}")


if __name__ == "__main__":
    main()
