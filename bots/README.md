# Bots de préstamo relámpago

[Probar el simulador](https://portafolio.koamstudio.com/bots)

| Archivo | Qué hace |
|---|---|
| `stableswap_math.py` | Calcula el precio dentro de un fondo de dólares digitales (fórmula de Curve, resuelta con Newton-Raphson). |
| `anti_death_spiral.py` | Los frenos: caída muy rápida, fondo muy cargado hacia un lado o precio lejos del oficial. |
| `q_star_solver.py` | El tamaño de préstamo que deja más ganancia. |

```
pip install pytest
pytest tests
```

En vivo no ganaron dinero. El que buscaba diferencias entre dólares digitales necesitaba 0,35% y lo máximo que vio fue 0,125%, así que no operó. Eso también es que los frenos funcionan.

Este código es para estudiar. No opera ni pide claves.
