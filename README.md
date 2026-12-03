# oura-coach

A personal running, strength and nutrition coach you text on Telegram. It reads your Oura ring
(sleep, readiness, HRV, workouts, steps) and your Google Calendar, plans a workout for right now,
logs what you eat (with USDA FoodData Central numbers when it can look them up), answers fueling questions
from the Gatorade Sports Science Institute's articles, runs goal programs (a half marathon first), remembers
what you tell it, and gives each day a score you can compare to your own recent average.

**The rule the whole design follows: the LLM proposes and words things; code decides.** Every number,
time, date and training rule is computed in plain Python and tested. The model understands messages,
picks tools, proposes plans and meal ideas, and writes the sentences, inside limits that code checks
before a reply is sent.

---

## Architecture

```mermaid
flowchart LR
    TG["channels/telegram.py<br/>(Telegram adapter)"] --> BASE["channels/base.py<br/>receive: who, repeats, commands, voice"]
    BASE --> COACH["core/coach.py<br/>message in, reply out"]
    BASE --> VOICE["core/voice.py<br/>gpt-transcribe, audio never kept"]
    COACH --> AGENT["core/agent.py<br/>LangGraph agent"]
    AGENT --> CLS["core/classifier.py<br/>+ skills/*.md"]
    AGENT --> CORE_TOOLS["core tools<br/>memory, today, score, history"]
    AGENT --> TRAIN["modules/training<br/>check-in, planner, policy, score"]
    AGENT --> NUTR["modules/nutrition<br/>food log, USDA, fueling, meals, score"]
    AGENT --> GOALS["modules/goals<br/>goal programs (programs/)"]
    AGENT --> MCP["core/mcp_tools.py<br/>MCP clients"]
    MCP --> GSSI["mcp_servers/gssi<br/>(our server: GSSI index)"]
    NUTR --> MCP
    MCP --> USDA["vendor/usda-mcp<br/>(pinned community server)"]
    CORE_TOOLS --> HEALTH["connectors/health.py"]
    TRAIN --> HEALTH
    NUTR --> HEALTH
    GOALS --> HEALTH
    HEALTH --> OURA["connectors/oura.py<br/>(Oura API, 10-min cache)"]
    HEALTH --> MANUAL["connectors/manual.py<br/>(workouts added in chat)"]
    TRAIN --> CAL["connectors/calendar_feed.py<br/>(iCal free time)"]
    AGENT -.-> DB[("SQLite<br/>core/db.py")]
```

| Layer | What lives there | Knows about |
| --- | --- | --- |
| `channels/` | `base.py`: the Channel protocol and `receive` (who is writing, repeats dropped, commands, voice notes, text); one adapter per chat app (`telegram.py`) | `core.coach`, `core.voice` |
| `core/` | The agent, the classifier, users, chat sessions, saved memory, reply rules, citations, MCP clients, models, the Oura-defined day, the daily score, storage | modules through the registry |
| `skills/` | One file per message category: what it covers, examples, its tools, its guidance, its eval rubric | tool names |
| `modules/` | One coaching area each (`training`, `nutrition`, `goals`): tools, deterministic rules, a score | `connectors/health.py`, never a device API |
| `programs/` | The goal engine's data: template schema, safety validator, templates | nothing in the app |
| `connectors/` | Where data comes from: Oura, workouts added in chat, the calendar | nothing above them |
| `mcp_servers/` | Our own MCP server (GSSI search over a local index) | nothing in the app |
| `evals/` | Rubric checks, the judge, the eval runner | the app, as a user would |
| `config/` | Models and prices, score weights, fueling ranges, program safety, movements, MCP servers, fallback meals | |
| `goals.yaml` | Your goals and training rules (readiness floor, hard days per week, rest days, food targets) | |

Each layer only imports the one below it. A module can be turned on or off per person
(`user_settings.enabled_modules`); the agent is only shown the tools of enabled modules.

### How one message flows

Say you send **"done, what should I eat now?"** at 1:10pm.

1. **`channels/telegram.py`** turns the update into an `Inbound`; **`channels/base.receive`** checks the chat belongs
   to a known user, drops a repeat of the same Telegram message, and hands the text to `Coach` (a voice note is
   transcribed first, by `core/voice.py`, and then handled like typed words).
2. **`core/coach.py`** logs the message to your chat session (a new session starts after 15 quiet
   minutes; each session is one LangGraph thread) and runs the agent.
3. **`ingest`** (code): expires a "still want HIIT?" question left unanswered for 2 hours, finalizes the
   score of any day whose 21:00 cutoff has passed, adjusts an active goal program, and drops a check-in
   question left in an earlier session.
4. **`classify`** (LLM, small and fast): picks 1–2 categories from the skill files, here `logging` and
   `nutrition`. Only those skills' tools and guidance reach the agent. An off-topic message gets a fixed
   line from code instead.
5. **`agent`** (LLM): sees a system message with the time, *which day it is by your sleep*, your saved
   facts, a short summary from each module and the chosen skills' guidance, plus this session's conversation.
   It calls tools: `mark_done` and `suggest_meal`.
6. **`tools`** (code): `mark_done` fetches Oura again and marks the plan done **with Oura's exact times**,
   or says Oura has no matching workout (it never makes times up). `suggest_meal` sizes one meal from
   what's left of today's targets, asks the LLM for 2–3 one-line dishes with rough protein, drops anything
   suggested in the last 5 days, and ends with "Pick one for the recipe." (portions in grams and katoris come
   with the recipe, after a pick).
7. **`respond`** (code): text built by tools is sent exactly as built. The model's own words go through
   the reply rules: at most 3 lines and about 60 words, no internal terms, no "I logged" / "I synced"
   unless that tool really ran this turn, no credit to a source in its own words. A broken draft is
   rewritten once, then trimmed by code. Code adds the source lines (GSSI links, "Numbers: USDA FoodData
   Central (…)"), "General guidance, not medical advice." on every pain, injury and illness answer, and
   "Lifts and body composition aren't measured yet…" when you ask about muscle or hybrid progress. For
   "should I have it now?" the answer (yes, no or wait) comes first, and code decides it where a rule applies
   (caffeine near your usual bedtime or past the day's total, a run later today).

```
Marked done: HIIT 12:12–1:03pm (from Oura). How did it feel?

For lunch, about 776 kcal and 44 g protein:
1. Dal palak with rice · about 776 kcal, 41 g protein
   cooked dal with spinach 380 g (1 3/4 cups) · cooked rice 150 g (3/4 cup) · ghee 13 g (1 tbsp)
2. Egg bhurji with dal and rice · about 772 kcal, 46 g protein
   ...
```

### The two graphs

| The agent (`core/agent.py`) | The workout planner (`modules/training/planner.py`) |
| --- | --- |
| ![Agent graph](docs/graph.png) | ![Planner graph](docs/planner.png) |

The **planner** runs once a check-in is answered. Only `plan` calls the LLM; everything else is code:
- `rest_plan`: it's late (after 21:00 or before 06:00) or there is no free time before your next event.
- `consult`: you asked for a workout the rules would change. It asks once ("Readiness is 64 today, lower than
  usual, so I'd keep it light. I'd suggest a 30-min walk instead. Still want HIIT?") and stops.
- `suggested_plan`: you said no, so it plans the suggestion as offered.
- `policy_check`: enforces the rules from `goals.yaml` after the LLM proposes: readiness floor,
  how recovered you are, already trained today, no back-to-back hard days, the weekly cap on hard days,
  long runs only on weekends, recent meals and free time.

Redraw both with `python scripts/draw_graph.py`; explore them with `langgraph dev` (always on fixtures).

---

## What you can say

Plain messages or voice notes, plus a menu of commands answered by code (`core/commands.py`): `/today` (your day so far), `/plan` (today's workout), `/goals`, `/memory` (what the coach knows), `/settings`, `/help` and `/delete` (everything about you, after a yes). `/start`, `/connect`, and `/status` and `/crash` for the admin. Some replies come with buttons; a press reads like typed words. An unknown command gets the menu; a photo or sticker gets a short note; a known person never gets silence.

| You send | What happens |
| --- | --- |
| `hi` | One line with today's readiness. No LLM call. |
| `want to work out now` / `want HIIT` | Asks energy (1–5) and soreness (0–5), then plans a workout for right now, until your next calendar event. |
| `4 2 legs heavy` / `5 0 give me run + strength` / `skip` | Your check-in answer. A request becomes the plan's parts, in your order. |
| `yes` / `no` | Your answer to "Still want HIIT?" (good for 2 hours). |
| `done` | Marks the plan done with Oura's times, or offers to add it with a time. |
| `did 40 min HIIT at 7` | Adds a workout Oura missed. |
| `why?` | The reasoning, the numbers and every rule code applied. |
| `had poha and chai at 8` / `a 30 cal soda` | Logs it with a rough estimate; your numbers win over the estimate. |
| `correction, it's 9g carbs` / `it was cheese pizza, edit that` | Fixes that entry in place, never a second row. |
| `remove the pizza` / `delete the last two` | Removes entries; asks which one if it's unclear. |
| `what did I eat on Oct 10?` / `last Monday` | That day's entries and totals. |
| `dinner ideas, I have dal, rice and spinach` → `the second one` → `make it higher protein` → `the first one` | 2–3 one-line ideas with rough protein sized for one meal, then the recipe, then higher-protein ideas (the same dish improved first), then that recipe. |
| `should I have a Celsius right now?` | Yes, no or wait first, with one reason from your day (the time, your usual bedtime, caffeine so far, today's run), then the drink's numbers. |
| `how hard can I go today?` | One recommendation from code: your program's session if one is planned, else what your readiness allows, and until when; an alternative only on a borderline day. Easy if you said you're unwell. |
| `how's my day?` | Your score so far vs your own 7-day average, and one kind suggestion ("a 20-min walk would round today out"). |
| `remember I'm traveling Thu–Sat, keep it light` / `what do you know about me?` / `forget that` | Saved facts, with dates resolved in code. |
| `update from Oura` | Fetches again and says honestly whether anything new came in. |
| `how much protein is in a Chobani plain Greek yogurt?` / `200 g chicken, a cup of rice` | Looked up in USDA FoodData Central and summed by code (the same numbers whether you ask or log it); approximate when USDA has no match. |
| `My long run is Saturday. What should I eat and drink Friday and Saturday?` | A fueling plan computed by code from GSSI's ranges, your weight and your recent runs, with real foods from your log and when to eat them ("Fri dinner: your usual dal + rice"), a line about your week, and the articles' links. Caffeine is sized for you today ("about 110 mg"), with what you've had and your bedtime. |
| `I want to run a half marathon on Feb 15 2027` → answers → `yes` | A few questions, two at a time, then the plan before anything is saved; `what's today's session?`, `am I on track?` afterwards. |
| `my knee hurts when I run` | General guidance, when to see a physio, and an offer to plan around it (saved as a limit the planner enforces). |
| `what was my protein intake across the past 7 days?` / `which day this week was I lowest?` | Totals, averages and patterns over any range up to 90 days. |
| 🎤 a voice note: "had 2 idli and chai, slept badly, should I still run?" | Transcribed (gpt-transcribe; the audio is never kept), then handled like typed words: everything saved is read back by code with every number and time, plus "Tell me if I got anything wrong." An amount that seems off ("500 g of paneer") is asked about, not saved; a delete or plan change by voice always asks first. |
| `no, it was 2 eggs and a banana` | Fixes what was saved from your last message in one go: the entry ends as if you'd logged that, the rest stays, and today's protein is recomputed. If two entries could be meant, it asks which. |
| `write me a poem` | "I'm your coach, not a general assistant, so I'll skip that one…" (fixed line, no agent call). |

---

## Interfaces

### Module (`modules/base.py`)

```python
class Module(Protocol):
    name: str
    def setup_questions(self) -> list[str]: ...          # onboarding (M5)
    def tools(self) -> list: ...                          # LangChain tools the agent may call
    def context(self, user, day) -> str: ...              # a few lines for the agent's system message
    def nudges(self) -> list[NudgeSpec]: ...              # declared only; M4 sends them
    def score(self, user, day, now=None) -> ScoreComponent: ...   # deterministic share of the daily score
    def help_lines(self) -> list[str]: ...                # plain-language lines for /help
```

`ScoreComponent(name, fraction 0–1 or None, note, details, next)`: `None` means "no data, leave me out"
(the other components are re-weighted); `next` is a plain fact about what would still help today.

### HealthSource (`connectors/base.py`)

```python
class HealthSource(Protocol):
    def readiness(self, user, day) -> dict | None: ...    # {"score", "temperature_deviation"}
    def sleep(self, user, day) -> dict | None: ...        # the main sleep that ended on `day`
    def workouts(self, user, day) -> list[dict]: ...      # start, end, minutes, activity
    def activity(self, user, day) -> dict | None: ...     # steps, active calories
```

`OuraSource` and `ManualSource` implement it; `connectors/health.py` combines them and is the only thing
modules call. Oura fields are parsed only from responses saved in `fixtures/` (never invented).

### How to add a module

Say, a `sleep` module that coaches wind-down routines:

1. Create `modules/sleep/module.py` with a class that has the six methods above (copy
   `modules/nutrition/module.py` as a start). Keep its rules as plain functions in the same package,
   with their own tests.
2. Put its tools in `modules/sleep/tools.py`. Tools read who/when from the run config with
   `core.tools.turn(config)`, return short JSON for the model, and put any text you want sent exactly as
   built in the artifact `{"verbatim": text}`.
3. Register it in `modules/registry.py`: `"sleep": "modules.sleep.module:SleepModule"`.
4. Turn it on for a person: add `"sleep"` to their `user_settings.enabled_modules`.
5. To count it in the daily score, return a `ScoreComponent` from `score()` and give it a weight in
   `config/score.yaml` under the person's template.
6. Add its scenarios to `docs/scenarios.md` and a scripted and a live test to `tests/test_replay.py`
   (the coverage test fails until you do).

---

## Skills and the classifier

Every message is routed before the agent sees it. `core/classifier.py` asks a small model which of the
categories in `skills/*.md` fit (one or two, or "other"), using the message, the last few turns and any
question the coach is waiting on. The agent then gets only those skills' tools and guidance. A message
that fits nothing gets every tool and is saved to `unclassified_messages` for review.

A skill file is frontmatter plus guidance:

```markdown
---
name: fueling_hydration
description: Eating and drinking around a workout or race ...
examples: ["What's a good meal before my long run tomorrow, and how early should I have it?", ...]
tools: [fueling_plan, search_gssi, get_today, workouts]
rubric:                     # yes/no checks the evals grade every reply by
  - {check: "fueling_plan and search_gssi were called", by: code, id: tools_called, all: [fueling_plan, search_gssi]}
  - {check: "Its own line ties the answer to their day or recent training", by: judge}
---
- fueling_plan's text is sent to them as built ...
```

### How to add a category

1. Write `skills/<name>.md` with `name`, `description`, 2–3 `examples`, its `tools` (existing tool names;
   an unknown one fails at startup), its guidance and a 3–6 check `rubric`. Skills are read on every
   message, so the next message can already land there (`docs/demo/gear.md` is a ready example).
2. Label a few messages for it in `tests/data/classifier_set.jsonl` and run `python scripts/eval_classifier.py`
   (targets: 90% overall, 98% for logging).
3. Add 5–10 cases to `tests/data/eval_set.jsonl` and run `python scripts/run_evals.py --only <name>`.

## Outside knowledge over MCP

Two MCP servers run over stdio, each with only the environment variables `config/mcp.yaml` lists. A server
that's down, slow or broken never blocks a reply: the answer is marked approximate instead.

- **GSSI** (`mcp_servers/gssi/`, ours): `search_gssi` over a local Chroma index of 22 Sports Science Exchange
  articles. The coach writes [n] after a claim a passage states; one yes/no model call per marker checks it,
  and code adds the links. Next to a code-built fueling plan the coach's line has no markers: the plan's
  Amounts line credits every range it used. The article text is never in this repo.
- **USDA FoodData Central** (`vendor/usda-mcp`, FelipeAdachi/mcp-food-data-central pinned at 47addeb): the
  model only reads "200 g chicken and a cup of rice" into items and amounts; code looks each one up, turns
  the amount into grams and sums.

```bash
python scripts/ingest_gssi.py         # re-ingest GSSI: reads docs/gssi_sources.txt, uses pages saved in data/gssi_raw/
                                      # (gssiweb.org is never fetched: save new pages from a browser); unchanged text is skipped
bash scripts/install_usda_mcp.sh      # install the USDA server: exact commit, dependencies from its uv.lock
                                      # (uv sync --locked, or pip --require-hashes from a requirements file made from uv.lock)
```

## Goal programs

`modules/goals` turns a goal into a dated plan; code makes the plan, the model only words it.

- **Templates** (`programs/library/*.yaml`) are data: disciplines and session types, level variants with their
  weeks, placement rules ("no leg day the day before the long run"), caps. `programs/validate.py` checks every
  template and every generated plan against `config/program_safety.yaml`: weekly load at most +25% over the
  best of the 3 weeks before, the long session at most +25% over the longest in 30 days, a rest day every week,
  a taper. Only a valid, `approved` template can make a plan.
- **The profile** comes from a few questions (two at a time) plus your data, which beats an answer. Injuries
  are structured limits (`config/movements.yaml`) that the generator and the workout planner both enforce.
- **Adjustments** run daily: a missed easy run is dropped, a missed long run moves, two misses repeat the week,
  and the plan is validated again after every change.

### How to add a program template

1. Copy `programs/library/half_marathon.yaml` to `programs/library/<name>.yaml`; set `matches` (the goal words
   that pick it), `event`, `asks_user`, the disciplines and each variant's weeks. Say in a comment where the
   numbers come from.
2. `pytest -q tests/test_program_validate.py`: every library template must pass the validator.
3. Keep `status: approved` only once you've checked it; `pending_review` templates never make a plan.
   `programs/examples/` shows non-running goals (an Ironman, a day hike) that are never offered.

## Models and what OpenAI keeps

`config/models.yaml` maps each job to a model (no model id appears in code; `tests/test_models.py` checks):

| Job | Model | Effort | What it does |
|---|---|---|---|
| classifier | gpt-6.1-terra | low | picks the skills for a message (100% on logging; about $0.0003 a message) |
| citation_check | gpt-6-luna | low | "does passage n state this claim?" |
| parse | gpt-6-luna | low | reads their words into fields: food items, check-in answers |
| agent | gpt-6.1-terra | medium | the coach's replies, with tools |
| structured | gpt-6.1-terra | low | writing: plan wording, meal ideas, recipes, direction rules |
| judge, template_draft | gpt-6.2-sol | low / medium | eval rubric checks; drafted templates (unused) |
| embeddings, transcribe | text-embedding-3-small, gpt-transcribe | | GSSI index; voice notes |

Every chat call uses OpenAI's **Responses API with `store: false`** (the gpt-6 models call tools only through the
Responses API; gpt-5 and gpt-5-mini shut down Dec 11, 2026). With `store: false` OpenAI keeps no response object to
continue from later (stored responses are otherwise kept 30 days): each request carries the conversation it needs,
and reasoning comes back encrypted and is passed back as it is. `previous_response_id` is not used. `store: false`
turns off stored responses only; for what OpenAI retains otherwise (e.g. abuse monitoring), quote OpenAI's current
API data-controls page on the trust page rather than this README. To switch a model later, change its job's
`model` / `params` in config/models.yaml; `python scripts/check_models.py` checks every job (a reply, the agent's
tool loop, structured output). Costs: `runs` records input, cached input, cache writes and output tokens per call,
priced from models.yaml (`scripts/show_runs.py`).

`python scripts/grade_kit.py` plays a fixed set of messages through two configurations (`grading_configs` in
models.yaml) and writes a hand-grading sheet with X / Y in random order to data/evals/ (gitignored: it holds real
messages); `--score <sheet>` prints the average grade per configuration.

## Evals

Every skill's rubric is graded on real replies: code checks where code can tell (numbers come from tools, the
right tools ran, links present, reply rules), a judge model (`config/models.yaml` job `judge`) for the rest,
each yes / no / n/a with a one-line reason.

```bash
python scripts/run_evals.py --trials 3 --publish    # every case 3 times: docs/evals/<date>.md (totals only)
python scripts/run_evals.py --only G-8 --trials 5   # one case or category
python scripts/run_evals.py --effort agent=low      # reasoning effort for one run
python scripts/calibrate_judge.py --score           # your marks vs the evals' answers, per check
python scripts/calibrate_judge.py --rejudge data/evals/<run>   # the judge again on the sheet's replies, reworded checks
```

The report gives, per category: routing accuracy, checks passed, trials fully passed, pass^3 (all three
passed), latency, tokens, cost and models. Your own questions are eval cases, but they never reach the repo:
per-case data stays in `data/evals/` (gitignored) and LangSmith, and a test fails if `docs/evals/` or any
tracked file has one of your messages. Rubric changes are logged with their reason in
`docs/evals/rubric_changes.md`.

---

## The daily score

`core/score.py` adds four components with weights from `config/score.yaml`. At moderate rigor:

| Component | Weight | Measures |
| --- | --- | --- |
| Training | 35 | The plan happened (minutes per part vs planned). Rest days are inferred: a day without a workout is full credit within your weekly rest days, or when readiness was low or a saved fact (travel, sick) covers it. |
| Nutrition | 30 | Protein vs target, calories within ±10% (never rewards eating far too little), meals logged. |
| Recovery | 20 | What you control: time in bed vs target, bedtime vs your usual, and taking it easy on a low-readiness day. Low readiness or a restless night alone never lowers it. |
| Movement | 15 | Steps vs 8,000. |

A component with no data (no wearable, no steps) is left out and the rest re-weighted, never scored 0.
The score is final at 21:00 and never changes after that. "How's my day" compares it to your own average:
"74 so far, up from your 68 average". There are no streaks and no comparisons to anyone else.

---

## Setup

Python 3.11+.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

`.env` in the repo root (never committed, never logged):

```
OPENAI_API_KEY=
OURA_CLIENT_ID=
OURA_CLIENT_SECRET=
OURA_ACCESS_TOKEN=
OURA_REFRESH_TOKEN=
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
GCAL_ICAL_URL=        # Google Calendar > Settings > "Secret address in iCal format"
USDA_API_KEY=         # api.data.gov key, for the USDA FoodData Central server
LANGSMITH_TRACING=    # optional: true sends traces (secrets redacted in code first)
LANGSMITH_API_KEY=
LANGSMITH_PROJECT=
OPENAI_MODEL=         # optional: overrides config/models.yaml for classifier, citation_check, parse, agent, structured
# M5, on the host (in its secret store, not a file):
COACH_SECRET_KEY=     # encrypts stored tokens and calendar links; locally data/secret.key is made instead
PUBLIC_URL=           # https://… of the host: Telegram then uses a webhook instead of polling
TELEGRAM_WEBHOOK_SECRET=  # any long random string; Telegram sends it with every webhook call
BACKUP_REMOTE=        # an rclone remote for the nightly backups, e.g. "backups:coach" (optional)
PORT=                 # the HTTP port (default 8080)
```

Oura refresh tokens are single-use: the `.env` pair only seeds the database for user 1, which then keeps
the current pair, encrypted, per user (`wearable_connections`). For Telegram, create a bot with
[@BotFather](https://t.me/BotFather), message it, and put your chat id (from
`https://api.telegram.org/bot<token>/getUpdates`) in `TELEGRAM_CHAT_ID`: that chat is user 1, the admin.

**Testers** join by invite only: `python scripts/invite.py --note "Alex"` prints a code; they send
`/start <code>` to the bot. Any other chat gets no reply at all.

## Run

```bash
python scripts/smoke_test.py         # pull 7 days of Oura into fixtures/ (gitignored), print a summary
python server.py                     # the always-on coach: Telegram + scheduled jobs + HTTP (oura_coach.db)
python server.py --fixtures          # same, on fixtures/ and demo.db (bot.py is the same command)
python scripts/invite.py --note "who"   # an invite code for a tester (--list shows them all)
python run.py --fixtures --at 07:00 --energy 4 --soreness 2      # one planner run in the terminal
python run.py --fixtures --at 07:00 --simulate-hard-yesterday --request "45 min HIIT" --choose yes
python log_food.py "2 eggs, toast and chai"                     # log food from the terminal
python scripts/show_runs.py --last 3 # the last LLM calls: prompt, input, output, tokens, cost, latency
python scripts/check_models.py       # one call per configured model
langgraph dev                        # LangGraph Studio on fixtures
```

### Live on the Mac, with a Cloudflare quick tunnel (before the host)

The Mac runs everything; only the Apple shortcuts need to reach it from outside, so only `POST /ingest/apple` is
exposed (and the static guide). `server.py` opens a second listener on `127.0.0.1:8081` (`config/public.yaml`
`ingest_only_port`) with POST /ingest/apple and GET /guide/apple; the tunnel points there. `/healthz` and everything
else stay on `127.0.0.1:8080`. Telegram
polls (no `PUBLIC_URL`), so nothing Telegram-side goes through the tunnel. `/status` is a Telegram command for the
admin only, never an HTTP route.

1. Back up and migrate: `cp oura_coach.db "oura_coach.manual-$(date +%Y%m%d-%H%M%S).db"`, then
   `.venv/bin/python -c "from core import db; db.init_db()"` (a migration step makes its own backup first and prints
   its path).
2. Start, kept awake (plugged in, lid open; `-s` holds off sleep on power, `-i` idle sleep; the screen may sleep):
   `caffeinate -i -s .venv/bin/python server.py`. Look for "server started (live; Telegram polling; MCP gssi up,
   usda up)" and "listening: 127.0.0.1:8081 (ingest only…)".
3. Tunnel, in a second terminal (cloudflared from its GitHub release; no account):
   `caffeinate -i -s ~/bin/cloudflared tunnel --url http://127.0.0.1:8081`. It prints
   `https://<words>.trycloudflare.com`. Put that in `config/public.yaml` `base_url` (read on every use, no restart).
   A new cloudflared run = a new URL = that one line again, and the shortcuts' address again (`/token` shows it).
4. Check: `/status` from the admin chat ("Coach day (every 15 min): last ran N min ago"); the terminal logs
   "coach day: N people checked; sent …" every 15 minutes; `python scripts/show_log.py` prints nudge_log (sent,
   held, dropped, with reasons) and ingest_log (saved, duplicate, refused, ping; counts only).
5. `curl -s -X POST <base_url>/ingest/apple -H "Authorization: Bearer <token>" -d '{"kind":"ping"}'` →
   `{"status": "ok", "detail": "token works"}` (logged, saves nothing); a wrong token → 401.

## Host setup

One process (`server.py`) on a small host with a persistent disk and a public HTTPS URL. It holds the
Telegram webhook, the scheduler (nightly backup at 03:30 Chicago time, weekly checkpoint prune) and the
GSSI and USDA MCP servers. The host (picked 2026-11-28) is an **AWS EC2 t3.small** in us-east-2 (Ohio) on the
free plan (credits for up to 6 months; about $20/mo after). Files: `deploy/aws/`.

> **Upgrade to the Paid plan before month 6.** The free plan ends 6 months after the account opens, or
> sooner if the credits run out, whichever comes first. AWS then closes the account. After that you have
> 90 days to upgrade and get the data back, and then the account and everything in it are deleted
> ([AWS Free Tier FAQs](https://aws.amazon.com/free/faqs/)). Put a calendar reminder for month 5 and upgrade
> in Billing → "Upgrade plan". Check the Credits page for the real end date.

### AWS, once

1. **Account and guardrails:** sign up (free plan), then Billing → Budgets → a $5 monthly budget with an email
   alert. Sign the DPA: it is part of the AWS Service Terms (AWS Artifact → Agreements shows it).
2. **Backup bucket:** S3 → Create bucket `oura-coach-backups-<something unique>` in us-east-2, Block all public
   access on, default encryption SSE-S3, a lifecycle rule that expires objects after 30 days.
3. **Instance role:** IAM → Policies → Create, paste `deploy/aws/iam-policy.json` with your account id and the
   bucket name filled in; IAM → Roles → Create (trusted entity EC2) with that policy; name it `oura-coach`.
4. **Secrets:** Systems Manager → Parameter Store → one **SecureString** per variable, named
   `/oura-coach/<NAME>`: every `.env` variable above, plus `COACH_SECRET_KEY` (the contents of `data/secret.key` on the Mac),
   `PUBLIC_URL=https://<domain>`, `TELEGRAM_WEBHOOK_SECRET` (a long random string),
   `LANGSMITH_TRACING=false`, and for backups `BACKUP_REMOTE=backups:<bucket>/nightly`,
   `RCLONE_CONFIG_BACKUPS_TYPE=s3`, `RCLONE_CONFIG_BACKUPS_PROVIDER=AWS`, `RCLONE_CONFIG_BACKUPS_ENV_AUTH=true`,
   `RCLONE_CONFIG_BACKUPS_REGION=us-east-2`. Standard parameters are free. Nothing is written to the disk:
   `load_secrets.sh` reads them into `/run` (memory) at every start.
5. **Instance:** EC2 → Launch: Ubuntu Server 24.04 LTS, **t3.small**, 20 GB gp3, the `oura-coach` role,
   a key pair for SSH, a security group with SSH (22) from your IP only and HTTP/HTTPS (80, 443) from
   anywhere. Advanced details → Credit specification: **Standard** (so burst credits never bill extra).
   Then Elastic IPs → Allocate → Associate with the instance.
6. **Domain:** HTTPS needs a host name, not a bare IP. Telegram webhooks need HTTPS, and so will the
   wearable sign-in callbacks in Part C. Two options:
   - **Your own domain (recommended, about $10–15 a year):** an A record pointing at the Elastic IP. The
     OAuth apps (Oura, Whoop, Google) register this URL, so a domain that stays the same saves
     re-registering them later.
   - **No domain:** `<ip-with-dashes>.sslip.io` (e.g. `3-15-22-41.sslip.io`) resolves to that IP, and Caddy
     gets a normal Let's Encrypt certificate for it. It depends on the free sslip.io DNS service staying
     up, and its shared domain may hit Let's Encrypt's rate limits. Fine for the dry run.
   The 2 GB swap file is added by `setup.sh`.
7. **Set up:** SSH in, then
   `DOMAIN=<domain> REPO=https://github.com/<you>/<repo>.git bash <(curl -fsSL <raw url of deploy/aws/setup.sh>)`
   (installs Python, Caddy for HTTPS, rclone, the AWS CLI, the code in `/opt/oura-coach`, the USDA server and
   the systemd unit; it starts nothing yet). When the repo is private, use a read-only deploy key instead.

Updates later: `sudo -u coach bash /opt/oura-coach/deploy/aws/update.sh && sudo systemctl restart oura-coach`
(the databases and `data/` are not in git, so a redeploy never touches them). Logs:
`journalctl -u oura-coach -f` (secrets are redacted in code before anything is logged).

**Secrets** go in the host's secret store: everything in `.env` above plus `COACH_SECRET_KEY`,
`PUBLIC_URL`, `TELEGRAM_WEBHOOK_SECRET` and (for backups off the host) `BACKUP_REMOTE` with rclone's own
`RCLONE_CONFIG_*` variables. Nothing secret is in the repo or the image.

**Moving from the Mac** (Oura refresh tokens are single-use, so two copies must never run):

1. Stop the bot on the Mac (and any launchd job that starts it).
2. `python scripts/move_to_host.py --copy-to ~/coach-move --host "<host name>"`: a consistent copy of
   `oura_coach.db` and `checkpoints.db`, and this Mac's copy is marked as moved, so `server.py` refuses
   to start here from now on.
3. Copy them and the index to the instance:
   `scp ~/coach-move/*.db ubuntu@<ip>:/tmp/ && rsync -a data/gssi_index ubuntu@<ip>:/tmp/`, then on the
   instance `sudo mv /tmp/*.db /opt/oura-coach/ && sudo mkdir -p /opt/oura-coach/data && sudo mv /tmp/gssi_index
   /opt/oura-coach/data/ && sudo chown -R coach:coach /opt/oura-coach`.
4. `COACH_SECRET_KEY` in Parameter Store must be the contents of `data/secret.key` (without it the host
   can't read the stored tokens; they would have to be connected again).
5. `sudo systemctl start oura-coach`, then `journalctl -u oura-coach -n 30`: "server started (live; Telegram
   webhook; MCP gssi up, usda up)". The tokenizer for the GSSI index ships in
   `mcp_servers/gssi/tiktoken_cache/`, so nothing is downloaded on first start.
6. Check: send `/status` from the admin chat (uptime, last Oura sync, next jobs, MCP up), then `/crash`
   (a forced error: an alert arrives in the same chat), then `sudo systemctl restart oura-coach` and
   `/status` again (uptime back to 0, nothing lost).

**Backups:** every night `core/maintenance.backup` copies both databases with SQLite's backup API into
`data/backups/<date>/` (newest 7 kept) and, with `BACKUP_REMOTE`, uploads them with `rclone` (newest 7 kept
there too; use an rclone `crypt` remote so the copy is encrypted).

### The encryption key: keep a second copy

Wearable tokens and calendar links are encrypted with `COACH_SECRET_KEY`. A backup is useless without it: every
person would have to connect again. Keep one copy in Parameter Store (the host reads it from there) and one in
your password manager, never in the repo, a chat or a log.

1. Copy it to the clipboard without printing it, from your Mac (AWS CLI signed in as you, not the instance):
   `aws ssm get-parameter --region us-east-2 --name /oura-coach/COACH_SECRET_KEY --with-decryption --query Parameter.Value --output text | pbcopy`
   (before the move, `pbcopy < data/secret.key` is the same key).
2. Paste it into a new password-manager entry "oura-coach COACH_SECRET_KEY", then clear the clipboard
   (`pbcopy < /dev/null`).
3. Check the copies are the same key by their fingerprint (12 characters, never the key):
   on the host `cd /opt/oura-coach && sudo -u coach bash -c 'set -a; . /run/oura-coach/env; .venv/bin/python scripts/restore.py --key-fingerprint'`;
   on the Mac, paste the password-manager copy:
   `read -s K && COACH_SECRET_KEY="$K" .venv/bin/python scripts/restore.py --key-fingerprint; unset K`.

### Restore

`scripts/restore.py` restores a night and checks it can run: integrity of both files, row counts, the pending
migration, every stored token and calendar link decrypts with this host's key, chats read back. Without
`--apply` it is a drill that never touches the live files. On the host:

```bash
cd /opt/oura-coach
run() { sudo -u coach bash -c "set -a; . /run/oura-coach/env; .venv/bin/python scripts/restore.py $*"; }
run --list                         # nights here and on BACKUP_REMOTE
run --remote 20261205-093000       # drill: download that night from S3, restore into a scratch folder, check
```

It ends with "Restorable." or "NOT restorable: …" (for example "2 of 2 stored secrets don't decrypt with this
key": the key in Parameter Store isn't the one the backup was made with; put the password-manager copy back).

A real restore (a broken disk, a bad migration, a new instance):

1. `sudo systemctl stop oura-coach` (the script refuses while it runs).
2. `run --remote <night> --apply`: the night is checked first, then copied over `oura_coach.db` and
   `checkpoints.db`; the files it replaced stay next to them as `*.before-restore-<time>.db`.
3. `sudo systemctl start oura-coach`, then `/status` from the admin chat.
4. Everything after that night is gone: food, chats and plans since 03:30. Oura data comes back on the next
   fetch. On a new instance, also restore `data/gssi_index` (rerun `scripts/ingest_gssi.py`) and the USDA
   server (`scripts/install_usda_mcp.sh`).

Do the drill once after setting up the host and after any change to the database schema.

## Tests

```bash
pytest -q                                              # everything, LLM stubbed (about 15 s)
RUN_LIVE_LLM=1 pytest -q -s tests/test_replay.py -k live           # every scenario against the real model
RUN_LIVE_LLM=1 LIVE_RUNS=3 pytest -q tests/test_replay.py -k live  # 3 runs each, with a pass-rate table
RUN_LIVE_LLM=1 pytest -q -s tests/test_voice.py -k live             # voice notes through the real transcriber
python scripts/eval_classifier.py                                   # routing accuracy on the labeled messages
python scripts/run_evals.py --trials 3                              # rubric evals (see Evals)
```

Voice tests send the synthetic notes in `tests/data/voice/` (made with macOS `say`, no one's real voice).

`docs/scenarios.md` is the eval set: real conversations, each with what must and must not happen. Every
scenario has a **scripted** test (preset model turns, so it checks the code around the model: tools,
database rows, reply rules) and a **live** test (the real model, so it checks the understanding).
★ scenarios must pass every live run; an LLM judge is used only for "did it answer what was asked".
Scripted tests use a fake classifier that reads the labeled set, so every scenario proves its skill offers
the tools it uses.

## Files

| Path | Purpose |
| --- | --- |
| `core/agent.py` | The LangGraph agent: ingest → greet / classify → agent ⇄ tools → respond |
| `core/classifier.py`, `core/skills.py`, `skills/` | Routing a message to its skills |
| `core/models.py`, `config/models.yaml` | Which model does which job, and its price |
| `core/mcp_tools.py`, `config/mcp.yaml`, `mcp_servers/` | MCP clients (persistent sessions, fallbacks), our GSSI server |
| `core/citations.py` | [n] markers checked against their passages, source lines, Telegram links |
| `core/coach.py` | Message in, reply out (no Telegram code, so it's tested offline) |
| `core/tools.py` | Core tools: remember, forget, list_memory, get_today, get_score, refresh_health |
| `core/reply_rules.py` | Length, plain words, no claims without the tool |
| `core/score.py` | The daily score: components, re-weighting, final after the cutoff, own average |
| `core/day.py` | Which day an event belongs to: a day starts when your main sleep starts |
| `core/memory.py`, `core/chat_sessions.py`, `core/users.py` | Saved facts, 15-minute sessions, people and their settings |
| `core/db.py` | SQLite (every user-owned row has `user_id`), backups before any migration |
| `core/timeparse.py` | "at 1", "8am", "Thu–Sat", "last Monday" → times and dates |
| `core/labels.py` | Plain labels, 12-hour times, workout phrases |
| `modules/training/` | Check-in parsing, the planner graph, policy rules, plan parts, activity merge, score |
| `modules/nutrition/` | Food logging and edits, USDA lookups, fueling plans, targets, meal ideas, score |
| `modules/goals/`, `programs/` | Goal programs: profile, feasibility, generator, adjustments, direction goals; templates and validator |
| `evals/`, `scripts/run_evals.py`, `scripts/calibrate_judge.py` | Rubric evals and judge calibration |
| `connectors/` | Oura client and parsers, manual workouts, calendar, the combined health view |
| `channels/base.py`, `channels/telegram.py` | The channel layer: the Channel protocol and `receive`; the Telegram adapter (`server.py` / `bot.py` run it) |
| `core/voice.py`, `core/changesets.py` | Voice notes (transcribe, then the normal path); change sets ("no, it's X" in one transaction) |
| `today.py` | One view of a day (Oura, calendar, food, activity, targets) shared by the planner and tools |
| `prompts/` | Prompt text: `agent`, `voice_note`, `classifier`, `plan`, `checkin`, `food`, `meal`, `recipe`, `citation_check`, `direction_rules` |
| `config/` | `models.yaml`, `voice.yaml`, `score.yaml`, `fueling.yaml`, `program_safety.yaml`, `movements.yaml`, `direction_rules.yaml`, `mcp.yaml`, `meals.yaml` |
| `docs/` | `scenarios.md` (scenario tests), `evals/` (eval reports, rubric changes), `demo.md`, plans, graph drawings |
| `tests/` | Unit tests, scripted + live replay scenarios (`test_replay.py`) |


## Devices and where each metric comes from

A person can use several devices (onboarding asks: Oura, Whoop, Apple Watch, Fitbit/Pixel, none). Each metric comes
from one source per day, by the priority in `config/sources.yaml` (their own choice per metric in chat, "use my Apple
Watch for sleep", overrides it). Workouts come from every source and are merged.

| Metric | Priority (first one they have) |
|---|---|
| Readiness score | Oura, Whoop (typed). Apple Watch has none: the daily question asks how they feel |
| Sleep, HRV, overnight resting HR | Oura; for sleep, Whoop's copy in Apple Health; then Apple Watch |
| Steps | Apple Watch, else Oura (one device, never summed) |
| Workouts | All, merged: overlapping by more than half the shorter one = one workout (known type, then heart rate + distance, then the longer recording) |

### Apple Watch payloads (POST /ingest/apple, `Authorization: Bearer <token>`)
Every value is a string; every sample is `{start, end, value, source}`, newest first, with no date filter.

```
{"kind": "morning", "sent_at": "...", "sleep": [...], "hrv": [...], "resting_hr": [...], "steps": [...]}
{"kind": "workout_ended", "workout_type": "run|strength|hiit|other", "sent_at": "...",
 "exercise_minutes": [...], "heart_rate": [...], "active_energy": [...], "distance": [...]}
{"kind": "ping"}      checks the token and the address: 200 {"status": "ok"}, logged, saves nothing
```

The adapter (`connectors/apple.py`) turns them into the neutral rows (`health_days`, `device_workouts`); nothing after it
knows they came from Shortcuts. Tester guide: `docs/apple_watch_setup.md` (served at `/guide/apple`).
