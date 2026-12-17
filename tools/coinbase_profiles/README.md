# Coinbase paper-trading profiles

Copy a folder into `user/profiles/` and set `"profile"` in `user/config.json` to its folder name.

- `coinbase_futures_paper`: Coinbase US BTC perp-style future (BIP, `BTC/USD:USD-891230`), 15m/1h/4h technical signals, one contract per signal, small simulated USD balance. Uses real contract size (0.01 BTC) and Coinbase margin rates.
- `coinbase_paper`: BTC/USD spot grid, $250 spacing, simulated $10,000 + 0.2 BTC.

Both run in simulator mode (no API keys, no real orders). Start with:

    python start.py --standalone -nw

To trade for real, add a Coinbase API key with view + trade permissions only (never transfer/withdraw), then set `"trader": {"enabled": true}` and `"trader-simulator": {"enabled": false}` in the profile.

See `tools/predictions_15m/picker.py` for the Coinbase/Kalshi 15-minute prediction market paper picker.
