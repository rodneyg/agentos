# GitHub notifications digest

1. Get unread notifications. If `gh auth status` succeeds, run
   `gh api notifications --jq '[.[] | {repo: .repository.full_name, type: .subject.type, title: .subject.title, reason: .reason}]'`.
   Otherwise read the JSON file named in the ticket data field `fixture`.
2. Write `digest.md` in the current folder: a heading, then one bullet per repo with its items,
   most urgent first (review requests and mentions before the rest). Keep it under 30 lines.
3. Write RESULT.json with status SUCCESS, proof `[{"type": "file", "path": "digest.md"}]`, and one
   outbound item: channel `fake-email`, to the ticket data field `send_to`, subject
   `GitHub digest: N items`, body equal to the digest text.
4. Do not send anything yourself. Do not use em dashes.
