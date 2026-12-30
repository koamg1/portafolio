# El cerebro

[Recorrerlo en vivo](https://koam-portafolio.pages.dev/cerebro)

![Precio de Bitcoin con el estado del mercado de cada semana](../imagenes/semaforo.jpg)

| Carpeta | Contenido |
|---|---|
| `sensores` | Libro de órdenes cada segundo, derivados cada 5 minutos, noticias cada 2 minutos y fondos de liquidez cada minuto. |
| `modelos` | Descarga de la historia, el semáforo de cuatro estados y el modelo de volatilidad. |
| `modelos/AUDITORIA.md` | La revisión que descartó el predictor. |
| `datos` | El semáforo semanal de 2015 a 2026 y 262 caídas de dólares digitales. |

## Qué se midió

| Idea | Modelo | Cuenta simple | Resultado |
|---|---|---|---|
| Avisar una caída de 10% en Bitcoin (más es mejor) | 0,540 | 0,577 | Descartada |
| Calcular la volatilidad de mañana (menos es mejor) | 0,395 | 0,383 | Descartada |

El semáforo se calculó con toda la historia a la vista. Describe lo que pasó; no prueba que lo habría visto venir.

Los sensores usan fuentes públicas. Las claves se leen del entorno y no están en el código.
