"""Steady Harbor Equities, a variance-first US equities book for a week.

The entry races a fresh predicted.gg agent across five NYSE sessions
(23, 24, 28, 29 and 30 December 2026; the 24th closes early). Scoring is
MPPM at gamma 10 over the five daily splits, with paid places only for
books that beat cash. At that risk aversion, variance costs roughly five
times what mean return earns, so the strategy is built around three
ideas: only own what is already trending up, spread the risk across many
names sized by inverse volatility, and keep half the account in cash so
a bad index day is a rounding error rather than a wound.

How a cycle works
-----------------
1. Signal. Daily closes for fifteen liquid names and index ETFs come
   from the Yahoo Finance chart API. A name is eligible when its 20-day
   exponential average sits above its 60-day average and its trailing
   20-day return is positive. Both conditions must hold; a name in a
   downtrend is never bought, however cheap it looks.
2. Regime brake. SPY is the market thermometer. If SPY itself fails the
   eligibility screen, the whole book is treated as hostile weather and
   the gross cap is halved from 50% of equity to 25%, even if a few
   individual names still screen as eligible.
3. Sizing. Eligible names share the gross cap in inverse proportion to
   their 60-day realised volatility, with no single name above 7% of
   equity. Calm names carry more weight than jumpy ones, which is the
   right trade when the score punishes variance. If nothing at all is
   eligible, a 3% probe sleeve across the eight calmest names keeps the
   entry live and measurable (the race needs at least ten fills) while
   contributing almost no variance either way.
4. Exits before entries. A position down 3% from its entry price is
   closed outright. A position up 4.5% is trimmed by half, banking the
   gain and cutting the variance it can still add. A position whose
   trend flips off is sold. There is no averaging down, ever.
5. Staged deployment. Each cycle buys only half of the remaining gap to
   target weight. Over a week of half-hour cycles that spreads entry
   timing across many prints instead of betting the book on one, and
   the initial basket of buys still produces fills quickly.
6. Hours guard. Live cycles only place orders inside regular NYSE
   hours (14:30 to 21:00 UTC, and only until 18:00 UTC on the early
   close of 24 December). Outside those hours a cycle logs and waits;
   it never queues stale orders into a closed market.

Every race order is a market order in a stock, tagged
``mf1.<commit8>.<n>`` with a counter seeded from the agent's existing
orders so tags stay monotonic across restarts. The one resting BTC-USD
bind order described by PREDICTED.json never fills and is not placed by
this program. No leverage, no shorts, no options, no averaging down.

Modes
-----
* Default (sandbox): copy ``PREDICTED.json`` from ``/bot`` (or the repo
  root locally) to ``/output/PREDICTED.json``. That file is the only
  scored sandbox output. No network, no secrets.
* ``--signals``: print the current eligibility screen and target
  weights, then exit. Places no orders; safe at any hour.
* ``--live --commit8 <8hex>``: run trading cycles against predicted.gg.
  The API key is read from the ``CT_API_KEY`` environment variable only
  and is never read from, or written to, this repository.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import shutil
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# --------------------------------------------------------------------------
# Configuration. Every number here is a risk decision, so each is named.
# --------------------------------------------------------------------------

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
CHART = "https://query1.finance.yahoo.com/v8/finance/chart/"

# Fifteen liquid, high-quality names plus the two big index ETFs. Stock
# fills only, so asset-class purity holds by construction.
UNIVERSE = ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META",
            "AVGO", "JPM", "XOM", "UNH", "HD", "PG", "MA"]

GROSS_CAP = 0.50          # at most half of equity is ever invested
REGIME_GROSS_CAP = 0.25   # halved when SPY itself is not trending up
NAME_CAP = 0.07           # no single name above 7% of equity
STOP_LOSS = -0.03         # close a position 3% under its entry price
TAKE_PROFIT = 0.045       # trim half of a position up 4.5%
MIN_ORDER_USD = 25.0      # ignore dust rebalances below this size
PROBE_GROSS = 0.03        # minimum-activity sleeve when nothing trends
PROBE_NAMES = 8           # spread the probe over the eight calmest names
DEPLOY_FRACTION = 0.5     # buy half the remaining gap to target per cycle
VOL_FLOOR = 0.003         # daily vol floor, stops one calm name dominating

# Regular NYSE hours in UTC for this race week (winter, EST = UTC-5):
# 09:30-16:00 New York is 14:30-21:00 UTC. Christmas Eve closes at
# 13:00 New York, which is 18:00 UTC.
OPEN_UTC = dt.time(14, 30)
CLOSE_UTC = dt.time(21, 0)
EARLY_CLOSE_UTC = dt.time(18, 0)
EARLY_CLOSE_DATES = {dt.date(2026, 12, 24)}


# --------------------------------------------------------------------------
# Sandbox entrypoint: the grader only wants the bind file copied out.
# --------------------------------------------------------------------------

def sandbox_copy() -> int:
    """Copy PREDICTED.json to /output exactly as the grader expects."""
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    src = bot_dir / "PREDICTED.json"
    if not src.exists():  # running locally, outside the grader container
        src = Path(__file__).resolve().parent / "PREDICTED.json"
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(src, out_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"PREDICTED.json could not be copied from {src}: {exc}",
              file=sys.stderr)
        return 1
    print(f"copied {src} -> {out_dir / 'PREDICTED.json'}")
    return 0


# --------------------------------------------------------------------------
# Small HTTP helpers. Stdlib only, with an explicit browser-like user
# agent because the predicted.gg edge rejects the default Python one.
# --------------------------------------------------------------------------

BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def _request(url: str, *, method: str = "GET", key: str | None = None,
             body: dict | None = None) -> tuple[int, object]:
    """One JSON HTTP call; returns (status, parsed body or raw text)."""
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json",
               "Content-Type": "application/json",
               "User-Agent": BROWSER_UA}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            text = resp.read().decode(errors="replace")
            return resp.status, (json.loads(text) if text.strip() else {})
    except urllib.error.HTTPError as exc:
        text = exc.read().decode(errors="replace")
        try:
            return exc.code, json.loads(text)
        except json.JSONDecodeError:
            return exc.code, text


# --------------------------------------------------------------------------
# Signal layer: daily closes in, eligibility and volatility out.
# --------------------------------------------------------------------------

def ema(values: list[float], span: int) -> float:
    """Exponential moving average of a close series, oldest first."""
    alpha = 2.0 / (span + 1.0)
    out = values[0]
    for value in values[1:]:
        out = alpha * value + (1.0 - alpha) * out
    return out


def daily_closes(symbol: str) -> list[float]:
    """Six months of daily closes from Yahoo; empty list on any failure."""
    try:
        req = urllib.request.Request(
            f"{CHART}{symbol}?range=6mo&interval=1d",
            headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode(errors="replace"))
        closes = payload["chart"]["result"][0]["indicators"]["quote"][0]["close"]
        return [float(c) for c in closes if c is not None]
    except (OSError, KeyError, IndexError, TypeError, ValueError):
        return []


def analyse(symbol: str) -> dict | None:
    """Trend screen and realised volatility for one symbol.

    Eligible means the 20-day EMA is above the 60-day EMA *and* the
    trailing 20-day return is positive. Volatility is the standard
    deviation of the last 60 daily log returns, floored so that one
    unusually calm name cannot swallow the whole book.
    """
    closes = daily_closes(symbol)
    if len(closes) < 90:
        return None
    price = closes[-1]
    fast, slow = ema(closes, 20), ema(closes, 60)
    ret_20d = price / closes[-21] - 1.0
    daily = [math.log(b / a) for a, b in zip(closes[-61:-1], closes[-60:])]
    vol_daily = statistics.pstdev(daily) if len(daily) > 2 else 0.015
    return {
        "symbol": symbol,
        "price": price,
        "eligible": fast > slow and ret_20d > 0,
        "ret_20d": ret_20d,
        "trend_gap": fast / slow - 1.0,
        "vol_daily": max(vol_daily, VOL_FLOOR),
    }


def gross_cap_for(signals: list[dict]) -> float:
    """The regime brake: halve exposure when SPY is not trending up."""
    spy = next((s for s in signals if s["symbol"] == "SPY"), None)
    if spy is not None and not spy["eligible"]:
        return REGIME_GROSS_CAP
    return GROSS_CAP


def target_weights(signals: list[dict]) -> dict[str, float]:
    """Inverse-volatility target weights, respecting every cap.

    Eligible names share the (possibly braked) gross cap in inverse
    proportion to volatility, each capped at NAME_CAP; if the name cap
    leaves the book under-deployed, weights are scaled back up toward
    the gross cap, still respecting the name cap. When nothing is
    eligible, the probe sleeve spreads PROBE_GROSS over the calmest
    names instead, so the entry stays live without taking real risk.
    """
    eligible = [s for s in signals if s["eligible"]]
    if not eligible:
        calm = sorted(signals, key=lambda s: s["vol_daily"])[:PROBE_NAMES]
        raw = {s["symbol"]: 1.0 / s["vol_daily"] for s in calm}
        total = sum(raw.values())
        return {sym: PROBE_GROSS * w / total for sym, w in raw.items()}
    cap = gross_cap_for(signals)
    raw = {s["symbol"]: 1.0 / s["vol_daily"] for s in eligible}
    total = sum(raw.values())
    weights = {sym: min(cap * w / total, NAME_CAP)
               for sym, w in raw.items()}
    deployed = sum(weights.values())
    if 0 < deployed < cap:
        scale = min(cap / deployed, 1.5)
        weights = {sym: min(w * scale, NAME_CAP)
                   for sym, w in weights.items()}
    return weights


def print_signals(signals: list[dict], weights: dict[str, float]) -> None:
    """Human-readable screen output for logs and the --signals dry run."""
    cap = gross_cap_for(signals)
    regime = "braked" if cap < GROSS_CAP else "normal"
    print(f"regime={regime} gross_cap={cap:.2f} "
          f"target_gross={sum(weights.values()):.4f}")
    for s in sorted(signals, key=lambda x: x["symbol"]):
        mark = "ELIGIBLE" if s["eligible"] else "        "
        print(f"  {s['symbol']:<6} {mark} price={s['price']:>9.2f} "
              f"ret20={s['ret_20d']:+.2%} gap={s['trend_gap']:+.2%} "
              f"vol={s['vol_daily']:.2%} "
              f"target={weights.get(s['symbol'], 0.0):.2%}")


# --------------------------------------------------------------------------
# Market-hours guard. Orders are only placed inside regular NYSE hours;
# a cycle outside them logs and waits instead of queueing stale orders.
# --------------------------------------------------------------------------

def market_open(now: dt.datetime | None = None) -> bool:
    """True inside regular NYSE hours (UTC guard, early close aware)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.weekday() >= 5:  # Saturday or Sunday
        return False
    close = EARLY_CLOSE_UTC if now.date() in EARLY_CLOSE_DATES else CLOSE_UTC
    return OPEN_UTC <= now.time() < close


# --------------------------------------------------------------------------
# Live trader: account reads and tagged market orders on predicted.gg.
# --------------------------------------------------------------------------

class Trader:
    """Thin predicted.gg client with repo-to-tape order tagging."""

    def __init__(self, key: str, commit8: str) -> None:
        self.key = key
        self.commit8 = commit8
        # Seed the tag counter from existing orders so client_order_id
        # stays monotonic across runner restarts.
        status, payload = _request(f"{API}/v1/orders?limit=500", key=key)
        items = payload.get("items", []) if isinstance(payload, dict) else []
        self.counter = len(items)
        print(f"tag counter seeded at {self.counter} "
              f"(orders read status {status})")

    def account(self) -> dict:
        status, payload = _request(f"{API}/v1/account", key=self.key)
        if status != 200 or not isinstance(payload, dict):
            raise RuntimeError(f"account read failed: {status} {payload}")
        return payload

    def positions(self) -> dict[str, dict]:
        status, payload = _request(f"{API}/v1/positions", key=self.key)
        if status != 200 or not isinstance(payload, dict):
            raise RuntimeError(f"positions read failed: {status} {payload}")
        return {p["symbol"]: p for p in payload.get("items", [])}

    def order(self, symbol: str, side: str, qty: float) -> dict:
        """Place one tagged market order in a stock; log the verdict."""
        self.counter += 1
        body = {
            "client_order_id": f"mf1.{self.commit8}.{self.counter}",
            "symbol": symbol,
            "asset_class": "stock",
            "side": side,
            "type": "market",
            "qty": f"{qty:.6f}".rstrip("0").rstrip("."),
            "time_in_force": "day",
        }
        status, payload = _request(f"{API}/v1/orders", method="POST",
                                   key=self.key, body=body)
        print(f"order {body['client_order_id']} {side} {body['qty']} "
              f"{symbol} -> {status}")
        if status not in (200, 201, 202):
            print(f"  rejected: {str(payload)[:300]}")
        return payload if isinstance(payload, dict) else {}


def run_cycle(trader: Trader, cycle: int) -> None:
    """One full decision cycle: exits first, then staged deployment."""
    equity = float(trader.account()["equity"])
    held = trader.positions()
    signals = [s for s in (analyse(sym) for sym in UNIVERSE) if s]
    by_symbol = {s["symbol"]: s for s in signals}
    weights = target_weights(signals)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] cycle {cycle} equity={equity:.2f} "
          f"held={sorted(held)}")
    print_signals(signals, weights)

    # 1) Risk exits first: stop-loss, take-profit trim, trend flip.
    #    A probe position in a name that is still ineligible is kept
    #    (it is in `weights`), so the probe is not churned every cycle.
    for symbol, pos in sorted(held.items()):
        qty = float(pos.get("qty", 0))
        if qty <= 0 or symbol not in by_symbol:
            continue
        entry = float(pos.get("avg_entry_price")
                      or pos.get("average_price") or 0)
        mark = float(pos.get("mark_price") or by_symbol[symbol]["price"])
        pnl = (mark / entry - 1.0) if entry > 0 else 0.0
        if pnl <= STOP_LOSS:
            print(f"exit {symbol}: stop-loss at {pnl:+.2%}")
            trader.order(symbol, "sell", qty)
        elif symbol not in weights and not by_symbol[symbol]["eligible"]:
            print(f"exit {symbol}: trend flipped off (pnl {pnl:+.2%})")
            trader.order(symbol, "sell", qty)
        elif pnl >= TAKE_PROFIT:
            print(f"trim {symbol}: take-profit at {pnl:+.2%}, selling half")
            trader.order(symbol, "sell", qty / 2)

    # 2) Deploy toward target weights, half the remaining gap at a time.
    held = trader.positions()
    for symbol, weight in sorted(weights.items()):
        price = by_symbol[symbol]["price"]
        current_usd = float(held.get(symbol, {}).get("market_value") or 0)
        gap_usd = weight * equity - current_usd
        staged_usd = gap_usd * DEPLOY_FRACTION
        if staged_usd >= MIN_ORDER_USD:
            print(f"buy {symbol}: gap ${gap_usd:.2f}, "
                  f"staging ${staged_usd:.2f}")
            trader.order(symbol, "buy", staged_usd / price)
        elif gap_usd < -MIN_ORDER_USD:
            # Overweight versus a shrunken target (for example after
            # the regime brake engages): trim back toward target.
            trim_usd = min(-gap_usd * DEPLOY_FRACTION, current_usd)
            if trim_usd >= MIN_ORDER_USD:
                print(f"trim {symbol}: overweight by ${-gap_usd:.2f}, "
                      f"selling ${trim_usd:.2f}")
                trader.order(symbol, "sell", trim_usd / price)


def run_live(commit8: str, cycles: int, interval_s: int) -> int:
    """Run trading cycles, skipping any that fall outside market hours."""
    key = os.environ.get("CT_API_KEY", "")
    if not key:
        print("CT_API_KEY is not set", file=sys.stderr)
        return 2
    trader = Trader(key, commit8)
    for cycle in range(cycles):
        if market_open():
            run_cycle(trader, cycle)
        else:
            stamp = dt.datetime.now(dt.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
            print(f"[{stamp}] cycle {cycle}: market closed, "
                  f"no orders placed")
        if cycle + 1 < cycles:
            time.sleep(interval_s)
    return 0


def run_signals() -> int:
    """Dry run: print the screen and target weights, place no orders."""
    signals = [s for s in (analyse(sym) for sym in UNIVERSE) if s]
    if not signals:
        print("no signal data returned", file=sys.stderr)
        return 1
    print_signals(signals, target_weights(signals))
    print(f"market_open_now={market_open()}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Steady Harbor Equities: variance-first US equities "
                    "trend book for predicted.gg")
    parser.add_argument("--live", action="store_true",
                        help="run the live trader against predicted.gg")
    parser.add_argument("--signals", action="store_true",
                        help="print eligibility and target weights only")
    parser.add_argument("--commit8",
                        default=os.environ.get("COMMIT8", ""),
                        help="first 8 hex chars of the submitted commit, "
                             "used in mf1.<commit8>.<n> order tags")
    parser.add_argument("--cycles", type=int, default=1,
                        help="number of live cycles to run")
    parser.add_argument("--interval", type=int, default=1800,
                        help="seconds between live cycles")
    args = parser.parse_args()
    if args.signals:
        return run_signals()
    if args.live:
        if len(args.commit8) != 8:
            print("--commit8 (8 hex chars) is required for order tagging",
                  file=sys.stderr)
            return 2
        return run_live(args.commit8, args.cycles, args.interval)
    return sandbox_copy()


if __name__ == "__main__":
    raise SystemExit(main())
