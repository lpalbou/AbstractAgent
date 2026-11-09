"""A message addressed to entities: the session's agent may stay silent (operator 2026-11-09).

The gateway (abstractgateway c26d38a2) writes `_runtime.mentions = {entities: [{entity_id, name}], line}`
when the person's message carries @ chips, and the agent reads the line "The mentioned entities (X) answer
for themselves; answer only the part addressed to you, or say nothing with an empty reply". An empty reply
is then the agent's deliberate "nothing to add": the turn ends with an empty answer, no retry, no error,
one durable ledger note. Without mentions an empty reply is still a fault and the loop asks again.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

import pytest

from abstractagent.adapters.react_runtime import STAYED_SILENT_NOTE, create_react_workflow
from abstractagent.logic.react import ReActLogic
from abstractcore.tools import ToolDefinition
from abstractruntime.core.models import Effect, EffectType, RunState, RunStatus
from abstractruntime.core.runtime import EffectOutcome, Runtime
from abstractruntime.storage.in_memory import InMemoryLedgerStore, InMemoryRunStore

_MENTIONS = {
    "entities": [{"entity_id": "entity:castor", "name": "Castor"}],
    "line": ("The mentioned entities (Castor) answer for themselves; answer only the part addressed to you, "
             "or say nothing with an empty reply."),
}
_RETRY_TEXT = "Your previous response was empty. Continue the task."
_EMPTY = {"content": "", "tool_calls": [], "finish_reason": "stop"}
_DONE = {"content": "Done.", "tool_calls": [], "finish_reason": "stop"}


def _drive(
    llm_responses: List[Dict[str, Any]], *, runtime_vars: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], List[str], RunState, List[Dict[str, Any]]]:
    payloads: List[Dict[str, Any]] = []
    steps: List[str] = []
    calls = {"n": 0}

    def llm_handler(run: RunState, effect: Effect, default_next_node: Optional[str]) -> EffectOutcome:
        del run, default_next_node
        payloads.append(json.loads(json.dumps(effect.payload if isinstance(effect.payload, dict) else {})))
        idx = min(calls["n"], len(llm_responses) - 1)
        calls["n"] += 1
        return EffectOutcome.completed(dict(llm_responses[idx]))

    ledger = InMemoryLedgerStore()
    runtime = Runtime(run_store=InMemoryRunStore(), ledger_store=ledger,
                      effect_handlers={EffectType.LLM_CALL: llm_handler})
    rt_ns: Dict[str, Any] = {"inbox": [], **(runtime_vars or {})}
    workflow = create_react_workflow(
        logic=ReActLogic(tools=[ToolDefinition(name="probe", description="Probe", parameters={})]),
        on_step=lambda step, data: steps.append(step),
    )
    run_id = runtime.start(
        workflow=workflow,
        vars={"context": {"task": "@Castor does the bridge hold?", "messages": []}, "_runtime": rt_ns},
        session_id="sess-mentions-silence",
    )
    for _ in range(60):
        state = runtime.tick(workflow=workflow, run_id=run_id, max_steps=1)
        if state.status in (RunStatus.COMPLETED, RunStatus.FAILED):
            break
    return payloads, steps, runtime.get_state(run_id), ledger.list(run_id)


def _text(payloads: List[Dict[str, Any]]) -> str:
    return "\n".join(
        [str(p.get("prompt") or "") for p in payloads]
        + [str(m.get("content") or "") for p in payloads for m in (p.get("messages") or []) if isinstance(m, dict)]
    )


def _silent_notes(ledger: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for rec in ledger:  # each effect step is a started record then a completed one
        eff = rec.get("effect") or {}
        if (rec.get("status") == "completed" and eff.get("type") == EffectType.EMIT_EVENT.value
                and (eff.get("payload") or {}).get("name") == "stayed_silent"):
            out.append(eff["payload"])
    return out


def test_an_empty_reply_with_mentions_ends_the_turn_silently() -> None:
    payloads, steps, state, ledger = _drive([_EMPTY, _DONE], runtime_vars={"mentions": dict(_MENTIONS)})
    assert state.status == RunStatus.COMPLETED, state.error
    assert state.output["answer"] == ""
    assert state.output["outcome"] == "final_answer" and state.output["stop_reason"]["code"] == "final_answer"
    assert len(payloads) == 1, "the loop asked the model again after a deliberate silence"
    assert "parse_retry_empty" not in steps and "parse_silent" in steps
    # Nothing reached the conversation: no empty assistant message in the transcript.
    assert [m for m in state.output["messages"] if m.get("role") == "assistant"] == []
    notes = _silent_notes(ledger)
    assert len(notes) == 1, ledger
    assert notes[0]["scope"] == "run"
    assert notes[0]["payload"]["note"] == STAYED_SILENT_NOTE == "stayed silent: the mentioned entities answer"
    assert notes[0]["payload"]["entities"] == ["Castor"]


def test_without_mentions_an_empty_reply_is_still_retried() -> None:
    payloads, steps, state, ledger = _drive([_EMPTY, _DONE])
    assert state.status == RunStatus.COMPLETED, state.error
    assert len(payloads) == 2 and _RETRY_TEXT in _text(payloads[1:])
    assert "parse_retry_empty" in steps and "parse_silent" not in steps
    assert state.output["answer"] == "Done."
    assert _silent_notes(ledger) == []


def test_silence_never_publishes_the_private_reasoning() -> None:
    """A thinking model that stays silent still reasons: the parser's reasoning fallback must not turn its
    private thought into the visible answer. Only the explicit content lane speaks."""
    thinking_silence = {"content": "", "reasoning": "The question is for Castor; I stay out of it.",
                        "tool_calls": [], "finish_reason": "stop"}
    payloads, steps, state, _ = _drive([thinking_silence, _DONE], runtime_vars={"mentions": dict(_MENTIONS)})
    assert state.status == RunStatus.COMPLETED, state.error
    assert state.output["answer"] == "" and len(payloads) == 1
    assert "I stay out of it" not in json.dumps(state.output["messages"])


def test_with_mentions_the_part_addressed_to_the_agent_is_answered() -> None:
    payloads, steps, state, ledger = _drive([_DONE], runtime_vars={"mentions": dict(_MENTIONS)})
    assert state.status == RunStatus.COMPLETED, state.error
    assert state.output["answer"] == "Done."
    assert "parse_silent" not in steps and _silent_notes(ledger) == []


def test_a_silent_turn_skips_the_verifier() -> None:
    """review_mode would ask a strict verifier whether an empty answer completes the task, and send the
    loop back: a deliberate silence is the answer, not an incomplete one."""
    payloads, _, state, _ = _drive([_EMPTY, _DONE], runtime_vars={"mentions": dict(_MENTIONS), "review_mode": True})
    assert state.status == RunStatus.COMPLETED, state.error
    assert state.output["answer"] == "" and len(payloads) == 1


@pytest.mark.parametrize("bad", [["Castor"], {"entities": "Castor"}, {"entities": [{"entity_id": "entity:castor"}]}])
def test_a_malformed_mentions_stamp_fails_loudly(bad: Any) -> None:
    """`_runtime.mentions` is written by the gateway only; any other shape is a host bug, never a guess."""
    with pytest.raises(ValueError, match=r"_runtime\.mentions"):
        _drive([_EMPTY, _DONE], runtime_vars={"mentions": bad})
