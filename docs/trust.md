# What the coach stores, and where outside data comes from

This page is for testers. It lists what is kept about you, what leaves the coach, and the outside services it uses.

## What is stored about you
- Your onboarding answers: goal and race date, how much you train, days a week, session lengths, where you train,
  **your ZIP code** (only the ZIP: no street address or location history), work hours and days, wake and bed times,
  preferred training time, injuries or limits you mention, diet, which device you use, whether you want caffeine
  tips, and your consent.
- What you log (food, workouts), our chats, plans and daily scores.
- Data from a device you connect, read only (for example Oura). Nothing is written back to it.
- Apple Watch: only what your own iPhone shortcuts send (sleep stages, heart-rate variability, resting heart rate,
  steps, and each workout's exercise minutes, heart rate, active energy and distance). The coach never reads Apple
  Health itself; deleting the shortcuts stops it. Copies other apps write into Apple Health (for example Oura's) are
  dropped when the coach already reads that device directly. Your shortcut token can be replaced with /token, and
  /delete removes it.
- How you follow the plan (done, skipped or moved sessions, when you train, food log days, replies to my messages) to suggest changes. I always ask before changing your plan.
- `/delete` removes all of it. Nightly backups age out within 7 days on the server and 30 days off it.

## Outside services
| Service | What it's used for | What it receives | Terms |
|---|---|---|---|
| US National Weather Service API (api.weather.gov) | Weather for your ZIP: now and at your planned session (temperature, feels-like, rain chance, wind), and the time zone for your ZIP | The center point of your ZIP (a public map point, not your address). No account, no key | "Open data, free to use for any purpose" (weather.gov/documentation/services-web-api, checked 2026-12-02). Requests name the app; no tester details are sent |
| US Census Bureau ZIP Code Tabulation Areas gazetteer | The center point of each ZIP, stored with the coach (config/zip_centers.csv) | Nothing: it's a file we keep | Public domain (U.S. government work) |
| OpenAI | Writing replies, reading food and voice notes | Your messages and the facts a reply needs. Stored responses are off (store=false) | OpenAI API terms |
| USDA FoodData Central | Food nutrition numbers | The food names you log | Public domain |
| Oura (if you connect it) | Sleep, readiness, workouts, activity | Read-only access you grant | Oura API terms |
| Your iPhone shortcuts (if you use Apple Watch) | Sleep, HRV, resting heart rate, steps, workouts | Nothing: they send to the coach | Yours: you can delete them any time |

Weather is fetched at most once an hour per ZIP. If the weather service doesn't answer, the coach leaves the weather
out; it never guesses.
