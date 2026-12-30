# Auditoría C2 antes del entrenamiento del 08-oct

## Veredicto corto
**El predictor dd10 de C2 no tiene señal y no hay fuga detectable.** Con etiquetas barajadas por bloques saca AUC 0,49–0,53; con etiquetas reales, 0,54. Es lo mismo. El régimen HMM sirve como descripción, no como predictor.

## 1. N_eff (tamaño de muestra efectivo) — c9
| Objetivo | Filas | N_eff | Lectura |
|---|---|---|---|
| `y_dd10` (caída >10 % en 10 d) | 4.273 | **~549** | Las ventanas de 10 días se solapan: 8 de cada 9 filas repiten información |
| `y_rv10` (volatilidad próximos 10 d) | 4.273 | **~55** | Casi nada: 10 retornos diarios por ventana, muy autocorrelados |
Episodios de caída (rachas) por año 2019–2026: 16, 10, 24, 12, 5, 8, 9, 3. **El AUC de 2023 (0,685) sale de 5 episodios**: es ruido.

## 2. ¿Le gana a la referencia? — c7
- AUC global reproducido: **modelo 0,540 vs ingenuo (vol. 20 d) 0,577**.
- IC 95 % del modelo (block bootstrap, bloques de 20 d): **[0,469 ; 0,603]**, incluye 0,5.
- IC 95 % de (modelo − ingenuo): **[−0,125 ; +0,041]**. No hay evidencia de que gane; más bien pierde.
- **Por qué se "promovió":** `c2_nightly.py` NUNCA compara contra el ingenuo. Solo compara contra el campeón anterior con tolerancia −0,005, y si no hay campeón promueve directo. Además la tolerancia deja que el modelo empeore 0,005 cada noche sin límite. El script de entrenamiento sí pone `predictor_dd10_validado=false` y no publica la probabilidad, así que el daño fue de rótulo ("campeón"), no de señal publicada.

## 3. Fuga de datos — c9
- Rezagos correctos: TradFi `shift(1)`, FRED con rezago por publicación (CPI 45 d), embargo de 11 días entre entrenamiento y prueba. Objetivos usan t+1…t+10. ✅
- Test de etiquetas permutadas: AUC ≈ 0,5 → el pipeline no "inventa" señal. ✅
- Ninguna feature correlaciona >0,08 con el retorno de mañana. ✅
- ⚠️ **HMM no causal:** se ajusta y normaliza con TODA la muestra y etiqueta con Viterbi (usa el futuro). El último día cambió de régimen al agregar datos en 1 de 20 cortes. **El historial de regímenes (`regime_v0_historia.parquet`) no sirve para backtests.**
- ⚠️ Revisiones de datos: CPI/UNRATE de FRED son series revisadas (no la cifra del día). Menor, pero es mirar el futuro.

## 4. Cabeza de volatilidad — c5
R² negativo 8/8 años no prueba "no hay señal": el objetivo `y_rv10` (desviación de 10 retornos diarios) es ruido puro con N_eff ~55. Con eso no se puede concluir nada.

## Qué cambiar antes del 08-oct (propuesta, no ejecutado)
1. **`c2_nightly.py`:** promover solo si `modelo_gana` **y** el límite inferior del IC de (modelo − ingenuo) > 0. Sin campeón previo ≠ promover.
2. **dd10:** descartarlo por el estándar de falsación (no supera al ingenuo, etapa 2). No reentrenar el 08-oct con el mismo diseño.
3. **Volatilidad:** objetivo = RV realizada con velas de 1 h de Binance (24 retornos/día), referencia **HAR-RV**, métrica **QLIKE**, ventanas sin solapar o errores HAC. Recién ahí juzgar.
4. **HMM:** probabilidades filtradas (algoritmo forward, ventana en expansión) para cualquier uso histórico.
5. **FRED:** usar vintages (ALFRED) o sacar CPI/UNRATE.
