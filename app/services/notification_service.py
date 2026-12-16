"""
notification_service.py

Single entry point for all outbound LINE push notifications.
Flow:
  1. Look up the LINE userId for customer_code + tenant
  2. Use recipient.oa_token to get the exact channel_access_token they registered through
  3. Build the Flex message from templates
  4. Call LINE Push API
  5. Log the attempt (sent / failed / no_recipient)
"""

from typing import Optional
from datetime import datetime, timezone

import requests as http_requests

from app.logging_config import get_logger

log = get_logger("app.services.notification")

from app.repositories.recipient_repository import get_recipient
from app.repositories.delivery_log_repository import log_push
from app.repositories.token_repository import get_company_by_token, get_tokens_by_company
from app.services import message_templates as tmpl
from app.schemas.events_schema import (
    BaseEvent, EventType,
    WoStartedEvent, StopArrivedEvent, StopDeliveredEvent, StopFailedEvent,
    StopDepartedEvent, StopLoadStartEvent, StopLoadEndEvent,
    EtaSlippedEvent, StopProjectedMissEvent, StopStalledEvent,
)

LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"


# ─── Internal helpers ─────────────────────────────────────────────────────────

def _get_channel_token(company_id: str, oa_token: Optional[str] = None) -> Optional[str]:
    """
    Resolve the channel_access_token to use for push.
    If the recipient has an oa_token (registered via a specific OA webhook),
    use that OA's credentials directly.
    Falls back to the first registered OA for the company if oa_token is missing
    (e.g. recipients seeded via admin API without an oa_token).
    """
    if oa_token:
        row = get_company_by_token(oa_token)
        if row and row.company_id == company_id:
            return row.channel_access_token
        # oa_token exists but doesn't match this company — fall through to default
        log.warning(
            "oa_token mismatch, falling back to default OA | oa_token=%s… company=%s",
            oa_token[:10], company_id,
        )

    # Fallback: use first OA registered for this company
    rows = get_tokens_by_company(company_id)
    if not rows:
        return None
    return rows[0].channel_access_token


def _push_line(line_user_id: str, message: dict, channel_access_token: str) -> None:
    resp = http_requests.post(
        LINE_PUSH_URL,
        headers={
            "Authorization": f"Bearer {channel_access_token}",
            "Content-Type": "application/json",
        },
        json={
            "to": line_user_id,
            "messages": [message],
        },
        timeout=10,
    )
    if resp.status_code != 200:
        # raise_for_status() drops LINE's error body — keep it, it says *why*.
        raise RuntimeError(f"LINE push {resp.status_code}: {resp.text[:300]}")


def _build_message(event: BaseEvent) -> Optional[dict]:
    dispatch = {
        EventType.WO_STARTED:          tmpl.wo_started,
        EventType.STOP_ARRIVED:        tmpl.stop_arrived,
        EventType.STOP_DELIVERED:      tmpl.stop_delivered,
        EventType.STOP_FAILED:         tmpl.stop_failed,
        EventType.STOP_DEPARTED:       tmpl.stop_departed,
        EventType.STOP_LOAD_START:     tmpl.stop_load_start,
        EventType.STOP_LOAD_END:       tmpl.stop_load_end,
        EventType.ETA_SLIPPED:         tmpl.eta_slipped,
        EventType.STOP_PROJECTED_MISS: tmpl.stop_projected_miss,
        EventType.STOP_STALLED:        tmpl.stop_stalled,
    }
    fn = dispatch.get(event.event_type)
    return fn(event) if fn else None


# ─── Public API ───────────────────────────────────────────────────────────────

def push_event(event: BaseEvent, customer_code: str) -> None:
    """
    Resolve recipient for customer_code under event.tenant_id, push message, log result.
    Uses recipient.oa_token to route the push via the correct OA.
    Silent events (stop.departed, load_start/end) are skipped with no log.
    Never raises — all failures are caught and logged.
    """
    company_id  = event.tenant_id
    event_type  = event.event_type
    occurred_at = event.occurred_at if isinstance(event.occurred_at, datetime) \
                  else datetime.now(timezone.utc)

    # Build message — None means silent event, nothing to do
    try:
        message = _build_message(event)
    except Exception:
        log.error(
            "build_message failed | company=%s event=%s trip=%s customer=%s",
            company_id, event_type, event.trip_id, customer_code,
            exc_info=True,
        )
        message = None

    if message is None:
        return  # silent event — no push, no log

    # Resolve recipient
    recipient = get_recipient(company_id, customer_code)
    if not recipient:
        log_push(
            company_id=company_id,
            trip_id=event.trip_id,
            event_type=event_type,
            customer_code=customer_code,
            occurred_at=occurred_at,
            status="no_recipient",
            error_detail="No opted-in LINE userId found for customer_code",
        )
        log.warning(
            "no_recipient | company=%s customer=%s event=%s trip=%s",
            company_id, customer_code, event_type, event.trip_id,
        )
        return

    line_user_id = recipient.line_user_id

    # Resolve channel token — use recipient's oa_token for correct OA routing
    channel_token = _get_channel_token(company_id, oa_token=recipient.oa_token)
    if not channel_token:
        log_push(
            company_id=company_id,
            trip_id=event.trip_id,
            event_type=event_type,
            customer_code=customer_code,
            occurred_at=occurred_at,
            status="failed",
            line_user_id=line_user_id,
            error_detail="No OA token registered for tenant",
        )
        log.error(
            "no_oa_token | company=%s event=%s trip=%s customer=%s user=%s",
            company_id, event_type, event.trip_id, customer_code, line_user_id,
        )
        return

    # Push
    try:
        _push_line(line_user_id, message, channel_token)
        log_push(
            company_id=company_id,
            trip_id=event.trip_id,
            event_type=event_type,
            customer_code=customer_code,
            occurred_at=occurred_at,
            status="sent",
            line_user_id=line_user_id,
        )
        log.info(
            "sent | company=%s user=%s event=%s trip=%s customer=%s oa=%s",
            company_id, line_user_id, event_type, event.trip_id, customer_code,
            recipient.oa_token,
        )

    except Exception as e:
        log.error(
            "push failed | company=%s user=%s event=%s trip=%s customer=%s err=%s",
            company_id, line_user_id, event_type, event.trip_id, customer_code, e,
            exc_info=True,
        )
        log_push(
            company_id=company_id,
            trip_id=event.trip_id,
            event_type=event_type,
            customer_code=customer_code,
            occurred_at=occurred_at,
            status="failed",
            line_user_id=line_user_id,
            error_detail=str(e),
        )
