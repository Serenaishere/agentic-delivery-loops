# Requirement queue format

The queue is an ordered Markdown document. Each item has a stable `REQ-nnn` ID, a queue status, a branch kind, dependencies, requirement text, and acceptance criteria.

```markdown
# Requirements Queue

## REQ-001 | Reject an invalid form submission
- 状态: ready
- 类型: fix
- 依赖: none

### 需求
When validation fails, preserve the entered values and show field-level errors.

### 验收标准
- Invalid input does not trigger the API call.
- Each invalid field displays an actionable message.
- Existing automated tests pass.

### 补充说明
Do not change authorization behavior.
```

Queue statuses are `ready`, `paused`, and `cancelled`. Runtime state is stored separately and may be `ready`, `developing`, `reviewing`, `review_approved`, `waiting_merge`, `waiting_user`, `paused`, `failed`, `completed`, or `cancelled`.

The parser ignores fenced examples, rejects duplicate IDs, and requires non-empty requirement and acceptance sections. It processes items in document order and allows only one active requirement.

## File locations

The CLI resolves these paths relative to its working directory unless overridden:

| Variable / option | Default |
| --- | --- |
| `AGENT_DELIVERY_QUEUE` / `--queue` | `requirements-queue.md` |
| `AGENT_DELIVERY_QUESTIONS` / `--questions` | `requirements-to-confirm.md` |
| `AGENT_DELIVERY_STATE_DIR` / `--state-dir` | `.agentic-delivery-state/queue` |

The queue may be versioned in a private planning repository when appropriate. The question file and runtime state should remain local unless the user explicitly chooses another controlled storage location.
