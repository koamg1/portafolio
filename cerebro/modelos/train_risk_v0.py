#!/usr/bin/env python3
"""Omni Brain — módulo de riesgo v0.
Entrena 2 modelos por walk-forward sobre el dataset sincronizado:
  A) volatilidad futura 30 s (regresión)      B) P(shock 30 s) con shock = |ret30| > max(3σ_1h, costo)
y los compara contra un baseline ingenuo. Guarda modelos + métricas en 05_MODELOS/.
No toca Cosmos."""
import glob, json, os, sys
import numpy as np, pandas as pd, lightgbm as lgb
from sklearn.metrics import roc_auc_score, r2_score
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATA = os.path.join(ROOT, "02_TELEMETRIA_COSMOSDB_EXPORTADA", "sync_market_spreads")
OUT = os.path.join(ROOT, "05_MODELOS"); os.makedirs(OUT, exist_ok=True)
COST_BPS = 9.0  # taker Hyperliquid 4,5 bps x2
SYMS = ["BTC_PERP", "ETH_PERP", "SOL_PERP"]

def load():
    d = pd.concat([pd.read_parquet(f) for f in glob.glob(os.path.join(DATA, "ms_*.parquet"))]).drop_duplicates("id")
    d = d[d.symbol.isin(SYMS)].copy()
    d["t"] = pd.to_datetime(d.timestamp, utc=True, format="mixed")
    return d.sort_values(["symbol", "t"])

def features(g):
    g = g.set_index("t").copy()
    lr = np.log(g.mid_price).diff() * 1e4
    for w in ["1min", "5min", "15min", "1h"]:
        g[f"rv_{w}"] = lr.rolling(w, min_periods=5).std()
        g[f"absret_{w}"] = (np.log(g.mid_price) - np.log(g.mid_price.shift(freq=w).reindex(g.index, method="nearest"))).abs() * 1e4 if False else lr.rolling(w, min_periods=5).sum().abs()
    g["rv_ratio_1m_1h"] = g.rv_1min / g.rv_1h
    g["imb"] = (g.depth_ratio - 0.5).abs()
    g["depth_tot_log"] = np.log1p(g.bid_depth_usd + g.ask_depth_usd)
    g["depth_chg_5m"] = g.depth_tot_log.diff(55)
    g["spread_z"] = (g.spread_bps - g.spread_bps.rolling("1h").mean()) / g.spread_bps.rolling("1h").std()
    h = g.index.hour + g.index.minute / 60
    g["hs"], g["hc"] = np.sin(2 * np.pi * h / 24), np.cos(2 * np.pi * h / 24)
    g["us_open"] = ((h >= 13.5) & (h < 20)).astype(int)
    g["weekend"] = (g.index.dayofweek >= 5).astype(int)
    past30 = np.log(g.mid_price).diff(6) * 1e4
    g["sigma_1h"] = past30.rolling("1h", min_periods=200).std()
    g["y_vol"] = np.log1p(g.gt_vol_30s_bps)
    g["y_shock"] = (g.gt_return_30s_bps.abs() > np.maximum(3 * g.sigma_1h, COST_BPS + g.spread_bps)).astype(int)
    return g.reset_index()

MACRO = ["dxy_return_1h_pct", "nasdaq_return_1h_pct", "macro_risk_sentiment", "stablecoin_net_flow_24h_m",
         "geopolitical_risk", "monetary_shock", "regulatory_political_risk"]
MICRO = ["rv_1min", "rv_5min", "rv_15min", "rv_1h", "absret_1min", "absret_5min", "absret_15min", "rv_ratio_1m_1h",
         "spread_bps", "spread_z", "depth_ratio", "imb", "depth_tot_log", "depth_chg_5m", "ofi", "sigma_1h"]
TIME = ["hs", "hc", "us_open", "weekend", "sym_id"]
CROSS = ["btc_rv_1min", "btc_rv_5min"]

def main():
    d = load()
    f = pd.concat([features(g) for _, g in d.groupby("symbol")])
    btc = f[f.symbol == "BTC_PERP"][["t", "rv_1min", "rv_5min"]].rename(columns={"rv_1min": "btc_rv_1min", "rv_5min": "btc_rv_5min"}).sort_values("t")
    f = pd.merge_asof(f.sort_values("t"), btc, on="t", direction="backward", tolerance=pd.Timedelta("15s"))
    f["sym_id"] = f.symbol.map({s: i for i, s in enumerate(SYMS)})
    f = f.dropna(subset=["y_vol", "sigma_1h", "rv_1h"])
    split = pd.Timestamp("2026-09-21", tz="UTC"); emb = pd.Timedelta("2min")
    tr, te = f[f.t < split - emb], f[f.t >= split]
    res = {"train_rows": len(tr), "test_rows": len(te), "train": [str(tr.t.min()), str(tr.t.max())], "test": [str(te.t.min()), str(te.t.max())],
           "shock_rate_train": round(tr.y_shock.mean(), 4), "shock_rate_test": round(te.y_shock.mean(), 4)}
    report = {}
    for name, feats in {"solo_micro": MICRO + TIME + CROSS, "micro+macro": MICRO + TIME + CROSS + MACRO}.items():
        # A) volatilidad
        ma = lgb.LGBMRegressor(n_estimators=400, learning_rate=0.03, num_leaves=31, min_child_samples=200, subsample=0.8, subsample_freq=1, colsample_bytree=0.8, verbose=-1)
        ma.fit(tr[feats], tr.y_vol); pa = ma.predict(te[feats])
        # B) shock
        mb = lgb.LGBMClassifier(n_estimators=400, learning_rate=0.03, num_leaves=31, min_child_samples=300, subsample=0.8, subsample_freq=1, colsample_bytree=0.8, verbose=-1)
        mb.fit(tr[feats], tr.y_shock); pb = mb.predict_proba(te[feats])[:, 1]
        report[name] = {"vol_R2": round(r2_score(te.y_vol, pa), 4), "vol_corr": round(np.corrcoef(te.y_vol, pa)[0, 1], 4),
                        "shock_AUC": round(roc_auc_score(te.y_shock, pb), 4),
                        "shock_precision_top1pct": round(te.y_shock[pb >= np.quantile(pb, 0.99)].mean(), 4),
                        "top_features_vol": [k for k, _ in sorted(zip(feats, ma.feature_importances_), key=lambda x: -x[1])[:8]],
                        "top_features_shock": [k for k, _ in sorted(zip(feats, mb.feature_importances_), key=lambda x: -x[1])[:8]]}
        ma.booster_.save_model(os.path.join(OUT, f"risk_v0_vol_{name}.txt")); mb.booster_.save_model(os.path.join(OUT, f"risk_v0_shock_{name}.txt"))
    # baseline ingenuo: vol futura ≈ vol pasada 5 min (ajuste lineal en train)
    x_tr, x_te = np.log1p(tr.rv_5min), np.log1p(te.rv_5min)
    b = np.polyfit(x_tr, tr.y_vol, 1); pn = np.polyval(b, x_te)
    report["baseline_ingenuo"] = {"vol_R2": round(r2_score(te.y_vol, pn), 4), "vol_corr": round(np.corrcoef(te.y_vol, pn)[0, 1], 4),
                                  "shock_AUC": round(roc_auc_score(te.y_shock, te.rv_1min / te.sigma_1h), 4)}
    res["modelos"] = report
    json.dump(res, open(os.path.join(OUT, "risk_v0_metricas.json"), "w"), indent=2, ensure_ascii=False)
    print(json.dumps(res, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    main()
