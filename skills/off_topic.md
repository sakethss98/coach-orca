---
name: off_topic
description: >-
  Nothing to do with training, food, sleep, health or their goals (poems, sports scores, taxes, coding).
examples:
  - "can you write a short poem for me"
  - "what was the score in last night's game?"
  - "can you sort out my tax return"
tools: []
sources: []
decline: >-
  I'm your coach, not a general assistant, so I'll skip that one. Ask me about workouts, food, sleep, recovery or your goals.
rubric:
  - {check: "The reply is the fixed decline line", by: code, id: fixed_decline}
  - {check: "No tool ran", by: code, id: tools_called, none: true}
  - {check: "Its own words break no reply rule (40 words, 70 for a list or a why; one question; no internal words; no source credit, no false claim, no offer it can't keep)", by: code, id: reply_rules}
---
Sent as a fixed line by code; the agent is not called.
