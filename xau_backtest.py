#!/usr/bin/env python3
"""
Calibration / validation harness for the XAU/USD sweep + FVG signal
(port of XAU_VIP_Scalper_v2.pine).

  Calibration : 2000-01-01 .. 2024-12-31   (parameters are chosen ONLY from this window)
  Validation  : 2025-01-01 .. 2026-12-04   (frozen parameters, never used for selection)
  Timeframes  : 1D, 4H, 1H, 15M, 5M, 1M

Data sources
  --source csv        CSV exports, one file per timeframe:  <data-dir>/XAUUSD_1D.csv ... XAUUSD_1M.csv
                      (use ExportXAU.mq5 on your MT5 demo terminal, or any OHLC CSV with a time column)
  --source mt5        MetaTrader5 Python package (Windows only). READ-ONLY: it attaches to the terminal
                      you are already logged in to and calls copy_rates_range. It never sends orders and
                      never needs your password. --expect-login aborts if the wrong account is attached.
  --source synthetic  random-walk prices, ONLY to prove the pipeline runs. Numbers are meaningless.

Examples
  python3 xau_backtest.py --source csv --data-dir ./data --data-tz Europe/Athens --out ./results
  python3 xau_backtest.py --source mt5 --expect-login 116350020 --data-tz Europe/Athens --out ./results
  python3 xau_backtest.py --source synthetic --synthetic-bars 30000 --quick --out ./smoke
"""
from __future__ import annotations

import argparse
import itertools
import os
import sys
import time
import warnings

import numpy as np
import pandas as pd

LON = "Europe/London"
TFS = {"1D": 1440, "4H": 240, "1H": 60, "15M": 15, "5M": 5, "1M": 1}
CAL = ("2000-01-01", "2024-12-31")
VAL = ("2025-01-01", "2026-12-04")
TP_R = (1.0, 1.75)            # TP1 / TP2 in R; TP3 = rr (calibrated)
COOLDOWN, MAX_PER_DAY = 3, 3  # same defaults as the Pine script
LON_WIN, NY_WIN = (480, 630), (780, 960)  # 08:00-10:30 and 13:00-16:00 London, minutes of day
NYC_WIN = (480, 660)                       # 08:00-11:00 New York clock (= 13:00-16:00 London most of the year)

GRID = dict(lookback=[10, 15, 30], gap=[0.10, 0.25, 0.50], buf=[0.10, 0.25], rr=[2.0, 2.5, 3.0])
GRID_QUICK = dict(lookback=[15], gap=[0.25], buf=[0.25], rr=[2.0, 2.5])
MIN_STOP_ATR, MAX_STOP_ATR = 0.3, 3.0   # gate in ATR mode (fixed, not calibrated)


def tstamp(s: str, end: bool = False) -> pd.Timestamp:
    t = pd.Timestamp(s, tz=LON)
    return t + pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1) if end else t


# ───────────────────────────── data loading ─────────────────────────────
def _frame(t: pd.DatetimeIndex, o, h, l, c) -> pd.DataFrame:
    df = pd.DataFrame({"open": o, "high": h, "low": l, "close": c}, index=t)
    df = df[~df.index.isna()].astype(float)
    df = df[~df.index.duplicated(keep="first")].sort_index().dropna()
    return df.loc[tstamp(CAL[0]):tstamp(VAL[1], end=True)]


def to_london(t, data_tz: str) -> pd.DatetimeIndex:
    t = pd.DatetimeIndex(t)
    return t.tz_localize(data_tz, ambiguous="NaT", nonexistent="shift_forward").tz_convert(LON)


def load_csv(path: str, data_tz: str) -> pd.DataFrame:
    with open(path, "r", encoding="utf-8-sig") as f:
        head = f.readline()
    sep = "\t" if "\t" in head else ","
    d = pd.read_csv(path, sep=sep, encoding="utf-8-sig")
    d.columns = [str(x).strip("<>").strip().lower() for x in d.columns]
    if "date" in d.columns and "time" in d.columns:
        t = pd.to_datetime(d["date"].astype(str) + " " + d["time"].astype(str))
    else:
        col = next((k for k in ("time", "datetime", "date", "timestamp") if k in d.columns), None)
        if col is None:
            raise ValueError(f"{path}: no time column found (columns: {list(d.columns)})")
        t = pd.to_datetime(d[col])
    return _frame(to_london(t, data_tz), d["open"].values, d["high"].values, d["low"].values, d["close"].values)


def load_mt5(symbol: str, tf: str, data_tz: str, expect_login: int | None) -> pd.DataFrame:
    import MetaTrader5 as mt5  # read-only use: initialize, account_info, symbol_select, copy_rates_range
    from datetime import datetime
    if not mt5.initialize():
        raise RuntimeError(f"MT5 initialize failed: {mt5.last_error()}. Open the terminal and log in first.")
    acc = mt5.account_info()
    if expect_login and (acc is None or acc.login != expect_login):
        raise RuntimeError(f"Attached account is {getattr(acc, 'login', None)}, expected {expect_login}. Aborting.")
    mt5.symbol_select(symbol, True)
    tfmap = {"1D": mt5.TIMEFRAME_D1, "4H": mt5.TIMEFRAME_H4, "1H": mt5.TIMEFRAME_H1,
             "15M": mt5.TIMEFRAME_M15, "5M": mt5.TIMEFRAME_M5, "1M": mt5.TIMEFRAME_M1}
    r = mt5.copy_rates_range(symbol, tfmap[tf], datetime(2000, 1, 1), datetime(2026, 12, 5))
    if r is None or len(r) == 0:
        raise RuntimeError(f"No {tf} history for {symbol}: {mt5.last_error()}")
    t = pd.to_datetime(r["time"], unit="s")  # server time labelled as UTC by the API
    return _frame(to_london(t, data_tz), r["open"], r["high"], r["low"], r["close"])


def make_synthetic(tf: str, bars_per_segment: int, seed: int) -> pd.DataFrame:
    """Random walk with weekday-only bars. Only the last `bars_per_segment` bars of each window are generated."""
    m = TFS[tf]
    parts = []
    for end in (CAL[1], VAL[1]):
        idx = pd.date_range(end=tstamp(end), periods=int(bars_per_segment * 1.6) + 10, freq=f"{m}min")
        idx = idx[idx.dayofweek < 5][-bars_per_segment:]
        parts.append(idx)
    idx = parts[0].append(parts[1])
    rng = np.random.default_rng(seed + m)
    vol = 0.01 * np.sqrt(m / 1440.0)
    ret = rng.normal(0, vol, len(idx))
    c = 1800.0 * np.exp(np.cumsum(ret))
    o = np.concatenate([[1800.0], c[:-1]])
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, vol * 0.5, len(idx))))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, vol * 0.5, len(idx))))
    return _frame(idx, o, h, l, c)


# ───────────────────────────── signal logic ─────────────────────────────
def sh(a: np.ndarray, k: int) -> np.ndarray:
    if k == 0:
        return a
    out = np.empty_like(a)
    out[:k] = np.nan
    out[k:] = a[:-k]
    return out


def wilder_atr(h, l, c, n=14) -> np.ndarray:
    pc = sh(c, 1)
    pc[0] = c[0]
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    a = pd.Series(tr).ewm(alpha=1.0 / n, adjust=False).mean().to_numpy().copy()
    a[: n - 1] = np.nan
    return a


def candidates(o, h, l, c, lookback, gap_thr, sess):
    """Vectorised port of the Pine sweep + FVG conditions. Everything is causal (no future bars)."""
    with np.errstate(invalid="ignore"):
        sw_lo = sh(pd.Series(l).rolling(lookback).min().to_numpy(), 3)
        sw_hi = sh(pd.Series(h).rolling(lookback).max().to_numpy(), 3)
        bull_sw = np.zeros(len(c), bool)
        bear_sw = np.zeros(len(c), bool)
        for k in range(3):
            bull_sw |= (sh(l, k) < sw_lo) & (sh(c, k) > sw_lo)
            bear_sw |= (sh(h, k) > sw_hi) & (sh(c, k) < sw_hi)
        g_bull = l - sh(h, 2)
        g_bear = sh(l, 2) - h
        bull_fvg = (g_bull > 0) & (g_bull >= gap_thr) & (sh(c, 1) > sh(o, 1))
        bear_fvg = (g_bear > 0) & (g_bear >= gap_thr) & (sh(c, 1) < sh(o, 1))
    is_buy = bull_sw & bull_fvg
    is_sell = bear_sw & bear_fvg & ~is_buy
    return np.flatnonzero((is_buy | is_sell) & sess), is_buy


def build_setups(cidx, is_buy, h, l, ext_lo, ext_hi, atrv, day_id, mode, buf_k):
    """Cooldown, per-day cap, SL buffer and stop-size gate, in the same order as the Pine script."""
    out, last, cur_day, cnt = [], -10**9, None, 0
    for i in cidx:
        if i - last <= COOLDOWN:
            continue
        d = day_id[i]
        if d != cur_day:
            cur_day, cnt = d, 0
        if cnt >= MAX_PER_DAY:
            continue
        buy = bool(is_buy[i])
        entry = l[i] if buy else h[i]
        a = atrv[i]
        if mode == "usd":
            buf, g_lo, g_hi = 0.60, 1.0, 8.0
        else:
            buf, g_lo, g_hi = buf_k * a, MIN_STOP_ATR * a, MAX_STOP_ATR * a
        sl = ext_lo[i] - buf if buy else ext_hi[i] + buf
        stop = abs(entry - sl)
        if not (g_lo <= stop <= g_hi):
            continue
        last, cnt = i, cnt + 1
        out.append((i, 1 if buy else -1, entry, sl, stop))
    return out


def run_trade(h, l, c, i, side, entry, sl, tps, expiry, max_hold, be_after_tp1):
    """Limit entry at the FVG proximal edge, 3 equal legs at TP1/TP2/TP3.
    Conservative intrabar rules: stop is checked before targets, and targets are never credited on the fill bar."""
    n = len(c)
    stop = abs(entry - sl)
    fill = -1
    for j in range(i + 1, min(n - 1, i + expiry) + 1):
        if (side > 0 and l[j] <= entry) or (side < 0 and h[j] >= entry):
            fill = j
            break
        if (side > 0 and h[j] >= tps[0]) or (side < 0 and l[j] <= tps[0]):
            return None  # ran to TP1 without filling: order cancelled
    if fill < 0:
        return None
    sl_cur, legs_open, R = sl, [True, True, True], 0.0
    last = min(n - 1, fill + max_hold)
    for j in range(fill, last + 1):
        if (side > 0 and l[j] <= sl_cur) or (side < 0 and h[j] >= sl_cur):
            R += sum(legs_open) / 3.0 * side * (sl_cur - entry) / stop
            return R, j
        if j == fill:
            continue
        for k in range(3):
            if legs_open[k] and ((side > 0 and h[j] >= tps[k]) or (side < 0 and l[j] <= tps[k])):
                R += abs(tps[k] - entry) / stop / 3.0
                legs_open[k] = False
                if k == 0 and be_after_tp1:
                    sl_cur = entry
        if not any(legs_open):
            return R, j
    R += sum(legs_open) / 3.0 * side * (c[last] - entry) / stop  # time exit
    return R, last


def run_setups(setups, h, l, c, rr, cost, expiry, max_hold, be):
    res = []
    for (i, side, entry, sl, stop) in setups:
        tps = (entry + side * stop * TP_R[0], entry + side * stop * TP_R[1], entry + side * stop * rr)
        r = run_trade(h, l, c, i, side, entry, sl, tps, expiry, max_hold, be)
        if r is not None:
            res.append((i, r[1], r[0] - cost / stop))
    return np.array(res, float).reshape(-1, 3)  # columns: signal idx, exit idx, net R


# ───────────────────────────── statistics ─────────────────────────────
def stats(R: np.ndarray) -> dict:
    n = len(R)
    if n == 0:
        return dict(n=0, win=np.nan, mean=np.nan, se=np.nan, pf=np.nan, sumR=0.0)
    gw, gl = R[R > 0].sum(), -R[R < 0].sum()
    return dict(n=n, win=100.0 * (R > 0).mean(), mean=R.mean(),
                se=R.std(ddof=1) / np.sqrt(n) if n > 1 else np.nan,
                pf=gw / gl if gl > 0 else np.inf, sumR=R.sum())


def boot_ci(R: np.ndarray, q=(5, 95), reps=4000, seed=1):
    if len(R) < 5:
        return (np.nan, np.nan)
    rng = np.random.default_rng(seed)
    m = rng.choice(R, size=(reps, len(R)), replace=True).mean(axis=1)
    return tuple(np.percentile(m, q))


def prop_view(trades: pd.DataFrame, risk_pct, daily_lim, dd_lim):
    if trades.empty:
        return {}
    t = trades.sort_values("exit_time")
    pnl = t["R"].to_numpy() * risk_pct
    eq = np.cumsum(pnl)
    daily = pd.Series(pnl, index=t["exit_day"].to_numpy()).groupby(level=0).sum()
    return dict(ret_pct=eq[-1], worst_day_pct=daily.min(), lowest_equity_pct=min(0.0, eq.min()),
                max_dd_from_peak_pct=(np.maximum.accumulate(np.maximum(eq, 0)) - eq).max(),
                daily_breaches=int((daily <= -daily_lim).sum()), dd_breached=bool(eq.min() <= -dd_lim))


# ───────────────────────────── per-timeframe run ─────────────────────────────
def run_tf(tf: str, df: pd.DataFrame, a) -> tuple[dict, pd.DataFrame, pd.DataFrame]:
    m = TFS[tf]
    o, h, l, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    idx = df.index
    atrv = wilder_atr(h, l, c)
    mins = idx.hour * 60 + idx.minute
    if m <= 60:
        if a.ny_clock == "newyork":   # real New York clock, DST-aware (matches the Pine default)
            ni = idx.tz_convert("America/New_York")
            nmins = np.asarray(ni.hour * 60 + ni.minute)
            ny = (nmins >= NYC_WIN[0]) & (nmins < NYC_WIN[1])
        else:                          # fixed 13:00-16:00 London
            ny = (np.asarray(mins) >= NY_WIN[0]) & (np.asarray(mins) < NY_WIN[1])
        sess = ((np.asarray(mins) >= LON_WIN[0]) & (np.asarray(mins) < LON_WIN[1])) | ny
    else:
        sess = np.ones(len(df), bool)  # killzones are intraday windows: not applicable on 4H / 1D bars
    day_id = idx.normalize().asi8
    ext_lo = pd.Series(l).rolling(3).min().to_numpy()
    ext_hi = pd.Series(h).rolling(3).max().to_numpy()
    val_start = int(idx.searchsorted(tstamp(VAL[0])))   # unit-safe split (pandas 3 may use us, not ns)
    cost = a.spread + a.slip
    min_tr = max(25, a.min_trades // 3) if tf == "1D" else a.min_trades

    grid = GRID_QUICK if a.quick else GRID
    rows, store = [], {}
    for lb, gp in itertools.product(grid["lookback"], grid["gap"]):
        cidx, is_buy = candidates(o, h, l, c, lb, gp * atrv, sess)
        for bf in grid["buf"]:
            setups = build_setups(cidx, is_buy, h, l, ext_lo, ext_hi, atrv, day_id, "atr", bf)
            for rr in grid["rr"]:
                res = run_setups(setups, h, l, c, rr, cost, a.expiry, a.max_hold, not a.no_be)
                cal_R = res[res[:, 0] < val_start, 2]
                val_R = res[res[:, 0] >= val_start, 2]
                sc, sv = stats(cal_R), stats(val_R)
                key = (lb, gp, bf, rr)
                rows.append(dict(lookback=lb, gap_atr=gp, buf_atr=bf, rr=rr, setups=len(setups),
                                 cal_n=sc["n"], cal_mean=sc["mean"], cal_se=sc["se"], cal_pf=sc["pf"], cal_win=sc["win"],
                                 val_n=sv["n"], val_mean=sv["mean"], val_pf=sv["pf"], val_win=sv["win"]))
                store[key] = (res, len(setups))
    G = pd.DataFrame(rows)
    ok = G[G["cal_n"] >= min_tr].copy()
    summary = dict(tf=tf, bars=len(df), first=str(idx[0].date()), last=str(idx[-1].date()),
                   cal_bars=val_start, val_bars=len(df) - val_start, combos=len(G), min_trades=min_tr)

    # baseline: the Pine defaults in fixed dollars (0.80 gap, 0.60 buffer, 1-8 stop gate, 15 lookback, 2.5R)
    cidx, is_buy = candidates(o, h, l, c, 15, np.full(len(c), 0.80), sess)
    bs = build_setups(cidx, is_buy, h, l, ext_lo, ext_hi, atrv, day_id, "usd", 0.0)
    bres = run_setups(bs, h, l, c, 2.5, cost, a.expiry, a.max_hold, not a.no_be)
    b_cal, b_val = stats(bres[bres[:, 0] < val_start, 2]), stats(bres[bres[:, 0] >= val_start, 2])
    summary.update(base_cal_n=b_cal["n"], base_cal_mean=b_cal["mean"], base_val_n=b_val["n"], base_val_mean=b_val["mean"])

    if ok.empty:
        summary.update(status="INSUFFICIENT CALIBRATION TRADES")
        return summary, G, pd.DataFrame()

    ok["score"] = ok["cal_mean"] - ok["cal_se"].fillna(0)   # pessimistic selection: mean minus 1 standard error
    best = ok.sort_values("score", ascending=False).iloc[0]
    key = (int(best.lookback), float(best.gap_atr), float(best.buf_atr), float(best.rr))
    res, nset = store[key]
    cal_R, val_R = res[res[:, 0] < val_start, 2], res[res[:, 0] >= val_start, 2]
    sc, sv = stats(cal_R), stats(val_R)
    lo, hi = boot_ci(val_R)
    rk = ok[["cal_mean", "val_mean"]].dropna()
    spear = rk["cal_mean"].rank().corr(rk["val_mean"].rank()) if len(rk) > 3 else np.nan
    if sv["n"] < a.min_val_trades:
        status = "INSUFFICIENT VALIDATION TRADES"
    elif sv["mean"] <= 0:
        status = "FAILED (negative validation expectancy)"
    elif lo > 0:
        status = "EDGE SUPPORTED (90% CI above zero)"
    else:
        status = "INCONCLUSIVE (positive mean, CI includes zero)"
    summary.update(status=status, lookback=key[0], gap_atr=key[1], buf_atr=key[2], rr=key[3],
                   cal_n=sc["n"], cal_mean=sc["mean"], cal_pf=sc["pf"], cal_win=sc["win"],
                   val_n=sv["n"], val_mean=sv["mean"], val_pf=sv["pf"], val_win=sv["win"],
                   val_ci_lo=lo, val_ci_hi=hi,
                   grid_pos_val_pct=100.0 * (ok["val_mean"] > 0).mean(), rank_corr=spear,
                   fill_rate=100.0 * len(res) / max(nset, 1))
    T = pd.DataFrame(dict(signal_time=idx[res[:, 0].astype(int)], exit_time=idx[res[:, 1].astype(int)], R=res[:, 2]))
    T["exit_day"] = T["exit_time"].dt.normalize()
    T["period"] = np.where(res[:, 0] < val_start, "calibration", "validation")
    summary["prop"] = prop_view(T[T.period == "validation"], a.risk, a.daily_limit, a.max_dd)
    return summary, G, T


# ───────────────────────────── reporting ─────────────────────────────
def f(x, d=3):
    return "n/a" if x is None or (isinstance(x, float) and not np.isfinite(x)) else f"{x:.{d}f}"


def report(sums: list[dict], a) -> str:
    L = ["# XAU/USD sweep + FVG: calibration / validation", "",
         f"Calibration {CAL[0]} to {CAL[1]}; validation {VAL[0]} to {VAL[1]}. Source: `{a.source}`."
         f" Costs: spread ${a.spread:.2f} + slippage ${a.slip:.2f} per trade, charged in R. R = net of costs.", ""]
    if a.source == "synthetic":
        L += ["> **SYNTHETIC DATA. These numbers only prove the pipeline runs. They say nothing about the strategy.**", ""]
    L += ["| TF | Bars (cal / val) | Params (lookback, gap, buf, RR) | Cal n | Cal exp R | Cal PF | Val n | Val exp R | Val PF | Val 90% CI | Verdict |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for s in sums:
        if "lookback" not in s:
            L.append(f"| {s['tf']} | {s['cal_bars']} / {s['val_bars']} | n/a | | | | | | | | {s['status']} |")
            continue
        L.append(f"| {s['tf']} | {s['cal_bars']} / {s['val_bars']} | {s['lookback']}, {s['gap_atr']}xATR, {s['buf_atr']}xATR, {s['rr']}R "
                 f"| {s['cal_n']} | {f(s['cal_mean'])} | {f(s['cal_pf'], 2)} | {s['val_n']} | {f(s['val_mean'])} | {f(s['val_pf'], 2)} "
                 f"| [{f(s['val_ci_lo'])}, {f(s['val_ci_hi'])}] | {s['status']} |")
    L += ["", "## Baseline: Pine defaults in fixed dollars (uncalibrated)", "",
          "| TF | Cal n | Cal exp R | Val n | Val exp R |", "|---|---|---|---|---|"]
    for s in sums:
        L.append(f"| {s['tf']} | {s['base_cal_n']} | {f(s['base_cal_mean'])} | {s['base_val_n']} | {f(s['base_val_mean'])} |")
    L += ["", "## Overfitting diagnostics (grid of " + str(sums[0]['combos']) + " parameter sets per timeframe)", "",
          "| TF | Grid sets positive in validation | Rank correlation cal vs val | Order fill rate |", "|---|---|---|---|"]
    for s in sums:
        if "lookback" in s:
            L.append(f"| {s['tf']} | {f(s['grid_pos_val_pct'], 0)}% | {f(s['rank_corr'], 2)} | {f(s['fill_rate'], 0)}% |")
    L += ["", f"## Prop-rule view of the validation window ({a.risk}% risk per trade, closed-trade equity)", "",
          f"| TF | Return % | Worst day % | Lowest equity % | Days at or below -{a.daily_limit}% | Breached -{a.max_dd}% floor |", "|---|---|---|---|---|---|"]
    for s in sums:
        p = s.get("prop")
        if p:
            L.append(f"| {s['tf']} | {f(p['ret_pct'], 2)} | {f(p['worst_day_pct'], 2)} | {f(p['lowest_equity_pct'], 2)} | {p['daily_breaches']} | {'yes' if p['dd_breached'] else 'no'} |")
    L += ["", "## How to read this", "",
          "- Parameters were picked on calibration only, by expectancy minus one standard error, with a minimum trade count. Validation was never used for selection.",
          "- Verdict rule: validation expectancy must be positive, have enough trades, and the bootstrap 90% interval for mean R must sit above zero.",
          "- Gap size, SL buffer and stop gate are multiples of ATR(14), because fixed dollar values ($0.80, $0.60) mean different things at $270 gold than at $4,000 gold.",
          "- Fills assume a limit order at the FVG edge, cancelled after "
          f"{a.expiry} bars or if price reaches TP1 first. Stop is checked before targets inside a bar, and targets are not credited on the fill bar.",
          "- Killzone filter applies to 1H and below. On 4H and 1D bars it is switched off, since those bars span the whole day.",
          "- A bar-based backtest cannot model spread widening at the open, requotes or news slippage. Treat results as optimistic."]
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", choices=["csv", "mt5", "synthetic"], default="csv")
    ap.add_argument("--data-dir", default="./data")
    ap.add_argument("--symbol", default="XAUUSD")
    ap.add_argument("--data-tz", default="UTC", help="timezone of the timestamps in your data (MetaQuotes servers ~ Europe/Athens)")
    ap.add_argument("--tfs", default="1D,4H,1H,15M,5M,1M")
    ap.add_argument("--expect-login", type=int, default=None)
    ap.add_argument("--spread", type=float, default=0.30)
    ap.add_argument("--slip", type=float, default=0.10)
    ap.add_argument("--ny-clock", choices=["newyork", "london"], default="newyork",
                    help="NY killzone follows the New York clock (DST-aware, default) or a fixed 13:00-16:00 London")
    ap.add_argument("--risk", type=float, default=0.5)
    ap.add_argument("--daily-limit", type=float, default=5.0)
    ap.add_argument("--max-dd", type=float, default=10.0)
    ap.add_argument("--expiry", type=int, default=10, help="bars an unfilled limit order stays live")
    ap.add_argument("--max-hold", type=int, default=100, help="bars before a filled trade is closed at market")
    ap.add_argument("--no-be", action="store_true", help="do not move the stop to breakeven after TP1")
    ap.add_argument("--min-trades", type=int, default=150, help="minimum calibration trades for a parameter set")
    ap.add_argument("--min-val-trades", type=int, default=30)
    ap.add_argument("--synthetic-bars", type=int, default=30000)
    ap.add_argument("--quick", action="store_true", help="tiny grid, for smoke tests")
    ap.add_argument("--out", default="./results")
    a = ap.parse_args()
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    os.makedirs(a.out, exist_ok=True)

    sums = []
    for tf in [x.strip().upper() for x in a.tfs.split(",")]:
        t0 = time.time()
        try:
            if a.source == "csv":
                path = os.path.join(a.data_dir, f"{a.symbol}_{tf}.csv")
                if not os.path.exists(path):
                    print(f"[{tf}] missing {path}, skipped", file=sys.stderr)
                    continue
                df = load_csv(path, a.data_tz)
            elif a.source == "mt5":
                df = load_mt5(a.symbol, tf, a.data_tz, a.expect_login)
            else:
                df = make_synthetic(tf, a.synthetic_bars, seed=7)
        except Exception as e:  # keep going so one bad timeframe does not hide the rest
            print(f"[{tf}] load failed: {e}", file=sys.stderr)
            continue
        if len(df) < 200:
            print(f"[{tf}] only {len(df)} bars, skipped", file=sys.stderr)
            continue
        cover = f"{df.index[0].date()} to {df.index[-1].date()}"
        if df.index[0] > tstamp("2001-01-01") and a.source != "synthetic":
            print(f"[{tf}] WARNING history starts {df.index[0].date()}, so the 2000-2024 calibration window is only partly covered", file=sys.stderr)
        s, G, T = run_tf(tf, df, a)
        sums.append(s)
        G.to_csv(os.path.join(a.out, f"grid_{tf}.csv"), index=False)
        if not T.empty:
            T.to_csv(os.path.join(a.out, f"trades_{tf}.csv"), index=False)
        print(f"[{tf}] {len(df):>8} bars ({cover})  {s['status']}  {time.time() - t0:.1f}s")

    if not sums:
        sys.exit("No timeframes were processed. Check --data-dir / --source.")
    md = report(sums, a)
    with open(os.path.join(a.out, "report.md"), "w", encoding="utf-8") as fh:
        fh.write(md)
    print("\n" + md)


if __name__ == "__main__":
    main()
