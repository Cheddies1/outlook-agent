from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any

import pythoncom
import win32com.client

from config import AppConfig
from models import OutlookMessage


LOGGER = logging.getLogger("outlook_agent")

OL_FOLDER_INBOX = 6
OL_FOLDER_SENT = 5
SMTP_ADDRESS_TAG = "http://schemas.microsoft.com/mapi/proptag/0x39FE001E"


class OutlookReaderError(RuntimeError):
    pass


class OutlookIdentity:
    def __init__(self, emails: list[str], display_names: list[str]) -> None:
        self.emails = dedupe_strings(emails)
        self.display_names = dedupe_strings(display_names)


class OutlookReader:
    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def read_recent_messages(self) -> tuple[list[OutlookMessage], OutlookIdentity]:
        pythoncom.CoInitialize()
        try:
            application = win32com.client.gencache.EnsureDispatch("Outlook.Application")
            namespace = application.GetNamespace("MAPI")
            identity = self._resolve_identity(namespace)
            inbox_messages = self._read_folder(
                namespace.GetDefaultFolder(OL_FOLDER_INBOX),
                source_folder="inbox",
                days_back=self.config.scan_days_back,
            )
            sent_messages: list[OutlookMessage] = []
            if self.config.include_sent_context:
                sent_messages = self._read_folder(
                    namespace.GetDefaultFolder(OL_FOLDER_SENT),
                    source_folder="sent",
                    days_back=self.config.sent_scan_days_back,
                )
            return inbox_messages + sent_messages, identity
        except Exception as exc:
            raise OutlookReaderError(
                "Failed to read Outlook mail via COM. Confirm Classic Outlook is installed, running, and accessible."
            ) from exc
        finally:
            pythoncom.CoUninitialize()

    def _resolve_identity(self, namespace: Any) -> OutlookIdentity:
        emails = list(self.config.user_emails)
        display_names = list(self.config.user_display_names)
        try:
            current_user = namespace.CurrentUser
            name = str(getattr(current_user, "Name", "")).strip()
            if name:
                display_names.append(name)
            address_entry = getattr(current_user, "AddressEntry", None)
            if address_entry is not None:
                exchange_user = address_entry.GetExchangeUser()
                smtp = str(getattr(exchange_user, "PrimarySmtpAddress", "")).strip()
                if smtp:
                    emails.append(smtp)
        except Exception:
            LOGGER.debug("Unable to fully resolve Outlook current user identity", exc_info=True)
        return OutlookIdentity(emails=emails, display_names=display_names)

    def _read_folder(self, folder: Any, source_folder: str, days_back: int) -> list[OutlookMessage]:
        cutoff = datetime.now().astimezone() - timedelta(days=days_back)
        items = folder.Items
        items.Sort("[ReceivedTime]", True)
        restriction = f"[ReceivedTime] >= '{_format_outlook_datetime(cutoff)}'"
        try:
            collection = items.Restrict(restriction)
        except Exception:
            LOGGER.warning("Outlook Restrict failed for %s. Falling back to full scan.", source_folder)
            collection = items

        messages: list[OutlookMessage] = []
        for item in collection:
            message = self._to_message(item, source_folder=source_folder, cutoff=cutoff)
            if message is not None:
                messages.append(message)
        LOGGER.info("Read %d messages from %s", len(messages), source_folder)
        return messages

    def _to_message(
        self,
        item: Any,
        *,
        source_folder: str,
        cutoff: datetime,
    ) -> OutlookMessage | None:
        message_class = str(_get_attr(item, "MessageClass", "")).strip()
        if not message_class.startswith("IPM.Note"):
            return None

        received_at = _normalize_datetime(_get_attr(item, "ReceivedTime"))
        if received_at < cutoff:
            return None

        subject = str(_get_attr(item, "Subject", "")).strip() or "(No subject)"
        conversation_id = _string_or_none(_get_attr(item, "ConversationID"))
        conversation_topic = _string_or_none(_get_attr(item, "ConversationTopic"))
        thread_key = build_thread_key(subject, conversation_id, conversation_topic)
        sender_name = _string_or_none(_get_attr(item, "SenderName"))
        sender_email = _resolve_sender_email(item)
        to_recipients, cc_recipients = _parse_recipients(item)
        body = clean_body(str(_get_attr(item, "Body", "")))
        entry_id = _string_or_none(_get_attr(item, "EntryID")) or build_fallback_id(
            thread_key=thread_key,
            subject=subject,
            received_at=received_at,
        )

        return OutlookMessage(
            message_id=entry_id,
            thread_key=thread_key,
            conversation_id=conversation_id,
            conversation_topic=conversation_topic,
            subject=subject,
            sender_name=sender_name,
            sender_email=sender_email,
            to_recipients=to_recipients,
            cc_recipients=cc_recipients,
            received_at=received_at,
            is_unread=bool(_get_attr(item, "UnRead", False)),
            body=body,
            source_folder=source_folder,
        )


def build_thread_key(subject: str, conversation_id: str | None, conversation_topic: str | None) -> str:
    if conversation_id:
        return f"cid:{conversation_id}"
    topic = conversation_topic or subject
    normalized = normalize_subject(topic)
    return f"topic:{normalized}"


def clean_body(body: str) -> str:
    text = body.replace("\r\n", "\n")
    text = re.sub(r"(?im)^from:.*$", "", text)
    text = re.sub(r"(?im)^sent:.*$", "", text)
    text = re.sub(r"(?im)^to:.*$", "", text)
    text = re.sub(r"(?im)^cc:.*$", "", text)
    text = re.sub(r"(?im)^subject:.*$", "", text)
    text = re.sub(r"(?im)^>.*$", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_subject(subject: str) -> str:
    value = subject.strip().lower()
    value = re.sub(r"^((re|fw|fwd)\s*:\s*)+", "", value)
    value = re.sub(r"\s+", " ", value)
    return value or "(no subject)"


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


def build_fallback_id(thread_key: str, subject: str, received_at: datetime) -> str:
    return f"fallback:{thread_key}:{normalize_subject(subject)}:{received_at.isoformat()}"


def _resolve_sender_email(item: Any) -> str | None:
    sender_email = _string_or_none(_get_attr(item, "SenderEmailAddress"))
    if sender_email:
        return sender_email
    sender = _get_attr(item, "Sender")
    if sender is None:
        return None
    try:
        exchange_user = sender.GetExchangeUser()
        smtp = str(getattr(exchange_user, "PrimarySmtpAddress", "")).strip()
        if smtp:
            return smtp
    except Exception:
        pass
    try:
        prop_accessor = sender.PropertyAccessor
        smtp = str(prop_accessor.GetProperty(SMTP_ADDRESS_TAG)).strip()
        if smtp:
            return smtp
    except Exception:
        return None
    return None


def _parse_recipients(item: Any) -> tuple[list[str], list[str]]:
    to_recipients: list[str] = []
    cc_recipients: list[str] = []
    recipients = _get_attr(item, "Recipients")
    if recipients is not None:
        for recipient in recipients:
            entry = _recipient_label(recipient)
            if not entry:
                continue
            recipient_type = int(_get_attr(recipient, "Type", 0))
            if recipient_type == 2:
                cc_recipients.append(entry)
            else:
                to_recipients.append(entry)
        return dedupe_strings(to_recipients), dedupe_strings(cc_recipients)

    return (
        dedupe_strings(_split_recipients(str(_get_attr(item, "To", "")))),
        dedupe_strings(_split_recipients(str(_get_attr(item, "CC", "")))),
    )


def _recipient_label(recipient: Any) -> str | None:
    name = _string_or_none(_get_attr(recipient, "Name"))
    address = None
    address_entry = _get_attr(recipient, "AddressEntry")
    if address_entry is not None:
        try:
            exchange_user = address_entry.GetExchangeUser()
            smtp = str(getattr(exchange_user, "PrimarySmtpAddress", "")).strip()
            if smtp:
                address = smtp
        except Exception:
            address = None
    address = address or _string_or_none(_get_attr(recipient, "Address"))
    if address and name and address.lower() != name.lower():
        return f"{name} <{address}>"
    return address or name


def _split_recipients(value: str) -> list[str]:
    parts = [part.strip() for part in re.split(r"[;,]", value) if part.strip()]
    return parts


def _get_attr(item: Any, name: str, default: Any = None) -> Any:
    try:
        return getattr(item, name)
    except Exception:
        return default


def _string_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalize_datetime(value: Any) -> datetime:
    if not isinstance(value, datetime):
        raise OutlookReaderError(f"Unexpected Outlook datetime value: {value!r}")
    if value.tzinfo is None:
        return value.astimezone()
    return value


def _format_outlook_datetime(value: datetime) -> str:
    return value.astimezone().strftime("%m/%d/%Y %I:%M %p")
