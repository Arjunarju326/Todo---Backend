"""Niva 3.0 (Jarvis) API views: runs, research, watches, decisions, nudges, connections, channels, voice, audit, transparency, export & delete."""

from __future__ import annotations

import secrets
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from api.niva.flags import all_flags_for_user
from api.niva.services.advisor.options import record_decision_outcome, run_advisor
from api.niva.services.audit.log import execute_undo, list_audit
from api.niva.services.autonomy.levels import get_autonomy_map, set_autonomy_map
from api.niva.services.channels.base import create_linking_code
from api.niva.services.channels.telegram import TelegramChannel
from api.niva.services.channels.voice import handle_voice_turn
from api.niva.services.channels.whatsapp import WhatsAppChannel
from api.niva.services.connectors import CONNECTOR_REGISTRY, import_bank_csv, new_pkce_pair, revoke_connection
from api.niva.services.memory.reflection import run_weekly_reflection
from api.niva.services.personalization import (
    delete_all_niva_data,
    explain_trace,
    export_all_niva_data,
    knowledge_profile,
)
from api.niva.services.proactive.policy import dispatch_proactive_nudges, record_nudge_feedback
from api.niva.services.research.pipeline import run_research
from api.niva.services.research.watch import research_watch_create
from api.niva.throttles import NivaChatThrottle, NivaSearchThrottle


class NivaRunDetailView(APIView):
    def get(self, request, run_id: int):
        from api.models import NivaAgentRun

        run = NivaAgentRun.objects.filter(user=request.user, id=run_id).first()
        if not run:
            return Response({"success": False, "error": "Run not found."}, status=status.HTTP_404_NOT_FOUND)
        steps = [
            {
                "index": s.index,
                "thoughtSummary": s.thought_summary,
                "tool": s.tool,
                "ok": s.ok,
                "resultDigest": s.result_digest,
                "elapsedMs": s.elapsed_ms,
            }
            for s in run.steps.all()
        ]
        return Response(
            {
                "success": True,
                "run": {
                    "id": run.id,
                    "goal": run.goal,
                    "status": run.status,
                    "stopReason": run.stop_reason,
                    "stepsTaken": run.steps_taken,
                    "writesTaken": run.writes_taken,
                    "tokensUsed": run.tokens_used,
                    "progressEvents": run.progress_events,
                    "steps": steps,
                },
            }
        )

    def delete(self, request, run_id: int):
        from api.models import NivaAgentRun

        run = NivaAgentRun.objects.filter(user=request.user, id=run_id).first()
        if not run:
            return Response({"success": False, "error": "Run not found."}, status=status.HTTP_404_NOT_FOUND)
        run.cancel_requested = True
        run.save(update_fields=["cancel_requested"])
        return Response({"success": True, "cancelled": True})


class NivaResearchReportsView(APIView):
    throttle_classes = [NivaSearchThrottle]

    def get(self, request):
        from api.models import NivaResearchReport

        rows = NivaResearchReport.objects.filter(user=request.user)[:20]
        return Response(
            {
                "success": True,
                "reports": [
                    {
                        "id": r.id,
                        "query": r.query,
                        "depth": r.depth,
                        "confidence": r.overall_confidence,
                        "sourcesCount": r.sources_count,
                        "createdAt": timezone.localtime(r.created_at).isoformat(),
                    }
                    for r in rows
                ],
            }
        )

    def post(self, request):
        q = str(request.data.get("query") or request.data.get("message") or "").strip()
        depth = str(request.data.get("depth") or "").strip()
        res = run_research(q, user=request.user, depth=depth)
        code = status.HTTP_201_CREATED if res.get("ok") else status.HTTP_400_BAD_REQUEST
        return Response({"success": bool(res.get("ok")), **res}, status=code)


class NivaResearchReportDetailView(APIView):
    def get(self, request, report_id: int):
        from api.models import NivaResearchReport

        r = NivaResearchReport.objects.filter(user=request.user, id=report_id).first()
        if not r:
            return Response({"success": False, "error": "Report not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(
            {
                "success": True,
                "report": {
                    "id": r.id,
                    "query": r.query,
                    "depth": r.depth,
                    "confidence": r.overall_confidence,
                    "sourcesCount": r.sources_count,
                    "sections": r.sections,
                    "markdown": r.markdown,
                    "sources": r.sources,
                    "createdAt": timezone.localtime(r.created_at).isoformat(),
                },
            }
        )


class NivaWatchesView(APIView):
    def get(self, request):
        from api.models import NivaWatch

        rows = NivaWatch.objects.filter(user=request.user, is_active=True)[:20]
        return Response(
            {
                "success": True,
                "watches": [
                    {
                        "id": w.id,
                        "topic": w.topic,
                        "frequency": w.frequency,
                        "lastDiff": w.last_diff_summary,
                        "lastCheckedAt": timezone.localtime(w.last_checked_at).isoformat() if w.last_checked_at else None,
                    }
                    for w in rows
                ],
            }
        )

    def post(self, request):
        topic = str(request.data.get("topic") or "").strip()
        freq = str(request.data.get("frequency") or "weekly")
        res = research_watch_create(
            user=request.user,
            message=topic,
            intent={"entities": {"topic": topic, "frequency": freq}},
        )
        return Response(
            {"success": bool(res.get("ok")), **res},
            status=status.HTTP_201_CREATED if res.get("ok") else status.HTTP_400_BAD_REQUEST,
        )

    def delete(self, request):
        from api.models import NivaWatch

        wid = request.data.get("id") or request.query_params.get("id")
        updated = NivaWatch.objects.filter(user=request.user, id=wid).update(is_active=False)
        if not updated:
            return Response({"success": False, "error": "Watch not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response({"success": True})


class NivaDecisionsView(APIView):
    def get(self, request):
        from api.models import NivaDecision

        rows = NivaDecision.objects.filter(user=request.user)[:20]
        return Response(
            {
                "success": True,
                "decisions": [
                    {
                        "id": d.id,
                        "question": d.question,
                        "type": d.decision_type,
                        "recommended": d.recommended_option_id,
                        "chosen": d.chosen_option_id,
                        "options": d.options,
                        "rationale": d.rationale,
                        "outcomeNotes": d.outcome_notes,
                    }
                    for d in rows
                ],
            }
        )

    def post(self, request):
        action = str(request.data.get("action") or "advise").lower()
        if action == "outcome":
            did = request.data.get("id") or request.data.get("decisionId")
            res = record_decision_outcome(
                request.user,
                int(did),
                chosen_option_id=str(request.data.get("chosenOptionId") or ""),
                outcome_notes=str(request.data.get("outcomeNotes") or ""),
            )
            return Response({"success": bool(res.get("ok")), **res})
        q = str(request.data.get("question") or request.data.get("message") or "").strip()
        res = run_advisor(q, user=request.user)
        return Response({"success": bool(res.get("ok")), **res})


class NivaNudgesView(APIView):
    def get(self, request):
        from api.models import NivaNudge

        if request.query_params.get("evaluate") in ("1", "true"):
            dispatch_proactive_nudges(request.user)
        rows = NivaNudge.objects.filter(user=request.user).exclude(status="suppressed")[:30]
        return Response(
            {
                "success": True,
                "nudges": [
                    {
                        "id": n.id,
                        "triggerId": n.trigger_id,
                        "category": n.category,
                        "priority": n.priority,
                        "title": n.title,
                        "body": n.body,
                        "status": n.status,
                        "createdAt": timezone.localtime(n.created_at).isoformat(),
                    }
                    for n in rows
                ],
            }
        )


class NivaNudgeFeedbackView(APIView):
    def post(self, request, nudge_id: int):
        action = str(request.data.get("action") or "helpful")
        res = record_nudge_feedback(request.user, nudge_id, action=action)
        return Response(
            {"success": bool(res.get("ok")), **res},
            status=status.HTTP_200_OK if res.get("ok") else status.HTTP_404_NOT_FOUND,
        )


class NivaConnectionsView(APIView):
    def get(self, request):
        items = [conn.health(request.user).__dict__ for conn in CONNECTOR_REGISTRY.values()]
        return Response({"success": True, "connections": items})


class NivaConnectionAuthorizeView(APIView):
    def post(self, request, provider: str):
        from api.models import NivaPendingAction

        conn = CONNECTOR_REGISTRY.get(provider)
        if not conn:
            return Response({"success": False, "error": "Unknown provider."}, status=status.HTTP_404_NOT_FOUND)
        mode = str(request.data.get("mode") or "read")
        verifier, challenge = new_pkce_pair()
        state = secrets.token_urlsafe(24)
        NivaPendingAction.objects.create(
            user=request.user,
            kind="oauth_state",
            payload={"provider": provider, "state": state, "verifier": verifier, "mode": mode},
        )
        try:
            url = conn.authorize_url(request.user, state, mode=mode, code_challenge=challenge)
        except TypeError:
            url = conn.authorize_url(request.user, state, mode=mode)
        return Response({"success": True, "authorizeUrl": url, "state": state})


class NivaConnectionCallbackView(APIView):
    def get(self, request, provider: str):
        from api.models import NivaPendingAction

        conn = CONNECTOR_REGISTRY.get(provider)
        if not conn:
            return Response({"success": False, "error": "Unknown provider."}, status=status.HTTP_404_NOT_FOUND)
        state = str(request.query_params.get("state") or "")
        code = str(request.query_params.get("code") or "")
        pa = None
        for cand in NivaPendingAction.objects.filter(user=request.user, kind="oauth_state").order_by("-created_at")[:10]:
            if (cand.payload or {}).get("state") == state and (cand.payload or {}).get("provider") == provider:
                pa = cand
                break
        if not pa or not code:
            return Response({"success": False, "error": "Invalid OAuth state or code."}, status=status.HTTP_400_BAD_REQUEST)
        verifier = str((pa.payload or {}).get("verifier") or "")
        mode = str((pa.payload or {}).get("mode") or "read")
        try:
            conn.handle_callback(request.user, code, code_verifier=verifier, mode=mode)
        except TypeError:
            conn.handle_callback(request.user, code, code_verifier=verifier)
        pa.delete()
        return Response({"success": True, "provider": provider, "connected": True})


class NivaConnectionDeleteView(APIView):
    def delete(self, request, provider: str):
        delete_data = str(request.query_params.get("deleteData") or request.data.get("deleteData") or "").lower() in (
            "1",
            "true",
            "yes",
        )
        res = revoke_connection(request.user, provider, delete_data=delete_data)
        return Response(res)


class NivaBankCsvImportView(APIView):
    def post(self, request):
        csv_text = str(request.data.get("csv") or "")
        if not csv_text.strip():
            return Response({"success": False, "error": "csv is required."}, status=status.HTTP_400_BAD_REQUEST)
        res = import_bank_csv(request.user, csv_text)
        return Response({"success": True, **res}, status=status.HTTP_201_CREATED)


def _telegram_enabled() -> bool:
    from api.niva.flags import flag

    return flag("NIVA_TELEGRAM") or flag("NIVA_CHANNELS")


class NivaChannelLinkView(APIView):
    def get(self, request):
        import os

        from api.niva.services.channels.base import channel_status

        username = os.getenv("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
        return Response(
            {
                "success": True,
                "telegram": {
                    **channel_status(request.user, "telegram"),
                    "enabled": _telegram_enabled(),
                    "botUsername": username,
                },
            }
        )

    def post(self, request):
        import os

        channel = str(request.data.get("channel") or "telegram").lower()
        if channel not in ("telegram", "whatsapp", "push"):
            return Response({"success": False, "error": "Unsupported channel."}, status=status.HTTP_400_BAD_REQUEST)
        code = create_linking_code(request.user, channel)
        out = {"success": True, "channel": channel, "code": code}
        username = os.getenv("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
        if channel == "telegram" and username:
            out["deepLink"] = f"https://t.me/{username}?start={code}"
        return Response(out)

    def delete(self, request):
        from api.niva.services.channels.base import unlink_channel

        channel = str(request.query_params.get("channel") or "telegram").lower()
        return Response({"success": True, "unlinked": unlink_channel(request.user, channel)})


def _process_telegram_update(update: dict) -> None:
    from django.db import close_old_connections

    try:
        TelegramChannel().process_update(update)
    except Exception:
        import logging

        logging.getLogger("niva.telegram").exception("telegram update failed")
    finally:
        close_old_connections()


class NivaTelegramWebhookView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        import threading

        from api.niva.flags import flag
        from api.niva.services.queue import claim_once

        ch = TelegramChannel()
        if not ch.verify_incoming(request):
            return Response({"ok": False}, status=status.HTTP_403_FORBIDDEN)
        if not _telegram_enabled():
            return Response({"ok": True})
        update = request.data if isinstance(request.data, dict) else {}
        try:
            update_id = int(update.get("update_id"))
        except (TypeError, ValueError):
            return Response({"ok": True})
        if not claim_once(f"tg:update:{update_id}", ttl=86400 * 2):
            return Response({"ok": True, "duplicate": True})

        from api.niva.tasks import telegram_update_task

        if flag("NIVA_QUEUE") and telegram_update_task is not None:
            try:
                telegram_update_task.apply_async(args=[update], queue="chat")
                return Response({"ok": True})
            except Exception:
                pass
        threading.Thread(target=_process_telegram_update, args=(update,), daemon=True).start()
        return Response({"ok": True})


class NivaTtsView(APIView):
    """POST {text} → audio/wav of Niva speaking that reply (cached, capped)."""

    throttle_classes = [NivaChatThrottle]

    def post(self, request):
        from django.http import HttpResponse

        from api.niva.services.tts import speak

        text = str(request.data.get("text") or "")[:6000]
        if not text.strip():
            return Response({"success": False, "error": "Nothing to speak."}, status=status.HTTP_400_BAD_REQUEST)
        res = speak(request.user, text, fmt="wav", channel="web")
        if not res.get("ok"):
            code = status.HTTP_429_TOO_MANY_REQUESTS if res.get("reason") == "cap" else status.HTTP_503_SERVICE_UNAVAILABLE
            if res.get("reason") == "disabled":
                code = status.HTTP_403_FORBIDDEN
            return Response(
                {"success": False, "reason": res.get("reason"), "error": res.get("user_message") or "Audio unavailable."},
                status=code,
            )
        resp = HttpResponse(res["audio"], content_type=res["mime"])
        resp["Cache-Control"] = "private, max-age=600"
        resp["X-Niva-Summarized"] = "1" if res.get("summarized") else "0"
        return resp


class NivaHealthView(APIView):
    """Public liveness; detailed checks only with ``Authorization: Bearer $NIVA_HEALTH_TOKEN``."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        import hmac
        import os

        token = os.getenv("NIVA_HEALTH_TOKEN", "").strip()
        got = (request.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
        if not token or not hmac.compare_digest(token, got):
            return Response({"ok": True})

        from django.db import connection

        from api.models import NivaFailedJob
        from api.niva.flags import ALL_FLAGS, flag
        from api.niva.services.queue import _redis_client

        checks: dict = {}
        try:
            with connection.cursor() as cur:
                cur.execute("SELECT 1")
            checks["database"] = True
        except Exception:
            checks["database"] = False
        checks["redis"] = _redis_client() is not None
        checks["deadLetters"] = NivaFailedJob.objects.filter(resolved=False).count()
        checks["telegramConfigured"] = bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip())
        checks["flags"] = {n: flag(n) for n in ALL_FLAGS}
        healthy = checks["database"]
        return Response({"ok": healthy, **checks}, status=200 if healthy else 503)


class NivaWhatsAppWebhookView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        ch = WhatsAppChannel()
        ok, challenge = ch.verify_challenge(request.query_params)
        if not ok:
            return Response({"ok": False}, status=status.HTTP_403_FORBIDDEN)
        return Response(challenge)

    def post(self, request):
        ch = WhatsAppChannel()
        if not ch.verify_incoming(request):
            return Response({"ok": False}, status=status.HTTP_403_FORBIDDEN)
        inbound = ch.parse_incoming(request)
        if not inbound:
            return Response({"ok": True})
        return Response(ch.handle_incoming(inbound))


class NivaVoiceTranscribeView(APIView):
    throttle_classes = [NivaChatThrottle]

    def post(self, request):
        transcript = str(request.data.get("transcript") or "")
        conf = request.data.get("confidence")
        try:
            conf_val = float(conf) if conf is not None else None
        except (TypeError, ValueError):
            conf_val = None
        res = handle_voice_turn(request.user, transcript=transcript, confidence=conf_val)
        return Response(
            {"success": bool(res.get("ok")), **res},
            status=status.HTTP_200_OK if res.get("ok") else status.HTTP_400_BAD_REQUEST,
        )


class NivaProfileKnowledgeView(APIView):
    def get(self, request):
        return Response({"success": True, **knowledge_profile(request.user)})


class NivaTraceExplainView(APIView):
    def get(self, request, trace_id: str):
        info = explain_trace(request.user, trace_id)
        if not info:
            return Response({"success": False, "error": "Trace not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response({"success": True, "trace": info})


class NivaAuditView(APIView):
    def get(self, request):
        return Response({"success": True, "items": list_audit(request.user)})


class NivaAuditUndoView(APIView):
    def post(self, request, audit_id: int | None = None):
        from api.niva.services.tools.audit_tools import audit_undo
        from api.niva.services.workflow import run_tool

        res = run_tool(
            "audit_undo",
            handler=audit_undo,
            user=request.user,
            message="Undo action",
            intent={
                "primary_intent": "audit.undo",
                "confirmed": True,
                "entities": {"audit_id": audit_id} if audit_id is not None else {},
            },
            args={"audit_id": audit_id} if audit_id is not None else {},
        )
        return Response(
            {"success": bool(res.get("ok")), **res},
            status=status.HTTP_200_OK if res.get("ok") else status.HTTP_400_BAD_REQUEST,
        )


class NivaExportDataView(APIView):
    def post(self, request):
        return Response({"success": True, "export": export_all_niva_data(request.user)})


class NivaAccountDeleteView(APIView):
    def post(self, request):
        if str(request.data.get("confirm") or "").lower() not in ("delete", "yes", "true"):
            return Response(
                {"success": False, "error": "Pass confirm='delete' to erase all Niva data."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        deleted = delete_all_niva_data(request.user)
        return Response({"success": True, "deleted": deleted})


class NivaAutonomyView(APIView):
    def get(self, request):
        return Response({"success": True, "autonomy": get_autonomy_map(request.user)})

    def patch(self, request):
        updated = set_autonomy_map(request.user, request.data if isinstance(request.data, dict) else {})
        return Response({"success": True, "autonomy": updated})


class NivaFlagsView(APIView):
    def get(self, request):
        return Response({"success": True, "flags": all_flags_for_user(request.user)})

    def patch(self, request):
        from api.models import NivaCompanionSettings

        obj, _ = NivaCompanionSettings.objects.get_or_create(user=request.user)
        cur = dict(obj.flags or {})
        for k, v in (request.data or {}).items():
            if str(k).startswith("NIVA_"):
                cur[str(k)] = bool(v)
        obj.flags = cur
        obj.save(update_fields=["flags", "updated_at"])
        return Response({"success": True, "flags": all_flags_for_user(request.user)})


class NivaReflectionView(APIView):
    def post(self, request):
        res = run_weekly_reflection(request.user)
        return Response({"success": True, **res})
