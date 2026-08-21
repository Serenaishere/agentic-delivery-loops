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

1. Recursively flattened replies under the trigger message.
2. Bot messages after the saved chat position, covering replies/cards posted outside the original thread.

Messages are deduplicated by message ID and filtered by the bot's stable IDs rather than its display name. API failures are errors, not empty result sets.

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

## Settlement and retractions

Approval and confirmation cards are provisional until the settlement window ends. A newer retraction or change request overrides an earlier approval. A timeout with provisional approval is still a timeout unless the helper returns `approval_settled=true`.

## Merge claims

Bot prose indicating that an MR was merged is only a signal to verify. The helper queries the GitLab API and accepts `merged` only when the structured state and merge timestamp confirm it.

## Recovery

- Timeout: inspect the existing state and message before resending.
- Invalid/missing bot mention: stop; do not silently send another topic.
- Unknown feedback: preserve the raw content for a human decision.
- GitLab conflict: update and test the existing branch before another review request.
- Missing authorization: renew the external CLI/service authorization; never substitute fabricated state.
