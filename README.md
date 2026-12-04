# vip_figasus

XAU/USD (Gold) sweep + Fair Value Gap signal, with a prop-firm risk HUD, a VIP-format alert payload, a simulator dashboard and a calibration/validation backtest.

## Files

| File | What it is |
|---|---|
| `XAU_VIP_Scalper_v2.pine` | TradingView Pine v5 indicator (`overlay=true`). Liquidity sweep + 3-candle FVG on confirmed bars only, killzone filter on the real London and New York clocks (DST-aware), with a live clock readout in the HUD, lot-size calculator, on-chart risk HUD, TP1-TP3, validation gate, `alert()` payload. |
| `xau_backtest.py` | Python harness: calibrate on 2000-2024, validate on 2025-2026 across 1D, 4H, 1H, 15M, 5M, 1M. |
| `ExportXAU.mq5` | MT5 script that exports OHLC history for all six timeframes to CSV. Read-only, never places orders. |
| `xau-prop-simulator.html` | Single-file dashboard: lot-size calculator, Monte Carlo prop-challenge simulator, consistency-rule analyzer, VIP signal studio (validate, normalize, Telegram payloads). |

## Indicator

1. Open TradingView, add `XAU_VIP_Scalper_v2.pine` in the Pine editor, and add it to an XAUUSD 1-5 minute chart.
2. Set account balance, risk % and contract multiplier (default 100 = $100 per $1.00 move per 1.00 lot) in the inputs.
3. Signals fire only on confirmed bar closes. Entry is a limit-style level at the FVG proximal edge, so price may never return to it.
4. For the full VIP text + JSON payload, create one alert: Condition = this indicator, "Any alert() function call", "Once Per Bar Close". The static `alertcondition()` alerts carry no lot size.

## Backtest

```bash
# 1. Export history on your own MT5 terminal (run ExportXAU.mq5 as a script).
#    Set Tools > Options > Charts > Max bars in chart = Unlimited first, then restart MT5.
# 2. Run the harness on the exported CSVs:
python3 xau_backtest.py --source csv --data-dir ./data --data-tz Europe/Athens --out ./results

# Windows only, read-only, attaches to the terminal you are already logged in to:
python3 xau_backtest.py --source mt5 --expect-login <your_login> --data-tz Europe/Athens --out ./results
```

Requires Python 3.10+, numpy, pandas. `--source synthetic --quick` runs a smoke test on random prices. Those numbers are meaningless.

How it works:

- Parameters (lookback, gap size, SL buffer, final R:R) are chosen on the calibration window only, by expectancy minus one standard error, with a minimum trade count. Validation is never used for selection.
- Gap size, SL buffer and the stop gate are ATR multiples, because fixed dollar values mean different things at $270 gold than at $4,000 gold. The Pine defaults in fixed dollars are reported as an uncalibrated baseline.
- Execution is conservative: limit entry at the FVG edge, stop checked before targets inside a bar, no target credit on the fill bar, spread and slippage charged in R.
- The report includes a bootstrap 90% interval for validation expectancy, the share of the parameter grid that stays positive in validation, and a prop-rule view (worst day, lowest equity).
- `--data-tz` must match your data's timestamps. The killzone filter is sensitive to a one-hour shift. `--ny-clock newyork` (default) follows the New York clock like the Pine default; `--ny-clock london` uses a fixed 13:00-16:00 London.

## Status and caveats

- No real-data results have been produced yet. The harness has only been run on synthetic prices.
- The Pine script has not been tested in TradingView and the MQL5 script has not been compiled. Treat both as untested until you run them.
- A bar-based backtest cannot model spread widening at the open, requotes or news slippage, so results will be optimistic.
- The dashboard models independent trades with a fixed win rate and fixed dollar risk, with no spread, slippage or commission.
- Educational tooling, not financial advice. Never put account passwords in code or commits.
