# Crea tu video

[Probarlo en vivo](https://koam-portafolio.pages.dev/crea-tu-video)

| Archivo | Qué hace |
|---|---|
| `functions/api/video.js` | Pide el guion a la IA, puntúa los tres ganchos, y genera dos fotos y cinco voces. Corre en Cloudflare. |
| `public/crea.js` | Arma el video en el navegador: color, tempo, subtítulos, música y descarga. |

## Lo que decide un cálculo y no la IA

- **El gancho.** Cinco notas: largo, segundos que toma decirlo, si nombra un lugar u hora, si le habla a la persona y si guarda la intriga.
- **El color.** Agrupa los píxeles de la foto en cinco colores y elige el más vivo de los que ocupan espacio.
- **El ritmo.** Prueba 41 tempos y se queda con el que hace caer los cinco cortes en un golpe de la música con menos espera.

Tiene un tope diario por visitante y otro total, para que nadie gaste el presupuesto. Si el contador falla, no genera nada.

Para usarlo en Cloudflare Pages hace falta conectar Workers AI (`AI`) y un espacio KV (`CUPO`).
