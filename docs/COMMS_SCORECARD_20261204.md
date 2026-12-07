# Messaging scorecard (Dec 4, 2026, 8:03 PM to 8:30 PM ET)

## Purpose
Prove, every 15 minutes and without anyone asking, that each inbound channel is watched, how many threads wait, how long, and which of them serve Rodney's goals.

## Alignment
Serves the time-value rule (he should not have to ask whether messages are covered), the escalation rule (post only on a new red) and the root-cause rule (rules/ROOT_CAUSE_PREVENTION_RULE.md); sends nothing and opens no message request.

## Problem
At 8:03 PM ET Rodney asked how he could be sure messaging was covered; the honest answer was that he could not, because status came from tool heartbeats and four channels had no proof at all.

## Before
Watchers reported "ok" from job logs. A live diff at 8:05 PM ET found iMessage (19 real-person threads awaiting a reply) and the platform channels unprovable, Gmail judged by job time over a 94 minute old snapshot, a meeting guard that could not prove it ran, and LinkedIn replies with no owner.

## Now
state/comms_scorecard.json (and a names-free state/comms_scorecard_public.json) carries per channel: last successful check (ET), count waiting, oldest wait in hours, goal threads first (active interview, jobs and recruiters, revenue and buyers, investors), and RED when the evidence is over 2x its interval, a goal thread waited over 12 h, or no watcher exists. It feeds a Messaging card on the phone dashboard, the Dec 4 summary page and a line in the Pre-Night report; a newly red channel posts once to #needs-rodney through the health sweep.

## Reasoning
Reasoning as of 2026-12-04 20:21 ET: deriving status from waiting counts with a declared kind of proof beats polishing each watcher, because every failure today passed its own watcher; a platform record written by the routine beats guessing, because the Mini cannot call the connectors; a transition alert beats a level alert, because a steady red would be muted within a day.

## Channel table and how each is proven
| Channel | Proof kind | Interval | Red when |
|---|---|---|---|
| LinkedIn | complete read heartbeat (reader skips it on a short read) | 30 min | over 60 min stale, goal thread over 12 h |
| Gmail | age of the data (connector record or snapshot as_of), not the job run | 60 min | over 120 min stale, goal thread over 12 h |
| Slack | platform record | 60 min listed, record expires at 2x | no record, stale, goal thread over 12 h |
| iMessage | live chat.db metadata (counts and ages only, content never read) | 15 min | db unreadable; amber while real-person threads await a reply |
| X DMs | platform record (conversation list and request COUNTS only; a request is never opened) | 180 min | no record or stale |
| Calendly | platform record | 240 min | no record or stale |
| Calendar invites | snapshot as_of plus the meeting guard idle heartbeat | 10 min | snapshot stale; guard heartbeat over 10 min |
| 313 number | none yet | n/a | always red until COS-291 buys it (does not page) |

## What the platform side must run
After each pass of a platform routine (Gmail reply pilot, Slack control panel, X DM check, Calendly check), call from the Mini or write the same file:
`python3 ~/agent-queue/tools/platform_check_record.py --channel <gmail|slack|x_dms|calendly|calendar_invites> --waiting N --oldest-hours H [--pending-requests N] [--threads-json F] --note "..."`
X: use user-X get_chat_conversations with unread_only or start_time and chat_conversation.fields unread,last_read_event_id,newest_event_id (never get_chat_message_request, which marks a request delivered); get_chat_message_requests lists requests without opening them and gives the count. Slack: slack_read_channel on #needs-rodney plus the thread; note that search does not index DMs, so DM coverage is limited to what the Slack control panel routine hears.

## Plan for the 313 number (after COS-291 buys it)
Twilio inbound SMS and voice webhook, pointed at a small Vercel function (no inbound port on the Mini) that appends the event metadata to a private store; the Mini pulls over outbound HTTPS every minute, writes a thread row to the scorecard (waiting count and age, content only on a human request), and flips the channel from red to green once a pull succeeds. Voicemail is transcribed server side and only the sender and length are recorded.

## Known limits (assumptions, not facts)
- Goal tags are keyword based (state/comms_goals.json can override); a goal thread with unusual wording is missed. iMessage goal share is unknown because content is not read by design.
- Digital records are not all of Rodney's real-world situation: a text he answered on his phone still shows as awaiting until the thread's newest message is outbound.
- Superseded items are dropped from the goal list but kept under superseded_not_counted for audit.
