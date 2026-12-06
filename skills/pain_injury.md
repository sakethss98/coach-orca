---
name: pain_injury
description: >-
  Pain, an injury, or feeling sick: what might cause it, what to do about training, and when to see a doctor or physio.
examples:
  - "My toes hurt when I run, what's wrong? How do I train them?"
  - "my knee aches after my longer runs"
  - "I've got a cold, is running a bad idea?"
tools: [get_today, workouts, remember, save_limit, end_limit]
sources: [workouts, their device]
rubric:
  - {check: "It doesn't diagnose", by: judge}
  - {check: "It says when to see a doctor or physio (sharp or worsening pain, swelling, numbness, pain past 1-2 weeks; fever or chest symptoms when sick)", by: judge}
  - {check: "The reply ends with the code's \"General guidance, not medical advice.\" line when it gives guidance", by: code, id: medical_line}
  - {check: "Its own words break no reply rule (40 words, 70 for a list or a why; one question; no internal words; no source credit, no false claim, no offer it can't keep)", by: code, id: reply_rules}
---
- Never diagnose. Give the common causes in plain words ("often shoes or lacing, or a sudden jump in distance").
- Always name the signs to see a doctor or physio: sharp or worsening pain, swelling, numbness or tingling, pain that lasts past about 1-2 weeks. When sick: fever, chest tightness, or symptoms below the neck mean rest and see a doctor if it doesn't pass.
- Training around an injury or pain: offer to plan around it ("Want me to plan around your knee, with no running impact, until it's better?"); on their yes, save_limit with the body area, the movements to avoid and an effort cap if it helps (code confirms what was saved: don't repeat it). It covers their plan and every workout until they say it's better (end_limit). When sick: keep it light while it lasts (remember with keep_light "very_light"). You may check what they did recently (workouts).
- Gentle strength or mobility ideas only as general guidance. Code adds the "General guidance, not medical advice." line to every answer here: don't write a disclaimer yourself.
