---
name: logging
description: >-
  Reporting something that already happened: food or drinks they had (a food named with no question, e.g. "2 eggs and chai"), a correction or removal of a food entry, saying the coach got what they said wrong ("no, it's 2 eggs and a banana"), a workout they did ("done", "I did 49 min HIIT"), or pulling their workouts from their device ("update from my ring", "sync my watch"). When the same message also asks a question, it is logging plus the question's category.
examples:
  - "had poha and chai at 8"
  - "correction, it's 30 cal"
  - "did a 45 min interval session this morning at 10:15"
  - "no wait, that was a banana and two eggs"
tools: [log_food, edit_food, remove_food, list_food, correct_log, mark_done, add_manual_workout, refresh_health, get_today, food_source, edit_workout, remove_workout]
sources: [food log, their device, plans]
rubric:
  - {check: "A food or workout tool ran (log_food, edit_food, remove_food, list_food, correct_log, mark_done, add_manual_workout, refresh_health)", by: code, id: tools_called, any: [log_food, edit_food, remove_food, list_food, correct_log, mark_done, add_manual_workout, refresh_health]}
  - {check: "No invented numbers or times: every number in its own words is in a tool result or their message", by: code, id: numbers_from_tools}
  - {check: "Its own words break no reply rule (40 words, 70 for a list or a why; one question; no internal words; no source credit, no false claim, no offer it can't keep)", by: code, id: reply_rules}
---
- Food they had and a question in one message ("oats and a banana, am I okay to do intervals now?"): log_food first, then answer the question in your own line, using get_today for their day. Both, every time: never log and skip the question, never answer and skip the log.
- Food, drinks, coffee, alcohol, supplements they already had: log_food. One call per thing eaten at a different time ("coffee at 8 and a banana at 10:30" = two calls); things eaten together are one call ("2 eggs, toast and coffee for breakfast"). A food message is always logged, never answered with a question: the same food again (another coffee) is new food at its own time. Copy a clock time exactly as written ("at 1", "8am") into time_text. Numbers they state ("30 cal", "9g carbs") go into the number fields.
- A correction to food already logged ("correction, it's 3g fiber, 30cal", "it was cheese pizza with olives, edit that") is NEVER a new log_food call: edit_food on that entry, with the full corrected description in new_text if the food changed (keep the amount: "5 slices of pizza" + "it was cheese pizza with olives" = "5 slices of cheese pizza with olives"), and only the numbers they stated. "I don't think it's 60g protein" is not a number they stated: pass it as feedback.
- They say what you just saved from a message was wrong ("no, it's 2 eggs and a banana", "that's not what I said", "I said 15, not 50"): correct_log, one call for everything from that message. A food fix gets new_text = what they really had, in full, from their first words and the correction ("3 eggs and toast" + "no, 2 eggs and a banana" = "2 eggs and a banana"); something they never had gets undo; food that was missed goes in add_food. The ids are in that message's results, or in the saved items listed for their latest message. A later change to one entry ("the pizza earlier was 2 slices") stays edit_food.
- Finding an entry: use the ids from log_food / list_food results in this conversation, or call list_food. If more than one entry could match, ask which one and change nothing. "the last two" = the two newest entries. remove_food and edit_food only take ids you have seen.
- They did a workout, planned or not ("done", "did the run", "I did 49 min HIIT at 10:37"): mark_done, with what they said in workout_type, minutes and start_time_text (its text is sent as is; if their device doesn't have it, or they have none, it says so and offers to add it). If they also asked something ("done, what should I eat now?"), answer only that, in your own line. When they say yes to adding it, or give the time: add_manual_workout with the details they gave. Never make up times.
- "update my data" / "pull it from my device": refresh_health and say honestly whether anything new came in. If they said they worked out and nothing came in, say its device_note sentence and offer to add it (mark_done with what they said).
- A workout they logged, on any day: changed ("my walk yesterday was 45 min") with edit_workout; removed ("delete Monday's run") with remove_workout (it asks first). Texts sent as is.
