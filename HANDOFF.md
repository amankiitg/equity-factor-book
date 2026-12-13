# HANDOFF — drift guard ignores reversal + chart references (2026-12-13)

Checkpoint, not a merge. Written before the DeepSeek peak windows (01:00, 06:00 UTC Mon).
**Delete this file before the branch merges.**

## Branches and PRs (both pushed, both open, neither merged)
- `task/guard-ignores-reversal` — PR #47, head `a2432bf`. Touches `live/evening_job.py`,
  `live/notify.py`, `tests/test_cadence_guard.py`, `docs/turn_on_monthly.md`.
- `task/pnl-reference-lines` — PR #48, head `963c84b`, branched from `origin/main`
  independently. Touches `web/src/{Overview,charts.test,monthly.test,overview.test}`.

## Done
- Guard measures and corrects every factor except reversal (`GUARD_EXCLUDED`,
  `guard_columns`, mask threaded through `_drift_guard_block`/`_quiet_guard_block`);
  an unlabellable design holds the book; both exposures reported; guard line names the
  excluded factor. 4 new unit tests.
- Replay proof (21 evenings with a reading): firings 7 → 3 (11-12, 12-01, 12-03, all
  momentum); 11-04, 11-24, 11-30, 12-04 stop trading. 10-30 does not reproduce its
  stored 6.41% (recon 4.74%) — known reconstruction gap.
- Gate as Aman clarified it (zero NEW failing ids vs main): six evening-job files are
  26 failed / 151 passed against main's 26 failed / 147 passed, **identical ids**.
  Web suite 473 passed, 0 failed; `npm run build` clean.
- Chart: S&P (from `market_return`) and cash (4.00%/yr, stated in legend) as dashed
  references on the cumulative P&L chart; total untouched; axis spans all six lines.

## Next steps
1. **Merge order**: #48 is page-only and safe to go first. #47 is a trading-path change
   and still needs the brief's identity proof (an evening rehearsal on the real entry
   point with the guard off producing a byte-identical manifest, and a reversal-only
   book producing no legs with it on). `rehearse_evening` needs R2 seed credentials this
   session does not have — that is the blocker, not the tests.
2. Neither merge nor deploy has been done. Windows: never merge 14:30-16:00 or
   21:30-23:15 UTC. After a merge: backup, live check, anonymous scan, one message.
3. If efb2's pending-deal PR merges first, rebase #47 onto it and re-run the six-file
   gate plus the replay before merging.

## Open questions (unanswered)
- 12-01 still fires on momentum at 5.81%: intended, or should 5-6% momentum wait too?
- One shared axis compresses the book's own lines (11-13: -1000 against -226). Second
  right-hand axis for the references?
- Cash at 4.00%/yr: keep, change, or wire to a real rate?
- Merge order with efb2's evening-job PR.

## Scratch (untracked, not in the branch)
`.scratch/hold_day_guard_report.md` (the 12-09 study), `.scratch/replay_guard.py`
(the replay proof), `pt_base.log`/`pt_target.log` (gate evidence), `pr_*_body.md`.
