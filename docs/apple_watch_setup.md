# Apple Watch: set up the coach's shortcuts (tester guide)

Five iPhone shortcuts send your Apple Health data to the coach: one each morning (sleep, heart rate, steps) and one
per workout type when a watch workout ends. Setup takes about 10 minutes. Only your own shortcuts send anything, and
you can stop by deleting them. `/delete` in the chat removes everything the coach has.

> Draft: the admin is testing these steps end to end; corrections will follow.

## 1. Join and pick Apple Watch
1. Open the invite link and tap **Start** in Telegram.
2. When the coach asks what you wear, tap **Apple Watch** (and anything else you use), then **Done**.

[screenshot: the device question with Apple Watch picked]

## 2. Get your token
The coach sends your token and the shortcut address right after you pick Apple Watch. You can also send **/token**
any time. Keep it private:
it lets your shortcuts send your data. If it ever leaks, tap **[New token]** and the old one stops working at once.

[screenshot: /token reply with the New token button]

## 3. Add the five shortcuts
Tap each iCloud link, then **Add Shortcut**. When a shortcut asks for your token and the address, paste the ones
/token showed you.

| Shortcut | What it sends |
|---|---|
| Coach Morning | Last night's sleep, heart-rate variability, resting heart rate, steps |
| Coach Run | A run you just finished |
| Coach Strength | A strength workout you just finished |
| Coach HIIT | A HIIT workout you just finished |
| Coach Other Workout | Any other workout you just finished |

[iCloud links: to come]
[screenshot: Add Shortcut, token prompt]

## 4. Run Coach Morning once
Open Shortcuts, tap **Coach Morning**, and tap **Allow** when it asks to read Health. This only happens once.

[screenshot: the Health permission prompt]

## 5. Create the six automations
In Shortcuts, go to **Automation → New Automation**. For each one, choose **Run Immediately** and turn **Notify When
Run** off.

| Automation | When | Runs |
|---|---|---|
| 1 | Sleep → **Waking Up** (or Alarm → **Is Stopped**) | Coach Morning |
| 2 | **Time of Day**: when you're usually up and about | Coach Morning (a catch-up if the first one couldn't read Health) |
| 3 | Apple Watch Workout → **Ends** → Outdoor Run, Indoor Run | Coach Run |
| 4 | Apple Watch Workout → **Ends** → Traditional Strength Training, Functional Strength Training | Coach Strength |
| 5 | Apple Watch Workout → **Ends** → High Intensity Interval Training | Coach HIIT |
| 6 | Apple Watch Workout → **Ends** → Walking, Hiking, Cycling, Yoga, Pilates, Core Training, Elliptical, Other | Coach Other Workout |

[screenshot: a workout automation]

## 6. Test it
Start a 1-minute workout on your watch and end it. Within a minute or two the coach should send a short note on what
to eat and drink next.

## If something doesn't work
- Your phone was locked in the morning: the coach asks how you slept instead and says "Open Health once after you wake
  so I can read last night." Opening Health once lets the catch-up automation read it.
- Sent twice: fine, the same data counts once.
- "unknown token": send /token and paste the token again.
- Up to 30 sends an hour are accepted.

## What is sent (for the curious)
Morning: `{"kind": "morning", "sent_at", "sleep": [...], "hrv": [...], "resting_hr": [...], "steps": [...]}`.
Workout: `{"kind": "workout_ended", "workout_type": "run|strength|hiit|other", "sent_at", "exercise_minutes": [...],
"heart_rate": [...], "active_energy": [...], "distance": [...]}`. Every sample is `{start, end, value, source}`.
