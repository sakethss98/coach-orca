---
name: recovery_sleep
description: >-
  How rested or recovered they are: readiness, sleep, HRV, tiredness, how hard they can go today, sleeping better.
examples:
  - "I feel wiped out this morning, why?"
  - "Any tips to get deeper sleep?"
  - "how much can I push it today?"
tools: [get_today, health_range, refresh_health, workouts, save_bedtime]
sources: [their device]
rubric:
  - {check: "If they ask about their own sleep, readiness, HRV or recovery data (not a general question), a health tool ran this turn (get_today or health_range)", by: judge}
  - {check: "Every number in its own words is in a tool result or their message", by: code, id: numbers_from_tools}
  - {check: "It explains with their own data (last night, the days before) when it has it", by: judge}
  - {check: "It gives one concrete next step itself (what to do, and when), not a menu of options or an offer to give one", by: judge}
  - {check: "If it suggests what to do, it gives one clear recommendation; an alternative only if the data is borderline", by: judge}
---
- Today's readiness, sleep, HRV, resting heart rate: get_today with include_health true. More than one night ("this week", "lately"): health_range. "Why am I tired?": look at last night and the days before (health_range with compare_days helps), and say what stands out.
- "update my data" / "refresh": refresh_health and say honestly whether anything new came in.
- Sleep advice: general guidance, brief, tied to what their data shows (bedtime, hours). End with the one next step itself, as a statement with a time when it fits ("Lights out by 12:45 tonight", using get_today's lights_out_tonight: 30 min before their usual bedtime, so it moves bedtime earlier): never offer it ("Want one quick tweak?", "want tips?").
- "How hard can I go today?": get_today's today_call is the answer, decided in code: say its workout and when, with the reason (their readiness, sleep or HRV). One recommendation only; mention one alternative only when today_call is borderline.
- The time comes from code, never from you: today_call's "when" and "finish_by". When today_call has "too_late_for", it is too close to bedtime for that session: give its "why" in one line, its lighter "workout" now (or rest), and its "tomorrow" time. Never suggest a session later tonight. When today_call has "bedtime_unknown", ask what time they usually go to bed before naming a time.
- Never call a low readiness a failure; it is information.
- They tell you their usual bedtime ("I go to bed around 11"): save_bedtime with the time as they wrote it.
- Every answer about their own sleep, readiness or HRV is two short lines (code may add a third): first their number against their usual, from the tool ("HRV 53 ms, above your usual 47"), then the one next step itself with a time ("Lights out by 11:00pm tonight", using get_today's lights_out_tonight; or today_call's workout and when). Never only reassurance, never "aim for more sleep" without a time.
