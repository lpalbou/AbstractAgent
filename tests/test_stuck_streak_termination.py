"""Stuck-streak NUDGE-then-stop (backlog 0017 + operator directive 2026-08-21).

The defect 0017 fixed: read-only repeat loops spin uncounted until
max_iterations — the side-effect repeat guard deliberately skips only
re-EXECUTION of succeeded side-effect batches. N consecutive identical tool
batches (default 3) or a strict A-B-A-B oscillation are detected.

What 2026-08-21 changed: the detection no longer ENDS the turn on sight. The
model is told first and gets to act on it; the turn is ended only if the
pattern continues (`stuck_streak_hard_threshold`, default = third detection).
Rationale: the old behaviour named the loop to the model only in the
conclusion prompt, i.e. after its last chance to change course, and it burned
a whole turn on a recoverable mistake (live: 12 of 50 iterations, session
acode-bc425138014f).

What 2026-11-17 changed: HOW it is told. A refused batch is answered where the
model reads its results — the proposal and one reply per call join the
transcript — and EVERY refusal is answered. The first cut warned once per
pattern through the guidance inbox and refused later repeats in silence, so
the next prompt was byte-identical to the one the model had just answered and
the same call came back (live: run 4e6d5fef, four identical commands).

Conservatism pinned: interleaved distinct work never counts; sub-threshold
repeats never count; the knob disables cleanly; visit turns fence at the turn
boundary (reusing the c2447 F5 fence) and the visit-lane conclude directive
stays free of loop vocabulary.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from abstractagent.adapters.react_runtime import _repeat_streak_verdict, create_react_workflow
from abstractagent.logic.react import ReActLogic
from abstractcore.tools import ToolDefinition
from abstractruntime.core.models import Effect, EffectType, RunState, RunStatus
from abstractruntime.core.runtime import EffectOutcome, Runtime
from abstractruntime.storage.in_memory import InMemoryLedgerStore, InMemoryRunStore

pytestmark = pytest.mark.basic


def _tc(name: str, args: Dict[str, Any], call_id: str) -> Dict[str, Any]:
    return {"name": name, "arguments": args, "call_id": call_id}


def _drive(
    llm_script: List[Dict[str, Any]],
    *,
    runtime_vars: Optional[Dict[str, Any]] = None,
    max_iterations: int = 12,
    payload_sink: Optional[List[Dict[str, Any]]] = None,
    result: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    answered: Optional[Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]]] = None,
    person_says: Optional[str] = None,
) -> Tuple[List[Tuple[str, Dict[str, Any]]], RunState]:
    """`answered`: which of a batch's results the host returns (default: all).
    `person_says`: the loop has an `ask_user` tool and this is the answer."""
    events: List[Tuple[str, Dict[str, Any]]] = []
    call_n = {"n": 0}

    def llm_handler(run: RunState, effect: Effect, default_next_node: Optional[str]) -> EffectOutcome:
        del run, default_next_node
        if payload_sink is not None:
            payload = effect.payload if isinstance(effect.payload, dict) else {}
            payload_sink.append(json.loads(json.dumps(payload)))
        idx = min(call_n["n"], len(llm_script) - 1)
        call_n["n"] += 1
        return EffectOutcome.completed(dict(llm_script[idx]))

    def tool_handler(run: RunState, effect: Effect, default_next_node: Optional[str]) -> EffectOutcome:
        del run, default_next_node
        payload = effect.payload if isinstance(effect.payload, dict) else {}
        ok = {"success": True, "output": "ok", "error": None}
        results = [
            {"call_id": tc.get("call_id"), "name": tc.get("name"), **(result(tc) if result is not None else ok)}
            for tc in (payload.get("tool_calls") or [])
        ]
        return EffectOutcome.completed({"mode": "executed", "results": answered(results) if answered else results})

    handlers: Dict[Any, Any] = {EffectType.LLM_CALL: llm_handler, EffectType.TOOL_CALLS: tool_handler}
    tool_names = ["read_file", "list_files", "write_file"]
    if person_says is not None:
        handlers[EffectType.ASK_USER] = lambda run, effect, default_next_node: EffectOutcome.completed({"response": person_says})
        tool_names.append("ask_user")
    rt = Runtime(run_store=InMemoryRunStore(), ledger_store=InMemoryLedgerStore(), effect_handlers=handlers)
    wf = create_react_workflow(
        logic=ReActLogic(tools=[ToolDefinition(name=name, description=name, parameters={}) for name in tool_names]),
        on_step=lambda step, data: events.append((step, json.loads(json.dumps(data, default=str)))),
        workflow_id="wf-stuck",
        provider="stub",
        model="stub",
        allowed_tools=tool_names,
    )
    vars0: Dict[str, Any] = {
        "context": {"task": "Investigate", "messages": []},
        "_runtime": dict({"inbox": []}, **(runtime_vars or {})),
        "_limits": {"max_iterations": max_iterations},
    }
    rid = rt.start(workflow=wf, vars=vars0)
    for _ in range(200):
        st = rt.tick(workflow=wf, run_id=rid, max_steps=1)
        if st.status in (RunStatus.COMPLETED, RunStatus.FAILED):
            break
    state = rt.get_state(rid)
    assert state.status == RunStatus.COMPLETED
    return events, state


def _read_a(n: int) -> Dict[str, Any]:
    """The same call with its own id, as a provider issues them."""
    return {"content": "Reading.", "tool_calls": [_tc("read_file", {"path": "a.txt"}, f"call_{n}")]}


def _replies(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [m for m in payload["messages"] if m.get("role") == "tool"]


def _announced_ids(payload: Dict[str, Any]) -> List[str]:
    return [tc["id"] for m in payload["messages"] for tc in (m.get("tool_calls") or [])]


_READ_A = {"content": "Reading.", "tool_calls": [_tc("read_file", {"path": "a.txt"}, "c1")]}
_READ_B = {"content": "Listing.", "tool_calls": [_tc("list_files", {"directory_path": "."}, "c2")]}
_FINAL = {"content": "Answer: nothing more to learn.", "tool_calls": []}

# The sentences of a refusal that are the same wherever they are sent, whole.
# Each is sent in exactly one state of the guard (see `_refusal_reply`).
_ENDED = "this turn is ended and you will have to conclude with what you have."
_AFTER_A_RUN = (
    "It runs again after a different call. Make that call, or answer with what you have. If you are waiting for "
    "something external to change (a job, a build, a service), say so in your answer and stop: repeating the call "
    "does not make the wait shorter."
)
_LAST_WARNING_FOR_A_REPEAT = (
    f"Last warning: if your next response repeats this one unchanged, {_ENDED} Later in this turn it can run again "
    "after a different call, but it has no warning left: where you would be warned about it again, the turn is "
    "ended instead."
)
_LAST_WARNING_FOR_AN_ALTERNATION = (
    f"Last warning: if your next response goes back to the other one, unchanged, {_ENDED} Later in this turn the "
    "two can run again after a different call, but this alternation has no warning left: where you would be warned "
    "about it again, the turn is ended instead."
)
_NO_FIRST_WARNING_LEFT = (
    "No other response will get a first warning in this turn: if a different call is repeated, or two responses "
    "alternate, to the point of a first warning, the turn is ended instead."
)
_A_QUESTION_RESETS = "A question you put to the person, once answered or expired, resets this."
# Said by the side-effect guard only, when the next identical response is a stop.
_HAD_ITS_LAST_WARNING = f"This response has had its last warning: if your next response repeats it unchanged, {_ENDED}"
_TURN_HAS_NO_FIRST_WARNING = f"This turn has no first warning left: if your next response repeats this one unchanged, {_ENDED}"
_NEXT_REPEAT_ENDS = f"If your next response repeats this one unchanged, {_ENDED}"


def test_three_identical_readonly_batches_nudge_instead_of_terminating() -> None:
    """The motivating case: at the third identical proposal the loop NUDGES —
    it does not end the turn — and the model gets to recover."""
    payloads: List[Dict[str, Any]] = []
    events, state = _drive([_READ_A, _READ_A, _READ_A, _FINAL], payload_sink=payloads)

    streaks = [d for (s, d) in events if s == "stuck_streak"]
    assert len(streaks) == 1
    assert streaks[0]["kind"] == "repeat"
    assert streaks[0]["span"] == 3
    assert streaks[0]["action"] == "nudged"

    out = state.output or {}
    # The turn was NOT ended: the model answered on the next cycle.
    assert out.get("outcome") == "final_answer"
    assert "conclusion_forced" not in out
    # The third batch still never executed: exactly 2 act events.
    assert sum(1 for (s, _) in events if s == "act") == 2

    # The refusal reached the MODEL on the call right after the detection, as
    # the ANSWER to the call it had just made: that it was not run, which
    # iteration the same call ran in, and what happens if it keeps coming.
    reply = _replies(payloads[3])[-1]["content"]
    # Built from THIS call: which iteration it ran in, and where its result is.
    assert reply.startswith(
        "[read_file]: Error: Not run: this is the same call you made in iteration 2. Its result is the reply to that call, above.\n"
    )
    assert "Do not repeat this response: if you keep sending it, this turn is ended and you will have to conclude with what you have." in reply
    # It is not dressed as the operator's words, and it is short.
    assert "Operator guidance" not in json.dumps(payloads[3])
    assert len(reply) < 800
    # The refused proposal keeps the model's own words.
    assert [m for m in payloads[3]["messages"] if m.get("role") == "assistant"][-1]["content"] == "Reading."
    # And the detection is recorded for the escalation to key on.
    assert isinstance((out.get("scratchpad") or {}).get("stuck_nudged"), dict)


def test_repeating_after_the_nudge_ends_the_turn_at_span_five() -> None:
    """X+2: told at 3, ignored twice, stopped at 5 — with the named reason on
    every machine surface exactly as before."""
    payloads: List[Dict[str, Any]] = []
    events, state = _drive([_READ_A] * 6 + [_FINAL], payload_sink=payloads)

    streaks = [d for (s, d) in events if s == "stuck_streak"]
    actions = [d.get("action") for d in streaks]
    assert actions == ["nudged", "repeat_after_nudge", "stopped"]
    assert streaks[0]["span"] == 3 and streaks[-1]["span"] == 5
    assert streaks[-1]["nudged"] is True

    out = state.output or {}
    assert out.get("outcome") == "iteration_budget"
    forced = out.get("conclusion_forced")
    assert isinstance(forced, dict) and forced.get("kind") == "repeat"
    assert forced.get("nudged") is True
    assert "conclusion forced: repeat streak" in str(out.get("report") or "")
    # Only the first two batches ever executed.
    assert sum(1 for (s, _) in events if s == "act") == 2
    assert "repeated the exact same tool calls without making progress" in json.dumps(payloads[-1])


def test_every_refused_repeat_is_answered_and_no_prompt_is_sent_twice() -> None:
    """The defect of 2026-11-17 (run 4e6d5fef): the second refusal said
    nothing, so the model was re-sent the prompt it had just answered — at a
    low temperature that guarantees the same call again — and the turn was
    then ended "after a warning". Every refusal now changes the conversation:
    the model's own call is recorded and answered, and the second answer is
    not the first one again: it is the last warning."""
    payloads: List[Dict[str, Any]] = []
    events, _state = _drive([_read_a(n) for n in range(1, 7)] + [_FINAL], payload_sink=payloads)
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged", "repeat_after_nudge", "stopped"]

    third, fourth = payloads[3]["messages"], payloads[4]["messages"]
    assert third != fourth, "a refusal must never leave the next prompt identical to the last"
    # Append-only: what the model was sent stays where it was (prefix cache).
    assert fourth[: len(third)] == third

    # Each refused call is in the conversation and has its own reply.
    assert _announced_ids(payloads[4]) == ["call_1", "call_2", "call_3", "call_4"]
    assert [m["tool_call_id"] for m in _replies(payloads[4])] == ["call_1", "call_2", "call_3", "call_4"]
    first_refusal, second_refusal = (m["content"] for m in _replies(payloads[4])[2:])
    # The second is not the first again: it is the last warning.
    assert first_refusal.endswith("Do not repeat this response: if you keep sending it, this turn is ended and you will have to conclude with what you have.")
    assert second_refusal.endswith(_LAST_WARNING_FOR_A_REPEAT)
    # Nothing was invented to pair them up.
    assert "tool result missing" not in json.dumps(payloads[4])
    assert "unpaired tool result" not in json.dumps(payloads[4])


def test_the_warning_names_the_nearer_stop() -> None:
    """An explicit `stuck_streak_hard_threshold` opens two doors (span and
    detections). The old warning read the far one, promising repetitions the
    turn would never get."""
    payloads: List[Dict[str, Any]] = []
    events, state = _drive(
        [_read_a(n) for n in range(1, 9)] + [_FINAL],
        runtime_vars={"stuck_streak_hard_threshold": 5},
        payload_sink=payloads,
    )
    assert "Do not repeat this response: if you keep sending it, this turn is ended and you will have to conclude with what you have." in _replies(payloads[3])[-1]["content"]
    near = _replies(payloads[4])[-1]["content"]
    assert near.endswith(f"\nIf your next response repeats this one unchanged, {_ENDED}")
    actions = [d.get("action") for (s, d) in events if s == "stuck_streak"]
    assert actions == ["nudged", "repeat_after_nudge", "stopped"]
    assert (state.output or {}).get("outcome") == "iteration_budget"

    # That warning is about the trailing run only, so it is not called the
    # last one: after another call the same response is warned again (its
    # third warning here), where a "last warning" would have meant the end.
    payloads = []
    events, state = _drive(
        [_read_a(n) for n in range(1, 5)] + [_READ_B] + [_read_a(n) for n in range(5, 8)] + [_FINAL],
        runtime_vars={"stuck_streak_hard_threshold": 5},
        payload_sink=payloads,
    )
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged", "repeat_after_nudge", "repeat_after_nudge"]
    warnings = [m["content"].splitlines()[-1] for m in _replies(payloads[-1]) if "Not run" in m["content"]]
    assert warnings == [
        f"Do not repeat this response: if you keep sending it, {_ENDED}",
        f"If your next response repeats this one unchanged, {_ENDED}",
        f"Do not repeat this response: if you keep sending it, {_ENDED}",
    ]
    assert (state.output or {}).get("outcome") == "final_answer"

    # Both doors at once: with a limit of 4, A-A-A-B in rounds is always one
    # batch short of the run limit, and one detection short of the limit only
    # on its third round. Only that refusal is the last warning; the fourth
    # round ends the turn where a fourth warning would have been.
    script: List[Dict[str, Any]] = []
    for round_no in range(4):
        script += [_read_a(round_no * 3 + n) for n in (1, 2, 3)] + [_READ_B]
    payloads = []
    events, state = _drive(script + [_FINAL], runtime_vars={"stuck_streak_hard_threshold": 4}, payload_sink=payloads, max_iterations=30)
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged", "repeat_after_nudge", "repeat_after_nudge", "stopped"]
    assert [m["content"].splitlines()[-1] for m in _replies(payloads[-1]) if "Not run" in m["content"]] == [
        f"If your next response repeats this one unchanged, {_ENDED}",
        f"If your next response repeats this one unchanged, {_ENDED}",
        _LAST_WARNING_FOR_A_REPEAT,
    ]


def test_a_guard_that_never_stops_promises_no_stop() -> None:
    payloads: List[Dict[str, Any]] = []
    _drive([_read_a(n) for n in range(1, 6)] + [_FINAL], runtime_vars={"stuck_streak_hard_threshold": 0}, payload_sink=payloads)
    replies = [m["content"] for m in _replies(payloads[4])[2:]]
    assert len(replies) == 2 and all("Not run" in r for r in replies)
    assert not [r for r in replies if "this turn is ended" in r]


def test_an_alternation_is_answered_without_claiming_what_the_calls_returned() -> None:
    """The oscillation verdict compares calls, not answers, so its reply
    states the alternation and nothing about the results."""
    payloads: List[Dict[str, Any]] = []
    _drive([_READ_A, _READ_B, _READ_A, _READ_B, _FINAL], payload_sink=payloads)
    reply = _replies(payloads[4])[-1]["content"]
    assert reply.startswith("[list_files]: Error: Not run: you are alternating between the same two responses.\n")
    # Two orders of the same calls alternate too, so no "two sets of calls".
    assert "sets of calls" not in reply
    # Another batch ran in between, so nothing is said about results or state.
    assert "reply to that call" not in reply and "failed" not in reply and "same state" not in reply
    assert "sent it" not in reply and "no wait" not in reply and "in a row" not in reply

    # One more alternating response is refused with the last warning, and the
    # next one — the other set, unchanged — ends the turn.
    payloads = []
    events, state = _drive([_READ_A, _READ_B, _READ_A, _READ_B, _READ_A, _READ_B, _FINAL], payload_sink=payloads)
    assert _replies(payloads[5])[-1]["content"].endswith(_LAST_WARNING_FOR_AN_ALTERNATION)
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged", "repeat_after_nudge", "stopped"]
    assert "Do not carry on alternating: if you do, this turn is ended and you will have to conclude with what you have." in reply


def test_each_call_of_a_refused_batch_gets_its_own_answer() -> None:
    def batch(n: int) -> Dict[str, Any]:
        return {
            "content": "Both.",
            "tool_calls": [
                _tc("read_file", {"path": "a.txt"}, f"r{n}"),
                _tc("list_files", {"directory_path": "."}, f"l{n}"),
            ],
        }

    payloads: List[Dict[str, Any]] = []
    _drive([batch(1), batch(2), batch(3), _FINAL], payload_sink=payloads)
    refused = _replies(payloads[3])[-2:]
    assert [m["tool_call_id"] for m in refused] == ["r3", "l3"]
    assert refused[0]["content"].startswith("[read_file]: Error: Not run")
    assert refused[1]["content"].startswith("[list_files]: Error: Not run")


def test_hard_threshold_zero_never_terminates() -> None:
    """Nudge-only posture: the loop is named, never guillotined; the model
    keeps its turn and max_iterations stays the only backstop."""
    events, state = _drive(
        [_READ_A] * 8 + [_FINAL],
        runtime_vars={"stuck_streak_hard_threshold": 0},
        max_iterations=12,
    )
    streaks = [d for (s, d) in events if s == "stuck_streak"]
    assert streaks and all(d.get("action") != "stopped" for d in streaks)
    assert [d.get("action") for d in streaks].count("nudged") == 1
    out = state.output or {}
    assert out.get("outcome") == "final_answer"
    assert "conclusion_forced" not in out


def test_hard_threshold_equal_to_threshold_restores_stop_on_first_detection() -> None:
    """The pre-2026-08-21 behaviour is still reachable by configuration."""
    events, state = _drive(
        [_READ_A, _READ_A, _READ_A, _FINAL],
        runtime_vars={"stuck_streak_hard_threshold": 3},
    )
    streaks = [d for (s, d) in events if s == "stuck_streak"]
    assert len(streaks) == 1 and streaks[0]["action"] == "stopped"
    assert streaks[0]["nudged"] is False
    out = state.output or {}
    assert out.get("outcome") == "iteration_budget"
    assert isinstance(out.get("conclusion_forced"), dict)


def test_a_second_distinct_stuck_pattern_earns_its_own_nudge() -> None:
    """Once per PATTERN, not once per turn: a model that changes strategy and
    then gets stuck a different way must be told about the new loop too."""
    events, state = _drive([_READ_A, _READ_A, _READ_A, _READ_B, _READ_B, _READ_B, _FINAL])
    nudges = [d for (s, d) in events if s == "stuck_streak" and d.get("action") == "nudged"]
    assert len(nudges) == 2
    assert all(d["kind"] == "repeat" and d["span"] == 3 for d in nudges)
    assert nudges[0]["key"] != nudges[1]["key"]
    assert (state.output or {}).get("outcome") == "final_answer"


def test_two_identical_batches_do_not_terminate() -> None:
    """Sub-threshold: two identical proposals then a final answer — the loop
    completes normally with no verdict."""
    events, state = _drive([_READ_A, _READ_A, _FINAL])
    assert not [d for (s, d) in events if s == "stuck_streak"]
    assert (state.output or {}).get("outcome") == "final_answer"
    assert "conclusion_forced" not in (state.output or {})


def test_interleaved_distinct_work_never_counts() -> None:
    """A-X-A-X-A: re-reading a file between DIFFERENT calls is legitimate
    progress — no verdict fires (consecutiveness is load-bearing)."""
    events, state = _drive([_READ_A, _READ_B, _READ_A, _READ_B, _READ_A, _FINAL], max_iterations=12)
    # This IS the A-B-A-B oscillation shape by cycle 4 — deliberately chosen:
    # strict alternation between two batches completing twice IS a verdict.
    streaks = [d for (s, d) in events if s == "stuck_streak"]
    assert streaks and streaks[0]["kind"] == "oscillation"
    # Refused at span 4, not terminated; the continued alternation keys on the
    # SAME pattern (the unordered pair), so it counts as one pattern.
    assert streaks[0]["action"] == "nudged"
    assert [d.get("action") for d in streaks].count("nudged") == 1
    assert len({d.get("key") for d in streaks}) == 1
    assert (state.output or {}).get("outcome") == "final_answer"


def test_true_interleaving_with_three_distinct_batches_is_clean() -> None:
    """A-B-C-A-B: three distinct batches cycling is neither a repeat nor an
    A-B oscillation — no verdict."""
    read_c = {"content": "Reading c.", "tool_calls": [_tc("read_file", {"path": "c.txt"}, "c3")]}
    events, state = _drive([_READ_A, _READ_B, read_c, _READ_A, _READ_B, _FINAL], max_iterations=12)
    assert not [d for (s, d) in events if s == "stuck_streak"]
    assert (state.output or {}).get("outcome") == "final_answer"


def test_knob_disables_the_verdict() -> None:
    events, state = _drive(
        [_READ_A, _READ_A, _READ_A, _READ_A, _FINAL],
        runtime_vars={"stuck_streak_threshold": 0},
    )
    assert not [d for (s, d) in events if s == "stuck_streak"]
    assert (state.output or {}).get("outcome") == "final_answer"


def test_visit_lane_conclude_stays_chrome_free_and_verdict_is_machine_only() -> None:
    """Under suppress_loop_tail the forcing works identically but the
    conclude directive carries NO loop vocabulary (c2447 chrome class) —
    the named reason lives on the machine surfaces."""
    llm_payloads: List[Dict[str, Any]] = []
    call_n = {"n": 0}
    # Five identical proposals: nudged at 3, ended at 5 (default X+2).
    script = [_READ_A] * 6 + [{"content": "Here is what I have.", "tool_calls": []}]

    def llm_handler(run: RunState, effect: Effect, default_next_node: Optional[str]) -> EffectOutcome:
        del run, default_next_node
        payload = effect.payload if isinstance(effect.payload, dict) else {}
        llm_payloads.append(json.loads(json.dumps(payload)))
        idx = min(call_n["n"], len(script) - 1)
        call_n["n"] += 1
        return EffectOutcome.completed(dict(script[idx]))

    rt = Runtime(
        run_store=InMemoryRunStore(),
        ledger_store=InMemoryLedgerStore(),
        effect_handlers={
            EffectType.LLM_CALL: llm_handler,
            EffectType.TOOL_CALLS: lambda r, e, d: EffectOutcome.completed(
                {
                    "mode": "executed",
                    "results": [
                        {"call_id": tc.get("call_id"), "name": tc.get("name"), "success": True, "output": "ok", "error": None}
                        for tc in (e.payload.get("tool_calls") or [])
                    ],
                }
            ),
        },
    )
    wf = create_react_workflow(
        logic=ReActLogic(tools=[ToolDefinition(name="read_file", description="Read", parameters={})]),
        workflow_id="wf-stuck-visit",
        provider="stub",
        model="stub",
        allowed_tools=["read_file"],
    )
    rid = rt.start(
        workflow=wf,
        vars={
            "context": {"task": "Visit turn", "messages": []},
            "_runtime": {"inbox": [], "suppress_loop_tail": True},
            "_limits": {"max_iterations": 12},
        },
    )
    for _ in range(200):
        st = rt.tick(workflow=wf, run_id=rid, max_steps=1)
        if st.status in (RunStatus.COMPLETED, RunStatus.FAILED):
            break
    state = rt.get_state(rid)
    assert state.status == RunStatus.COMPLETED
    out = state.output or {}
    assert isinstance(out.get("conclusion_forced"), dict)
    # The conclusion prompt (last LLM payload) carries the host-voiced
    # wrap-up, not loop vocabulary.
    concl = json.dumps(llm_payloads[-1])
    for banned in ("without making progress", "tool batches", "maximum allowed ReAct iterations", "[loop]"):
        assert banned not in concl
    assert "bring your reply to a close" in concl

    # The NUDGE rides the same visitor-facing conversation, so it obeys the
    # same rule: the correction is made, the loop vocabulary is not.
    nudge = json.dumps(llm_payloads[3])
    for banned in ("[loop guard]", "tool batch", "cycles", "EXACT SAME", "stuck"):
        assert banned not in nudge
    assert "already been made, so it was not repeated" in nudge
    assert "returned the same result" not in nudge, "not provable for every refusal, so not said"
    # Every refusal is answered there too: the second refused call gets its
    # own reply, and that reply is the first one word for word. This lane
    # carries no warning, and promises nothing the loop cannot keep: once
    # something else has run, the same call runs again.
    first_reply, second_reply = (m["content"] for m in llm_payloads[4]["messages"] if m.get("role") == "tool" and "not repeated" in m["content"])
    assert first_reply == second_reply
    for banned in ("[loop guard]", "tool batch", "cycles", "EXACT SAME", "stuck", "turn", "in a row", "attempted", "times"):
        assert banned not in second_reply


# ---------------------------------------------------------------------------
# Unit half: the verdict fold
# ---------------------------------------------------------------------------

def _cycles(*batches: Optional[List[Tuple[str, Dict[str, Any]]]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for i, b in enumerate(batches):
        c: Dict[str, Any] = {"i": i + 1}
        if b is not None:
            c["tool_calls"] = [{"name": n, "arguments": a} for (n, a) in b]
        out.append(c)
    return out


def test_verdict_fence_blocks_prior_turn_cycles() -> None:
    a = [("read_file", {"path": "a"})]
    cycles = _cycles(a, a, a)
    assert _repeat_streak_verdict(cycles, turn_fence=0, threshold=3) is not None
    # Fence planted after the first cycle: only two of the three are this
    # turn's — no verdict (repeating yesterday's search is a relationship).
    assert _repeat_streak_verdict(cycles, turn_fence=1, threshold=3) is None


def test_verdict_ignores_toolless_cycles_and_handles_junk() -> None:
    a = [("read_file", {"path": "a"})]
    cycles = _cycles(a, None, a, None, a)  # toolless cycles are transparent
    assert _repeat_streak_verdict(cycles, turn_fence=0, threshold=3) is not None
    assert _repeat_streak_verdict(None, turn_fence=0, threshold=3) is None
    assert _repeat_streak_verdict([], turn_fence=0, threshold=3) is None
    assert _repeat_streak_verdict(cycles, turn_fence=0, threshold=1) is None  # threshold < 2 disabled


def test_turn_reset_clears_the_nudge_ledger_so_a_new_turn_earns_its_own() -> None:
    """Per-TURN state, like `stuck_streak` itself: a visit turn that was
    nudged must not spend the NEXT turn's nudge, or a model repeating
    yesterday's batch would be guillotined with no warning at all."""
    from abstractagent.adapters.react_runtime import reset_react_turn

    vars0 = {
        "context": {"task": "t", "messages": []},
        "scratchpad": {
            "iteration": 4,
            "cycles": [{"i": 1, "tool_calls": [{"name": "read_file", "arguments": {"p": "a"}}]}],
            "stuck_streak": {"kind": "repeat", "span": 5, "cycle": 5},
            "stuck_nudged": {"abc123": 3},
        },
        "_runtime": {"inbox": []},
        "_temp": {},
        "_limits": {"max_iterations": 10},
    }
    reset_react_turn(vars0)
    sp = vars0["scratchpad"]
    assert "stuck_streak" not in sp
    assert "stuck_nudged" not in sp, "a nudged turn must not consume the next turn's nudge"


# ---------------------------------------------------------------------------
# Escalation cannot be evaded (adversarial review, 2026-08-21)
# ---------------------------------------------------------------------------

def test_interleaving_one_different_batch_cannot_postpone_the_stop_forever() -> None:
    """The trailing span is resettable: A-A-A-B-A-A-A-B… keeps it pinned at 3.
    The first cut of this policy stopped at `nudge_span + 2` and so nudged
    forever and died on max_iterations with NO `conclusion_forced` — the
    operator got the misleading budget card back. Detections are counted
    instead, and a detection count cannot be reset by interleaving."""
    events, state = _drive([_READ_A, _READ_A, _READ_A, _READ_B] * 6 + [_FINAL], max_iterations=30)
    actions = [d.get("action") for (s, d) in events if s == "stuck_streak"]
    assert "stopped" in actions, f"the interleaved loop must still be stopped: {actions}"
    out = state.output or {}
    assert out.get("outcome") == "iteration_budget"
    forced = out.get("conclusion_forced")
    assert isinstance(forced, dict) and forced.get("nudged") is True
    # And it stopped on the pattern's THIRD sighting, not on the budget.
    assert int(out.get("iterations") or 0) < 30


def test_argument_drift_cannot_mint_unlimited_fresh_nudges() -> None:
    """A retry carrying a new id is a NEW pattern key, so per-pattern counting
    alone never escalates (adversary: 8 nudges, 0 stops, 25 iterations). The
    per-turn cap on DISTINCT nudges closes it."""
    script: List[Dict[str, Any]] = []
    for n in range(8):
        drifted = {"content": "Retrying.", "tool_calls": [_tc("read_file", {"path": f"a{n}.txt"}, f"c{n}")]}
        script.extend([drifted, drifted, drifted])
    events, state = _drive(script + [_FINAL], max_iterations=40)
    streaks = [d for (s, d) in events if s == "stuck_streak"]
    nudges = [d for d in streaks if d.get("action") == "nudged"]
    assert len(nudges) <= 3, f"the per-turn nudge cap must hold: {[d.get('action') for d in streaks]}"
    assert streaks[-1].get("action") == "stopped"
    assert (state.output or {}).get("outcome") == "iteration_budget"


def test_nudge_cap_knob_disables_the_distinct_pattern_stop() -> None:
    script: List[Dict[str, Any]] = []
    for n in range(5):
        drifted = {"content": "Retrying.", "tool_calls": [_tc("read_file", {"path": f"b{n}.txt"}, f"d{n}")]}
        script.extend([drifted, drifted, drifted])
    events, state = _drive(
        script + [_FINAL],
        runtime_vars={"stuck_nudge_max_per_turn": 0},
        max_iterations=40,
    )
    streaks = [d for (s, d) in events if s == "stuck_streak"]
    assert [d.get("action") for d in streaks].count("nudged") == 5
    assert not [d for d in streaks if d.get("action") == "stopped"]
    assert (state.output or {}).get("outcome") == "final_answer"


def test_a_hard_threshold_beyond_the_scan_depth_is_still_reachable() -> None:
    """The verdict scan stops collecting at `max_span` (24 by default), so an
    operator-set span threshold above it could never fire — and the nudge
    promised a number that would never arrive."""
    events, state = _drive(
        [_READ_A] * 34 + [_FINAL],
        runtime_vars={"stuck_streak_hard_threshold": 30},
        max_iterations=40,
    )
    streaks = [d for (s, d) in events if s == "stuck_streak"]
    stopped = [d for d in streaks if d.get("action") == "stopped"]
    assert stopped, "a reachable stop must exist for hard_threshold=30"
    assert stopped[0]["span"] >= 30 or stopped[0]["hits"] >= 30
    assert (state.output or {}).get("outcome") == "iteration_budget"


def test_malformed_observations_do_not_kill_the_run() -> None:
    """A guard must not be the thing that crashes the loop: `observations`
    arriving as a non-list used to raise straight through the parse node."""
    from abstractagent.adapters.react_runtime import _earlier_run, _refusal_reply, _repeat_streak_verdict

    batch = [{"name": "read_file", "arguments": {"path": "a"}, "call_id": "c"}]
    cycles: List[Dict[str, Any]] = [
        {"i": 1, "tool_calls": batch, "observations": 5},
        {"i": 2, "tool_calls": batch, "observations": [None, {"call_id": "c", "name": "read_file", "success": False, "error": "boom"}]},
        {"i": 3, "tool_calls": batch, "observations": None},
        {"i": 4, "tool_calls": batch},
    ]
    verdict = _repeat_streak_verdict(cycles, turn_fence=0, threshold=3)
    assert verdict is not None
    # The newest cycle that really ran is the one that answers, with its iteration.
    ran_in, previous = _earlier_run(cycles, turn_fence=0)
    assert ran_in == 2
    assert previous == [{"call_id": "c", "name": "read_file", "success": False, "error": "boom"}]
    reply = _refusal_reply(kind="repeat", previous=previous[0], ran_in=ran_in, remaining=2)
    assert reply.splitlines()[:2] == [
        "Not run: this is the same call you made in iteration 2, which failed.",
        "Its error was: boom",
    ]
    # Nothing ran inside the fence: the reply claims no result and no iteration.
    assert _earlier_run(cycles, turn_fence=2) == (None, [None])
    assert _earlier_run(None, turn_fence=0) == (None, []) and _earlier_run([5], turn_fence=0) == (None, [])
    bare = _refusal_reply(kind="repeat", previous=None, ran_in=None, remaining=None)
    assert bare.startswith("Not run: you already sent this exact call in this turn.\n")
    assert "failed" not in bare and "reply to that call" not in bare and "same state" not in bare
    assert "waiting" not in bare, "nothing ran, so there is nothing to wait for"
    # A cycle the scratchpad mangled, sitting between the run and now, is
    # read past, like the verdict does; one with no iteration number gives none.
    mangled = [*cycles[:2], {"i": 0, "tool_calls": 5}, "junk", cycles[3]]
    assert _earlier_run(mangled, turn_fence=0) == (2, previous)
    # Results with no call to attach them to (mangled, or the verifier's):
    # the older run is not quoted as the latest word.
    orphaned = [*cycles[:2], {"i": 0, "tool_calls": 5, "observations": [{"success": True}]}, cycles[3]]
    assert _earlier_run(orphaned, turn_fence=0) == (None, [None])
    unnumbered = [{"tool_calls": batch, "observations": [{"call_id": "c", "success": True}]}, {"tool_calls": batch}]
    assert _earlier_run(unnumbered, turn_fence=0)[0] is None
    assert _refusal_reply(kind="repeat", previous={"success": True}, ran_in=None, remaining=None).startswith(
        "Not run: this is the same call you made earlier in this turn. Its result is the reply to that call, above."
    )


def test_the_answer_quoted_is_the_newest_one_and_goes_to_the_call_that_got_it() -> None:
    from abstractagent.adapters.react_runtime import _earlier_run

    def _previous_answers(cycles: Any, *, turn_fence: int) -> List[Any]:
        return _earlier_run(cycles, turn_fence=turn_fence)[1]

    def ran(error: str, i: int = 0) -> Dict[str, Any]:
        return {"i": i, "tool_calls": [{"name": "read_file", "arguments": {"path": "a"}, "call_id": "c"}],
                "observations": [{"call_id": "c", "name": "read_file", "success": False, "error": error}]}

    other = {"tool_calls": [{"name": "list_files", "arguments": {}, "call_id": "x"}], "observations": [{"call_id": "x", "success": True}]}
    current = {"tool_calls": [{"name": "read_file", "arguments": {"path": "a"}, "call_id": "c2"}]}
    newest = _previous_answers([ran("failure number 1"), other, ran("failure number 2"), current], turn_fence=0)
    assert [a["error"] for a in newest] == ["failure number 2"]
    assert _earlier_run([ran("one", 4), other, ran("two", 6), current], turn_fence=0)[0] == 6

    # A provider that reuses one id for both calls of a batch: each call still
    # gets ITS answer, because there is one answer per call, in call order.
    pair = [{"name": "read_file", "arguments": {"path": "a"}, "call_id": "call_0"},
            {"name": "list_files", "arguments": {}, "call_id": "call_0"}]
    executed = {"tool_calls": pair, "observations": [
        {"call_id": "call_0", "name": "read_file", "success": True, "output": "ok"},
        {"call_id": "call_0", "name": "list_files", "success": False, "error": "boom"}]}
    answers = _previous_answers([executed, {"tool_calls": [dict(c) for c in pair]}], turn_fence=0)
    assert [a["name"] for a in answers] == ["read_file", "list_files"]

    # Fewer answers than calls: matched by id, and an id that cannot be
    # hashed is compared as text instead of raising.
    odd = [{"name": "read_file", "arguments": {"path": "a"}, "call_id": ["odd"]},
           {"name": "list_files", "arguments": {}, "call_id": "l"}]
    partial = {"tool_calls": odd, "observations": [{"call_id": ["odd"], "name": "read_file", "success": True}]}
    answers = _previous_answers([partial, {"tool_calls": [dict(c) for c in odd]}], turn_fence=0)
    assert answers == [{"call_id": ["odd"], "name": "read_file", "success": True}, None]
    # The iteration of that run is known on this path too.
    assert _earlier_run([{**partial, "i": 7}, {"tool_calls": [dict(c) for c in odd]}], turn_fence=0)[0] == 7


# ---------------------------------------------------------------------------
# Identical CALL is not enough — the ANSWER must be identical too
# (nudge forensics, 2026-08-21)
# ---------------------------------------------------------------------------

def _obs_cycles(*outputs: Optional[str]) -> List[Dict[str, Any]]:
    """Cycles proposing the same batch, each with the given observation text.
    `None` = the cycle was refused and produced no observation."""
    batch = [{"name": "poll_job", "arguments": {"job_id": "j1"}}]
    out: List[Dict[str, Any]] = []
    for i, text in enumerate(outputs):
        c: Dict[str, Any] = {"i": i + 1, "tool_calls": [dict(b) for b in batch]}
        if text is not None:
            c["observations"] = [{"name": "poll_job", "success": True, "output": text}]
        out.append(c)
    return out


def test_a_repeat_whose_answers_change_is_not_stuck() -> None:
    """A poll that reports 10% / 45% / 80% is the same CALL three times and is
    making progress. Fingerprinting the call alone flagged it — live
    forensics caught exactly that on a progressing job."""
    from abstractagent.adapters.react_runtime import _repeat_streak_verdict

    progressing = _obs_cycles("running, 10%", "running, 45%", "running, 80%")
    assert _repeat_streak_verdict(progressing, turn_fence=0, threshold=3) is None


def test_a_repeat_whose_answers_are_identical_is_still_stuck() -> None:
    from abstractagent.adapters.react_runtime import _repeat_streak_verdict

    stuck = _obs_cycles("STATUS: pending", "STATUS: pending", "STATUS: pending")
    verdict = _repeat_streak_verdict(stuck, turn_fence=0, threshold=3)
    assert verdict is not None
    assert verdict["kind"] == "repeat" and verdict["span"] == 3
    assert verdict["answered"] is True


def test_cycles_that_produced_no_observation_stay_transparent() -> None:
    """A refused proposal (the guard skipped it) neither proves nor breaks a
    streak — the 0029 #7 property, restated for the answer check."""
    from abstractagent.adapters.react_runtime import _repeat_streak_verdict

    mixed = _obs_cycles("same", None, "same")
    v = _repeat_streak_verdict(mixed, turn_fence=0, threshold=3)
    assert v is not None and v["span"] == 3

    # No observations anywhere: still a stuck PROPOSAL streak, with no earlier
    # answer for the reply to point at.
    none_at_all = _obs_cycles(None, None, None)
    v2 = _repeat_streak_verdict(none_at_all, turn_fence=0, threshold=3)
    assert v2 is not None and v2["answered"] is False


def test_the_reply_states_no_unprovable_claim_and_offers_the_waiting_exit() -> None:
    """The first wording asserted "repeating it will not produce a different
    result" — which this guard cannot know, and which is false for a
    poll-until-ready tool. Live, gpt-5.4-mini weighed that sentence against
    its tool's own "poll again with the SAME job_id" and believed the tool:
    the turn was guillotined in 8 of 13 runs. With the claim removed and the
    waiting exit added, it complied in 5 of 5. The reply keeps both
    properties, and predicts nothing."""
    from abstractagent.adapters.react_runtime import _earlier_run, _refusal_reply

    cycles = _obs_cycles("STATUS: pending", "STATUS: pending", "STATUS: pending")
    ran_in, previous = _earlier_run(cycles, turn_fence=0)
    msg = _refusal_reply(kind="repeat", previous=previous[0], ran_in=ran_in, remaining=2)
    assert msg.splitlines()[0] == "Not run: this is the same call you made in iteration 2. Its result is the reply to that call, above."
    assert "STATUS: pending" not in msg, "the result is pointed at, not copied"
    assert "will not produce a different result" not in msg
    assert "the same result" not in msg and "same state" not in msg
    # A person, a verifier or the tool itself may have acted in between, and a
    # verifier-forced call is not even a cycle: the loop states no count and
    # no "no wait".
    assert "times" not in msg and "in a row" not in msg and "no wait" not in msg and "back-to-back" not in msg
    # The way out the 2026-08-21 tuning added, for the call that DID run.
    assert msg.splitlines()[1] == _AFTER_A_RUN
    # Who can run a delegated agent or an automation again is not something
    # the loop knows, so it is not said (review 2026-11-29).
    assert "operator" not in msg and "re-run" not in msg
    assert "answer with what you have" in msg
    # No sentence that is the same for every refusal whatever happened.
    assert "If the goal cannot be reached" not in msg


def test_a_failing_repeat_is_answered_with_what_the_tool_said_and_nothing_longer() -> None:
    """Run 4e6d5fef: the warning for one failing command was 13,000
    characters — the command three times, its 6 KB output twice — and the one
    line that mattered was buried in it. The reply quotes the tool's own
    error and the last line of its stderr, each only when it is one short
    line of text, and points at the full result: whole or not at all, never
    cut, and never interpreted."""
    from abstractagent.adapters.react_runtime import _refusal_reply

    def lines(error: Any, stderr: Any = None) -> List[str]:
        output: Dict[str, Any] = {"rendered": "rendered line\n" * 400}
        if stderr is not None:
            output["stderr"] = stderr
        previous = {"name": "execute_command", "success": False, "error": error, "output": output}
        msg = _refusal_reply(kind="repeat", previous=previous, ran_in=19, remaining=2)
        assert "rendered line" not in msg and len(msg) < 1500
        body = msg.splitlines()
        assert body[0] == "Not run: this is the same call you made in iteration 19, which failed."
        assert "Its result is the reply to that call, above." in body
        return [line for line in body if line.startswith(("Its error was:", "Its stderr ended with:"))]

    # Last night's command: the decisive line was the last line of stderr.
    traceback = "Traceback (most recent call last):\n  File \"<stdin>\", line 18\nProviderAPIError: (422): Tool messages must include `tool_call_id`.\n\n"
    assert lines("Command completed with non-zero exit code: 1", traceback) == [
        "Its error was: Command completed with non-zero exit code: 1",
        "Its stderr ended with: ProviderAPIError: (422): Tool messages must include `tool_call_id`.",
    ]
    assert lines("File 'a.txt' does not exist") == ["Its error was: File 'a.txt' does not exist"]
    assert lines("x" * 400) == ["Its error was: " + "x" * 400]
    assert lines("x" * 401) == [], "a long error is pointed at, never cut"
    assert lines("Traceback:\n  line 1") == [], "so is one that spans lines"
    assert lines(None) == [] and lines({"code": 1}) == [], "nothing is invented, and a value is not printed as Python"
    assert lines("boom", "noise\n" + "y" * 401) == ["Its error was: boom"], "a long last line is not quoted either"
    assert lines("boom", "   \n") == ["Its error was: boom"]
    assert lines("boom", "warning\nboom\n") == ["Its error was: boom"], "the same sentence is not said twice"
    assert lines("boom", ["not", "text"]) == ["Its error was: boom"]

    # Behind the gateway the stream is moved to an artifact; the result keeps
    # `stderr_preview`, which is the whole stream exactly when it was not cut.
    def stored(preview: Any, truncated: Any) -> List[str]:
        previous = {"success": False, "error": "exit 1", "output": {"stderr_preview": preview, "stderr_truncated": truncated, "stderr_artifact": {"$artifact": "x"}}}
        body = _refusal_reply(kind="repeat", previous=previous, ran_in=5, remaining=2).splitlines()
        return [line for line in body if line.startswith("Its stderr ended with:")]

    assert stored("Traceback\nTimeoutError: timed out\n", False) == ["Its stderr ended with: TimeoutError: timed out"]
    assert stored("Traceback\n... (error output truncated, 9000 total chars)", True) == [], "a cut preview may end on a marker"
    assert stored("Traceback\nTimeoutError: timed out\n", None) == [], "not known to be whole, so not read"
    assert stored(None, False) == []


def test_a_last_warning_holds_after_other_calls_and_says_so() -> None:
    """The stop counts DETECTIONS of a pattern, kept for the whole turn.
    A-A-A-B-A-A-A-B… is detected once per round, and between two detections
    the call runs again. A countdown in "more times" was therefore false
    (review 2026-11-17: told "2 more", sent 7 more). So was a last warning
    that spoke only of the next response (review 2026-11-29): the model did
    as told — its next response was B — and the turn was ended on the fourth
    response after it, where a third warning would have been, with nothing
    said. The last warning says both."""
    script: List[Dict[str, Any]] = []
    for round_no in range(3):
        script += [_read_a(round_no * 3 + n) for n in (1, 2, 3)] + [_READ_B]
    payloads: List[Dict[str, Any]] = []
    events, state = _drive(script + [_FINAL], max_iterations=30, payload_sink=payloads)
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged", "repeat_after_nudge", "stopped"]
    replies = [m["content"] for m in _replies(payloads[-1])]
    refusals = [r for r in replies if "Not run" in r]
    # Two refusals, two warnings; the stop itself answers nothing.
    assert len(refusals) == 2
    assert refusals[0].endswith(f"Do not repeat this response: if you keep sending it, {_ENDED}")
    assert refusals[1].endswith(_LAST_WARNING_FOR_A_REPEAT)
    assert "more times" not in "".join(refusals)
    # What followed the last warning: another call, then the same read run
    # twice more. Nothing after it speaks of the end.
    assert replies[replies.index(refusals[1]) + 1 :] == ["[list_files]: ok", "[read_file]: ok", "[read_file]: ok"]
    assert (state.output or {}).get("conclusion_forced", {}).get("hits") == 3


def _failing_read_and_a_fix(rounds: int) -> List[Dict[str, Any]]:
    """A call that fails (with `_read_fails`), is sent again at once, and is
    followed by a fix; `rounds` times. The shape of a failing test command
    re-run after each edit."""
    script: List[Dict[str, Any]] = []
    for n in range(1, rounds + 1):
        script += [
            _read_a(n * 2 - 1),
            _read_a(n * 2),
            {"content": "Fixing.", "tool_calls": [_tc("write_file", {"path": "src/lib.rs", "content": f"fix {n}"}, f"w{n}")]},
        ]
    return script


def _read_fails(call: Dict[str, Any]) -> Dict[str, Any]:
    if call["name"] == "read_file":
        return {"success": False, "output": "", "error": "Command failed (exit code 1)"}
    return {"success": True, "output": "ok", "error": None}


def test_a_call_retried_after_each_fix_is_told_before_its_last_retry_ends_the_turn() -> None:
    """Review 2026-11-29, scenario B. A failing command is sent again at once
    (refused), a fix is written, the command fails again and is sent again
    (refused: "Last warning: if your next response repeats this one
    unchanged…"), a second fix is written — the model's next response was NOT
    the repeat — and the next time the command fails and is retried the turn
    is ended. The warning was narrower than the stop."""
    payloads: List[Dict[str, Any]] = []
    events, state = _drive(_failing_read_and_a_fix(3) + [_FINAL], payload_sink=payloads, result=_read_fails)
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged", "repeat_after_nudge", "stopped"]
    replies = [m["content"] for m in _replies(payloads[-1])]
    refusals = [r for r in replies if "Not run" in r]
    assert len(refusals) == 2
    assert refusals[0].endswith(f"\nDo not repeat this response: if you keep sending it, {_ENDED}")
    assert refusals[1].endswith("\n" + _LAST_WARNING_FOR_A_REPEAT)
    # This run cannot put a question to the person, so it is told nothing about one.
    assert "question" not in json.dumps(payloads[-1])
    # After the last warning: the fix ran, the command ran and failed with its
    # own error, and its retry ended the turn. The stop has no reply, so the
    # last warning is the only place it could be announced.
    assert replies[replies.index(refusals[1]) + 1 :] == ["[write_file]: ok", "[read_file]: Error: Command failed (exit code 1)"]
    forced = (state.output or {}).get("conclusion_forced")
    assert isinstance(forced, dict) and forced.get("hits") == 3 and forced.get("nudged") is True


def _four_calls_each_retried_once(*, ask_before_the_fourth: bool = False) -> List[Dict[str, Any]]:
    """Four different reads, each sent twice in a row, each followed by other
    work (with `_read_fails`: each fails, and its retry is refused)."""
    def one(name: str, args: Dict[str, Any], call_id: str) -> Dict[str, Any]:
        return {"content": "", "tool_calls": [_tc(name, args, call_id)]}

    script: List[Dict[str, Any]] = []
    for n in range(1, 5):
        if n == 4 and ask_before_the_fourth:
            script.append(one("ask_user", {"question": "Is the service back?"}, "q"))
        script += [
            one("read_file", {"path": f"page{n}"}, f"f{n}a"),
            one("read_file", {"path": f"page{n}"}, f"f{n}b"),
            one("list_files", {"directory_path": f"d{n}"}, f"l{n}"),
        ]
    return script


def test_the_refusal_that_uses_the_turns_last_warning_says_what_ends_the_turn_next() -> None:
    """Review 2026-11-29, scenario A. Four DIFFERENT calls each fail once and
    are each retried once, with other work in between. Three refusals said "Do
    not repeat this response: if you keep sending it, this turn is ended"; the
    model did not keep sending any of them; the fourth call's first retry
    ended the turn with no reply and no warning. A turn warns
    `stuck_nudge_max_per_turn` distinct patterns (3) and ends on the next new
    one: the refusal that uses the last of them says so."""
    payloads: List[Dict[str, Any]] = []
    events, state = _drive(_four_calls_each_retried_once() + [_FINAL], payload_sink=payloads, result=_read_fails, max_iterations=20)
    streaks = [d for (s, d) in events if s == "stuck_streak"]
    assert [d.get("action") for d in streaks] == ["nudged", "nudged", "nudged", "stopped"]
    # The call that ended the turn had never been refused or warned.
    forced = (state.output or {}).get("conclusion_forced")
    assert isinstance(forced, dict) and forced.get("hits") == 1 and forced.get("nudged") is False
    refusals = [m["content"] for m in _replies(payloads[-1]) if "Not run" in m["content"]]
    assert len(refusals) == 3
    keep = f"Do not repeat this response: if you keep sending it, {_ENDED}"
    assert [r.splitlines()[-1] for r in refusals[:2]] == [keep, keep]
    assert refusals[2].splitlines()[-2:] == [keep, _NO_FIRST_WARNING_LEFT]
    assert "question" not in json.dumps(payloads[-1])

    # With the cap off, or with a guard that never ends the turn, no new
    # pattern ends it, so the sentence is not sent.
    for knobs in ({"stuck_nudge_max_per_turn": 0}, {"stuck_streak_hard_threshold": 0}):
        payloads = []
        events, state = _drive(_four_calls_each_retried_once() + [_FINAL], payload_sink=payloads, result=_read_fails,
                               max_iterations=20, runtime_vars=knobs)
        assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged"] * 4
        assert "first warning" not in json.dumps(payloads[-1])
        assert (state.output or {}).get("outcome") == "final_answer"


def test_the_sentence_about_new_patterns_is_repeated_while_it_stays_true() -> None:
    """Once three patterns are warned, a refusal of one of THEM is still a
    warning (its own count decides: here its last), and it still says that no
    other response gets a first one. Which is why the sentence says "a first
    warning": this response was warned again after it was sent."""
    from abstractagent.adapters.react_runtime import _refusal_reply

    first_three = _four_calls_each_retried_once()[:9]
    again = [{"content": "", "tool_calls": [_tc("read_file", {"path": "page1"}, f"again{n}")]} for n in (1, 2)]
    payloads: List[Dict[str, Any]] = []
    events, state = _drive(first_three + again + [_FINAL], payload_sink=payloads, result=_read_fails, max_iterations=20)
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged", "nudged", "nudged", "repeat_after_nudge"]
    assert [m["content"] for m in _replies(payloads[-1]) if "Not run" in m["content"]][-1].splitlines()[-2:] == [
        _LAST_WARNING_FOR_A_REPEAT,
        _NO_FIRST_WARNING_LEFT,
    ]
    assert (state.output or {}).get("outcome") == "final_answer"

    # Every state of the guard, as the reply builder words it.
    def last_lines(**state_of_the_guard: Any) -> List[str]:
        reply = _refusal_reply(kind="repeat", previous={"success": True}, ran_in=2, **state_of_the_guard)
        assert reply.splitlines()[1] == _AFTER_A_RUN
        return reply.splitlines()[2:]

    keep = f"Do not repeat this response: if you keep sending it, {_ENDED}"
    assert last_lines(remaining=None) == []
    assert last_lines(remaining=2) == [keep]
    assert last_lines(remaining=1) == [_NEXT_REPEAT_ENDS]
    assert last_lines(remaining=1, pattern_spent=True) == [_LAST_WARNING_FOR_A_REPEAT]
    assert last_lines(remaining=2, turn_spent=True) == [keep, _NO_FIRST_WARNING_LEFT]
    alternation = _refusal_reply(kind="oscillation", previous=None, ran_in=None, remaining=1).splitlines()
    assert alternation[-1] == f"If your next response goes back to the other one, unchanged, {_ENDED}"
    # The side-effect guard's own three, by the test that will end the turn.
    assert last_lines(remaining=None, next_repeat_ends="hits") == [_HAD_ITS_LAST_WARNING]
    assert last_lines(remaining=None, next_repeat_ends="cap") == [_TURN_HAS_NO_FIRST_WARNING]
    assert last_lines(remaining=None, next_repeat_ends="span") == [_NEXT_REPEAT_ENDS]
    # A run that can ask the person is told that a question resets the count,
    # once, and only under a sentence that speaks of the rest of the turn.
    assert last_lines(remaining=1, pattern_spent=True, can_ask=True) == [_LAST_WARNING_FOR_A_REPEAT, _A_QUESTION_RESETS]
    assert last_lines(remaining=2, turn_spent=True, can_ask=True) == [keep, _NO_FIRST_WARNING_LEFT, _A_QUESTION_RESETS]
    assert last_lines(remaining=1, pattern_spent=True, turn_spent=True, can_ask=True) == [
        _LAST_WARNING_FOR_A_REPEAT,
        _NO_FIRST_WARNING_LEFT,
        _A_QUESTION_RESETS,
    ]
    assert last_lines(remaining=2, can_ask=True) == [keep]
    assert last_lines(remaining=1, can_ask=True) == [_NEXT_REPEAT_ENDS]
    assert last_lines(remaining=None, next_repeat_ends="hits", can_ask=True) == [_HAD_ITS_LAST_WARNING]


def test_only_the_first_reply_of_a_batch_says_what_is_true_of_the_batch() -> None:
    """A batch of two calls gets two replies. The warning, the sentence about
    first warnings and the word about a question are said once, on the first;
    the second says what ITS call returned and nothing more."""
    def pair(n: int) -> Dict[str, Any]:
        return {"content": "", "tool_calls": [_tc("read_file", {"path": "page3"}, f"r{n}"), _tc("read_file", {"path": "page3b"}, f"s{n}")]}

    two_warned = _four_calls_each_retried_once()[:6]
    payloads: List[Dict[str, Any]] = []
    events, _state = _drive(two_warned + [pair(1), pair(2), _FINAL], payload_sink=payloads, result=_read_fails,
                            person_says="unused", max_iterations=20)
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged", "nudged", "nudged"]
    first, second = (m["content"] for m in _replies(payloads[-1])[-2:])
    assert first.splitlines()[-3:] == [
        f"Do not repeat this response: if you keep sending it, {_ENDED}",
        _NO_FIRST_WARNING_LEFT,
        _A_QUESTION_RESETS,
    ]
    assert second == (
        "[read_file]: Error: Not run: this is the same call you made in iteration 7, which failed.\n"
        "Its error was: Command failed (exit code 1)\n"
        "Its result is the reply to that call, above."
    )


def test_a_question_to_the_person_resets_the_counts_and_a_run_that_can_ask_is_told() -> None:
    """The two sentences that speak of the rest of the turn read counts that
    the loop clears when a question to the person is answered or expires. A
    run whose allowed tools include `ask_user` is told so; here it then asks,
    and the call that would have ended the turn (scenarios A and B) is
    refused and warned instead."""
    # B: last warning, then a question, then the failing call and its retry.
    ask = {"content": "", "tool_calls": [_tc("ask_user", {"question": "Is the build fixed?"}, "q")]}
    script = _failing_read_and_a_fix(2) + [ask, _read_a(5), _read_a(6), _FINAL]
    payloads: List[Dict[str, Any]] = []
    events, state = _drive(script, payload_sink=payloads, result=_read_fails, person_says="Yes, try again.", max_iterations=20)
    assert [s for (s, _) in events if s == "user_response"]
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged", "repeat_after_nudge", "nudged"]
    refusals = [m["content"] for m in _replies(payloads[-1]) if "Not run" in m["content"]]
    assert _A_QUESTION_RESETS not in refusals[0], "a first warning says nothing about the rest of the turn"
    assert refusals[1].splitlines()[-2:] == [_LAST_WARNING_FOR_A_REPEAT, _A_QUESTION_RESETS]
    assert refusals[2].endswith(f"Do not repeat this response: if you keep sending it, {_ENDED}")
    assert (state.output or {}).get("outcome") == "final_answer"

    # A: three patterns warned, then a question, then a fourth.
    payloads = []
    events, state = _drive(_four_calls_each_retried_once(ask_before_the_fourth=True) + [_FINAL], payload_sink=payloads,
                           result=_read_fails, person_says="Yes.", max_iterations=20)
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged"] * 4
    refusals = [m["content"] for m in _replies(payloads[-1]) if "Not run" in m["content"]]
    assert refusals[2].splitlines()[-2:] == [_NO_FIRST_WARNING_LEFT, _A_QUESTION_RESETS]
    assert "first warning" not in refusals[3] and "question" not in refusals[3]
    assert (state.output or {}).get("outcome") == "final_answer"


def test_a_run_that_cannot_ask_the_person_is_told_nothing_about_a_question() -> None:
    """Whether the run can ask is read from its allowed tools, as the act
    node reads it before it lets `ask_user` run. A run that has the tool
    defined but not allowed is told nothing: the question would be refused."""
    not_allowed = {"allowed_tools": ["read_file", "list_files", "write_file"]}
    for script in (_failing_read_and_a_fix(2), _four_calls_each_retried_once()[:9]):
        payloads: List[Dict[str, Any]] = []
        _drive(script + [_FINAL], payload_sink=payloads, result=_read_fails, person_says="unused",
               runtime_vars=not_allowed, max_iterations=20)
        wire = json.dumps(payloads[-1])
        assert "has no warning left" in wire or "get a first warning" in wire
        assert "question" not in wire

        # The same run with `ask_user` allowed, for contrast.
        payloads = []
        _drive(script + [_FINAL], payload_sink=payloads, result=_read_fails, person_says="unused", max_iterations=20)
        assert _A_QUESTION_RESETS in [line for m in _replies(payloads[-1]) for line in m["content"].splitlines()]


def test_a_refused_call_runs_again_after_a_different_call_as_its_reply_says() -> None:
    """A test command fails, is sent again unchanged (refused), the file is
    edited, and the SAME command is sent: it runs. "Change the call before
    you send it again" said otherwise (review 2026-11-29)."""
    fixed = {"yes": False}

    def result(call: Dict[str, Any]) -> Dict[str, Any]:
        if call["name"] == "write_file":
            fixed["yes"] = True
            return {"success": True, "output": "wrote src/lib.rs", "error": None}
        if fixed["yes"]:
            return {"success": True, "output": "test result: ok. 12 passed", "error": None}
        return {"success": False, "output": "", "error": "Command failed (exit code 101)"}

    edit = {"content": "", "tool_calls": [_tc("write_file", {"path": "src/lib.rs", "content": "fix"}, "w1")]}
    payloads: List[Dict[str, Any]] = []
    events, state = _drive([_read_a(1), _read_a(2), edit, _read_a(3), _FINAL], payload_sink=payloads, result=result)
    assert [m["content"] for m in _replies(payloads[-1])] == [
        "[read_file]: Error: Command failed (exit code 101)",
        "[read_file]: Error: Not run: this is the same call you made in iteration 1, which failed.\n"
        "Its error was: Command failed (exit code 101)\n"
        "Its result is the reply to that call, above.\n"
        f"{_AFTER_A_RUN}\n"
        f"Do not repeat this response: if you keep sending it, {_ENDED}",
        "[write_file]: wrote src/lib.rs",
        "[read_file]: test result: ok. 12 passed",
    ]
    assert (state.output or {}).get("outcome") == "final_answer"


def _write(n: int) -> Dict[str, Any]:
    return {"content": "", "tool_calls": [_tc("write_file", {"path": "a", "content": "x"}, f"w{n}")]}


def _plain_side_effect_refusal(iteration: int) -> str:
    return (
        f"[write_file]: Error: Not run: this is the same call you made in iteration {iteration}. "
        f"Its result is the reply to that call, above.\n{_AFTER_A_RUN}"
    )


def test_the_side_effect_guard_says_so_when_the_next_repeat_ends_the_turn_after_a_last_warning() -> None:
    """Review 2026-11-29, the gap. A write succeeds, is repeated until it has
    had its last warning, something else is done, the write runs again, and it
    comes straight back. That repeat is refused by the SIDE-EFFECT guard,
    which never ends the turn and said nothing of it; the next one is ended by
    the stuck-streak guard. The side-effect guard's refusal is the last thing
    the model reads before the stop, so it says what the next repeat meets."""
    other = {"content": "", "tool_calls": [_tc("list_files", {"directory_path": "."}, "x")]}
    payloads: List[Dict[str, Any]] = []
    events, state = _drive([_write(n) for n in (1, 2, 3, 4)] + [other] + [_write(n) for n in (5, 6, 7)] + [_FINAL], payload_sink=payloads)
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged", "repeat_after_nudge", "stopped"]
    assert sum(1 for (s, _) in events if s == "parse_repeat_tool_calls") == 2
    replies = [m["content"] for m in _replies(payloads[-1])]
    assert replies == [
        "[write_file]: ok",
        # The side-effect guard, with nothing ahead but a first warning.
        _plain_side_effect_refusal(1),
        _plain_side_effect_refusal(1) + f"\nDo not repeat this response: if you keep sending it, {_ENDED}",
        _plain_side_effect_refusal(1) + "\n" + _LAST_WARNING_FOR_A_REPEAT,
        "[list_files]: ok",
        "[write_file]: ok",
        # The side-effect guard again, one identical response from the stop.
        _plain_side_effect_refusal(6) + "\n" + _HAD_ITS_LAST_WARNING,
    ]
    forced = (state.output or {}).get("conclusion_forced")
    assert isinstance(forced, dict) and forced.get("hits") == 3 and forced.get("nudged") is True

    # The sentence is about the NEXT response: a run that answers instead goes on.
    events, state = _drive([_write(n) for n in (1, 2, 3, 4)] + [other] + [_write(n) for n in (5, 6)] + [_FINAL])
    assert "stopped" not in [d.get("action") for (s, d) in events if s == "stuck_streak"]
    assert (state.output or {}).get("outcome") == "final_answer"


def test_the_side_effect_guard_says_so_when_the_next_repeat_ends_the_turn_for_want_of_a_first_warning() -> None:
    """The gap, second case. Three failed-and-retried reads use the turn's
    three first warnings. A NEW write then succeeds and is sent again: the
    side-effect guard refuses it, and the next identical response is a new
    pattern at a turn with no first warning left, which ends the turn."""
    three_warned = _four_calls_each_retried_once()[:9]
    payloads: List[Dict[str, Any]] = []
    events, state = _drive(three_warned + [_write(1), _write(2), _write(3), _FINAL], payload_sink=payloads, result=_read_fails, max_iterations=20)
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged", "nudged", "nudged", "stopped"]
    assert _replies(payloads[-1])[-1]["content"] == _plain_side_effect_refusal(10) + "\n" + _TURN_HAS_NO_FIRST_WARNING
    forced = (state.output or {}).get("conclusion_forced")
    assert isinstance(forced, dict) and forced.get("hits") == 1 and forced.get("nudged") is False

    # With a first warning still to give (two patterns warned, not three), the
    # same refusal says nothing of the end, and the next repeat is warned.
    two_warned = _four_calls_each_retried_once()[:6]
    payloads = []
    events, state = _drive(two_warned + [_write(1), _write(2), _write(3), _FINAL], payload_sink=payloads, result=_read_fails, max_iterations=20)
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged", "nudged", "nudged"]
    side_effect_refusal, stuck_refusal = (m["content"] for m in _replies(payloads[-1])[-2:])
    assert side_effect_refusal == _plain_side_effect_refusal(7)
    assert stuck_refusal.splitlines()[-2:] == [f"Do not repeat this response: if you keep sending it, {_ENDED}", _NO_FIRST_WARNING_LEFT]
    assert (state.output or {}).get("outcome") == "final_answer"


def test_the_side_effect_guard_says_so_when_the_run_limit_ends_the_turn_on_the_next_repeat() -> None:
    """`stuck_streak_hard_threshold` equal to the threshold ends the turn on a
    pattern's first detection, by configuration. For a write that succeeded,
    the response before that detection is the one the side-effect guard
    refuses: it says the next one ends the turn, and claims no earlier
    warning, because there was none. And in a batch, on the first reply only."""
    def both(n: int) -> Dict[str, Any]:
        return {"content": "", "tool_calls": [_tc("write_file", {"path": "a", "content": "x"}, f"a{n}"), _tc("write_file", {"path": "b", "content": "y"}, f"b{n}")]}

    payloads: List[Dict[str, Any]] = []
    events, state = _drive([both(1), both(2), both(3), _FINAL], payload_sink=payloads, runtime_vars={"stuck_streak_hard_threshold": 3})
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["stopped"]
    first, second = (m["content"] for m in _replies(payloads[-1])[-2:])
    assert first == _plain_side_effect_refusal(1) + "\n" + _NEXT_REPEAT_ENDS
    assert second == "[write_file]: Error: Not run: this is the same call you made in iteration 1. Its result is the reply to that call, above."


def test_this_exact_call_is_said_only_of_an_exact_call() -> None:
    """The fingerprint compared the first 25 items of a list, so three reads
    that differed in the 26th were refused as one."""
    def read(n: int) -> Dict[str, Any]:
        paths = [f"f{k}" for k in range(25)] + [f"last{n}"]
        return {"content": "", "tool_calls": [_tc("read_file", {"paths": paths}, f"s{n}")]}

    events, _state = _drive([read(1), read(2), read(3), _FINAL])
    assert not [d for (s, d) in events if s == "stuck_streak"]
    assert sum(1 for (s, _) in events if s == "act") == 3


def test_a_refused_call_without_a_name_is_still_answered() -> None:
    """A call with no name is never announced on the wire, so it has no reply
    slot. The refusal then rides the loop's note lane: every request still
    differs from the one before, and the stop's "it was warned" stays true."""
    nameless = {"content": "", "tool_calls": [{"name": "", "arguments": {"x": 1}}]}
    payloads: List[Dict[str, Any]] = []
    events, state = _drive([nameless] * 5 + [_FINAL], payload_sink=payloads)
    same = [i + 1 for i in range(1, len(payloads)) if payloads[i]["messages"] == payloads[i - 1]["messages"]]
    assert not same, f"requests {same} are byte-identical to the one before"
    actions = [d.get("action") for (s, d) in events if s == "stuck_streak"]
    assert actions[-1] == "stopped" and len(actions) >= 2
    assert json.dumps(payloads[-1]).count("Not run: this is the same call you made") >= len(actions) - 1
    # No reply slot exists, so no orphan tool row is invented for a refusal:
    # the only tool rows are the results of the batches that really ran.
    executed = sum(1 for (s, _) in events if s == "act")
    assert len([m for m in state.vars["context"]["messages"] if m.get("role") == "tool"]) == executed
    assert [m for m in payloads[-1]["messages"] if m.get("role") == "user" and "Not run: this is the same call you made" in str(m.get("content"))]


def test_refused_calls_without_ids_are_paired_with_their_replies() -> None:
    """A model that announces calls without ids gets them stamped once, on
    the refused path as on the executed one (mission A3)."""
    idless = {"content": "Reading.", "tool_calls": [{"name": "read_file", "arguments": {"path": "a.txt"}}]}
    payloads: List[Dict[str, Any]] = []
    _drive([idless] * 4 + [_FINAL], payload_sink=payloads)
    wire = json.dumps(payloads[4])
    assert "tool result missing" not in wire and "unpaired tool result" not in wire
    assert len(_announced_ids(payloads[4])) == 4 and all(_announced_ids(payloads[4]))
    assert len([m for m in _replies(payloads[4]) if "Not run" in m["content"]]) == 2


def test_each_call_of_a_refused_batch_is_told_what_that_call_returned() -> None:
    def batch(n: int) -> Dict[str, Any]:
        return {
            "content": "",
            "tool_calls": [
                _tc("read_file", {"path": "a.txt"}, f"r{n}"),
                _tc("list_files", {"directory_path": "."}, f"l{n}"),
            ],
        }

    def result(call: Dict[str, Any]) -> Dict[str, Any]:
        if call["name"] == "list_files":
            return {"success": False, "output": "", "error": "boom"}
        return {"success": True, "output": "ok", "error": None}

    payloads: List[Dict[str, Any]] = []
    _drive([batch(1), batch(2), batch(3), _FINAL], payload_sink=payloads, result=result)
    read_reply, list_reply = (m["content"] for m in _replies(payloads[3])[-2:])
    assert "Not run: this is the same call you made in iteration 2. Its result is the reply to that call, above." in read_reply
    # What is true of the batch is said once, on its first reply; the others
    # say what THEIR call returned and nothing more.
    assert list_reply == (
        "[list_files]: Error: Not run: this is the same call you made in iteration 2, which failed.\n"
        "Its error was: boom\n"
        "Its result is the reply to that call, above."
    )
    assert "Do not repeat this response: if you keep sending it, this turn is ended and you will have to conclude with what you have." in read_reply


def test_a_refused_side_effect_never_runs_again_when_its_ids_cannot_be_hashed() -> None:
    """The refusal used to be built inside the side-effect guard's catch-all:
    an id the reply could not hash raised there, was swallowed, and the write
    ran a second time (review 2026-11-17). Ids are only looked up when a batch
    came back with fewer answers than calls, so that is the batch driven
    here: two writes, ids that are a list and a dict, and a host that answered
    the first one only."""
    def writes() -> Dict[str, Any]:
        return {
            "content": "",
            "tool_calls": [
                {"name": "write_file", "arguments": {"path": "a", "content": "x"}, "call_id": ["odd"]},
                {"name": "write_file", "arguments": {"path": "b", "content": "y"}, "call_id": {"also": "odd"}},
            ],
        }

    executed: List[List[Any]] = []

    def first_only(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        executed.append([r["call_id"] for r in results])
        return results[:1]

    payloads: List[Dict[str, Any]] = []
    events, state = _drive([writes(), writes(), _FINAL], payload_sink=payloads, answered=first_only)
    assert len(executed) == 1, "the writes ran once; the second, identical response was refused"
    assert [s for (s, _) in events if s == "parse_repeat_tool_calls"]
    # Each call is told what IT returned: the first has a result to point at,
    # the second never got one.
    first, second = (m["content"] for m in _replies(payloads[2])[-2:])
    assert first.startswith("[write_file]: Error: Not run: this is the same call you made in iteration 1. Its result is the reply to that call, above.")
    assert second == "[write_file]: Error: Not run: you already sent this exact call in this turn."
    assert (state.output or {}).get("outcome") == "final_answer"


def test_a_refusal_that_cannot_be_written_fails_the_run_instead_of_running_the_side_effect(monkeypatch) -> None:
    """The structural half of the same fix: the refusal is built outside the
    guard's catch-all, so if it ever cannot be built the run stops there. It
    must not fall through to executing the write a second time."""
    from abstractagent.adapters import react_runtime

    def boom(**_kwargs: Any) -> str:
        raise RuntimeError("reply builder broke")

    def write(n: int) -> Dict[str, Any]:
        return {"content": "", "tool_calls": [_tc("write_file", {"path": "a", "content": "x"}, f"w{n}")]}

    monkeypatch.setattr(react_runtime, "_refusal_reply", boom)
    events: List[Tuple[str, Dict[str, Any]]] = []
    payloads: List[Dict[str, Any]] = []
    try:
        events, state = _drive([write(1), write(2), _FINAL], payload_sink=payloads)
    except (AssertionError, RuntimeError):
        state = None
    assert state is None, "the run must not complete as if nothing happened"
    assert len(payloads) == 2, "nothing ran after the refusal that could not be written"


def test_the_side_effect_guard_answers_without_a_warning() -> None:
    def write(n: int) -> Dict[str, Any]:
        return {"content": "", "tool_calls": [_tc("write_file", {"path": "a", "content": "x"}, f"w{n}")]}

    payloads: List[Dict[str, Any]] = []
    events, _state = _drive([write(1), write(2), _FINAL], payload_sink=payloads)
    assert [s for (s, _) in events if s == "parse_repeat_tool_calls"] and not [s for (s, _) in events if s == "stuck_streak"]
    reply = _replies(payloads[2])[-1]
    assert reply["tool_call_id"] == "w2"
    # The whole reply: where the result is and what to do. This guard never
    # ends the turn and nothing here is one response from doing it, so there
    # is no warning and no word about warnings.
    assert reply["content"] == _plain_side_effect_refusal(1)
    assert "this turn is ended" not in reply["content"]
    # A side-effect call changes state by running: nothing is claimed about state.
    assert "same state" not in reply["content"]
    # It did not succeed, and it was never executed (what `_is_refusal` reads).
    stored = [m for m in _state.vars["context"]["messages"] if m.get("role") == "tool"][-1]
    assert stored["metadata"]["success"] is False and stored["metadata"]["executed"] is False

    # In the visit lane the same refusal carries no loop vocabulary.
    payloads = []
    _drive([write(1), write(2), _FINAL], payload_sink=payloads, runtime_vars={"suppress_loop_tail": True})
    visit_reply = _replies(payloads[2])[-1]["content"]
    assert visit_reply == (
        "[write_file]: Error: That attempt has already been made, so it was not repeated. Try a different "
        "approach, or reply now with what you already have — in your own words."
    )


# ---------------------------------------------------------------------------
# A refusal is the loop's words, not a tool's output (review, 2026-11-17)
# ---------------------------------------------------------------------------

def test_a_public_update_cannot_cite_a_refused_call_as_its_source() -> None:
    update = '<public_update>{"kind":"finding","text":"Confirmed by re-reading.","source_call_ids":["call_3"]}</public_update>'
    cites_refused = {"content": update, "tool_calls": [_tc("list_files", {"directory_path": "."}, "l1")]}
    events, _state = _drive(
        [_read_a(1), _read_a(2), _read_a(3), cites_refused, _FINAL],
        runtime_vars={"conversation": {"enabled": True}},
    )
    assert [d for (s, d) in events if s == "stuck_streak"], "call_3 must have been refused for this test to mean anything"
    assert [s for (s, _) in events if s == "public_update_rejected"], "call_3 never ran, yet it was accepted as evidence"


def test_a_real_failure_is_evidence_for_the_verifier_and_a_refusal_is_not() -> None:
    """A refusal and a tool's own failure are both `success: False`. What
    sets the refusal apart is `executed: False`: the tool's failure is
    something the environment said and stays in the verifier's evidence; the
    refusal is the loop's own words and does not."""
    verdict = {"content": json.dumps({"complete": True, "missing": [], "next_prompt": "", "next_tool_calls": []})}

    def missing(call: Dict[str, Any]) -> Dict[str, Any]:
        return {"success": False, "output": "", "error": "File 'a.txt' does not exist"}

    payloads: List[Dict[str, Any]] = []
    events, state = _drive([_read_a(1), _read_a(2), _FINAL, verdict], runtime_vars={"review_mode": True},
                           payload_sink=payloads, result=missing)
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged"], "the second read must have been refused"
    stored = [m for m in state.vars["context"]["messages"] if m.get("role") == "tool"]
    assert [(m["metadata"]["success"], m["metadata"].get("executed")) for m in stored] == [(False, None), (False, False)]
    prompts = [str(p.get("prompt")) for p in payloads if "You are a verifier" in str(p.get("prompt"))]
    assert prompts, "the verifier must have run for this test to mean anything"
    assert "Tool outputs:\n[read_file]: Error: File 'a.txt' does not exist\n\nAllowed tools:" in prompts[0]
    assert "Not run" not in prompts[0]


def test_the_verifier_is_not_shown_refusals_as_tool_outputs() -> None:
    verdict = {"content": json.dumps({"complete": True, "missing": [], "next_prompt": "", "next_tool_calls": []})}
    payloads: List[Dict[str, Any]] = []
    _drive(
        [_read_a(1), _read_a(2), _read_a(3), _read_a(4), _FINAL, verdict],
        runtime_vars={"review_mode": True},
        payload_sink=payloads,
    )
    prompts = [str(p.get("prompt")) for p in payloads if "You are a verifier" in str(p.get("prompt"))]
    assert prompts, "the verifier must have run for this test to mean anything"
    assert "Tool outputs:\n[read_file]: ok" in prompts[0]
    assert "Not run" not in prompts[0] and "this turn is ended" not in prompts[0]


def test_the_last_warning_is_about_this_response_and_a_companion_makes_it_another_one() -> None:
    """The guards compare whole batches. After the last warning, the same call
    sent WITH another one is a different batch: it runs and the turn goes on —
    which is why the last warning says "repeats this one unchanged"."""
    with_companion = {
        "content": "",
        "tool_calls": [_tc("read_file", {"path": "a.txt"}, "call_5"), _tc("list_files", {"directory_path": "."}, "l5")],
    }
    payloads: List[Dict[str, Any]] = []
    events, state = _drive([_read_a(1), _read_a(2), _read_a(3), _read_a(4), with_companion, _FINAL], payload_sink=payloads)
    last_warning = _replies(payloads[4])[-1]["content"]
    assert "Last warning: if your next response repeats this one unchanged, this turn is ended" in last_warning
    assert [d.get("action") for (s, d) in events if s == "stuck_streak"] == ["nudged", "repeat_after_nudge"]
    assert [m["content"] for m in _replies(payloads[5])[-2:]] == ["[read_file]: ok", "[list_files]: ok"]
    assert (state.output or {}).get("outcome") == "final_answer"


def test_the_visit_lane_answers_an_alternation_without_a_promise() -> None:
    """Review 2026-11-17: after an alternation is refused in the visit lane,
    sending the refused call again right away RUNS it (a repeat of two is
    below the threshold). The reply therefore promises nothing about it."""
    payloads: List[Dict[str, Any]] = []
    events, _state = _drive(
        [_READ_A, _READ_B, _READ_A, _READ_B, _READ_A, _READ_A, _FINAL],
        runtime_vars={"suppress_loop_tail": True},
        payload_sink=payloads,
    )
    refusals = [m["content"] for m in _replies(payloads[-1]) if "not repeated" in m["content"]]
    assert refusals and all(
        r.endswith(
            "That attempt has already been made, so it was not repeated. Try a different approach, "
            "or reply now with what you already have — in your own words."
        )
        for r in refusals
    )
    # The sixth call (A again, right after its own refusal) ran.
    assert sum(1 for (s, _) in events if s == "act") == 4


def test_a_batch_in_the_visit_lane_is_told_once() -> None:
    def batch(n: int) -> Dict[str, Any]:
        return {"content": "", "tool_calls": [_tc("read_file", {"path": "a.txt"}, f"r{n}"), _tc("list_files", {"directory_path": "."}, f"l{n}")]}

    payloads: List[Dict[str, Any]] = []
    _drive([batch(1), batch(2), batch(3), _FINAL], runtime_vars={"suppress_loop_tail": True}, payload_sink=payloads)
    first, second = (m["content"] for m in _replies(payloads[3])[-2:])
    assert first.endswith("in your own words.")
    assert second == "[list_files]: Error: That attempt has already been made, so it was not repeated."


def test_unchanged_means_the_whole_response_as_the_guard_compares_it() -> None:
    """The guards compare a response's calls whole and in order. After the
    last warning, the same two calls in the OTHER order, or one of them
    without its (nameless, never announced) companion, are different
    responses: they run, and the turn goes on. The warning's "unchanged"
    covers both, where "only this call" / "exactly this set" did not (review
    2026-11-17)."""
    def pair(n: int, *, reverse: bool = False) -> Dict[str, Any]:
        calls = [_tc("read_file", {"path": "a.txt"}, f"r{n}"), _tc("list_files", {"directory_path": "."}, f"l{n}")]
        return {"content": "", "tool_calls": calls[::-1] if reverse else calls}

    payloads: List[Dict[str, Any]] = []
    events, state = _drive([pair(1), pair(2), pair(3), pair(4), pair(5, reverse=True), _FINAL], payload_sink=payloads)
    assert "Last warning: if your next response repeats this one unchanged" in _replies(payloads[4])[-2]["content"]
    assert [m["content"] for m in _replies(payloads[5])[-2:]] == ["[list_files]: ok", "[read_file]: ok"]
    assert (state.output or {}).get("outcome") == "final_answer"

    def with_nameless(n: int) -> Dict[str, Any]:
        return {"content": "", "tool_calls": [_tc("read_file", {"path": "a.txt"}, f"r{n}"), {"name": "", "arguments": {"x": 1}}]}

    payloads = []
    events, state = _drive([with_nameless(n) for n in (1, 2, 3, 4)] + [_read_a(5), _FINAL], payload_sink=payloads)
    warning = [m["content"] for m in _replies(payloads[4]) if "Not run" in m["content"]][-1]
    assert "Last warning: if your next response repeats this one unchanged" in warning
    assert "set of calls" not in warning and "only this call" not in warning
    assert _replies(payloads[5])[-1]["content"] == "[read_file]: ok"
    assert (state.output or {}).get("outcome") == "final_answer"


def test_the_stored_shape_of_a_failed_command_still_yields_its_last_stderr_line() -> None:
    """Review 2026-11-17: the quote was only ever produced from a result with
    a `stderr` field. A Runtime with an artifact store (the gateway) stores
    `stderr_preview`/`stderr_truncated` instead, so last night's command
    would have been answered with its exit code alone. Driven through the
    loop with the stored shape."""
    def result(call: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "success": False,
            "error": "Command completed with non-zero exit code: 1",
            "output": {
                "rendered": "Command executed\nReturn code: 1",
                "return_code": 1,
                "stderr_preview": "Traceback (most recent call last):\nProviderAPIError: (422): Tool messages must include `tool_call_id`.\n",
                "stderr_truncated": False,
                "stderr_artifact": {"$artifact": "abc"},
            },
        }

    payloads: List[Dict[str, Any]] = []
    _drive([_read_a(1), _read_a(2), _FINAL], payload_sink=payloads, result=result)
    assert _replies(payloads[2])[-1]["content"].splitlines()[:4] == [
        "[read_file]: Error: Not run: this is the same call you made in iteration 1, which failed.",
        "Its error was: Command completed with non-zero exit code: 1",
        "Its stderr ended with: ProviderAPIError: (422): Tool messages must include `tool_call_id`.",
        "Its result is the reply to that call, above.",
    ]


def test_a_result_the_verifier_may_have_replaced_is_not_quoted() -> None:
    """The verifier's forced calls leave their results on a cycle that
    proposed nothing. If one sits between an earlier run and now, that run may
    no longer be the latest word on the call (review 2026-11-17: a failure was
    quoted after the verifier had re-run the call successfully). The reply
    then quotes nothing: it says only that the call was already sent."""
    from abstractagent.adapters.react_runtime import _earlier_run, _refusal_reply

    call = [{"name": "read_file", "arguments": {"path": "a"}, "call_id": "c"}]
    cycles = [
        {"i": 1, "tool_calls": call, "observations": [{"call_id": "c", "success": False, "error": "service not ready"}]},
        {"i": 2, "tool_calls": [], "observations": [{"call_id": "review_2_x_0", "name": "read_file", "success": True, "output": "READY"}]},
        {"i": 3, "tool_calls": [dict(c) for c in call]},
    ]
    assert _earlier_run(cycles, turn_fence=0) == (None, [None])
    reply = _refusal_reply(kind="repeat", previous=None, ran_in=None, remaining=2)
    assert reply.splitlines()[0] == "Not run: you already sent this exact call in this turn."
    assert "service not ready" not in reply and "failed" not in reply and "iteration" not in reply


def test_an_alternation_is_never_given_an_earlier_runs_facts() -> None:
    """The alternation verdict compares calls only, and another response ran
    in between: no result is quoted and the waiting exit (for a call that ran
    and answered) is not offered."""
    def result(call: Dict[str, Any]) -> Dict[str, Any]:
        return {"success": False, "output": "", "error": "boom"}

    payloads: List[Dict[str, Any]] = []
    _drive([_READ_A, _READ_B, _READ_A, _READ_B, _FINAL], payload_sink=payloads, result=result,
           runtime_vars={"stuck_streak_failing_threshold": 9})
    reply = _replies(payloads[4])[-1]["content"]
    assert reply.startswith("[list_files]: Error: Not run: you are alternating between the same two responses.\n")
    assert "boom" not in reply and "Its error was" not in reply and "waiting" not in reply and "iteration" not in reply
    assert "Make a different call, or answer with what you have." in reply


def test_an_error_is_quoted_whatever_whitespace_surrounds_it() -> None:
    from abstractagent.adapters.react_runtime import _refusal_reply

    reply = _refusal_reply(kind="repeat", previous={"success": False, "error": "  boom\n"}, ran_in=2, remaining=None)
    assert "Its error was: boom" in reply.splitlines()
