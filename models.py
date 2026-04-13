from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any


@dataclass(slots=True)
class OutlookMessage:
    message_id: str
    thread_key: str
    conversation_id: str | None
    conversation_topic: str | None
    subject: str
    sender_name: str | None
    sender_email: str | None
    to_recipients: list[str]
    cc_recipients: list[str]
    received_at: datetime
    is_unread: bool
    body: str
    source_folder: str


@dataclass(slots=True)
class ThreadSignals:
    direct_to_me: bool
    cc_only: bool
    external_sender: bool
    keyword_hits: list[str]
    negative_keyword_hits: list[str]
    recent_activity: bool
    likely_reply_needed: bool
    obvious_noise: bool
    latest_message_unread: bool
    latest_sender_external: bool
    recent_back_and_forth: bool
    likely_automated: bool
    likely_marketing: bool
    likely_system_tool: bool
    large_recipient_count: bool
    recipient_count: int
    informational_only: bool
    latest_message_has_question: bool
    latest_message_mentions_deadline_or_approval: bool
    latest_message_direct_to_me: bool


@dataclass(slots=True)
class ThreadMessagePacket:
    timestamp: str
    from_: str
    to: list[str]
    cc: list[str]
    is_unread: bool
    body: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "from": self.from_,
            "to": self.to,
            "cc": self.cc,
            "is_unread": self.is_unread,
            "body": self.body,
        }


@dataclass(slots=True)
class ThreadPacket:
    thread_id: str
    subject: str
    latest_timestamp: str
    participants: list[str]
    unread_count: int
    messages: list[ThreadMessagePacket]
    signals: ThreadSignals
    latest_sender: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "thread_id": self.thread_id,
            "subject": self.subject,
            "latest_timestamp": self.latest_timestamp,
            "participants": self.participants,
            "unread_count": self.unread_count,
            "messages": [message.to_dict() for message in self.messages],
            "signals": asdict(self.signals),
        }


@dataclass(slots=True)
class ThreadAssessment:
    thread_id: str
    score: int
    bucket: str
    needs_eddie: bool
    needs_reply: bool
    why: str
    recommended_action: str
    confidence: float


@dataclass(slots=True)
class RankedThread:
    packet: ThreadPacket
    assessment: ThreadAssessment


@dataclass(slots=True)
class StateRecord:
    thread_id: str
    last_score: int | None
    last_bucket: str | None
    last_needs_eddie: int | None
    last_notified_hash: str | None
    last_run_timestamp: str | None
    updated_at: str | None


def build_fingerprint(payload: dict[str, Any]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
