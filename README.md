# Outlook Email Triage Agent

Local Windows CLI tool that reads Outlook email threads via COM, enriches them with lightweight deterministic signals, sends compact thread packets to Gemini CLI for judgement, and writes a usable digest plus optional notifications.

## What it does

- Reads recent mail from Outlook Inbox via COM.
- Optionally pulls recent Sent Items messages as thread context.
- Groups messages at conversation level.
- Builds compact JSON thread packets with deterministic signals.
- Calls the configured AI runner, with Gemini CLI as the active provider, and relies on project-level [GEMINI.md](https://geminicli.com/docs/cli/gemini-md/) for ranking instructions.
- Writes `outputs/email_brief.md` and `outputs/email_actions.json`.
- Stores thread state in SQLite at `data/state.sqlite`.
- Sends a Windows toast notification only when important work exists and suppresses repeated identical alerts.

## Files

- `triage.py` - CLI entrypoint and orchestration.
- `ai_runner.py` - Provider-neutral AI runner interface and factory.
- `outlook_reader.py` - Outlook COM mail reader.
- `thread_builder.py` - Conversation grouping and packet construction.
- `heuristics.py` - Lightweight signal enrichment and obvious-noise filtering.
- `gemini_runner.py` - Gemini CLI invocation and strict JSON validation.
- `reporters.py` - Markdown and JSON output writers.
- `notifier.py` - Windows notification logic and suppression rules.
- `state.py` - SQLite state store.
- `config.py` - JSON config loading.
- `logging_setup.py` - Console and file logging.
- `models.py` - Shared dataclasses.
- `GEMINI.md` - Project-level Gemini ranking context.

## Setup

1. Install Python 3.11+ on the Windows machine that already has Classic Outlook installed.
2. Install and authenticate Gemini CLI separately.
3. Create and activate a virtual environment if you want isolation.
4. Install dependencies:

```powershell
pip install -r requirements.txt
```

5. Copy `config.example.json` to `config.json`.
6. Set `user_emails` and optionally `user_display_names` so direct-to-Eddie detection is reliable.
7. Confirm `gemini` is available on PATH, or override `gemini_command` in `config.json`.
8. Set `use_gemini_stub` to `true` in `config.json` if you want deterministic local pipeline testing without calling Gemini CLI.
9. If real Gemini runs are slow, reduce `gemini_batch_size` or increase `gemini_timeout_seconds`.
10. `ai_provider` currently supports `gemini`.
11. Triage mode defaults to `default_mode` and currently supports `normal` and `backlog`.
12. For Windows toast notifications, install BurntToast in Windows PowerShell:

```powershell
Install-Module -Name BurntToast -Force
```

## Run

Generate digest files:

```powershell
python triage.py --scan
```

Generate a backlog catch-up brief:

```powershell
python triage.py --scan --mode backlog
```

Generate digest files and notify if required:

```powershell
python triage.py --scan --notify
```

Enable debug logging:

```powershell
python triage.py --scan --debug
```

Run the full pipeline with the deterministic Gemini stub instead of the real CLI:

```powershell
python triage.py --scan --stub-gemini
```

## Gemini integration

The tool keeps prompt text small on purpose.

- Ranking policy lives in `GEMINI.md`.
- `triage.py` uses a provider-neutral runner boundary and currently selects Gemini via `ai_provider`.
- `gemini_runner.py` invokes Gemini CLI in headless mode using `-p` and `--output-format json`.
- Thread packets are sent in small batches so Gemini does not have to rank the entire inbox slice in one call.
- The machine instructions are passed in the prompt and the batch JSON payload is sent on stdin.
- The active triage mode is passed into the runtime prompt so Gemini can distinguish current-flow triage from backlog catch-up.
- Transport parsing tolerates a raw JSON array, a JSON object with `response` containing a JSON string, or a JSON object with `response` already containing an array.
- Any non-JSON or schema mismatch fails the run.
- Stub mode is available for local pipeline testing and stays separate from the real Gemini path.

Gemini CLI documentation used for this integration:

- `GEMINI.md` project context: https://geminicli.com/docs/cli/gemini-md/
- Headless mode and `--output-format json`: https://geminicli.com/docs/cli/headless/
- Automation examples including `@file` and stdin usage: https://geminicli.com/docs/cli/tutorials/automation/

## Output format

`outputs/email_brief.md` contains:

- In `normal` mode:
  - Needs You Today
  - Needs You This Week
  - Delegate Or Batch
  - FYI / Noise
- In `backlog` mode:
  - Needs You Now
  - Needs Review Soon
  - Watchlist / Worth Awareness
  - Delegate Or Batch
  - FYI / Noise

Each entry includes:

- Subject
- Score
- Why
- Latest sender
- Recommended action

`outputs/email_actions.json` contains the thread metadata, signals, and Gemini assessment in machine-readable form.

## Notification behaviour

- Counts `super_important` and `important` items.
- Notifies only if either count is above zero.
- Uses BurntToast in Windows PowerShell for toast delivery.
- Uses a cooldown plus message hash to avoid repeating the same toast every run.

Example notification body:

```text
2 super important, 3 important. Top: Victor - Customer escalation on certification
```

## Task Scheduler

1. Open Task Scheduler.
2. Create a task.
3. Set a trigger such as every 30 minutes.
4. Program/script: `python`
5. Add arguments: `triage.py --scan --notify`
6. Start in: the absolute path to this repo.
7. Run once interactively first so Outlook COM access and Gemini CLI auth are already working in the same user session.

## Design notes

- Python owns extraction, cleaning, grouping, state, digest writing, and notifications.
- Gemini owns judgement. Python only adds lightweight signals and obvious-noise overrides.
- The unit of ranking is the thread, not the individual message.
- Sent mail is optional context only. Threads are anchored on Inbox conversations so the digest answers what needs Eddie, not what Eddie already sent.
- `normal` mode is for staying current. `backlog` mode broadens the scan and reporting window for inbox catch-up without changing the core assessment schema.

## Limitations

- Requires Classic Outlook COM access on Windows.
- Conversation grouping falls back to normalized subject if `ConversationID` is unavailable.
- The current implementation is intentionally conservative about filtering and only short-circuits obvious noise.
