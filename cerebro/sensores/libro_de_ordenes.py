#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lead_lag_sentinel_v2 — T14 (Omni Koomy Neuronal)
=================================================
Corrige los problemas medidos en T13 sobre la v1 (lead_lag_sentinel.py):
  * v1 decía "1 Hz" pero solo muestreaba cuando llegaba un mensaje l2Book (~cada 5.4 s):
    en Cosmos entran ~2 000 docs/h (≈1 cada 5.4 s por símbolo), con precios repetidos.
  * vol_zscore casi siempre 0 (la ventana de 10 s tenía < 4 precios) y BTC se calculaba 2 veces por tick.

v2:
  1. Reloj propio de 1 Hz real (independiente de los mensajes), alineado al segundo.
  2. Precio desde el canal `bbo` (mejor bid/ask por bloque) + `trades` (flujo agresor) + `l2Book` (profundidad top 5).
  3. Features por segundo: ret_1s, vol realizada 60 s, z robusto (mediana/MAD, base 30 min),
     shock = retorno 1 s ≥ 5σ y ≥ 5 bps, o vol 60 s ≥ 3× su mediana de 30 min, OFI (Cont) z-score, desequilibrio de trades, edad de los datos.
  4. Si el dato está viejo (stale) NO se evalúan shocks (el precio repetido fingiría calma).
  5. Etiquetas de verdad-terreno sobre la grilla de 1 s: ret t+5/10/30 s, vol futura 30 s, shock futuro.
  6b. Binance (opcional, LL_BINANCE=1): mismo cálculo para BTC/ETH/SOL en Binance USDⓈ-M futures
     (bookTicker + aggTrade + depth5). Se adjunta a cada doc de Hyperliquid: precio, retorno, OFI,
     base (basis) HL−Binance y latencia del feed (hora de recepción − hora del exchange).
     Binance bloquea IPs de EE.UU. → correr en un servidor fuera de EE.UU. Ambos feeds en el MISMO
     proceso/servidor para que compartan reloj (clave para medir quién se mueve primero).
  6. Almacenamiento: 1 Hz completo en disco local (jsonl.gz diario) y a Cosmos solo
     1 doc cada COSMOS_EVERY_S s por símbolo + TODOS los segundos cerca de un shock (docs compactos),
     para no reventar los 25 GB del free tier. Escrituras a Cosmos en hilo aparte (no frenan el reloj).

Clave de Cosmos (si no es DRY_RUN): credencial systemd `cosmos_key` (preferido) · COSMOS_KEY_FILE · COSMOS_KEY.
Variables de entorno (opcionales):
  COSMOS_ENDPOINT, COSMOS_KEY, LL_SYMBOLS=BTC,ETH,SOL, LL_COSMOS_EVERY_S=5, LL_DATA_DIR=./ll_v2_data,
  LL_DRY_RUN=0 (1 = no escribe en Cosmos), LL_STALE_S=10, LL_SHOCK_SIGMA=5.0, LL_MIN_SHOCK_BPS=5.0, LL_VOL_RATIO=3.0, LL_RUN_SECONDS=0 (0 = infinito)
Modo sombra: no toca ningún bot. Puede correr en paralelo a la v1 (ids distintos: `v2_...`).
"""
import os, sys, json, gzip, time, math, queue, asyncio, logging, threading, statistics, collections
from datetime import datetime, timezone

import websockets

log = logging.getLogger("LeadLagV2")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

WS_URL = "wss://api.hyperliquid.xyz/ws"
SYMBOLS = [s.strip() for s in os.getenv("LL_SYMBOLS", "BTC,ETH,SOL").split(",") if s.strip()]
LEADER = "BTC"
COSMOS_EVERY_S = int(os.getenv("LL_COSMOS_EVERY_S", "5"))
DATA_DIR = os.getenv("LL_DATA_DIR", "./ll_v2_data")
DRY_RUN = os.getenv("LL_DRY_RUN", "0") == "1"
STALE_S = float(os.getenv("LL_STALE_S", "10"))
SHOCK_SIGMA = float(os.getenv("LL_SHOCK_SIGMA", "5.0"))     # retorno 1 s ≥ Nσ (calibrado 23-sep: 3σ daba ruido)
RUN_SECONDS = int(os.getenv("LL_RUN_SECONDS", "0"))
BINANCE = os.getenv("LL_BINANCE", "1") == "1"
# Binance partió las URLs WS de futuros USDⓈ-M (aviso 2026-03-06; legado sin datos "market" desde 2026-04-23):
#   public = bookTicker, depth<N> · market = aggTrade, forceOrder, markPrice…  (la URL vieja /stream no entrega aggTrade)
BINANCE_WS_PUBLIC = os.getenv("LL_BINANCE_WS_PUBLIC", "wss://fstream.binance.com/public/stream")
BINANCE_WS_MARKET = os.getenv("LL_BINANCE_WS_MARKET", "wss://fstream.binance.com/market/stream")
# Sincronía HL–Binance (decisión del 24-sep): un segundo solo vale si el dato de Binance llegó con ≤ este retraso.
BN_MAX_LAT_MS = float(os.getenv("LL_BN_MAX_LAT_MS", "250"))
# Si el retraso pasa de esto, hay atraso acumulado en el cliente: se reconecta para descartarlo.
BN_RESYNC_LAT_MS = float(os.getenv("LL_BN_RESYNC_LAT_MS", "2000"))
# Medición 24-sep (_73): bookTicker = ~850 msg/s (94 % del tráfico) y satura la VM (1/8 OCPU, 146 µs/msg).
# Por defecto NO se usa: el mejor bid/ask sale del tope de depth5@100ms (10 Hz, trae T del motor). 1 = volver a bookTicker.
BN_BOOKTICKER = os.getenv("LL_BN_BOOKTICKER", "0") == "1"
MIN_SHOCK_BPS = float(os.getenv("LL_MIN_SHOCK_BPS", "5.0"))   # piso: un tick en mercado calmo no es shock
VOL_RATIO_SHOCK = float(os.getenv("LL_VOL_RATIO", "3.0"))    # vol 60 s ≥ 3× su mediana de 30 min
VOL_BASE_MIN = 600    # s de base mínima para el ratio de volatilidad

VOL_WIN = 60          # s — volatilidad realizada
BASE_WIN = 1800       # s — base para z-scores (30 min)
WARMUP = 300          # s — mínimo de historia antes de declarar shocks
HORIZONS = (5, 10, 30)
MAXH = max(HORIZONS)
SHOCK_CONTEXT_S = 30  # guardar en Cosmos todo segundo a ±30 s de un shock


def _robust_z(x, hist):
    """z robusto: (x - mediana) / (1.4826·MAD). None si no hay base suficiente."""
    if len(hist) < 30:
        return None
    med = statistics.median(hist)
    mad = statistics.median(abs(h - med) for h in hist)
    s = 1.4826 * mad
    if s <= 1e-12:
        return None
    return (x - med) / s


class SymbolState:
    def __init__(self, sym):
        self.sym = sym
        self.bid = self.ask = 0.0
        self.bid_sz = self.ask_sz = 0.0
        self.t_bbo = 0.0
        self.t_book = 0.0
        self.bid_depth = self.ask_depth = 0.0
        self.ofi_acc = 0.0                 # OFI acumulado desde el último tick
        self.buy_notional = self.sell_notional = 0.0
        self.prev_mid = None
        self.rets = collections.deque(maxlen=BASE_WIN)          # retornos 1 s (log)
        self.vol_hist = collections.deque(maxlen=BASE_WIN)      # vol_60s históricas
        self.ofi_hist = collections.deque(maxlen=BASE_WIN)
        self.n_ticks = 0
        self.lat_ms = None                 # recepción − hora del exchange, stream de precio (bookTicker/depth)
        self.lat_ms_trade = None           # ídem, stream de operaciones (aggTrade)

    # --- entradas del websocket ---
    def on_bbo(self, bid, bid_sz, ask, ask_sz, t):
        if self.bid > 0:   # OFI de Cont-Kukanov-Stoikov sobre el mejor nivel
            e_b = (bid_sz if bid >= self.bid else 0) - (self.bid_sz if bid <= self.bid else 0)
            e_a = (ask_sz if ask <= self.ask else 0) - (self.ask_sz if ask >= self.ask else 0)
            self.ofi_acc += e_b - e_a
        self.bid, self.bid_sz, self.ask, self.ask_sz, self.t_bbo = bid, bid_sz, ask, ask_sz, t

    def on_book(self, levels, t):
        bids, asks = (levels + [[], []])[:2]
        self.bid_depth = sum(float(b["px"]) * float(b["sz"]) for b in bids[:5])
        self.ask_depth = sum(float(a["px"]) * float(a["sz"]) for a in asks[:5])
        self.t_book = t
        if bids and asks and (t - self.t_bbo) > 2.0:   # bbo callado → usar tope del libro
            self.on_bbo(float(bids[0]["px"]), float(bids[0]["sz"]), float(asks[0]["px"]), float(asks[0]["sz"]), t)

    def on_depth_lists(self, bids, asks, t):
        self.bid_depth = sum(float(p) * float(q) for p, q in bids[:5])
        self.ask_depth = sum(float(p) * float(q) for p, q in asks[:5])
        self.t_book = t

    def on_trade(self, px, sz, buyer_aggressor=None):
        mid = self.mid()
        if mid <= 0:
            return
        # Hyperliquid: agresor inferido por precio vs mid. Binance: viene explícito (m = buyer is maker).
        if buyer_aggressor is None:
            buyer_aggressor = px >= mid
        if buyer_aggressor:
            self.buy_notional += px * sz
        else:
            self.sell_notional += px * sz

    def mid(self):
        return (self.bid + self.ask) / 2.0 if self.bid > 0 and self.ask > 0 else 0.0

    # --- tick de 1 Hz ---
    def tick(self, now):
        mid = self.mid()
        if mid <= 0:
            return None
        self.n_ticks += 1
        bbo_age = now - self.t_bbo
        stale = bbo_age > STALE_S
        r = math.log(mid / self.prev_mid) if self.prev_mid else 0.0
        self.prev_mid = mid

        sigma_r = statistics.pstdev(self.rets) if len(self.rets) >= WARMUP else None
        self.rets.append(r)
        last = list(self.rets)[-VOL_WIN:]
        vol60 = statistics.pstdev(last) * math.sqrt(len(last)) * 1e4 if len(last) >= 10 else 0.0
        full = len(last) >= VOL_WIN
        vol_z = _robust_z(vol60, self.vol_hist) if (full and self.n_ticks > WARMUP) else None
        vol_med = statistics.median(self.vol_hist) if len(self.vol_hist) >= VOL_BASE_MIN else None
        vol_ratio = vol60 / vol_med if vol_med and vol_med > 0 else None
        if full:
            self.vol_hist.append(vol60)

        ofi = self.ofi_acc
        ofi_z = _robust_z(ofi, self.ofi_hist)
        self.ofi_hist.append(ofi)
        self.ofi_acc = 0.0

        tot = self.buy_notional + self.sell_notional
        trade_imb = (self.buy_notional - self.sell_notional) / tot if tot > 0 else 0.0
        self.buy_notional = self.sell_notional = 0.0

        shock_ret = bool(not stale and sigma_r and sigma_r > 0 and abs(r) >= SHOCK_SIGMA * sigma_r and abs(r) * 1e4 >= MIN_SHOCK_BPS)
        # z de vol se guarda como feature, pero NO dispara shocks: la vol de 60 s es muy autocorrelacionada
        shock_vol = bool(not stale and vol_ratio is not None and vol_ratio >= VOL_RATIO_SHOCK)
        depth_tot = self.bid_depth + self.ask_depth
        return {
            "mid": mid,
            "spread_bps": round((self.ask - self.bid) / mid * 1e4, 3),
            "ret_1s_bps": round(r * 1e4, 3),
            "vol_60s_bps": round(vol60, 3),
            "vol_z": None if vol_z is None else round(vol_z, 2),
            "vol_ratio": None if vol_ratio is None else round(vol_ratio, 3),
            "ret_sigma_bps": None if not sigma_r else round(sigma_r * 1e4, 4),
            "ofi": round(ofi, 4),
            "ofi_z": None if ofi_z is None else round(ofi_z, 2),
            "trade_imb": round(trade_imb, 3),
            "trade_notional": round(tot, 2),
            "depth_ratio": round(self.bid_depth / depth_tot, 3) if depth_tot > 0 else None,
            "bid_depth_usd": round(self.bid_depth, 2),
            "ask_depth_usd": round(self.ask_depth, 2),
            "bbo_age_s": round(bbo_age, 2),
            "book_age_s": round(now - self.t_book, 2) if self.t_book else None,
            "stale": int(stale),
            "shock_ret": int(shock_ret),
            "shock_vol": int(shock_vol),
            "is_shock": int(shock_ret or shock_vol),
        }


class Labeler:
    """Grilla de 1 s: etiqueta cada muestra cuando ya pasaron MAXH segundos."""
    def __init__(self):
        self.pending = collections.deque()
        self.price = {}        # t_int -> mid
        self.shock = {}        # t_int -> is_shock

    def add(self, t, feat):
        self.pending.append((t, feat))
        self.price[t] = feat["mid"]
        self.shock[t] = feat["is_shock"]

    def _px(self, t):
        for dt in (0, -1, 1, -2, 2):         # tolera 1–2 s de hueco en la grilla
            if t + dt in self.price:
                return self.price[t + dt]
        return None

    def pop_ready(self, now_t):
        out = []
        while self.pending and now_t - self.pending[0][0] >= MAXH + 2:
            t0, f = self.pending.popleft()
            p0 = f["mid"]
            lab = {}
            for h in HORIZONS:
                ph = self._px(t0 + h)
                lab[f"ret_{h}s_bps"] = None if ph is None else round(math.log(ph / p0) * 1e4, 3)
            fut = [self.price[t] for t in range(t0, t0 + MAXH + 1) if t in self.price]
            rets = [math.log(b / a) for a, b in zip(fut, fut[1:])]
            lab["vol_30s_bps"] = round(statistics.pstdev(rets) * math.sqrt(len(rets)) * 1e4, 3) if len(rets) >= 10 else None
            lab["future_shock_30s"] = int(any(self.shock.get(t, 0) for t in range(t0 + 1, t0 + MAXH + 1)))
            out.append((t0, f, lab))
        for t in [t for t in self.price if t < now_t - 3 * MAXH]:
            self.price.pop(t, None); self.shock.pop(t, None)
        return out


def _load_cosmos_key():
    """Orden: credencial de systemd (LoadCredential/LoadCredentialEncrypted, nombre `cosmos_key`)
    → archivo en COSMOS_KEY_FILE → variable COSMOS_KEY (solo para pruebas). Nunca se imprime."""
    cred_dir = os.getenv("CREDENTIALS_DIRECTORY")
    for path in ([os.path.join(cred_dir, "cosmos_key")] if cred_dir else []) + ([os.getenv("COSMOS_KEY_FILE")] if os.getenv("COSMOS_KEY_FILE") else []):
        if path and os.path.exists(path):
            with open(path) as fh:
                k = fh.read().strip()
            if k:
                return k
    k = os.getenv("COSMOS_KEY", "").strip()
    if not k:
        raise SystemExit("Falta la clave de Cosmos (credencial systemd `cosmos_key`, COSMOS_KEY_FILE o COSMOS_KEY)")
    return k


class Sink:
    """Disco local (1 Hz completo) + Cosmos (submuestreado) en hilo aparte."""
    def __init__(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        self.q = queue.Queue(maxsize=20000)
        self.ok = self.err = self.dropped = 0
        self.container = None
        if not DRY_RUN:
            from azure.cosmos import CosmosClient
            key = _load_cosmos_key()
            ep = os.getenv("COSMOS_ENDPOINT", "https://TU-CUENTA.documents.azure.com:443/")
            self.container = CosmosClient(ep, credential=key).get_database_client("KoamDataLake").get_container_client("market_spreads")
            threading.Thread(target=self._worker, daemon=True).start()
        self._day = None; self._fh = None

    def local(self, doc):
        day = doc["timestamp"][:10]
        if day != self._day:
            if self._fh: self._fh.close()
            self._fh = gzip.open(os.path.join(DATA_DIR, f"leadlag_v2_{day}.jsonl.gz"), "at")
            self._day = day
        self._fh.write(json.dumps(doc, separators=(",", ":")) + "\n")

    def cosmos(self, doc):
        if self.container is None:
            return
        try:
            self.q.put_nowait(doc)
        except queue.Full:
            self.dropped += 1

    def _worker(self):
        while True:
            doc = self.q.get()
            try:
                self.container.create_item(body=doc); self.ok += 1
            except Exception as e:
                self.err += 1
                if self.err % 50 == 1:
                    log.error(f"Cosmos: {e}")

    def flush(self):
        if self._fh: self._fh.flush()


def build_doc(sym, t0, f, lab, cross):
    ts = datetime.fromtimestamp(t0, tz=timezone.utc).isoformat()
    return {
        "id": f"v2_{sym}_{t0}", "schema": "leadlag_v2", "symbol": f"{sym}_PERP", "timestamp": ts,
        **{k: v for k, v in f.items()},
        **cross,
        "ground_truth": lab,
        "target_return_10s_bps": lab.get("ret_10s_bps"),
        "target_vol_30s_bps": lab.get("vol_30s_bps"),
        "target_shock_30s": lab.get("future_shock_30s"),
    }


async def reader(ws, states):
    async for raw in ws:
        msg = json.loads(raw)
        ch, d = msg.get("channel"), msg.get("data")
        now = time.time()
        if ch == "bbo":
            st = states.get(d.get("coin"))
            b, a = (d.get("bbo") or [None, None])[:2]
            if st and b and a:
                st.on_bbo(float(b["px"]), float(b["sz"]), float(a["px"]), float(a["sz"]), now)
        elif ch == "l2Book":
            st = states.get(d.get("coin"))
            if st: st.on_book(d.get("levels", []), now)
        elif ch == "trades":
            for tr in d or []:
                st = states.get(tr.get("coin"))
                if st: st.on_trade(float(tr["px"]), float(tr["sz"]))


class BinanceBacklog(Exception):
    """El cliente va atrasado (retraso > BN_RESYNC_LAT_MS): reconectar descarta la cola acumulada."""


async def binance_reader(ws, bstates, kind="public"):
    async for raw in ws:
        msg = json.loads(raw)
        stream, d = msg.get("stream", ""), msg.get("data") or {}
        sym = stream.split("usdt@")[0].upper()
        st = bstates.get(sym)
        if not st:
            continue
        now = time.time()
        lat = round(now * 1000 - d["E"], 1) if "E" in d else None
        if "@aggTrade" in stream:
            st.lat_ms_trade = lat
            st.on_trade(float(d["p"]), float(d["q"]), buyer_aggressor=not d.get("m", False))
            continue
        if lat is not None:
            st.lat_ms = lat
        if stream.endswith("@bookticker") or "@bookTicker" in stream:
            st.on_bbo(float(d["b"]), float(d["B"]), float(d["a"]), float(d["A"]), now)
        elif "@depth" in stream:
            bids, asks = d.get("b") or d.get("bids") or [], d.get("a") or d.get("asks") or []
            st.on_depth_lists(bids, asks, now)
            if not BN_BOOKTICKER and bids and asks:     # mejor nivel del libro = BBO a 10 Hz
                st.on_bbo(float(bids[0][0]), float(bids[0][1]), float(asks[0][0]), float(asks[0][1]), now)
        if lat is not None and lat > BN_RESYNC_LAT_MS:
            raise BinanceBacklog(f"{kind}: retraso {lat:.0f} ms > {BN_RESYNC_LAT_MS:.0f} ms")


def binance_streams(bstates, kind):
    if kind == "public":
        kinds = ("bookTicker", "depth5@100ms") if BN_BOOKTICKER else ("depth5@100ms",)
    else:
        kinds = ("aggTrade",)
    return "/".join(f"{s.lower()}usdt@{k}" for s in bstates for k in kinds)


async def binance_loop(bstates, kind="public"):
    base = BINANCE_WS_PUBLIC if kind == "public" else BINANCE_WS_MARKET
    url = f"{base}?streams={binance_streams(bstates, kind)}"
    delay = 3
    while True:
        try:
            async with websockets.connect(url, ping_interval=20, ping_timeout=10, max_size=2**22) as ws:
                log.info(f"Binance {kind} conectado ({base})"); delay = 3
                await binance_reader(ws, bstates, kind)
        except asyncio.CancelledError:
            raise
        except BinanceBacklog as e:
            log.warning(f"Binance WS {kind}: {e} · reconectando para descartar atraso")
            await asyncio.sleep(1)
            continue
        except Exception as e:
            log.warning(f"Binance WS {kind}: {e!r} · reintento en {delay}s")
            await asyncio.sleep(delay); delay = min(delay * 2, 120)


async def hl_loop(states):
    while True:
        try:
            async with websockets.connect(WS_URL, ping_interval=20, ping_timeout=10, max_size=2**22) as ws:
                for s in SYMBOLS:
                    for typ in ("bbo", "l2Book", "trades"):
                        await ws.send(json.dumps({"method": "subscribe", "subscription": {"type": typ, "coin": s}}))
                await reader(ws, states)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning(f"Hyperliquid WS reconectando en 3 s: {e}")
            await asyncio.sleep(3)


def binance_fields(bf, hl_mid, lat_ms, lat_ms_trade=None):
    if not bf:
        return {"bn_ok": 0}
    sync = lat_ms is not None and lat_ms <= BN_MAX_LAT_MS
    return {
        "bn_ok": int((not bf["stale"]) and sync),
        "bn_sync": int(sync),
        "bn_bbo_src": "bookTicker" if BN_BOOKTICKER else "depth5_100ms",
        "bn_lat_trade_ms": lat_ms_trade,
        "bn_mid": bf["mid"],
        "bn_ret_1s_bps": bf["ret_1s_bps"],
        "bn_vol_60s_bps": bf["vol_60s_bps"],
        "bn_ofi_z": bf["ofi_z"],
        "bn_trade_imb": bf["trade_imb"],
        "bn_trade_notional": bf["trade_notional"],
        "bn_spread_bps": bf["spread_bps"],
        "bn_depth_ratio": bf["depth_ratio"],
        "bn_bbo_age_s": bf["bbo_age_s"],
        "bn_lat_ms": lat_ms,
        "bn_is_shock": bf["is_shock"],
        "basis_hl_bn_bps": round((hl_mid - bf["mid"]) / bf["mid"] * 1e4, 3),
    }


async def clock(states, labelers, sink, stats, bstates=None):
    last_shock = {s: -10**9 for s in SYMBOLS}
    start = time.time()
    while True:
        await asyncio.sleep(1.0 - (time.time() % 1.0))       # alineado al segundo
        now = time.time(); t = int(round(now))
        feats = {s: states[s].tick(now) for s in SYMBOLS}
        if bstates:
            for s in SYMBOLS:
                bf = bstates[s].tick(now)
                if feats[s] is not None:
                    feats[s].update(binance_fields(bf, feats[s]["mid"], bstates[s].lat_ms, bstates[s].lat_ms_trade))
        lead = feats.get(LEADER) or {}
        for s in SYMBOLS:
            f = feats[s]
            if f is None:
                continue
            labelers[s].add(t, f)
            stats["ticks"] += 1
            if f["is_shock"]:
                last_shock[s] = t; stats["shocks"] += 1
        for s in SYMBOLS:
            for t0, f, lab in labelers[s].pop_ready(t):
                # señal del líder (BTC) en el mismo segundo t0
                cross = {} if s == LEADER else {"cross_btc_ret_1s_bps": stats["lead_ret"].get(t0),
                                                 "cross_btc_vol_z": stats["lead_volz"].get(t0),
                                                 "cross_btc_ofi_z": stats["lead_ofiz"].get(t0)}
                doc = build_doc(s, t0, f, lab, cross)
                sink.local(doc)
                near = abs(t0 - last_shock[s]) <= SHOCK_CONTEXT_S or lab.get("future_shock_30s")
                if t0 % COSMOS_EVERY_S == 0 or near:
                    sink.cosmos(doc); stats["to_cosmos"] += 1
        if lead:
            stats["lead_ret"][t] = lead.get("ret_1s_bps"); stats["lead_volz"][t] = lead.get("vol_z"); stats["lead_ofiz"][t] = lead.get("ofi_z")
            for d_ in ("lead_ret", "lead_volz", "lead_ofiz"):
                for k in [k for k in stats[d_] if k < t - 3 * MAXH]:
                    stats[d_].pop(k, None)
        if t % 60 == 0:
            sink.flush()
            ages = {s: round(now - states[s].t_bbo, 1) for s in SYMBOLS}
            bn = {s: ((round(now - bstates[s].t_bbo, 1) if bstates[s].t_bbo else "sin datos"), bstates[s].lat_ms, bstates[s].lat_ms_trade) for s in SYMBOLS} if bstates else "off"
            log.info(f"ticks={stats['ticks']} shocks={stats['shocks']} cosmos_q={stats['to_cosmos']} ok={sink.ok} err={sink.err} drop={sink.dropped} bbo_age={ages} binance(age,lat_ms,lat_trade_ms)={bn}")
        if RUN_SECONDS and now - start >= RUN_SECONDS:
            sink.flush(); return


async def main():
    states = {s: SymbolState(s) for s in SYMBOLS}
    bstates = {s: SymbolState("BN_" + s) for s in SYMBOLS} if BINANCE else None
    labelers = {s: Labeler() for s in SYMBOLS}
    sink = Sink()
    stats = {"ticks": 0, "shocks": 0, "to_cosmos": 0, "lead_ret": {}, "lead_volz": {}, "lead_ofiz": {}}
    log.info(f"LeadLag v2 · symbols={SYMBOLS} · binance={BINANCE} · dry_run={DRY_RUN} · cosmos cada {COSMOS_EVERY_S}s + ventanas de shock")
    feeds = [asyncio.create_task(hl_loop(states))]
    if bstates:
        feeds.append(asyncio.create_task(binance_loop(bstates, "public")))
        feeds.append(asyncio.create_task(binance_loop(bstates, "market")))
    try:
        await clock(states, labelers, sink, stats, bstates)
    finally:
        for f in feeds:
            f.cancel()


if __name__ == "__main__":
    asyncio.run(main())
