"""Built-in tool specs used by agents.

These are tool *definitions* (schemas), not executable tool callables.
"""

from __future__ import annotations

from abstractcore.tools import ToolDefinition

ASK_USER_TOOL = ToolDefinition(
    name="ask_user",
    description="Ask the user a question.",
    parameters={
        "question": {
            "type": "string",
            "description": "The question to ask the user (required)",
        },
        "choices": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional list of choices for the user to pick from",
            "default": None,
        },
    },
    when_to_use="Use when the task is ambiguous or you need user input to proceed.",
)

OPEN_ATTACHMENT_TOOL = ToolDefinition(
    name="open_attachment",
    description="Read an attachment (artifact) from the current session with bounded output.",
    parameters={
        "artifact_id": {"type": "string", "description": "Attachment artifact id (preferred).", "default": None},
        "handle": {"type": "string", "description": "Attachment handle (usually '@path').", "default": None},
        "expected_sha256": {"type": "string", "description": "Optional sha256 to disambiguate versions.", "default": None},
        "start_line": {"type": "integer", "description": "1-based start line (default 1).", "default": 1},
        "end_line": {"type": "integer", "description": "Optional end line (inclusive).", "default": None},
        "max_chars": {"type": "integer", "description": "Maximum characters to return (default 8000).", "default": 8000},
    },
    when_to_use=(
        "Use only to open stored (non-active) session attachments or to fetch a bounded, line-numbered excerpt when the "
        "attachment is not already provided in this call. Prefer artifact_id when available; otherwise use handle."
    ),
)

# Progressive disclosure for attached skills (0030 promoted 2026-07-14, the
# open_attachment precedent): the host attaches a skills INDEX via
# `_runtime.skills_block` (names + one-line descriptions only — the cache
# contract keeps the block small and byte-stable), and the model activates a
# skill on demand by reading its full body through this tool. SCHEMA-ONLY in
# this package: execution is HOST-OWNED (the tool executor must map
# `read_skill` to its skill shelf — abstractskill's select/read surface, the
# gateway's resolved_tree_hashes lane, or a local directory). Deliberately NOT
# in any default tool list: exposing it without a skills_block (or without an
# executor) manufactures dead calls — hosts opt in with both halves together
# (see docs/skills-attachment.md).
READ_SKILL_TOOL = ToolDefinition(
    name="read_skill",
    description=(
        "Read the full body of an attached skill by name (progressive disclosure: the system prompt "
        "lists available skills; this loads one on demand)."
    ),
    parameters={
        "name": {
            "type": "string",
            "description": "Exact skill name as listed under 'Available skills:' in the system prompt.",
        },
        "max_chars": {"type": "integer", "description": "Maximum characters to return (default 16000).", "default": 16000},
    },
    when_to_use=(
        "Use when a listed skill looks relevant to the current task and you need its full instructions. "
        "Only names listed under 'Available skills:' exist; do not guess names."
    ),
)

RECALL_MEMORY_TOOL = ToolDefinition(
    name="recall_memory",
    description="Recall archived memory spans with provenance (by span_id/query/tags/time range).",
    parameters={
        "span_id": {
            "type": "string",
            "description": (
                "Optional span identifier (artifact id) or 1-based index into archived spans. "
                "If a summary includes span_id=..., use that exact value."
            ),
            "default": None,
        },
        "query": {
            "type": "string",
            "description": "Optional keyword query (topic/person/etc). Performs metadata-first search with bounded deep scan over archived messages.",
            "default": None,
        },
        "since": {
            "type": "string",
            "description": "Optional ISO8601 start timestamp for time-range filtering.",
            "default": None,
        },
        "until": {
            "type": "string",
            "description": "Optional ISO8601 end timestamp for time-range filtering.",
            "default": None,
        },
        "tags": {
            "type": "object",
            "description": (
                "Optional metadata tag filters.\n"
                "- Values may be a string or a list of strings.\n"
                "- Example: {\"topic\":\"api\",\"person\":[\"alice\",\"bob\"]}\n"
                "Use tags_mode to control AND/OR across tag keys."
            ),
            "default": None,
        },
        "tags_mode": {
            "type": "string",
            "description": (
                "How to combine tag keys: all (AND across keys) | any (OR across keys). "
                "Within a key, list values are treated as OR."
            ),
            "default": "all",
        },
        "usernames": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Optional author filter (actor ids / usernames). Matches spans created_by case-insensitively. "
                "Semantics: OR (any listed author)."
            ),
            "default": None,
        },
        "locations": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Optional location filter. Matches spans by explicit location metadata (or tags.location). "
                "Semantics: OR (any listed location)."
            ),
            "default": None,
        },
        "limit_spans": {
            "type": "integer",
            "description": "Maximum number of spans to return (default 5).",
            "default": 5,
        },
        "connected": {
            "type": "boolean",
            "description": "If true, also include connected spans (time neighbors and shared-tag neighbors).",
            "default": False,
        },
        "neighbor_hops": {
            "type": "integer",
            "description": "When connected=true, include up to this many neighbor spans on each side (default 1).",
            "default": 1,
        },
        "max_messages": {
            "type": "integer",
            "description": "Maximum total messages to render in the recall output across all spans (-1 = no truncation).",
            "default": -1,
        },
        "scope": {
            "type": "string",
            "description": "Memory scope to query: run | session | global | all (default run).",
            "default": "run",
        },
        "recall_level": {
            "type": "string",
            "enum": ["urgent", "standard", "deep"],
            "description": (
                "Optional recall effort policy.\n"
                "- urgent: fastest, tight budgets\n"
                "- standard: bounded but more thorough\n"
                "- deep: may be slow/expensive\n"
                "No silent downgrade: budgets/permissions are enforced by the runtime."
            ),
            "default": None,
        },
    },
    when_to_use="Use after compaction or when you need exact details from earlier context.",
)

INSPECT_VARS_TOOL = ToolDefinition(
    name="inspect_vars",
    description="Inspect durable run-state variables by path (e.g., scratchpad/runtime vars).",
    parameters={
        "path": {
            "type": "string",
            "description": (
                "Path to inspect (default 'scratchpad'). Supports dot paths like 'scratchpad.foo[0]' "
                "or JSON pointer paths like '/scratchpad/foo/0'."
            ),
            "default": "scratchpad",
        },
        "keys_only": {
            "type": "boolean",
            "description": "If true, return keys/length instead of the full value (useful to navigate large objects).",
            "default": False,
        },
        "target_run_id": {
            "type": "string",
            "description": "Optional run id to inspect (defaults to the current run).",
            "default": None,
        },
    },
    when_to_use=(
        "Use to debug or inspect scratchpad/runtime vars (prefer keys_only=true first)."
    ),
)

REMEMBER_TOOL = ToolDefinition(
    name="remember",
    description="Tag an archived memory span for later recall.",
    parameters={
        "span_id": {
            "type": "string",
            "description": (
                "Span identifier (artifact id) or 1-based index into archived spans. "
                "If a summary includes span_id=..., use that exact value."
            ),
        },
        "tags": {
            "type": "object",
            "description": (
                "Tags to set on the span (JSON-safe dict[str,str]), e.g. {\"topic\":\"api\",\"person\":\"alice\"}. "
                "At least one tag is required."
            ),
        },
        "merge": {
            "type": "boolean",
            "description": "If true (default), merges tags into existing tags. If false, replaces existing tags.",
            "default": True,
        },
    },
    when_to_use=(
        "Use when you want to label a recalled/compacted span with durable tags."
    ),
)

REMEMBER_NOTE_TOOL = ToolDefinition(
    name="remember_note",
    description="Store a durable memory note (decision/fact) with optional tags and sources.",
    parameters={
        "note": {
            "type": "string",
            "description": "The note to remember (required). Keep it short and specific.",
        },
        "tags": {
            "type": "object",
            "description": "Optional tags (dict[str,str]) to help recall later, e.g. {\"topic\":\"api\",\"person\":\"alice\"}.",
            "default": None,
        },
        "sources": {
            "type": "object",
            "description": (
                "Optional provenance sources for this note. Use span_ids/message_ids when available.\n"
                "Example: {\"span_ids\":[\"span_...\"], \"message_ids\":[\"msg_...\"]}"
            ),
            "default": None,
        },
        "location": {
            "type": "string",
            "description": "Optional location for this memory note (user perspective).",
            "default": None,
        },
        "scope": {
            "type": "string",
            "description": "Where to store this note: run | session | global (default run).",
            "default": "run",
        },
    },
    when_to_use=(
        "When you want to persist a key insight/decision/fact for later recall by time/topic/person, "
        "especially before any compaction span exists."
    ),
)

COMPACT_MEMORY_TOOL = ToolDefinition(
    name="compact_memory",
    description="Compact older conversation context into an archived span and insert a summary handle.",
    parameters={
        "preserve_recent": {
            "type": "integer",
            "description": "Number of most recent non-system messages to keep verbatim (default 6).",
            "default": 6,
        },
        "compression_mode": {
            "type": "string",
            "description": "Compression mode: light | standard | heavy (default standard).",
            "default": "standard",
        },
        "focus": {
            "type": "string",
            "description": "Optional focus/topic to prioritize in the summary.",
            "default": None,
        },
    },
    when_to_use="Use when the active context is too large and you need to reduce it while keeping provenance.",
)

UPDATE_PLAN_TOOL = ToolDefinition(
    name="update_plan",
    description="Record or update a short task plan/checklist that persists across loop iterations.",
    parameters={
        "plan": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "The plan as a list of short step strings (e.g. [\"read config\", \"add flag\", "
                "\"run tests\"]). A plain string is also accepted. Pass an empty list to clear the plan."
            ),
        },
        "explanation": {
            "type": "string",
            "description": "Optional one-line note on why the plan changed.",
            "default": None,
        },
    },
    when_to_use=(
        "Use at the start of a multi-step task, and update it as steps complete or the approach "
        "changes, so you keep a stable anchor over a long loop. It has no external side effect."
    ),
)

DELEGATE_AGENT_TOOL = ToolDefinition(
    name="delegate_agent",
    description="Delegate a subtask to a fresh agent run with smaller context and restricted tools.",
    parameters={
        "task": {
            "type": "string",
            "description": "The delegated task (required). Keep it specific and self-contained.",
        },
        "context": {
            "type": "string",
            "description": "Minimal supporting context for the delegated task (optional).",
            "default": "",
        },
        "tools": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Tool allowlist for the delegated agent (optional). "
                "When omitted, the delegated agent inherits the current allowlist."
            ),
            "default": None,
        },
        "max_iterations": {
            "type": "integer",
            "description": (
                "Iteration budget for the delegated agent (optional), at most the parent's own budget. "
                "When omitted, the delegated agent inherits the parent's budget."
            ),
            "default": None,
        },
        "substrate": {
            "type": "string",
            "description": (
                "Named substrate profile for the delegated agent (optional). Must be one of the "
                "names the HOST granted via `_runtime.delegate_substrates`; unknown names fail "
                "loudly. When omitted, the child inherits the parent's provider/model. "
                "Never accepts raw provider/model strings — the palette is host-gated by design."
            ),
            "default": None,
        },
    },
    when_to_use=(
        "Use when you can split off a subtask that can be completed with a small context (e.g., "
        "inspect a few files, search for specific symbols, summarize findings)."
    ),
)

SCHEDULE_RUN_TOOL = ToolDefinition(
    name="schedule_run",
    description="Schedule a run for later (at a time, after a delay, or on a trigger event) with a task or a reminder note.",
    parameters={
        "after_s": {
            "type": "number",
            "description": "Start this many seconds from now (e.g. 300 for five minutes). Give one of after_s, at or on.",
            "default": None,
        },
        "at": {
            "type": "string",
            "description": "Start at this time: an RFC 3339 timestamp with its offset, e.g. 2026-10-26T09:00:00+01:00.",
            "default": None,
        },
        "on": {
            "type": "object",
            "description": (
                "Start when a trigger event arrives: {source_id, source_version?, connection_id?, config?}, "
                "e.g. {\"source_id\": \"feed.item\", \"connection_id\": \"tc_...\"}. One run, on the first event."
            ),
            "default": None,
        },
        "task": {
            "type": "string",
            "description": "What the scheduled run should do (self-contained). Give a task or a note.",
            "default": None,
        },
        "note": {
            "type": "string",
            "description": "A reminder to bring back to the person at that time (no tools are used).",
            "default": None,
        },
        "tools": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Tools the scheduled run may use (a subset of yours). When omitted it inherits yours.",
            "default": None,
        },
        "mode": {
            "type": "string",
            "description": "same_session (default: a new turn of this conversation) or independent (a fresh conversation).",
            "default": "same_session",
        },
        "title": {
            "type": "string",
            "description": "A short title for the scheduled run (optional).",
            "default": None,
        },
        "notify": {
            "type": "boolean",
            "description": (
                "Send the person a notification with the scheduled run's answer (optional). Default: true "
                "for a note (a reminder reaches them), false for a task."
            ),
            "default": None,
        },
    },
    when_to_use=(
        "Use when the person asks to be reminded later, or when work must happen later or when something "
        "arrives. The run joins this conversation by default, with at most your tools."
    ),
)
