# Review protocol

## End-to-end path

```text
Codex worktree + GitLab MR
  -> lark-cli
  -> Feishu topic group
  -> Feishu bot/gateway
  -> Multica-hosted Review Agent
  -> Feishu reply/card
  -> lark-cli listener
  -> Codex fixes the same branch/MR or returns settled approval
```

The bridge talks to Feishu and GitLab. It does not call Multica directly; the existing Feishu bot/gateway is responsible for dispatching to the Review Agent.

## Required review identity

Every review round is bound to:

- GitLab project and branch URL;
- source branch;
- full commit SHA;
- exact Feishu chat;
- bot application/open identity;
- trigger message ID and message position.

Do not accept a response for an older SHA as approval for a newer push.

## Reliable listening

The helper uses two sources and merges them chronologically:

1. Recursively flattened replies under the trigger message, polled on the fast interval.
2. Bot messages after the saved chat position, scanned on a slower fallback interval for replies/cards posted outside the original thread.

Messages are deduplicated by message ID and filtered by the bot's stable IDs rather than its display name. API failures are errors, not empty result sets.

Every classified message is immediately exposed as a flushed progress event. The final stdout
remains one JSON document so existing machine callers do not need to parse a mixed stream.

## Status contract

A Review Agent should preferably return JSON inside its message or card text:

```json
{
  "status": "changes_required",
  "summary": "A concise review result"
}
```

Supported statuses are:

- `changes_required`
- `review_approved`
- `waiting_confirmation`
- `verify_merge`
- `unknown_feedback`

Natural-language fallback classification is intentionally conservative. Adapt the Review Agent prompt to emit the structured contract instead of expanding ambiguous keyword rules.

## Immediate feedback and retractions

Approval and confirmation feedback returns immediately by default. Deployments that have a demonstrated need for a quiet period may configure a retraction grace. During a nonzero grace, the bridge emits `feedback_detected` immediately, persists the provisional result, continues listening, and emits `feedback_settled` only when the grace expires. A newer retraction or change request emits `feedback_superseded` and overrides the earlier approval.

The grace delays only workflow completion; it never delays visibility of a received message.
Pending grace state is persisted so `wait --state-file ...` can resume the remaining time after
an interruption. Because the bridge is not a resident event service, later messages require a
running listener or a Goal/automation wake-up that resumes the saved state.

## Merge claims

Bot prose indicating that an MR was merged is only a signal to verify. The helper queries the GitLab API and accepts `merged` only when the structured state and merge timestamp confirm it.

## Recovery

- Timeout: inspect the existing state and message before resending.
- Invalid/missing bot mention: stop; do not silently send another topic.
- Unknown feedback: preserve the raw content for a human decision.
- GitLab conflict: update and test the existing branch before another review request.
- Missing authorization: renew the external CLI/service authorization; never substitute fabricated state.
