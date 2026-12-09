# Exploration package

This package runs as an isolated library. It does not start a lane, send an item, submit a bid or promote code.

`budget.reserve_slot` locks one exploration slot and checks that two of three core slots stay reserved, quota stays at or below 20 percent, and Grok chat turns stay at zero. `hardware.should_pause` reads injected metrics and pauses on load above 10, non-normal memory pressure, less than 42 GiB usable APFS space, or any probe error. The default APFS adapter reads `diskutil info -plist /`; inject an available-for-important-usage probe when the host exposes purgeable capacity separately.

All hunters require an injected fetcher and return drafts. Procurement screens age, status, scope, location and stated exclusions. No personal contact records are accepted. `debate.run_debate` calls isolated builder, strategist and critic providers. `safety.stage_bet` requires a passing debate, the core `ApprovalLedger`, and passing gate adapters.

The public repository has `core/approvals.py`, but does not include the 34-link registry, 72-hour thread cooldown or silent-lead bump controls. `GateSet` requires adapters for all four required checks and refuses staging when one is missing, errors or fails. These checks must be wired to the private live registries before use.

`isolation.assert_write_path` permits paths only below the exploration root or explicit test temp roots. The ledger and slot lock write only inside the exploration root. The ledger uses an exclusive file lock, allows two active bets per ISO week, and closes unproven bets at 14 days. Proof-bearing bets remain active.

Promotion qualification requires verification above 37.6 percent, lower CPU/RAM, or lower Grok burn. It only marks a proposal eligible for review. Promotion is never automatic.

Run tests with `python3 -m unittest discover -s exploration/tests -p 'test_*.py' -v`.
