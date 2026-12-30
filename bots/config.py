"""Límites de seguridad del bot."""
MAX_DROP_VELOCITY_5MIN = 0.08       # frena si cae más de 8% en 5 minutos
VELOCITY_WINDOW_SECONDS = 300
BLACKLIST_DURATION_SECONDS = 300    # y no vuelve a mirar esa moneda por 5 minutos
MAX_RESERVE_ASYMMETRY_RATIO = 0.80  # frena si una moneda ocupa más de 80% del fondo
MAX_ORACLE_DIVERGENCE = 0.035       # frena si el precio se aleja 3,5% del oficial
