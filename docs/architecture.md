# Architecture

> Updated: 2026-09-26  
> Scope: describes **what is implemented in this repository** (no roadmap claims).

Ecosystem context:
- AbstractFramework: https://github.com/lpalbou/AbstractFramework
- AbstractCore: https://github.com/lpalbou/abstractcore
- AbstractRuntime: https://github.com/lpalbou/abstractruntime

Related docs:
- [`docs/README.md`](README.md)
- [`docs/getting-started.md`](getting-started.md)
- [`docs/agents.md`](agents.md)
- [`docs/tools.md`](tools.md)
- [`docs/persistence.md`](persistence.md)
- [`docs/react-pipeline.md`](react-pipeline.md) (ReAct deep dive)

AbstractAgent is a library of **agent patterns** (ReAct / CodeAct / MemAct) built on:
- **AbstractRuntime**: durable execution (effects, waits, run control, storage, ledger)
- **AbstractCore**: tool schemas + provider-agnostic tool-calling normalization

This package intentionally keeps **UX/UI out of scope**. The `react-agent` CLI entrypoint
in this repo is deprecated and only prints a migration message (see `src/abstractagent/repl.py`).

## Repository layout

```
src/abstractagent/
  agents/        # BaseAgent + concrete agents (ReAct / CodeAct / MemAct)
  adapters/      # logic -> WorkflowSpec (effects + durable vars schema)
  logic/         # Pure prompting/parsing logic (no runtime imports)
  tools/         # Default tool bundles + agent-specific tools
  sandbox/       # Minimal local sandbox for execute_python
  repl.py        # Deprecated CLI entrypoint
```

## Layering (how the pieces fit)

```mermaid
flowchart LR
  Host[Host app / library user] -->|create + start| AgentAPI[agents/*<br/>BaseAgent + ReactAgent/CodeActAgent/MemActAgent]
  AgentAPI --> Adapter[adapters/*_runtime.py<br/>create_*_workflow()]
  Adapter -->|WorkflowSpec + Effects| RT[AbstractRuntime]
  RT -->|LLM_CALL| Core[AbstractCore]
  RT -->|TOOL_CALLS| Tools[ToolExecutor<br/>(e.g. MappingToolExecutor)]
  Logic[logic/*<br/>build_request + parse_response] <--> Adapter
  ToolDefs[logic/builtins.py<br/>schema-only ToolDefinitions] --> Adapter
  ToolsPkg[tools/*<br/>ALL_TOOLS + execute_python + self_improve] --> Tools
```

Key rule: **logic stays runtime-agnostic**; adapters are the only place that imports `abstractruntime`.

## Durable run state model (`RunState.vars`)

All workflows follow the runtime namespace conventions (enforced via `abstractruntime.core.vars.ensure_namespaces`):

- `context`: user-visible state
  - `context.task`: current task string
  - `context.messages`: durable transcript (list of message dicts)
- `scratchpad`: agent-owned loop state (iteration counters, cycle logs, plans, flags)
- `_runtime`: runtime/host controls (provider/model overrides, allowlists, inbox, tool specs)
- `_temp`: step-local scratch (LLM response, pending tool calls, etc.)
- `_limits`: canonical resource limits (`max_iterations`, trimming knobs, token budgets, …)

Message shape is produced by `_new_message(...)` helpers inside adapters (example: `src/abstractagent/adapters/react_runtime.py`).

## Workflows (what actually runs)

### ReAct workflow (`react_agent`)

Files:
- Workflow adapter: `src/abstractagent/adapters/react_runtime.py` (`create_react_workflow`)
- Logic: `src/abstractagent/logic/react.py` (`ReActLogic`)

Runtime graph (implemented):

```mermaid
flowchart TD
  init --> reason --> parse
  parse -->|tool calls| act --> observe --> reason
  act -->|ASK_USER wait| handle_user_response --> reason
  parse -->|retry: empty reply, plan followthrough, …| reason
  parse -->|empty reply, entities mentioned: silent| done
  parse -->|final answer| maybe_review
  maybe_review -->|review off or skipped| done
  maybe_review -->|review_mode on| review --> review_parse
  review_parse -->|accepted| done
  review_parse -->|revise| reason
  review_parse -->|tool calls| act
  reason -->|iteration budget reached| max_iterations
  parse -->|iteration budget reached| max_iterations
```

Highlights (code reality):
- Tool calls are parsed **only** from `response["tool_calls"]` (`ReActLogic.parse_response`); there is no parse-from-text fallback.
- The ReAct loop trace is stored under `scratchpad["cycles"]` (each cycle records `thought`, `tool_calls`, `observations`).
- Tool allowlists are computed/stored under `_runtime.allowed_tools`, and `TOOL_CALLS` effects include `allowed_tools` in payload.
- The adapter has a loop guard that can skip repeating identical **side-effect** tool calls (write/edit/execute) after a success. A batch a guard refuses without ending the turn is still answered: the proposal and one tool reply per named call ("Not run: this is the same call you made in iteration N…") join `context.messages` (a batch whose calls have no name is answered through the guidance lane), so the next request is never the previous one again. The reply's warning says what ends the turn next; a failed call's own reply is the tool's, with nothing added by the loop (see [hooks.md](hooks.md)).
- `review_mode` (default on) routes a final answer through `maybe_review` → `review` → `review_parse`; a failed verifier call accepts the held answer with a `#FALLBACK` marker.

### Delegated sub-agents (`delegate_agent`)

ReAct, CodeAct and MemAct map the schema-only `delegate_agent` built-in to a
child run of the same loop. The child starts with its own task, allowlist and
iteration budget, and inherits a fixed set of the parent's `_runtime` controls
so it behaves like the parent unless the host says otherwise:

```mermaid
flowchart LR
  Parent["Parent run<br/>_runtime: provider, model, temperature, seed,<br/>thinking, speculation, stream,<br/>max_output_tokens, tool_prompt_examples, tool_policy"]
  Palette["_runtime.delegate_substrates<br/>(host-granted profiles)"]
  Child["Child run<br/>same loop, own task + allowlist,<br/>_limits.max_iterations"]
  Parent -->|"delegate_agent(task, substrate?)"| Child
  Palette -. "substrate profile overrides<br/>provider, model, thinking, speculation" .-> Child
```

- Values the parent has set are copied; unset values stay unset, so the child
  follows the same defaults as the parent. An explicit `False` (for example
  `stream: False` or `speculation: False`) is inherited as `False`.
- `stream` keeps a delegated child's LLM calls on the same live token stream as
  the parent (see [`docs/api.md`](api.md)).
- The substrate palette does not propagate to grandchildren; each level needs
  its own grant.

### Scheduled runs (`schedule_run`)

The ReAct agent maps the schema-only `schedule_run` built-in to AbstractRuntime's `SCHEDULE_RUN` effect: work for
later (`after_s`, `at`, or `on` a trigger event) with a `task` or a reminder `note`. The host creates the one-shot
automation; the scheduled run joins the same conversation by default.

```mermaid
flowchart LR
  Agent["ReAct run<br/>_runtime.allowed_tools"]
  Effect["SCHEDULE_RUN<br/>tools = request ∩ allowlist,<br/>never schedule_run"]
  Host["host handler<br/>(Runtime.set_schedule_run_handler)"]
  Wake["one-shot automation<br/>new turn of the same session"]
  Agent -->|"schedule_run(after_s | at | on, task | note, notify?)"| Effect
  Effect --> Host
  Host --> Wake
```

- The scheduled run gets at most the agent's allowed tools; `tools` narrows them, and `schedule_run` is never passed
  on. A call outside the run's allowlist is refused as a tool error without reaching the host.
- `notify` defaults to true for a note, so a reminder reaches the person as a notification, and to false for a task.
- The tool result carries the created automation's id; archiving that automation before it fires cancels the run.

### Public conversation (opt-in, ReAct)

With `conversation={"enabled": True}` (or `_runtime.conversation.enabled`), the `parse` node accepts one leading
`<public_update>` block from the model's explicit public content. An accepted update becomes a durable `EMIT_EVENT`
named `public_update`; when the same response proposes tool calls, the update is bound to those exact calls and
travels on the `TOOL_CALLS` effect as `public_action`, which AbstractRuntime exposes on the approval wait.

```mermaid
flowchart LR
  Reason["reason<br/>LLM_CALL"] --> Parse["parse<br/>leading public_update block"]
  Parse -->|"EMIT_EVENT public_update"| Ledger["durable ledger<br/>+ loop hooks"]
  Parse -->|"tool calls + binding<br/>(call ids, argument hashes)"| Act["act<br/>TOOL_CALLS + public_action"]
  Act --> Approval["Runtime approval wait<br/>details.public_action"]
  Act -->|"ask_user + importance,<br/>timeout_s, fallback"| Ask["ASK_USER<br/>payload.question"]
```

- Reasoning and tool results are never mined for updates; rejected blocks emit `public_update_rejected` with a code.
- A new proposal, changed arguments or a verifier replacement never reuses an earlier explanation.
- An expired clarification is recorded as a host instruction (`question_expired`), never as the person's answer.
  See [`docs/public-conversation.md`](public-conversation.md).

### CodeAct workflow (`codeact_agent`)

Files:
- Workflow adapter: `src/abstractagent/adapters/codeact_runtime.py` (`create_codeact_workflow`)
- Logic: `src/abstractagent/logic/codeact.py` (`CodeActLogic`)

Behavior highlights:
- On models without native tool calling, a fenced ` ```python ... ``` ` block in the reply is executed as
  `execute_python` (`execute_code_node` in `src/abstractagent/adapters/codeact_runtime.py`); native-tools
  models use tool calls only (see [`docs/agents.md`](agents.md)).
- Optional `plan_mode` and `review_mode` are implemented for CodeAct (plan nodes + reviewer nodes in the same adapter).

### MemAct workflow (`memact_agent`)

Files:
- Workflow adapter: `src/abstractagent/adapters/memact_runtime.py` (`create_memact_workflow`)
- Logic: `src/abstractagent/logic/memact.py` (`MemActLogic`)

MemAct uses runtime-owned Active Memory:
- `init` ensures memory exists (`abstractruntime.memory.active_memory.ensure_memact_memory`)
- the workflow injects memory blocks into the system prompt and updates memory during finalization

## Tools and built-ins

See [`docs/tools.md`](tools.md).

Important “schema-only” built-ins are defined in `src/abstractagent/logic/builtins.py` and mapped to runtime effects
inside the adapters (ask_user/memory/vars/delegate).

`open_attachment` is also defined in `src/abstractagent/logic/builtins.py` and is included by default in all agents,
but it is executed as a runtime-owned tool by AbstractRuntime’s AbstractCore integration (see [`docs/tools.md`](tools.md)
and [`docs/faq.md`](faq.md)).
