# Configuration

## Runtime dependencies

- Python 3.11 or newer.
- Git and a configured Git credential helper.
- `lark-cli` installed, authenticated as the user, and able to read/send messages in the target Feishu topic group.
- Access to the GitLab project and its merge requests.
- A Feishu bot/gateway already connected to a Review Agent, such as one hosted by Multica.

This project does not create the Feishu bot, gateway, Multica agent, or GitLab credentials.

## Environment variables

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `AGENT_REVIEW_CHAT_NAME` | Yes, unless passed by CLI | none | Exact Feishu topic-group name |
| `AGENT_REVIEW_BOT_NAME` | Yes, unless passed by CLI | none | Exact Review Agent bot name |
| `AGENT_REVIEW_TARGET_BRANCH` | No | `main` | GitLab MR target branch |
| `AGENT_REVIEW_STATE_DIR` | No | `.agentic-delivery-state/review-bridge` | Local listener state directory |
| `AGENT_REVIEW_RETRACTION_GRACE_SECONDS` | No | `0` | Optional quiet period after approval; feedback is still emitted immediately |
| `AGENT_REVIEW_LARK_TIMEOUT_SECONDS` | No | `30` | Per-command timeout for `lark-cli` calls |

Keep deployment-specific values in the local environment or a non-versioned launcher. Do not add real chat IDs, bot IDs, message IDs, internal hosts, or access credentials to this skill.

## Commands

Run from the target MR worktree:

```powershell
python <skill-directory>/scripts/review_bridge.py run `
  --chat-name "review-group" `
  --bot-name "review-bot" `
  --timeout 900 `
  --interval 3 `
  --chat-scan-interval 30 `
  --retraction-grace 0
```

Other useful modes:

```powershell
python <skill-directory>/scripts/review_bridge.py send --chat-name "review-group" --bot-name "review-bot"
python <skill-directory>/scripts/review_bridge.py inspect --state-file <local-state.json>
python <skill-directory>/scripts/review_bridge.py wait --state-file <local-state.json>
```

`--approval-settle` remains a compatibility alias for `--retraction-grace`. Use a nonzero
grace only when later bot retractions are frequent enough to justify delaying workflow
completion. The command emits machine-readable progress events to stderr and reserves stdout
for its single final JSON result.

Use `--branch-url` when the Git origin is SSH-only or cannot be converted into an HTTP(S) GitLab branch URL. The helper obtains GitLab authentication through the Git credential helper and never writes the returned credential to state.

## Local data

State contains repository/branch metadata, commit SHAs, Feishu message identifiers, bot identifiers, and listener cursors. Treat it as operationally sensitive even though it contains no access token. Keep the state directory out of Git and delete or archive it according to the organization's retention policy.
