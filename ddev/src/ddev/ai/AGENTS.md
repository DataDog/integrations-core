# Togo

These rules supplement the [repository guidelines](../../../../AGENTS.md).

Togo is ddev's harness for multi-step AI workflows. A run executes one flow: a set of phases ordered by their
dependencies, where some phases are deterministic code and others are driven by LLM agents. Checkpoints let an
interrupted run resume. Its first flows build Datadog Agent integrations.

## Components

- **PRD**: the product requirements document every flow receives as input. It states what the result must do.
- **Flow**: YAML that declares a flow's inputs, its phases and their dependencies, and the agents and prompts those
  phases use. `config/` loads, validates and resolves flows before a run starts.
- **Orchestrator** (`runtime/orchestrator.py`): runs the phases of a resolved flow in dependency order on the event
  bus. It owns the run's resources, timeouts, shutdown, checkpoints, resume and terminal outcome.
- **Phase** (`phases/`): one unit of work with a fixed lifecycle. A deterministic phase does its work in code. An
  agentic phase owns an agent and runs its tasks in order: each task is a prompt plus an optional goal that an
  independent reviewer checks, retrying up to a configured number of attempts.
- **ReAct process** (`react/`): the loop behind a single task. It sends a prompt to the agent, runs the tools it
  calls, returns the results and repeats until the agent stops calling tools.
- **Agent** (`agent/`): a model behind the provider-neutral `BaseAgent` and `AgentProvider` interfaces, implemented
  by one adapter per provider and protocol.
- **Tools** (`tools/`): everything an agent can do to the workspace and the outside world, including spawning
  subagents. A file access policy bounds where they can write. A tool that keeps files during a run writes them in
  its own subdirectory of the run's artifact directories (`ArtifactDirs`), so adding one needs no harness change.
- **Run resources** (`runtime/resources.py`): the model clients and credentials of a run. The route, direct or
  through AI Gateway, is fixed at startup for the whole run.
- **Run paths** (`runtime/run_paths.py`): the names of the files and directories in a run directory. The CLI chooses
  where that directory lives; every other component asks `RunPaths` for a path instead of building one. The
  orchestrator empties the directory on a fresh launch and keeps it on resume.
- **Run events** (`run_events.py`): how a run reports to whoever observes it, such as the TUI. See
  [Run events](#run-events).

## Ownership

Each layer has one obligation. Put every change in the layer that owns it.

- **The PRD defines the requirements**: what the result must do. A requirement of one integration, such as its
  metric prefix, belongs in the PRD, not in a flow input, prompt or agent definition.
- **The flow defines how**: the phases, their order, the prompts, the agents and the goals that check each task.
  When a flow produces a wrong result, for example an OpenMetrics check whose validation does not run, fix the
  flow's phases, prompts or goals.
- **The harness defines what to do it with**: orchestration, the phase building blocks, agents, tools and run
  events. A harness change gives a capability to every flow. Do not change a tool or the harness to fix the
  behavior of one flow.

If the layer that owns a change is not the one you were asked to change, say so before changing anything.

## Tenets

1. **Each change lives in the layer that owns it.** See [Ownership](#ownership).
2. **Togo is model independent.** See [Provider boundary](#provider-boundary).
3. **The harness is flow independent.** The orchestrator, the ReAct loop, the agents and the generic tools contain no
   logic for a particular flow. Phases written for one flow, such as those in `phases/openmetrics/`, belong to that
   flow.
4. **Agents act only through tools.** Anything an agent changes goes through a registered tool and the file access
   policy, never through a side channel in a phase or the orchestrator.
5. **A run does not depend on its observer.** The harness reports through run events and never imports the CLI or
   the TUI. Every question it asks must handle being left unanswered.

If a change needs to cross one of these boundaries, raise it to the human. Get explicit confirmation that the
exception is acceptable, or a plan with a tracked issue that removes it. Record the decision and its reason in the
parent Jira issue or in the PR that makes the change.

## Provider boundary

Keep these layers separate:

- **Orchestration**: everything under `ddev/src/ddev/ai/` outside the adapters, plus the CLI and TUI in
  `ddev/src/ddev/cli/meta/ai/`, uses provider-neutral contracts.
- **Adapters**: provider and protocol implementations in `agent/` own SDK clients, model resolution,
  request and response translation, and history formats behind `AgentProvider` and `BaseAgent`. Keep history opaque
  above the boundary. Inspect or change it through neutral operations or within the adapter.

The Gateway is not a model provider. A token producer owns the source of a credential: the Gateway producer supplies the
same `dd-auth` token for all providers, and the direct producer loads the requested provider's configured key. A route
connection owns the destination and attaches that credential. The run selects both once. Adapters declare their direct
auth scheme and plug the connection into their SDK without reading credentials or branching on the route. Concrete
wiring belongs at the composition root. Config and the model catalog may map models to providers and protocols.

Adding a model API must not require provider branches in orchestration. If you find or need provider-specific logic
above the boundary, raise it to the human.

## Run events

A run's `RunEvents` carries two kinds of event from the run to its observers:

- **Notice**: an observation that needs no answer, such as a phase starting or an agent calling a tool. Notices are
  delivered inline by default, so each subscriber sees them in the order they were sent. Background delivery has no
  ordering guarantee.
- **Question**: a request for a decision with a typed answer, such as what to do after an AI Gateway login fails. Each
  question type has one responder. Asking returns either the answer or the reason there is none: no responder, a
  timeout or a failed responder.

Define each notice or question in the `notices.py` next to the code that publishes it.

The event bus is separate. It carries messages between the orchestrator and the phases, such as `PhaseTrigger` and
`PhaseFailedMessage`, and stays internal to the run. Observers use run events, never event bus messages.

## Keeping these files current

These rules apply to every Togo `AGENTS.md`:

- Write general rules, never lower-level details. Implementation specifics belong in the code and its docstrings.
- Changing a tenet needs the human's approval. The PR body must include a section explaining why the tenet changed,
  with the decision record.
- Update these files in the PR where the change takes effect, not in a follow-up PR.
