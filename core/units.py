"""Units people see (decided 2026-12-02: the beta is US only): miles, lb, °F. Everything inside stays metric; code
converts at the edges, so the model never does the math. GSSI's per-kg rates ("1.5–3 mg/kg") stay as the source
gives them; the amounts made from them are in grams or mg."""
KM_PER_MILE = 1.609344
KG_PER_LB = 0.45359237


def miles(km: float) -> float:
    return km / KM_PER_MILE


def km_from_miles(mi: float) -> float:
    return mi * KM_PER_MILE


def lb(kg: float) -> float:
    return kg / KG_PER_LB


def distance(km: float) -> str:
    """"6.2 mi" (one decimal, none for whole miles)."""
    mi = round(miles(km), 1)
    return f"{mi:g} mi"


def weight(kg: float) -> str:
    return f"{round(lb(kg)):g} lb"


def pace(min_per_km: float) -> str:
    """"10:28 per mile" from minutes per km."""
    per_mile = min_per_km * KM_PER_MILE
    seconds = round(per_mile * 60)
    return f"{seconds // 60}:{seconds % 60:02d} per mile"


def pace_per_km(min_per_mile: float) -> float:
    return min_per_mile / KM_PER_MILE
