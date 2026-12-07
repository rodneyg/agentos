# Advisor Loop

Status: live on the Mac Mini since Fri Dec 4 2026 (requested by Rodney by voice at 7:37 PM ET).
Code: `tools/advisor_loop.py`, `tools/advisor/` (core plus `providers/`). Config: `config/advisor.json`
(schema `config/advisor.schema.json`). State: `state/advisor/`. Tests: `tools/test_advisor_loop.py`.
Schedule: launchd `com.exampleowner.agentqueue.advisor-nightly` (9:45 PM ET) and `advisor-morning` (6:30 AM ET).

## Purpose

The organization grades itself: Chief of Staff writes the changelog, the learning log and the report cards,
and the same agents that built a mechanism judge whether it works. That self-assessment has blind spots
(tonight's learning log shows four of six backfilled incidents were repeats). The Advisor Loop adds an
external critic twice a day. Chief of Staff shares the day's outcomes, failures, learning-log entries,
delegation-log stats and open questions with the strongest model it can reach. The model critiques the
picture, offers alternative approaches and ranks improvements. Chief of Staff asks follow-ups on the top
suggestions, decides adopted, rejected or deferred for each one with written reasoning, and turns adoptions
into real tickets.

The advisor is a slot, not a vendor. The backend list and the selection rule live in config, so swapping or
adding a model is a config edit, and losing one vendor (outage, rate limit, plan change) does not stop the
loop.

## Session flow

1. Guards. Stop if `config.enabled` is false or `state/advisor/ADVISOR_OFF` exists. A file lock stops overlapping
   runs. If `PAUSED` exists and `session.respect_global_pause` is set, wait up to `pause_wait_max_min`, then log
   `deferred` and skip.
2. Select a backend (rule below).
3. Build the context pack from live files: today's changelog, live caps and load, the overload experiment's
   baseline and latest samples, delegation-log counts with every failed and partial row, the learning log with
   repeated patterns, health sweep, self-recovery, Task Board drift and hold files, Linear migration status,
   infra files changed in the last 24h, earlier Advisor adoptions with their tickets, and
   `state/advisor/open_questions.md`. An optional `--brief FILE` adds Chief of Staff's own briefing.
4. Handoff check (protocol below), then the conversation, `session.turns` long (default 3):
   - Turn 1: assessment plus ranked improvements, ending in a fenced JSON block
     `{"assessment", "suggestions": [{id, title, problem, approach, expected_gain, effort, risk, first_step, measure}]}`.
   - Turn 2: deeper on the top `followup_top_n` items: smallest verifiable first step, success signal, failure
     mode, which existing mechanism to extend.
   - Turn 3: final re-rank in the same JSON shape.
5. Decide. A decider call goes to the highest-ranked backend other than the advisor when
   `decider.prefer_independent_backend` is set (so one vendor does not grade its own advice). It returns
   adopted, rejected or deferred with reasoning per suggestion. Then a deterministic policy guard runs:
   - Anything matching `decider.hard_boundary_patterns` (spending, plan changes, outward messages, deletions,
     credentials, signing, store submissions) is forced to deferred for Rodney.
   - A repeat of an adoption from the last `tickets.dedup_days` days is rejected.
   - Anything past `max_adopted_per_session` (default 3) is deferred.
   - A suggestion with no decision is deferred.
6. Act. Each adoption becomes a ticket through the normal path (`overnight_topup._spec`, then `stage_specs`
   and `promote_staged`, so it lands in `ready/`). Each ticket gets a `tools/delegation_log.py add` row.
7. Log (below).

## Provider interface

`tools/advisor/providers/base.py`:

```
class Provider:
    TYPE: str                      # registry key used by config "type"
    GUI: bool                      # GUI backends respect the meeting guard
    available() -> (ok, reason)    # cheap local check: binary, sign-in, key present, model offered
    health(timeout) -> (ok, reason, latency_s)    # one-line live ping
    call(messages, timeout) -> CallResult(text, model, latency_s, raw_meta)
```

`messages` is a list of `{"role": "system"|"user"|"assistant", "content": str}`. Providers are stateless: the
whole transcript goes in on every call, so a mid-session fallback or a model swap keeps all the context.
Failures raise `ProviderError(kind)`, where kind is `unavailable`, `timeout`, `rate_limit` or `error`.

Backends shipped:

| type | route | status on the Mini, Dec 4 2026 |
|---|---|---|
| `codex_cli` | Codex CLI signed in with Rodney's ChatGPT account ("ChatGPT dots") | rank 1, `gpt-6.2-astra` at `max` effort |
| `claude_cli` | Claude Code CLI `claude -p` on Rodney's Claude subscription | rank 2, alias `opus` resolves to `claude-opus-5-5` |
| `openai_api` | OpenAI Responses API, key read from the env var named in `key_env` | slot, off (no key on the Mini; would be new spend) |
| `anthropic_api` | Anthropic Messages API, key from `key_env` | slot, off (same reason) |
| `chatgpt_web` | ChatGPT desktop app or chatgpt.com GUI | slot, not implemented (screen-intrusive; needs the screen lane and meeting guard) |

How each model was chosen. Model names are recorded from what the route actually offers, not guessed.
- The ChatGPT route has no API key in the env or Keychain. The Codex CLI (`codex-cli 0.173.0-alpha.4.1`,
  "Logged in using ChatGPT") lists 12 models in `~/.codex/models_cache.json`. `gpt-6.2-astra` is the one
  described as "Our most capable model for complex coding and professional work". None is named "pro".
  Supported efforts are low, medium, high, xhigh, max and ultra. `max` is used because `ultra` adds automatic
  task delegation, which a text critique does not need.
- The Claude route is the Claude Code CLI 2.1.331. The `opus` alias answered as `claude-opus-5-5`, per the
  JSON `modelUsage`.

To add a backend:
1. Write a `Provider` subclass in `tools/advisor/providers/`.
2. Register its `TYPE` in `providers/__init__.py`.
3. Add a config entry with a rank.

To swap the order, edit `rank`. To switch a backend off, set `enabled: false`.

## Selection rules

Rule `highest_rank_available_responsive` (in `config.selection`): go through the enabled backends in ascending
`rank` and skip a backend when any of these is true:

- It is forced unavailable: `force_unavailable: true` in config, the flag file
  `state/advisor/FORCE_UNAVAILABLE_<name>`, env `ADVISOR_FORCE_UNAVAILABLE=name[,name]`, or `--force-unavailable`.
- It is a GUI backend and `MEETING_SCREEN_HOLD` exists.
- `available()` fails.
- `health_ping` is on and the ping fails, times out or is rate-limited.

The first backend that passes all of these is chosen. During the session, if `call()` raises any kind in
`fall_through_on` and `mid_session_fallback` is on, the same transcript continues on the next ranked backend.
Every skip, health result, selection, answer, fallback and handoff is a row in `state/advisor/provider_events.tsv`.

## Context carry-forward and handoff protocol

- `state/advisor/session_state.json` holds the running conversation (`conversation_id`, `messages`), the
  session list, handoffs, adoptions and deferrals. Each session appends to the same conversation, so the
  advisor sees what it said before and what was adopted.
- The budget is `min(handoff.max_conversation_tokens, handoff.context_ratio * backend.context_limit_tokens)`.
  Tokens are estimated as chars / `chars_per_token`.
- Before a session, a handoff happens if `transcript + incoming context + reply_reserve_tokens > budget`, or if
  `--force-handoff` is passed. The handoff works like this:
  1. The active backend is asked for a handoff document with these sections: organization snapshot, advice so
     far with status, open threads, what to check first. If every backend fails, a deterministic summary is
     built from state.
  2. The document is written to `state/advisor/handoffs/<ts>.md` with the reason and the author.
  3. A fresh conversation (`C-<ts>`) starts, seeded with the system prompt, the handoff document and a short
     acknowledgement.
- This works the same for every backend, because the transcript belongs to the loop and not to any vendor's
  chat history.

## Logging

- `state/advisor/sessions/<ts>.md` holds every session in full: provider events, the decision table
  (adopted, rejected or deferred with reasoning, plus ticket and delegation ids), every prompt and response
  verbatim with only em and en dashes normalized, and the decider's reply.
- The learning log gets one row per session through `tools/incident_log.py record`, with area `advisor-loop`
  and pattern `advisor-session`. The row records the provider chosen by the rank rule, the fallbacks, the blind
  spots raised and the decisions. It is linked to the session's delegation row. Each real fallback gets its own
  row (pattern `provider-fallback`), and so does each forced-fallback test. If `incident_log.py` is missing or
  refuses a row, the row is parked in `state/advisor/learning_pending.tsv`.
- The delegation log gets one `advisor-session` row per session (pending, then success, partial or failed) and
  one row per adopted ticket.
- Provider events go to `state/advisor/provider_events.tsv`.

## Commands

```
advisor_loop.py run --slot nightly|morning|adhoc [--brief FILE] [--turns N] [--no-tickets] [--dry-run]
                    [--force-unavailable NAME[,NAME]] [--force-handoff]
advisor_loop.py probe [--force-unavailable NAME] [--no-ping]    # selection plus one short real call
advisor_loop.py status | validate-config
python3 tools/test_advisor_loop.py                                # fake backends, no model calls
```

## Boundaries

- Uses only existing subscriptions, with no new spend. The API slots stay off until Rodney adds a key on
  purpose.
- CLI backends run read-only in an empty scratch directory and are told not to use tools. They are not
  screen-intrusive, so they ignore `MEETING_SCREEN_HOLD`. GUI backends must respect it.
- An adoption can never cross an approval boundary. The policy guard defers those items to Rodney.
- Nothing is sent to people. Tickets follow the normal ticket rules and verification.
