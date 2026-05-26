from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

from config import AppConfig
from models import ThreadAssessment, ThreadPacket, ThreadSignals


ALLOWED_BUCKETS = {"super_important", "important", "delegate_or_batch", "fyi_noise"}


LOGGER = logging.getLogger("outlook_agent")


def _get_hidden_subprocess_kwargs() -> dict[str, object]:
    if os.name != "nt":
        return {}

    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        "startupinfo": startupinfo,
    }


class GeminiRunnerError(RuntimeError):
    pass


class GeminiInvocationError(GeminiRunnerError):
    pass


class GeminiTransportParseError(GeminiRunnerError):
    pass


class GeminiPayloadError(GeminiRunnerError):
    pass


class GeminiEmptyPayloadError(GeminiRunnerError):
    pass


class GeminiSchemaValidationError(GeminiRunnerError):
    pass


class GeminiThreadMismatchError(GeminiRunnerError):
    pass


class GeminiRunner:
    def __init__(self, config: AppConfig, project_root: Path) -> None:
        self.config = config
        self.project_root = project_root

    def rank_threads(self, packets: list[ThreadPacket]) -> list[ThreadAssessment]:
        if not packets:
            return []
        if self.config.use_gemini_stub:
            LOGGER.info("Using Gemini stub mode for local pipeline testing")
            return self._stub_rank_threads(packets)

        all_assessments: list[ThreadAssessment] = []
        batches = list(_chunked(packets, self.config.gemini_batch_size))
        for index, batch in enumerate(batches, start=1):
            LOGGER.info(
                "Running Gemini batch %d/%d with %d thread packets",
                index,
                len(batches),
                len(batch),
            )
            all_assessments.extend(self._rank_batch(batch, batch_index=index, batch_count=len(batches)))
        return all_assessments

    def _rank_batch(
        self,
        packets: list[ThreadPacket],
        *,
        batch_index: int,
        batch_count: int,
    ) -> list[ThreadAssessment]:
        expected_thread_ids = {packet.thread_id for packet in packets}
        input_payload = {
            "input_thread_count": len(packets),
            "allowed_thread_ids": [packet.thread_id for packet in packets],
            "threads": [packet.to_dict() for packet in packets],
        }
        payload_json = json.dumps(
            input_payload,
            ensure_ascii=False,
            indent=2,
        )
        LOGGER.debug("Gemini input payload size: %d characters", len(payload_json))
        prompt = self._build_prompt(input_thread_count=len(packets), mode=self.config.current_mode)
        command = self._build_command(prompt)
        LOGGER.debug("Resolved Gemini command: %s", command[0])
        LOGGER.debug("Gemini payload handoff mode: stdin")

        try:
            result = subprocess.run(
                command,
                cwd=self.project_root,
                capture_output=True,
                input=payload_json,
                text=True,
                encoding="utf-8",
                timeout=self.config.gemini_timeout_seconds,
                check=False,
                **_get_hidden_subprocess_kwargs(),
            )
        except FileNotFoundError as exc:
            raise GeminiInvocationError(
                f"CLI invocation failure: Gemini CLI not found at '{self.config.gemini_command}'."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise GeminiInvocationError(
                "CLI invocation failure: "
                f"Gemini CLI timed out after {self.config.gemini_timeout_seconds} seconds "
                f"on batch {batch_index}/{batch_count} with {len(packets)} threads."
            ) from exc

        if result.returncode != 0:
            raise GeminiInvocationError(
                "CLI invocation failure: "
                f"Gemini CLI exited with code {result.returncode} on batch {batch_index}/{batch_count}. "
                f"stderr={result.stderr.strip() or '(empty)'}"
            )

        raw_stdout = result.stdout
        payload, output_shape = self._extract_payload(result.stdout)
        LOGGER.debug("Gemini output shape detected: %s", output_shape)
        assessments = self._validate_payload(payload)
        self._validate_thread_ids(
            assessments,
            expected_thread_ids,
            raw_stdout=raw_stdout,
            parsed_payload=payload,
        )
        return assessments

    def _build_prompt(self, *, input_thread_count: int, mode: str) -> str:
        return (
            "Return ONLY a JSON array of triage results. "
            "Do NOT include any prose. Do NOT include markdown. Do NOT include code fences. "
            "Do NOT include explanatory text before or after the JSON. "
            "The first character of the response must be [ and the last character must be ]. "
            "Any other output is invalid. "
            f"You are given exactly {input_thread_count} input thread objects. "
            f"You must return exactly {input_thread_count} output objects. "
            "For each input thread, produce exactly one output object. "
            "Never return an empty array. Never omit an input thread. "
            "Even if confidence is low, still return your best assessment for every input thread. "
            "If a thread appears low value, classify it as fyi_noise rather than omitting it. "
            f"Operating mode is {mode}. "
            "In normal mode, optimise for staying current and near-term action. "
            "In backlog mode, be slightly more inclusive and surface older threads that may still need Eddie's attention, review, ownership, or proactive follow-up. "
            "In backlog mode, use important or delegate_or_batch for forward-relevant older threads rather than dropping them, but keep obvious noise and automated junk down. "
            "The complete input JSON is provided on stdin. "
            "The input is not missing. Do not say the input is missing. "
            "Read the JSON object from stdin and use the threads array directly. "
            "The allowed_thread_ids array contains the only valid thread_id values you may return. "
            "Every returned thread_id must be copied exactly from allowed_thread_ids and from the matching input thread. "
            "Return output objects in the same order as the input threads array. "
            "threads[0] maps to output[0], threads[1] maps to output[1], and so on. "
            "Do not ask for file access. Do not request clarification. "
            "For every input thread, return exactly one output object. "
            "Copy the thread_id value exactly as provided. "
            "Do not rename, shorten, summarise, or transform thread_id. "
            "The thread_id must be byte-for-byte identical to the input value. "
            "If you cannot preserve the exact thread_id, the response is invalid. "
            "The number of output objects must equal the number of input threads. "
            "Each array item must match this schema exactly. "
            'Use fields: {"thread_id":"string","score":0,"bucket":"string","needs_eddie":true,'
            '"needs_reply":true,"why":"string","recommended_action":"string","confidence":0.0}. '
            'Allowed bucket values are: "super_important", "important", "delegate_or_batch", "fyi_noise". '
            "Never invent example IDs such as cid:12345 or cid:67890. "
            "Never invent placeholder IDs such as input_thread_1 or input_thread_2. "
            "Only use the real thread_id values present in allowed_thread_ids. "
            'Example one-in one-out pattern: [{"thread_id":"<copy exact thread_id from threads[0]>","score":12,'
            '"bucket":"fyi_noise","needs_eddie":false,"needs_reply":false,"why":"Low-value thread.",'
            '"recommended_action":"Ignore.","confidence":0.6}] '
            "In the real response, replace <copy exact thread_id from threads[0]> with the actual byte-for-byte input thread_id. "
            "Return exactly one JSON array."
        )

    def _build_command(self, prompt: str) -> list[str]:
        resolved = _resolve_cli_command(self.config.gemini_command, prefer_stdin=True)
        command = resolved
        if self.config.gemini_model:
            command.extend(["-m", self.config.gemini_model])
        command.extend(["-p", prompt, "--output-format", "json"])
        return command

    def _extract_payload(self, stdout: str) -> tuple[object, str]:
        raw_text = stdout.strip()
        if not raw_text:
            raise GeminiTransportParseError("Transport parsing failure: Gemini CLI returned empty stdout.")

        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise GeminiTransportParseError(
                "Transport parsing failure: stdout was not valid JSON or plain-text JSON."
            ) from exc

        if isinstance(parsed, list):
            return parsed, "raw_json_array"

        if not isinstance(parsed, dict):
            raise GeminiTransportParseError(
                f"Transport parsing failure: unsupported top-level JSON type {type(parsed).__name__}."
            )

        if "response" not in parsed:
            raise GeminiTransportParseError(
                "Transport parsing failure: JSON object did not include a 'response' field."
            )

        response = parsed["response"]
        if isinstance(response, list):
            return response, "json_object_response_array"
        if isinstance(response, str):
            response_text = response.strip()
            if not response_text:
                raise GeminiPayloadError("Payload JSON failure: 'response' field was an empty string.")
            try:
                payload, response_shape = self._extract_payload_from_response_string(response_text)
                return payload, response_shape
            except GeminiPayloadError:
                self._log_payload_debug(
                    output_shape="json_object_response_string",
                    response_text=response,
                )
                raise

        raise GeminiTransportParseError(
            "Transport parsing failure: 'response' field must be a JSON array or a JSON string."
        )

    def _extract_payload_from_response_string(self, response_text: str) -> tuple[object, str]:
        try:
            return json.loads(response_text), "json_object_response_string"
        except json.JSONDecodeError:
            pass

        stripped = response_text.strip()
        fenced = _strip_single_code_fence(stripped)
        if fenced is not None:
            try:
                return json.loads(fenced), "json_object_response_string_code_fence"
            except json.JSONDecodeError:
                stripped = fenced

        if self.config.gemini_extract_json_array_fallback:
            array_block = _extract_first_top_level_json_array(stripped)
            if array_block is not None:
                try:
                    return json.loads(array_block), "json_object_response_string_array_fallback"
                except json.JSONDecodeError:
                    pass

        raise GeminiPayloadError(
            "Payload JSON failure: 'response' field did not contain valid JSON."
        )

    def _log_payload_debug(self, *, output_shape: str, response_text: str) -> None:
        preview = response_text[:1000].replace("\r", "\\r").replace("\n", "\\n")
        LOGGER.debug("Gemini payload parse failure output shape: %s", output_shape)
        LOGGER.debug(
            "Gemini payload parse failure code fences detected: %s",
            _looks_like_code_fenced(response_text),
        )
        LOGGER.debug("Gemini payload parse failure response preview: %s", preview)

    def _validate_payload(self, payload: object) -> list[ThreadAssessment]:
        if not isinstance(payload, list):
            raise GeminiPayloadError("Payload JSON failure: extracted payload was not a JSON array.")
        if not payload:
            raise GeminiEmptyPayloadError(
                "Gemini returned an empty assessment array for non-empty input. "
                "This violates the one-result-per-thread contract."
            )

        assessments: list[ThreadAssessment] = []
        for item in payload:
            assessments.append(_validate_assessment(item))
        return assessments

    def _validate_thread_ids(
        self,
        assessments: list[ThreadAssessment],
        expected_thread_ids: set[str],
        *,
        raw_stdout: str,
        parsed_payload: object,
    ) -> None:
        returned_ids = {assessment.thread_id for assessment in assessments}
        if returned_ids != expected_thread_ids:
            missing = sorted(expected_thread_ids - returned_ids)
            extra = sorted(returned_ids - expected_thread_ids)
            self._log_thread_id_mismatch_debug(
                raw_stdout=raw_stdout,
                parsed_payload=parsed_payload,
                assessments=assessments,
                expected_thread_ids=expected_thread_ids,
            )
            raise GeminiThreadMismatchError(
                f"Thread ID mismatch: missing={missing or '[]'} extra={extra or '[]'}"
            )

    def _log_thread_id_mismatch_debug(
        self,
        *,
        raw_stdout: str,
        parsed_payload: object,
        assessments: list[ThreadAssessment],
        expected_thread_ids: set[str],
    ) -> None:
        stdout_preview = raw_stdout[:1500].replace("\r", "\\r").replace("\n", "\\n")
        LOGGER.debug("Gemini thread ID mismatch stdout preview: %s", stdout_preview)
        LOGGER.debug(
            "Gemini thread ID mismatch expected IDs: %s",
            sorted(expected_thread_ids),
        )
        LOGGER.debug(
            "Gemini thread ID mismatch returned IDs: %s",
            [assessment.thread_id for assessment in assessments],
        )
        LOGGER.debug(
            "Gemini thread ID mismatch diagnostics: %s",
            _diagnose_thread_id_mismatch(parsed_payload, expected_thread_ids),
        )

        if isinstance(parsed_payload, list):
            payload_preview = json.dumps(parsed_payload[:2], ensure_ascii=False)
            LOGGER.debug("Gemini thread ID mismatch payload preview: %s", payload_preview)

    def _stub_rank_threads(self, packets: list[ThreadPacket]) -> list[ThreadAssessment]:
        assessments: list[ThreadAssessment] = []
        for packet in packets:
            signals = packet.signals
            score = 10
            bucket = "fyi_noise"
            needs_eddie = False
            needs_reply = signals.likely_reply_needed
            strong_noise = (
                signals.obvious_noise
                or signals.likely_marketing
                or (
                    signals.likely_automated
                    and not signals.direct_to_me
                    and not signals.latest_message_mentions_deadline_or_approval
                )
                or (
                    signals.likely_system_tool
                    and not signals.direct_to_me
                    and not signals.recent_back_and_forth
                )
                or (
                    signals.large_recipient_count
                    and not signals.direct_to_me
                    and signals.informational_only
                )
            )
            strong_escalation = (
                signals.latest_sender_external
                and signals.keyword_hits
                and (
                    signals.latest_message_mentions_deadline_or_approval
                    or signals.likely_reply_needed
                )
            )
            direct_action_needed = signals.direct_to_me and (
                signals.likely_reply_needed
                or signals.latest_message_has_question
                or signals.latest_message_mentions_deadline_or_approval
            )

            if strong_noise:
                score = 5 if signals.likely_marketing else 8
                bucket = "fyi_noise"
                needs_eddie = False
                action = "Ignore unless the thread becomes directly action-oriented."
                why = _stub_noise_reason(signals)
            else:
                if signals.direct_to_me:
                    score += 22
                if signals.latest_message_unread:
                    score += 10
                if signals.latest_sender_external:
                    score += 12
                if signals.keyword_hits:
                    score += min(14, len(signals.keyword_hits) * 4)
                if signals.recent_back_and_forth:
                    score += 8
                if signals.likely_reply_needed:
                    score += 14
                if signals.latest_message_mentions_deadline_or_approval:
                    score += 14
                if signals.cc_only:
                    score -= 16
                if signals.informational_only:
                    score -= 12
                if not signals.direct_to_me and not strong_escalation:
                    score -= 14

                score = max(0, min(score, 100))

                if (signals.direct_to_me or strong_escalation) and (
                    signals.latest_sender_external
                    or signals.latest_message_mentions_deadline_or_approval
                    or len(signals.keyword_hits) >= 2
                ) and (signals.likely_reply_needed or signals.latest_message_mentions_deadline_or_approval):
                    bucket = "super_important"
                    needs_eddie = True
                    score = max(score, 82)
                    action = "Review immediately and decide whether to reply, unblock, or escalate."
                    why = _stub_super_important_reason(signals)
                elif direct_action_needed and not signals.likely_automated and not signals.likely_marketing:
                    bucket = "important"
                    needs_eddie = True
                    score = max(score, 60)
                    action = "Review the latest thread state and reply if Eddie is the owner."
                    why = _stub_important_reason(signals)
                elif (
                    signals.keyword_hits
                    or signals.recent_back_and_forth
                    or signals.latest_message_mentions_deadline_or_approval
                ):
                    bucket = "delegate_or_batch"
                    needs_eddie = False
                    score = max(score, 28)
                    action = "Batch later or delegate unless Eddie becomes the explicit owner."
                    why = _stub_delegate_reason(signals)
                else:
                    bucket = "fyi_noise"
                    needs_eddie = False
                    score = min(score, 18)
                    action = "Ignore unless the thread changes materially."
                    why = "Low-signal thread with no clear Eddie action."

            assessments.append(
                ThreadAssessment(
                    thread_id=packet.thread_id,
                    score=score,
                    bucket=bucket,
                    needs_eddie=needs_eddie,
                    needs_reply=needs_reply,
                    why=why,
                    recommended_action=action,
                    confidence=0.6,
                )
            )
        return assessments


def _stub_noise_reason(signals: ThreadSignals) -> str:
    if signals.likely_marketing:
        return "Likely event/newsletter mail, not an action thread."
    if signals.likely_system_tool:
        return "Automated Jira or system-style notification with no clear Eddie action."
    if signals.likely_automated:
        return "Passive notification-style mail with no clear Eddie action."
    if signals.large_recipient_count:
        return "Broad internal update where Eddie is not directly addressed."
    return "Low-signal informational thread with no clear Eddie action."


def _stub_important_reason(signals: ThreadSignals) -> str:
    if signals.latest_sender_external:
        return "Direct customer thread with likely reply expected from Eddie."
    if signals.latest_message_mentions_deadline_or_approval:
        return "Direct thread asking for Eddie review, approval, or a decision."
    return "Direct thread with likely action needed from Eddie."


def _stub_super_important_reason(signals: ThreadSignals) -> str:
    if signals.latest_sender_external:
        return "Direct external thread with urgent decision or reply pressure on Eddie."
    return "Likely escalation or decision thread that plausibly needs Eddie today."


def _stub_delegate_reason(signals: ThreadSignals) -> str:
    if signals.large_recipient_count:
        return "Broad internal update, useful context but no direct ask."
    if signals.cc_only:
        return "Useful thread, but Eddie appears copied rather than directly needed."
    return "Work exists here, but it does not yet look like Eddie should act personally."


def _validate_assessment(item: object) -> ThreadAssessment:
    if not isinstance(item, dict):
        raise GeminiSchemaValidationError("Schema validation failure: each assessment must be a JSON object.")

    thread_id = str(item.get("thread_id", "")).strip()
    bucket = str(item.get("bucket", "")).strip()
    why = str(item.get("why", "")).strip()
    recommended_action = str(item.get("recommended_action", "")).strip()

    if not thread_id:
        raise GeminiSchemaValidationError("Schema validation failure: assessment is missing thread_id.")
    if bucket not in ALLOWED_BUCKETS:
        raise GeminiSchemaValidationError(
            f"Schema validation failure: invalid bucket for thread {thread_id}: {bucket}"
        )
    if not why or not recommended_action:
        raise GeminiSchemaValidationError(
            f"Schema validation failure: missing why or recommended_action for thread {thread_id}."
        )

    score_value = item.get("score")
    confidence_value = item.get("confidence")
    needs_eddie_value = item.get("needs_eddie")
    needs_reply_value = item.get("needs_reply")

    if not isinstance(score_value, int):
        raise GeminiSchemaValidationError(
            f"Schema validation failure: score must be an integer for thread {thread_id}."
        )
    if isinstance(confidence_value, bool) or not isinstance(confidence_value, (int, float)):
        raise GeminiSchemaValidationError(
            f"Schema validation failure: confidence must be numeric for thread {thread_id}."
        )
    if not isinstance(needs_eddie_value, bool):
        raise GeminiSchemaValidationError(
            f"Schema validation failure: needs_eddie must be boolean for thread {thread_id}."
        )
    if not isinstance(needs_reply_value, bool):
        raise GeminiSchemaValidationError(
            f"Schema validation failure: needs_reply must be boolean for thread {thread_id}."
        )

    score = score_value
    confidence = float(confidence_value)
    if not 0 <= score <= 100:
        raise GeminiSchemaValidationError(
            f"Schema validation failure: score out of range for thread {thread_id}."
        )
    if not 0.0 <= confidence <= 1.0:
        raise GeminiSchemaValidationError(
            f"Schema validation failure: confidence out of range for thread {thread_id}."
        )

    return ThreadAssessment(
        thread_id=thread_id,
        score=score,
        bucket=bucket,
        needs_eddie=needs_eddie_value,
        needs_reply=needs_reply_value,
        why=why,
        recommended_action=recommended_action,
        confidence=confidence,
    )


def _resolve_cli_command(command: str, *, prefer_stdin: bool = False) -> list[str]:
    command_path = Path(command)
    if command_path.suffix:
        return _build_invocation_for_path(command_path)

    if os.name == "nt" and prefer_stdin:
        preferred_ps1 = _resolve_windows_specific_command(command, [".ps1"])
        if preferred_ps1 is not None:
            return _build_invocation_for_path(preferred_ps1)

    resolved = shutil.which(command)
    if resolved:
        return _build_invocation_for_path(Path(resolved))

    if os.name == "nt":
        windows_resolved = _resolve_windows_command(command)
        if windows_resolved is not None:
            return _build_invocation_for_path(windows_resolved)

    raise GeminiInvocationError(f"CLI invocation failure: Gemini CLI not found at '{command}'.")


def _resolve_windows_command(command: str) -> Path | None:
    return _resolve_windows_specific_command(command, ["", ".exe", ".cmd", ".bat", ".com", ".ps1"])


def _resolve_windows_specific_command(command: str, extensions: list[str]) -> Path | None:
    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    for entry in path_entries:
        if not entry:
            continue
        base = Path(entry)
        for extension in extensions:
            candidate = base / f"{command}{extension}"
            if candidate.exists():
                return candidate
    return None


def _build_invocation_for_path(path: Path) -> list[str]:
    direct_node_invocation = _build_direct_gemini_node_invocation(path)
    if direct_node_invocation is not None:
        return direct_node_invocation

    suffix = path.suffix.lower()
    if suffix == ".ps1":
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)]
    return [str(path)]


def _looks_like_code_fenced(value: str) -> bool:
    stripped = value.strip()
    return stripped.startswith("```") and stripped.endswith("```")


def _strip_single_code_fence(value: str) -> str | None:
    stripped = value.strip()
    if not _looks_like_code_fenced(stripped):
        return None

    lines = stripped.splitlines()
    if len(lines) < 3:
        return None
    if not lines[0].startswith("```") or lines[-1].strip() != "```":
        return None

    return "\n".join(lines[1:-1]).strip()


def _extract_first_top_level_json_array(value: str) -> str | None:
    start_index = value.find("[")
    if start_index == -1:
        return None

    depth = 0
    in_string = False
    escape = False
    end_index: int | None = None

    for index in range(start_index, len(value)):
        char = value[index]
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
            continue
        if char == "[":
            depth += 1
            continue
        if char == "]":
            depth -= 1
            if depth == 0:
                end_index = index
                break
            continue

    if end_index is None:
        return None

    candidate = value[start_index : end_index + 1].strip()
    return candidate or None


def _diagnose_thread_id_mismatch(parsed_payload: object, expected_thread_ids: set[str]) -> dict[str, object]:
    diagnostics: dict[str, object] = {
        "payload_is_list": isinstance(parsed_payload, list),
        "expected_count": len(expected_thread_ids),
        "missing_thread_id_field_count": 0,
        "empty_thread_id_count": 0,
        "non_string_thread_id_count": 0,
        "renamed_id_field_count": 0,
        "truncated_like_count": 0,
        "subject_like_thread_id_count": 0,
    }

    if not isinstance(parsed_payload, list):
        return diagnostics

    expected_lower = {value.lower() for value in expected_thread_ids}
    for item in parsed_payload:
        if not isinstance(item, dict):
            continue

        if "thread_id" not in item:
            diagnostics["missing_thread_id_field_count"] = int(diagnostics["missing_thread_id_field_count"]) + 1
            if any(field in item for field in ("id", "thread", "conversation_id", "conversation")):
                diagnostics["renamed_id_field_count"] = int(diagnostics["renamed_id_field_count"]) + 1
            continue

        thread_id = item.get("thread_id")
        if not isinstance(thread_id, str):
            diagnostics["non_string_thread_id_count"] = int(diagnostics["non_string_thread_id_count"]) + 1
            continue

        normalized = thread_id.strip()
        if not normalized:
            diagnostics["empty_thread_id_count"] = int(diagnostics["empty_thread_id_count"]) + 1
            continue

        if normalized.lower() not in expected_lower and any(
            expected.startswith(normalized) and normalized != expected for expected in expected_thread_ids
        ):
            diagnostics["truncated_like_count"] = int(diagnostics["truncated_like_count"]) + 1

        subject_value = item.get("subject")
        if isinstance(subject_value, str) and normalized.strip().lower() == subject_value.strip().lower():
            diagnostics["subject_like_thread_id_count"] = int(
                diagnostics["subject_like_thread_id_count"]
            ) + 1

    return diagnostics


def _chunked(items: list[ThreadPacket], size: int) -> list[list[ThreadPacket]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


def _build_direct_gemini_node_invocation(path: Path) -> list[str] | None:
    candidate_names = {"gemini", "gemini.cmd", "gemini.ps1"}
    if path.name.lower() not in candidate_names:
        return None

    base_dir = path.parent
    script_path = base_dir / "node_modules" / "@google" / "gemini-cli" / "bundle" / "gemini.js"
    if not script_path.exists():
        return None

    local_node = base_dir / "node.exe"
    if local_node.exists():
        node_executable = local_node
    else:
        node_on_path = shutil.which("node")
        if not node_on_path:
            return None
        node_executable = Path(node_on_path)

    if not node_executable.exists():
        return None

    return [str(node_executable), "--no-warnings=DEP0040", str(script_path)]
