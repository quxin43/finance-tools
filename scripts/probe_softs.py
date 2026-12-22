"""
One-off test: which free sources give daily prices for coffee and sugar futures?

  Arabica coffee   ICE US      (Yahoo KC=F, US cents per lb)
  Raw sugar No.11  ICE US      (Yahoo SB=F, US cents per lb)
  Robusta coffee   ICE Europe  (USD per tonne)  - not known to be on Yahoo
  White sugar No.5 ICE Europe  (USD per tonne)  - not known to be on Yahoo

Each candidate source is tried and the result (rows, first/last date, last value, % away from the CMC price, or the error) is written to
data/softs_probe.json. Nothing else is changed. Safe to delete after the test.
"""
import io
import json
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "data" / "softs_probe.json"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "*/*"}

# CMC Markets "Cash" CFD prices the user saw on 22 Dec 2026 (SGT morning); the source closest to these wins.
CMC = {"ARABICA": 299.85, "ROBUSTA": 2810.8, "RAWSUGAR": 17.187, "WHITESUGAR": 503.70,
       "USCOCOA": 5655.0, "UKCOCOA": 4638.5}

# Front month (nearest contract) only. Robusta and white sugar symbols are guesses: several are tried.
CANDIDATES = {
    "ARABICA":  {"yahoo": ["KC=F"], "stooq": ["kc.f"], "cnbc": ["@KC.1"]},
    "RAWSUGAR": {"yahoo": ["SB=F"], "stooq": ["sb.f"], "cnbc": ["@SB.1"]},
    "ROBUSTA":  {"yahoo": ["RC=F", "LRC=F", "RM=F"], "stooq": ["rc.f", "lrc.f", "rm.f"],
                 "cnbc": ["@RC.1", "@LRC.1", "@RM.1"]},
    "WHITESUGAR": {"yahoo": ["SW=F", "LSU=F", "QW=F", "WS=F"], "stooq": ["sw.f", "lsu.f", "qw.f", "ws.f"],
                   "cnbc": ["@SW.1", "@LSU.1", "@QW.1", "@WS.1"]},
    "USCOCOA":  {"yahoo": ["CC=F"], "stooq": ["cc.f"], "cnbc": ["@CC.1"]},
    "UKCOCOA":  {"yahoo": ["C=F", "LCC=F"], "stooq": ["c.f", "lcc.f"], "cnbc": ["@C.1", "@LCC.1"]},
}
# Contract months (for the table under each chart): is the 2nd and 3rd contract available?
CURVE_TEST = {"yahoo": ["KCH27.NYB", "KCK27.NYB", "SBH27.NYB", "SBK27.NYB"],
              "cnbc": ["@KC.2", "@SB.2", "@RC.2", "@RC.3", "@SW.2", "@SW.3", "@LRC.2", "@LSU.2"]}


def get(url, timeout=40):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def summary(rows, keep=True):
    """rows: list of (date str, value) sorted by date."""
    if not rows:
        return {"ok": False, "error": "no rows"}
    return {"ok": len(rows) >= 20, "_rows": rows if keep else None, "rows": len(rows), "first": rows[0][0], "last": rows[-1][0],
            "last_value": rows[-1][1], "sample": rows[-3:]}


def yahoo(t):
    import yfinance as yf
    df = yf.download(t, period="max", interval="1d", auto_adjust=False, progress=False, threads=False)
    if df is None or df.empty:
        return summary([])
    c = df["Close"]
    if hasattr(c, "columns"):
        c = c.iloc[:, 0]
    c = c.dropna()
    return summary([(d.strftime("%Y-%m-%d"), round(float(v), 4)) for d, v in c.items()], keep=True)


def stooq(s):
    txt = get(f"https://stooq.com/q/d/l/?s={s}&i=d")
    lines = [ln for ln in txt.strip().splitlines() if ln and ln[0].isdigit()]
    rows = []
    for ln in lines:
        p = ln.split(",")
        try:
            rows.append((p[0], float(p[4])))
        except (IndexError, ValueError):
            pass
    res = summary(rows)
    if not rows:
        res["error"] = "no rows; reply starts: " + txt[:120].replace("\n", " | ")
    return res


def cnbc(sym):
    txt = get("https://ts-api.cnbc.com/harmony/app/charts/5Y.json?symbol=" + urllib.request.quote(sym))
    j = json.loads(txt)
    bars = (j.get("barData") or {}).get("priceBars") or []
    rows = []
    for b in bars:
        try:
            rows.append((datetime.fromtimestamp(int(b["tradeTimeinMills"]) / 1000, timezone.utc).strftime("%Y-%m-%d"),
                         float(b["close"])))
        except (KeyError, ValueError, TypeError):
            pass
    res = summary(rows)
    if not rows:
        res["error"] = "no rows; reply starts: " + txt[:120]
    return res


def main():
    out = {"checked": datetime.now(timezone.utc).isoformat(timespec="seconds"), "results": {}}
    for key, srcs in CANDIDATES.items():
        out["results"][key] = {}
        for src, syms in srcs.items():
            fn = {"yahoo": yahoo, "stooq": stooq, "cnbc": cnbc}[src]
            for s in syms:
                try:
                    r = fn(s)
                except Exception as e:  # noqa: BLE001
                    r = {"ok": False, "error": f"{e.__class__.__name__}: {str(e)[:150]}"}
                if r.get("rows") and key in CMC:
                    r["vs_cmc_pct"] = round((r["last_value"] / CMC[key] - 1) * 100, 2)
                out["results"][key][f"{src}:{s}"] = r
                print(f"{key:10} {src}:{s:8} -> " + (f"OK {r['rows']} rows {r['first']}..{r['last']} last {r['last_value']}"
                                                     if r.get("ok") else r.get("error", f"only {r.get('rows')} rows")))
                time.sleep(1)
        good = {k: v for k, v in out["results"][key].items() if v.get("ok") and "vs_cmc_pct" in v}
        if good:
            best = min(good, key=lambda k: abs(good[k]["vs_cmc_pct"]))
            out.setdefault("best", {})[key] = {"source": best, "vs_cmc_pct": good[best]["vs_cmc_pct"],
                                               "last": good[best]["last"], "cmc": CMC[key],
                                               "history": good[best]["_rows"]}
            print(f"  best for {key}: {best} ({good[best]['vs_cmc_pct']:+.2f}% vs CMC {CMC[key]})")
    out["curve_test"] = {}
    for src, syms in CURVE_TEST.items():
        fn = {"yahoo": yahoo, "cnbc": cnbc}[src]
        for sy in syms:
            try:
                r = fn(sy)
            except Exception as e:  # noqa: BLE001
                r = {"ok": False, "error": f"{e.__class__.__name__}: {str(e)[:120]}"}
            r.pop("_rows", None)
            out["curve_test"][f"{src}:{sy}"] = r
            print(f"curve {src}:{sy} -> " + (f"OK last {r['last']} {r['last_value']}" if r.get("rows") else r.get("error", "")))
            time.sleep(1)
    for res in out["results"].values():
        for r in res.values():
            r.pop("_rows", None)
    out["cmc"] = CMC
    OUT.write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
