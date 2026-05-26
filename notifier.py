from __future__ import annotations

import hashlib
import logging
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable

from config import AppConfig
from models import RankedThread
from state import StateStore


LOGGER = logging.getLogger("outlook_agent")


@dataclass(slots=True)
class NotificationDecision:
    should_notify: bool
    body: str | None
    notification_hash: str | None


def build_notification_decision(
    ranked_threads: list[RankedThread],
    state: StateStore,
    config: AppConfig,
    now: datetime,
) -> NotificationDecision:
    super_important = [item for item in ranked_threads if item.assessment.bucket == "super_important"]
    important = [item for item in ranked_threads if item.assessment.bucket == "important"]
    if not super_important and not important:
        return NotificationDecision(False, None, None)

    top_thread = sorted(
        super_important + important,
        key=lambda item: item.assessment.score,
        reverse=True,
    )[0]
    top_sender = format_sender_for_notification(top_thread.packet.latest_sender)
    top_subject = _truncate_notification_subject(top_thread.packet.subject)
    top_label = f"{top_sender} - {top_subject}" if top_sender else top_subject
    body = f"{len(super_important)} super important, {len(important)} important. Top: {top_label}"
    notification_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()

    last_hash = state.get_meta("last_notification_hash")
    last_sent_raw = state.get_meta("last_notification_timestamp")
    if last_hash == notification_hash and last_sent_raw:
        last_sent = datetime.fromisoformat(last_sent_raw)
        if now - last_sent < timedelta(minutes=config.notification_cooldown_minutes):
            return NotificationDecision(False, body, notification_hash)

    return NotificationDecision(True, body, notification_hash)


def send_windows_notification(title: str, body: str) -> None:
    escaped_title = _escape_powershell_single_quoted(title)
    escaped_body = _escape_powershell_single_quoted(body)
    command = (
        "$module = Get-Module -ListAvailable -Name BurntToast; "
        "if (-not $module) { "
        "  Write-Error 'BurntToast module is not installed. Install it with: Install-Module -Name BurntToast -Force'; "
        "  exit 2 "
        "} "
        "Import-Module BurntToast -ErrorAction Stop; "
        f"New-BurntToastNotification -Text '{escaped_title}', '{escaped_body}'"
    )
    LOGGER.info("Using BurntToast transport for Windows notification")
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", command],
            check=False,
            capture_output=True,
            text=True,
        )
    except Exception as exc:
        LOGGER.warning("Windows notification transport failed: %s", exc)
        return

    stdout = (result.stdout or "").strip()
    stderr = (result.stderr or "").strip()
    if result.returncode != 0:
        if "BurntToast module is not installed" in stderr:
            LOGGER.warning(
                "Windows notification skipped because BurntToast is missing. "
                "Install it with: Install-Module -Name BurntToast -Force"
            )
        else:
            LOGGER.warning(
                "Windows notification command failed with exit code %d. stderr=%s",
                result.returncode,
                stderr or "(empty)",
            )
        LOGGER.warning(
            "Windows notification PowerShell stdout=%s stderr=%s",
            stdout or "(empty)",
            stderr or "(empty)",
        )
        return

    if stderr:
        LOGGER.debug("Windows notification stderr: %s", stderr)
    if stdout:
        LOGGER.debug("Windows notification stdout: %s", stdout)


def mark_notified(
    ranked_threads: Iterable[RankedThread],
    state: StateStore,
    notification_hash: str,
    now: datetime,
) -> None:
    for item in ranked_threads:
        if item.assessment.bucket not in {"super_important", "important"}:
            continue
        state.set_thread_notification_hash(item.packet.thread_id, notification_hash, now.isoformat())
    state.set_meta("last_notification_hash", notification_hash)
    state.set_meta("last_notification_timestamp", now.isoformat())


def _escape_powershell_single_quoted(value: str) -> str:
    return value.replace("'", "''")


def format_sender_for_notification(value: str | None) -> str | None:
    if value is None:
        return None

    candidate = value.strip()
    if not candidate:
        return None

    smtp_match = re.search(r"([A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,})", candidate, re.IGNORECASE)
    if smtp_match:
        return smtp_match.group(1)

    if _looks_like_exchange_dn(candidate):
        extracted = _extract_exchange_identifier(candidate)
        if extracted:
            return extracted
        return None

    if _looks_unhelpful_sender(candidate):
        return None

    return candidate


def _truncate_notification_subject(subject: str, limit: int = 90) -> str:
    clean = subject.strip()
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _looks_like_exchange_dn(value: str) -> bool:
    upper = value.upper()
    return upper.startswith("/O=") and "/CN=" in upper


def _extract_exchange_identifier(value: str) -> str | None:
    tail = value.rsplit("/", 1)[-1]
    tail = re.sub(r"^CN=", "", tail, flags=re.IGNORECASE)
    tail = tail.rsplit("-", 1)[-1].strip()
    tail = tail.replace("_", ".")
    tail = re.sub(r"[^A-Z0-9. ]", "", tail, flags=re.IGNORECASE).strip(" .")
    if not tail:
        return None

    if "." in tail:
        parts = [part for part in tail.split(".") if part]
        if len(parts) >= 2:
            return " ".join(part.capitalize() for part in parts[:2])
    if tail.isupper():
        return tail
    return tail


def _looks_unhelpful_sender(value: str) -> bool:
    lowered = value.lower()
    return lowered.startswith("/o=") or lowered in {"unknown sender", "unknown"}
