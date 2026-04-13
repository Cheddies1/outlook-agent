from __future__ import annotations

import re
from datetime import datetime, timedelta

from config import AppConfig
from models import OutlookMessage, ThreadAssessment, ThreadSignals
from outlook_reader import OutlookIdentity


AUTOMATED_SENDER_PATTERNS = [
    "noreply",
    "no-reply",
    "do-not-reply",
    "donotreply",
    "notifications",
    "notification",
    "digest",
    "newsletter",
    "mailer",
    "marketing",
    "campaign",
]

MARKETING_PATTERNS = [
    "newsletter",
    "webinar",
    "conference",
    "event",
    "register now",
    "missed you",
    "exclusive breakfast",
    "special offer",
    "case study",
    "unsubscribe",
]

SYSTEM_TOOL_PATTERNS = [
    "jira",
    "confluence",
    "metacompliance",
    "atlassian",
    "github",
    "service-now",
    "servicenow",
    "pagerduty",
    "slack",
]

NEGATIVE_SUBJECT_PATTERNS = [
    "digest",
    "newsletter",
    "weekly",
    "daily",
    "reminder",
    "invitation",
    "invite",
    "webinar",
    "conference",
    "event",
    "register now",
    "missed you",
    "exclusive breakfast",
    "special offer",
    "case study",
    "social",
]

INFORMATIONAL_PATTERNS = [
    "for your information",
    "fyi",
    "heads up",
    "just so you know",
    "for awareness",
    "status update",
]

ACTION_PATTERNS = [
    "please review",
    "please approve",
    "can you",
    "could you",
    "need your",
    "decision",
    "approve",
    "approval",
    "deadline",
    "by eod",
    "by tomorrow",
    "urgent",
    "asap",
]


def truncate_body(body: str, max_chars: int) -> str:
    compact = re.sub(r"\s+", " ", body).strip()
    if len(compact) <= max_chars:
        return compact
    return compact[: max_chars - 1].rstrip() + "…"


def build_signals(
    messages: list[OutlookMessage],
    identity: OutlookIdentity,
    config: AppConfig,
) -> ThreadSignals:
    latest = max(messages, key=lambda item: item.received_at)
    latest_direct_to_me = any(_matches_identity(recipient, identity) for recipient in latest.to_recipients)
    cc_only = (
        not latest_direct_to_me
        and any(_matches_identity(recipient, identity) for recipient in latest.cc_recipients)
    )
    external_sender = any(
        bool(message.sender_email)
        and not _is_internal_address(message.sender_email, identity.emails)
        for message in messages
    )
    keyword_hits = _keyword_hits(messages, config.keyword_list)
    negative_keyword_hits = _negative_keyword_hits(latest)
    recent_activity = latest.received_at >= datetime.now().astimezone() - timedelta(
        hours=config.lookback_hours_for_today
    )
    latest_message_has_question = _latest_message_has_question(latest)
    latest_message_mentions_deadline_or_approval = _latest_message_mentions_deadline_or_approval(latest)
    informational_only = _informational_only(latest)
    likely_reply_needed = _likely_reply_needed(
        latest,
        identity,
        latest_direct_to_me=latest_direct_to_me,
        latest_message_has_question=latest_message_has_question,
        latest_message_mentions_deadline_or_approval=latest_message_mentions_deadline_or_approval,
        informational_only=informational_only,
    )
    latest_sender_external = bool(latest.sender_email) and not _is_internal_address(
        latest.sender_email,
        identity.emails,
    )
    recipient_count = len(dedupe_strings(latest.to_recipients + latest.cc_recipients))
    large_recipient_count = recipient_count >= 8
    recent_back_and_forth = _recent_back_and_forth(messages)
    likely_automated = _likely_automated(latest)
    likely_marketing = _likely_marketing(latest)
    likely_system_tool = _likely_system_tool(latest)
    obvious_noise = _obvious_noise(
        latest=latest,
        latest_direct_to_me=latest_direct_to_me,
        likely_automated=likely_automated,
        likely_marketing=likely_marketing,
        likely_system_tool=likely_system_tool,
        large_recipient_count=large_recipient_count,
        informational_only=informational_only,
        recent_back_and_forth=recent_back_and_forth,
        config=config,
    )
    return ThreadSignals(
        direct_to_me=latest_direct_to_me,
        cc_only=cc_only,
        external_sender=external_sender,
        keyword_hits=keyword_hits,
        negative_keyword_hits=negative_keyword_hits,
        recent_activity=recent_activity,
        likely_reply_needed=likely_reply_needed,
        obvious_noise=obvious_noise,
        latest_message_unread=latest.is_unread,
        latest_sender_external=latest_sender_external,
        recent_back_and_forth=recent_back_and_forth,
        likely_automated=likely_automated,
        likely_marketing=likely_marketing,
        likely_system_tool=likely_system_tool,
        large_recipient_count=large_recipient_count,
        recipient_count=recipient_count,
        informational_only=informational_only,
        latest_message_has_question=latest_message_has_question,
        latest_message_mentions_deadline_or_approval=latest_message_mentions_deadline_or_approval,
        latest_message_direct_to_me=latest_direct_to_me,
    )


def apply_pre_ranking_override(
    thread_id: str,
    subject: str,
    signals: ThreadSignals,
) -> ThreadAssessment | None:
    if not signals.obvious_noise:
        return None

    why = "Low-signal thread with no clear Eddie action."
    if signals.likely_marketing:
        why = "Likely event/newsletter mail, not an action thread."
    elif signals.likely_system_tool:
        why = "Automated system/tool traffic with no clear Eddie action."
    elif signals.likely_automated:
        why = "Passive notification-style mail with no clear Eddie action."
    elif signals.large_recipient_count and not signals.direct_to_me:
        why = "Broad broadcast traffic where Eddie is not directly addressed."

    return ThreadAssessment(
        thread_id=thread_id,
        score=8,
        bucket="fyi_noise",
        needs_eddie=False,
        needs_reply=False,
        why=why,
        recommended_action="Ignore unless the thread becomes directly action-oriented.",
        confidence=0.95,
    )


def dedupe_strings(values: list[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for value in values:
        normalized = value.strip()
        if not normalized:
            continue
        key = normalized.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(normalized)
    return deduped


def _matches_identity(value: str, identity: OutlookIdentity) -> bool:
    normalized = value.lower()
    return any(email.lower() in normalized for email in identity.emails) or any(
        display.lower() in normalized for display in identity.display_names
    )


def _keyword_hits(messages: list[OutlookMessage], keywords: list[str]) -> list[str]:
    haystack = " ".join(
        [message.subject for message in messages] + [message.body for message in messages]
    ).lower()
    return [keyword for keyword in keywords if keyword.lower() in haystack]


def _negative_keyword_hits(latest: OutlookMessage) -> list[str]:
    haystack = f"{latest.subject} {latest.body}".lower()
    patterns = NEGATIVE_SUBJECT_PATTERNS + MARKETING_PATTERNS + SYSTEM_TOOL_PATTERNS
    return [pattern for pattern in patterns if pattern in haystack]


def _latest_message_has_question(latest: OutlookMessage) -> bool:
    body = latest.body.lower()
    return "?" in body or "can you" in body or "could you" in body or "would you" in body


def _latest_message_mentions_deadline_or_approval(latest: OutlookMessage) -> bool:
    haystack = f"{latest.subject} {latest.body}".lower()
    return any(pattern in haystack for pattern in ["deadline", "approve", "approval", "sign off", "by eod"])


def _likely_reply_needed(
    latest: OutlookMessage,
    identity: OutlookIdentity,
    *,
    latest_direct_to_me: bool,
    latest_message_has_question: bool,
    latest_message_mentions_deadline_or_approval: bool,
    informational_only: bool,
) -> bool:
    if latest.source_folder == "sent" or informational_only:
        return False
    if latest.is_unread and latest_direct_to_me:
        return True
    if latest_direct_to_me and (latest_message_has_question or latest_message_mentions_deadline_or_approval):
        return True
    body = latest.body.lower()
    return latest.source_folder == "inbox" and latest_direct_to_me and (
        "please review" in body or "need your" in body or "decision" in body
    )


def _obvious_noise(
    *,
    latest: OutlookMessage,
    latest_direct_to_me: bool,
    likely_automated: bool,
    likely_marketing: bool,
    likely_system_tool: bool,
    large_recipient_count: bool,
    informational_only: bool,
    recent_back_and_forth: bool,
    config: AppConfig,
) -> bool:
    subject = latest.subject.lower()
    if any(subject.startswith(prefix.lower()) for prefix in config.ignored_subject_prefixes):
        return True
    sender = (latest.sender_email or latest.sender_name or "").lower()
    if any(newsletter.lower() in sender for newsletter in config.newsletter_senders):
        return True
    if likely_marketing:
        return True
    if likely_automated and informational_only and not latest_direct_to_me:
        return True
    if likely_system_tool and not latest_direct_to_me and not recent_back_and_forth:
        return True
    if large_recipient_count and not latest_direct_to_me and informational_only:
        return True
    if len(subject) and "unsubscribe" in latest.body.lower():
        return True
    if latest.source_folder == "sent" and not latest.is_unread:
        return True
    return False


def _likely_automated(latest: OutlookMessage) -> bool:
    sender = f"{latest.sender_email or ''} {latest.sender_name or ''}".lower()
    subject = latest.subject.lower()
    return any(pattern in sender or pattern in subject for pattern in AUTOMATED_SENDER_PATTERNS)


def _likely_marketing(latest: OutlookMessage) -> bool:
    haystack = f"{latest.subject} {latest.body} {latest.sender_email or ''} {latest.sender_name or ''}".lower()
    return any(pattern in haystack for pattern in MARKETING_PATTERNS + NEGATIVE_SUBJECT_PATTERNS)


def _likely_system_tool(latest: OutlookMessage) -> bool:
    haystack = f"{latest.subject} {latest.body} {latest.sender_email or ''} {latest.sender_name or ''}".lower()
    return any(pattern in haystack for pattern in SYSTEM_TOOL_PATTERNS)


def _informational_only(latest: OutlookMessage) -> bool:
    body = latest.body.lower()
    subject = latest.subject.lower()
    if any(pattern in body or pattern in subject for pattern in INFORMATIONAL_PATTERNS):
        return True
    if "please do not reply" in body or "no action required" in body:
        return True
    return not any(pattern in body or pattern in subject for pattern in ACTION_PATTERNS) and "?" not in body


def _is_internal_address(address: str, my_addresses: list[str]) -> bool:
    domain = address.partition("@")[2].lower()
    my_domains = {candidate.partition("@")[2].lower() for candidate in my_addresses if "@" in candidate}
    if not domain or not my_domains:
        return False
    return domain in my_domains


def _recent_back_and_forth(messages: list[OutlookMessage]) -> bool:
    if len(messages) < 3:
        return False
    recent = sorted(messages, key=lambda item: item.received_at)[-3:]
    recent_senders = [message.sender_email or message.sender_name or "" for message in recent]
    distinct_senders = {sender.lower() for sender in recent_senders if sender}
    return len(distinct_senders) >= 2
