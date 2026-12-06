# Native workflow acceptance scenarios

Use a disposable project and fake capacity source for limit scenarios. Never burn
real subscription allowance to simulate exhaustion. Automated runtime tests cover
the deterministic invariants; record actual harness evidence separately.

1. **Parallel completion:** agree two independent engineering issues, dispatch
   both with Sol and keep Luna Project Manager active. Finish one; its Sol Reviewer
   must start without waiting for the other Engineer or a conductor tick. Record
   native worker IDs, actual models and completion-to-dispatch delay.
2. **Conditional architecture:** an item with an approved existing design goes
   directly to engineering; a new solution goes through distinct Astra Architect
   and Architecture Reviewer assignments. Changed designs require fresh review.
3. **Interrupted worker:** end a worker after a checkpoint but before a final
   report. Recovery preserves tracked and new files, recognises its exact native
   turn, and inspects output before a replacement. A surviving test process is
   not relaunched or killed blindly.
4. **Provider reset:** simulate unavailable capacity in the provider fixture.
   The Project Manager makes no more assignments; external recovery starts only
   after a fresh available reading. Exercise a short window and weekly window.
5. **Pause wins:** pause before reset with an event already pending. Neither the
   pending event nor the fresh quota reading starts work. Only explicit user
   resume, including clearing the deliberate legacy hold, permits recovery.
6. **Policy override:** persist unrestricted policy, end the session, restart.
   An 88% reading below the provider limit must not be blocked by the old 85% cap.
   A short provider window at 100% still blocks. Expiry restores configured policy.
7. **Double delivery:** deliver the same completion through native notification
   and recovery. Exactly one next assignment is claimed. A completed but unacked
   result continues to own its issue until board transition and acknowledgement.
8. **Changed review head:** push after review preparation. Recording a pass for
   the old commit fails; merge cannot accept that stale pass.
9. **External decision:** while Project Manager is absent, record a stable external
   event after updating the issue. It wakes once; settle through the inspected
   revision does not consume a concurrently arriving decision.
10. **Session lifetime:** exercise parent active, native event wait, parent final,
    client disconnect and backend restart. Record which completions are delivered
    natively by the installed harness; external recovery covers unavailable turns.

Claude Code runs the same outcome scenarios using its native Agent tool and
terminal recovery adapter. Do not assert Codex rollout identity behaviour there.

## Automated checks

`bash tools/test.sh` runs repository/link/package checks, CLI tests, both packaged
runtime suites, shell fixtures, merge guards, Codex event/installer fixtures and
Go tests. It uses isolated repositories and fakes for GitHub and harness calls;
Go module downloads may need network access. No paid model calls are made.

`bash plugins/codex/squad/scripts/test-gateway-systemd.sh` additionally needs a
working systemd user manager. It creates uniquely named runtime-only test units
and removes them afterward. This check is not run automatically on hosts without
a user manager; record it separately when validating a recovery release.

**Fail-closed compaction guard (Claude Code 2.1.295+):** copy
`plugins/claude-code/squad` to a scratch directory, keep only the PreCompact hook,
point its command at a script that does not exist, and run
`claude -p "/compact" --resume SESSION --fork-session --plugin-dir COPY
--output-format stream-json --verbose` on a short existing session. The stream must
report `compact_result: failed` with `Compaction blocked by PreCompact hook`.
Without `onFailure` the same run compacts. A Stop hook is not blocked this way
in 2.1.295, which is why the Stop hook stays fail-open.

**Two Project Manager conversations, end to end (Claude Code):**
`bash tests/e2e/two-sessions.sh` needs zellij and a signed-in Claude Code, and
refuses to start without them. It is never part of `tools/test.sh` or CI. It
creates its own zellij session (`e2e-squad-<hex>`), Claude Code sessions named
`e2e-<hex>-work` and `e2e-<hex>-board`, and a scratch project under
`SQUAD_E2E_DIR` (default `~/.cache/squad-e2e`), loads this checkout's plugin
with `--plugin-dir`, runs Haiku (`E2E_MODEL` to change it) and spends about 30
short turns. It checks `squad start` with `pm_sessions: two`, the relay with a
repeated id, a question passed to the work session, a closed management tab and
a killed zellij session each restored by one conductor tick, the wake after a
resume, the daily STATUS ask, `squad stop`, `status` and `doctor`, and a first
run under a fresh HOME with no credentials copied (it stops at the sign-in
screen). It answers the folder-trust dialog of its own scratch project. It
never answers Claude Code's offer to make auto mode your default permission
mode: when your own settings name a mode and no managed, project or local
settings do, it refuses to launch unless each session's flag settings name
its mode (which keeps that offer away); it stops (exit 3) on any dialog that
mentions auto mode and a default, still printing the results gathered so
far, and never types into a screen that shows a dialog. A full run needs a
working day: the daily STATUS ask fires on working days only, so on another
day check 5 is not reached and the run fails.
Remote Control and push notifications are always off (`pm_remote_control: off`,
`pm_push: off`), so a run registers nothing on the account and sends nothing
to a phone. Both sessions start without the account's claude.ai connectors
(`pm_connectors: off`), and the scratch projects' local settings turn the
connectors off again and deny the `PushNotification` and `RemoteTrigger`
tools. The run reads `squad start --dry-run` first and refuses to launch if
either session's command line, flag settings or environment would carry
Remote Control, push or the connectors, or if the managed settings turn
Remote Control or push on. Check 1 then reads each running Claude Code
process's own environment for `ENABLE_CLAUDEAI_MCP_SERVERS=false`. On every exit (a failed check, Ctrl-C, TERM,
HUP) it kills its zellij sessions and its Claude Code processes (the recorded
pids, each only once its command line shows the run's own session name) and
deletes its folder and transcripts; `--keep` keeps the files, never the
sessions. The next run, and the script's exit trap, clean what an earlier run
with the `e2e-` prefix left; `--sweep` only cleans.
How a check follows the role text depends on the model; read the results JSON
it prints at the end.
`--only 3` (or `--only 2,6`) runs those checks alone, after the start they
need; a requested check that is never reached fails the run.
`E2E_DISABLE_PLUGINS` (comma-separated plugin ids) turns plugins off in the
scratch project, for a machine whose own plugins would get in the way.

For live scenarios, record the release, OS, harness version, configured models,
steps, observed native events and outcome in a redacted test report. A scenario
being listed here does not mean it has been demonstrated on every harness.
