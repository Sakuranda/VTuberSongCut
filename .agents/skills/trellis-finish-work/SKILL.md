---
name: trellis-finish-work
description: Record SongCut task results and session progress, and archive tasks whose acceptance criteria are met. Use at the end of development or for a requested handoff; commits are optional.
---

# Finish Work

Follow `.trellis/workflow.md`. Finishing records verified work; it does not require a clean worktree or a new commit.

## 1. Inspect the current task

```bash
python3 ./.trellis/scripts/get_context.py --mode record
git status --porcelain
```

Review the current task's acceptance criteria, actual checks, and remaining limitations. Keep unrelated parallel work untouched. Do not archive other tasks merely because the state listing shows them; include them only within the user's requested cleanup scope.

## 2. Record the result

Update the current task with the behavior delivered, checks run, evidence, and next step if incomplete. If durable rules changed, use `trellis-update-spec` to update the existing owning document. Leave `.trellis/spec/` index-only.

Uncommitted changes may be complete and verified. State their status without making a commit a gate. If the user requested commits, follow that authorization as described in Phase 3.4; otherwise do not stage, commit, or push.

## 3. Archive only completed tasks

```bash
python3 ./.trellis/scripts/task.py archive <task-name>
```

Archive only when the task's acceptance criteria are met. Otherwise preserve its active status and record remaining work. The project sets `session_auto_commit: false`, so archiving writes files without staging or committing.

## 4. Record the session

```bash
python3 ./.trellis/scripts/add_session.py \
  --title "Session Title" \
  --summary "Delivered result, checks, limitations, and next step"
```

Add `--commit "hash1,hash2"` only when actual relevant work commits exist. Never invent a commit reference or use an unrelated commit. Session recording also respects `session_auto_commit: false`.

Report the result and its verification limits. If no task or journal-worthy development occurred, a concise answer is sufficient; do not create bookkeeping solely to finish a conversation.
