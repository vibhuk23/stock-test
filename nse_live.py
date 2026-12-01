#!/usr/bin/env python3
"""
nse_live.py - scrapes public NSE data in a while loop (every 5 sec) and serves it
to Index_Paper_Trader_7_NSE_live.html.

RUN:   pip install requests
       python nse_live.py
THEN:  open  http://127.0.0.1:8765/   (the HTML is served from the same folder)

Data: NSE public website API (same data the nseindia.com pages show; may be delayed).
Covers NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY (spot + full option chain).
SENSEX / BANKEX are BSE indices, not on NSE, so the HTML keeps its old source for them.
"""
import json, os, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

DELAY = 5            # seconds between refreshes
PORT = 8765
HERE = os.path.dirname(os.path.abspath(__file__))
HTML = "Index_Paper_Trader_7_NSE_live.html"
STRIKES_EACH_SIDE = 40   # strikes kept around spot per expiry
MAX_EXPIRIES = 6

BASE = "https://www.nseindia.in"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": BASE + "/option-chain",
}
# app id -> (NSE option-chain symbol, allIndices names it may appear as, strike step)
SYMS = {
    "NIFTY":      ("NIFTY",      ["NIFTY 50"], 50),
    "BANKNIFTY":  ("BANKNIFTY",  ["NIFTY BANK"], 100),
    "FINNIFTY":   ("FINNIFTY",   ["NIFTY FINANCIAL SERVICES", "NIFTY FIN SERVICE"], 50),
    "MIDCPNIFTY": ("MIDCPNIFTY", ["NIFTY MIDCAP SELECT", "NIFTY MID SELECT"], 25),
}

session = requests.Session()
session.headers.update(HEADERS)
cookie_lock = threading.Lock()
cookie_time = 0.0

STATE = {"ts": 0, "ok": False, "err": "no data yet", "n": 0, "indices": {}, "chains": {}}
state_lock = threading.Lock()


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


def refresh_cookies(force=False):
    global cookie_time
    with cookie_lock:
        if not force and time.time() - cookie_time < 240:
            return
        session.cookies.clear()
        session.get(BASE + "/option-chain", timeout=10)
        cookie_time = time.time()


def nse_get(path):
    """GET a NSE api path, refreshing session cookies when NSE rejects us."""
    refresh_cookies()
    for attempt in range(2):
        r = session.get(BASE + path, timeout=8)
        if r.status_code in (401, 403) or not r.content.strip():
            refresh_cookies(force=True)
            continue
        r.raise_for_status()
        try:
            return r.json()
        except ValueError:
            refresh_cookies(force=True)
    raise RuntimeError("NSE blocked/empty response for " + path)


def iso_exp(s):  # '30-Dec-2026' -> '2026-12-30'
    return datetime.strptime(s, "%d-%b-%Y").strftime("%Y-%m-%d")


def num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def leg(x):
    """compact leg: [ltp, bid, ask, iv, oi, oi_change, volume, price_change]"""
    if not x:
        return [0, 0, 0, 0, 0, 0, 0, 0]
    return [num(x.get("lastPrice")), num(x.get("buyPrice1", x.get("bidprice"))),
            num(x.get("sellPrice1", x.get("askPrice"))),
            num(x.get("impliedVolatility")), num(x.get("openInterest")),
            num(x.get("changeinOpenInterest")), num(x.get("totalTradedVolume")),
            num(x.get("change"))]


def parse_chain(js, step):
    rec = js.get("records") or {}
    data = rec.get("data") or []
    if not data:
        raise RuntimeError("empty option chain")
    spot = num(rec.get("underlyingValue"))
    exps = sorted({iso_exp(d.get("expiryDates") or d["expiryDate"]) for d in data})[:MAX_EXPIRIES]
    lo, hi = spot - STRIKES_EACH_SIDE * step, spot + STRIKES_EACH_SIDE * step
    rows = {e: [] for e in exps}
    for d in data:
        e = iso_exp(d.get("expiryDates") or d["expiryDate"])
        K = d["strikePrice"]
        if e in rows and lo <= K <= hi:
            rows[e].append([K] + leg(d.get("CE")) + leg(d.get("PE")))
    for e in rows:
        rows[e].sort(key=lambda r: r[0])
    return {"spot": spot, "expiries": exps, "rows": rows}


def fetch_chain(uid):
    sym, _, step = SYMS[uid]
    contracts = nse_get("/api/option-chain-contract-info?symbol=" + sym)
    expiries = (contracts.get("expiryDates") or [])[:MAX_EXPIRIES]
    if not expiries:
        raise RuntimeError("no option-chain expiries for " + sym)

    data, spot = [], 0.0
    for expiry in expiries:
        js = nse_get("/api/option-chain-v3?type=Indices&symbol=" + sym + "&expiry=" + expiry)
        records = js.get("records") or {}
        data.extend(records.get("data") or [])
        spot = spot or num(records.get("underlyingValue"))
    return uid, parse_chain({"records": {"data": data, "underlyingValue": spot}}, step)


def fetch_indices():
    js = nse_get("/api/allIndices")
    by = {str(d.get("index", "")).upper(): d for d in js.get("data", [])}
    out = {}
    for uid, (_, names, _) in SYMS.items():
        for n in names:
            d = by.get(n)
            if d and num(d.get("last")) > 0:
                out[uid] = {"spot": num(d["last"]), "prev": num(d.get("previousClose")),
                            "open": num(d.get("open")), "high": num(d.get("high")),
                            "low": num(d.get("low"))}
                break
    return out


def scrape_once(pool):
    errs = []
    indices, chains = {}, {}
    try:
        indices = fetch_indices()
    except Exception as e:
        errs.append("indices: %s" % e)
    for fut in [pool.submit(fetch_chain, u) for u in SYMS]:
        try:
            u, c = fut.result()
            chains[u] = c
            # option-chain spot is the fallback if allIndices failed
            if u not in indices and c["spot"] > 0:
                with state_lock:
                    prev = STATE["indices"].get(u, {}).get("prev", 0)
                indices[u] = {"spot": c["spot"], "prev": prev, "open": 0, "high": 0, "low": 0}
        except Exception as e:
            errs.append("chain: %s" % e)
    with state_lock:
        # keep last good data for anything that failed this round
        STATE["indices"].update(indices)
        STATE["chains"].update(chains)
        if indices or chains:
            STATE["ts"] = int(time.time() * 1000)
            STATE["ok"] = True
        STATE["err"] = "; ".join(errs)
        STATE["n"] += 1
    return len(indices), len(chains), errs


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send(204, b"", "text/plain")

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/data":
            with state_lock:
                body = json.dumps(STATE, separators=(",", ":")).encode()
            return self._send(200, body, "application/json")
        if path in ("/", "/" + HTML):
            f = os.path.join(HERE, HTML)
            if os.path.exists(f):
                with open(f, "rb") as fh:
                    return self._send(200, fh.read(), "text/html; charset=utf-8")
            return self._send(404, ("Put %s next to nse_live.py" % HTML).encode(), "text/plain")
        self._send(404, b"not found", "text/plain")

    def log_message(self, *a):
        pass


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log("Server ready:  http://127.0.0.1:%d/   (Ctrl+C to stop)" % PORT)
    pool = ThreadPoolExecutor(max_workers=5)
    fails = 0
    while True:                                   # <- the 5 second scrape loop
        t0 = time.time()
        try:
            ni, nc, errs = scrape_once(pool)
            fails = 0 if (ni or nc) else fails + 1
            log("refresh #%d  indices=%d chains=%d %s" % (STATE["n"], ni, nc, ("| " + errs[0]) if errs else ""))
        except KeyboardInterrupt:
            raise
        except Exception as e:
            fails += 1
            log("scrape error:", e)
        wait = DELAY + min(fails, 6) * 5          # back off if NSE keeps rejecting
        time.sleep(max(0.5, wait - (time.time() - t0)))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
