"""
Singapore Government Securities for the "SG bills & bonds" tab: T-bills, SGS bonds, Cash Management T-bills and
Singapore Savings Bonds (SSB).

Writes data/sgs.json with
  - every auction / SSB issue of the past 6 months (dates, issue code, cut-off / median yield, coupon, bid-to-cover),
  - the ones MAS has announced but not yet held,
  - estimated ones for the next 6 months (no issue code, no rate), replaced once MAS announces them.

Source: MAS's bonds and bills data service (the one MAS's own T-bill and SSB pages read), free, no key:
  https://eservices.mas.gov.sg/statistics/api/v1/bondsandbills/m/  listbondsandbills, listsavingbonds,
  savingbondsinterest. MAS Bills and MAS FRNs are left out (MAS-issued, not SGS).
If MAS cannot be read, the saved file is kept unchanged.

Estimates
  - T-bills / bonds: last year's auction of the same product and tenor, 52 weeks later (same weekday), and for
    6-month T-bills also the usual gap between recent auctions. Weekends are moved to Monday.
  - SSB: one issue a month, dates one month after the last issue.
"""
import json
import re
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "data" / "sgs.json"
BASE = "https://eservices.mas.gov.sg/statistics/api/v1/bondsandbills/m/"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "application/json", "Referer": "https://www.mas.gov.sg/"}
TODAY = date.today()
SHOW_FROM = TODAY - timedelta(days=183)
FETCH_FROM = TODAY - timedelta(days=560)
EST_TO = TODAY + timedelta(days=183)
NOTES = []


def get_json(url, timeout=90):
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(4 * (attempt + 1))
    raise last


def records(j):
    """The biggest list of dicts anywhere in the reply."""
    best = []

    def walk(x):
        nonlocal best
        if isinstance(x, list):
            if x and all(isinstance(i, dict) for i in x) and len(x) > len(best):
                best = x
            for i in x:
                walk(i)
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
    walk(j)
    return best


def fetch(endpoint, params):
    url = BASE + endpoint + "?" + urllib.parse.urlencode(params)
    return records(get_json(url))


def d10(v):
    """'2026-12-22', '2026-12-22T00:00:00', '22/12/2026' or '22 Dec 2026' -> '2026-12-22'."""
    if not v or not isinstance(v, str):
        return None
    v = v.strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})", v)
    if m:
        return m.group(1)
    for f in ("%d/%m/%Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(v, f).date().isoformat()
        except ValueError:
            pass
    return None


def num(v):
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def pick(rec, *names):
    low = {k.lower(): v for k, v in rec.items()}
    for n in names:
        v = low.get(n.lower())
        if v not in (None, "", "null", "None"):
            return v
    return None


def bday(d):
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def add_months(d, n):
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    for day in (d.day, 30, 29, 28):
        try:
            return date(y, m, day)
        except ValueError:
            continue


# ---------- T-bills, CMTBs and bonds ----------

def norm_auction(rec):
    code = (pick(rec, "issue_code", "issueCode") or "").strip()
    auc = d10(pick(rec, "auction_date", "auctionDate", "tender_date"))
    iss = d10(pick(rec, "issue_date", "issueDate"))
    mat = d10(pick(rec, "maturity_date", "maturityDate"))
    if not code or not auc:
        return None
    ind = (pick(rec, "bill_bond_ind", "product_type", "type") or "").lower()
    if code[:2] in ("MD", "ML", "MF") or "mas bill" in ind or "frn" in ind:
        return None                                     # MAS Bills / MAS FRN: not SGS
    days = (date.fromisoformat(mat) - date.fromisoformat(iss)).days if (mat and iss) else None
    if "bill" in ind or code[:1] == "B" or (days is not None and days < 400 and not code.startswith("N")):
        if days is not None and 170 <= days <= 190:
            p, ten = "T-bill", "6-month"
        elif days is not None and 355 <= days <= 375:
            p, ten = "T-bill", "1-year"
        else:
            p, ten = "CMTB", (f"{days}-day" if days else "CMTB")
    else:
        p = "SGS bond"
        tn = num(pick(rec, "auction_tenor", "original_tenor", "tenor"))
        if tn is None and days:
            tn = days / 365.25
        ten = f"{int(round(tn))}-year" if tn else "bond"
    sub = ""
    rate = num(pick(rec, "rate", "coupon", "coupon_rate"))
    row = {"prod": p, "tenor": ten, "sub": sub if p == "SGS bond" else "", "code": code,
           "isin": pick(rec, "isin_code", "isin"),
           "ann": d10(pick(rec, "ann_date", "announcement_date", "announce_date")),
           "auc": auc, "iss": iss, "mat": mat,
           "cut": num(pick(rec, "cutoff_yield", "cut_off_yield")),
           "med": num(pick(rec, "median_yield")),
           "avg": num(pick(rec, "avg_yield", "average_yield")),
           "cpn": rate if (p == "SGS bond" and rate) else None,
           "btc": num(pick(rec, "bid_to_cover", "bid_to_cover_ratio")),
           "reopen": str(pick(rec, "reopened_issue", "reopening", "reopen_ind", "new_reopen") or "").lower().startswith(("y", "re"))}
    for k in ("med", "avg", "btc"):          # syndicated bonds have no median / average yield (MAS shows 0)
        if row[k] == 0:
            row[k] = None
    # MAS fills results with 0 until the auction is held
    if not row["cut"] or not num(pick(rec, "total_bids")):
        for k in ("cut", "med", "avg", "btc"):
            row[k] = None
    row["status"] = "Auctioned" if row["cut"] is not None else ("Announced" if auc >= TODAY.isoformat() else "Auctioned")
    return row


def auctions():
    rows = []
    try:
        rows = fetch("listbondsandbills", {"rows": 3000, "sort": "auction_date desc",
                                           "filters": f"auction_date:[{FETCH_FROM.isoformat()} TO *]"})
    except Exception as e:  # noqa: BLE001
        NOTES.append(f"listbondsandbills with date filter: {e.__class__.__name__}: {str(e)[:100]}")
    if not rows:
        rows = fetch("listbondsandbills", {"rows": 3000, "sort": "auction_date desc"})
    return rows


# ---------- Savings Bonds ----------

def savings():
    rows = fetch("listsavingbonds", {"rows": 40, "sort": "issue_date desc"})
    try:
        ints = fetch("savingbondsinterest", {"rows": 40, "sort": "issue_date desc"})
    except Exception as e:  # noqa: BLE001
        ints = []
        NOTES.append(f"savingbondsinterest: {e.__class__.__name__}")
    by = {(pick(r, "issue_code") or ""): r for r in ints}
    out = []
    for r in rows:
        code = (pick(r, "issue_code") or "").strip()
        if not code:
            continue
        i = by.get(code)
        if i is None:
            try:
                got = fetch("savingbondsinterest", {"rows": 1, "filters": f"issue_code:{code}"})
                i = got[0] if got else {}
            except Exception:  # noqa: BLE001
                i = {}
        auc = d10(pick(r, "last_day_to_apply")) or d10(pick(r, "tender_date"))
        y1, y10 = num(pick(i, "year1_coupon")), num(pick(i, "year10_return"))
        out.append({"prod": "SSB", "tenor": "10-year", "sub": "", "code": code, "isin": pick(r, "isin_code"),
                    "ann": d10(pick(r, "ann_date")), "auc": auc, "iss": d10(pick(r, "issue_date")),
                    "mat": d10(pick(r, "maturity_date")), "cut": y10, "med": None, "avg": None, "cpn": y1,
                    "btc": None, "reopen": False, "size": num(pick(r, "issue_size")),
                    "status": "Auctioned" if y10 is not None and auc and auc < TODAY.isoformat() else
                              ("Announced" if y10 is not None or (auc and auc >= TODAY.isoformat()) else "Auctioned")})
    return out


# ---------- estimates ----------

def estimate(rows):
    D = date.fromisoformat
    est = []
    series = {}
    for r in rows:
        if r["prod"] in ("CMTB",):
            continue
        series.setdefault((r["prod"], r["tenor"]), []).append(r)
    for (p, ten), lst in series.items():
        lst.sort(key=lambda r: r["auc"])
        real = [D(r["auc"]) for r in lst]
        if p == "SSB":
            last = lst[-1]
            k = 1
            while True:
                auc = bday(add_months(D(last["auc"]), k)) if last["auc"] else None
                if not auc or auc > EST_TO:
                    break
                iss = bday(add_months(D(last["iss"]), k)) if last["iss"] else None
                est.append({**{x: None for x in last}, "prod": p, "tenor": ten, "sub": "", "reopen": False,
                            "ann": bday(add_months(D(last["ann"]), k)).isoformat() if last["ann"] else None,
                            "auc": auc.isoformat(), "iss": iss.isoformat() if iss else None,
                            "mat": add_months(iss, 120).isoformat() if iss else None, "status": "Estimated"})
                k += 1
            continue
        cands = []
        for r in lst:
            a = D(r["auc"]) + timedelta(weeks=52)
            if TODAY < a <= EST_TO:
                cands.append((a, r))
        if p == "T-bill" and ten == "6-month" and len(real) >= 4:
            gaps = sorted((b - a).days for a, b in zip(real[-8:], real[-7:]))
            g = gaps[len(gaps) // 2]
            a, base = real[-1], lst[-1]
            while True:
                a = a + timedelta(days=g)
                if a > EST_TO:
                    break
                if a > TODAY:
                    cands.append((a, base))
        seen = []
        for a, r in sorted(cands, key=lambda x: x[0]):
            if any(abs((x - a).days) <= 5 for x in real + seen):
                continue
            seen.append(a)
            shift = (a - D(r["auc"])).days
            mv = lambda v: bday(D(v) + timedelta(days=shift)).isoformat() if v else None  # noqa: E731
            iss = mv(r["iss"])
            if p == "T-bill":
                mat = (D(iss) + (D(r["mat"]) - D(r["iss"]))).isoformat() if (iss and r["mat"] and r["iss"]) else None
            else:
                mat = None
            est.append({"prod": p, "tenor": ten, "sub": r.get("sub", ""), "code": None, "isin": None,
                        "ann": mv(r["ann"]), "auc": bday(a).isoformat(), "iss": iss, "mat": mat, "cut": None,
                        "med": None, "avg": None, "cpn": None, "btc": None, "reopen": False, "status": "Estimated"})
    return est


def main():
    status, raw_a, raw_s, rows = [], [], [], []
    try:
        raw_a = auctions()
        status.append(f"bills and bonds: {len(raw_a)} records")
    except Exception as e:  # noqa: BLE001
        status.append(f"bills and bonds FAILED ({e.__class__.__name__}: {str(e)[:120]})")
    seen = set()
    for rec in raw_a:
        r = norm_auction(rec) if isinstance(rec, dict) else None
        if r and (r["code"], r["auc"]) not in seen and r["auc"] >= FETCH_FROM.isoformat():
            seen.add((r["code"], r["auc"]))
            rows.append(r)
    try:
        ssb = savings()
        raw_s = ssb
        rows += [r for r in ssb if r["auc"]]
        status.append(f"savings bonds: {len(ssb)} issues")
    except Exception as e:  # noqa: BLE001
        status.append(f"savings bonds FAILED ({e.__class__.__name__}: {str(e)[:120]})")
    if not rows:
        print("sgs: nothing read; kept saved file. " + "; ".join(status + NOTES))
        if OUT.exists():
            try:
                old = json.loads(OUT.read_text())
                old["status"] = "; ".join(status + NOTES) + " (kept previous data)"
                old["sample"] = json.dumps(raw_a[:1])[:1500] if raw_a else old.get("sample")
                OUT.write_text(json.dumps(old, separators=(",", ":")))
            except Exception:  # noqa: BLE001
                pass
        else:
            OUT.write_text(json.dumps({"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                       "status": "; ".join(status + NOTES), "rows": [],
                                       "sample": json.dumps(raw_a[:1])[:1500] if raw_a else None}))
        return
    est = estimate(rows)
    # rows older than 6 months are kept for the chart only (SGS bonds of one tenor are auctioned once or twice a year)
    for r in rows:
        if r["auc"] < SHOW_FROM.isoformat():
            r["old"] = True
    shown = [r for r in rows if r["status"] == "Auctioned" or r["auc"] >= SHOW_FROM.isoformat()] + est
    shown.sort(key=lambda r: (r["auc"], r["prod"], r["tenor"]))
    c = Counter(r["status"] for r in shown if not r.get("old"))
    out = {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "from": SHOW_FROM.isoformat(),
           "to": EST_TO.isoformat(), "chart_from": FETCH_FROM.isoformat(), "status": "; ".join(status + NOTES), "counts": dict(c),
           "products": dict(Counter(f"{r['prod']} {r['tenor']}" for r in shown)),
           "sample": {"bills_bonds": raw_a[0] if raw_a else None},
           "rows": shown}
    OUT.write_text(json.dumps(out, separators=(",", ":"), default=str))
    print(f"sgs: {len(shown)} rows " + ", ".join(f"{k} {v}" for k, v in sorted(c.items())) + "; " + "; ".join(status + NOTES))


if __name__ == "__main__":
    main()
