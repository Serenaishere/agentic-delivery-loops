# Requirements Queue

## REQ-001 | Preserve form values after validation failure
- 状态: ready
- 类型: fix
- 依赖: none

### 需求
When client-side validation fails, keep all entered values and show an actionable message next to each invalid field.

### 验收标准
- Invalid input does not trigger the API request.
- Entered values remain visible after validation.
- Each invalid field shows a specific message.
- Relevant automated tests pass.

### 补充说明
Do not change authorization or server-side validation behavior.

## REQ-002 | Add an export action
- 状态: paused
- 类型: feature
- 依赖: none

### 需求
Add an export action for the currently filtered list.

### 验收标准
- The exported data uses the visible filter conditions.
- Empty results produce a clear non-error response.
- Relevant automated tests pass.

### 补充说明
Resume only after the export format is confirmed.
