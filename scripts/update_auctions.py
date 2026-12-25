"""
US Treasury auctions for the "Treasury auctions" tab: bills, notes, bonds, TIPS, FRNs and cash management bills.

Writes data/auctions.json with
  - every auction of the past 6 months (dates, CUSIP, high rate / investment rate / high yield, coupon),
  - every auction Treasury has announced but not yet held,
  - estimated auctions for the next 6 months (no CUSIP, no rate), replaced by the real ones once announced.

Source: TreasuryDirect's auction data service (TA_WS), free, no key. If it fails, the saved file is kept unchanged.
(Treasury's Fiscal Data "auctions_query" table is not used: in Dec 2026 it stopped at Oct 2026, without rates.)

Estimates
  - Bills (weekly; 52-week every 4 weeks): the weekday each term usually uses for announcement, auction and issue,
    stepped forward week by week and moved to the next business day past US federal holidays.
  - Notes, bonds, TIPS and FRNs: last year's auction of the same term, 52 weeks later (same weekday); the issue
    date is the same calendar day one year later. A real announced auction within 10 days replaces the estimate.
"""
import json
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "data" / "auctions.json"
UA = {"User-Agent": "Mozilla/5.0 (finance-tools data update; GitHub Actions)", "Accept": "application/json"}
TODAY = date.today()
REASONS = Counter()   # why records could not be read (saved in the output for checking)
SHOW_FROM = TODAY - timedelta(days=183)      # rows shown on the page
FETCH_FROM = TODAY - timedelta(days=560)     # last year's coupon auctions are needed for the estimates
EST_TO = TODAY + timedelta(days=183)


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


def d10(v):
    """'2026-12-22T00:00:00', '2026-12-22' or '12/22/2026' -> '2026-12-22'."""
    if not v or not isinstance(v, str) or len(v) < 8 or v[:4] in ("null", "0001"):
        return None
    for f in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(v.strip()[:10].split(" ")[0], f).date().isoformat()
        except ValueError:
            pass
    return None


def num(v):
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def yes(v):
    return str(v).strip().lower() in ("yes", "y", "true", "1")


def pick(rec, *names):
    """First non-empty field among several possible names (case-insensitive)."""
    low = {k.lower(): v for k, v in rec.items()}
    for n in names:
        v = low.get(n.lower())
        if v not in (None, "", "null", "None"):
            return v
    return None


def norm(rec):
    """One auction record from either source, in the page's format."""
    stype = pick(rec, "securityType", "security_type") or ""
    kind = pick(rec, "type") or ""
    if yes(pick(rec, "cashManagementBillCMB", "cash_management_bill_ind", "cash_management_bill_cmb")) or "CMB" in (kind + stype):
        t = "CMB"
    elif yes(pick(rec, "tips", "tips_ind")) or "TIPS" in (kind + stype):
        t = "TIPS"
    elif yes(pick(rec, "floatingRate", "floating_rate", "floating_rate_ind")) or "FRN" in (kind + stype):
        t = "FRN"
    else:
        t = stype.split()[0] if stype else (kind.split()[0] if kind else "")
    if t not in ("Bill", "Note", "Bond", "CMB", "TIPS", "FRN"):
        # type field missing or named differently: work it out from the term ("13-Week", "10-Year")
        st = (pick(rec, "securityTerm", "security_term") or "").lower()
        if "week" in st or "day" in st:
            t = "Bill"
        elif "year" in st:
            try:
                t = "Bond" if int(st.split("-")[0]) >= 20 else "Note"
            except ValueError:
                t = "Note"
        else:
            REASONS["type"] += 1
            return None
    # Bills: their own term (a 13-week bill can reopen a 26-week CUSIP). Notes and bonds: the original term
    # (a reopened 10-year note is still a "10-Year", even when it has 9 years 11 months left).
    own = pick(rec, "securityTerm", "security_term") or ""
    orig = pick(rec, "originalSecurityTerm", "original_security_term") or ""
    term = own if t in ("Bill", "CMB") else (orig or own)
    row = {
        "type": t,
        "term": term.strip(),
        "sterm": (pick(rec, "securityTerm", "security_term") or term).strip(),
        "cusip": pick(rec, "cusip"),
        "ann": d10(pick(rec, "announcementDate", "announcemt_date", "announcement_date")),
        "auc": d10(pick(rec, "auctionDate", "competitiveAuctionCloseDate", "auction_date")),
        "iss": d10(pick(rec, "issueDate", "issue_date")),
        "mat": d10(pick(rec, "maturityDate", "maturity_date")),
        "rate": num(pick(rec, "highDiscountRate", "high_discnt_rate", "high_discount_rate")
                    or (pick(rec, "highRate") if t in ("Bill", "CMB") else None)),
        "inv": num(pick(rec, "highInvestmentRate", "investmentRate", "high_investment_rate")),
        "yld": num(pick(rec, "highYield", "high_yield")
                   or (pick(rec, "highRate") if t not in ("Bill", "CMB", "FRN") else None)),
        "cpn": num(pick(rec, "interestRate", "couponRate", "int_rate", "interest_rate")),
        "margin": num(pick(rec, "highDiscountMargin", "highMargin", "high_discnt_margin", "high_discount_margin")),
        "reopen": yes(pick(rec, "reopening", "reopening_ind")),
    }
    if not row["auc"]:
        REASONS["auction date"] += 1
        return None
    done = any(row[k] is not None for k in ("rate", "inv", "yld", "margin"))
    row["status"] = "Auctioned" if done else "Announced"
    if row["status"] == "Announced" and row["auc"] < TODAY.isoformat():
        row["status"] = "Auctioned"   # held, results not in this record
    return row


def from_treasurydirect():
    """TreasuryDirect's full auction history ('search', about 10,000 rows, newest kept), plus the 'announced' list.
    Notes from Dec 2026: 'search' ignores date filters and returns everything, so the script filters by date
    itself; 'auctioned' only lists securities not yet matured, so it is used only if 'search' fails."""
    base = "https://www.treasurydirect.gov/TA_WS/securities/"
    rows, errs = [], []
    try:
        got = get_json(base + "search?format=json", timeout=180)
        got = got if isinstance(got, list) else []
        lo = FETCH_FROM.isoformat()
        rows += [r for r in got if isinstance(r, dict)
                 and (d10(pick(r, "auctionDate", "competitiveAuctionCloseDate")) or "") >= lo]
    except Exception as e:  # noqa: BLE001
        errs.append(f"search: {e}")
    if not rows:
        for t, days in (("Bill", 200), ("CMB", 200), ("Note", 560), ("Bond", 560), ("TIPS", 560), ("FRN", 560)):
            try:
                got = get_json(base + f"auctioned?format=json&type={t}&days={days}")
                rows += got if isinstance(got, list) else []
            except Exception as e:  # noqa: BLE001
                errs.append(f"auctioned {t}: {e}")
    try:
        got = get_json(base + "announced?format=json&days=30")
        rows += got if isinstance(got, list) else []
    except Exception as e:  # noqa: BLE001
        errs.append(f"announced: {e}")
    if errs:
        print("TreasuryDirect notes: " + "; ".join(errs[:6]))
    return rows


# ---------- US federal holidays (auction days move past them) ----------

def holidays(y):
    def nth(month, weekday, n):
        d = date(y, month, 1)
        d += timedelta(days=(weekday - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)

    def last(month, weekday):
        d = date(y, month + 1, 1) - timedelta(days=1)
        return d - timedelta(days=(d.weekday() - weekday) % 7)

    def obs(d):
        return d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d
    return {obs(date(y, 1, 1)), nth(1, 0, 3), nth(2, 0, 3), last(5, 0), obs(date(y, 6, 19)), obs(date(y, 7, 4)),
            nth(9, 0, 1), nth(10, 0, 2), obs(date(y, 11, 11)), nth(11, 3, 4), obs(date(y, 12, 25))}


HOL = set().union(*(holidays(y) for y in range(TODAY.year - 2, TODAY.year + 3)))


def bday(d):
    while d.weekday() >= 5 or d in HOL:
        d += timedelta(days=1)
    return d


def add_years(d, n):
    try:
        return d.replace(year=d.year + n)
    except ValueError:
        return d.replace(year=d.year + n, day=28)


def term_len(term):
    """'13-Week' -> ('W', 13); '10-Year' -> ('Y', 10); '2-Year' etc."""
    try:
        n, unit = term.split("-", 1)
        return unit[0].upper(), int(n)
    except (ValueError, IndexError):
        return None, None


# ---------- estimates ----------

def estimate(rows):
    est = []
    D = date.fromisoformat
    series = {}
    for r in rows:
        if r["type"] == "CMB":
            continue
        series.setdefault((r["type"], r["term"]), []).append(r)
    real = {k: [D(r["auc"]) for r in v] for k, v in series.items()}

    for (t, term), lst in series.items():
        unit, n = term_len(term)
        lst.sort(key=lambda r: r["auc"])
        if t == "Bill" and unit == "W":
            step = 28 if n == 52 else 7
            recent = [r for r in lst if r["ann"] and r["iss"]][-8:]
            if len(recent) < 2:
                continue
            wd = {k: Counter(D(r[k]).weekday() for r in recent).most_common(1)[0][0] for k in ("ann", "auc", "iss")}
            # offsets (in days) of announcement and issue from the auction week's Monday
            last = D(lst[-1]["auc"])
            week = last - timedelta(days=last.weekday())
            ann_off = (D(recent[-1]["ann"]) - D(recent[-1]["auc"])).days
            iss_off = (D(recent[-1]["iss"]) - D(recent[-1]["auc"])).days
            k = 1
            while True:
                wk = week + timedelta(days=step * k)
                auc_nom = wk + timedelta(days=wd["auc"])
                if auc_nom > EST_TO:
                    break
                k += 1
                if any(abs((a - auc_nom).days) <= 3 for a in real[(t, term)]):
                    continue
                auc = bday(auc_nom)
                ann = auc_nom + timedelta(days=ann_off)
                ann = ann if (ann.weekday() < 5 and ann not in HOL) else bday(ann)
                iss = bday(auc_nom + timedelta(days=iss_off))
                mat = iss + timedelta(weeks=n)
                est.append({"type": t, "term": term, "sterm": term, "cusip": None, "ann": ann.isoformat(),
                            "auc": auc.isoformat(), "iss": iss.isoformat(), "mat": mat.isoformat(), "rate": None,
                            "inv": None, "yld": None, "cpn": None, "margin": None, "reopen": False, "status": "Estimated"})
        elif t in ("Note", "Bond", "TIPS", "FRN") and unit in ("Y", "W"):
            for r in lst:
                auc = D(r["auc"]) + timedelta(weeks=52)
                if auc <= TODAY or auc > EST_TO or not r["iss"]:
                    continue
                if any(abs((a - auc).days) <= 10 for a in real[(t, term)]):
                    continue
                auc = bday(auc)
                ann = bday(D(r["ann"]) + timedelta(weeks=52)) if r["ann"] else None
                iss = bday(add_years(D(r["iss"]), 1))
                mat = add_years(D(r["mat"]), 1) if r["mat"] else None
                est.append({"type": t, "term": term, "sterm": r["sterm"] if r["reopen"] else term, "cusip": None,
                            "ann": ann.isoformat() if ann else None, "auc": auc.isoformat(), "iss": iss.isoformat(),
                            "mat": mat.isoformat() if mat else None, "rate": None, "inv": None, "yld": None,
                            "cpn": None, "margin": None, "reopen": r["reopen"], "status": "Estimated"})
    return est


def main():
    status, raw, source = [], None, None
    for name, fn in (("TreasuryDirect", from_treasurydirect),):
        try:
            got = fn()
            if got:
                raw, source = got, name
                status.append(f"{name}: {len(got)} records")
                break
            status.append(f"{name}: no records")
        except Exception as e:  # noqa: BLE001
            status.append(f"{name} FAILED ({e.__class__.__name__}: {str(e)[:120]})")
    if not raw:
        print("auctions: no source worked; kept saved file. " + "; ".join(status))
        return

    seen, rows, skipped = {}, [], 0
    for rec in raw:
        r = norm(rec) if isinstance(rec, dict) else None
        if not r:
            skipped += 1
            continue
        key = (r["cusip"], r["auc"])
        old = seen.get(key)
        if old is None:
            seen[key] = r
            rows.append(r)
        elif old["status"] != "Auctioned" and r["status"] == "Auctioned":
            old.update(r)            # keep the record that has the results
    est = estimate(rows)
    shown = [r for r in rows if r["auc"] >= SHOW_FROM.isoformat()] + est
    shown.sort(key=lambda r: (r["auc"], r["type"], r["term"]))
    c = Counter(r["status"] for r in shown)
    out = {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source": source,
           "from": SHOW_FROM.isoformat(), "to": EST_TO.isoformat(), "status": "; ".join(status),
           "counts": dict(c), "skipped": skipped, "skip_reasons": dict(REASONS),
           "sample": ({k: v for k, v in raw[0].items() if v not in ("", None)} if raw and isinstance(raw[0], dict) else None),
           "rows": shown}
    OUT.write_text(json.dumps(out, separators=(",", ":")))
    print(f"auctions: {source}; {len(shown)} rows " + ", ".join(f"{k} {v}" for k, v in sorted(c.items()))
          + "; types " + ", ".join(f"{k} {v}" for k, v in sorted(Counter(r['type'] for r in shown).items())))


if __name__ == "__main__":
    main()
