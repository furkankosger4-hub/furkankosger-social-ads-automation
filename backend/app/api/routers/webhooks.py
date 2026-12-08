"""Gelen webhook'lar: Meta (yorum/DM), Telegram (onay butonları), Slack (etkileşimler).

Bu uç noktalar admin token ile DEĞİL, her platformun kendi imza/gizli anahtar mekanizmasıyla doğrulanır;
doğrulama başarısızsa gövde hiç işlenmez. Gizli anahtar yapılandırılmamışsa uç nokta 503 döner (fail-closed).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import parse_qs

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse

from app.agents.community.manager import IncomingInteraction
from app.api.deps import settings_dep
from app.core.config import Settings
from app.notifications.slack import SlackNotifier, verify_slack_signature
from app.notifications.telegram import TelegramNotifier
from app.runtime import Stack
from app.scheduling import jobs

log = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])
JobRunner = Callable[[str, Callable[[Stack], dict[str, Any]]], dict[str, Any]]
Dispatcher = Callable[[list[str], BackgroundTasks], str]


def job_runner_dep(settings: Annotated[Settings, Depends(settings_dep)]) -> JobRunner:
    return lambda name, body: jobs.run_job(name, body, settings=settings)


def dispatcher_dep(runner: Annotated[JobRunner, Depends(job_runner_dep)]) -> Dispatcher:
    """Yeni etkileşimleri Celery kuyruğuna atar; broker erişilemezse yanıt sonrası süreç içinde işler."""

    def dispatch(ids: list[str], background: BackgroundTasks) -> str:
        try:
            from app.scheduling.tasks import process_interaction

            for i in ids:
                process_interaction.apply_async(args=(i,), retry=False)
            return "queued"
        except Exception as exc:  # kombu OperationalError vb.: broker yok → kaybetmek yerine yerelde işle
            log.warning("Celery kuyruğuna atılamadı (%s); süreç içinde işlenecek.", exc)
            for i in ids:
                background.add_task(runner, "process_interaction",
                                    lambda st, i=i: jobs.process_interaction(st, i))
            return "inline"

    return dispatch


# --- Meta -----------------------------------------------------------------------------------
def verify_meta_signature(app_secret: str, body: bytes, header: str | None) -> bool:
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def _ts(value: Any) -> datetime:
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value / 1000 if value > 10**11 else value, UTC)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("+0000", "+00:00"))
        except ValueError:
            log.warning("Tanınmayan zaman damgası: %r; alınma anı kullanılıyor", value)
    return datetime.now(UTC)


def parse_meta_events(payload: dict[str, Any], settings: Settings) -> list[IncomingInteraction]:
    """Meta webhook gövdesini (Page feed, Instagram comments/mentions, Messenger/IG mesajları) normalleştirir.
    Markanın kendi yorum/mesajları (yankılar) atlanır. ⚠️ Alan adları Graph API v21 belgelerine göre;
    sandbox'ta doğrulanmalı."""
    own = {settings.meta_page_id, settings.meta_instagram_business_id} - {""}
    obj = payload.get("object")
    platform = "instagram" if obj == "instagram" else "facebook"
    out: list[IncomingInteraction] = []
    for entry in payload.get("entry") or []:
        for ch in entry.get("changes") or []:
            v = ch.get("value") or {}
            field = ch.get("field")
            if obj == "page" and field == "feed" and v.get("item") == "comment" and v.get("verb") == "add":
                author = v.get("from") or {}
                if author.get("id") in own or not v.get("message"):
                    continue
                out.append(IncomingInteraction(
                    platform="facebook", channel="comment", external_id=str(v["comment_id"]), text=v["message"],
                    received_at=_ts(v.get("created_time")), author_external_id=author.get("id"),
                    author_handle=author.get("name"), post_external_id=v.get("post_id"),
                    thread_external_id=v.get("parent_id") if v.get("parent_id") != v.get("post_id") else None,
                    raw=v))
            elif obj == "instagram" and field in ("comments", "live_comments") and v.get("id"):
                author = v.get("from") or {}
                if author.get("id") in own or not v.get("text"):
                    continue
                out.append(IncomingInteraction(
                    platform="instagram", channel="comment", external_id=str(v["id"]), text=v["text"],
                    received_at=_ts(entry.get("time")), author_external_id=author.get("id"),
                    author_handle=author.get("username"), post_external_id=(v.get("media") or {}).get("id"),
                    thread_external_id=v.get("parent_id"), raw=v))
            elif obj == "instagram" and field == "mentions" and v.get("comment_id"):
                out.append(IncomingInteraction(
                    platform="instagram", channel="mention", external_id=str(v["comment_id"]),
                    text=v.get("text") or "(bahsetme — metin için Graph API'den okunmalı)",
                    received_at=_ts(entry.get("time")), post_external_id=v.get("media_id"), raw=v))
        for m in entry.get("messaging") or []:
            msg = m.get("message") or {}
            sender = (m.get("sender") or {}).get("id")
            if msg.get("is_echo") or sender in own or not msg.get("mid"):
                continue
            text = msg.get("text") or ("(ek: " + ", ".join(a.get("type", "?") for a in msg.get("attachments", []))
                                       + ")" if msg.get("attachments") else "")
            if not text:
                continue
            out.append(IncomingInteraction(
                platform=platform, channel="dm", external_id=str(msg["mid"]), text=text,
                received_at=_ts(m.get("timestamp")), author_external_id=sender, thread_external_id=sender, raw=m))
    return out


@router.get("/meta", response_class=PlainTextResponse)
def meta_verify(settings: Annotated[Settings, Depends(settings_dep)],
                mode: Annotated[str, Query(alias="hub.mode")] = "",
                token: Annotated[str, Query(alias="hub.verify_token")] = "",
                challenge: Annotated[str, Query(alias="hub.challenge")] = "") -> str:
    expected = settings.meta_webhook_verify_token.get_secret_value()
    if not expected:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "META_WEBHOOK_VERIFY_TOKEN ayarlı değil")
    if mode != "subscribe" or not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Doğrulama başarısız")
    return challenge


@router.post("/meta")
async def meta_events(request: Request, background: BackgroundTasks,
                      settings: Annotated[Settings, Depends(settings_dep)],
                      runner: Annotated[JobRunner, Depends(job_runner_dep)],
                      dispatch: Annotated[Dispatcher, Depends(dispatcher_dep)]) -> dict[str, Any]:
    secret = settings.meta_app_secret.get_secret_value()
    if not secret:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "META_APP_SECRET ayarlı değil")
    body = await request.body()
    if not verify_meta_signature(secret, body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Geçersiz imza")
    try:
        events = parse_meta_events(json.loads(body), settings)
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Geçersiz gövde: {exc}") from exc

    def ingest(stack: Stack) -> dict[str, Any]:
        new = []
        for ev in events:
            row, is_new = stack.community.ingest(ev)
            if is_new:
                new.append(str(row.id))
        return {"new": new}

    res = await run_in_threadpool(runner, "webhook_meta_ingest", ingest)
    mode = dispatch(res["new"], background) if res["new"] else "none"
    return {"received": len(events), "new": len(res["new"]), "dispatch": mode}


# --- Telegram --------------------------------------------------------------------------------
@router.post("/telegram")
async def telegram_update(request: Request, settings: Annotated[Settings, Depends(settings_dep)],
                          runner: Annotated[JobRunner, Depends(job_runner_dep)]) -> dict[str, Any]:
    secret = settings.telegram_webhook_secret.get_secret_value()
    if not secret:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "TELEGRAM_WEBHOOK_SECRET ayarlı değil")
    got = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(got.encode(), secret.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Geçersiz gizli anahtar")
    update = json.loads(await request.body())

    def handle(stack: Stack) -> dict[str, Any]:
        tg = stack.notifications.notifiers.get("telegram")
        if not isinstance(tg, TelegramNotifier):
            return {"ok": False, "message": "Telegram yapılandırılmamış"}
        r = stack.bot.handle_telegram(update, tg)
        return {"ok": r.ok, "message": r.message}

    # Telegram 200 dışı yanıtlarda aynı güncellemeyi tekrar gönderir; iş sonucu gövdeye yazılır.
    return await run_in_threadpool(runner, "webhook_telegram", handle)


# --- Slack -----------------------------------------------------------------------------------
@router.post("/slack/interactions")
async def slack_interactions(request: Request, settings: Annotated[Settings, Depends(settings_dep)],
                             runner: Annotated[JobRunner, Depends(job_runner_dep)]) -> Any:
    secret = settings.slack_signing_secret.get_secret_value()
    if not secret:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "SLACK_SIGNING_SECRET ayarlı değil")
    body = await request.body()
    if not verify_slack_signature(secret, request.headers.get("X-Slack-Request-Timestamp", ""), body,
                                  request.headers.get("X-Slack-Signature", "")):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Geçersiz imza")
    try:
        payload = json.loads(parse_qs(body.decode())["payload"][0])
    except (KeyError, ValueError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "payload alanı yok") from exc

    def handle(stack: Stack) -> dict[str, Any]:
        sl = stack.notifications.notifiers.get("slack")
        if not isinstance(sl, SlackNotifier):
            return {"ok": False, "message": "Slack yapılandırılmamış"}
        r = stack.bot.handle_slack(payload, sl)
        return {"ok": r.ok, "message": r.message}

    res = await run_in_threadpool(runner, "webhook_slack", handle)
    if payload.get("type") == "view_submission":
        # Modal: hata varsa pencere açık kalır ve mesaj alanın altında gösterilir; başarıda kapanır.
        return {} if res["ok"] else {"response_action": "errors", "errors": {"payload": res["message"][:150]}}
    return {}


__all__ = ["parse_meta_events", "router", "verify_meta_signature"]
