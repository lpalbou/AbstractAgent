# Changelog

## [Unreleased]

## [0.7.0] - 2026-11-29

In short, for someone running a ReAct agent:

- **A repeated failed call is answered with what happened the first time.** When the model sends again,
  unchanged, a call that has just failed, the agent still does not run it a second time. The model now gets a
  reply in the place of the result: which iteration the call ran in, the error it returned then and the last
  line of its stderr (each quoted only when it is one short line, never cut), and that the call runs again once a
  different call has been made.
- **The model is warned before a turn is ended for repeating.** That reply says what ends the turn next: the
  same response once more, the same response coming back later in the turn, or any other repeated call once
  the turn has given all its first warnings. Until now a repeat could be refused with no reply, and some of
  these stops came with no earlier notice. (Two cases keep no warning; they are listed below.)
- **After a failed call the model reads the tool's own error and nothing else.** The note the loop added after
  a first failure (a cause and a fix chosen by matching keywords in the error text) is removed, because it
  could not be made accurate for every tool.
- **Removed, which is why this is 0.7.0: the hook events `tool_failure_hint` and `tool_failure_hint_error`.** A
  hook registered for either is never called. To see failed calls, listen to `tool_executed` and read
  `success`. To see refused repeats, listen to `stuck_streak` and `parse_repeat_tool_calls`. The functions
  `diagnose_tool_failure`, `classify_tool_error` and `render_hint_block` are removed from
  `abstractagent.adapters.tool_failure_hints` with no replacement.
- **When a call counts as a repeat is unchanged**: by default a batch whose every call failed, sent twice in
  a row; any other batch sent three times in a row with the same results; or two batches alternating A-B-A-B. The
  `stuck_streak` event and its `action` values are unchanged too. One correction: list arguments are compared
  whole, so two calls that differ only after the 25th item of a list are no longer taken for the same call.
- **Dependencies are unchanged**: `abstractcore[tools]>=2.33.0` and `abstractruntime>=0.19.0`.

The detail, for hosts and hook authors. All of it is about the ReAct loop; [docs/hooks.md](docs/hooks.md)
has the full text.

- **The reply to a refused repeat.** When the loop refuses to run an identical batch again without ending the
  turn (the stuck-streak guard, or the side-effect repeat guard), the model's proposal and one tool reply per
  named call join the transcript, so the next request always differs from the previous one. Previously the
  model was warned once per pattern through a guidance message, and later repeats were refused without a
  reply.
  - A call that ran before and failed reads "Not run: this is the same call you made in iteration 19, which
    failed.", then "Its error was: …" and, for a shell result whose whole stderr is at hand (`stderr`, or
    `stderr_preview` with `stderr_truncated: false`), "Its stderr ended with: …", then "Its result is the
    reply to that call, above." The error and the stderr line are each quoted only when they are one line of
    text of at most 400 characters, never cut.
  - A call that ran before and succeeded reads "Not run: this is the same call you made in iteration 19. Its
    result is the reply to that call, above."
  - If the verifier forced a call since that run, nothing is quoted (the earlier result may be out of date):
    "Not run: you already sent this exact call in this turn." Two alternating responses read "Not run: you
    are alternating between the same two responses."
  - The batch's first reply then says what to do. For a call that ran: "It runs again after a different call.
    Make that call, or answer with what you have. If you are waiting for something external to change (a job,
    a build, a service), say so in your answer and stop: repeating the call does not make the wait shorter."
    Otherwise: "Make a different call, or answer with what you have." No count is stated.
  - A refusal reply carries `metadata.success: false` and `metadata.executed: false`. The verifier's evidence
    and the call ids a public update may cite leave it out.
  - A detection no longer adds an `operator_guidance` message and no longer emits `inbox_drained`. Hooks that
    watched `message_drained` for it should watch `stuck_streak`, or `parse_repeat_tool_calls` for the
    side-effect guard. The exception is a batch whose calls have no name: it has no reply slot, so its answer
    still goes through the guidance message.
  - Visit lane (`_runtime.suppress_loop_tail`): the batch's first reply reads "That attempt has already been
    made, so it was not repeated. Try a different approach, or reply now with what you already have — in your
    own words."; its other replies only the first sentence. It no longer claims "returned the same result".
  - Cost: a refused proposal is recorded with its arguments, so a model that repeats a large call adds that
    call to the conversation once per refusal (two by default before the stop; three for a side-effect call
    that had succeeded, which its own guard refuses one repeat earlier).
- **What the warning says before each stop.** The warning is on the batch's first reply.
  - A pattern's detections are counted for the whole turn, and the third one ends the turn. First refusal:
    "Do not repeat this response: if you keep sending it, this turn is ended and you will have to conclude
    with what you have." Second: "Last warning: if your next response repeats this one unchanged, this turn is
    ended and you will have to conclude with what you have. Later in this turn it can run again after a
    different call, but it has no warning left: where you would be warned about it again, the turn is ended
    instead."
  - With an explicit `_runtime.stuck_streak_hard_threshold`, a refusal one batch short of it says "If your
    next response repeats this one unchanged, this turn is ended and you will have to conclude with what you
    have."
  - `_runtime.stuck_nudge_max_per_turn` (default 3; 0 or a negative number disables it) is now documented in
    `docs/hooks.md`: a turn gives a first warning to that many distinct patterns and ends, with no reply, on
    the first detection of any other one (for example the fourth of four unrelated calls that each fail once
    and are each retried once). The refusal that gives the last first warning says so: "No other response will
    get a first warning in this turn: if a different call is repeated, or two responses alternate, to the
    point of a first warning, the turn is ended instead." Previously that stop came with no earlier notice.
  - The counts start again when an `ask_user` question is answered or expires. A run whose allowed tools
    include `ask_user` reads, after the last warning or the sentence about first warnings, "A question you put
    to the person, once answered or expired, resets this."
  - The side-effect guard never ends the turn, so its reply carries no warning of its own. When the
    stuck-streak guard would end the turn on the next identical response, the side-effect guard's reply says
    so: "This response has had its last warning: if your next response repeats it unchanged, this turn is
    ended…", "This turn has no first warning left: if your next response repeats this one unchanged, this turn
    is ended…", or "If your next response repeats this one unchanged, this turn is ended…".
  - Two cases still end a turn with no warning before it: the visit lane, whose replies carry none, and a
    `stuck_streak_hard_threshold` that a pattern already meets when it is first detected (for example one set
    equal to `stuck_streak_threshold`, for a repeat that did not fail): the turn ends on that first detection.
- **A failed call's reply is the tool's reply.** The diagnosis ReAct appended after a failed tool call, sent as
  an "[Operator guidance — this amends the task…]" message, is removed and nothing replaces it: what a failure
  means is the tool's to say. A repeat of a failed call is still refused one repeat earlier than other repeats.
  - **Removed hook events**: `tool_failure_hint` and `tool_failure_hint_error` are no longer emitted, and the
    `tool_hint_sigs` scratchpad key is gone.
  - **Removed from `abstractagent.adapters.tool_failure_hints`**: `diagnose_tool_failure`,
    `classify_tool_error`, `render_hint_block` and the error-class tables. The module keeps
    `output_reads_as_error`.
- **"The same call" means the same call.** The repeat guards compared only the first 25 items of a list
  argument, so calls that differed later in a list were refused as repeats. Lists are now compared whole.

## [0.6.1] - 2026-11-10

- **Dependency floor**: AbstractRuntime 0.19.0 (was 0.17.0), in the base install and the `apple` and `gpu` extras.
  AbstractRuntime 0.19.0 exports `DEFAULT_MAX_ITERATIONS`, which every loop now imports, and makes the entity home's
  Stop fence a required argument (`open_entity_runtime(..., fence=)`). AbstractCore stays at
  `abstractcore[tools]>=2.33.0`; AbstractRuntime 0.19.0 itself requires AbstractCore 2.35.0.

- **Default iteration budget 50, read from the runtime** (operator 2026-11-08: "By default, set it to 50
  everywhere"): every no-value default in the ReAct, CodeAct and MemAct loops and agents (`ensure_*_vars`,
  `resolve_max_iterations`, the `max_iterations` parameters) now reads AbstractRuntime's `DEFAULT_MAX_ITERATIONS`
  (50; was a copied 20). Needs AbstractRuntime 0.19.0, which exports the name.
- **A delegated sub-agent is never wider than its parent**: `delegate_agent` without a `max_iterations` argument
  used to give the child `max(parent, default)`, so a parent limited to 7 delegated a child of 50 (20 before the
  default moved). The child now runs with the parent's limit, in ReAct, CodeAct and MemAct. A `max_iterations`
  argument the model passes can only narrow it: the child gets the lower of the two (parent 7, argument 10000: 7;
  parent 50, argument 12: 12), so recursion can no longer widen the tree. An entity run's operator ceiling
  (`_limits.max_iterations_ceiling`) is carried into every delegated child and caps it. One rule for the three loops
  (`generation_params.delegated_child_limits`). The tool's description says the argument is at most the parent's
  budget and no longer promises a minimum.
- **The agent can stay out of a message addressed to entities** (operator 2026-11-09): when the person's message
  mentions entities, the gateway writes `_runtime.mentions` at `POST /runs/start` and tells the agent the entities
  answer for themselves. An empty ReAct reply is then the agent's deliberate "nothing to add": the turn completes with
  an empty answer, no "Your previous response was empty" retry, no verifier pass, no assistant message in the
  transcript, and one run-scoped `stayed_silent` ledger event ("stayed silent: the mentioned entities answer"; hook
  step `parse_silent`). A thinking model's reasoning is never shown in place of the answer it chose not to give.
  Without mentions an empty reply is retried as before. See [docs/hooks.md](docs/hooks.md).
- **Tests open the entity home with its Stop fence**: AbstractRuntime 0.19.0 makes `open_entity_runtime(fence=)` required
  (the Stop fence), so the two visit tests that open a real home (`test_history_monster_clamp`,
  `test_react_visit_merge`) failed with a missing argument. They admit the test home's fence
  (`LifecycleFence.admit(home_dir)`), as AbstractRuntime's own tests do, and open the home's memory with its task queue
  (`MemorySystem(..., task_queue=True)`: AbstractMemory 0.5.0 refuses an unauthored birth on a home without one).
  Test-only; the runtime keeps no default.

## [0.6.0] - 2026-11-03

- **Dependency floors**: AbstractRuntime 0.17.0 (was 0.16.0) and AbstractCore 2.33.0 (was 2.30.0), in the base install and the `apple` and `gpu` extras. AbstractRuntime 0.17.0 reports a public update's `update_kind` in replay and interrupts, never fails, a run when its host stops.

- Public updates are typed by the model: the `<public_update>` block accepts
  `"kind": "progress" | "finding"` ("finding" for a fact or piece of evidence it established,
  "progress" for what it is doing). The `public_update` event and cycle record carry `kind`; an
  update without it is recorded as `"progress"`, and any other value is rejected with
  `invalid_kind`. The public-update instruction in the system prompt gains one line describing
  the field. See [docs/public-conversation.md](docs/public-conversation.md).

## [0.5.0] - 2026-11-02

- **Dependency floor**: AbstractRuntime 0.16.0 (was 0.12.0), in the base install and the `apple` and `gpu` extras. 0.16.0 is the first AbstractRuntime that carries `public_action` into tool approval waits and enforces conversational `ASK_USER` question policies (essential questions, timed clarifications with a declared fallback). AbstractCore stays at `abstractcore[tools]>=2.30.0`; AbstractRuntime 0.16.0 itself requires AbstractCore 2.32.0.

- Opt-in ReAct action proposals forward their same-cycle public explanation to approval waits as
  `public_action`, bound to the exact proposed call identities and arguments. Sequential queue
  splits retain only their own call IDs; later proposals and verifier replacements cannot reuse
  an older explanation. Uses the ordinary continuation, without another inference call.

- ReAct supports opt-in public conversation updates via `ReactAgent.start(conversation={"enabled": True})`
  or `_runtime.conversation.enabled`. Explicit public messages from the ordinary continuation are
  recorded as durable `public_update` events with source call identities; private reasoning is
  never used to generate them. Conversational `ask_user` arguments can declare essential questions
  or timed clarifications, and expired fallbacks remain host instructions rather than user answers.

## [0.4.0] - 2026-10-27

- **Dependency floors**: AbstractRuntime 0.12.0 (was 0.7.0 in 0.3.19; 0.12.0 is the first published AbstractRuntime with `SCHEDULE_RUN`) and AbstractCore 2.30.0 (was 2.25.0), in the base install and the `apple` and `gpu` extras.
- `schedule_run` builtin (framework backlog 1045, ReAct agent): schedules a run for later (`after_s`, `at`, or `on` a trigger event) with a `task` or a reminder `note`, in the same conversation by default. Mapped to AbstractRuntime's `EffectType.SCHEDULE_RUN`; the scheduled run gets at most the agent's allowed tools and never `schedule_run` itself (recursion-blocked like `delegate_agent`). Optional `notify` (default true for a note, false for a task): the scheduled run's answer reaches the person as a notification. Requires AbstractRuntime 0.11.0 or newer and a host that registers `Runtime.set_schedule_run_handler`. See [docs/tools.md](docs/tools.md).

## [0.3.19] - 2026-10-08

- ReAct repairs rejected tool calls: when AbstractCore reports `metadata.tool_call_error` (`invalid_tool_syntax` or `unavailable_tool`) and accepted no call, the model is asked again with the available tool roster and pointed at the tool-calling format of the request's own instructions (no text syntax of its own, so a native tool-calling model is never taught one). At most two retries per turn (`reset_react_turn` resets the budget), within the iteration limit; the third rejection raises an actionable error. Accepted tool batches are never retried. Emit `parse_retry_tool_format` `{cycle, attempt, code}` (declared in the emit inventory and docs/hooks.md).

## [0.3.18] - 2026-10-05

### Security
- **`execute_python` runs inside the run's OS sandbox** (AbstractFramework round 12). It accepts the hidden `_sandbox`
  argument AbstractRuntime stamps with the run's effective workspace set and runs `python -c` through
  `abstractcore.tools.sandbox` (macOS `sandbox-exec`, Linux `bwrap` or Landlock), starting in the run's private
  workspace with the host's scrubbed environment and a private `TMPDIR`. Before, the snippet ran with the host
  process's whole filesystem and environment: a run whose policy refused a folder could read it from Python. With no
  sandbox on the host, or an AbstractCore without one, the call returns `success: false` with one sentence and runs
  nothing (the run continues). The result carries `sandbox` and `sandbox_line`. Library use without a host policy is
  unchanged.

### Changed
- Requires `abstractcore>=2.25.0` (base `[tools]`, `apple` and `gpu` profiles): the command sandbox.

## [0.3.17] - 2026-09-28

### Fixed
- **ReAct sends THE runtime history window when the host asks for it** (runtime re-gate, 2026-09-28; operator ruling,
  ADR-0026). When `_runtime.history_window_tokens` is set — AbstractRuntime 0.7.0's entity visit BRIDGE sets it to
  50,000 — every model request of the loop (reason and the max-iterations conclusion) carries
  `abstractruntime.session_history.window_transcript(context.messages)`: the newest whole turns up to that many tokens,
  a tool result kept with its turn, and a labeled `[#TRUNCATION: ...]` line when older turns were dropped. The window's
  report is recorded at `_runtime.session_history`. The durable `context.messages` stays whole. The turn in progress
  starts at `_runtime.history_window_turn_start` (set by the host) and is kept whole, so an `ask_user` answer or
  operator guidance inside it never splits off the turn's own question and tool results. Before, the visit sent
  its whole transcript on every call: after 12 turns of ~10k tokens the request was ~117k tokens, and the 2026-08-01
  poisoned tool result (495k characters, clamped to 200k) rode every later turn. Now a poisoned turn drops out of the
  request once a newer turn exists. Unset (plain task runs): the whole transcript, as before.

### Changed
- Requires `AbstractRuntime>=0.7.0` (base, `apple` and `gpu` profiles): the window is `window_transcript` from 0.7.0.
  With an older AbstractAgent, runtime 0.7.0's entity visit still completes the turn but sends the whole transcript,
  logs a warning and records `window_applied: false, reason: "agent_too_old"`.

## [0.3.16] - 2026-09-27

### Removed
- The "announced tool use" text heuristic added in 0.3.15 (`adapters/announced_calls.py`, the `_runtime.check_unrunnable_calls`
  switch, the one-time corrective re-prompt, the `no_tool_call` stop reason and the conclusion-path announcement drop) is removed from
  ReAct, CodeAct and MemAct, together with its tests and docs. The loops behave as in 0.3.14: a reply without a tool call is the step's
  answer, subject only to the pre-existing followthrough nudge (`_runtime.check_plan`, unchanged since before 0.3.14). Reason: the
  heuristic inferred intent from English wording; on real runs it fixed one model's occasional stop but could replace a correct answer
  that ends on a promised follow-up with an error, and it had no reachable switch for gateway workflows. The underlying cause of the
  stop (MLX prompts diverging from the model's chat template) is fixed in AbstractCore 2.16.1.
- The `jinja2` test extra and the vendored Qwen3.6 chat-template fixture that only served that heuristic's tests.

### Kept from 0.3.15
- The CodeAct/MemAct `normalize_thinking` crash fix.

## [0.3.15] - 2026-09-26

### Fixed
- **A reply that announces tool use without calling a tool is no longer the final answer** (ReAct, CodeAct, MemAct). With Qwen3.x on MLX the model often ended a step with one sentence ("I have strong material. Let me verify … before writing the digest.") and the run completed without doing the work. A short reply that ENDS on such an announcement, and a reply whose tool calls could not run (unknown tool name, a call cut off mid-parameter, calls left in the thinking block that AbstractCore could not recover), is now re-prompted ONCE: the failed reply, reasoning included, is quoted verbatim in the corrective user message (Qwen3.5/3.6 templates strip `<think>` from assistant history turns), which asks the model to call the tools now or answer directly. The re-prompt call is recorded in the ledger (`_runtime_observability.reprompted` on the `LLM_CALL` payload). If the second reply fails the same way, or no iteration is left, the step ends with a visible error and `stop_reason.code = "no_tool_call"` in all three loops (ReAct concludes from what the run already has). Neither the announcement nor tool markup is ever published as the answer. Genuine short finals ("Done.", refusals, questions, "Let me summarize: …", "… unless you say otherwise") are not re-prompted. Switches: `_runtime.check_plan` (announcements) and `_runtime.check_unrunnable_calls` (markup), independent. English only for announcements (backlog 0033).
- ReAct's older long-reply followthrough check stays a soft nudge and never ends a step with an error.
- ReAct's long-reply soft nudge fires at most once per step: when the model sends a no-call reply again after the nudge, that reply is the answer. A model that repeated a legitimate long answer was nudged on every iteration until the budget ran out.
- The ReAct conclusion path never publishes an announcement or tool markup as the answer. When it falls back to the progress report, tool markup is stripped and the thought of a cycle whose reply was an announcement or unrunnable markup is left out. The CodeAct/MemAct budget terminals no longer pick a re-prompted reply or a turn that carried tool calls (pre-call narration) as the agent's last words.
- On the last iteration, a reply that announces tools or carries tool calls that cannot run stops the turn with `stop_reason.code = "no_tool_call"` and `budget_exhausted: true` in ReAct, CodeAct and MemAct alike.
- Announcement detection also recognises "Okay, fetching …", "Time to check …" and "I just need to read …".
- **Crash fix for 0.3.13 and 0.3.14 users:** CodeAct and MemAct crashed with a `NameError` when a host-granted `delegate_agent` substrate profile set `thinking` (`normalize_thinking` was called without being imported).

### Added
- `jinja2>=3.1` in the `test` and `dev` extras: a test renders a vendored copy of the Qwen3.6 chat template to prove the quoted reply reaches the prompt.
- Tool calls AbstractCore recovered from the thinking block (`metadata.tool_calls_from_reasoning`) are counted in the ReAct `parse` / `parse_tool_calls` events, the cycle entry, the report and an `info` notice; CodeAct and MemAct add `from_reasoning` to `parse_tool_calls`.
- New events: `parse_reprompt`, `parse_reprompt_failed` (all loops), `parse_reprompt_skipped`, `conclusion_announcement_dropped` (ReAct). `parse_retry_plan_only` still fires for announcements.

## [0.3.14] - 2026-09-26

### Changed
- Raised the AbstractRuntime floor to `AbstractRuntime>=0.5.0` across the base, `apple` and `gpu` install profiles (the runtime release with live token deltas). AbstractRuntime 0.5.0 brings AbstractCore 2.16.0 or newer with it; the direct `abstractcore[tools]>=2.13.41` floor is unchanged.

### Added
- **Delegated children stream too.** `delegate_agent` children in ReAct, CodeAct and MemAct inherit the parent's `_runtime.stream`, so a run that streams its replies to a live view keeps streaming when the agent delegates. An explicit `False` is inherited as well; an unset value stays unset. Needs AbstractRuntime 0.5.0 (live token deltas).

### Documentation
- `docs/troubleshooting.md` collects symptom-first fixes; `docs/architecture.md` shows the full ReAct graph (review nodes included) and the `_runtime` controls delegated sub-agents inherit; `docs/api.md` documents the `stream` slot.

## [0.3.13] - 2026-09-23

### Changed
- Raised dependency floors to `abstractcore[tools]>=2.13.41` and `AbstractRuntime>=0.4.32` across the base, `apple` and `gpu` install profiles. The agent loops rely on runtime 0.4.32 for turn grounding (`abstractruntime.turn_grounding`), run cancellation that stops in-flight effects, and speculation inheritance.
- **Default `max_iterations` is 20** for `ReactAgent`, `CodeActAgent`, `MemActAgent`, the adapters' scratchpad seeds and `resolve_max_iterations`, matching the runtime Agent node. Explicit workflow or host values still win, and an explicit `max_iterations=0` is honoured instead of falling back to the default.
- **`delegate_agent` children inherit the parent's iteration budget** (20 as the floor) instead of a fixed 10. An explicit `max_iterations` tool argument wins. Children also inherit the parent's effective provider/model, sampling, `thinking`, `speculation`, output cap and approval policy.
- **`ReactAgent` `review_mode` is on by default** (as in CodeAct): a candidate final answer is checked by a verifier, and an incomplete one re-enters the tool loop with the verifier's suggested tool calls. A verifier failure degrades to accepting the answer with a `#FALLBACK` warning. Set `review_mode=False` to skip the extra verifier call.
- **Prompt-prefix stability across all three loops.** The iteration counter, scratchpad, plan and drained guidance no longer live in the cached system prompt. In a tool loop, the loop-position line (`[loop] iteration N of M.`, plus any `[budget]`/`[plan]` lines) is appended once to the durable transcript, marked `_af_synthetic: "loop_tail"`, so iteration N's prompt is an exact prefix of iteration N+1's. On a conversational turn, the position line is dropped and only actionable content (`[budget]`, `[plan]`) is merged into the user message.
- **Byte-stable turn grounding.** ReAct, CodeAct and MemAct stamp the runtime grounding envelope (`<runtime_metadata>…</runtime_metadata>`) into the durable user turn once, at the `reason` boundary, through `abstractruntime.turn_grounding.stamp_user_turn_grounding`. What a turn is sent with is what is stored and replayed, so prefix caches restore the whole previous prompt. Hosts that replay their own transcript can pass the stamped message back unchanged: ReAct compares the turn's text, not its bytes, and does not append the task twice.
- The tool-batching rule in the loop prompts is target-scoped: never batch two calls on the same target; calls on independent targets may share one turn (the runtime runs a batch in order).
- Assistant tool-call messages keep the model's reasoning `content`, and the scratchpad is no longer duplicated into the system prompt. Bounded previews carry a `#[WARNING:TRUNCATION]` marker.
- MemAct is labelled **experimental** in the docs and API.
- The deprecated `react-agent` script no longer reads `ABSTRACTCODE_PROVIDER` / `ABSTRACTCODE_MODEL`. Agent loops read no behaviour environment variables; provider, model and gates come from run vars.

### Added
- **Run-scoped speculation (MTP) controls.** `_runtime.speculation` (`False`, `True`, or a Core dict such as `{"mode": "native_mtp", "num_draft_tokens": 2}`) is forwarded on every LLM call of ReAct, CodeAct and MemAct and inherited by delegated children. Explicit Off and a host-granted delegate substrate profile's `speculation` take precedence; Core owns defaults, capability checks and execution.
- **Native-loop registry for gateway bundles** (`adapters/native_loop_registry.py`), exported at the top level: `audit_native_loop_manifest`, `materialize_native_loop_spec`, `build_native_loop_manifest`, `pack_native_loop_bundle`. A manifest without `metadata.allowed_tools` materializes with the host default tool set. Operator scripts: `scripts/build_native_loop_bundle.py` and `scripts/verify_native_loop_gateway_import.py`.
- **Loop hooks** (`LoopHooks`, `HookEvent`, `DEFAULT_EVENT_MAP`): listen, steer and capture across all three loops, including `init`, `tool_proposed`, `inbox_drained`, `inbox_undelivered` and a single terminal event per turn. See `docs/hooks.md`.
- **ReAct planning:** the `update_plan` builtin keeps a checklist in the scratchpad and renders it on the loop tail.
- **`read_skill` builtin** (schema-only) for progressive disclosure of attached skills, and a fixed `_runtime.skills_block` prompt slot.
- **Delegate substrate palette:** `delegate_agent` accepts an optional `substrate` naming a host-granted profile (provider, model, `thinking`, `speculation`).
- **Composition helpers for hosts:** `create_react_workflow(final_next_node=...)`, `reset_react_turn(run_vars)` and `reset_react_task(run_vars)`, `_runtime.turn_id` / `_runtime.llm_payload_extras` pass-through, `_temp.turn_captures`, and `_runtime.suppress_loop_tail` to keep task-agent chrome out of conversational lanes.
- **Loop safety and telemetry:** stuck-streak termination for repeated identical tool batches (`adapters/progress.py`), `mcp::` tools covered by the repeat guard, a one-shot `context_warning` event when token use nears the model window, `prompt_cache` telemetry and `call_id` on `parse` / `observe` payloads, a machine-readable terminal `outcome` in `complete_output`, and visible allowlist pruning (`_runtime.allowlist_pruned`).
- **Tool-result media (ReAct):** a successful tool result whose output declares a `media` list (paths or `{"$artifact": id}` refs, for example a camera capture) is attached to the next model call, so the agent sees what its tools captured (at most 6 items per turn).
- Streaming pass-through (`_runtime.stream`), `max_output_tokens` on all three facades, `abstractagent.agents.unattended` (`unattended_allowlist`, `unattended_runtime_overrides`) and `abstractagent.metrics.prefix_reuse` (`measure_prefix_reuse`, `prefix_reuse_report`).

### Fixed
- Tool calls announced without ids get one id (`call_1`, `call_2`, …) shared by the assistant message and the executed batch, so tool results pair with their calls instead of being reported as missing and folded into a user message. Synthesized carrier messages are marked `_af_synthetic: "tool_result"` so the runtime never grounds them as the user's turn.
- CodeAct and MemAct transcripts are valid on strict providers (native OpenAI) from the second iteration onward; multi-turn `ask_user` runs no longer fail on native OpenAI.
- The review verifier schema is accepted by OpenAI strict-mode validators.
- `delegate_agent` cannot widen its child's tool grant beyond the parent's, and explicit budgets of 0 are no longer widened.
- Repeated identical tool batches no longer replay stale results; a MemAct finalize failure keeps the held answer; CodeAct resets its empty-retry streak after a success and only runs fenced code on action replies.
- `thinking` free-form strings are normalized instead of failing at the provider boundary, and string `prompt_cache_binding` values are sent as `prompt_cache_key`.
- Steering state no longer crosses task boundaries, and hook steering is discarded for failed runs.

### Removed
- `$act_only` reference rendering of tool observations: every tool result is rendered as plain content. `ToolDefinition.act_only` has no effect in the agent loops.
- MemAct constructor options that had no effect.

## [0.3.12] - 2026-06-14

### Changed
- Raised Core and Runtime dependency floors to `abstractcore>=2.13.38` and `AbstractRuntime>=0.4.29` across base, Apple, and GPU install profiles.
- Agent generation-param normalization now preserves explicit Core `thinking` controls alongside temperature, seed, media policy, and prompt-cache binding defaults.

## [0.3.11] - 2026-06-03

### Changed
- Raised Core and Runtime dependency floors to `abstractcore>=2.13.32` and `AbstractRuntime>=0.4.27` across base, Apple, and GPU install profiles.

## [0.3.10] - 2026-05-31

### Changed
- Collapsed the hardware profile surface to `abstractagent[apple]` and `abstractagent[gpu]`, matching Runtime's base/Apple/GPU install policy. The Apple/GPU profiles now cascade to AbstractCore's full local-engine aggregates through Runtime's `apple` and `gpu` profiles.
- Raised Core and Runtime dependency floors to `abstractcore>=2.13.31` and `AbstractRuntime>=0.4.26` across the base and hardware profile extras.

## [0.3.9] - 2026-05-29

### Changed

- Raised Core and Runtime dependency floors to `abstractcore>=2.13.30` and `AbstractRuntime>=0.4.25` across the base and hardware profile extras.

## [0.3.8] - 2026-05-26

### Changed

- Raised Core and Runtime dependency floors to `abstractcore>=2.13.28` and `AbstractRuntime>=0.4.23` across the base and hardware profile extras.

### Fixed

- Media generation parameter handling now keeps `prompt_cache_binding` scoped to text generation so generated-media calls do not receive brittle cache-only arguments.

## [0.3.7] - 2026-05-09

### Changed

- Re-release to pick up abstractruntime>=0.4.9 on PyPI (previous release CI ran before CDN propagation).

## [0.3.6] - 2026-05-09

### Changed

- Raised Runtime dependency floors to `AbstractRuntime>=0.4.9` so Agent
  installs inherit Runtime's base AbstractMemory contract for KG-aware
  workflows.

## [0.3.5] - 2026-05-09

### Changed

- Raised base and hardware-profile dependency floors to `abstractcore>=2.13.12`
  and `AbstractRuntime>=0.4.8` after the Core/Runtime install-profile alignment.
- Added packaging regression coverage for the base dependencies and
  `apple`/`gpu`/`all-apple`/`all-gpu` profile cascades.

## [0.3.4] - 2026-05-08

### Fixed

- Set AbstractCore and AbstractRuntime dependency floors to currently published
  PyPI versions so CI, editable installs, and trusted-publishing releases can
  resolve dependencies in clean environments.

## [0.3.3] - 2026-05-08

### Added

- Added GitHub Actions CI for Python 3.10 through 3.12 with pytest and package
  build checks.
- Added a trusted-publishing release workflow for tagged or manually dispatched
  releases, including version/changelog validation, distribution artifacts,
  PyPI publication, and GitHub Release creation.
- Added an AbstractAgent GitHub bug report template.
- Added a `test` optional dependency extra for CI and release validation.

## [0.3.2] - 2026-05-08

### Changed

- Added native install-profile cascade extras:
  `abstractagent[apple]`, `abstractagent[gpu]`,
  `abstractagent[all-apple]`, and `abstractagent[all-gpu]`.
- Raised optional Core/Runtime profile floors to `abstractcore>=2.13.12` and
  `AbstractRuntime>=0.4.8` so Agent aggregates align with Gateway deployment
  profiles.

## [0.3.1] - 2026-02-04

### Added

- New user-facing docs entrypoints and references:
  - `docs/getting-started.md`, `docs/api.md`, `docs/faq.md`, `docs/README.md`
  - `CONTRIBUTING.md`, `SECURITY.md`, `ACKNOWLEDMENTS.md`
- LLM repo maps: `llms.txt`, `llms-full.txt`

### Changed

- Documentation refresh to match current code behavior (including `open_attachment` runtime-owned attachment reading).
- ReAct “plan-only followthrough” retry heuristic is enabled by default (disable with `_runtime.check_plan=false`).

### Fixed

- `create_memact_agent(...)` correctly wires `tool_executor=` into `create_local_runtime(...)`.
- CodeAct fenced-code execution now includes `allowed_tools` in the `TOOL_CALLS` effect payload (consistent allowlist enforcement).
- `manual_agent_demo.py` is self-contained (no missing `abstractagent.ui` dependency).

## [0.3.0] - 2026-01-06

### Added

- MemAct agent pattern (agent + logic + runtime adapter):
  - `src/abstractagent/agents/memact.py`
  - `src/abstractagent/logic/memact.py`
  - `src/abstractagent/adapters/memact_runtime.py`
- Manual LMStudio evaluation harness: `src/abstractagent/scripts/lmstudio_tool_eval.py`

## [0.2.0] - 2025-12-17

### Added

- Initial agent patterns and durable workflow adapters:
  - ReAct: `src/abstractagent/agents/react.py`, `src/abstractagent/adapters/react_runtime.py`
  - CodeAct: `src/abstractagent/agents/codeact.py`, `src/abstractagent/adapters/codeact_runtime.py`
- Common agent API: `src/abstractagent/agents/base.py`
