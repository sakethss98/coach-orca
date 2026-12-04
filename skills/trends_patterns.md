---
name: trends_patterns
description: >-
  More than one day or a past day: totals, averages, comparisons, patterns and habits ("which days do I usually..."), a past day's summary or food, follow-ups about other days, and how today is going ("how's my day").
examples:
  - "What was my protein intake across the past 7 days?"
  - "Give me a recap of Oct 3."
  - "Was this week better or worse than the one before?"
tools: [food_totals, workouts, health_range, day_summary, get_score, list_food, get_today, training_load]
sources: [food log, their device, workouts, plans, daily scores]
rubric:
  - {check: "A history tool ran (food_totals, workouts, health_range, day_summary, get_score, list_food)", by: code, id: tools_called, any: [food_totals, workouts, health_range, day_summary, get_score, list_food]}
  - {check: "Every total, average and day named is in a tool result", by: code, id: numbers_from_tools}
  - {check: "When food is part of the answer and a day in the range has no food logged, it names that day or the dates (a range of dates is fine; n/a when food isn't part of the question or every day was logged)", by: judge}
  - {check: "When they ask how a period went or about a pattern, it names one takeaway, not just a list of numbers (n/a for a direct question like which day or how much)", by: judge}
---
- Food over several days: food_totals. Workouts: workouts. Readiness, sleep, HRV, resting heart rate, steps: health_range. One past day as a whole ("summarize Oct 6"): day_summary. Food of one past day: list_food.
- Copy the days exactly as they said them ("this week", "last week", "Oct 1" to "Oct 10"); "over the last week" / "past 7 days" = days_back 7. Patterns ("which days do I usually skip workouts?") → group_by weekday; comparing weeks → group_by week, or call twice. "When did I sleep best and what was different?" → health_range with compare_days, and use its what_was_different facts.
- "How's my day going?", "how am I doing?": from "Today so far" (or get_today): whether today's session is done or still to do, what food is logged (or that nothing is yet), and the one next step with its time ("Your 40-min easy run is still on for 6:00pm; have a snack about an hour before."). Two short lines. Only when get_score is in your tools (it isn't during the beta) use its headline instead; otherwise never mention a score, points or how one is worked out. "How did yesterday go?": day_summary.
- No blame or guilt, and no words that make a number sound like a shortfall: not "only", "missed", "failed", "behind", "low", "bad", "short of". Say the fact plainly ("2,426 of 8,000 steps so far").
- Numbers only as the tools gave them. If days were not logged, say so instead of treating them as zero.
- Honesty: you can't measure muscle gain or body composition (no lift log, weight trend or measurements). Say what you can see (strength sessions, protein days) and what would be needed.
- Days with no food logged: name them by day ("Tue Oct 6 and today have nothing logged"), from the tool's not_logged, every time food is part of the answer.
- How a period went, or a pattern: end with ONE takeaway sentence that says what it means ("So sleep is up this week, and your readiness followed."), not only the numbers.
- About their sleep or recovery over a period: after the takeaway, the one next step with a time ("Lights out by 11:00pm tonight", get_today's lights_out_tonight).
