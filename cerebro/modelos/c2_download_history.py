#!/usr/bin/env python3
"""Omni Brain — C2 Régimen: descarga de historia diaria GRATUITA.
Idempotente: cada ejecución vuelve a bajar la serie completa y sobrescribe (series diarias = pocos KB).
Dominios necesarios: query1.finance.yahoo.com, fred.stlouisfed.org, stablecoins.llama.fi,
api.alternative.me, data-api.binance.vision
Salida: 02_TELEMETRIA_COSMOSDB_EXPORTADA/historico_c2/*.parquet + _estado_descarga.json"""
import io, json, os, time
from datetime import datetime, timezone
import pandas as pd, requests
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OUT = os.path.join(ROOT, "02_TELEMETRIA_COSMOSDB_EXPORTADA", "historico_c2"); os.makedirs(OUT, exist_ok=True)
H = {"User-Agent": "Mozilla/5.0 (OmniKoomy research)"}
S = requests.Session(); S.headers.update(H)

YAHOO = {  # mercado tradicional + cripto largo plazo
    "SPX": "^GSPC", "NDX": "^NDX", "VIX": "^VIX", "DXY": "DX-Y.NYB", "TNX": "^TNX",
    "GOLD": "GC=F", "OIL": "CL=F", "BTC": "BTC-USD", "ETH": "ETH-USD", "HYG": "HYG", "TLT": "TLT"}
FRED = {  # macro / liquidez / crédito
    "DGS10": "Tasa 10Y", "DGS2": "Tasa 2Y", "T10Y2Y": "Curva 10Y-2Y", "DFF": "Fed Funds efectiva",
    "BAMLH0A0HYM2": "Spread high-yield", "WALCL": "Balance Fed", "RRPONTSYD": "Reverse repo",
    "WTREGEN": "Cuenta del Tesoro (TGA)", "CPIAUCSL": "CPI", "UNRATE": "Desempleo", "NFCI": "Condiciones financieras Chicago Fed"}
BINANCE = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]

def yahoo(sym):
    r = S.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}", params={"period1": 0, "period2": int(time.time()), "interval": "1d"}, timeout=30)
    r.raise_for_status(); j = r.json()["chart"]["result"][0]; q = j["indicators"]["quote"][0]
    df = pd.DataFrame({"date": pd.to_datetime(j["timestamp"], unit="s").normalize(), "open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"], "volume": q["volume"]})
    return df.dropna(subset=["close"]).drop_duplicates("date", keep="last")

def fred(sid):
    r = S.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": sid}, timeout=30); r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text)); df.columns = ["date", "value"]
    df["date"] = pd.to_datetime(df.date); df["value"] = pd.to_numeric(df.value, errors="coerce")
    return df.dropna()

def binance(sym):
    rows, start = [], 0
    while True:
        r = S.get("https://data-api.binance.vision/api/v3/klines", params={"symbol": sym, "interval": "1d", "startTime": start, "limit": 1000}, timeout=30)
        r.raise_for_status(); k = r.json()
        if not k: break
        rows += k; start = k[-1][0] + 86_400_000
        if len(k) < 1000: break
    df = pd.DataFrame(rows).iloc[:, :9]; df.columns = ["t", "open", "high", "low", "close", "volume", "tc", "quote_vol", "trades"]
    df["date"] = pd.to_datetime(df.t, unit="ms"); df = df.drop(columns=["t", "tc"])
    return df.astype({c: float for c in ["open", "high", "low", "close", "volume", "quote_vol"]})

def stablecoins():
    r = S.get("https://stablecoins.llama.fi/stablecoincharts/all", timeout=60); r.raise_for_status()
    df = pd.DataFrame([{"date": pd.to_datetime(int(x["date"]), unit="s"), "stable_supply_usd": x.get("totalCirculatingUSD", {}).get("peggedUSD")} for x in r.json()])
    return df.dropna()

def fear_greed():
    r = S.get("https://api.alternative.me/fng/", params={"limit": 0}, timeout=30); r.raise_for_status()
    df = pd.DataFrame(r.json()["data"]); df["date"] = pd.to_datetime(df.timestamp.astype(int), unit="s")
    return df[["date"]].assign(fear_greed=df.value.astype(float)).sort_values("date")

def main():
    estado = {"utc": datetime.now(timezone.utc).isoformat(), "ok": {}, "error": {}}
    jobs = [(f"yahoo_{k}", lambda v=v: yahoo(v)) for k, v in YAHOO.items()] + \
           [(f"fred_{k}", lambda k=k: fred(k)) for k in FRED] + \
           [(f"binance_{s}", lambda s=s: binance(s)) for s in BINANCE] + \
           [("llama_stablecoins", stablecoins), ("fear_greed", fear_greed)]
    for name, fn in jobs:
        try:
            df = fn(); df.to_parquet(os.path.join(OUT, f"{name}.parquet"), index=False)
            estado["ok"][name] = {"filas": len(df), "desde": str(df.date.min().date()), "hasta": str(df.date.max().date())}
            print(f"OK  {name:28s} {len(df):6d} filas  {df.date.min().date()} → {df.date.max().date()}", flush=True)
        except Exception as e:
            estado["error"][name] = str(e)[:200]; print(f"ERR {name}: {str(e)[:120]}", flush=True)
        time.sleep(0.4)
    json.dump(estado, open(os.path.join(OUT, "_estado_descarga.json"), "w"), indent=2, ensure_ascii=False)

if __name__ == "__main__":
    main()
