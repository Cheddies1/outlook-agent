from __future__ import annotations

from collections import defaultdict

from config import AppConfig
from heuristics import build_signals, truncate_body
from models import OutlookMessage, ThreadMessagePacket, ThreadPacket
from outlook_reader import OutlookIdentity, dedupe_strings, normalize_subject


def build_thread_packets(
    messages: list[OutlookMessage],
    identity: OutlookIdentity,
    config: AppConfig,
) -> list[ThreadPacket]:
    inbox_threads = {message.thread_key for message in messages if message.source_folder == "inbox"}
    grouped: dict[str, list[OutlookMessage]] = defaultdict(list)
    for message in messages:
        if message.thread_key in inbox_threads:
            grouped[message.thread_key].append(message)

    packets: list[ThreadPacket] = []
    context_message_limit = min(3, max(1, config.max_messages_per_thread))
    for thread_key, thread_messages in grouped.items():
        sorted_messages = sorted(thread_messages, key=lambda item: item.received_at)
        latest = sorted_messages[-1]
        participants = _participants(sorted_messages)
        selected_messages = sorted_messages[-context_message_limit:]
        packet_messages = [
            ThreadMessagePacket(
                timestamp=message.received_at.isoformat(),
                from_=message.sender_email or message.sender_name or "(Unknown sender)",
                to=message.to_recipients,
                cc=message.cc_recipients,
                is_unread=message.is_unread,
                body=truncate_body(message.body, config.max_body_chars_per_message),
            )
            for message in selected_messages
        ]
        signals = build_signals(sorted_messages, identity, config)
        subject = normalize_subject(latest.subject)
        packets.append(
            ThreadPacket(
                thread_id=thread_key,
                subject=latest.subject.strip() or subject,
                latest_timestamp=latest.received_at.isoformat(),
                participants=participants,
                unread_count=sum(1 for message in sorted_messages if message.is_unread),
                messages=packet_messages,
                signals=signals,
                latest_sender=latest.sender_email or latest.sender_name,
            )
        )

    packets = _dedupe_packets(packets)

    packets.sort(
        key=lambda packet: (
            packet.signals.direct_to_me,
            not packet.signals.cc_only,
            packet.signals.recent_activity,
            packet.latest_timestamp,
        ),
        reverse=True,
    )
    return packets[: config.max_threads_per_run]


def _participants(messages: list[OutlookMessage]) -> list[str]:
    values: list[str] = []
    for message in messages:
        if message.sender_email or message.sender_name:
            values.append(message.sender_email or message.sender_name or "")
        values.extend(message.to_recipients)
        values.extend(message.cc_recipients)
    return dedupe_strings(values)[:12]


def _dedupe_packets(packets: list[ThreadPacket]) -> list[ThreadPacket]:
    deduped: list[ThreadPacket] = []
    seen_thread_ids: set[str] = set()
    seen_fingerprints: set[str] = set()

    for packet in sorted(packets, key=lambda item: item.latest_timestamp, reverse=True):
        if packet.thread_id in seen_thread_ids:
            continue

        latest_body = packet.messages[-1].body if packet.messages else ""
        latest_sender = (packet.latest_sender or "").strip().lower()
        subject = normalize_subject(packet.subject)
        body_key = latest_body[:120].strip().lower()
        fingerprint = f"{subject}|{latest_sender}|{packet.latest_timestamp}|{body_key}"
        if fingerprint in seen_fingerprints:
            continue

        seen_thread_ids.add(packet.thread_id)
        seen_fingerprints.add(fingerprint)
        deduped.append(packet)

    return deduped
