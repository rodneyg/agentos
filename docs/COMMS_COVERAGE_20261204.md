# Inbound communications coverage audit, Fri Dec 4 2026 (area 7)

Written 7:55 PM ET by the comms coverage executor (D-0059). Evidence is from logs, state files and read-only connector calls made between 7:37 and 7:55 PM ET. Nothing was sent to anyone. Ticket and learning ids: D-0059, L-0016 to L-0018.

## Bottom line

Every channel has a watcher or an explicit "no watcher" entry, but the watchers were green while real inbound messages sat unhandled. Three silent failures were found and two were closed in code:

1. LinkedIn reader recorded truncated reads as clean reads (closed).
2. The LinkedIn SLA ledger was blind to any thread without an outreach row, and old staging or resolutions made new inbound messages look handled (closed as a visible check; reply handling itself stays with Instinct and Rodney).
3. The scheduling tools used a flat 15 minute travel buffer and name checking was advice only (closed with real lookups and a flag).

Still open and needing Rodney is at the end of this file.

## Coverage table

| Channel | What watches it | Last successful run (log evidence) | Latency | On failure |
|---|---|---|---|---|
| LinkedIn messages and notifications | Mini launchd `linkedin-inbox-read` (headless agent-parallel Chrome, every 30 min, `tools/linkedin_inbox_reader.py`); `linkedin-reply-sla` ledger every 2 h; LinkedIn notification emails land in Gmail with a label (filter) but stay in the inbox | Full read 7:45 PM ET (40 of 40 threads) after my fix; 7:07 PM full; reads at 6:06, 6:37 and 7:39 PM were truncated to 7, 4 and 5 threads | 30 min read, 2 h ledger, alert at 12 h waiting | Retries after a profile restart, then ALERT-LINKEDIN-READ-FAILED or -AUTH. Truncated reads now keep the last full list, skip the heartbeat, and 3 in a row alert. Heartbeat stale 8 h gives ALERT-LINKEDIN-STALE |
| Gmail (Mini side) | Mini launchd `email-reply-sla` every 2 h over Gmail snapshots; 126 messages dropped by filter rules per pass, each with a reason in `state/email-sla-drops.tsv` | 6:39 PM ET pass, source fresh | 2 h | ledger goes stale, ALERT-EMAIL-SLA-STALE |
| Gmail (Grok Bot routines) | Routines "Gmail incoming reply pilot" (event driven) and "Outreach reply watch" | NOT VERIFIED. They run on the platform, and the Mini and this executor cannot list routines or their run history | event driven | unknown; the parent needs to read their last runs |
| Slack | Mini `slack-alerts-watch` (2 min) and `slack-ci-watch` (3 min) are OUTBOUND only. Inbound replies and reactions in #needs-rodney C0CMW7XT85N are heard by the Slack control panel routine (platform). Nobody listens to Slack DMs. | Both Mini watchers wrote state at 7:50 PM ET. #needs-rodney shows posts at 7:40 PM today (security incident note, Waiting on you list). Zero DMs in the last 72 h (searched) | seconds to minutes for channel reactions; DMs never | state goes stale, slack_post falls back to iMessage to Rodney, rate cap holds extras for the 8 AM and 6 PM digests |
| iMessage | No scheduled watcher. `imsg_read.py` and `imsg-read.sh` read the Instinct and Dots threads when an agent waits on a DONE. Texts from real people to the Mini's Messages are not read by any agent by design | imsg_read ok at 7:38 and 7:49 PM ET (fda-audit.log) | on demand | exit 2 if Full Disk Access is lost; `send_text.py` uses the 313 provider only when configured (not yet) |
| X DMs | None on the Mini. X connector on the Grok Bot side | Read 7:55 PM ET: 0 conversations active in 72 h. Pending message requests exist and were not opened, because reading them marks them delivered | none scheduled | unwatched |
| Calendly bookings | No separate watcher. A booking arrives as a Gmail message and a Google Calendar event, so Gmail and calendar watchers cover it | Read 7:55 PM ET: 0 scheduled events Dec 1 to Dec 14 | Gmail and calendar latency | no own failure signal |
| Phone and voicemail | None. Voicemail is on Rodney's carrier and phone only | n/a | n/a | n/a |
| 313 number setup (COS-291) | Task folder `COS-290-twilio-313` run by `screen.sh` | RESULT.blocked-2.md at 7:15 PM: "browser host unavailable", no number bought, no text sent. Relaunched 7:41 PM and is yielding to Rodney using the Mini (hid_idle under 1 s, yield count 6) | n/a | no inbound number exists yet, so nothing inbound can fail |
| Google Calendar invites and meeting guard | `calendar-refresh` (5 min), `meetingguard` (2 min), `meeting-pause-sync` (30 min), `calendar_invite_guard` gate on every create | Snapshot fetched 7:46 PM ET with 59 events; meeting guard ran 7:37 PM and every 2 min after | 5 min snapshot, 2 min guard | stale snapshot fails closed in `scheduling.assert_no_conflict`; health sweep flags a snapshot over 3 h; new check below flags 20 min |

## Gaps found, and what was done

| # | Gap | Evidence | Fix | Status |
|---|---|---|---|---|
| 1 | The LinkedIn reader accepted truncated renders as clean reads, overwrote the unanswered list (9 down to 3 or 4) and refreshed the heartbeat | reader log: threads=7 at 6:06 PM, 4 at 6:37 PM, 5 at 7:39 PM; `comms-coverage.json` at 6:39 PM reported 3 unanswered | `linkedin_inbox_read.mjs` waits for the list to stop growing and retries scroll 4 times at 3 s; `linkedin_inbox_reader.py` compares against a baseline of the last full read, retries once, carries forward the old unanswered list, skips the heartbeat on a short read, alerts on 3 in a row. 28 reader tests pass, 4 are new | Fixed. Verified once live: forced read at 7:45 PM returned 40 of 40. Needs a few more runs to prove under load |
| 2 | Reply-needed LinkedIn threads with no handling record were invisible to the SLA | live list shows 8 with no resolution or staging newer than their last message; Dec 2 staging and resolutions made two threads look handled | `tools/comms_coverage.py` (new, launchd `comms-coverage` every 15 min) lists them by sender and hours and drops a routine item into the health sweep inbox for the daily digest. It does not reply or stage replies | Visibility closed. Replies themselves wait on Rodney or Instinct. See items below |
| 3 | Two stalled LinkedIn handoffs in `held/` | one was dispatched to Instinct 58 h ago with no DONE; one (a closer message) was staged at 1:53 PM and never sent | already alerted by ALERT-LINKEDIN-HANDOFF-STALLED; no action taken because both end in a message to a real person | Reported |
| 4 | Email: a thread past the 24 h SLA with a reply owed | a government bid contact, 27 h, owner send-allowed, status escalated, unsent | new `email-over-24h` finding in the comms check | Reported, not sent |
| 5 | Calendar: Dec 7 4:00 PM a booked call has no attendee | calendar read shows zero attendees. His email arrived on LinkedIn at 1:27 PM today. The calendar invite guard requires an attendee | needs an invite sent to a real person | Needs Rodney |
| 6 | Calendly profile and availability are in America/Los_Angeles | `users-get_current_user` and both availability schedules report the LA zone. 9 AM to 5 PM there is 12 PM to 8 PM Detroit, and the profile was edited today at 8:26 AM ET | not changed: it is an external-facing setting | Needs Rodney |
| 7 | Car detail Dec 10 11:30 AM has a backup of Tue Dec 8 11:30 AM, which is when the haircut is targeted | calendar event description; haircut D-0018 targets the first Dec 8 slot after 11:30 AM | flag only | Needs awareness |
| 8 | Gmail filter skips the inbox for one personal sender | filter list: a `from:` filter on one address removes INBOX and SPAM | flag only; may be intentional | Needs Rodney |
| 9 | No inbound watcher exists for X DMs, DMs in Slack, texts from real people, or phone | table above | by design for texts (privacy), no tool for the rest | Documented, not built |
| 10 | The "Waiting on you" digest posted three times in 2 minutes on Dec 3 at 5:01 to 5:03 PM | #needs-rodney read | slack_rate dedupe already tightened today (COS-287b) | Noted |

## Scheduling and communication mistakes: checks added

| Mistake logged today | Root gap | Concrete check added |
|---|---|---|
| Drive-time guess (20 to 25 min, actual about 30 for 18.6 mi) | `scheduling.py` used a flat 15 minute buffer and `is_near` word matching | `tools/travel_time.py` asks Apple Maps on the Mini (MapKit helper `tools/travel/mk_eta`, traffic aware, no API key). Planning minutes add parking and walking margin. Birmingham to Example City now returns 30 (raw 21). `scheduling.travel_conflicts` and `assert_no_conflict(location=...)` raise `TravelConflict` when the gap to the stop before or after is shorter. A failed lookup uses a conservative 45 minutes and says unverified, never a lower guess. `pick_slot`, `commit_booking` and `calendar_invite_guard` pass the location through. Every lookup is logged to `state/travel-lookups.jsonl` so estimates can be scored with `hitmiss_log.py` |
| Podcast pause miss (5:22 PM) | linkless event classified non-pausing | Fixed earlier today in COS-304. Re-verified: `test_meeting_guard_cos304.sh` 9 of 9 pass; "Podcast check" and "BEAT THE ODDS POD" both classify as pausing |
| Voice-transcription name mixups (Ali was Person-40) | `name_check.py` was advice in a rule, not wired into any tool, and its corpus held only calendar titles and one alias | corpus now includes LinkedIn thread names, the email SLA ledger and the relationship index. New `name_check.title_name_flags` runs inside `calendar_invite_guard.validate_create`: a person name in an event title that does not resemble any invited email is flagged `name_unverified` or `name_mismatch`. Flags never reject, they surface the assumption. macOS Contacts is not read (needs a permission grant) |
| Calendar conflicts | already hard-stopped by `scheduling.assert_no_conflict` | Added the calendar freshness check (20 min) and meeting-guard heartbeat check (10 min) to the new comms check |

Tests: `test_comms_coverage.py` (4), `test_travel_scheduling.py` (9), `test_title_name_flags.py` (4), `test_linkedin_inbox_reader.py` (28 total, 4 new), `test_scheduling.py` and `test_name_check.py` still pass.

## Assumptions to flag, not act on

- Calendar and LinkedIn do not show where Rodney is or what he is doing. Bamboo Example City founder meetup (5 to 8 PM today) is on the calendar with "time TBD", so the Mini did not pause. Whether he is there now is an assumption.
- The Dec 7 7:30 PM calendar shows three entries (the invitee's invite 7:30 to 9:30 PM with a Meet link, the Example Restaurant reservation, and the in-person block). Assumed to be one dinner with the invitee, not a video call.
- Travel origin defaults to Example City (home). If Rodney starts from a venue or the gym, the number is wrong, and the tool prints that assumption.
- iMessage: 12 other phone handles texted the Mini's Messages in 72 h with no reply from Rodney's number. Content was not read. Many are likely codes, notifications or threads he answered on his phone only.
- One recruiter whose role is halted was marked no-reply-needed in `state/linkedin-no-reply-needed.tsv` so it stops raising a 12 h alert. It expires on his next message and Rodney can undo it by deleting the row.

## Needs Rodney

The list of named threads and decisions is kept in the live docs copy on the Mini (it carries private names). In short: one time-sensitive LinkedIn scheduling counter-proposal, one CV request, one calendar invite with no attendee, the Calendly time zone, one Gmail skip-inbox filter, platform-side routine verification, pending X message requests, and a car detail backup slot that collides with the haircut target.
