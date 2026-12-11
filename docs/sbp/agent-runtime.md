# SBP agent runtime

SBP task requests still use `POST /sbp/v0.1/agents/{agent_id}/tasks`. Existing model routes, explicitly supplied SDK actions, account sessions, and encrypted chat transport retain their behavior. The normal task GET endpoint can be used with a concurrent request to inspect a run's state.

| Area | Implemented | Incomplete or missing |
| --- | --- | --- |
| Universal SDK | Authenticated model routing, agent ownership, capability and environment grants, action dispatch and results, local SQLite task and event records | Native tools currently read SBP context. A model cannot generate SDK actions for dispatch. |
| Tool execution | Multi-turn function calls on explicitly registered routes. Tools read authorized knowledge and observation/message events. Malformed arguments and denied calls return structured errors to the model. | No filesystem, shell, network tool, or automatic extension install. |
| Persistence and recovery | Task state and attempt, call, and retry counters persist in SQLite. Restart marks interrupted runs failed, preserves counters, and never replays calls. The caller may submit a fresh task. | No automatic checkpoint resume or public tool transcript. The final task reply is stored through the existing task path. |
| Cancellation | Async cancellation releases capacity and records `task_interrupted`. In-process callers on the runtime event loop can call `cancel_tool_run(token, agent_id, task_id)`. | No remote cancel endpoint. HTTP disconnect alone does not promise cancellation. |
| Coding tools | Existing approved-command flow and external CLI execution use a selected working directory, filtered environment, and existing patch review. | A working directory and filtered environment are insufficient for OS confinement. External coding CLIs remain outside the native tool loop and retain their existing privileges. |
| Providers | Existing text routes still run as before. OpenRouter has an opt-in async tools route. Alternative test or local providers can implement `ToolProvider` and register with the same Runtime. | Live OpenRouter service behavior and native tool calling on local models are unverified in this change. |

The Python wheel includes `Ai.universal`. The separate signed server-bundle builder currently allowlists top-level `Ai/*.py` files and omits the universal package. Use the source checkout or Python package for SBP in this phase.

## Enable OpenRouter tools

Set `SUPER_BOT_SBP_OPENROUTER_TOOLS=1` in the host process environment. Supply an existing `OPENROUTER_API_KEY` and an explicit tool-capable `OPENROUTER_MODEL_NAME` such as `openai/gpt-oss-120b:free`. Routes reject paid model identifiers and send a single model ID without paid fallbacks. The provider can receive the task goal and the SBP records returned by tools, so use a local provider when the context must stay on the device.

Grant the controller the `openrouter-tools` model and the needed `tool.read_knowledge` and/or `tool.read_events` permissions in the host's principal configuration. Model permissions, route permissions, and each record's agent, source, and environment grants all apply. Submit the task with `"model":"openrouter-tools"`. Tools cannot access the host filesystem. Explicit SDK actions on the original task request still follow the existing action authorization and dispatch path.

A tool run is capped at 60 seconds, five provider attempts, eight tool calls, and 8 KiB of total tool output. The OpenRouter adapter limits each completion to 512 generated tokens. It retries at most once on a 429 or 503 with a short enough retry delay. Budget exhaustion, invalid provider envelopes, and long retry delays fail the task. Partial runs retain counters without persisting provider prompts or tool output.

## Reproduce the offline workflow

Run `python -m pytest Ai/tests/test_tool_turns.py -q`. The HTTP-level test follows an invalid argument, a transient provider failure, a successful knowledge read, an event read, and a persisted final reply. The OpenRouter transport test uses an in-memory HTTP mock and checks that a paid model is refused before a request is made.

## Stabilization review

PR #1 passed all six Python jobs and Minecraft CI on commit `57fd93cb3bcf7b0d7f0adc551ed2bdc9a11eb5ce`. Its certificate fallback keeps DNS names, loopback addresses, and IPs available through local route selection. If the system lookup stalls, the generated certificate can omit addresses discovered only through DNS. Such LAN installations can use a DNS name already in the certificate or configure a certificate with the required SANs.

The previously intermittent failure occurred during the HTTP WebSocket upgrade, before the application sent its encrypted rejection. The isolated fixture passed on all six matrix jobs. This does not establish an upgrade-timeout root cause. Provider routing, TLS trust, the encrypted hello, and WebSocket transport remain separate sources of failure.
