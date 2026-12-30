#!/usr/bin/env python3
"""Omni Brain — C2 Régimen de mercado v0.
1) Construye tabla diaria 2015→hoy desde historico_c2/ (sin mirar al futuro: TradFi/FRED desplazados 1 día,
   CPI/desempleo desplazados 45 días por fecha de publicación).
2) HMM de 4 estados → régimen (calma / normal / estrés / pánico), ordenado por volatilidad de BTC.
3) LightGBM walk-forward anual (2019→): P(caída BTC > 10 % en 10 días) y volatilidad BTC próximos 10 días,
   contra baseline ingenuo. Solo se promueve si gana.
4) Escribe estado de hoy en 05_MODELOS/omni_state_c2_latest.json.
Variables de entorno opcionales: OMNI_C2_DATA, OMNI_MODELS (para pruebas)."""
import glob, json, os
from datetime import datetime, timezone
import numpy as np, pandas as pd, lightgbm as lgb, joblib
from hmmlearn.hmm import GaussianHMM
from sklearn.metrics import roc_auc_score, r2_score
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATA = os.environ.get("OMNI_C2_DATA", os.path.join(ROOT, "02_TELEMETRIA_COSMOSDB_EXPORTADA", "historico_c2"))
OUT = os.environ.get("OMNI_MODELS", os.path.join(ROOT, "05_MODELOS")); os.makedirs(OUT, exist_ok=True)
NOMBRES = ["calma", "normal", "estres", "panico"]

def rd(name):
    p = os.path.join(DATA, f"{name}.parquet")
    return pd.read_parquet(p).assign(date=lambda d: pd.to_datetime(d.date).dt.tz_localize(None).dt.normalize()).drop_duplicates("date", keep="last").set_index("date") if os.path.exists(p) else None

def build_daily():
    btc = rd("binance_BTCUSDT"); ybtc = rd("yahoo_BTC")
    close_btc = (ybtc.close if ybtc is not None else btc.close)
    if btc is not None: close_btc = close_btc.combine_first(btc.close); close_btc.update(btc.close)
    idx = pd.date_range(max(close_btc.index.min(), pd.Timestamp("2015-01-01")), close_btc.index.max(), freq="D")
    d = pd.DataFrame(index=idx); d["btc"] = close_btc.reindex(idx).ffill()
    for k in ["ETH", "SPX", "NDX", "VIX", "DXY", "TNX", "GOLD", "OIL", "HYG", "TLT"]:
        s = rd(f"yahoo_{k}")
        if s is not None: d[k.lower()] = s.close.reindex(idx).ffill(limit=5).shift(1)  # cierre de ayer: sin lookahead
    for k, lag in {"DGS10": 1, "DGS2": 1, "T10Y2Y": 1, "DFF": 1, "BAMLH0A0HYM2": 1, "WALCL": 7, "RRPONTSYD": 1, "WTREGEN": 7, "NFCI": 7, "CPIAUCSL": 45, "UNRATE": 45}.items():
        s = rd(f"fred_{k}")
        if s is not None: d[k.lower()] = s.value.reindex(pd.date_range(s.index.min(), idx.max())).ffill().shift(lag).reindex(idx)
    s = rd("llama_stablecoins"); d["stable"] = s.stable_supply_usd.reindex(idx).ffill() if s is not None else np.nan
    s = rd("fear_greed"); d["fng"] = s.fear_greed.reindex(idx).ffill(limit=3) if s is not None else np.nan
    r = np.log(d.btc).diff()
    f = pd.DataFrame(index=idx)
    f["btc_ret_1d"] = r; f["btc_mom_30"] = np.log(d.btc).diff(30)
    f["btc_rv_20"] = r.rolling(20).std() * np.sqrt(365); f["btc_rv_ratio"] = r.rolling(5).std() / r.rolling(60).std()
    f["btc_dd_90"] = d.btc / d.btc.rolling(90).max() - 1
    if "eth" in d: f["eth_btc_30"] = np.log(d.eth / d.btc).diff(30)
    if "spx" in d:
        rs = np.log(d.spx).diff(); f["spx_rv_20"] = rs.rolling(20).std() * np.sqrt(252); f["spx_dd_60"] = d.spx / d.spx.rolling(60).max() - 1
        f["btc_spx_corr_60"] = r.rolling(60).corr(rs)
    if "vix" in d: f["vix"] = d.vix; f["vix_z_1y"] = (d.vix - d.vix.rolling(365).mean()) / d.vix.rolling(365).std()
    for k in ["dxy", "gold", "oil"]:
        if k in d: f[f"{k}_chg_20"] = np.log(d[k]).diff(20)
    if {"hyg", "tlt"} <= set(d): f["credito_chg_20"] = np.log(d.hyg / d.tlt).diff(20)  # cae = estrés de crédito
    if "dgs10" in d: f["y10_chg_20"] = d.dgs10.diff(20)
    if "t10y2y" in d: f["curva_10y2y"] = d.t10y2y
    if "bamlh0a0hym2" in d: f["hy_spread"] = d.bamlh0a0hym2; f["hy_chg_20"] = d.bamlh0a0hym2.diff(20)
    if "nfci" in d: f["nfci"] = d.nfci
    if {"walcl", "rrpontsyd", "wtregen"} <= set(d):
        liq = d.walcl / 1e3 - d.rrpontsyd - d.wtregen / 1e3  # liquidez neta aprox (miles de M USD)
        f["liq_neta_chg_28"] = liq.pct_change(28)
    if "cpiaucsl" in d: f["cpi_yoy"] = d.cpiaucsl.pct_change(365)
    if "dff" in d: f["fed_funds"] = d.dff
    f["stable_chg_30"] = d.stable.pct_change(30); f["fng"] = d.fng
    # objetivos (futuro — solo para entrenar)
    fut_min = d.btc[::-1].rolling(10, min_periods=10).min()[::-1].shift(-1)
    f["y_dd10"] = ((fut_min / d.btc - 1) < -0.10).astype(float).where(fut_min.notna())
    f["y_rv10"] = r[::-1].rolling(10).std()[::-1].shift(-1) * np.sqrt(365)
    f["btc"] = d.btc
    return f

HMM_FEATS = ["btc_ret_1d", "btc_rv_20", "btc_dd_90", "spx_rv_20", "vix", "credito_chg_20", "dxy_chg_20"]  # hy_spread FRED solo trae 3 años -> proxy HYG/TLT

def fit_hmm(f):
    cols = [c for c in HMM_FEATS if c in f]
    X = f[cols].dropna(); mu, sd = X.mean(), X.std(); Z = ((X - mu) / sd).clip(-6, 6).values
    best = None
    for seed in range(5):
        m = GaussianHMM(n_components=4, covariance_type="diag", n_iter=300, random_state=seed).fit(Z)
        s = m.score(Z)
        if best is None or s > best[0]: best = (s, m)
    m = best[1]; states = m.predict(Z)
    order = np.argsort([X.btc_rv_20.values[states == k].mean() for k in range(4)])  # por volatilidad
    remap = {old: new for new, old in enumerate(order)}
    post = m.predict_proba(Z)[:, order]
    reg = pd.DataFrame(post, index=X.index, columns=[f"p_{n}" for n in NOMBRES]); reg["regimen"] = [NOMBRES[remap[s]] for s in states]
    resumen = {}
    for n in NOMBRES:
        sel = reg.regimen == n; ret = f.btc_ret_1d.reindex(X.index)[sel]
        runs = (reg.regimen != reg.regimen.shift()).cumsum()[sel]
        resumen[n] = {"dias": int(sel.sum()), "pct_tiempo": round(100 * sel.mean(), 1), "btc_ret_diario_medio_pct": round(100 * ret.mean(), 3),
                      "btc_vol_anual_media": round(f.btc_rv_20.reindex(X.index)[sel].mean(), 3), "duracion_media_dias": round(runs.value_counts().mean(), 1) if len(runs) else None}
    joblib.dump({"hmm": m, "cols": cols, "mu": mu, "sd": sd, "order": order.tolist()}, os.path.join(OUT, "regime_v0_hmm.pkl"))
    return reg, resumen

def walk_forward(f):
    NIVELES = {"cpi_yoy", "fed_funds", "vix", "hy_spread", "nfci", "curva_10y2y", "fng"}  # niveles lentos = memorizan épocas
    feats = [c for c in f.columns if not c.startswith("y_") and c != "btc" and c not in NIVELES]
    res = {"dd10": {}, "rv10": {}}; preds = []
    years = sorted(set(f.index.year)); years = [y for y in years if y >= 2019]
    for y in years:
        tr = f[(f.index >= pd.Timestamp(f"{y}-01-01") - pd.Timedelta(days=4*365)) & (f.index < pd.Timestamp(f"{y}-01-01") - pd.Timedelta("11D"))].dropna(subset=["y_dd10", "y_rv10", "btc_rv_20"])
        te = f[f.index.year == y].dropna(subset=["y_dd10", "y_rv10", "btc_rv_20"])
        if len(tr) < 500 or len(te) < 30 or te.y_dd10.nunique() < 2: continue
        c = lgb.LGBMClassifier(n_estimators=300, learning_rate=0.03, num_leaves=15, min_child_samples=40, subsample=0.8, subsample_freq=1, colsample_bytree=0.7, verbose=-1).fit(tr[feats], tr.y_dd10)
        g = lgb.LGBMRegressor(n_estimators=300, learning_rate=0.03, num_leaves=15, min_child_samples=40, subsample=0.8, subsample_freq=1, colsample_bytree=0.7, verbose=-1).fit(tr[feats], np.log(tr.y_rv10))
        pc, pg = c.predict_proba(te[feats])[:, 1], g.predict(te[feats])
        b = np.polyfit(np.log(tr.btc_rv_20), np.log(tr.y_rv10), 1)
        res["dd10"][y] = {"auc_modelo": round(roc_auc_score(te.y_dd10, pc), 3), "auc_ingenuo_rv20": round(roc_auc_score(te.y_dd10, te.btc_rv_20), 3), "tasa_eventos": round(te.y_dd10.mean(), 3)}
        res["rv10"][y] = {"r2_modelo": round(r2_score(np.log(te.y_rv10), pg), 3), "r2_ingenuo": round(r2_score(np.log(te.y_rv10), np.polyval(b, np.log(te.btc_rv_20))), 3)}
        preds.append(pd.DataFrame({"p_dd10": pc, "rv10_pred": np.exp(pg), "y_dd10": te.y_dd10, "btc_rv_20": te.btc_rv_20}, index=te.index))
    P = pd.concat(preds)
    res["global"] = {"auc_dd10_modelo": round(roc_auc_score(P.y_dd10, P.p_dd10), 3), "auc_dd10_ingenuo": round(roc_auc_score(P.y_dd10, P.btc_rv_20), 3)}
    res["global"]["modelo_gana"] = res["global"]["auc_dd10_modelo"] > res["global"]["auc_dd10_ingenuo"]
    return res, feats

def main():
    f = build_daily()
    reg, resumen = fit_hmm(f)
    wf, feats = walk_forward(f)
    valido = bool(wf["global"]["modelo_gana"])  # el predictor solo se usa si le gana al baseline
    full = f.dropna(subset=["y_dd10", "y_rv10", "btc_rv_20"]); full = full[full.index >= full.index.max() - pd.Timedelta(days=4*365)]  # ventana móvil 4 años
    c = lgb.LGBMClassifier(n_estimators=300, learning_rate=0.03, num_leaves=15, min_child_samples=40, subsample=0.8, subsample_freq=1, colsample_bytree=0.7, verbose=-1).fit(full[feats], full.y_dd10)
    c.booster_.save_model(os.path.join(OUT, "regime_v0_dd10.txt"))
    imp = sorted(zip(feats, c.feature_importances_.tolist()), key=lambda x: -x[1])[:10]
    hoy = f.index.max(); p_dd = float(c.predict_proba(f.loc[[hoy], feats])[:, 1][0])
    r_hoy = reg.iloc[-1]
    estado = {"generado_utc": datetime.now(timezone.utc).isoformat(), "fecha_datos": str(hoy.date()), "capa": "C2_regimen", "modelo": "regime_v1",
              "regimen": r_hoy.regimen, "prob_regimen": {n: round(float(r_hoy[f"p_{n}"]), 3) for n in NOMBRES},
              "p_caida_btc_10pct_10d": round(p_dd, 3) if valido else None, "predictor_dd10_validado": valido,
              "btc_vol_anual_20d": round(float(f.btc_rv_20.iloc[-1]), 3),
              "indicadores": {k: (round(float(f[k].iloc[-1]), 4) if k in f and pd.notna(f[k].iloc[-1]) else None) for k in
                              ["btc_dd_90", "btc_mom_30", "spx_rv_20", "vix", "vix_z_1y", "dxy_chg_20", "y10_chg_20", "credito_chg_20", "stable_chg_30", "fng", "btc_spx_corr_60"]},
              "semaforo": "rojo" if (r_hoy.regimen == "panico" or (valido and p_dd > 0.35)) else "ambar" if (r_hoy.regimen == "estres" or (valido and p_dd > 0.2)) else "verde"}
    json.dump(estado, open(os.path.join(OUT, "omni_state_c2_latest.json"), "w"), indent=2, ensure_ascii=False)
    reg.join(f[["btc"]]).to_parquet(os.path.join(OUT, "regime_v0_historia.parquet"))
    met = {"estado_hoy": estado, "regimenes": resumen, "walk_forward": wf, "top_features_dd10": imp, "filas": len(f), "desde": str(f.index.min().date())}
    json.dump(met, open(os.path.join(OUT, "regime_v0_metricas.json"), "w"), indent=2, ensure_ascii=False, default=str)
    print(json.dumps(met, indent=1, ensure_ascii=False, default=str))

if __name__ == "__main__":
    main()
