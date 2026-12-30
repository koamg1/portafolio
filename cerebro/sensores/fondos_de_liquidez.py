"""
lp_pool_tap.py — Sensor de pools para el laboratorio de liquidez (LP).

Cada 60 s lee de cada pool Uniswap V3: slot0 (precio, tick), liquidity, feeGrowthGlobal0/1X128 y el bloque.
Con dos lecturas se calcula cuánta comisión cobró por unidad de liquidez cualquier rango → backtest de LP sin capital.
Solo lecturas (eth_call). Salida: JSONL + Cosmos `KoamDataLake/lp_pool_state` (partition key /pool) si no es DRY_RUN.
Desplegar donde haya RPC de Arbitrum y Base (por defecto, un proxy local).
Variables: LP_DRY_RUN=1 · LP_DATA_DIR=./lp_data · LP_EVERY_S=60 · ARBITRUM_RPC · BASE_RPC · LP_ONCE=1
"""
import json
import logging
import os
import time
from datetime import datetime, timezone

log = logging.getLogger("lp_pool_tap")
POOLS = [
    # (red, nombre, dirección) — direcciones tomadas de configs ya verificadas de DepegHunter / HyperArb
    ("ARBITRUM", "USDC/USDT 0.01%", "0xbE3aD6a5669Dc0B8b12FeBC03608860C31E2eef6"),
    ("ARBITRUM", "WETH/USDC 0.05%", "0xC6962004f452bE9203591991D15f6b388e09E8D0"),
    ("BASE", "USDC/USDT 0.01%", "0xD56da2B74bA826f19015E6B7Dd9Dae1903E85DA1"),
    ("BASE", "WETH/USDC 0.05%", "0xd0b53D9277642d899DF5C87A3966A349A798F224"),
]
POOL_ABI = [
    {"inputs": [], "name": "slot0", "outputs": [
        {"name": "sqrtPriceX96", "type": "uint160"}, {"name": "tick", "type": "int24"},
        {"name": "observationIndex", "type": "uint16"}, {"name": "observationCardinality", "type": "uint16"},
        {"name": "observationCardinalityNext", "type": "uint16"}, {"name": "feeProtocol", "type": "uint8"},
        {"name": "unlocked", "type": "bool"}], "stateMutability": "view", "type": "function"},
    *[{"inputs": [], "name": n, "outputs": [{"name": "", "type": t}], "stateMutability": "view", "type": "function"}
      for n, t in (("liquidity", "uint128"), ("feeGrowthGlobal0X128", "uint256"), ("feeGrowthGlobal1X128", "uint256"),
                   ("token0", "address"), ("token1", "address"), ("fee", "uint24"), ("tickSpacing", "int24"))],
]
ERC20_ABI = [{"inputs": [], "name": n, "outputs": [{"name": "", "type": t}], "stateMutability": "view", "type": "function"}
             for n, t in (("decimals", "uint8"), ("symbol", "string"))]


def price_from_sqrt(sqrt_x96: int, dec0: int, dec1: int) -> float:
    """Precio de token0 expresado en token1 (unidades humanas)."""
    return (sqrt_x96 / 2 ** 96) ** 2 * 10 ** (dec0 - dec1)


class PoolReader:
    def __init__(self, w3, chain, name, address):
        from web3 import Web3
        self.chain, self.name = chain, name
        self.address = Web3.to_checksum_address(address)
        self.c = w3.eth.contract(address=self.address, abi=POOL_ABI)
        self.w3 = w3
        t0, t1 = self.c.functions.token0().call(), self.c.functions.token1().call()
        e0, e1 = (w3.eth.contract(address=t, abi=ERC20_ABI) for t in (t0, t1))
        self.meta = {"token0": t0, "token1": t1, "sym0": e0.functions.symbol().call(), "sym1": e1.functions.symbol().call(),
                     "dec0": e0.functions.decimals().call(), "dec1": e1.functions.decimals().call(),
                     "fee": self.c.functions.fee().call(), "tick_spacing": self.c.functions.tickSpacing().call()}
        log.info(f"[{chain}] {name} {self.address}: {self.meta['sym0']}/{self.meta['sym1']} fee={self.meta['fee']}")

    def read(self) -> dict:
        s0 = self.c.functions.slot0().call()
        unix = int(time.time())
        return {"id": f"{self.chain.lower()}_{self.address.lower()}_{unix}", "pool": self.address.lower(),
                "chain": self.chain, "name": self.name, "unix": unix, "t": datetime.fromtimestamp(unix, timezone.utc).isoformat(),
                "block": self.w3.eth.block_number, "tick": s0[1], "sqrtPriceX96": str(s0[0]),
                "price_0_in_1": price_from_sqrt(s0[0], self.meta["dec0"], self.meta["dec1"]),
                "liquidity": str(self.c.functions.liquidity().call()),
                "feeGrowthGlobal0X128": str(self.c.functions.feeGrowthGlobal0X128().call()),
                "feeGrowthGlobal1X128": str(self.c.functions.feeGrowthGlobal1X128().call()), **self.meta}


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    from web3 import Web3
    dry = os.getenv("LP_DRY_RUN", "1") == "1"
    rpcs = {"ARBITRUM": os.getenv("ARBITRUM_RPC", "http://127.0.0.1:8545/arbitrum"),
            "BASE": os.getenv("BASE_RPC", "http://127.0.0.1:8545/base")}
    w3s = {k: Web3(Web3.HTTPProvider(v, request_kwargs={"timeout": 10})) for k, v in rpcs.items()}
    readers = []
    for chain, name, addr in POOLS:
        try:
            readers.append(PoolReader(w3s[chain], chain, name, addr))
        except Exception as e:
            log.error(f"[{chain}] {name} {addr}: no se pudo inicializar ({e}) — se omite")
    cont = None
    if not dry:
        import sys
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from omni_risk_sensor import _cosmos_key
        from azure.cosmos import CosmosClient
        cont = CosmosClient(os.getenv("COSMOS_ENDPOINT", "https://TU-CUENTA.documents.azure.com:443/"),
                            credential=_cosmos_key()).get_database_client("KoamDataLake").get_container_client("lp_pool_state")
    out_dir = os.getenv("LP_DATA_DIR", "./lp_data")
    os.makedirs(out_dir, exist_ok=True)
    every = int(os.getenv("LP_EVERY_S", "60"))
    ok = err = 0
    while True:
        docs = []
        for r in readers:
            try:
                docs.append(r.read())
            except Exception as e:
                err += 1
                log.warning(f"[{r.chain}] {r.name}: {str(e)[:120]}")
        with open(os.path.join(out_dir, f"lp_{datetime.now(timezone.utc):%Y-%m-%d}.jsonl"), "a", encoding="utf-8") as fh:
            for d in docs:
                fh.write(json.dumps(d) + "\n")
        if cont is not None:
            for d in docs:
                try:
                    cont.upsert_item(d)
                    ok += 1
                except Exception as e:
                    err += 1
                    log.warning(f"[cosmos] {d['name']}: {str(e)[:120]}")
        log.info(f"{len(docs)} pools leídos · cosmos ok={ok} err={err}")
        if os.getenv("LP_ONCE") == "1":
            for d in docs:
                log.info(f"  {d['chain']} {d['name']}: precio {d['price_0_in_1']:.6f} tick {d['tick']} liq {d['liquidity']}")
            return
        time.sleep(every)


if __name__ == "__main__":
    main()
