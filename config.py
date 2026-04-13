from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


DEFAULT_CONFIG_PATH = Path("config.json")


@dataclass(slots=True)
class AppConfig:
    default_mode: str = "normal"
    current_mode: str = "normal"
    normal_scan_days_back: int = 14
    backlog_scan_days_back: int = 28
    normal_sent_scan_days_back: int = 7
    backlog_sent_scan_days_back: int = 14
    include_sent_context: bool = True
    inbox_folder_name: str = "Inbox"
    sent_folder_name: str = "Sent Items"
    user_emails: list[str] = field(default_factory=list)
    user_display_names: list[str] = field(default_factory=list)
    max_messages_per_thread: int = 8
    max_body_chars_per_message: int = 1200
    normal_max_threads_per_run: int = 60
    backlog_max_threads_per_run: int = 120
    normal_lookback_hours_for_today: int = 36
    backlog_lookback_hours_for_today: int = 72
    keyword_list: list[str] = field(
        default_factory=lambda: [
            "deadline",
            "urgent",
            "asap",
            "customer",
            "client",
            "contract",
            "renewal",
            "invoice",
            "payment",
            "decision",
            "approve",
            "approval",
            "blocked",
            "escalation",
            "security",
            "production",
            "incident",
            "launch",
            "board",
            "press",
            "legal",
        ]
    )
    newsletter_senders: list[str] = field(default_factory=list)
    ignored_subject_prefixes: list[str] = field(
        default_factory=lambda: ["newsletter", "digest", "notification", "weekly roundup"]
    )
    ai_provider: str = "gemini"
    gemini_command: str = "gemini"
    gemini_model: str | None = None
    gemini_timeout_seconds: int = 120
    gemini_batch_size: int = 12
    gemini_extract_json_array_fallback: bool = True
    use_gemini_stub: bool = False
    outputs_dir: Path = Path("outputs")
    temp_dir: Path = Path("data/tmp")
    state_db_path: Path = Path("data/state.sqlite")
    log_dir: Path = Path("logs")
    log_level: str = "INFO"
    debug_stack_traces: bool = False
    notification_title: str = "Outlook Triage"
    notification_cooldown_minutes: int = 30

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "AppConfig":
        default_mode = str(payload.get("default_mode", "normal")).strip().lower() or "normal"
        normal_scan_days_back = int(payload.get("normal_scan_days_back", payload.get("scan_days_back", 14)))
        normal_sent_scan_days_back = int(
            payload.get("normal_sent_scan_days_back", payload.get("sent_scan_days_back", 7))
        )
        normal_max_threads_per_run = int(
            payload.get("normal_max_threads_per_run", payload.get("max_threads_per_run", 60))
        )
        normal_lookback_hours_for_today = int(
            payload.get("normal_lookback_hours_for_today", payload.get("lookback_hours_for_today", 36))
        )
        return cls(
            default_mode=default_mode,
            current_mode=default_mode,
            normal_scan_days_back=normal_scan_days_back,
            backlog_scan_days_back=int(payload.get("backlog_scan_days_back", max(28, normal_scan_days_back))),
            normal_sent_scan_days_back=normal_sent_scan_days_back,
            backlog_sent_scan_days_back=int(
                payload.get("backlog_sent_scan_days_back", max(14, normal_sent_scan_days_back))
            ),
            include_sent_context=bool(payload.get("include_sent_context", True)),
            inbox_folder_name=str(payload.get("inbox_folder_name", "Inbox")),
            sent_folder_name=str(payload.get("sent_folder_name", "Sent Items")),
            user_emails=_as_string_list(payload.get("user_emails")),
            user_display_names=_as_string_list(payload.get("user_display_names")),
            max_messages_per_thread=int(payload.get("max_messages_per_thread", 8)),
            max_body_chars_per_message=int(payload.get("max_body_chars_per_message", 1200)),
            normal_max_threads_per_run=normal_max_threads_per_run,
            backlog_max_threads_per_run=int(
                payload.get("backlog_max_threads_per_run", max(120, normal_max_threads_per_run))
            ),
            normal_lookback_hours_for_today=normal_lookback_hours_for_today,
            backlog_lookback_hours_for_today=int(
                payload.get("backlog_lookback_hours_for_today", max(72, normal_lookback_hours_for_today))
            ),
            keyword_list=_as_string_list(payload.get("keyword_list"))
            or cls().keyword_list,
            newsletter_senders=_as_string_list(payload.get("newsletter_senders")),
            ignored_subject_prefixes=_as_string_list(payload.get("ignored_subject_prefixes"))
            or cls().ignored_subject_prefixes,
            ai_provider=str(payload.get("ai_provider", "gemini")).strip().lower() or "gemini",
            gemini_command=str(payload.get("gemini_command", "gemini")),
            gemini_model=(
                str(payload["gemini_model"]).strip()
                if payload.get("gemini_model") not in (None, "")
                else None
            ),
            gemini_timeout_seconds=int(payload.get("gemini_timeout_seconds", 120)),
            gemini_batch_size=max(1, int(payload.get("gemini_batch_size", 12))),
            gemini_extract_json_array_fallback=bool(
                payload.get("gemini_extract_json_array_fallback", True)
            ),
            use_gemini_stub=bool(payload.get("use_gemini_stub", False)),
            outputs_dir=Path(str(payload.get("outputs_dir", "outputs"))),
            temp_dir=Path(str(payload.get("temp_dir", "data/tmp"))),
            state_db_path=Path(str(payload.get("state_db_path", "data/state.sqlite"))),
            log_dir=Path(str(payload.get("log_dir", "logs"))),
            log_level=str(payload.get("log_level", "INFO")).upper(),
            debug_stack_traces=bool(payload.get("debug_stack_traces", False)),
            notification_title=str(payload.get("notification_title", "Outlook Triage")),
            notification_cooldown_minutes=int(payload.get("notification_cooldown_minutes", 30)),
        )

    def ensure_directories(self) -> None:
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.state_db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)

    def set_mode(self, mode: str | None) -> None:
        selected = (mode or self.default_mode).strip().lower()
        if selected not in {"normal", "backlog"}:
            raise ValueError(f"Unsupported triage mode: {selected}")
        self.current_mode = selected

    @property
    def scan_days_back(self) -> int:
        return (
            self.backlog_scan_days_back
            if self.current_mode == "backlog"
            else self.normal_scan_days_back
        )

    @property
    def sent_scan_days_back(self) -> int:
        return (
            self.backlog_sent_scan_days_back
            if self.current_mode == "backlog"
            else self.normal_sent_scan_days_back
        )

    @property
    def max_threads_per_run(self) -> int:
        return (
            self.backlog_max_threads_per_run
            if self.current_mode == "backlog"
            else self.normal_max_threads_per_run
        )

    @property
    def lookback_hours_for_today(self) -> int:
        return (
            self.backlog_lookback_hours_for_today
            if self.current_mode == "backlog"
            else self.normal_lookback_hours_for_today
        )


def _as_string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("Expected a list of strings in config.")
    return [str(item).strip() for item in value if str(item).strip()]


def load_config(path: Path | None = None) -> AppConfig:
    config_path = path or DEFAULT_CONFIG_PATH
    if not config_path.exists():
        raise FileNotFoundError(
            f"Config file not found: {config_path}. Copy config.example.json to config.json and update it."
        )

    with config_path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)

    config = AppConfig.from_dict(payload)
    config.ensure_directories()
    return config
