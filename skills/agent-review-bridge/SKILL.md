---
name: agent-review-bridge
description: Submit the current GitLab merge request to a Feishu Review Agent, monitor nested and chat-level feedback, bind decisions to the current commit SHA, and iterate safely on the same branch and MR. Use for Codex–Feishu–Multica–GitLab review loops; do not use it to merge automatically or provision the external bot infrastructure.
---

# Agent Review Bridge

Turn the handoff between Codex, GitLab, Feishu, and a Multica-backed Review Agent into a resumable review loop. Run commands from the worktree of the MR being reviewed.

## Preconditions

1. Read the repository's `AGENTS.md`, `CLAUDE.md`, and relevant local instructions.
2. Confirm the current branch is not the target branch, the worktree is understood, and an MR exists for the current task.
3. Fetch the remote and verify local HEAD, remote branch HEAD, and MR HEAD refer to the same full SHA.
4. Run the repository's relevant tests, lint, typecheck, and build before requesting review.
5. Read [configuration.md](references/configuration.md) when the chat, bot, target branch, CLI, or state location has not been configured.

## Review loop

1. Resolve this skill directory and run:

   ```powershell
   python <skill-directory>/scripts/review_bridge.py run
   ```

   Pass `--chat-name` and `--bot-name`, or configure their environment variables. Add `--branch-url` only when the origin URL cannot be converted to a GitLab branch URL.
2. Preserve the returned state file and message ID. The helper sends idempotently for `branch + full HEAD + bot identity`, verifies the bot mention, and watches both nested replies and newer chat messages.
   It emits a flushed `feedback_detected` JSON event as soon as feedback is classified;
   relay that event to the user immediately instead of waiting for the command's final JSON.
3. Handle the returned status:

   - `changes_required`: validate each finding, modify the same branch and MR, test, commit, push, verify the new SHA, then request another review.
   - `review_approved` or `waiting_confirmation`: the default zero-second retraction grace returns immediately with `approval_settled=true`. When a nonzero grace is configured, report the provisional event immediately and finish only after `feedback_settled` for the current SHA.
   - `verify_merge`: query GitLab's structured MR state; never infer a merge from prose alone.
   - `unknown_feedback`: preserve the original response and ask the user to interpret it.
   - `timeout` or API error: inspect the existing message and state before deciding whether a resend is safe.
4. Return the final status, full reviewed SHA, message ID, test evidence, and unresolved risks to the caller.

The bridge is a resumable CLI, not a resident Feishu event service. A Goal, automation, or
other caller that must react to later retractions should resume `wait --state-file ...` from
the saved cursor. A newer change request remains authoritative and continues the same branch/MR.

Read [review-protocol.md](references/review-protocol.md) when integrating another Review Agent or diagnosing missing, duplicated, stale, or retracted feedback.

## Safety boundaries

- Never merge the MR, click a confirmation card, force-push, push directly to the target branch, or delete branches/worktrees without explicit authorization.
- Continue the original branch and MR after requested changes; do not create suffix branches for the same requirement.
- Treat state files and message payloads as local operational data. Keep them out of business commits and public repositories.
- Stop for human approval before production DML, production migrations, production configuration changes, permission changes, or irreversible external actions.
- External services remain the source of truth for GitLab state, Feishu messages, and Review Agent identity. Never fabricate a successful response.
