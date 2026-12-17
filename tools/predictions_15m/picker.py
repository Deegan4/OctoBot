"""
15-minute crypto prediction market picker (paper trading).

Coinbase's "up or down in the next 15 minutes" prediction markets are run by
Kalshi, so this reads the same contracts from Kalshi's public market data.
For every open 15-minute market it:
  1. gets the live spot price and recent 1-minute volatility from Coinbase,
  2. estimates the probability that the price closes at or above the target,
  3. compares that with the Yes / No ask price (after Kalshi's taker fee),
  4. paper-buys the side with enough edge, and
  5. settles each position from the market's official result.

No API keys, no real orders. State lives in tools/predictions_15m/state/.

Run:
    .venv/bin/python tools/predictions_15m/picker.py            # loop forever
    .venv/bin/python tools/predictions_15m/picker.py --once     # one scan
    .venv/bin/python tools/predictions_15m/picker.py --report   # summary only
"""
import argparse
import csv
import datetime as dt
import json
import math
import os
import statistics
import sys
import time

import requests

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
COINBASE = "https://api.exchange.coinbase.com"

# Kalshi 15-minute series -> Coinbase spot product used to price it
ASSETS = {
    "KXBTC15M": "BTC-USD",
    "KXETH15M": "ETH-USD",
    "KXSOL15M": "SOL-USD",
    "KXXRP15M": "XRP-USD",
    "KXDOGE15M": "DOGE-USD",
}

CONFIG = {
    "starting_bankroll": 1000.0,   # paper dollars
    "stake_per_trade": 25.0,       # dollars per pick
    "min_edge": 0.05,              # model prob minus all-in cost, per $1 contract
    "min_price": 0.05,             # skip near-certain / lottery contracts
    "max_price": 0.92,
    "min_minutes_left": 2.0,       # don't enter in the final settlement minutes
    "max_minutes_left": 12.0,      # wait until the window has some history
    "vol_lookback_minutes": 60,
    "min_vol_per_min": 0.0004,     # vol floor (0.04%/min) to avoid overconfidence
    "prob_cap": 0.97,
    "poll_seconds": 20,
}

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(HERE, "state")
STATE_FILE = os.path.join(STATE_DIR, "paper_state.json")
TRADES_CSV = os.path.join(STATE_DIR, "trades.csv")

session = requests.Session()
session.headers["User-Agent"] = "octobot-predictions-15m/1.0"


def log(msg):
    print(f"{dt.datetime.now().strftime('%H:%M:%S')} {msg}", flush=True)


def get_json(url, params=None):
    for attempt in range(4):
        time.sleep(0.35)  # stay under Kalshi's public rate limit
        r = session.get(url, params=params, timeout=15)
        if r.status_code == 429:
            time.sleep(2 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()
    r.raise_for_status()


# ---------- market data ----------

def open_market(series):
    markets = get_json(f"{KALSHI}/markets", {"series_ticker": series, "status": "open", "limit": 5}).get("markets", [])
    markets = [m for m in markets if m.get("floor_strike")]
    return min(markets, key=lambda m: m["close_time"]) if markets else None


def market(ticker):
    return get_json(f"{KALSHI}/markets/{ticker}")["market"]


def spot_and_vol(product):
    t = get_json(f"{COINBASE}/products/{product}/ticker")
    spot = (float(t["bid"]) + float(t["ask"])) / 2
    candles = get_json(f"{COINBASE}/products/{product}/candles", {"granularity": 60})
    closes = [c[4] for c in sorted(candles)[-(CONFIG["vol_lookback_minutes"] + 1):]]
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    vol = statistics.pstdev(rets) if len(rets) > 5 else CONFIG["min_vol_per_min"]
    return spot, max(vol, CONFIG["min_vol_per_min"])


def prob_up(spot, strike, vol_per_min, minutes_left):
    """P(price at close >= strike), driftless lognormal."""
    if minutes_left <= 0:
        return 1.0 if spot >= strike else 0.0
    z = math.log(spot / strike) / (vol_per_min * math.sqrt(minutes_left))
    p = 0.5 * (1 + math.erf(z / math.sqrt(2)))
    cap = CONFIG["prob_cap"]
    return min(max(p, 1 - cap), cap)


def kalshi_fee(contracts, price):
    """Kalshi taker fee: 7% * C * P * (1-P), rounded up to the cent."""
    return math.ceil(0.07 * contracts * price * (1 - price) * 100) / 100


def ask(m, side):
    v = m.get(f"{side}_ask_dollars")
    return float(v) if v not in (None, "") else None


# ---------- paper portfolio ----------

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            return json.load(f)
    return {"cash": CONFIG["starting_bankroll"], "open": {}, "closed": []}


def save_state(state):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE_FILE)


def write_trade(row):
    os.makedirs(STATE_DIR, exist_ok=True)
    new = not os.path.exists(TRADES_CSV)
    with open(TRADES_CSV, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)


def settle(state):
    for ticker, pos in list(state["open"].items()):
        try:
            m = market(ticker)
        except Exception as e:
            log(f"settle check failed {ticker}: {e}")
            continue
        result = m.get("result")
        if result not in ("yes", "no"):
            continue
        won = result == pos["side"]
        payout = pos["contracts"] * 1.0 if won else 0.0
        pnl = payout - pos["cost"] - pos["fee"]
        state["cash"] += payout
        pos.update(result=result, won=won, payout=payout, pnl=round(pnl, 2),
                   settle_value=m.get("expiration_value"))
        state["closed"].append(pos)
        del state["open"][ticker]
        write_trade({k: pos.get(k) for k in (
            "opened_at", "ticker", "side", "contracts", "price", "fee", "cost",
            "model_prob", "edge", "spot", "strike", "result", "settle_value", "payout", "pnl")})
        log(f"SETTLED {ticker} {pos['side'].upper()} -> {result.upper()} "
            f"{'WIN' if won else 'LOSS'} pnl ${pnl:+.2f}  cash ${state['cash']:.2f}")


def scan(state):
    now = dt.datetime.now(dt.timezone.utc)
    for series, product in ASSETS.items():
        try:
            m = open_market(series)
            if not m or m["ticker"] in state["open"]:
                continue
            close = dt.datetime.fromisoformat(m["close_time"].replace("Z", "+00:00"))
            minutes_left = (close - now).total_seconds() / 60
            if not CONFIG["min_minutes_left"] <= minutes_left <= CONFIG["max_minutes_left"]:
                continue
            strike = float(m["floor_strike"])
            spot, vol = spot_and_vol(product)
            p_yes = prob_up(spot, strike, vol, minutes_left)

            best = None
            for side, p in (("yes", p_yes), ("no", 1 - p_yes)):
                price = ask(m, side)
                if price is None or not CONFIG["min_price"] <= price <= CONFIG["max_price"]:
                    continue
                contracts = int(CONFIG["stake_per_trade"] // price)
                if contracts < 1:
                    continue
                fee = kalshi_fee(contracts, price)
                edge = p - price - fee / contracts
                if edge >= CONFIG["min_edge"] and (best is None or edge > best["edge"]):
                    best = dict(side=side, price=price, contracts=contracts, fee=fee, edge=edge, p=p)

            log(f"{m['ticker']}: spot {spot:,.4f} vs target {strike:,.4f}, {minutes_left:.1f}m left, "
                f"model up {p_yes:.0%}, yes ask {ask(m, 'yes')}, no ask {ask(m, 'no')}"
                + (f" -> PICK {best['side'].upper()}" if best else " -> pass"))
            if not best:
                continue
            cost = best["contracts"] * best["price"]
            if cost + best["fee"] > state["cash"]:
                log("not enough paper cash, skipping")
                continue
            state["cash"] -= cost + best["fee"]
            state["open"][m["ticker"]] = dict(
                opened_at=now.isoformat(timespec="seconds"), ticker=m["ticker"], side=best["side"],
                contracts=best["contracts"], price=best["price"], fee=best["fee"], cost=round(cost, 2),
                model_prob=round(best["p"], 4), edge=round(best["edge"], 4),
                spot=spot, strike=strike, close_time=m["close_time"])
            log(f"PAPER BUY {best['contracts']} {best['side'].upper()} {m['ticker']} @ ${best['price']:.3f} "
                f"(fee ${best['fee']:.2f}, edge {best['edge']:.1%})")
        except Exception as e:
            log(f"{series}: error {e}")


def report(state):
    closed = state["closed"]
    wins = sum(1 for p in closed if p["won"])
    pnl = sum(p["pnl"] for p in closed)
    at_risk = sum(p["cost"] + p["fee"] for p in state["open"].values())
    log(f"REPORT cash ${state['cash']:.2f} | open {len(state['open'])} (${at_risk:.2f} at risk) | "
        f"settled {len(closed)}, wins {wins}, win rate {wins / len(closed):.0%} | realized P&L ${pnl:+.2f}"
        if closed else
        f"REPORT cash ${state['cash']:.2f} | open {len(state['open'])} (${at_risk:.2f} at risk) | no settled trades yet")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()
    state = load_state()
    if args.report:
        settle(state); save_state(state); report(state); return
    log(f"15-minute picker started (paper). Assets: {', '.join(ASSETS.values())}")
    last_report = 0
    while True:
        settle(state)
        scan(state)
        save_state(state)
        if time.time() - last_report > 300:
            report(state); last_report = time.time()
        if args.once:
            break
        time.sleep(CONFIG["poll_seconds"])


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
