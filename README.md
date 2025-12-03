# polyscout bot

Minimal Polymarket microstructure watcher that polls live markets for short-term price jumps and prints mean-reversion alerts. It runs entirely on public data and does not place trades. Alerts are suppressed for 60 seconds per market/direction to avoid spam, and price sanity checks skip markets with invalid odds.

## Running the watcher

1. Install dependencies (only `requests`):
   ```bash
   pip install requests
   ```
2. Start the watcher:
   ```bash
   python polymarket_watcher.py
   ```

The script polls the Polymarket API every few seconds, tracks mid-prices over a 60-second window, and prints alerts when prices jump by 5 cents or more along with suggested fade trades.
