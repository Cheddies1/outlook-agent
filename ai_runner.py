from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from config import AppConfig
from models import ThreadAssessment, ThreadPacket


class AIRunner(ABC):
    @abstractmethod
    def rank_threads(self, packets: list[ThreadPacket]) -> list[ThreadAssessment]:
        raise NotImplementedError


def create_ai_runner(config: AppConfig, project_root: Path) -> AIRunner:
    provider = config.ai_provider.strip().lower()
    if provider == "gemini":
        from gemini_runner import GeminiRunner

        return GeminiRunner(config, project_root)
    raise ValueError(f"Unsupported ai_provider: {config.ai_provider}")
