---
name: requirements-delivery-loop
description: Process an ordered local requirement queue through implementation, testing, GitLab MR creation, Feishu/Multica Review Agent feedback, revision, and stable review approval. Use when Codex should resume or continuously deliver independent requirements one at a time across any software project; do not use it to auto-merge or perform production changes.
---

# Requirements Delivery Loop

Turn a prepared requirement list into a resumable software-delivery state machine. The workflow is domain-neutral: the requirements may describe any product or codebase. It uses `agent-review-bridge` only for the review stage.

## On every wake-up

1. Read the target repository's instructions and the configured queue. Read [queue-format.md](references/queue-format.md) when creating or validating a queue.
2. Resolve this skill directory, then validate, lock, and claim or resume one requirement:

   ```powershell
   python <skill-directory>/scripts/requirements_queue.py validate
   python <skill-directory>/scripts/requirements_queue.py sync-answers
   python <skill-directory>/scripts/requirements_queue.py lock --owner codex-runner
   python <skill-directory>/scripts/requirements_queue.py next --claim
   ```

3. If the result is `locked`, `empty`, `paused`, or `waiting_user`, report it and stop this wake-up. A scheduler or Goal is only a wake-up mechanism; the persisted state is authoritative.
4. If a requirement is active, resume its recorded branch and MR. Never create a second branch for the same requirement.
5. Release the lock with the returned token before the run ends. A stale lock may be taken over only after its configured TTL and must remain auditable.

## Deliver one requirement

1. Ask the user only when ambiguity materially changes product meaning, acceptance criteria, permissions, data interpretation, production state, or irreversible behavior. Record the question with the queue helper.
2. Fetch the remote. Start an independent `feature/*` or `fix/*` branch from the latest target branch, unless the requirement already has an active branch/MR.
3. Implement the requirement, run relevant verification, inspect the full diff, commit, push, and create an MR to the target branch. Record the branch, MR IID, and full HEAD SHA in local state.
4. Read and invoke `../agent-review-bridge/SKILL.md`. Do not handcraft bot mentions or bypass its idempotency and dual-channel listener.
5. For `changes_required`, validate the feedback and continue on the same branch/MR. Test and push before starting the next review round.
6. For `review_approved` or `waiting_confirmation` bound to the current full SHA, record completion evidence with `done` after the bridge returns `approval_settled=true`. This is immediate under the default zero-second retraction grace; a configured nonzero grace delays completion but not feedback visibility. Never reuse approval evidence from an older SHA.
7. Claim the next independent requirement. Always branch it from the latest remote target branch; if it depends on an unmerged MR, pause and disclose the dependency instead of silently creating a stacked branch.

Read [safety-gates.md](references/safety-gates.md) before unattended or scheduled execution and whenever external state is inconsistent.

## Completion and authority

- A requirement leaves the active slot only after Review Agent approval evidence for its current SHA is recorded. The bridge applies the configured retraction grace, which defaults to zero seconds.
- Final GitLab merge remains a human decision. The loop does not click cards or merge MRs.
- Never force-push, push directly to the target branch, delete unconfirmed work, execute production DML/migrations, or alter production configuration without explicit authorization.
- Queue files, question files, locks, state, logs, and local workflow code must not enter the business MR.
- Unknown feedback, conflicting MR identities, overlapping user changes, and high-impact product ambiguity stop the loop for human review.
