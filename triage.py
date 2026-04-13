from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

from ai_runner import create_ai_runner
from config import AppConfig, load_config
from heuristics import apply_pre_ranking_override
from logging_setup import configure_logging
from models import RankedThread
from notifier import build_notification_decision, mark_notified, send_windows_notification
from outlook_reader import OutlookReader
from reporters import write_outputs
from state import StateStore
from thread_builder import build_thread_packets


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Local Outlook email triage agent.")
    parser.add_argument("--config", default="config.json", help="Path to config JSON file.")
    parser.add_argument("--scan", action="store_true", help="Read Outlook, rank threads, and write outputs.")
    parser.add_argument("--notify", action="store_true", help="Show a Windows notification if attention is required.")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging.")
    parser.add_argument(
        "--mode",
        choices=["normal", "backlog"],
        help="Select triage mode. Defaults to the configured default_mode.",
    )
    parser.add_argument(
        "--stub-gemini",
        action="store_true",
        help="Use deterministic local stub assessments instead of calling Gemini CLI.",
    )
    args = parser.parse_args()
    if not args.scan:
        parser.error("Use --scan to run triage.")
    return args


def main() -> int:
    try:
        args = parse_args()
        config = load_config(Path(args.config))
        config.set_mode(args.mode)
        if args.debug:
            config.log_level = "DEBUG"
            config.debug_stack_traces = True
        if args.stub_gemini:
            config.use_gemini_stub = True

        logger = configure_logging(config.log_dir, config.log_level, config.debug_stack_traces)
        runner = TriageRunner(config=config, logger=logger, notify=args.notify, project_root=Path.cwd())
        runner.run()
        return 0
    except Exception as exc:
        logger = logging.getLogger("outlook_agent_fallback")
        if not logger.handlers:
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
        logger.error("%s", exc, exc_info="--debug" in sys.argv)
        return 1


class TriageRunner:
    def __init__(self, config: AppConfig, logger: logging.Logger, notify: bool, project_root: Path) -> None:
        self.config = config
        self.logger = logger
        self.notify = notify
        self.project_root = project_root
        self.state = StateStore(config.state_db_path)
        self.outlook = OutlookReader(config)
        self.ai_runner = create_ai_runner(config, project_root)

    def run(self) -> None:
        now = datetime.now().astimezone()
        self.logger.info("Starting Outlook triage run in %s mode", self.config.current_mode)
        messages, identity = self.outlook.read_recent_messages()
        packets = build_thread_packets(messages, identity, self.config)
        self.logger.info("Built %d thread packets", len(packets))

        pre_ranked = {}
        ai_packets = []
        for packet in packets:
            override = apply_pre_ranking_override(
                thread_id=packet.thread_id,
                subject=packet.subject,
                signals=packet.signals,
            )
            if override is not None:
                pre_ranked[packet.thread_id] = override
            else:
                ai_packets.append(packet)

        assessments = {assessment.thread_id: assessment for assessment in pre_ranked.values()}
        for assessment in self.ai_runner.rank_threads(ai_packets):
            assessments[assessment.thread_id] = assessment

        ranked_threads: list[RankedThread] = []
        for packet in packets:
            assessment = assessments.get(packet.thread_id)
            if assessment is None:
                continue
            ranked_threads.append(RankedThread(packet=packet, assessment=assessment))

        ranked_threads.sort(key=lambda item: item.assessment.score, reverse=True)
        markdown_path, actions_path = write_outputs(ranked_threads, self.config)

        for item in ranked_threads:
            self.state.upsert_thread(
                thread_id=item.packet.thread_id,
                score=item.assessment.score,
                bucket=item.assessment.bucket,
                needs_eddie=item.assessment.needs_eddie,
                run_timestamp=now.isoformat(),
            )

        self.logger.info("Wrote %s and %s", markdown_path, actions_path)

        if self.notify:
            decision = build_notification_decision(ranked_threads, self.state, self.config, now)
            if decision.should_notify and decision.body and decision.notification_hash:
                send_windows_notification(self.config.notification_title, decision.body)
                mark_notified(ranked_threads, self.state, decision.notification_hash, now)
                self.logger.info("Notification sent: %s", decision.body)
            else:
                self.logger.info("No notification sent")
        self.logger.info("Finished Outlook triage run")


if __name__ == "__main__":
    sys.exit(main())
