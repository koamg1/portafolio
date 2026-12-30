#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OMNI KOOMY NEURONAL — SENSOR ASÍNCRONO DE NOTICIAS & GEOPOLÍTICA
=============================================================================
Monitorea de forma continua (cada 120s) fuentes públicas y gratuitas de noticias
de impacto macroeconómico y geopolítico:
1. Tasas de Interés y Eventos Económicos (Fed, FOMC, CPI, NFP) vía ForexFactory.
2. Geopolítica y Guerras vía Google News RSS en tiempo real.
3. Anuncios de Donald Trump, Aranceles y Política Comercial/SEC vía Google News RSS.

Procesa y cuantifica las señales con motor dual:
- Vía LLM (Google Gemini 2.0 Flash / Groq Llama 3.3 70B) a coste $0.00.
- Fallback local cuantitativo institucional (FinLex Engine) sin dependencias ni claves.

Publica el vector en Redis Local (127.0.0.1:6379) bajo 'macro:news_vector' (TTL 300s)
para que el centinela L2 (1 Hz) lo inyecte en Omni koomy Neuronal en <0.05 ms.
"""

import os
import re
import sys
import time
import json
import logging
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
except Exception:
    pass

try:
    import redis
except ImportError:
    redis = None

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s'
)
logger = logging.getLogger("OmniNewsSensor")

REDIS_HOST = os.environ.get("REDIS_HOST", "127.0.0.1")
REDIS_PORT = int(os.environ.get("REDIS_PORT", 6379))
REDIS_KEY = "macro:news_vector"
TTL_SEC = 300
POLL_INTERVAL_SEC = 120

# Claves API opcionales (Zero-Cost Free Tier)
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()


# ==============================================================================
# 1. RECOLECCIÓN DE NOTICIAS & CALENDARIO ECONÓMICO (100% GRATIS)
# ==============================================================================

def fetch_rss_headlines(query, max_items=4):
    """Obtiene titulares recientes desde Google News RSS (Costo $0, sin API Key)."""
    encoded_query = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded_query}&hl=en-US&gl=US&ceid=US:en"
    req = urllib.request.Request(
        url,
        headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
    )
    headlines = []
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            content = resp.read()
            root = ET.fromstring(content)
            for item in root.findall('.//item')[:max_items]:
                title_elem = item.find('title')
                if title_elem is not None and title_elem.text:
                    cleaned = re.sub(r'\s*-\s*[^-]+$', '', title_elem.text.strip())
                    if cleaned and cleaned not in headlines:
                        headlines.append(cleaned)
    except Exception as e:
        logger.warning(f"Aviso al obtener RSS para '{query}': {e}")
    return headlines


def fetch_economic_calendar():
    """Obtiene eventos económicos de alto impacto de la semana desde ForexFactory."""
    url = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
    req = urllib.request.Request(
        url,
        headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
    )
    high_impact_usd = []
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            for ev in data:
                if ev.get("country") == "USD" and ev.get("impact") in ["High", "Medium"]:
                    ev_date = ev.get("date", "")[:10]
                    if ev_date >= now_iso:
                        title = ev.get("title", "")
                        forecast = ev.get("forecast", "N/A")
                        actual = ev.get("actual", "Pendiente")
                        high_impact_usd.append(f"{title} (Pronóstico: {forecast}, Actual: {actual})")
    except Exception as e:
        logger.warning(f"Aviso al obtener calendario ForexFactory: {e}")
    return high_impact_usd[:3]


# ==============================================================================
# 2. MOTOR CUANTITATIVO LOCAL FINLEX (Zero-Dependencies Institutional Fallback)
# ==============================================================================

class FinLexEngine:
    """
    Analizador léxico institucional ponderado.
    Calcula de forma determinista y ultrarrápida (<1 ms) los vectores de riesgo
    geopolítico, shock monetario e impacto político/arancelario sin requerir APIs externas.
    """
    GEO_KEYWORDS = {
        "war": 0.6, "missile": 0.8, "strike": 0.7, "invasion": 0.9, "attack": 0.7,
        "military": 0.5, "conflict": 0.5, "casualty": 0.6, "escalat": 0.6, "bomb": 0.8,
        "troops": 0.5, "nuclear": 0.95, "retaliat": 0.6, "ceasefire": -0.6, "peace": -0.5
    }

    MONETARY_KEYWORDS = {
        "rate hike": 0.8, "hikes rates": 0.8, "hawkish": 0.7, "inflation surge": 0.8,
        "hot cpi": 0.75, "tightening": 0.6, "higher for longer": 0.7,
        "rate cut": -0.8, "cuts rates": -0.8, "dovish": -0.7, "cooling inflation": -0.6,
        "easing": -0.6, "liquidity injection": -0.7, "qe": -0.8
    }

    POLITICAL_KEYWORDS = {
        "tariff": 0.75, "tariffs": 0.75, "trump": 0.4, "trade war": 0.85,
        "sanction": 0.6, "sanctions": 0.6, "executive order": 0.5, "ban": 0.6,
        "sec lawsuit": 0.7, "crypto crackdown": 0.8, "regulation": 0.4, "investigation": 0.4
    }

    @classmethod
    def analyze(cls, headlines, calendar_events):
        full_text = " ".join(headlines + calendar_events).lower()
        
        geo_score = 0.0
        for kw, weight in cls.GEO_KEYWORDS.items():
            if kw in full_text:
                geo_score += weight
        geo_clamped = round(max(0.0, min(1.0, geo_score * 0.4)), 3)

        monetary_score = 0.0
        for kw, weight in cls.MONETARY_KEYWORDS.items():
            if kw in full_text:
                monetary_score += weight
        monetary_clamped = round(max(-1.0, min(1.0, monetary_score * 0.5)), 3)

        pol_score = 0.0
        for kw, weight in cls.POLITICAL_KEYWORDS.items():
            if kw in full_text:
                pol_score += weight
        pol_clamped = round(max(0.0, min(1.0, pol_score * 0.4)), 3)

        top_hl = headlines[0] if headlines else "Mercados macroeconómicos estables sin noticias de ruptura."

        return {
            "geopolitical_risk": geo_clamped,
            "monetary_shock": monetary_clamped,
            "regulatory_political_risk": pol_clamped,
            "top_headline": top_hl,
            "source": "FINLEX_LOCAL_ENGINE"
        }


# ==============================================================================
# 3. MOTOR LLM CLOUD GRATUITO (Gemini 2.0 Flash / Groq Llama 3.3 70B)
# ==============================================================================

def analyze_with_llm(headlines, calendar_events):
    """Ejecuta inferencia LLM con failover: Gemini 2.0 Flash -> Groq Llama 3.3."""
    if not GEMINI_API_KEY and not GROQ_API_KEY:
        return None

    news_digest = "\n".join(f"- {h}" for h in headlines[:8])
    calendar_digest = "\n".join(f"- {c}" for c in calendar_events[:3])
    
    prompt = (
        "Analiza los siguientes titulares mundiales y eventos económicos para trading cuantitativo de criptos y macro:\n\n"
        f"[TITULARES RECIENTES]:\n{news_digest}\n\n"
        f"[CALENDARIO ECONÓMICO USD]:\n{calendar_digest}\n\n"
        "Debes responder ESTRICTAMENTE en formato JSON plano (sin markdown, sin texto antes ni después) con este esquema exacto:\n"
        "{\n"
        '  "geopolitical_risk": float entre 0.0 (paz/calma) y 1.0 (guerra abierta/ataque militar activo),\n'
        '  "monetary_shock": float entre -1.0 (recorte agresivo de tasas/inyección de liquidez) y 1.0 (subida hawkish sorpresiva de tasas),\n'
        '  "regulatory_political_risk": float entre 0.0 (neutral) y 1.0 (anuncio arancelario severo de Trump/prohibición comercial/golpe SEC),\n'
        '  "top_headline": "el titular más influyente en menos de 15 palabras"\n'
        "}"
    )

    # 1. Intentar Gemini 2.0 Flash
    if GEMINI_API_KEY:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={GEMINI_API_KEY}"
            req_body = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.1,
                    "maxOutputTokens": 300,
                    "responseMimeType": "application/json"
                }
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(req_body).encode('utf-8'),
                headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                cand = data.get("candidates", [])
                if cand:
                    txt = cand[0]["content"]["parts"][0]["text"].strip()
                    parsed = json.loads(txt)
                    return {
                        "geopolitical_risk": round(max(0.0, min(1.0, float(parsed.get("geopolitical_risk", 0.0)))), 3),
                        "monetary_shock": round(max(-1.0, min(1.0, float(parsed.get("monetary_shock", 0.0)))), 3),
                        "regulatory_political_risk": round(max(0.0, min(1.0, float(parsed.get("regulatory_political_risk", 0.0)))), 3),
                        "top_headline": str(parsed.get("top_headline", ""))[:120],
                        "source": "LLM_GEMINI_2.0_FLASH"
                    }
        except Exception as e:
            logger.warning(f"Fallo en Gemini API: {e}. Intentando Groq failover...")

    # 2. Intentar Groq Llama 3.3 70B
    if GROQ_API_KEY:
        try:
            url = "https://api.groq.com/openai/v1/chat/completions"
            req_body = {
                "model": "llama-3.3-70b-versatile",
                "messages": [
                    {"role": "system", "content": "Eres un cuantificador macroeconómico institucional. Responde únicamente JSON válido."},
                    {"role": "user", "content": prompt}
                ],
                "temperature": 0.1,
                "max_tokens": 300,
                "response_format": {"type": "json_object"}
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(req_body).encode('utf-8'),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {GROQ_API_KEY}"
                }
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                txt = data["choices"][0]["message"]["content"].strip()
                parsed = json.loads(txt)
                return {
                    "geopolitical_risk": round(max(0.0, min(1.0, float(parsed.get("geopolitical_risk", 0.0)))), 3),
                    "monetary_shock": round(max(-1.0, min(1.0, float(parsed.get("monetary_shock", 0.0)))), 3),
                    "regulatory_political_risk": round(max(0.0, min(1.0, float(parsed.get("regulatory_political_risk", 0.0)))), 3),
                    "top_headline": str(parsed.get("top_headline", ""))[:120],
                    "source": "LLM_GROQ_LLAMA_3.3"
                }
        except Exception as e:
            logger.warning(f"Fallo en Groq API: {e}")

    return None


# ==============================================================================
# 4. CICLO PRINCIPAL DE MONITOREO & PUBLICACIÓN EN REDIS
# ==============================================================================

def execute_news_cycle():
    """Ejecuta un barrido completo de noticias, cuantificación y guardado en Redis."""
    hl_geo = fetch_rss_headlines("war OR conflict OR missiles OR military strike when:2h", max_items=3)
    hl_pol = fetch_rss_headlines("Trump tariffs OR trade war OR sanctions when:2h", max_items=3)
    hl_fed = fetch_rss_headlines("Federal Reserve interest rates OR Jerome Powell inflation when:2h", max_items=3)
    calendar = fetch_economic_calendar()

    all_headlines = hl_pol + hl_geo + hl_fed
    if not all_headlines:
        logger.info("No se detectaron titulares nuevos en la última ventana.")
        all_headlines = ["Mercados globales en rango técnico sin catalizadores geopolíticos mayores."]

    scored = analyze_with_llm(all_headlines, calendar)
    if not scored:
        scored = FinLexEngine.analyze(all_headlines, calendar)

    vector = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "geopolitical_risk": scored["geopolitical_risk"],
        "monetary_shock": scored["monetary_shock"],
        "regulatory_political_risk": scored["regulatory_political_risk"],
        "top_headline": scored["top_headline"],
        "economic_calendar_events": calendar,
        "source": scored["source"]
    }
    return vector


def main():
    logger.info("================================================================================")
    logger.info("  INICIANDO OMNI KOOMY NEURONAL — SENSOR ASÍNCRONO DE NOTICIAS & GEOPOLÍTICA")
    logger.info(f"  Redis Destino: {REDIS_HOST}:{REDIS_PORT} | Clave: {REDIS_KEY} (TTL {TTL_SEC}s)")
    logger.info(f"  Gemini API Key: {'CONFIGURADA' if GEMINI_API_KEY else 'NO DETECTADA (Usará FinLex local)'}")
    logger.info(f"  Groq API Key: {'CONFIGURADA' if GROQ_API_KEY else 'NO DETECTADA'}")
    logger.info("================================================================================")

    try:
        r = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=0, decode_responses=True)
        r.ping()
        logger.info("Conexión con Redis local establecida correctamente.")
    except Exception as e:
        logger.error(f"Error crítico conectando a Redis ({REDIS_HOST}:{REDIS_PORT}): {e}")
        sys.exit(1)

    while True:
        try:
            vec = execute_news_cycle()
            payload = json.dumps(vec)
            r.set(REDIS_KEY, payload, ex=TTL_SEC)
            
            logger.info(
                f"📰 [NOTICIAS OMNI] Fuente: {vec['source']} | "
                f"Geopolítico: {vec['geopolitical_risk']:.2f} | "
                f"Monetario: {vec['monetary_shock']:+.2f} | "
                f"Trump/Aranceles: {vec['regulatory_political_risk']:.2f} | "
                f"Titular: '{vec['top_headline'][:50]}...'"
            )
        except Exception as e:
            logger.error(f"Excepción no controlada en ciclo de noticias: {e}")

        time.sleep(POLL_INTERVAL_SEC)


if __name__ == "__main__":
    main()
