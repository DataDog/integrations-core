# Togo CLI and TUI

These rules supplement the [Togo guidelines](../../../ai/AGENTS.md), which apply here too.

The `ddev meta ai` command opens the Togo TUI, a Textual app for browsing, configuring, running and resuming flows.

## Components

- **Launch** (`launch.py`, `checkout.py`, `runs.py`): shared, Textual-free functions that validate checkout
  containment, classify saved run state and resume eligibility, authorize launch intent, enforce exclusive checkout
  ownership across processes through cleanup, assemble run paths, file access policy and saved configuration, attach
  observers to `RunEvents` before preflight, run `PhaseOrchestrator`, drain notice tasks and return its terminal
  outcome.
- **App** (`tui/app.py`): `TogoApp` holds the configuration engine, the execution status of the active flow and the
  target the event bridge posts to.
- **Screens** (`tui/screens/`): the main screen lists valid and broken flows. The flow screen previews a flow's
  pipeline and launches or resumes it. The execution screen runs the orchestrator as a worker, cancels it when the
  screen closes, and shows the pipeline graph, the status of every phase and task, and each phase's log. Modals
  collect launch inputs and handle cancellation, phase errors, diagnostics and AI Gateway login.
- **Bridge** (`tui/bridge.py`): connects a run's events to the app. It forwards every notice as one `NoticeMessage`
  and registers the TUI's responders to the run's questions.
- **Rendering** (`rendering.py`): pure functions that turn run events into Rich renderables, with no side effects.
- **Palette** (`palette.py`): the only source of colors for the TUI and its theme.

## How events reach the TUI

The harness publishes a notice, the bridge posts it to the app as a `NoticeMessage`, and the execution screen matches
the notice type to update phase and task status and append rendered lines to the phase log. A question goes to the
responder the bridge registered, such as the AI Gateway login dialog, and the user's choice returns to the run as the
answer.

## Rules

- The TUI observes a run and answers its questions; it does not drive the run. While a run executes, phase and task
  status come from notices.
- When the TUI needs new information from a run, add a notice in the harness, next to the code that publishes it, and
  handle it in the screen's notice handler. Do not reach into harness internals from a screen.
- Keep rendering in `rendering.py` and take every color from `palette.py`.
- Behavior of a run belongs in the flow or the harness, never in the TUI.

## Keeping this file current

Follow the [rules for Togo `AGENTS.md` files](../../../ai/AGENTS.md#keeping-these-files-current).
