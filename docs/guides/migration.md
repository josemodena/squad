For the 0.6.0 session change, follow [PM migration](pm-migration.md).

# Migrating to native Squad coordination

1. Preserve user pauses and conductor hold files. Finish/checkpoint live work
   before changing the operating model. A plugin update does not authorise resume.
2. Update the plugin and start a new harness session for the new skills. The old
   operate/implement/review skill names are compatibility aliases. Chief of Staff
   is replaced by the main Project Manager; authoring and review split
   into architecture and engineering. Old Claude agent files are replaced.
3. Add the five role-model keys from the settings template and max_workers (default
   3). Set continuation_mode: native. Keep project-specific scope and decisions.
4. Take a versioned `squad board snapshot` first (see [board recovery](board-backup.md)).
   `squad init apply` also refuses board writes unless its fresh backup succeeds.
   Existing option IDs and metadata must be preserved. Run `squad init apply` to add new Project fields. Existing issue plans, labels,
   dates and Owner fields are retained. Explicitly classify existing agreed work
   with Agreement, Design, Stage and Responsible role; migration never invents
   user agreement. Use native dependency commands for prerequisites.
5. Persist any current user quota override with `squad policy`; a historical
   comment is not executable policy. Keep a user pause until explicit resume.
6. Import current unfinished work using claim/bind only after reconciling existing
   workers. Do not launch a second worker to make the new records look complete.
   Preserve old handovers as narrative recovery context.
7. For Codex, rebuild/reinstall the conductor with `--no-enable` while paused.
   An old coordinator cannot silently become the new PM session:
   use `squad --harness codex session rollover` only when idle, after preserving its state.
   The next authorised recovery creates a thread with the configured model.
8. When the user actually resumes, clear the applicable deliberate hold and enable
   the timer, or start the Project Manager interactively. Record one stable external
   event for agreed ready work. No dummy model turn is required for activation.

The `legacy` continuation setting retains the old handover-driven scheduler for
migration only. New operation uses runtime state, native notifications and external
recovery. Legacy state filenames containing chief-of-staff are retained internally
so an upgrade does not lose an existing thread's authority.

Rollback: preserve runtime storage/checkpoints and disable new launches, then
install the previous plugin. Do not remove runtime ownership records while workers
may still be alive. Reconcile before launching from any older workflow.

## Repository layout in 0.4

The Claude plugin moved from the repository root to `plugins/claude-code/squad/`.
The Codex plugin moved from `plugins/squad/` to `plugins/codex/squad/`. Marketplace
names and the `squad` plugin name are unchanged. Update the marketplace before
reinstalling; hard-coded development paths must be updated.

The new `squad` CLI makes source/cache paths unnecessary for ordinary commands.
Use `squad git` for the Git wrapper and `squad conductor install` for recovery.
Existing script entry points still exist inside their respective packages.
Reinstall recovery units with `--no-enable` while preserving any pause/hold; the
harness-specific launchers avoid collisions when both plugins are installed.

For a model-only update, follow [model updates](model-updates.md); no board
migration or new Project fields are needed.

## PM authority and reply recovery in 0.5.0

Update both plugins and start fresh role sessions after checkpointing active work.
No Project option or Status migration is required. Existing blockers remain readable;
new user requests need PM provenance and a concrete authority boundary. Set
`decision_makers` to the intended GitHub logins and optionally supply `authority_file`.
Run `squad ready` to refresh existing blocked items, then `squad inbox poll --force`.
For a request absent from cached readiness, use `inbox watch` with its original
request date so replies already posted are included. Route imported replies through
`pm-claim`; do not ask the user to repeat an existing approval.

Unchanged PM assessments do not repeat automatically. The Project Manager must
record concrete next work or an owned wait, and act on new replies or changed
readiness. Keep previous role models, user pauses and unrelated configuration.

## Board chat retired

Board chat (Claude Code, 0.9.0 and 0.9.1) hid every Project Manager message that
did not open with a label. Its hooks, `squad board-chat`, `squad log` and the
`board_chat` and `board_log_days` settings are gone. Nothing breaks on the
upgrade: a project that still sets them starts as before, every message shows,
and the session start and `squad doctor` each say once which keys are ignored.

1. Update the plugin and start the Project Manager again with `squad start`.
2. Delete `board_chat` and `board_log_days` from `.claude/squad.local.md`.
3. Rename `board_status_time` to `status_time` and `board_quiet_days` to
   `quiet_days`. The old names are read for this release only, and both are
   used with `pm_sessions: two`.
4. For labelled reports, set `pm_sessions: two`. You then talk to a management
   session whose every message opens with DECISION, WARNING, DONE, STATUS or
   ANSWER, and the work runs in the other tab. The rule lives in that session's
   role file, so nothing is hidden and a slip shows. With one session there are
   no labels and no end-of-day or quiet-days STATUS ask any more;
   `pm_sessions: two` brings both back.
5. The old work log under `<scratch_root>/board-chat/` is no longer written or
   read. Housekeeping removes the folder 30 days after its last write; delete it
   sooner if you do not need it.

Rollback: reinstall 0.9.1 from its tag and put `board_chat: on` back.

## Move from one conversation to two

Claude Code only. You already talk to a Project Manager, perhaps started by hand
in a tab, and want the two conversations: management, which you talk to, and work.

1. Set `pm_sessions: two` in `.claude/squad.local.md`. When that file is tracked
   in git, this edit is unsaved work on main: save it the way the project saves
   any change, on a branch with a pull request (`gitw.sh start`, then
   `gitw.sh save` and `gitw.sh submit`), or keep the file out of git with
   `.gitignore` if it holds per-machine values only.
2. Let the running Project Manager finish its turn and reconcile its workers.

   **Before you type /exit**, know what ends with the conversation:
   - Background agents and background shell tasks started in it end with it.
     Wait until none is running, or accept that their work stops part way, and
     check their worktrees afterwards.
   - Wake-ups, loops and scheduled tasks created inside the conversation belong
     to it alone. They do not come back with the resumed history: create them
     again in the work session. The conductor's own wake-ups are not affected.
   - Relay items and the board are files and carry over. Anything the
     conversation was told but has not written down does not.
   - Do it at a quiet point between pieces, with no turn running and nothing in
     flight, not in the middle of a busy sprint.
3. Run `squad start`. If it finds a conversation it did not start, it opens
   nothing and names its tab. It never closes or types into it. It looks in the
   work tab (`conductor_tab`, default `lead`), the management tab
   (`management_tab`, default `board`) and, with two sessions, any other tab
   where a conversation of this project runs: a Project Manager opened beside
   one would make two conversations working one board.
4. Choose:
   - Switch over: type `/exit` in each named tab, then run `squad start` again.
     The conversation from the work tab carries on as the work session, resumed
     with its history; this is how an existing conversation is adopted. The
     management session starts new, with its role text. If the management tab
     stays open after `/exit`, close it or run `squad start --repair`.
   - Keep working as you are: leave the tabs and do not run `squad start`.

Squad finds such a conversation by the activity record its hooks wrote, and counts
every record that has not provably ended, whether or not its process is known.
`--repair` closes a tab it did not open only when every record in it shows the
conversation ended; a tab with no record at all (hooks older than 0.8.0, say), or
whose shell now runs another program, it names and leaves for you to close. A
running conversation cannot become a role in place, because it was started
without the role's settings, permissions and role text; hence `/exit` and a resume.
