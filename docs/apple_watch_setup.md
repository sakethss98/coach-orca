# Apple Watch: set up the two shortcuts (tester guide)

You'll make two iPhone shortcuts that send your Apple Health data to the coach: one each morning (sleep, heart rate,
steps) and one after a workout. It takes about 10 minutes. Nothing else is read, and you can stop any time by
deleting the shortcuts. `/delete` in the chat removes everything the coach has.

> **Draft.** The build steps below are placeholders until the admin's tested steps are in (the Workouts sample type
> may be missing on some iOS versions; a heart-rate and active-energy fallback is being checked).

## 1. Get your token
1. In the coach chat, send **/token**.
2. Copy the token it shows. Keep it private: it lets your shortcut send your data. If it ever leaks, tap
   **[New token]**: the old one stops working at once.

[screenshot: /token reply with the New token button]

## 2. The morning shortcut
_Steps to come._ It finds last night's Sleep Analysis samples, Heart Rate Variability, Resting Heart Rate and Steps
since yesterday, and sends them as JSON:

```
POST https://<coach address>/ingest/apple
Authorization: Bearer <your token>
{"kind": "morning", "sent_at": "<now, ISO 8601>",
 "sleep": [{"start": "...", "end": "...", "value": "Core"}, ...],
 "hrv": [{"start": "...", "value": 52}, ...],
 "resting_hr": [{"start": "...", "value": 54}, ...],
 "steps": [{"start": "...", "end": "...", "value": 1200}, ...]}
```

Set every date in the shortcut to ISO 8601. Run it from an automation when your alarm stops (or at your wake time).
If your phone was locked and Health couldn't be read, the coach asks you how you slept instead and reminds you to open
Health once after you wake.

[screenshot: morning shortcut actions]
[screenshot: automation trigger]

## 3. The workout shortcut
_Steps to come._ After a workout it sends:

```
{"kind": "workout", "sent_at": "...",
 "workout": {"type": "Outdoor Run", "start": "...", "end": "...", "duration_min": 42, "active_kcal": 410,
             "distance_km": 6.8}}
```

The coach then sends a short note on what to eat and drink in the next hour.

[screenshot: workout shortcut actions]

## If something doesn't work
- Sent twice by mistake: fine, the same data is only counted once.
- "unknown token": send /token again and paste the token it shows.
- Up to 30 sends an hour are accepted.
