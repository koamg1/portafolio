"""Convierte un archivo de datos en una tienda lista para publicar.

Uso:  python generar.py ejemplo/tienda.json      ->  ejemplo/index.html

Versión básica del motor que uso en KOAM Studio. La completa suma fotos, tallas,
stock en línea, panel para el dueño y revisión automática en cinco tamaños de pantalla.
"""
import html, json, re, sys
from pathlib import Path


def revisar(t):
    """Detiene la generación si falta algo. Mejor aquí que frente al cliente."""
    fallas = [f"falta '{k}'" for k in ("nombre", "whatsapp", "colores", "productos") if not t.get(k)]
    if not re.fullmatch(r"\d{10,15}", t.get("whatsapp", "")):
        fallas.append("el WhatsApp va con código de país y solo números")
    for n, c in t.get("colores", {}).items():
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", c):
            fallas.append(f"color '{n}' mal escrito: {c}")
    vistos = set()
    for p in t.get("productos", []):
        n = p.get("nombre", "(sin nombre)")
        if n in vistos:
            fallas.append(f"producto repetido: {n}")
        vistos.add(n)
        if not isinstance(p.get("precio"), int) or p["precio"] <= 0:
            fallas.append(f"precio inválido en: {n}")
    if fallas:
        raise SystemExit("No se generó la tienda:\n- " + "\n- ".join(fallas))


def sobre(fondo):
    """Texto negro o blanco, el que más contraste con el fondo (fórmula WCAG)."""
    v = [int(fondo[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in v]
    luz = .2126 * r + .7152 * g + .0722 * b
    return "#ffffff" if 1.05 / (luz + .05) > (luz + .05) / .05 else "#111111"


def generar(t):
    c = t["colores"]
    datos = json.dumps(t["productos"], ensure_ascii=False).replace("</", "<\\/")
    plantilla = (Path(__file__).parent / "plantilla.html").read_text(encoding="utf-8")
    cambios = {"NOMBRE": html.escape(t["nombre"]), "FRASE": html.escape(t.get("frase", "")), "WHATSAPP": t["whatsapp"],
               "FONDO": c["fondo"], "TINTA": c["tinta"], "ACENTO": c["acento"], "SOBRE": sobre(c["acento"]), "PRODUCTOS": datos}
    return re.sub(r"\{\{(\w+)\}\}", lambda m: cambios[m[1]], plantilla)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    origen = Path(sys.argv[1])
    tienda = json.loads(origen.read_text(encoding="utf-8"))
    revisar(tienda)
    destino = origen.with_name("index.html")
    destino.write_text(generar(tienda), encoding="utf-8")
    print(f"Lista: {destino} ({len(tienda['productos'])} productos)")
