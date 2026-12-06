"""The always-on coach: one process, one event loop.

    python server.py [--fixtures]

- Telegram: polling when PUBLIC_URL is not set (your Mac), a webhook at PUBLIC_URL/webhooks/telegram when it is
  (the host; Telegram checks TELEGRAM_WEBHOOK_SECRET on every call).
- A small HTTP app (Starlette on uvicorn, PORT, default 8080): /healthz, the Telegram webhook, POST /ingest/apple
  and /guide/apple. A second listener on 127.0.0.1 (config/public.yaml ingest_only_port, 8081) serves POST
  /ingest/apple and the static /guide/apple, nothing else: the Mac's Cloudflare quick tunnel points there.
- The 15-min coach-day job logs one line per run ("coach day: N people checked; sent …") and /status shows its
  last run.
- An AsyncIOScheduler on the same loop: the nightly backup and the weekly checkpoint prune. Jobs that message
  someone go through Coach.handle_event, so the message lands in their chat session.
- The GSSI and USDA MCP servers start with the process.
- Errors in handlers and jobs alert the admin (core/alerts.py: the type and where, at most one per kind per hour).

A database marked as moved to the host (scripts/move_to_host.py) refuses to start here, so two copies never
refresh the same single-use Oura token.
"""
import argparse
import asyncio
import json
import logging
import signal
import sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import uvicorn
from pathlib import Path
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from langgraph.checkpoint.sqlite import SqliteSaver
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route
from telegram import Update

from channels import telegram as tg
from channels.base import address_of
from core import alerts, apple, daily, db, maintenance, mcp_tools, nudges, post_workout, public, status, users
from core.coach import Coach
from core.config import CHECKPOINT_DB_PATH, DEMO_CHECKPOINT_DB_PATH, DEMO_DB_PATH, env, env_optional

ADMIN_TZ = ZoneInfo("America/Chicago")      # when the admin's nightly jobs run (their night)
log = logging.getLogger("oura-coach")


class MovedError(RuntimeError):
    pass


def check_not_moved() -> None:
    moved = db.get_meta("moved_to")
    if moved:
        raise MovedError(f"This database was moved to {moved}; this copy must not run (its Oura refresh token is "
                         "spent elsewhere). Use the host, or clear the mark with scripts/move_to_host.py --unmark.")


def web_app(application, webhook_secret: str | None, started: datetime, apple_ingest=None) -> Starlette:
    async def healthz(request: Request) -> Response:
        return JSONResponse({"ok": True, "up_since": started.isoformat(timespec="seconds")})

    async def telegram_webhook(request: Request) -> Response:
        if not webhook_secret or request.headers.get("X-Telegram-Bot-Api-Secret-Token") != webhook_secret:
            return Response(status_code=403)
        await application.update_queue.put(Update.de_json(await request.json(), application.bot))
        return Response(status_code=200)

    return Starlette(routes=[Route("/healthz", healthz), Route("/webhooks/telegram", telegram_webhook,
                                                               methods=["POST"]),
                             ingest_route(apple_ingest), guide_route()])


def guide_route() -> Route:
    async def apple_guide(request: Request) -> Response:
        """The Apple Watch tester guide (docs/apple_watch_setup.md), as plain text: static, no data."""
        guide = Path(__file__).parent / "docs" / "apple_watch_setup.md"
        return PlainTextResponse(guide.read_text())
    return Route(public.guide_path(), apple_guide)


def ingest_route(apple_ingest) -> Route:
    async def ingest_apple(request: Request) -> Response:
        if apple_ingest is None:
            return Response(status_code=404)
        code, body = await apple_ingest(request.headers.get("Authorization"), await request.body())
        return JSONResponse(body, status_code=code)
    return Route(public.INGEST_PATH, ingest_apple, methods=["POST"])


def ingest_only_app(apple_ingest) -> Starlette:
    """What the Mac's Cloudflare tunnel points at: POST /ingest/apple and the static guide, nothing else (every other
    path is a 404, so no admin route, webhook or health check is reachable through the tunnel)."""
    return Starlette(routes=[ingest_route(apple_ingest), guide_route()])


def apple_ingest(coach, channel, loop, use_fixtures: bool):
    """POST /ingest/apple: token, size and rate checks, then core/apple.ingest; a saved workout gets the post-workout
    message (through the limits). Every request is logged (ingest_log)."""
    async def handle(authorization: str | None, body: bytes, now: datetime | None = None) -> tuple[int, dict]:
        now = now or datetime.now(timezone.utc)
        if len(body) > apple.settings()["max_payload_kb"] * 1024:
            await asyncio.to_thread(db.log_ingest, None, None, None, "refused", "too large", now)
            return 413, {"status": "refused", "detail": "too large"}
        user_id = await asyncio.to_thread(apple.user_for, authorization)
        if user_id is None:
            await asyncio.to_thread(db.log_ingest, None, None, None, "refused", "bad token", now)
            return 401, {"status": "refused", "detail": "unknown token"}
        user = await asyncio.to_thread(users.get, user_id)
        now = now.astimezone(user.tz)
        if await asyncio.to_thread(apple.rate_limited, user, now):
            await asyncio.to_thread(db.log_ingest, user.id, None, None, "refused", "rate limit", now)
            return 429, {"status": "refused", "detail": "too many in the last hour"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            await asyncio.to_thread(db.log_ingest, user.id, None, None, "refused", "not JSON", now)
            return 400, {"status": "refused", "detail": "not JSON"}
        result = await asyncio.to_thread(apple.ingest, user, payload, now, use_fixtures)
        if result.get("workout"):
            def after():
                if not post_workout.first_time(user, result["workout"], now):
                    return                       # the same workout from another source already got it
                reply = post_workout.build(user, result["workout"], now, use_fixtures)
                address = address_of(user, channel.name)

                def deliver(r):
                    sent_id = asyncio.run_coroutine_threadsafe(channel.send(address, r.text, list(r.buttons) or None),
                                                               loop).result(timeout=30)
                    coach.handle_event(user, r.text, now)
                    if isinstance(sent_id, str):
                        db.set_platform_id(user.id, sent_id, r.text)
                if address:
                    nudges.send(user, "post_workout", reply, now, deliver)
            await asyncio.to_thread(after)
        code = 400 if result["status"] == "refused" else 200
        return code, {"status": result["status"], "detail": result.get("detail")}
    return handle


def coach_day(coach, channel, loop, use_fixtures: bool) -> None:
    """Every 15 min: for each person, what's due in their day (core/daily.py), each through the limits. Logs one line
    per run and records it for /status, so you can see the job is alive."""
    ids, sent = db.all_user_ids(), []
    for user_id in ids:
        user = users.get(user_id)
        address = address_of(user, channel.name)
        if not address:
            continue

        def deliver(reply, user=user, address=address):
            sent = asyncio.run_coroutine_threadsafe(channel.send(address, reply.text, list(reply.buttons) or None), loop)
            sent_id = sent.result(timeout=30)
            coach.handle_event(user, reply.text, datetime.now(user.tz))
            if isinstance(sent_id, str):             # its id on its messages row: a reply quoting it is known
                db.set_platform_id(user.id, sent_id, reply.text)
        try:
            sent += [f"user {user_id} {kind}" for kind in daily.tick(user, datetime.now(user.tz), deliver, use_fixtures)]
        except Exception as e:                  # one person's failure never stops the others
            log.error("coach day failed for user %d (%s)", user_id, type(e).__name__)
            alerts.exception(e, f"the coach day for user {user_id}")
    db.set_meta("coach_day_last", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    log.info("coach day: %d people checked; sent %s", len(ids), ", ".join(sent) or "nothing")


def schedule(scheduler: AsyncIOScheduler, checkpoints, day_job=None) -> None:
    async def run(name: str, func, *args):
        try:
            await asyncio.to_thread(func, *args)
        except Exception as e:
            log.error("job %s failed (%s)", name, type(e).__name__)
            await asyncio.to_thread(alerts.exception, e, f"the {name} job")

    def backup() -> None:
        result = maintenance.backup(None, checkpoints)
        if result["detail"] and result["detail"].startswith("upload failed"):
            alerts.alert("backup upload failed", result["detail"])

    scheduler.add_job(run, CronTrigger(hour=3, minute=30, timezone=ADMIN_TZ), args=["nightly backup", backup],
                      id="nightly backup", name="nightly backup")
    scheduler.add_job(run, CronTrigger(day_of_week="sun", hour=4, minute=0, timezone=ADMIN_TZ),
                      args=["checkpoint prune", maintenance.prune_checkpoints, checkpoints], id="checkpoint prune",
                      name="checkpoint prune")
    if day_job is not None:
        scheduler.add_job(run, CronTrigger(minute="*/15"), args=["coach day", day_job], id="coach day",
                          name="coach day")


async def serve(use_fixtures: bool) -> None:
    started = datetime.now(timezone.utc)
    if use_fixtures:
        db.set_db_path(DEMO_DB_PATH)
    db.init_db()
    check_not_moved()
    checkpoints = DEMO_CHECKPOINT_DB_PATH if use_fixtures else CHECKPOINT_DB_PATH
    conn = sqlite3.connect(checkpoints, check_same_thread=False)    # SqliteSaver locks around it
    coach = Coach(SqliteSaver(conn), use_fixtures=use_fixtures)
    public_url = env_optional("PUBLIC_URL")
    webhook_secret = env_optional("TELEGRAM_WEBHOOK_SECRET")
    if public_url and not webhook_secret:
        raise RuntimeError("PUBLIC_URL is set but TELEGRAM_WEBHOOK_SECRET is missing")

    scheduler = AsyncIOScheduler(timezone=timezone.utc)

    def status_text() -> str:
        return status.build(started, [(job.id, job.next_run_time) for job in scheduler.get_jobs()])

    application = tg.build_application(coach, status_text, webhook=bool(public_url))
    loop = asyncio.get_running_loop()
    admin = users.default()

    channel = tg.TelegramChannel(application.bot)

    def send_to_admin(text: str) -> None:       # called from worker threads
        address = address_of(admin, channel.name)
        if address:
            asyncio.run_coroutine_threadsafe(channel.send(address, text), loop)

    alerts.set_sender(send_to_admin)
    schedule(scheduler, checkpoints, lambda: coach_day(coach, channel, loop, use_fixtures))

    await application.initialize()
    await application.start()
    if public_url:
        await application.bot.set_webhook(f"{public_url.rstrip('/')}/webhooks/telegram", secret_token=webhook_secret,
                                          allowed_updates=Update.ALL_TYPES)
    else:
        await application.bot.delete_webhook()
        await application.updater.start_polling()
    scheduler.start()
    servers = await asyncio.to_thread(mcp_tools.warm)
    log.info("server started (%s; Telegram %s; MCP %s)", "fixtures / demo.db" if use_fixtures else "live",
             "webhook" if public_url else "polling", ", ".join(f"{k} {'up' if v else 'down'}" for k, v in servers.items()))

    host = "0.0.0.0" if public_url else "127.0.0.1"
    web = uvicorn.Server(uvicorn.Config(web_app(application, webhook_secret, started,
                                                apple_ingest(coach, channel, loop, use_fixtures)), host=host,
                                        port=int(env_optional("PORT") or 8080), log_level="warning"))
    web.install_signal_handlers = lambda: None          # we handle SIGTERM / SIGINT below
    # The Mac's tunnel target: only POST /ingest/apple, on 127.0.0.1 (config/public.yaml ingest_only_port).
    ingest_web = uvicorn.Server(uvicorn.Config(ingest_only_app(apple_ingest(coach, channel, loop, use_fixtures)),
                                               host="127.0.0.1", port=public.ingest_only_port(), log_level="warning"))
    ingest_web.install_signal_handlers = lambda: None
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    web_task = asyncio.create_task(web.serve())
    ingest_task = asyncio.create_task(ingest_web.serve())
    log.info("listening: 127.0.0.1:%d (ingest + guide only, for a tunnel); %s:%d (everything); shortcuts send to %s",
             public.ingest_only_port(), host, int(env_optional("PORT") or 8080), public.ingest_url() or
             "nowhere yet (set base_url in config/public.yaml)")
    try:
        await stop.wait()
    finally:
        log.info("stopping")
        web.should_exit = ingest_web.should_exit = True
        await web_task
        await ingest_task
        scheduler.shutdown(wait=False)
        if application.updater and application.updater.running:
            await application.updater.stop()
        await application.stop()
        await application.shutdown()
        mcp_tools.close()
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the always-on coach (Telegram + jobs + HTTP).")
    parser.add_argument("--fixtures", action="store_true",
                        help="use fixtures/ instead of live Oura and Calendar; writes to demo.db")
    args = parser.parse_args()
    tg.setup_logging()
    env("TELEGRAM_BOT_TOKEN")      # fail early with a clear message
    asyncio.run(serve(args.fixtures))


if __name__ == "__main__":
    main()
