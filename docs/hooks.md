# Loop hooks (listen + steer + capture)

First-class hooks on the ReAct/CodeAct/MemAct loops. One shared contract:
`src/abstractagent/adapters/loop_hooks.py`, exported from the package root.

## Taxonomy at a glance

The event stream has **three planes**, all delivered through one handler
signature:

1. **Canonical lifecycle events** (7 names) — the stable vocabulary hosts
   subscribe to. Raw adapter steps are mapped onto them by
   `DEFAULT_EVENT_MAP` (pluggable), so the three loops speak one language
   where they share behavior.
2. **Raw pass-through steps** — every unmapped step passes through under its
   raw name. The hook set is **total, never a filter**: nothing the loop
   emits is hidden from a capture host.
3. **Hook-layer status events** — the layer reports on itself (steer queued,
   handler error contained, slow strike, undelivered steering discarded)
   through the same stream, so observability of the observer costs nothing
   extra.

There is exactly **one write channel** back into the loop: a handler's
steering return. It never touches loop state directly — it rides the durable
guidance inbox (`_runtime.inbox`, the same channel as `inject_guidance`) and
is consumed at the next reason boundary, where the loop fires
`message_drained` as the receipt.

### Where events fire in the loop

```mermaid
flowchart TD
    START([turn starts]) --> REASON

    subgraph turn ["one agent turn (all three loops)"]
        REASON["reason — LLM call<br/>◆ cycle_start<br/>◆ message_drained (if guidance was queued)"]
        PARSE["parse<br/>◆ tool_proposed (ReAct)"]
        ACT["act — dispatch tools<br/>(raw: act, act_blocked, delegate_agent)"]
        OBSERVE["observe — fold results<br/>◆ tool_executed"]
        REVIEW["review / verifier (opt-in)<br/>(raw: review steps;<br/>absorbed failure → review_skipped)"]

        REASON --> PARSE
        PARSE -->|tool calls| ACT
        ACT --> OBSERVE
        OBSERVE --> REASON
        PARSE -->|"ask_user tool"| WAIT["wait for user<br/>◆ user_wait"]
        WAIT --> RESP["resume<br/>◆ user_response"]
        RESP --> REASON
        PARSE -->|final answer| REVIEW
        REVIEW -->|"verdict: incomplete<br/>(review_tool_calls / next_prompt)"| ACT
    end

    REVIEW -->|"verdict: complete<br/>(or absorbed failure → review_skipped)"| DONE["done<br/>◆ turn_end (outcome: final_answer)"]
    REASON -.->|"iteration budget exhausted"| MAXI["max_iterations — tool-free conclusion<br/>◆ turn_end (outcome: iteration_budget)<br/>◆ message_drained (conclusion-boundary drain)"]
    DONE --> END([turn ends])
    MAXI --> END
```

◆ = canonical event; parenthesized names are raw pass-through steps.

### The steer round-trip

```mermaid
sequenceDiagram
    participant L as Agent loop (tick thread)
    participant H as LoopHooks dispatch
    participant U as Your handler
    participant I as Durable inbox (_runtime.inbox)

    L->>H: emit(step, data)
    H->>H: map to canonical name, deep-copy payload
    H->>U: HookEvent (read-only copy)
    alt handler listens
        U-->>H: None / ""
    else handler steers
        U-->>H: "guidance" or {"inject": "guidance"}
        H->>H: queue per-run (◆ hook_steer)
        Note over H,I: folded at the loop's next drain point
        H->>I: append as durable guidance
        L->>I: next reason boundary consumes it
        L->>H: ◆ message_drained (the receipt)
    else handler misbehaves
        U--xH: raises / bad shape / too slow
        H->>H: contained (◆ hook_error / ◆ hook_slow)<br/>run unaffected; 3 slow strikes = benched
    end
```

```python
from abstractagent import LoopHooks, HookEvent, ReactAgent

def my_handler(event: HookEvent):
    # LISTEN / CAPTURE: structured, copied payload — safe to inspect anywhere.
    print(event.run_id, event.name, event.step, event.data)
    # STEER: return an injection; it folds into the DURABLE guidance inbox
    # and reaches the model at the next reason boundary.
    if event.name == "tool_executed" and event.data.get("tool") == "web_search":
        return {"inject": "Prefer primary sources over blogs."}

agent = ReactAgent(runtime=runtime, hooks=LoopHooks().add(my_handler))
```

`hooks=` is accepted by `ReactAgent`, `CodeActAgent`, `MemActAgent`, and the
three workflow factories (`create_react_workflow`, `create_codeact_workflow`,
`create_memact_workflow`). `on_step` continues to work unchanged; both
surfaces can be wired at once.

## Events

Canonical names come from `DEFAULT_EVENT_MAP` (pluggable per
`LoopHooks(event_map=...)`):

| canonical | raw step(s) | fires | loops |
|---|---|---|---|
| `cycle_start` | `reason` | each reasoning cycle begins | all three |
| `tool_proposed` | `parse_tool_calls` | model proposed a tool batch (payload: `count`) | all three. CodeAct's fenced-code path deliberately does NOT fire it — no tool batch is proposed there; key on `parse`'s `has_code` |
| `tool_executed` | `observe` | one tool result observed — payload carries `tool`, `success`, `result`, and `call_id` (empty string when the batch carried none) so fleet controllers can correlate tool_call → approval → result | all three |
| `turn_end` | `done`, `max_iterations` | turn finished; `data.outcome` = `final_answer` \| `iteration_budget` | all three |
| `user_wait` | `ask_user` | loop asked the user | all three |
| `user_response` | `user_response` | user's answer resumed the loop | all three |
| `message_drained` | `inbox_drained` | delivered guidance consumed at the reason boundary (the in-loop "message received" point) | all three |

On ReAct, `turn_end` from `done` also carries `data.handed_off` (true when a
composed host — e.g. an entity visit — continues the run past this turn's
final answer). Treat `data.get("handed_off")` as ReAct-specific.

Unmapped steps pass through under their raw names — the hook set is total,
never a filter. The full per-adapter step inventory is DECLARED in
`abstractagent.adapters.emit_inventory` (`REACT_STEPS` / `CODEACT_STEPS` /
`MEMACT_STEPS`) and a drift test pins it against the actual emit call sites,
so the constants are authoritative. Highlights: `context_warning` (one-shot
`#FALLBACK` payload when estimated usage crosses `warn_tokens_pct` of the
`max_tokens` accounting ceiling), `delegate_agent_substrate` (a palette
profile was applied to a delegated child), the review/verifier steps
(`review_request`, `review`, `review_tool_calls`, `review_skipped`), and
MemAct's finalize steps (`finalize_request`, `finalize`, `finalize_skipped`,
`finalize_used_draft`).

ReAct's `parse_retry_tool_format` (`{cycle, attempt, code}`): AbstractCore
reported `metadata.tool_call_error` (`code` = `invalid_tool_syntax` or
`unavailable_tool`) and accepted no call, so nothing ran and the model is
asked again with the tool roster, pointed at the request's own tool-calling
format. At most two per turn (`reset_react_turn` resets the budget); the
third rejection raises.

Opt-in ReAct public conversation adds `public_update` (`{id, kind, text, run_id,
session_id, iteration, source_call_ids}`, `kind` being `"progress"` or `"finding"`), `public_update_rejected` (`{iteration,
code}`), and `question_expired` (`{question, fallback}`). Accepted updates are
also durable `EMIT_EVENT` effects named `public_update`; replay clients should
read the completed event rather than infer messages from `parse.reasoning` or
raw model output. See [Public conversation](public-conversation.md) for the
opt-in, authoring protocol and timeout attribution. Rejection codes are also
recorded in the cycle and a durable `public_update_rejected` event.

Parse payload common core: every adapter's
`parse` payload guarantees `has_tool_calls` (bool), `tool_calls`
(list of `{name, arguments, call_id}`), and `content_preview` (≤200 chars of
model text; the string `"(no content)"` when the reply was empty — a
sentinel, not model text). Per ADR-0026 the preview is never a silent cut:
when the reply exceeds the bound the preview carries a trailing
`… [#TRUNCATION: 200 of N chars; full reply in the transcript]` marker, so a
consumer can always tell a short reply from a clipped one. Built by
`adapters.transcripts.parse_content_preview` — one helper, three loops.
Every adapter also carries `reasoning`: the
model's separated thinking text when the provider reported one
(`response.reasoning` / `reasoning_content`), `""` when absent — one shared
reader across the three loops. Loop-specific extras (ReAct's full
`content`/`iteration`) remain additive on top — consumers key on the core.
CodeAct
asymmetry: an action can follow `has_tool_calls: false` — a fenced code
block routes to execution. CodeAct's parse payload carries the additive
`has_code` (bool) for exactly this; a consumer pre-rendering approval or
inspection UI from parse payloads must treat `has_tool_calls || has_code`
as "an action is coming" on CodeAct.

Additive on the same payload: `prompt_cache` — the provider's
per-call prompt-cache telemetry struct (`mode`, `key`, `outcome`,
`cached_tokens`, `fed_tokens`, `#FALLBACK`-prefixed `degraded_reason` when
reuse degraded), lifted verbatim from the LLM result's
`metadata["prompt_cache"]`. Present exactly when the provider reported one
(core's local-cache backends today — MLX/llama.cpp lanes); absent otherwise,
never an empty placeholder. The struct's field vocabulary is core's contract,
not this layer's — treat unknown fields as additive.

Sight lane: when a
SUCCESSFUL tool result's dict output declares a `media` list (paths or
`{"$artifact": id}` refs, authored by the producing tool — camera capture
results are the founding producer), ReAct's observe emits `media_captured`
(`{tool, count, call_id}`) and folds the refs into the NEXT reason call's
`payload.media` (or the max-iterations conclusion call when the budget wall
lands first), merged after context attachments and deduped by artifact
id/path. Consumption is ONE-SHOT per successfully parsed answer — image
tokens ride one model call, and the malformed-output retry paths
(`parse_retry_truncated`/`_empty`/`_plan_only`/`_tool_format`, plus the bounded
conclude-retry) restore the same refs so a rewrite is never image-blind; the
durable transcript keeps the tool's textual ref. Dict refs captured from
tools are stamped `origin: "tool_capture"` (provenance for degrade-not-fail
resolution — a tool-authored bogus ref should not kill the run the way a
missing host-staged attachment legitimately does; the runtime resolver half
is a filed cross-seat ask). The pending set is burst-bounded (6, most-recent
wins — a re-captured ref takes the newest slot); trims emit `media_dropped`
(`{dropped, kept, reason, dropped_keys}`), never silent. Pending refs and the
retry stash are per-turn state: `reset_react_turn` clears them at composition
boundaries. Related but distinct: the runtime's OWN attachment lane
(`_runtime.pending_media`, fed by `open_attachment`/`read_file` media
recovery in abstractruntime's effect handlers) merges at the LLM_CALL
handler below this layer — the two lanes dedup by the same artifact-id key
on the wire today; convergence is tracked with backlog 0021. Known
interaction: a framing loop of byte-identical capture batches (same tool,
same args, three consecutive) trips the 0017 stuck-streak guard like any
other repeated batch — interleaved distinct work never counts, and hosts
running deliberate watch loops own `_runtime.stuck_streak_threshold`.

**A failed call's reply is the tool's reply; the loop adds nothing to it.**
What a failure means, and which argument it is about, only the tool knows, so
the model reads the tool's own error and no diagnosis from the loop. What the
loop does say is what it did itself: when it refuses to run an identical call
again it says so and quotes what that call returned (below).

Removed in 0.7.0: the `tool_failure_hint` and `tool_failure_hint_error` events
and the `tool_hint_sigs` scratchpad key. A hook registered for either event is
never called. To see failed calls, listen to `tool_executed` and read
`success`; to see a refused repeat, listen to `stuck_streak` and
`parse_repeat_tool_calls` (below).

**Read orchestration is ADVICE, and never costs the model its data.**
When a batch walks one file in narrow adjacent slices, or
re-reads in full a file it already read, `parse` emits
`parse_read_orchestration_hint` (`{cycle, path, mode, enforcement}`) and puts
a note in the inbox suggesting one wider contiguous range, or one batched set
of distant ranges. **The batch still executes.** `enforcement: "advise"` is
the only shape shipped; the call site keeps a refusal branch for a future
mode that genuinely needs one.

`read_file` has no side effects, so the advice never refuses the batch or
spends an iteration. The advice is keyed by file PATH: one standing piece of
read advice per file per turn, so widening the range as advised does not
re-trigger it.

**The loop tells the model when the budget is nearly gone.**
From `_limits.warn_iterations_pct` (default 80) onward, the reason tail
carries a `[budget]` line beside `[loop] iteration N of M`: the remaining
count, that the turn ENDS when it hits zero, and a preference for landing a
justified change over confirming a diagnosis already in hand. The final
iteration is told not to open new investigation. The `[budget]` line is
suppressed with the rest of the loop chrome under
`_runtime.suppress_loop_tail`.

**The operator can end a turn well, from any client.**
`POST /commands {type: "conclude", run_id}` rides the same durable lane as a
steer (gateway → `Runtime.steer()` → steer sidecar → the run's own tick drains
it into `_runtime.inbox`, watermarked and acked with `abstract.steer_seen`),
carrying `kind: "conclude"` on the message. At its next boundary — BEFORE
spending another LLM call — the loop emits `conclude_requested`
(`{cycle, has_note}`) and routes into the conclusion path it already owns:
tool-free, "answer with what you have, say what remains". The turn ends with
`stop_reason.code = "operator_conclude"` and `budget_exhausted: false` — not a
failure, not a truncation the agent caused. An optional `payload.note` is
quoted to the model verbatim.

**An empty reply can be a deliberate silence.** When the person's message
mentions entities, the gateway's `POST /runs/start` writes
`_runtime.mentions` (`{entities: [{entity_id, name}], line}`) and the agent
reads that the entities answer for themselves. A ReAct reply with no content
(no tool calls, not cut off, no public update) then ends the turn: ReAct emits
`parse_silent` (`{cycle, entities}`) instead of `parse_retry_empty`, skips the
verifier, writes one run-scoped `stayed_silent` event to the ledger
(`{note: "stayed silent: the mentioned entities answer", entities, iteration}`)
and completes with `answer: ""` and no assistant message in the transcript.
Silence is read on the provider's explicit content: a thinking model's
reasoning never becomes the answer it chose not to give. Without
`_runtime.mentions` an empty reply is retried as before; a `_runtime.mentions`
of any other shape raises.

The stuck-streak guard sits BEHIND that: it fires on every
detection with `action: nudged | repeat_after_nudge | stopped`, and only
`stopped` ends the turn. On the two others the batch is not run and the model
is answered in the transcript: the proposal is recorded and each named call
gets a tool reply (`metadata.success: false`, `metadata.executed: false`)
saying it was not run. For a repeat that ran before, the reply names the
iteration that call ran in ("Not run: this is the same call you made in
iteration 19, which failed.") and, when it failed, quotes its error and the
last line of its stderr (each only when it is one line of text of at most 400
characters, never cut; the stderr line only when the whole stream is at hand:
`stderr`, or `stderr_preview` with `stderr_truncated: false`), then points at
its result above. If the verifier forced a call since that run, nothing is
quoted: the earlier result may be out of date. The batch's first reply adds
what to do and a warning. For a call that ran: "It runs again after a
different call. Make that call, or answer with what you have.", then how to
say that it is waiting on something external and stop. Otherwise: "Make a
different call, or answer with what you have." No count is stated.

What ends the turn, and what the warning says before it does:

- **A pattern's third detection.** Detections are counted per pattern (one
  repeated batch, or one alternating pair) for the whole turn, and calls made
  in between do not reset the count. The first refusal says "Do not repeat
  this response: if you keep sending it, this turn is ended and you will have
  to conclude with what you have." The second says "Last warning: if your
  next response repeats this one unchanged, this turn is ended and you will
  have to conclude with what you have. Later in this turn it can run again
  after a different call, but it has no warning left: where you would be
  warned about it again, the turn is ended instead." (for an alternation:
  "goes back to the other one, unchanged" and "the two can run again after a
  different call, but this alternation has no warning left").
- **`_runtime.stuck_streak_hard_threshold`** (absent by default). A positive
  number N (1 is read as 2) ends the turn when the unbroken run of the pattern
  reaches N batches or the pattern has been detected N times, whichever comes
  first. A refusal one batch short of N, with detections to spare, says
  "If your next response repeats this one unchanged, this turn is ended…"; it
  is not called the last warning, because after another call the same pattern
  is warned again. One detection short of N it is the last warning above. 0
  or a negative number never ends the turn: every detection is refused and
  answered, with no warning.
- **`_runtime.stuck_nudge_max_per_turn`** (default 3; 0 or a negative number
  disables it). A turn gives a first warning to that many distinct patterns.
  Once it has, the first detection of any other pattern ends the turn, with
  no reply (`stuck_streak` with `action: stopped`, `nudged: false`). A retry
  whose arguments changed is a new pattern, and so is each of several
  unrelated calls that fail once and are retried once: with the default, the
  fourth one ends the turn. The stuck-streak refusal that gives the last
  first warning says, after its own warning, "No other response will get a
  first warning in this turn: if a different call is repeated, or two
  responses alternate, to the point of a first warning, the turn is ended
  instead." So does every later stuck-streak refusal, until the counts start
  again (below). A host whose turns legitimately retry many different calls
  raises the cap or disables it.

The warning, the sentence about first warnings and the sentence about a
question (below) are said once per refused batch, on its first reply.

The per-pattern counts and the cap start again at a turn boundary: the visit
composition boundary (`reset_react_turn`) and the answer or expiry of an
`ask_user` question. A run whose allowed tools include `ask_user` is told:
the last warning and the sentence about first warnings are followed by "A
question you put to the person, once answered or expired, resets this." A run
that cannot ask is not told.

In the visit lane (`_runtime.suppress_loop_tail`) the batch's first reply is
"That attempt has already been made, so it was not repeated. Try a different
approach, or reply now with what you already have — in your own words." and
its other replies only the first sentence. That lane carries no warning: the
same rules end the turn there without one.

The side-effect repeat guard (`parse_repeat_tool_calls`) answers the same way
as the stuck-streak guard, without the warning: it never ends the turn, and
its refusals are not counted as detections. One case adds a sentence. When the
stuck-streak guard would end the turn on the next identical response, the
side-effect guard's refusal is the last thing the model reads before the stop,
so its first reply says which of the three it is: "This response has had its
last warning: if your next response repeats it unchanged, this turn is ended
and you will have to conclude with what you have." (the pattern's detection
count), "This turn has no first warning left: if your next response repeats
this one unchanged, this turn is ended…" (the cap), or "If your next response
repeats this one unchanged, this turn is ended…" (the run limit of
`stuck_streak_hard_threshold`).

A refusal is the loop's words, not a tool output: the verifier's evidence and
the call ids a public update may cite leave it out (a tool's own failed result
stays in both). Because the answer is a tool reply, a detection produces no
`operator_guidance` message and no `inbox_drained` event; the one exception is
a batch whose calls have no name, which has no reply slot and is answered
through the guidance lane. The batch that ENDS the turn does not join the
transcript and gets no reply: the conclusion prompt comes next.

When a batch counts as a repeat: a repeat whose answers all FAILED trips at 2
identical batches (the tool has already said why it failed); any other repeat
trips at `_runtime.stuck_streak_threshold` (default 3). For a repeat the
answers are compared too: if two batches of the unbroken run returned
different results, it is not a streak (a poll reporting 10%, then 45%, then
80% is progress, not a loop). An alternation is judged on the calls alone:
A-B-A-B is refused whatever the calls returned, so a check/wait/check/wait
poll is an alternation even when the status changes every time.

Budget exhaustion emits exactly ONCE per turn: ReAct's
conclusion node announces `max_iterations_reached` at first entry (before the
conclusion call's latency) and fires `max_iterations` (canonical `turn_end`,
outcome `iteration_budget`) once, at the completion branch where the turn
actually ends. Per-turn report state (`review_skipped`, MemAct's
`finalize_skipped`, the announce latch) resets at BOTH turn boundaries — the
ask_user boundary and the visit composition boundary (`reset_react_turn`) —
so reports and `complete_output` reflect the CURRENT turn; the emit/ledger
history keeps the full record.

Stability contract:

- **Canonical event names** (the table above) are frozen.
- **Raw step names** (the inventory constants) are stable-with-announced-renames;
  a rename is a contract revision, never a drive-by edit, and lands in
  `emit_inventory.RENAMED_STEPS` (the migration record), which holds CodeAct's
  `parse_retry_empty_response` → `parse_retry_empty` (one semantic, one name).
  All three loops emit `init` (payload: `task`) once at
  workflow entry — a RUN moment, not a turn moment (composed visit turns
  re-enter at `reason` and never re-fire it).
- **`#FALLBACK` / `#TRUNCATION` markers** in payloads are stable.
- **Error prose is NOT a contract** — key on step names, payload keys, and
  `metadata.kind`, never on error strings. Every event carries `run_id` and
`agent` (workflow id); `iteration` is set when the underlying payload carries
one (notably `cycle_start` and ReAct's `message_drained`).

### Hook-layer status events

The layer reports on itself through the same stream (raw names, no canonical
mapping):

| step | fires |
|---|---|
| `hook_steer` | a handler's injection was queued for this run |
| `hook_error` | a handler raised, returned an unsupported shape, or steered outside a run context — contained, run unaffected |
| `hook_slow` | a handler call exceeded `slow_budget_s` (a strike) |
| `hook_steer_discarded` | a gracefully completing run dropped undelivered steering (count included) |

The durable-inbox twin (loop-layer, not hook-layer): `inbox_undelivered`
fires at a run's TRUE terminal when `_runtime.inbox` still holds guidance
that landed after the loop's last drain point — e.g. `inject_guidance`
arriving while the final/conclusion LLM call was in flight (payload:
`count`, `chars`). The entries are NOT consumed or deleted: they stay in the
completed run's durable vars as the honest record of what never got
delivered. Composition handoffs (`final_next_node`) do not fire it — the
continuing run drains the inbox at its next reason boundary.

## Contract

- **Handlers never mutate loop state.** `event.data` is a deep copy of the
  emit payload (degrading to a shallow copy only if a payload is not
  deep-copyable); the only write channel is the steering return, which rides
  the durable `_runtime.inbox` (same channel as `inject_guidance`) and is
  consumed at the next reason boundary.
- **Return contract (frozen):** `None` or `""` = pure listen; `str` or
  `{"inject": str}` = steer; anything else is reported as `hook_error`.
  Handlers receive only the `HookEvent` — no runtime, agent, or executor
  references.
- **Steering is per-run and at-most-once.** Queued injections are keyed by
  run id (one workflow product serves many runs — delegate children
  included). A gracefully completing run discards undelivered steering
  loudly (`hook_steer_discarded`). Limits to know: an injection queued but
  not yet folded dies with the process, and a run that fails or is cancelled
  does not reach the discard point — its queued steering is simply never
  delivered. Hosts needing guaranteed delivery write the run store's inbox
  directly (`BaseAgent.inject_message`) — and even that channel has a
  terminal-honesty bound: guidance landing after the loop's last drain
  cannot influence the run and is reported as `inbox_undelivered` at the
  terminal, never silently completed over.
- **Failures are contained and observable.** A raising handler never kills
  the run; the failure surfaces as `hook_error` on the flat `on_step` stream
  AND as a pure-listen notification to the handlers themselves (returns
  ignored — no follow-up loops).
- **Slow handlers are benched.** Handlers run synchronously on the tick
  thread. Calls over `slow_budget_s` (default 1s) earn `hook_slow` strikes;
  at `max_slow_strikes` (default 3) the handler is disabled for the
  instance — main dispatches and notifications both stop, other handlers are
  unaffected, and the disable is reported as `hook_error`. Hard preemption
  of a hung handler is not provided (same exposure as a hanging `on_step`).
- **`on_step` is unchanged.** The flat `(step, data)` stream stays as-is.

## Seam (fleet / daemon designs)

Park/wake and cross-process message delivery are runtime-substrate events
(`emit_event` / `events_inbox` / `Runtime.steer` / `inject_guidance`). They
meet this layer when a delivered message lands in `_runtime.inbox`: the loop
fires `message_drained` as it consumes it — subscribe there for "a message
reached the agent's reasoning". Note that the loop's own bounded retry
nudges ride the same inbox, so `message_drained` means "the reasoning cycle
absorbed queued guidance", not necessarily "an external message arrived".
