from __future__ import annotations

import hashlib
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable

from config import AppConfig
from models import RankedThread
from state import StateStore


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
    top_sender = top_thread.packet.latest_sender or "Unknown sender"
    body = (
        f"{len(super_important)} super important, {len(important)} important. "
        f"Top: {top_sender} - {top_thread.packet.subject}"
    )
    notification_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()

    last_hash = state.get_meta("last_notification_hash")
    last_sent_raw = state.get_meta("last_notification_timestamp")
    if last_hash == notification_hash and last_sent_raw:
        last_sent = datetime.fromisoformat(last_sent_raw)
        if now - last_sent < timedelta(minutes=config.notification_cooldown_minutes):
            return NotificationDecision(False, body, notification_hash)

    return NotificationDecision(True, body, notification_hash)


def send_windows_notification(title: str, body: str) -> None:
    escaped_title = _escape_xml(title)
    escaped_body = _escape_xml(body)
    command = (
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null; "
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
        f"$xml.LoadXml(\"<toast><visual><binding template='ToastGeneric'><text>{escaped_title}</text><text>{escaped_body}</text></binding></visual></toast>\"); "
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml); "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('OutlookAgent').Show($toast)"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        check=False,
        capture_output=True,
        text=True,
    )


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


def _escape_xml(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )
