"""Their diet, as they told us: asked, never assumed (2026-12-09).

`told(user)` is None until they've said something: their rules (`nutrition.diet`: the diet question, or goals.yaml),
a saved diet fact ("Vegetarian, eats eggs"), or "none" = they answered that they eat everything. A saved fact wins
over "none", so nobody with a saved diet is ever offered a dish that breaks it.

Code names a dish only from a list for that diet (config/meals.yaml). No diet told, or a diet with no list: no dish,
"A meal with about 30 g protein" (targets.fallback_meal), and the diet question is asked once (core/later.food_moment).
"""
import re

NONE = "none"                         # they eat everything (config/meals.yaml's "none" list)
WORDS = ("vegan", "vegetarian", "pescatarian")
EATS_EVERYTHING = "No food limits: they eat everything"


def told(user) -> str | None:
    from core import db, memory, users
    rules = (users.get(user.id).goals().get("nutrition") or {}).get("diet")
    if rules:
        return rules
    facts = [f["text"] for f in memory.facts(user) if f["kind"] == "diet"]
    if facts:
        named = next((w for w in WORDS for f in facts if re.search(rf"\b{w}\b", f, re.I)), None)
        return named or "; ".join(facts)
    return db.profile_answers(user.id).get("diet") or None
