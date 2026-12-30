"""
omni_risk_sensor.py — Sensor de riesgo de mercado del cerebro Omni (Fase 1).

Graba lo que CADUCA (Binance guarda ~30 días de OI y long/short) y lo que falta en el cerebro:
  deriv_binance  : OI, funding, mark/index, long/short (global y top), taker compra/venta — BTC, ETH, SOL (5 min)
  deriv_hl       : Hyperliquid OI/funding/premium por moneda + agregados (OI total, OI de memes) (5 min)
  vol_deribit    : DVOL (volatilidad implícita) BTC y ETH (5 min)
  cb_premium     : prima Coinbase vs Binance en BTC (5 min) — demanda institucional EE.UU.
  memes          : cap. de mercado de la categoría meme, dominancia BTC/ETH, trending, ritmo de pools nuevos
                   (Solana/Base), pools en tendencia, gasto en "boosts" de DexScreener (15 min)
  liq_binance    : liquidaciones por minuto (stream forceOrder; SUB-REPORTA: máx. 1 por símbolo/seg) — opcional
Todo son APIs públicas sin clave. Solo lecturas. Escribe JSONL a disco y, si no es DRY_RUN, a Cosmos
`KoamDataLake/risk_telemetry` (partition key /source).

IMPORTANTE: Binance bloquea IPs de EE.UU. → desplegar en un servidor fuera de EE.UU..
Clave Cosmos: credencial systemd `cosmos_key` · COSMOS_KEY_FILE · COSMOS_KEY (nunca se imprime).
Variables: RISK_DRY_RUN=1 · RISK_DATA_DIR=./risk_data · RISK_SYMBOLS=BTC,ETH,SOL · RISK_LIQ_STREAM=1 ·
           RISK_MEME_PERPS=... · RISK_ONCE=1 (una pasada y salir; para pruebas)
"""
import json
import logging
import os
import statistics
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import requests

log = logging.getLogger("omni_risk_sensor")
UA = {"User-Agent": "KoamAnalytics-OmniRiskSensor/1.0", "Accept": "application/json"}
FAPI = "https://fapi.binance.com"
SPOT = "https://api.binance.com"
HL = "https://api.hyperliquid.xyz/info"
DERIBIT = "https://www.deribit.com/api/v2/public/get_volatility_index_data"
COINBASE = "https://api.exchange.coinbase.com/products/BTC-USD/ticker"
CG = "https://api.coingecko.com/api/v3"
GT = "https://api.geckoterminal.com/api/v2"
DEXS = "https://api.dexscreener.com"
SYMBOLS = [s.strip().upper() for s in os.getenv("RISK_SYMBOLS", "BTC,ETH,SOL").split(",") if s.strip()]
MEME_PERPS = [s.strip() for s in os.getenv(
    "RISK_MEME_PERPS", "DOGE,kPEPE,WIF,kBONK,POPCAT,FARTCOIN,TRUMP,kSHIB,PENGU,MOODENG,BRETT,SPX,PNUT,MEW").split(",") if s.strip()]


def _now():
    t = time.time()
    return t, datetime.fromtimestamp(t, timezone.utc).isoformat()


def _doc(source: str, key: str, fields: Dict[str, Any]) -> Dict[str, Any]:
    unix, iso = _now()
    return {
        "id": f"{source}_{key}_{int(unix)}",
        "source": source,
        "key": key,
        "t": iso,
        "unix": int(unix),
        "cuando_lo_supimos": iso,
        "origen": "en_vivo",
        **fields
    }


def _get(url, params=None, headers=None, timeout=15):
    r = requests.get(url, params=params, headers={**UA, **(headers or {})}, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _post(url, body, timeout=15):
    r = requests.post(url, json=body, headers=UA, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _f(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ----------------------------------------------------------------------------- colectores
def collect_binance_derivs(get=_get) -> List[Dict[str, Any]]:
    prem = {p["symbol"]: p for p in get(f"{FAPI}/fapi/v1/premiumIndex")}
    out = []
    for s in SYMBOLS:
        sym = f"{s}USDT"
        p = prem.get(sym, {})
        mark = _f(p.get("markPrice"))
        oi = _f(get(f"{FAPI}/fapi/v1/openInterest", {"symbol": sym}).get("openInterest"))
        def last(path):
            rows = get(f"{FAPI}{path}", {"symbol": sym, "period": "5m", "limit": 1})
            return rows[-1] if rows else {}
        gls, tls, tak = (last("/futures/data/globalLongShortAccountRatio"),
                         last("/futures/data/topLongShortPositionRatio"),
                         last("/futures/data/takerlongshortRatio"))
        out.append(_doc("deriv_binance", s, {
            "mark": mark, "index": _f(p.get("indexPrice")), "funding_rate": _f(p.get("lastFundingRate")),
            "basis_bps": ((mark / _f(p.get("indexPrice")) - 1) * 1e4) if mark and _f(p.get("indexPrice")) else None,
            "oi_coin": oi, "oi_usd": (oi * mark) if oi and mark else None,
            "ls_global": _f(gls.get("longShortRatio")), "long_pct_global": _f(gls.get("longAccount")),
            "ls_top_pos": _f(tls.get("longShortRatio")),
            "taker_buy_sell": _f(tak.get("buySellRatio")), "taker_buy_vol": _f(tak.get("buyVol")),
            "taker_sell_vol": _f(tak.get("sellVol")),
        }))
    return out


def collect_hyperliquid(post=_post) -> List[Dict[str, Any]]:
    meta, ctxs = post(HL, {"type": "metaAndAssetCtxs"})
    rows = []
    for u, c in zip(meta["universe"], ctxs):
        mark = _f(c.get("markPx"))
        oi = _f(c.get("openInterest"), 0.0)
        rows.append({"coin": u["name"], "mark": mark, "funding": _f(c.get("funding")), "premium": _f(c.get("premium")),
                     "oi_usd": (oi * mark) if mark else 0.0, "vol24_usd": _f(c.get("dayNtlVlm"), 0.0)})
    out = [_doc("deriv_hl", r["coin"], r) for r in rows if r["coin"] in SYMBOLS]
    total = sum(r["oi_usd"] for r in rows)
    memes = [r for r in rows if r["coin"] in MEME_PERPS]
    meme_oi = sum(r["oi_usd"] for r in memes)
    top = sorted(rows, key=lambda r: r["oi_usd"], reverse=True)[:10]
    out.append(_doc("deriv_hl", "_aggregate", {
        "oi_total_usd": total, "vol24_total_usd": sum(r["vol24_usd"] for r in rows), "n_perps": len(rows),
        "meme_oi_usd": meme_oi, "meme_oi_share": (meme_oi / total) if total else None,
        "meme_funding_median": statistics.median([r["funding"] for r in memes if r["funding"] is not None]) if memes else None,
        "top_oi": [{"coin": r["coin"], "oi_usd": round(r["oi_usd"]), "funding": r["funding"]} for r in top],
    }))
    return out


def collect_deribit_dvol(get=_get) -> List[Dict[str, Any]]:
    out = []
    end = int(time.time() * 1000)
    for cur in ("BTC", "ETH"):
        res = get(DERIBIT, {"currency": cur, "start_timestamp": end - 3 * 3600 * 1000, "end_timestamp": end, "resolution": "60"})
        data = (res.get("result") or {}).get("data") or []
        if data:
            ts, o, h, l, c = data[-1][:5]
            out.append(_doc("vol_deribit", cur, {"dvol": _f(c), "dvol_ts": int(ts)}))
    return out


def collect_coinbase_premium(get=_get) -> List[Dict[str, Any]]:
    cb = _f(get(COINBASE).get("price"))
    bn = _f(get(f"{SPOT}/api/v3/ticker/price", {"symbol": "BTCUSDT"}).get("price"))
    if not cb or not bn:
        return []
    return [_doc("cb_premium", "BTC", {"coinbase_usd": cb, "binance_usdt": bn, "premium_bps": (cb / bn - 1) * 1e4,
                                       "nota": "USDT≈USD; un desvío de USDT contamina la prima"})]


def _pool_rate_per_min(pools: List[Dict[str, Any]]) -> Optional[float]:
    ts = []
    for p in pools:
        c = (p.get("attributes") or {}).get("pool_created_at")
        if c:
            ts.append(datetime.fromisoformat(c.replace("Z", "+00:00")).timestamp())
    if len(ts) < 2:
        return None
    span = (max(ts) - min(ts)) / 60.0
    return (len(ts) - 1) / span if span > 0 else None


def collect_memes(get=_get) -> List[Dict[str, Any]]:
    out = []
    cats = get(f"{CG}/coins/categories")
    meme = next((c for c in cats if c.get("id") == "meme-token"), None)
    glob = get(f"{CG}/global").get("data", {})
    total = _f((glob.get("total_market_cap") or {}).get("usd"))
    mcp = glob.get("market_cap_percentage") or {}
    trending = get(f"{CG}/search/trending").get("coins", [])
    out.append(_doc("memes", "coingecko", {
        "meme_mcap_usd": _f(meme.get("market_cap")) if meme else None,
        "meme_mcap_chg24_pct": _f(meme.get("market_cap_change_24h")) if meme else None,
        "meme_vol24_usd": _f(meme.get("volume_24h")) if meme else None,
        "total_mcap_usd": total, "meme_share": (_f(meme.get("market_cap")) / total) if meme and total else None,
        "btc_dominance": _f(mcp.get("btc")), "eth_dominance": _f(mcp.get("eth")),
        "total_vol24_usd": _f((glob.get("total_volume") or {}).get("usd")),
        "trending": [{"sym": (c.get("item") or {}).get("symbol"), "rank": (c.get("item") or {}).get("market_cap_rank")}
                     for c in trending[:10]],
        "trending_sin_rank_pct": (sum(1 for c in trending if not (c.get("item") or {}).get("market_cap_rank") or
                                      (c.get("item") or {}).get("market_cap_rank", 0) > 300) / len(trending)) if trending else None,
    }))
    gt_h = {"Accept": "application/json;version=20230302"}
    for net in ("solana", "base"):
        new = get(f"{GT}/networks/{net}/new_pools", headers=gt_h).get("data", [])
        tr = get(f"{GT}/networks/{net}/trending_pools", headers=gt_h).get("data", [])
        tr_rows = []
        for p in tr[:10]:
            a = p.get("attributes") or {}
            tr_rows.append({"name": a.get("name"), "vol24": _f((a.get("volume_usd") or {}).get("h24")),
                            "chg24": _f((a.get("price_change_percentage") or {}).get("h24")), "fdv": _f(a.get("fdv_usd"))})
        chg = [r["chg24"] for r in tr_rows if r["chg24"] is not None]
        out.append(_doc("memes", f"gt_{net}", {
            "new_pools_per_min": _pool_rate_per_min(new), "trending_vol24_sum": sum(r["vol24"] or 0 for r in tr_rows),
            "trending_chg24_median": statistics.median(chg) if chg else None, "trending": tr_rows}))
    boosts = get(f"{DEXS}/token-boosts/top/v1")
    boosts = boosts if isinstance(boosts, list) else []
    out.append(_doc("memes", "dexscreener_boosts", {
        "n_top_boosted": len(boosts), "boost_total_amount": sum(_f(b.get("totalAmount"), 0.0) for b in boosts),
        "by_chain": {c: sum(1 for b in boosts if b.get("chainId") == c) for c in {b.get("chainId") for b in boosts}}}))
    return out


COLLECTORS: Dict[str, Dict[str, Any]] = {
    "deriv_binance": {"fn": collect_binance_derivs, "every": 300},
    "deriv_hl": {"fn": collect_hyperliquid, "every": 300},
    "vol_deribit": {"fn": collect_deribit_dvol, "every": 300},
    "cb_premium": {"fn": collect_coinbase_premium, "every": 300},
    "memes": {"fn": collect_memes, "every": 900},
}


# ----------------------------------------------------------------------------- liquidaciones (opcional)
class LiqAggregator:
    """Agrega el stream forceOrder por minuto y símbolo. SELL = se liquidó un largo; BUY = un corto."""
    def __init__(self):
        self.lock = threading.Lock()
        self.buckets: Dict[tuple, Dict[str, float]] = {}

    def add(self, msg: Dict[str, Any]):
        o = msg.get("o") or {}
        sym = o.get("s", "")
        if not sym.endswith("USDT"):
            return
        base = sym[:-4]
        qty, px = _f(o.get("z")) or _f(o.get("q"), 0.0), _f(o.get("ap")) or _f(o.get("p"), 0.0)
        minute = int((_f(o.get("T"), time.time() * 1000)) // 60000)
        side = "long_liq" if o.get("S") == "SELL" else "short_liq"
        key = (minute, base if base in SYMBOLS else "_otros")
        with self.lock:
            b = self.buckets.setdefault(key, {"long_liq_usd": 0.0, "short_liq_usd": 0.0, "n": 0})
            b[f"{side}_usd"] += qty * px
            b["n"] += 1

    def drain(self, before_minute: int) -> List[Dict[str, Any]]:
        out = []
        with self.lock:
            for k in [k for k in self.buckets if k[0] < before_minute]:
                b = self.buckets.pop(k)
                d = _doc("liq_binance", f"{k[1]}_{k[0]}", {"minute": k[0], "symbol": k[1], **b,
                                                            "nota": "stream limitado a 1 liquidación/símbolo/seg: sub-reporta"})
                out.append(d)
        return out


# Binance partió las URLs de WebSocket de futuros USDⓈ-M (aviso 2026-03-06; legado apagado 2026-04-23).
# forceOrder pertenece a la categoría "market": la URL vieja /ws conecta pero NO empuja datos (causa de liq_binance=0).
LIQ_WS_URL = os.getenv("RISK_LIQ_WS_URL", "wss://fstream.binance.com/market/ws/!forceOrder@arr")
LIQ_STALE_S = float(os.getenv("RISK_LIQ_STALE_S", "900"))   # sin mensajes en 15 min -> reconectar


def liq_stream_thread(agg: LiqAggregator, stop: threading.Event, url: str = None):
    import asyncio
    import websockets
    url = url or LIQ_WS_URL

    async def run():
        n_total, last_report = 0, time.time()
        while not stop.is_set():
            try:
                # ping_interval=None: Binance envía sus propios pings y la librería responde el pong sola.
                async with websockets.connect(url, ping_interval=None, close_timeout=5) as ws:
                    log.info(f"[liq] conectado a {url}")
                    while not stop.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=LIQ_STALE_S)
                        except asyncio.TimeoutError:
                            log.warning(f"[liq] {LIQ_STALE_S:.0f}s sin mensajes; reconectando")
                            break
                        agg.add(json.loads(raw))
                        n_total += 1
                        if time.time() - last_report >= 3600:
                            log.info(f"[liq] mensajes recibidos (acumulado): {n_total}")
                            last_report = time.time()
            except Exception as e:
                log.warning(f"[liq] reconectando tras error: {e!r}")
            if not stop.is_set():
                await asyncio.sleep(5)
    asyncio.run(run())


# ----------------------------------------------------------------------------- salida
class Sink:
    def __init__(self, data_dir: str, dry_run: bool):
        self.dir = data_dir
        os.makedirs(self.dir, exist_ok=True)
        self.dry = dry_run
        self.cont = None
        self.ok = self.err = 0
        if not dry_run:
            from azure.cosmos import CosmosClient, PartitionKey
            ep = os.getenv("COSMOS_ENDPOINT", "https://TU-CUENTA.documents.azure.com:443/")
            client = CosmosClient(ep, credential=_cosmos_key())
            db = client.get_database_client("KoamDataLake")
            target_container = os.getenv("RISK_CONTAINER", "risk_derivados")
            self.cont = db.create_container_if_not_exists(
                id=target_container,
                partition_key=PartitionKey(path="/source")
            )

    def write(self, docs: List[Dict[str, Any]]):
        if not docs:
            return
        path = os.path.join(self.dir, f"risk_{datetime.now(timezone.utc):%Y-%m-%d}.jsonl")
        with open(path, "a", encoding="utf-8") as fh:
            for d in docs:
                fh.write(json.dumps(d, ensure_ascii=False) + "\n")
        if self.cont is not None:
            for d in docs:
                try:
                    self.cont.upsert_item(d)
                    self.ok += 1
                except Exception as e:
                    self.err += 1
                    log.warning(f"[cosmos] {d['source']}/{d['key']}: {str(e)[:120]}")


def _cosmos_key() -> str:
    cred = os.getenv("CREDENTIALS_DIRECTORY")
    for path in (
        ([os.path.join(cred, "cosmos_key")] if cred else [])
        + ([os.getenv("COSMOS_KEY_FILE")] if os.getenv("COSMOS_KEY_FILE") else [])
        + [".env.cosmos"]
    ):
        if path and os.path.exists(path):
            try:
                content = open(path, encoding="utf-8").read().strip()
                if "COSMOS_KEY=" in content:
                    for line in content.splitlines():
                        if line.startswith("COSMOS_KEY="):
                            return line.split("=", 1)[1].strip().strip('"\'')
                return content
            except Exception:
                pass
    k = os.getenv("COSMOS_KEY", "").strip()
    if not k:
        raise SystemExit("Falta la clave de Cosmos (credencial systemd `cosmos_key`, COSMOS_KEY_FILE o COSMOS_KEY)")
    return k


def run_cycle(due: List[str], sink: Sink, collectors=None) -> Dict[str, Any]:
    collectors = collectors or COLLECTORS
    summary = {}
    for name in due:
        try:
            docs = collectors[name]["fn"]()
            sink.write(docs)
            summary[name] = len(docs)
        except Exception as e:
            summary[name] = f"ERROR {type(e).__name__}: {str(e)[:100]}"
            log.warning(f"[{name}] {summary[name]}")
    return summary


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    dry = os.getenv("RISK_DRY_RUN", "1") == "1"
    sink = Sink(os.getenv("RISK_DATA_DIR", "./risk_data"), dry)
    log.info(f"Omni risk sensor · dry_run={dry} · símbolos={SYMBOLS} · colectores={list(COLLECTORS)}")
    if os.getenv("RISK_ONCE") == "1":
        log.info(json.dumps(run_cycle(list(COLLECTORS), sink), ensure_ascii=False))
        return
    agg, stop = None, threading.Event()
    if os.getenv("RISK_LIQ_STREAM", "1") == "1":
        agg = LiqAggregator()
        threading.Thread(target=liq_stream_thread, args=(agg, stop), daemon=True, name="liq").start()
    last = {k: 0.0 for k in COLLECTORS}
    while True:
        now = time.time()
        due = [k for k, c in COLLECTORS.items() if now - last[k] >= c["every"]]
        if due:
            s = run_cycle(due, sink)
            for k in due:
                last[k] = now
            log.info(f"ciclo {s} · cosmos ok={sink.ok} err={sink.err}")
        if agg:
            sink.write(agg.drain(int(time.time() // 60)))
        time.sleep(15)


if __name__ == "__main__":
    main()
