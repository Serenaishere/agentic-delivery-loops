# Safety gates and recovery

## Ownership boundaries

- Business code belongs in the target repository and its feature/fix branch.
- Plugin code, queue runtime state, locks, Review Agent message data, and local scheduling metadata stay outside business MRs.
- Existing untracked files, worktrees, dependencies, and user changes are not disposable workflow state.

## Pause for human input

Pause when:

- two reasonable interpretations materially change product behavior or acceptance;
- permissions, approval roles, scoring/data meaning, or historical interpretation would change;
- production data, migrations, deployment configuration, deletion, or another irreversible action is required;
- bot feedback is unknown or asks the product owner to choose an option;
- the branch, MR, or SHA identity is inconsistent;
- overlapping user changes cannot be safely separated.

Ordinary implementation details that are established by code, tests, or API contracts do not require a pause.

## Git and MR invariants

- One active requirement maps to one branch and one MR.
- New independent work starts from the latest remote target branch.
- Review fixes update the original branch/MR.
- Local HEAD, remote branch HEAD, and MR HEAD must match before review.
- Never force-push, push directly to the target branch, auto-merge, or delete work without authorization.
- A dependent requirement must wait for its dependency to merge or receive an explicit stacked-branch decision.

## Review evidence

- Bind every review request and completion record to the full current SHA.
- Save the trigger message ID, listener cursor, bot identity, and consumed message IDs locally.
- Do not resend automatically after a timeout or API error; inspect existing messages first.
- Require the Review Agent's approval/confirmation result to satisfy the bridge's configured retraction grace. The default grace is zero; any nonzero grace delays completion but not immediate feedback reporting.
- A stale card, user paraphrase, or approval for another SHA cannot complete the requirement.

## Recurring execution

- A Goal, automation, or scheduler only wakes the workflow. It does not replace state-machine checks.
- Acquire the local lock before claiming work. An unexpired lock means another run owns the active slot.
- Each wake-up advances at most one active requirement and does not edit multiple business branches concurrently.
- If the workstation, repository, external service, or authorization is unavailable, record failure or stop; never report completion.

## Production boundary

Implementation may prepare migrations or operational instructions when the requirement authorizes them, but the loop must not execute production DML, production migrations, production configuration changes, or irreversible external actions without separate explicit approval.
