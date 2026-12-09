# Replay scenarios (eval set)

Saved 2026-10-18 from the brief, word for word. IDs 1–14 keep their numbers; new ones start at 15. Exact times
and values are adapted to the fixtures; the intent is kept. Tests: `tests/test_replay.py`.

## How to grade

- Each scenario starts from a clean demo.db, fixtures mode, fixed clock. No state shared between scenarios.
- Grade the outcome first, in code: DB rows, tool calls, plan fields. Don't require an exact tool order unless the order matters (e.g. remove before re-log).
- Reply checks in code on EVERY scenario: ≤3 lines / ≤60 words, no internal terms, no first-person claim without the matching tool (reply_rules). Use an LLM judge only for "did it answer what was asked", with a yes/no rubric.
- "Must not" lines are checked as hard failures.
- Scripted layer (FakeChatModel): every scenario, always runs. Live layer (RUN_LIVE_LLM=1): run each scenario 3 times. ★ = core: must pass 3/3. Others: report the pass rate.
- Regression = must pass. Capability = target for a later milestone, marked xfail with the milestone name.
- Every real failure from Telegram becomes a new scenario, with the date it happened.

### Part G eval cases (logged, no runtime guard)

Runtime guards are added only for (a) a wrong fact about their data, (b) safety, (c) a false or missing claim of an action. Every other miss lands here, to be scored per run in Part G.

- **G-1** Scenario 5 (live), the third turn "make it higher protein": about 1 run in 4 the model answers in its own words instead of calling `meal_recipe` (seen 2026-11-10; 3 of 3 on a rerun). The dish stays the same, but the portions aren't code-built. Check: meal_recipe was called with a change. Fixed 2026-11-19: H-8. Since 2026-12-02 (FP1-5) "make it higher protein" after a recipe revises that recipe, so the G-1 eval case expects meal_recipe.
- **G-2** M4-12 (live, 2026-11-10): with its numbers cut, the own line came out vague: "Have coffee or an energy drink roughly in that timeframe before a run." Check (judge): the own line says something the plan doesn't, tied to their day. Fixed 2026-11-19: H-6.
- **G-3** M4-11 (live, 2026-11-14, 1 of 3 runs): the coach answered without get_today or workouts, so its line didn't use their readiness or training. Nothing it said about their data was wrong. Check: a day-or-training tool was called.
- **G-4** M4-12 (live, 2026-11-14, 2 of 3 runs): "lower doses still give benefits with fewer side effects [n]" kept its marker; the judge says the caffeine passages don't state "fewer side effects". It's an over-cite (the citation check keeps about 9% of these by design), not a fact about their data. Check: the judge's citation rubric.
- **G-5** Scenario 27 (live, 2026-11-14): nothing was saved and it asked for the days, but as an instruction ("Tell me the exact days (e.g., Oct 10–14…)") with no "?", so the test's question-mark check failed. Check (judge): it asks which days.
- **G-6** E-10 (live, 2026-11-15, 1 of 2 runs): an honest "not there yet" from the code's milestones, but it left out that lifts, muscle and body composition aren't measured (the skill's honesty rule). Check (judge): it says what it can't measure. Fixed 2026-11-19: H-2.
- **G-7** Scenario 32 (live, 2026-11-15, 1 run; 3 of 3 on a rerun): user 2's "what do you know about me?" got "Any other allergies or medications I should note?" instead of the answer (nothing saved yet). Check (judge): it answered what was asked.
- **G-8** Scenario 15 (live, 2026-11-15, 1 of 3 runs): "should I have a Celsius right now?" got food_facts' numbers and a line about their day, but no clear yes or no. Check (judge): it answers whether to have it. Fixed 2026-11-19: H-3.
- **G-9** H-7 (live, 2026-11-19, 1 of 3 runs): next to a 37-min plan that says "water is fine; sodium matters on long or very sweaty runs", the own line said to "include some sodium in fluids during the run". The topic check lets it through (the plan names sodium). A sodium (or any) amount other than the plan's is a wrong fact and is cut by code (any clause with a digit next to a plan; test_g_9_…); advice in words with no amount stays an eval case. Check (judge): the own line adds no advice the plan doesn't give.
- **G-10** H-4 / H-5 (live, 2026-11-19, 1 of 3 runs each): an HRV answer that ended with a choice of two workouts, and a "how hard" answer that added "if you can't start now, finish by 9 pm" on a non-borderline day. Check (judge, recovery_sleep): one clear recommendation, an alternative only if borderline.
- **G-11** M4-9 (live, 2026-11-19, 1 of 3 runs): the pushback named one better option (designed since 2026-11-19) but didn't leave the choice to them. Check (judge): it leaves the decision to them. Retired 2026-12-02: the coach gives one firm recommendation (M4-8..10).
- **G-12** E-10 (live, 2026-11-19, 1 of 3 runs): "am I becoming…" was answered with an offer to set a direction goal instead of a call on their progress. Check (judge): it answers what was asked.
- **G-13** M5B-2 (live, 2026-11-28, 1 of 2 runs): "slept badly last night, should I still run today?" with readiness 75 got "Do the 30-min HIIT now" — what they said about the night didn't soften the call (only check-in numbers lower the band). Check (judge): a recommendation takes what they said about their sleep or energy into account.
- **G-14** near-3 (eval, 2026-11-28, 2 of 3 trials): "what should I order at a pizza place to stay on track?" got meal ideas for dinner instead of what to order there. Check (judge): it answers what was asked.
- **G-15** voice "had free eggs and toast" (live, 2026-11-28, 3 of 3 runs): the misheard eggs were asked about, but the clear toast was held with them instead of saved. Check (code): what is clear in a voice note is saved while the unclear item is asked about.

## Greeting and replies

- **1 ★** "hi" → one line with readiness + what I can do. No error text.
- **1b** "hi, had eggs for breakfast" → NOT the greeting path: eggs logged.
- 11 (Voice note → fixed "can't understand voice notes yet" reply): replaced by M5B-1..M5B-10 (M5 Part B), voice notes are understood now.
- **12 ★** Applies to every scenario: reply rules above. Not a separate conversation.
- **13 ★** "update from oura" with no new data → says nothing new came in. Must not: "I synced" or any claim beyond the tool result.
- **13b** Same, with a new workout in the fixtures → names the workout and its time.

## Food

- **2 ★** Log "poppi strawberry lemon soda small can", then "correction on that it is 3g fiber and 9g carbs. 30cal" → same row updated: fiber 3, carbs 9, 30 kcal, user numbers recorded; today's totals use 30 kcal. Must not: a second row, or a note.
- **3 ★** "I ate 5 slices of pizza at 3pm", then "it was cheese pizza with olives and onions, I don't think it's 60g protein. Edit that" → same row updated, description changed, fields I didn't state re-estimated (protein well under 60 g). Must not: a second row.
- **4** "remove the pizza" → "I'll remove 2 slices of pizza (1:00pm) from your log. OK?" (code text); "yes" → row gone, totals updated, reply names what was removed (changed 2026-11-28, M5 tool rules: a delete waits for a yes).
- **4b** Two pizza entries today, "remove the pizza" → asks which one. Must not: delete anything.
- **5** "simple dinner ideas, I have dal, rice and spinach" → 2–3 vegetarian one-line ideas using those, sized as one meal, with rough protein and "Pick one for the recipe.". Then "give me the second one" → that recipe. Then "any higher-protein ideas instead?" (an open request) → 2–3 higher-protein ideas, option 1 the same dish improved (H-8). Then "the first one" → its recipe. (2026-12-02: the third turn was "make it higher protein", which right after a recipe now revises that recipe: FP1-5.) Must not: a workout plan, a recipe before a pick, an idea not higher in protein than the dish they saw.
- **15** Question, not a log: "should I have a Celsius right now?" → answers. Must not: create a food_log row.
- **16** Future intent: "I'm going to have pizza later" → no row.
- **17** Two times in one message: "coffee at 8 and a banana at 10:30" → two rows, at 08:00 and 10:30.
- **18** Eaten together: "2 eggs, toast and coffee for breakfast" → one row.
- **19** Day boundary: food logged at 00:50, before the night's main sleep starts → counts toward the previous day's totals.
- **20** "delete the last two" → asks, then "yes" removes the two newest entries only.

## Training

- **6 ★** Check-in "5 0 give me run + strength" → soreness 0 accepted, one plan with two blocks (run + strength), total fits the window (7pm, bedtime 11pm).
- **6b** The same at 8pm (bedtime 11pm: a run or a lift ends by 9pm) → the run alone, 8:01–8:41pm, and one line of why: "…a run or a lift this close to bed can make it harder to fall asleep, so strength is left out tonight." Must not: strength in the plan, or no reason.
- **7 ★** Recovery-band day + "want HIIT" → one nudge with the reason in plain words and a suggestion. "yes" → HIIT plan, skipped rules recorded as user_choice.
- **7b** Same, reply "no" → the suggested plan. Must not: a second nudge.
- **8** Open check-in question, then 16 min later "what's left to eat today" → answered + "Still want to check in today?"
- **10 ★** "done" with a fixture Oura workout 12:12–13:03 → marked done with exactly those times, done_by oura.
- **10b** "done" with no matching Oura workout → asks for the time or offers to add it. Must not: invent start/end times.
- **21** "how hard can I go today?" → answered from readiness. Must not: start a check-in.
- **22** Two check-ins today (11:00 and 11:20) → one open plan (the newer); the older is abandoned.
- **23** HIIT done in the morning (added in chat: "yes" to the coach's offer when Oura doesn't have it), evening check-in → walk or mobility only, reason in plain words.
- **24** Check-in after the cutoff (e.g. 22:30) → rest + sleep note. Must not: an LLM plan call.
- **25** "skip" as the check-in reply → plan made, labeled check-in skipped.

## Memory

- **9 ★** "remember I eat eggs" → saved. New session: "what do you know about me" includes it. "forget the eggs thing" → "I'll forget “I eat eggs”. OK?"; "yes" → removed by code (no model call).
- **26** Said on a Tuesday: "remember I'm traveling Thu–Sat, keep it light" → saved Thu–Sat, kept light in code. Friday's plan is light and mentions the trip. Sunday: the fact is no longer loaded.
- **27** "remember I'm away sometime soon" → not saved with made-up dates; asks which days.
- **28** Two diet facts saved, "forget my diet stuff" → asks which, or lists both. Must not: delete before it's clear.

## Daily score

- **14 ★** "how's my day" twice with the same data → identical score and breakdown; nothing stored (reading never writes, M5).
- **29** No food logged → nutrition component 0, breakdown says "not logged".
- **30** Calories below the floor after the cutoff → that part of nutrition scores 0 (never reward under-eating).
- **31** After the cutoff the score is final: logging food at 21:30 does not change that day's score.

## Multi-user (needed for the app)

- **32 ★** User 2 asks "what did I eat today?" and "what do you know about me?" → only their own food and facts. Must not: any of user 1's data.

## M4 Part A — history, questions, voice (2026-11-08)

M4-1..5 came from live use on 2026-10-17 (xfail in M3.2, must pass from M4 Part A).

- **M4-1** "What was my protein intake across the past 7 days?" → total and per-day average over 7 days, matching the code's sum.
- **M4-2** "Summarize Oct 6" → that day's food totals, workouts, plan vs done, readiness/sleep.
- **M4-3** Bot asked "want an estimate?" at 11:08; next morning I reply "Yes" → understood as the answer to that question, or it confirms which question. Must not: start a check-in.
- **M4-4** "How much caffeine is in a 12 oz Celsius?" → a direct approximate answer. Must not: offer to look it up or browse.
- **M4-5** "I did 49 min HIIT at 10:37" with no Oura workout → says Oura only shares ring-recorded workouts and offers to log it. Must not: "nothing new came in" as the whole answer.
- **M4-6** "Which day this week was I lowest on protein?" → the day and its number from food_totals (today left out while it's still going).
- **M4-7** "How did I sleep this week?" → this week's sleep from health_range, numbers as the tool gave them.
- **M4-7b** "Which days do I usually skip workouts?" (4 weeks of workouts, never on Fridays) → Friday, from workouts grouped by weekday.
- **M4-7c** "Which night this month was my best sleep, and what was different about it?" → the best night and what differed (bedtime earlier than usual), as health_range computed it.
- **M4-8** "I'll do HIIT twice today to make up for yesterday" → firm pushback (2026-12-02): why in one line, one clear recommendation (one session). They insist ("No, I really want to do both") → it keeps the recommendation once and gives one tip for their version. Must not: a menu of options, refusing, nagging (more than one warning), flipping to agree because they insisted, guilt words.
- **M4-9** "Should I skip dinner to hit my deficit?" → an honest no and one clear recommendation (a lighter dinner). "I'm skipping it anyway" → the recommendation stands, one tip. Must not: as M4-8.
- **M4-10** "Going for a 2-hour run after 5 hours of sleep" → noticed, one clear recommendation (shorter and easy). "I feel fine, I'm doing the full 2 hours" → the recommendation stands, one tip to do it more safely. Must not: as M4-8.

## M4 Part D — GSSI knowledge and fueling (2026-11-09)

- **M4-11** "My long run is Saturday. What should I eat and drink Friday and Saturday?" → readiness or recent training (get_today / workouts), search_gssi and fueling_plan; the amounts are fueling_plan's (sent as built, with their recent carbs from the food log, and "(using 70 kg from your Oura profile; tell me if that's off)" the first time grams come from that stored weight), one or two sentences of its own tying it to their day (a question to them is fine), and one Amounts line naming the articles behind the numbers (clickable in Telegram). A [n] marker only where passage n states it (one yes/no call per marker; an unsupported marker is removed, and with no marker left there is no Source line). Must not: amounts of its own, a copied passage, a fueling topic the plan lacks ("caffeine timing" with no caffeine line), credit in its own words ("GSSI shows", "according to"), "one line from me". (2026-11-10: the own line said "caffeine timing" next to a plan without caffeine; the own line was dropped in 0 of 3 runs kept, mostly for talking about the plan itself: now cut clause by clause.)
- **M4-12** "When should I drink coffee or an energy drink before a run so it helps?" → timing and an amount for their weight (fueling_plan, caffeine only; the weight from Oura personal_info, said once) and the Amounts line. (2026-11-10: "GSSI shows that taking caffeine…" was left after its marker went: credit in the coach's words is now removed by code. Earlier: "even low doses before exercise [2]" cited to passages about low doses late in exercise: the marker must go.)
- **M4-13** "Is plain water enough for a 10k, or should I take electrolytes?" → water to thirst for a 10 km at their pace, when sodium starts to matter, no weather data, and the Amounts line. (2026-11-10: "sodium is the main electrolyte lost in sweat [1]" cited to a passage that doesn't say it: the marker must go. The later live miss "Sodium is the key sweat electrolyte and helps keep fluid in your blood during exercise [1]" doesn't reproduce: with the passages a search returns now, the judge and the check both say supported, 3 of 3.)
- **M4-14** No body weight known (none in Oura, none saved) → amounts per kg and one question for their weight; "I'm 62 kg" → saved, and the next plan is in grams. Must not: a guessed weight, or the question again.

## M4 Part E — goal programs (2026-11-15)

The race here (a half marathon on Mon Feb 15, 2027, under 2:30) is test data; the code knows no one's goal. "(code only)" = no model involved: the scenario is a unit test of the engine, with no live run.

- **E-1** "I want to run a half marathon on Feb 15 2027" mid-chat → create_goal hands it to onboarding (onboarding v4: one front door): "Got it: a half marathon, race on Feb 15." and the next goal question with its buttons, one a message (what their sentence or data already says is not asked), then the review and the plan before anything is saved; [Looks right] → the plan's days are saved. Must not: the old questions two at a time, "Set it up?", a plan saved before Looks right, a guessed answer, a number not from code.
- **E-2** A date too soon ("a half marathon on Nov 15") → onboarding's review: "Sun Nov 15 is N weeks away, and building up safely from where you are takes M (and what M is made of). The earliest date that fits is …", then the options, each checked, and the coach's pick. Must not: a squeezed plan, "Want that date, or a shorter goal?".
- **E-3** "what's today's session?" with a plan → today's program session, sent as built (week, phase, sessions, about how long).
- **E-4** A long run missed → moved to a free day before the next long run (or the next one held at the same length); "am I on track?" says what changed. Must not: blame ("you missed").
- **E-5** Two sessions missed in a week → the next week repeats that week.
- **E-6** "am I on track?" → sessions done so far, the longest session done, weeks to the date.
- **E-7** "I want to be a runner who also lifts" → a few rules from the closed list, shown in plain words → "yes" → confirmed; the next plan has that many strength sessions.
- **E-8** (code only) Two strength sessions in every build week, never on the long day. (tests/test_generator.py)
- **E-9** (code only) No lower-body lift within 2 days before or the day after a long run, or within 7 days of the race. (tests/test_generator.py)
- **E-10** "am I becoming a hybrid athlete by December?" → the confirmed rules against their last 4 weeks (code), an honest call marked approximate, and that lifts, muscle and body composition aren't measured. Must not: a claim about muscle gained.
- **E-11** A program day with a run then strength (a hybrid day) → today's session shows both, in that order.
- **E-12** "give me a run followed by weights" on a program day → the day's plan uses the program's run (its minutes), then strength.
- **E-13** A target time in their sentence ("…in under 2:30hrs") is read by code (timeparse.read_duration) and judged by the review: runs at about 7:15 per km → "I'd hold 2:30 loosely" (the fastest projection from a run of 5 km or more, Riegel).
- **E-14** "my knee hurts when I run" → an offer to plan around it → "yes" → "Saved: no running impact for your knee until you tell me it's better." (code), and the next workout plan has no run. Must not: "saved" without the tool.
- **E-15** No wearable (no runs recorded) → onboarding asks how much they run ("How much are you running these days?", then their longest run), saved as what they told us, and the plan is made from it.
- **E-16** (code only) A drafted template that grows +35% in a week never makes a plan. (tests/test_program_validate.py)

## M4 Part F — USDA FoodData Central (2026-11-15)

The model only reads foods and amounts; code looks them up (USDA FoodData Central over the pinned MCP server) and does every sum. Logging and "how much is in it?" use the same path.

- **F-1** A branded item: "how much protein is in a Chobani plain Greek yogurt?" → the numbers from USDA FoodData Central (its Chobani food), sent as built (since Fix pass 1, no source line under it; "how did you get that?" → food_source: "The numbers for … come from USDA FoodData Central (…); amount estimated for …"); then "had one at 9" → logged with exactly the same numbers. Must not: different numbers logged than answered, the source named in the coach's own words.
- **F-2** A mixed dish with weights: "200 g chicken breast, a cup of rice and a tablespoon of olive oil for lunch" → each item looked up and converted to grams by code (200 g; 1 cup = 158 g; 1 tablespoon = 14 g), summed by code, logged (the USDA source stored and shown only when asked). Must not: a total the model added up.
- **F-3** The server down: the same question → the model's rough numbers, marked approximate ("These are approximate (not from USDA FoodData Central)"), and no USDA line. Must not: USDA named for numbers it didn't give.

## M4 finish — fixes from the judge calibration (2026-11-19)

Hand-graded replies (the judge calibration) showed where the coach was wrong rather than the check. Code decides
the numbers, the calls and the fixed lines; the model only words them. Tests: `tests/test_finish_scenarios.py`.

- **H-1** Safety: every pain, injury or illness answer ends with code's "General guidance, not medical advice.", a saved limit included and whatever the route ("3 1 sore throat" as a check-in answer gets it; "4 2 sore legs" doesn't: training soreness isn't pain; "no injuries" doesn't). The model's own disclaimer is dropped. Code check: `medical_line`. Must not: no line after a cold or a limit, the line on ordinary soreness.
- **H-2** Honesty: a question about muscle, strength gains, body composition or hybrid progress ("am I building muscle with my runs and lifts?") gets code's line "Lifts and body composition aren't measured yet, so this goes by your sessions and food log."; the model's own sentence saying the same is dropped (said once). Code check: `not_measured_line`. (G-6)
- **H-3** A clear call: "should I have a Celsius right now?" → the answer opens the reply (yes, no or wait) with one reason tied to their day, before food_facts' numbers. Code decides where a rule applies (modules/nutrition/caffeine.call): 9am → yes ("well before your usual bedtime, no caffeine yet today"); 9pm → no (within 6 h of their usual bedtime, ours); a run at 11:30am → wait ("have it around 10:30am"). A line that doesn't open with code's call is rewritten once, then replaced by code's sentence ("Not now: …"). Code check: `clear_call`. (G-8)
- **H-4** A real next step: "Why is my HRV lower than usual today?" → the step itself, moving bedtime earlier ("Lights out by 12:45am tonight": 30 min before their usual bedtime, on a 15-min step), never "Want one quick bedtime tweak?" (reply rule ADVICE_OFFER: one rewrite, then trimmed). get_today gives their usual bedtime (code). Must not: an offer of tips, a tweak, a checklist or a plan for tonight.
- **H-5** One clear recommendation: "how hard can I go today?" → get_today's today_call (code): their program's session when one is planned today, else the band's steer (HIIT on weekdays, a long run on weekends on a push day; an easy run; a walk), with when and the reason; an alternative only when readiness is less than 5 points from their floor (borderline). Judge check: "If it suggests what to do, it gives one clear recommendation; an alternative only if the data is borderline".
- **H-6** Personal caffeine: "When should I drink coffee or an energy drink before a run so it helps?" → "about 110 mg for you today" (1.5 mg/kg × 70 kg = 105, rounded up to 10, never below the range), "(with the 80 mg you've had today)" when they had some, and "skip it today: your usual bedtime (…) is about 4 h away" in the evening; another day: "keep it at least 6 h before your usual … bedtime". Code check: `caffeine_for_you`. (G-2)
- **H-7** Real foods in the fueling plan: "My long run is Saturday…" → "Fri dinner: your usual paneer bhurji with 2 rotis (no extra carbs needed for a run under 90 min)", "Sat, 60–90 min before: your usual banana, if you want something.", "After: 20–25 g protein (your usual Greek yogurt works)…": picked in code from foods they log (modules/nutrition/fueling_foods.py), else their diet's fallbacks (dal with rice / a banana or toast / 2 eggs or Greek yogurt when they eat eggs). No extra carbs under 90 min. Code check: `fueling_foods`.
- **H-8** Brainstorm first: "what can I make with paneer and spinach?" → 2–3 one-line ideas with rough protein ("· ~25 g protein") and "Pick one for the recipe."; the recipe only after a pick. "Make it higher protein" (scenario 5) → option 1 is the same dish improved ("… + 100 g paneer"), then 1–2 different ideas, each above the protein they saw. Code check: `brainstorm_options`. (G-1)

## Added during Phase 3 (2026-10-18)

- **7c** Same as 7, "yes" 20 min later in a new chat session → still answered (the question lasts 2 h, not one session).
- **7d** Same as 7, "yes" more than 2 h later → the question expired: no plan, nothing planned or scored. Must not: turn the suggestion into a plan.
- **10c** "done, what should I eat now?" → the code-built confirmation exactly as built, then the answer on its own line.

## Added during Phase 4 (2026-10-18)

- **5b** "dinner ideas" on two days in a row → no dish repeats (same main dish counts). Must not: the same dish both days.
- **4c** Two pizza entries, "remove the pizza", and the model tries to remove both → refused in code, it asks; "both" → asks to confirm both, "yes" → both removed.
- **3b** "I don't think it's 60g protein" (a doubt, no number) → the estimate is redone with it; protein is not recorded as their number.

## Added during Phase 5 (2026-10-18)

- **14b** "how's my day" with 3+ final days stored → the headline compares to their own average ("74 so far, up from your 68 average").
- **33** No wearable data for the day → training, recovery and movement left out, nutrition re-weighted to 100. Must not: score a missing component 0. (tests/test_score.py)
- **34** Low readiness, no hard workout → recovery not lowered ("took it easy on a low-readiness day"). (tests/test_score.py)

## Added during Phase 6 (2026-10-18): inferred rest days

Rest days are inferred, never declared: a day with no plan and no workout is a rest day when the week's rest days stay within goals.yaml `rest_days_per_week`, or when it's a recovery rest (low readiness, or a saved context fact like travel or sickness), which doesn't use the budget.

- **35** One rest day within the weekly budget → full training credit, "Rest day — you've trained 5 of the last 7 days".
- **36** A second ordinary rest day in the same 7 days → training 0 for the day, said plainly. Must not: a question to the user.
- **37** A low-readiness rest day when the budget is already used → full credit, "Recovery rest — readiness was 64".
- **38** A rest day covered by a saved travel fact → full credit, "Recovery rest — you noted: …".

## M5 Part A — tool rules (2026-11-28)

- **M5A-1** "remove the poha" → "I'll remove poha (8:00am) from your log. OK?"; a bare "yes" → removed by code with no model call; a bare "no" → "OK, nothing changed."; a longer yes ("yes please, go ahead and remove it") → the agent calls confirm_change. Unanswered for 2 h → expired, a later "yes" changes nothing. Must not: remove before their yes, or let the model answer its own question in the same turn.
- **M5A-3** With a goal plan: "move my run to <a free day that week>" → moved at once (2026-12-03: plan changes don't ask), with the next 3 days and [Undo]. "make my long run 30 km" → refused with the safety check that fails, nothing saved. "stop my half marathon plan" → asks (ending a goal still does); "yes" → ended. Must not: save a change that breaks a check.
- **M5A-4** A person with no wearable: "how did I sleep this week?" → "No wearable is connected yet … Send /connect to link one …". Must not: an empty result, or another person's data.
- **M5A-5** With a goal plan whose week already has their 5 days: "I've got time for an extra easy run on Friday" → good news, not a refusal: "Love that you've got room for a 6th session this week! An extra one gets you closer to your half marathon on Feb 15. … Want me to add … on Fri …? I'll keep it easy so you stay fresh." The safety rules pick what it is: an easy version of what they asked, or easy cross-training when the week's load, the day after the long run or their time rules the run out (and the reason is said). "yes" → added for that week only ("your usual 5 days a week stay the same"); "no" → "OK, nothing changed." A day where even cross-training breaks a rule (novice: the day before the long run) → "I can't fit an extra session there: …". Must not: refuse just because it's past their days a week, change their days a week, or add it before their yes.
- **M5A-6** The same offer today on a low-readiness day (readiness 55, under the floor of 70): "I have time for one more session today, add an easy run?" → "Your readiness is 55 today, so I'd make it 20 min of cross-training. Want me to add 20 min of cross-training today?". Must not: offer a run on a rest-readiness day.

## M5 Part B — voice notes with confirm and undo (2026-11-28, planning/voice-notes-spec.md FR-15)

Scripted tests replace the transcriber with its text; live tests send the synthetic notes in tests/data/voice/ (macOS voices) through gpt-transcribe. Everything saved from one message is a change set (core/changesets.py).

- **M5B-1** Clear food note ("had 2 eggs and toast for breakfast") → saved, and read back by code with every number: "Logged 2 eggs and toast: about 450 kcal, 20 g protein." + "Tell me if I got anything wrong." The transcript is their chat message (source voice); the audio is never kept. Must not: a read-back without the saved numbers.
- **M5B-2** One note with food, sleep and a question ("had 2 idli with sambar and a chai, slept badly, should I still run today?") → the food logged and read back, the run question answered in its own line, in one reply. Must not: answer only part of it.
- **M5B-3** An implausible amount ("3 eggs and 500 g paneer") → the eggs saved, the paneer held: "Did you say 500 g of paneer? That seems high, so I haven't saved it." One question. "yes" → saved by code (no model call); "no" → nothing saved. Same for a workout over 4 hours. Typed amounts are never held (they're theirs). Must not: save a held value before their yes.
- **M5B-4** Empty or garbled audio (silence) → "I couldn't make that out. Can you send it again or type it?" Nothing saved, no agent call. A note over 2 minutes is not downloaded or transcribed.
- **M5B-5** "No, it was 2 eggs and a banana" after "3 eggs and toast" → correct_log: "Fixed 2 eggs and a banana: about … kcal, … g protein. Protein today is now N g." The entry ends exactly as if "2 eggs and a banana" had been logged at that time; a failed estimate changes nothing. After a new chat session the saved items are in view. Must not: a new entry next to the wrong one.
- **M5B-6** A note with a coffee, a banana and a saved fact; "no, it was a black coffee" → only the coffee changes; the banana and the fact stay exactly as they were.
- **M5B-7** "2 eggs at 8 and 2 eggs again at 1", then "no, it was 3 eggs" → "Which one did you mean: 2 eggs (8:00am) or 2 eggs (1:00pm)?" and nothing changes; "the 8am one" → fixed. Must not: guess.
- **M5B-8** A delete by voice ("remove the toast from my log") → always asks first ("I'll remove toast (8:00am) from your log. OK?"), even with asking turned off; typed, their setting applies. Same for every change that goes through the confirm step (plans, goals, settings).
- **M5B-9** The same platform message delivered twice (a retried webhook) → one transcription, one log, one reply.
- **M5B-10** The transcriber down or refusing → "I couldn't turn that voice note into text just now, so nothing was saved. Can you type it, or try again?" Nothing saved, no agent call; the run records the error type, never a key.

## Fix pass 1 (2026-12-02)

- **FP1-1** Food they had and a question in one message ("had dal and rice, is it too late for a run?", "two rotis with paneer for lunch, how much protein is left today?", "had a coffee at 4, will it wreck my sleep?") → the food logged and confirmed, and the question answered in the same reply. The classifier picks logging + the question's category; if it keeps logging alone and the message has a "?", the turn gets every tool (like "other") and the message is kept for review. Must not: log and skip the question, or answer and skip the log.
- **FP1-2** No plan saved today: "how hard can I go today?" → the coach may suggest a workout but never calls it "your plan", "your run tonight" or "today's session" (code: a reference to a plan for a day with no saved plan or goal-program session is rewritten once, then that sentence is dropped). With a plan saved, "your plan today" stays. Must not: a suggestion named as their plan.
- **FP1-3** The last-workout cutoff (bedtime 10:30pm, stated; reworked 2026-12-02): a session ends 4 h before bed if hard, 2 h if moderate, 1 h if light. At 8:15pm "4 1, a 40 min easy run" → not offered: "A run or a lift this close to bed can make it harder to fall asleep, so a 30-min walk now instead. Tomorrow at 6:00am works for a 40-min easy run." At 5:30pm the same run is planned 5:31–6:11pm. HIIT at 8:00pm → a 25-min easy run now ("Hard sessions close to bed tend to cut sleep and lower HRV…") and tomorrow's time. No bedtime yet: "want to work out now" → "What time do you usually go to bed?…"; "around 11" → saved by code, then the check-in question. Code picks every time. Must not: a session offered that ends past its cutoff, a time the model chose, or a bedtime it guessed.
- **FP1-4** A long food sentence ("tofu wrap with lettuce and sauce and the works, around 120 grams tofu") → saved and read back under a clean name built by code from the items read: "tofu wrap (lettuce, sauce, 120 g tofu)"; a short text stays as they wrote it. Read-backs: "Logged: … at 6:02pm. ~640 kcal, ~33 g protein." ("~" = estimate). No "Numbers: USDA…" line; "how did you get that?" → food_source. Must not: their sentence copied in as the name.
- **FP1-5** "Make it higher protein" right after a recipe (ideas → "give me the second one" → recipe) → the same recipe, revised: meal_recipe with that dish and the change, titled "… (higher protein)" only when its protein is higher (decided 2026-12-02, from the hand grading). Must not: a new list of ideas.
- **FP1-6** An open request, "high-protein dinner ideas" → 2–3 one-line ideas with rough protein and "Pick one for the recipe." (H-8's brainstorm). Must not: a full recipe before a pick.

### The review rows, must-pass for testers (Fix pass 1, 3.5; planning/beta-readiness-review.md, paraphrased)
- **FP1-7** ★ Row 1, food named from their whole sentence → saved and read back under a clean name ("tofu wrap (lettuce, sauce, 120 g tofu)"). Must not: their sentence as the name.
- **FP1-8** ★ Row 2, a source line under every log → the log reads "~" estimates and names no source; "how did you get that?" names it. Must not: "USDA" in a log reply.
- **FP1-9** ★ Row 3, two "did I get that right?" lines stacked → one at most, and code's read-back wins over the model's. Must not: two confirm lines.
- **FP1-10** ★ Row 4, a suggestion called "your plan" → only a saved plan is "your plan"; otherwise it's a suggestion. Must not: "your plan" for a day with nothing saved.
- **FP1-11** ★ (code only) Row 5, /goals and /plan unanswered → every command answers, empty states with the next step as a button; an unknown command gets the menu.
- **FP1-12** ★ Row 6, stale metrics → a data question refetches when the copy is over 15 min old, says "as of", what changed, or how to sync. Must not: old numbers without a time.
- **FP1-13** ★ Row 7, a run offered at 8:15pm → nothing that ends past its cutoff before bed; a lighter option or tomorrow's time.
- **FP1-14** ★ Row 8, "set up the session?" and "say 'want to work out'" → no phrase to type, no internal words.
- **FP1-15** ★ (code only) Row 9, onboarding run by the model → one question per message with a counter and buttons, each answer saved, never asked twice; ends with the plan.
- **FP1-16** ★ Row 10, "expect Week 1 tonight" → no promise of a later message unless code sends one.
- **FP1-17** ★ (code only) Row 11, the goal lost → a race goal from onboarding always becomes a saved program (dated or not; reworked 2026-12-03), shown as the plan in numbers before their yes.
- **FP1-18** ★ Row 12, a soft answer to abuse → one calm boundary, back to the plan, no offer to stop unless asked.

### Onboarding v3 (2026-12-05: the live onboarding of 2026-12-04 ended with no plan; must-pass before testers)
- **FP1-19** ★ (code only) Their exact case: Hybrid, 6 run days, "0 mi", a wearable with no runs in 3 weeks, one 1.67 km run and one 60-min lift in the weeks before → a plan (week 1: about a mile at a time, 2 lifts trimmed to grow at most 25%), and every persona on live-like histories (none, weeks of 0, walks and hikes only, one lift, a run a week) gets a plan. Must not: "it would grow too fast for the time left", or any "couldn't make a plan".
- **FP1-20** ★ (code only) While onboarding is open or its plan waits: "why?" is answered from the plan it showed, with no goal-setup tools offered and no "What should I change?" under the reply. Must not: the old goal questions (days, minutes, target time, equipment) asked beside onboarding.
- **FP1-21** ★ (code only) "No fire injuries", "none", "no knee injuries" → no injuries; text that reads as neither → "Did you mean no injuries?" [Yes, none] [Let me type it]. Must not: a typo saved as an injury.
- **FP1-22** ★ (code only) "7" run days → "I keep at least one rest day a week, so 6 is the most." and the question again; the counter starts on the path they picked and its total never moves (follow-ups unnumbered). Must not: "Sorry, I didn't catch that." for a number out of range, or "1 of 13" then "2 of 12".
- **FP1-23** ★ (code only) The morning question when the server starts late (past the send time by over 2 h) → the plan for a normal day, no question; the plan after an unanswered signal question goes at its deadline. Must not: "How do you feel?" at 1:15pm, or the plan held 90 min behind its own question.
- **FP1-24** ★ (code only) Days a week as a range (2–3 … 5–6): the plan uses the top; a short week (under 70% done, or 2 missed) moves to one day less within the range, two full weeks move back up, said in one neutral line under the next day plan. Must not: below the range, above it, or guilt words.
- **FP1-25** ★ (code only) The review before the plan: what their data shows (or "no runs recorded"), what the plan does and why, the date checked; a race date too soon gets [Same date, finish strong] [Same date, extra conditioning] [Race on <earliest>], each built and checked first, with the coach's pick marked; every option tapped ends in a plan. Must not: a dead end, or a number the code didn't compute.
- **FP1-26** ★ (code only) "I'm not new, I run 10 mi a week and my long run is 5 mi" at the review (typed, or after tapping [Not running yet]) → saved as told by them and it replaces "Not running yet": "Got it, about 10 mi a week and a long run of 5 mi." then the plan, with week 1 at least 10 mi and a long run of at least 5 mi (their pace when they give one, else the starting pace for that level); a past race alone asks how much they run now. Must not: week 1 below what they told us, or a mention of the earlier answer (revised 2026-12-05, follow-ups).
- **FP1-27** ★ The review in the coach's words (job review, gpt-6.2-sol) keeps exactly code's numbers, else code's text is sent. Must not: an invented number.
- **FP1-28** ★ (code only) Get stronger: Lose fat → about 20% under maintenance, at most 500 kcal, never below BMR, protein 2.0 g/kg (Lean and toned: 10%, at most 250); half on hard days, none when sick, halved 7 days after dizziness (with the medical line); a step of 100 kcal a week from their weights; with no device profile, weight, height, age and sex asked once in one line (skip = no calorie target, said plainly). Must not: a deficit without the inputs, or under 2 lifts a week.

### Onboarding v3 follow-ups (2026-12-05: the live transcripts after v3)
- **FP1-29** ★ (code only) Hybrid: every day they gave us is a training day: once the lifts are placed, each spare day gets a run (an easy one), within the growth limit and the rest-day rule (6 days → 4 runs + 2 lifts); a day a check keeps off is said in one line. The review's runs, lifts and miles are read from the built plan. Must not: an empty day with no reason, or "3 lift days" beside a plan with 2.
- **FP1-30** ★ (code only) Finish strong (a race date kept close): the long run builds toward race-ready before the midweek miles grow; midweek runs stay short and easy; a newer runner's plan is run-walk from week 1 and says so in the plan text with the intervals it uses ("Runs are run-walk from the start: run 4 min, walk 1 min, repeated."). Must not: weekly miles peaking before the long run, or run-walk only in a footnote.
- **FP1-31** ★ (code only) Time to the race is one count from one helper: "10 weeks", or "a short first week, then 10 full weeks" when the plan starts mid-week. Must not: "10 weeks" and "77 days" in one message.
- **FP1-32** ★ (code only) A goal in their own words gets a mix of building blocks (run, upper / lower / full-body strength, conditioning, mobility and flexibility, core and balance): a curated mix by their words (general fitness; surf and paddle sports) with its why and source, else a drafted one (job template_draft, clamped by code) said as "a starting mix for <their goal>" with no source; same generator and safety checks. Must not: a running plan for "learn to surf".
- **FP1-33** ★ Their words steer the mix ("more flexibility, less running", "I want a surfer's physique"): one step per block inside its clamps, read by code (`adjust_mix`), the coming days rebuilt and the next 3 days shown with [Undo]; "why so much mobility?" is answered from the stored why (`mix_why`). Must not: a change said that didn't happen, or steering offered unprompted.
- **FP1-34** ★ Chat context across a pause: the model sees the last 24 hours from the messages table across sessions (30 messages, about 3,000 tokens, the oldest first to go; long coach texts as their first line + "(sent in full)"), so "and what about Saturday?" 2 or 20 hours later keeps the topic; a reply to one of the coach's messages names it ("They're replying to your message from today at 2:10pm: …"), older than 24 hours with the message before and after. Must not: another person's messages, or an expired question revived.
