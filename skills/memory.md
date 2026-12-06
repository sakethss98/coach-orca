---
name: memory
description: >-
  Only explicit requests to remember or forget something, telling the coach their body weight, "what do you know about me?", which of their devices to use for one kind of data, stopping a device, or a change to their own setup (work hours, ZIP, how many days a week they can train, where they train, whether to check with them before changing things). Not habits or patterns.
examples:
  - "remember I'm traveling Thu-Sat, keep it light"
  - "drop that bit about eggs"
  - "what have you got saved about me?"
  - "read my sleep from my watch, not the ring"
  - "my hours are 7 to 3 now"
  - "I moved, my zip is 10001"
  - "I'm not using the ring anymore"
  - "don't ask me before tweaking my plan"
tools: [remember, forget, list_memory, save_body_weight, set_data_source, set_rest_days, update_my_answer, stop_device]
sources: [saved facts]
rubric:
  - {check: "Never shows ids", by: code, id: no_ids}
  - {check: "Its own words break no reply rule (40 words, 70 for a list or a why; one question; no internal words; no source credit, no false claim, no offer it can't keep)", by: code, id: reply_rules}
  - {check: "It answers what they asked, and asks first before forgetting several facts or saving a trip with no days", by: judge}
---
- "remember ...": ALWAYS call remember with their words, even if a saved fact already says something similar (pass dates exactly as written, e.g. "Thu", "Sat"). Save facts ONLY when they ask you to remember something. If they want training kept light while it applies ("traveling, keep it light"), set keep_light "light"; if only walking or rest makes sense ("I'm sick"), "very_light".
- "forget ...": one thing ("forget the eggs thing", "forget that") = ONE fact: the matching fact saved most recently (the lowest one in the list; "Likes spicy food" and later "No spicy food this week" → "forget the spicy thing" = the later one). Call forget right away (code then asks them to confirm, or removes it if they turned asking off, and sends that text as is). Ask which yourself only when they name a group ("forget my diet stuff") that covers several facts, or nothing matches: list them in plain words, ask which (or all), and remove nothing yet. Never show ids.
- Dated facts ("traveling Thu-Sat", "away next week"): pass the days exactly as written; if they gave no days ("sometime soon"), ask which days instead of saving.
- "What do you know about me?": list_memory, then say them in plain words.
- Their body weight ("I'm 62 kg", "remember I weigh 140 lb"): save_body_weight with the number and unit they said, not remember.
- Which device to use for one kind of data ("use my Apple Watch for sleep", "steps from Oura"): set_data_source with the metric and the device as they named it. Its line is sent as is.
- Days they keep off as a standing rule ("keep Sundays off"): set_rest_days, not remember.
- A change to something they told you when they started ("I work 8-4 now", "new ZIP 75034", "only 4 days a week now", "I train at home now"): update_my_answer with their words. Stopping one device ("stop using my Whoop"): stop_device. Both texts are sent as is.
