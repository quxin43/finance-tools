"""
Keep data/rate_calendar.json up to date: the scheduled decision dates of each central bank.

Each bank's own calendar page is read. Only FUTURE dates are changed: for every year a page covers,
new dates read from the page are added, and a date on file is replaced when the page shows the
meeting moved (another date within 14 days). Past dates are never touched. If a page cannot be read, the dates on file
are kept and the reason is written to the "status" part of the file.

  USD  federalreserve.gov FOMC calendar (a meeting marked as a strategy meeting has no decision)
  EUR  ECB Governing Council meeting calendar (day 2 of each monetary policy meeting)
  GBP  Bank of England upcoming MPC dates
  JPY  Bank of Japan MPM schedule (second day of each meeting)
  AUD  RBA calendar / board meeting schedule (second day of each meeting)
  CAD  Bank of Canada upcoming events (interest rate announcements)
  CNY  LPR: the 20th of each month, next weekday if it falls on a weekend (computed, no download)
  HKD  the day after each Fed decision
  SGD  MAS: next statement date from the advance release calendar; new statements from the list of
       past monetary policy decisions
"""
import html as htmllib
import json
import re
import sys
import time
import urllib.request
from datetime import date, timedelta, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CAL = ROOT / "data" / "rate_calendar.json"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,*/*", "Accept-Language": "en"}
MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"])}
MON_RE = r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"


def mon(s):
    s = s.lower().rstrip(".")
    for k, v in MONTHS.items():
        if k.startswith(s[:3]):
            return v
    raise ValueError(s)


def get(url, timeout=60):
    req = urllib.request.Request(url, headers=UA)
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3 * (attempt + 1))
    raise last


def text_of(html):
    html = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|td|th|h\d|dt|dd|span|a)>", "\n", html)
    t = htmllib.unescape(re.sub(r"<[^>]+>", " ", html)).replace("\xa0", " ")
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t)


def D(y, m, d):
    return date(int(y), int(m), int(d))


# ---------- one reader per bank: each returns a set of decision dates ----------

def fed():
    t = text_of(get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"))
    out = set()
    parts = re.split(r"(20\d\d) FOMC Meetings", t)
    for i in range(1, len(parts) - 1, 2):
        y, body = int(parts[i]), parts[i + 1]
        for m in re.finditer(r"\b(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)(?:/([A-Z][a-z]+))?\s+(\d{1,2})(?:-(\d{1,2}))?\*?\s*\n(?=([^\n]*\n[^\n]*))", body):
            m1, m2, d1, d2, after = m.groups()
            try:
                month = mon(m2 or m1)
            except ValueError:
                continue
            if "strategy" in after.lower() or "notation" in after.lower() or "unscheduled" in after.lower():
                continue
            out.add(D(y, month, d2 or d1))
    return out


def ecb():
    t = text_of(get("https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html"))
    out = set()
    chunks = re.split(r"(\d{2}/\d{2}/\d{4})", t)
    for i in range(1, len(chunks) - 1, 2):
        desc = chunks[i + 1].lower()[:300]
        if "monetary policy meeting" in desc and ("day 2" in desc or "press conference" in desc):
            d, m, y = chunks[i].split("/")
            out.add(D(y, m, d))
    return out


def boe():
    t = text_of(get("https://www.bankofengland.co.uk/monetary-policy/upcoming-mpc-dates"))
    out, year = set(), None
    for tok in re.finditer(r"\b(20\d\d)\b|(Monday|Tuesday|Wednesday|Thursday|Friday)\s+(\d{1,2})\s+" + MON_RE, t):
        if tok.group(1):
            year = int(tok.group(1))
        elif year:
            out.add(D(year, mon(tok.group(4)), tok.group(3)))
    return out


def boj():
    html = get("https://www.boj.or.jp/en/mopo/mpmsche_minu/index.htm")
    out = set()
    for tm in re.finditer(r"(?is)<table.*?</table>", html):
        before = text_of(html[max(0, tm.start() - 600):tm.start()])
        ys = re.findall(r"\b(20\d\d)\b", before)
        if not ys:
            continue
        y = int(ys[-1])
        for row in re.findall(r"(?is)<tr.*?</tr>", tm.group(0)):
            cells = re.findall(r"(?is)<t[hd][^>]*>(.*?)</t[hd]>", row)
            if not cells:
                continue
            c = text_of(cells[0]).replace("\n", " ")
            m = re.search(MON_RE + r"\s*(\d{1,2})\s*\([^)]*\)\s*,\s*(?:" + MON_RE + r"\s*)?(\d{1,2})\s*\(", c)
            if m:
                month = mon(m.group(3) or m.group(1))
                out.add(D(y, month, m.group(4)))
    return out


def rba():
    out = set()
    rng = r"(\d{1,2})\s*(?:" + MON_RE + r"\s*(?:20\d\d)?\s*)?[–-]\s*(\d{1,2})\s+" + MON_RE + r"\s+(20\d\d)"
    errs = []
    for url in ("https://www.rba.gov.au/schedules-events/calendar/",
                "https://www.rba.gov.au/schedules-events/board-meeting-schedules.html"):
        try:
            t = text_of(get(url))
        except Exception as e:  # noqa: BLE001
            errs.append(f"{url.split('/')[-1] or 'calendar'}: {e.__class__.__name__}")
            continue
        cal = "calendar/" in url
        for m in re.finditer(rng, t):
            if cal:   # the nearest heading before this date range must be a board meeting
                w = t[max(0, m.start() - 250):m.start()]
                i = w.lower().rfind("monetary policy board meeting")
                if i < 0 or re.search(r"\d{1,2}\s*[–-]\s*\d", w[i:]):
                    continue
            try:
                out.add(D(m.group(5), mon(m.group(4)), m.group(3)))
            except ValueError:
                pass
    if not out and errs:
        raise RuntimeError("; ".join(errs))
    return out


def boc():
    """Several Bank of Canada pages, since some are blocked for GitHub's servers."""
    out, errs = set(), []
    pat = MON_RE + r"\s+(\d{1,2}),\s+(20\d\d)\s*\n?\s*(?:[^\n]{0,40}\n)?\s*(?:Bank of Canada )?Interest Rate Announcement"
    for url in ("https://www.bankofcanada.ca/content_type/upcoming-events/",
                "https://www.bankofcanada.ca/content_type/upcoming-events/page/2/",
                "https://www.bankofcanada.ca/content_type/upcoming-events/page/3/",
                "https://www.bankofcanada.ca/content_type/upcoming-events/feed/",
                "https://www.bankofcanada.ca/core-functions/monetary-policy/key-interest-rate/"):
        try:
            t = text_of(get(url))
        except Exception as e:  # noqa: BLE001
            errs.append(f"{url.split('bankofcanada.ca/')[1] or 'home'}: {str(e)[:40]}")
            continue
        for m in re.finditer(pat, t, re.I):
            out.add(D(m.group(3), mon(m.group(1)), m.group(2)))
        # schedule lists such as "Wednesday, January 27, 2027" on the key interest rate page
        if "key-interest-rate" in url:
            for m in re.finditer(r"Wednesday,\s+" + MON_RE + r"\s+(\d{1,2}),\s+(20\d\d)", t):
                out.add(D(m.group(3), mon(m.group(1)), m.group(2)))
    if not out:
        try:
            out |= boc_wp()
        except Exception as e:  # noqa: BLE001
            errs.append(f"wp-json: {str(e)[:120]}")
    if not out and errs:
        raise RuntimeError("; ".join(errs))
    return out


def boc_wp():
    """Bank of Canada's WordPress data feed: the yearly "schedule for policy interest rate announcements" press
    releases list every date as "Wednesday, January 27"; the year comes from the release title."""
    import urllib.parse
    out, seen = set(), 0
    for q in ("schedule policy interest rate announcements", "publishes schedule interest rate announcements"):
        for kind in ("posts", "pages", "search"):
            url = (f"https://www.bankofcanada.ca/wp-json/wp/v2/{kind}?search={urllib.parse.quote(q)}&per_page=20"
                   + ("" if kind == "search" else "&_fields=title,content,date,link"))
            try:
                items = json.loads(get(url))
            except Exception:  # noqa: BLE001
                continue
            for it in items if isinstance(items, list) else []:
                seen += 1
                title = it.get("title", "")
                title = title.get("rendered", "") if isinstance(title, dict) else str(title)
                if kind == "search":       # search results have no content: fetch the item itself
                    try:
                        it = json.loads(get(it["_links"]["self"][0]["href"]))
                    except Exception:  # noqa: BLE001
                        continue
                body = it.get("content", {})
                body = text_of(body.get("rendered", "") if isinstance(body, dict) else str(body))
                ys = re.findall(r"\b(20\d\d)\b", htmllib.unescape(title))
                if "schedule" not in title.lower() or not ys:
                    continue
                y = int(ys[0])
                # each date takes the year named in the sentence that introduces its list
                for m in re.finditer(r"Wednesday,\s+" + MON_RE + r"\s+(\d{1,2})(?:,\s+(20\d\d))?", body):
                    back = body[max(0, m.start() - 400):m.start()]
                    j = back.lower().rfind("interest rate announcement")
                    if j < 0 or re.search(r"(?i)survey|report|review", back[j:].split("\n", 1)[-1] if "\n" in back[j:] else ""):
                        continue
                    yrs = re.findall(r"\b(20\d\d)\b", back[j:]) or [str(y)]
                    out.add(D(m.group(3) or yrs[-1], mon(m.group(1)), m.group(2)))
            if out:
                return out
    if not out:
        raise RuntimeError(f"no schedule found in {seen} feed items")
    return out


def lpr(years):
    out = set()
    for y in years:
        for m in range(1, 13):
            d = date(y, m, 20)
            while d.weekday() >= 5:
                d += timedelta(days=1)
            out.add(d)
    return out


def mas_next():
    t = text_of(get("https://www.mas.gov.sg/monetary-policy/advance-release-calendar"))
    pat = r"(NLT\s+)?(\d{1,2})\s+" + MON_RE + r"\s+(20\d\d)"
    hits = [m.start() for m in re.finditer(r"Monetary Policy Statement|Statement for", t)]
    for i in hits:
        m = re.search(pat, t[i:i + 400])
        if m:
            return D(m.group(4), mon(m.group(3)), m.group(2)), bool(m.group(1))
    near = t[hits[0]:hits[0] + 150].replace("\n", " | ") if hits else t[:150].replace("\n", " | ")
    raise RuntimeError(f"next statement date not found ({len(hits)} mentions; text: {near})")


def mas_statements():
    html = get("https://www.mas.gov.sg/monetary-policy/past-monetary-policy-decisions")
    rows = []
    for row in re.findall(r"(?is)<tr.*?</tr>", html):
        cells = [text_of(c).replace("\n", " ").strip() for c in re.findall(r"(?is)<t[hd][^>]*>(.*?)</t[hd]>", row)]
        if len(cells) < 4:
            continue
        m = re.search(r"(\d{1,2})\s+" + MON_RE + r"\s+(20\d\d)", cells[0])
        if not m:
            continue
        d = D(m.group(3), mon(m.group(2)), m.group(1))
        parts = []
        for name, c in zip(("Slope", "Width", "Centre"), cells[1:4]):
            c = re.sub(r"\s+", " ", c).strip(" -–—")
            if c and not re.fullmatch(r"(?i)(no change|unchanged|nil|n\.?a\.?)", c):
                parts.append(f"{name}: {c}")
        rows.append([d.isoformat(), "; ".join(parts) if parts else "Unchanged"])
    if not rows:
        raise RuntimeError("no decisions found in the table")
    return rows


# ---------- merge ----------

def merge_future(old, new, today):
    """Keep every date on file; add new future dates from the page. A future date on file that the page
    does not show is dropped only when the page shows another date within 14 days of it (a moved meeting)."""
    new = {d for d in new if d > today and d.weekday() < 5 and d.year <= today.year + 2}
    olds = {date.fromisoformat(x) for x in old}
    if not new:
        return sorted(old), 0
    keep = {d for d in olds if d <= today or d in new or not any(abs((d - n).days) <= 14 for n in new)}
    res = keep | new
    return sorted(d.isoformat() for d in res), len(res ^ olds)


def main():
    today = date.today()
    cal = json.loads(CAL.read_text())
    meets = cal["meetings"]
    skip = set(cal.get("skip", []))
    status = {}
    for k, fn in (("USD", fed), ("EUR", ecb), ("GBP", boe), ("JPY", boj), ("AUD", rba), ("CAD", boc)):
        try:
            found = {d for d in fn() if f"{k}:{d.isoformat()}" not in skip}
            fut = sorted(d for d in found if d > today)
            meets[k], changed = merge_future(meets.get(k, []), found, today)
            status[k] = (f"ok: {len(fut)} future dates read, next {fut[0].isoformat()}, {changed} changed" if fut
                         else f"page read but no future dates found ({len(found)} dates in total); kept dates on file")
        except Exception as e:  # noqa: BLE001
            status[k] = f"FAILED ({e.__class__.__name__}: {str(e)[:150]}); kept dates on file"
    meets["CNY"], _ = merge_future(meets.get("CNY", []), lpr([today.year, today.year + 1]), today)
    meets["CNY"] = sorted(set(meets["CNY"]))
    status["CNY"] = "computed: 20th of each month (next weekday)"
    fed_dates = [d for d in meets.get("USD", [])]
    meets["HKD"] = sorted({(date.fromisoformat(d) + timedelta(days=1)).isoformat() for d in fed_dates})
    status["HKD"] = "the day after each Fed decision"

    mas = cal.setdefault("mas", {})
    notes = []
    try:
        new = mas_statements()
        have = {d for d, _ in mas.get("statements", [])}
        last = max(have) if have else "0000"
        added = [r for r in new if r[0] > last and r[0] not in have]
        mas["statements"] = sorted(mas.get("statements", []) + added)
        notes.append(f"{len(added)} new statement(s) added" if added else "no new statement")
    except Exception as e:  # noqa: BLE001
        notes.append(f"decisions table FAILED ({e.__class__.__name__}: {str(e)[:120]})")
    try:
        d, nlt = mas_next()
        if d > today:
            mas["next"] = d.isoformat()
            mas["next_note"] = (f"MAS releases its next statement no later than {d.day} {d:%b %Y}" if nlt
                                else f"MAS statement expected on {d.day} {d:%b %Y}")
            mas["next_nlt"] = nlt
        notes.append(f"next statement {d.isoformat()}")
    except Exception as e:  # noqa: BLE001
        notes.append(f"release calendar FAILED ({e.__class__.__name__}: {str(e)[:120]})")
    if mas.get("next") and mas["next"] <= today.isoformat():
        notes.append("next statement date on file has passed")
    status["SGD"] = "; ".join(notes)

    cal["updated"] = today.isoformat()
    cal["status"] = {"checked": datetime.now(timezone.utc).isoformat(timespec="seconds"), **status}
    CAL.write_text(json.dumps(cal, indent=0))
    for k, v in status.items():
        print(f"calendar {k}: {v}")


if __name__ == "__main__":
    sys.exit(main())
