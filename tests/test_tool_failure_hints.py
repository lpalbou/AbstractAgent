"""A failed call's reply is the tool's reply. The loop adds nothing to it.

Operator, 2026-08-21: "any hint/guidance must use the information available to
give more specific / actionable hints … you must explain what was the problem
so that the model can self correct … with the actual parameters used or
defective. Normally we should never hit the exact 3 repeats."

Operator, 2026-11-17, after the first implementation was measured (44 notes in
three days; 31 of the 34 about a failed shell command said "the same call is
the right call" or "may be an invented value"): "never say something that
generic to the llm. always build a dynamic and informative and accurate error
response to the llm."

A second version kept one exact fact and still misled on recorded runs (it
flagged the path of a file that exists). The loop cannot know what a failure
means or which argument it is about; the tool can, so the tool's reply stands
alone. What the loop does know is its own act: when it refuses to run an
identical call again it says so, quoting what that call returned.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import pytest

from abstractagent.adapters.react_runtime import create_react_workflow
from abstractagent.adapters.tool_failure_hints import output_reads_as_error
from abstractagent.logic.react import ReActLogic
from abstractcore.tools import ToolDefinition
from abstractruntime.core.models import Effect, EffectType, RunState, RunStatus
from abstractruntime.core.runtime import EffectOutcome, Runtime
from abstractruntime.storage.in_memory import InMemoryLedgerStore, InMemoryRunStore

pytestmark = pytest.mark.basic


def test_a_result_that_announces_a_failure_is_read_as_one_whatever_its_flag() -> None:
    assert output_reads_as_error("Error: File 'a.txt' does not exist")
    assert output_reads_as_error("[read_file]: Error: nope")
    assert output_reads_as_error("  Traceback (most recent call last):")
    assert not output_reads_as_error("3 files found; no error")
    assert not output_reads_as_error("") and not output_reads_as_error(None) and not output_reads_as_error({"error": "x"})


def _drive_failing_tool(llm_script: List[Dict[str, Any]], *, error: str, output: Any = "") -> tuple:
    payloads: List[Dict[str, Any]] = []
    events: List[tuple] = []
    call_n = {"n": 0}

    def llm_handler(run: RunState, effect: Effect, default_next_node: Optional[str]) -> EffectOutcome:
        del run, default_next_node
        payloads.append(json.loads(json.dumps(effect.payload, default=str)))
        idx = min(call_n["n"], len(llm_script) - 1)
        call_n["n"] += 1
        return EffectOutcome.completed(dict(llm_script[idx]))

    def tool_handler(run: RunState, effect: Effect, default_next_node: Optional[str]) -> EffectOutcome:
        del run, default_next_node
        payload = effect.payload if isinstance(effect.payload, dict) else {}
        return EffectOutcome.completed(
            {
                "mode": "executed",
                "results": [
                    {
                        "call_id": tc.get("call_id"),
                        "name": tc.get("name"),
                        "success": False,
                        "output": output,
                        "error": error,
                    }
                    for tc in (payload.get("tool_calls") or [])
                ],
            }
        )

    rt = Runtime(
        run_store=InMemoryRunStore(),
        ledger_store=InMemoryLedgerStore(),
        effect_handlers={EffectType.LLM_CALL: llm_handler, EffectType.TOOL_CALLS: tool_handler},
    )
    wf = create_react_workflow(
        logic=ReActLogic(
            tools=[
                ToolDefinition(name="fetch_record", description="Fetch by id", parameters={"record_id": {"type": "string"}}),
                ToolDefinition(name="search_files", description="Search", parameters={"pattern": {"type": "string"}}),
            ]
        ),
        on_step=lambda s, d: events.append((s, json.loads(json.dumps(d, default=str)))),
        workflow_id="wf-hint",
        provider="stub",
        model="stub",
        allowed_tools=["fetch_record", "search_files"],
    )
    rid = rt.start(
        workflow=wf,
        vars={
            "context": {"task": "Find the June outage record", "messages": []},
            "_runtime": {"inbox": []},
            "_limits": {"max_iterations": 12},
        },
    )
    for _ in range(200):
        st = rt.tick(workflow=wf, run_id=rid, max_steps=1)
        if st.status in (RunStatus.COMPLETED, RunStatus.FAILED):
            break
    return events, payloads, rt.get_state(rid)


def test_a_failed_call_is_answered_by_the_tool_and_by_nothing_else() -> None:
    """The three false notes of 2026-11-17 and the misleading one that
    replaced them, all silent: an id the model invented, a shell command, a
    path it composed. The request after the failure holds the tool's reply
    and the loop line; no note, no guidance message, no event."""
    cases = [
        ({"record_id": "REG-JUNE"}, "Error: record 'REG-JUNE' not found in the registry.", ""),
        ({"record_id": "python3 - <<'EOF'\nx(timeout=60)\nEOF"}, "Command completed with non-zero exit code: 1",
         {"rendered": "Command: python3 …\nReturn code: 1", "stderr_preview": "boom", "stderr_truncated": False}),
        ({"record_id": "/Users/me/project/Cargo.toml"}, "Pattern not found in '/Users/me/project/Cargo.toml'", ""),
    ]
    for arguments, error, output in cases:
        call = {"content": "Fetching.", "tool_calls": [{"name": "fetch_record", "arguments": arguments, "call_id": "c1"}]}
        events, payloads, state = _drive_failing_tool([call, {"content": "I could not.", "tool_calls": []}], error=error, output=output)
        messages = payloads[1]["messages"]
        assert [m["role"] for m in messages][-3:] == ["assistant", "tool", "user"]
        expected = output["rendered"] if isinstance(output, dict) else error
        assert messages[-2]["content"] == f"[fetch_record]: Error: {expected}"
        assert messages[-1]["content"].startswith("[loop] iteration 2 of")
        wire = json.dumps(payloads[1])
        for added in ("[note]", "[tool failure]", "Operator guidance", "the same call is the right call", "invented", "do instead"):
            assert added not in wire, added
        assert not [s for (s, _) in events if s.startswith("tool_failure_hint")]
        assert (state.output or {}).get("outcome") == "final_answer"


def test_a_repeat_of_a_failed_call_trips_one_repeat_earlier() -> None:
    """Failing repeats trip at 2, not 3: the tool has already said why it
    failed, so a second identical batch is ignoring that, not lacking it."""
    call = {"content": "Fetching.", "tool_calls": [{"name": "fetch_record", "arguments": {"record_id": "REG-JUNE"}, "call_id": "c1"}]}
    final = {"content": "Giving up.", "tool_calls": []}
    events, _payloads, state = _drive_failing_tool([call, call, final], error="Error: record 'REG-JUNE' not found in the registry.")

    streaks = [d for (s, d) in events if s == "stuck_streak"]
    assert streaks, "a second identical FAILING batch must trip the guard"
    assert streaks[0]["span"] == 2 and streaks[0]["failed"] is True
    assert streaks[0]["action"] == "nudged"
    assert (state.output or {}).get("outcome") == "final_answer"


def test_a_failing_call_sent_again_is_answered_with_its_own_error_every_time() -> None:
    """Run 4e6d5fef, 2026-11-17: one failing command, sent four times. The
    first repeat got a warning the size of a file; the second got nothing,
    so its prompt was the previous prompt and the third repeat was certain.
    Each refused call is now answered, in place, with the error the tool
    gave and a warning: first that the turn is ended if the response keeps
    coming, then that the next one ends it."""

    def call(n: int) -> Dict[str, Any]:
        return {"content": "Fetching.", "tool_calls": [{"name": "fetch_record", "arguments": {"record_id": "REG-JUNE"}, "call_id": f"call_{n}"}]}

    error = "Error: record 'REG-JUNE' not found in the registry."
    events, payloads, state = _drive_failing_tool([call(1), call(2), call(3), call(4), {"content": "Giving up.", "tool_calls": []}], error=error)

    assert [d["action"] for (s, d) in events if s == "stuck_streak"] == ["nudged", "repeat_after_nudge", "stopped"]
    assert sum(1 for (s, _) in events if s == "act") == 1, "the failing call ran once"

    def replies(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [m for m in payload["messages"] if m.get("role") == "tool"]

    # After the first repeat (the third request): the call and its refusal.
    first = replies(payloads[2])[-1]
    assert first["tool_call_id"] == "call_2"
    assert first["content"].splitlines()[:2] == [
        "[fetch_record]: Error: Not run: this is the same call you made in iteration 1, which failed.",
        f"Its error was: {error}",
    ]
    assert "Do not repeat this response: if you keep sending it, this turn is ended and you will have to conclude with what you have." in first["content"]
    # After the second repeat: a NEW request, with a new reply.
    assert payloads[3]["messages"] != payloads[2]["messages"]
    second = replies(payloads[3])[-1]
    assert second["tool_call_id"] == "call_3"
    assert "Last warning: if your next response repeats this one unchanged, this turn is ended and you will have to conclude with what you have." in second["content"]
    # The stop comes only after both replies, and its record says it was warned.
    forced = (state.output or {}).get("conclusion_forced")
    assert isinstance(forced, dict) and forced.get("nudged") is True and forced.get("hits") == 3
