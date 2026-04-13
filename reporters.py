from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from config import AppConfig
from models import RankedThread


SECTION_ORDER = [
    ("super_important", "Needs You Today"),
    ("important", "Needs You This Week"),
    ("delegate_or_batch", "Delegate Or Batch"),
    ("fyi_noise", "FYI / Noise"),
]


def write_outputs(ranked_threads: list[RankedThread], config: AppConfig) -> tuple[Path, Path]:
    markdown_path = config.outputs_dir / "email_brief.md"
    actions_path = config.outputs_dir / "email_actions.json"

    markdown_path.write_text(build_markdown(ranked_threads, config), encoding="utf-8")
    actions_path.write_text(build_actions_json(ranked_threads), encoding="utf-8")
    return markdown_path, actions_path


def build_markdown(ranked_threads: list[RankedThread], config: AppConfig) -> str:
    sections = _build_sections(ranked_threads, config)

    lines = [f"# Email Brief ({config.current_mode.title()} Mode)", ""]
    for title, items in sections:
        lines.append(f"## {title}")
        if not items:
            lines.append("")
            lines.append("_None._")
            lines.append("")
            continue
        lines.append("")
        for item in items:
            lines.append(f"- **{item.packet.subject}**")
            lines.append(f"  Score: {item.assessment.score}")
            lines.append(f"  Latest sender: {item.packet.latest_sender or '(Unknown sender)'}")
            lines.append(f"  Why: {item.assessment.why}")
            lines.append(f"  Recommended action: {item.assessment.recommended_action}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def build_actions_json(ranked_threads: list[RankedThread]) -> str:
    payload = [
        {
            "thread_id": item.packet.thread_id,
            "subject": item.packet.subject,
            "latest_timestamp": item.packet.latest_timestamp,
            "latest_sender": item.packet.latest_sender,
            "signals": item.packet.to_dict()["signals"],
            "assessment": {
                "score": item.assessment.score,
                "bucket": item.assessment.bucket,
                "needs_eddie": item.assessment.needs_eddie,
                "needs_reply": item.assessment.needs_reply,
                "why": item.assessment.why,
                "recommended_action": item.assessment.recommended_action,
                "confidence": item.assessment.confidence,
            },
        }
        for item in ranked_threads
    ]
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _build_sections(
    ranked_threads: list[RankedThread],
    config: AppConfig,
) -> list[tuple[str, list[RankedThread]]]:
    if config.current_mode != "backlog":
        return [
            (title, [item for item in ranked_threads if item.assessment.bucket == bucket])
            for bucket, title in SECTION_ORDER
        ]

    now = datetime.now().astimezone()
    needs_now: list[RankedThread] = []
    needs_review_soon: list[RankedThread] = []
    watchlist: list[RankedThread] = []
    delegate: list[RankedThread] = []
    noise: list[RankedThread] = []

    for item in ranked_threads:
        age = now - datetime.fromisoformat(item.packet.latest_timestamp)
        recent = age <= timedelta(days=3)
        moderately_recent = age <= timedelta(days=14)
        bucket = item.assessment.bucket

        if bucket == "super_important":
            needs_now.append(item)
        elif bucket == "important":
            if recent or item.assessment.score >= 80:
                needs_now.append(item)
            else:
                needs_review_soon.append(item)
        elif bucket == "delegate_or_batch":
            if moderately_recent and item.assessment.score >= 55:
                needs_review_soon.append(item)
            elif moderately_recent or item.assessment.score >= 40:
                watchlist.append(item)
            else:
                delegate.append(item)
        else:
            if moderately_recent and item.assessment.score >= 35:
                watchlist.append(item)
            else:
                noise.append(item)

    return [
        ("Needs You Now", needs_now),
        ("Needs Review Soon", needs_review_soon),
        ("Watchlist / Worth Awareness", watchlist),
        ("Delegate Or Batch", delegate),
        ("FYI / Noise", noise),
    ]
