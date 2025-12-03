"""Minimal Polymarket microstructure watcher.

This script polls Polymarket markets for short-term price jumps and prints
mean-reversion alerts. It does not execute trades.
"""
from __future__ import annotations

import datetime
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import requests

POLYMARKET_API_URL = "https://gamma-api.polymarket.com/markets"
POLL_INTERVAL_SECONDS = 5
LOOKBACK_SECONDS = 60
MIN_PRICE_JUMP = 0.05  # 5 cents on a 0–1 scale
MIN_VOLUME_THRESHOLD = 50
ALERT_SUPPRESSION_SECONDS = 60


# In-memory history of mid-prices keyed by market ID.
price_history: Dict[str, List[Tuple[float, float]]] = {}
last_alerts: Dict[Tuple[str, str], float] = {}


@dataclass
class Signal:
    """Price jump signal for a market."""

    direction: str
    jump: float
    earliest: float
    latest: float
    window: float


def _parse_float(value: object) -> Optional[float]:
    """Safely parse a float-like value."""

    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _extract_best_prices(market: dict) -> Tuple[Optional[float], Optional[float]]:
    """Extract best bid/ask for the YES side from a market payload."""

    best_bid = _parse_float(market.get("bestBid") or market.get("bestBidYes"))
    best_ask = _parse_float(market.get("bestAsk") or market.get("bestAskYes"))

    order_book = market.get("orderBook")
    if isinstance(order_book, dict):
        yes_book = order_book.get("yes") or order_book.get("Yes")
        if isinstance(yes_book, dict):
            best_bid = best_bid or _parse_float(yes_book.get("bestBid"))
            best_ask = best_ask or _parse_float(yes_book.get("bestAsk"))

    return best_bid, best_ask


def _is_valid_price(value: Optional[float]) -> bool:
    """Ensure a price is within a sane probability range."""

    return value is not None and 0.0 <= value <= 1.0


def fetch_active_markets() -> List[dict]:
    """Fetch active Polymarket markets with sufficient volume and pricing data."""

    try:
        response = requests.get(POLYMARKET_API_URL, timeout=10)
        response.raise_for_status()
    except requests.RequestException as exc:
        print(f"[WARN] Failed to fetch markets: {exc}")
        return []

    try:
        payload = response.json()
    except ValueError as exc:
        print(f"[WARN] Failed to decode markets JSON: {exc}")
        return []

    markets = payload.get("markets") if isinstance(payload, dict) else payload
    if not isinstance(markets, list):
        return []

    active_markets: List[dict] = []
    for market in markets:
        if not isinstance(market, dict):
            continue

        if market.get("resolved") or market.get("isResolved"):
            continue

        volume = _parse_float(market.get("volume"))
        if volume is None or volume < MIN_VOLUME_THRESHOLD:
            continue

        market_id = str(
            market.get("id")
            or market.get("marketId")
            or market.get("conditionId")
            or market.get("slug")
            or ""
        )
        if not market_id:
            continue

        title = market.get("title") or market.get("question") or market.get("name")
        if not title:
            title = f"Market {market_id}"

        best_bid_yes, best_ask_yes = _extract_best_prices(market)
        if best_bid_yes is None and best_ask_yes is None:
            continue

        if best_bid_yes is not None and best_ask_yes is not None:
            mid_price_yes = (best_bid_yes + best_ask_yes) / 2
        else:
            mid_price_yes = best_bid_yes if best_ask_yes is None else best_ask_yes

        if not _is_valid_price(mid_price_yes):
            continue

        active_markets.append(
            {
                "id": market_id,
                "title": title,
                "volume": volume,
                "best_bid_yes": best_bid_yes,
                "best_ask_yes": best_ask_yes,
                "mid_price_yes": mid_price_yes,
            }
        )

    return active_markets


def prune_history(history: List[Tuple[float, float]], cutoff: float) -> List[Tuple[float, float]]:
    """Remove stale price entries older than the cutoff."""

    return [(ts, price) for ts, price in history if ts >= cutoff]


def update_price_history(market_id: str, mid_price: float, now: float) -> List[Tuple[float, float]]:
    """Append a price to history and prune older samples."""

    history = price_history.get(market_id, [])
    cutoff = now - LOOKBACK_SECONDS
    history = prune_history(history, cutoff)
    history.append((now, mid_price))
    price_history[market_id] = history
    return history


def detect_jump(history: List[Tuple[float, float]]) -> Optional[Signal]:
    """Detect a price jump between earliest and latest samples."""

    if len(history) < 2:
        return None

    earliest_ts, earliest_price = history[0]
    latest_ts, latest_price = history[-1]
    delta = latest_price - earliest_price

    if abs(delta) < MIN_PRICE_JUMP:
        return None

    direction = "up" if delta > 0 else "down"
    return Signal(
        direction=direction,
        jump=delta,
        earliest=earliest_price,
        latest=latest_price,
        window=latest_ts - earliest_ts,
    )


def print_alert(market: dict, signal: Signal, now: float) -> None:
    """Print a formatted mean-reversion alert."""

    timestamp = datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
    direction = signal.direction.upper()
    jump_amount = abs(signal.jump)
    earliest = signal.earliest
    latest = signal.latest
    window_seconds = int(signal.window)
    volume = market.get("volume")
    suggestion = "consider BUY NO (fade the spike)" if direction == "UP" else "consider BUY YES (fade the dip)"

    print(
        f"[{timestamp}] Mean-reversion alert:\n"
        f"  Market: {market['title']}\n"
        f"  Volume: {volume if volume is not None else 'n/a'}\n"
        f"  Move: {direction} by {jump_amount:.3f} (from {earliest:.3f} to {latest:.3f}) over {window_seconds}s\n"
        f"  Action: {suggestion}\n"
    )


def should_emit_alert(alert_key: Tuple[str, str], now: float) -> bool:
    """Check alert suppression window for a given market and direction."""

    last_alert_ts = last_alerts.get(alert_key, 0)
    if now - last_alert_ts < ALERT_SUPPRESSION_SECONDS:
        return False

    last_alerts[alert_key] = now
    return True


def main() -> None:
    print("Starting Polymarket watcher. Press Ctrl+C to stop.")

    try:
        while True:
            now = time.time()
            markets = fetch_active_markets()

            for market in markets:
                history = update_price_history(market["id"], market["mid_price_yes"], now)
                signal = detect_jump(history)
                if not signal:
                    continue

                alert_key = (market["id"], signal.direction)
                if not should_emit_alert(alert_key, now):
                    continue

                print_alert(market, signal, now)

            time.sleep(POLL_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        print("\nWatcher stopped by user.")


if __name__ == "__main__":
    main()
