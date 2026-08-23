"""GitLab MR 与飞书 Review Agent 之间的可靠发送和监听助手。

脚本只负责发送、读取和分类反馈；代码修复、测试、提交与最终合并决策由调用它的 agent
按 SKILL.md 执行。运行状态默认写入被 gitignore 的本地目录，不保存访问令牌。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import locale
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

DEFAULT_CHAT_NAME = os.environ.get("AGENT_REVIEW_CHAT_NAME", "")
DEFAULT_BOT_NAME = os.environ.get("AGENT_REVIEW_BOT_NAME", "")
DEFAULT_TARGET_BRANCH = os.environ.get("AGENT_REVIEW_TARGET_BRANCH", "main")
DEFAULT_STATE_ROOT = Path(
    os.environ.get(
        "AGENT_REVIEW_STATE_DIR",
        ".agentic-delivery-state/review-bridge",
    )
)
DEFAULT_TIMEOUT_SECONDS = 600
DEFAULT_INTERVAL_SECONDS = 3
DEFAULT_CHAT_SCAN_INTERVAL_SECONDS = 30
DEFAULT_RETRACTION_GRACE_SECONDS = int(
    os.environ.get("AGENT_REVIEW_RETRACTION_GRACE_SECONDS", "0")
)
DEFAULT_LARK_TIMEOUT_SECONDS = int(os.environ.get("AGENT_REVIEW_LARK_TIMEOUT_SECONDS", "30"))
IDEMPOTENCY_SCHEMA_VERSION = 3


class WorkflowError(RuntimeError):
    """工作流无法安全继续。"""


def parse_cli_json(output: str) -> dict[str, Any]:
    """从可能带进度提示的 lark-cli 输出中提取 JSON envelope。"""
    decoder = json.JSONDecoder()
    for index, character in enumerate(output):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(output[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "ok" in value:
            return value
    raise WorkflowError("lark-cli 没有返回可识别的 JSON envelope")


def require_ok(payload: dict[str, Any], stderr: str = "") -> dict[str, Any]:
    """API 错误必须显式失败，不能降级成“没有消息”。"""
    if payload.get("ok") is True:
        return payload
    detail = payload.get("error") or payload.get("msg") or payload
    suffix = f"；stderr={stderr.strip()}" if stderr.strip() else ""
    raise WorkflowError(f"lark-cli API 调用失败：{detail}{suffix}")


def flatten_messages(messages: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """递归展开消息和任意深度的 thread_replies，并按 message_id 去重。"""
    flattened: list[dict[str, Any]] = []
    seen: set[str] = set()
    stack = list(reversed(list(messages)))
    while stack:
        message = stack.pop()
        message_id = str(message.get("message_id") or "")
        if not message_id or message_id in seen:
            continue
        seen.add(message_id)
        flattened.append(message)
        replies = message.get("thread_replies") or []
        if isinstance(replies, list):
            stack.extend(reversed([item for item in replies if isinstance(item, dict)]))
    return flattened


def is_bot_message(message: dict[str, Any], app_id: str, open_bot_id: str) -> bool:
    sender = message.get("sender") or {}
    return bool(
        (app_id and sender.get("id") == app_id)
        or (open_bot_id and sender.get("open_bot_id") == open_bot_id)
    )


def classify_feedback(content: str) -> str:
    """优先接受结构化状态，只对明确的自然语言结论做保守分类。"""
    normalized = content.replace("<card>", "").replace("</card>", "").strip()
    lowered = normalized.lower()
    try:
        structured = json.loads(normalized)
    except (json.JSONDecodeError, TypeError):
        structured = None
    if isinstance(structured, dict):
        status = str(structured.get("status") or "")
        if status in {
            "changes_required",
            "review_approved",
            "waiting_confirmation",
            "verify_merge",
            "unknown_feedback",
        }:
            return status
    reissued_markers = (
        "已作废并重发",
        "已作废，重新发",
        "已重发确认卡",
        "重新发出确认卡",
    )
    confirmation_markers = (
        "已发确认卡",
        "确认卡已发",
        "发出合并确认卡",
        "等待确认",
        "请确认合并",
        "点确认",
    )
    if any(marker in normalized for marker in reissued_markers):
        return "waiting_confirmation"
    revoked_markers = (
        "确认卡已作废",
        "卡已作废",
        "撤回确认卡",
        "上一轮判错了",
        "上一轮判断错了",
    )
    if any(marker in normalized for marker in revoked_markers):
        return "changes_required"
    change_markers = (
        "修改后再合",
        "合不了",
        "不予通过",
        "需要开发做的",
        "继续优化",
        "存在冲突",
        "没发卡",
        "卡在",
        "你让作者做",
    )
    if any(marker in normalized for marker in change_markers):
        return "changes_required"
    if "has_conflicts: true" in lowered or "detailed_merge_status: conflict" in lowered:
        return "changes_required"
    if any(marker in normalized for marker in confirmation_markers):
        return "waiting_confirmation"
    if any(marker in normalized for marker in ("建议合并", "评审通过", "结论：通过")):
        return "review_approved"
    if any(marker in normalized for marker in ("已合并", "合并完成", "merged")):
        return "verify_merge"
    return "unknown_feedback"


def _gitlab_credentials(branch_url: str) -> tuple[str, str]:
    parts = urlsplit(branch_url)
    credential_input = f"protocol={parts.scheme}\nhost={parts.netloc}\n\n"
    process = subprocess.run(
        ["git", "credential", "fill"],
        input=credential_input,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if process.returncode != 0:
        raise WorkflowError("无法从 git credential helper 读取 GitLab 凭据")
    values = dict(
        line.split("=", 1)
        for line in process.stdout.splitlines()
        if "=" in line
    )
    return values.get("username", ""), values.get("password", "")


def query_gitlab_mr_state(branch_url: str, branch: str, head: str) -> dict[str, Any]:
    """只用 GitLab 结构化状态确认 merged，绝不从机器人散文推断。"""
    parts = urlsplit(branch_url)
    marker = "/-/tree/"
    if marker not in parts.path:
        raise WorkflowError("branch URL 不含 /-/tree/，无法定位 GitLab 项目")
    project_path = parts.path.split(marker, 1)[0].strip("/")
    query = urlencode(
        {
            "source_branch": branch,
            "target_branch": DEFAULT_TARGET_BRANCH,
            "state": "all",
            "order_by": "updated_at",
            "sort": "desc",
        }
    )
    api_url = urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            f"/api/v4/projects/{quote(project_path, safe='')}/merge_requests",
            query,
            "",
        )
    )
    username, token = _gitlab_credentials(branch_url)
    headers = {"Accept": "application/json"}
    if token:
        headers["PRIVATE-TOKEN"] = token
    elif username:
        raise WorkflowError("GitLab credential helper 没有返回可用 token")
    request = Request(api_url, headers=headers)
    try:
        with urlopen(request, timeout=15) as response:
            items = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise WorkflowError(f"查询 GitLab MR 状态失败：{exc}") from exc
    if not isinstance(items, list) or not items:
        raise WorkflowError(f"找不到 source_branch={branch} 的 MR")
    item = next((candidate for candidate in items if candidate.get("sha") == head), items[0])
    return {
        "iid": item.get("iid"),
        "state": item.get("state"),
        "merged_at": item.get("merged_at"),
        "sha": item.get("sha"),
        "web_url": item.get("web_url"),
    }


def _lark_executable() -> str:
    executable = shutil.which("lark-cli") or shutil.which("lark-cli.cmd")
    if not executable:
        raise WorkflowError("找不到 lark-cli，请先安装并完成用户授权")
    return executable


def lark_command_prefix(executable: str | None = None) -> list[str]:
    """Windows 直接调用 Node 入口，避免 .cmd 对 <at> 参数做重定向解析。"""
    resolved = Path(executable or _lark_executable())
    if sys.platform == "win32" and resolved.suffix.lower() == ".cmd":
        node = resolved.parent / "node.exe"
        entrypoint = resolved.parent / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js"
        if node.is_file() and entrypoint.is_file():
            return [str(node), str(entrypoint)]
    return [str(resolved)]


def decode_process_output(output: bytes) -> str:
    """兼容 lark-cli 在 Windows 管道中随控制台代码页输出中文。"""
    encodings = ["utf-8", locale.getpreferredencoding(False), "gb18030"]
    candidates: list[tuple[int, int, str]] = []
    for priority, encoding in enumerate(dict.fromkeys(encodings)):
        decoded = output.decode(encoding, errors="replace")
        candidates.append((decoded.count("\ufffd"), priority, decoded))
    return min(candidates)[2]


def run_lark(arguments: list[str]) -> dict[str, Any]:
    command = [*lark_command_prefix(), *arguments, "--format", "json"]
    try:
        process = subprocess.run(
            command,
            check=False,
            capture_output=True,
            timeout=DEFAULT_LARK_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise WorkflowError(
            f"lark-cli 子命令 {' '.join(arguments[:2])} 超过 "
            f"{DEFAULT_LARK_TIMEOUT_SECONDS} 秒未完成"
        ) from exc
    stdout = decode_process_output(process.stdout)
    stderr = decode_process_output(process.stderr)
    if process.returncode != 0:
        raise WorkflowError(
            f"lark-cli 子命令 {' '.join(arguments[:2])} 退出码 {process.returncode}；"
            f"stdout={stdout.strip()}；"
            f"stderr={stderr.strip()}"
        )
    return require_ok(parse_cli_json(stdout), stderr)


def run_git(arguments: list[str]) -> str:
    process = subprocess.run(
        ["git", *arguments],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if process.returncode != 0:
        raise WorkflowError(f"git {' '.join(arguments)} 失败：{process.stderr.strip()}")
    return process.stdout.strip()


def resolve_chat_and_bot(chat_name: str, bot_name: str) -> tuple[str, str, str]:
    if not chat_name or not bot_name:
        raise WorkflowError(
            "必须通过 --chat-name/--bot-name 或 AGENT_REVIEW_CHAT_NAME/"
            "AGENT_REVIEW_BOT_NAME 配置评审群和机器人"
        )
    chats_payload = run_lark(
        ["im", "+chat-search", "--as", "user", "--query", chat_name, "--chat-modes", "topic"]
    )
    chats = (chats_payload.get("data") or {}).get("chats") or []
    exact_chats = [chat for chat in chats if chat.get("name") == chat_name]
    if len(exact_chats) != 1:
        raise WorkflowError(f"群名 {chat_name!r} 精确匹配到 {len(exact_chats)} 个话题群")
    chat_id = str(exact_chats[0]["chat_id"])

    members_payload = run_lark(
        [
            "im",
            "+chat-members-list",
            "--as",
            "user",
            "--chat-id",
            chat_id,
            "--member-types",
            "bot",
            "--page-all",
        ]
    )
    bots = (members_payload.get("data") or {}).get("bots") or []
    exact_bots = [bot for bot in bots if bot.get("name") == bot_name]
    if len(exact_bots) != 1:
        raise WorkflowError(f"机器人 {bot_name!r} 精确匹配到 {len(exact_bots)} 个成员")
    bot = exact_bots[0]
    app_id = str(bot.get("app_id") or "")
    open_bot_id = str(bot.get("member_id") or "")
    if not app_id or not open_bot_id:
        raise WorkflowError("机器人成员信息缺少 app_id 或 member_id，禁止发送无效 @ 消息")
    return chat_id, app_id, open_bot_id


def current_branch_details(branch_url: str | None) -> tuple[str, str, str]:
    branch = run_git(["branch", "--show-current"])
    if not branch or branch == DEFAULT_TARGET_BRANCH:
        raise WorkflowError(
            f"当前必须是待评审的 feature/fix 分支，不能是 {DEFAULT_TARGET_BRANCH}"
        )
    head = run_git(["rev-parse", "HEAD"])
    if branch_url:
        return branch, head, branch_url

    remote = run_git(["remote", "get-url", "origin"])
    parts = urlsplit(remote)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise WorkflowError("origin 不是 HTTP(S) URL，请显式传 --branch-url")
    clean_host = parts.hostname or ""
    if parts.port is not None:
        clean_host = f"{clean_host}:{parts.port}"
    clean_remote = urlunsplit((parts.scheme, clean_host, parts.path, "", ""))
    repository_url = clean_remote.removesuffix(".git").rstrip("/")
    return branch, head, f"{repository_url}/-/tree/{quote(branch, safe='/')}"


def extract_sent_message_id(payload: dict[str, Any]) -> str:
    data = payload.get("data") or {}
    candidates = [data, data.get("message") or {}, data.get("item") or {}]
    for candidate in candidates:
        if isinstance(candidate, dict) and candidate.get("message_id"):
            return str(candidate["message_id"])
    raise WorkflowError("消息发送成功，但响应中没有 message_id，无法建立可靠监听")


def has_bot_mention(message: dict[str, Any], *bot_ids: str) -> bool:
    mentions = message.get("mentions") or []
    expected = {bot_id for bot_id in bot_ids if bot_id}
    return any(item.get("id") in expected for item in mentions if isinstance(item, dict))


def verify_trigger_message(
    message_id: str, app_id: str, open_bot_id: str
) -> dict[str, Any] | None:
    payload = run_lark(
        [
            "im",
            "+messages-mget",
            "--as",
            "user",
            "--message-ids",
            message_id,
            "--no-reactions",
        ]
    )
    roots = (payload.get("data") or {}).get("messages") or []
    message = next((item for item in roots if item.get("message_id") == message_id), None)
    return message if message and has_bot_mention(message, app_id, open_bot_id) else None


def build_review_message(branch: str, branch_url: str, head: str, note: str = "") -> str:
    message = f"[评审闭环] 合并分支 {branch} {branch_url}；冻结 head {head}"
    return f"{message}；说明：{note.strip()}" if note.strip() else message


def send_review_request(
    chat_name: str,
    bot_name: str,
    branch_url: str | None,
    note: str = "",
) -> dict[str, Any]:
    branch, head, resolved_url = current_branch_details(branch_url)
    chat_id, app_id, open_bot_id = resolve_chat_and_bot(chat_name, bot_name)
    message_text = build_review_message(branch, resolved_url, head, note)
    content = json.dumps(
        {"text": f'<at user_id="{open_bot_id}">{bot_name}</at> {message_text}'},
        ensure_ascii=False,
    )
    idempotency_source = f"v{IDEMPOTENCY_SCHEMA_VERSION}:{branch}:{head}:{app_id}"
    idempotency_key = "review-" + hashlib.sha256(idempotency_source.encode()).hexdigest()[:40]
    payload = run_lark(
        [
            "im",
            "+messages-send",
            "--as",
            "user",
            "--chat-id",
            chat_id,
            "--content",
            content,
            "--msg-type",
            "text",
            "--idempotency-key",
            idempotency_key,
        ]
    )
    message_id = extract_sent_message_id(payload)
    trigger = verify_trigger_message(message_id, app_id, open_bot_id)
    return {
        "branch": branch,
        "head": head,
        "branch_url": resolved_url,
        "chat_id": chat_id,
        "bot_app_id": app_id,
        "bot_open_id": open_bot_id,
        "message_id": message_id,
        "trigger_verified": bool(trigger),
        "trigger_message_position": trigger.get("message_position") if trigger else None,
        "trigger_create_time": trigger.get("create_time") if trigger else None,
        "idempotency_key": idempotency_key,
    }


def inspect_messages(message_ids: list[str], app_id: str, open_bot_id: str) -> dict[str, Any]:
    if not message_ids:
        raise WorkflowError("至少需要一个 om_ 消息 ID")
    payload = run_lark(
        [
            "im",
            "+messages-mget",
            "--as",
            "user",
            "--message-ids",
            ",".join(dict.fromkeys(message_ids)),
            "--no-reactions",
        ]
    )
    roots = (payload.get("data") or {}).get("messages") or []
    messages = flatten_messages(roots)
    bot_messages = [item for item in messages if is_bot_message(item, app_id, open_bot_id)]
    return {
        "messages": messages,
        "bot_messages": bot_messages,
        "total": len(messages),
    }


def _position(message: dict[str, Any]) -> int | None:
    try:
        return int(message.get("message_position"))
    except (TypeError, ValueError):
        return None


def bot_messages_after_position(
    messages: Iterable[dict[str, Any]],
    app_id: str,
    open_bot_id: str,
    after_position: int,
) -> list[dict[str, Any]]:
    """筛选群内游标之后的新机器人消息，兼容根话题和嵌套回复。"""
    matched = [
        message
        for message in flatten_messages(messages)
        if is_bot_message(message, app_id, open_bot_id)
        and _position(message) is not None
        and _position(message) > after_position
    ]
    return sorted(matched, key=lambda message: _position(message) or 0)


def inspect_chat_bot_messages(
    chat_id: str,
    app_id: str,
    open_bot_id: str,
    after_position: int,
    page_limit: int = 10,
) -> list[dict[str, Any]]:
    """扫描整个群的新消息；机器人把结果发到外框/其他话题时也能定位。"""
    collected: dict[str, dict[str, Any]] = {}
    page_token = ""
    for _ in range(page_limit):
        arguments = [
            "im",
            "+chat-messages-list",
            "--as",
            "user",
            "--chat-id",
            chat_id,
            "--order",
            "desc",
            "--page-size",
            "50",
            "--no-reactions",
        ]
        if page_token:
            arguments.extend(["--page-token", page_token])
        payload = run_lark(arguments)
        data = payload.get("data") or {}
        page_messages = data.get("messages") or []
        for message in bot_messages_after_position(
            page_messages, app_id, open_bot_id, after_position
        ):
            collected[str(message["message_id"])] = message

        page_positions = [
            position
            for item in page_messages
            if (position := _position(item)) is not None
        ]
        if (page_positions and min(page_positions) <= after_position) or not data.get("has_more"):
            break
        page_token = str(data.get("page_token") or "")
        if not page_token:
            break
    return sorted(collected.values(), key=lambda message: _position(message) or 0)


def feedback_result(
    message: dict[str, Any],
    source: str,
    watched_message_ids: list[str],
    branch_url: str = "",
    branch: str = "",
    head: str = "",
) -> dict[str, Any]:
    content = str(message.get("content") or "")
    status = classify_feedback(content)
    gitlab_mr = None
    if status == "verify_merge":
        if not branch_url or not branch or not head:
            status = "unknown_feedback"
        else:
            gitlab_mr = query_gitlab_mr_state(branch_url, branch, head)
            status = (
                "merged"
                if gitlab_mr.get("state") == "merged" and gitlab_mr.get("merged_at")
                else "unknown_feedback"
            )
    result = {
        "status": status,
        "source": source,
        "message_id": message.get("message_id"),
        "thread_id": message.get("thread_id"),
        "message_position": message.get("message_position"),
        "message_app_link": message.get("message_app_link"),
        "create_time": message.get("create_time"),
        "content": content,
        "watched_message_ids": watched_message_ids,
    }
    if gitlab_mr is not None:
        result["gitlab_mr"] = gitlab_mr
    return result


def now_iso() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


def progress_event(
    event: str,
    feedback: dict[str, Any],
    branch: str,
    head: str,
    retraction_grace_seconds: int,
) -> dict[str, Any]:
    """Build a machine-readable progress event without changing final stdout."""
    return {
        "event": event,
        "observed_at": now_iso(),
        "branch": branch,
        "head": head,
        "retraction_grace_seconds": max(0, retraction_grace_seconds),
        "feedback": dict(feedback),
    }


def emit_progress_event(event: dict[str, Any]) -> None:
    """Flush progress to stderr while reserving stdout for the final JSON result."""
    print(json.dumps(event, ensure_ascii=False), file=sys.stderr, flush=True)


def wait_for_feedback(
    message_ids: list[str],
    app_id: str,
    open_bot_id: str,
    timeout: int,
    interval: int,
    chat_id: str = "",
    after_position: int | None = None,
    seen_bot_message_ids: Iterable[str] = (),
    branch_url: str = "",
    branch: str = "",
    head: str = "",
    approval_settle_seconds: int = 0,
    chat_scan_interval: int = DEFAULT_CHAT_SCAN_INTERVAL_SECONDS,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    initial_provisional: dict[str, Any] | None = None,
    initial_provisional_elapsed_seconds: float = 0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    seen = set(seen_bot_message_ids)
    grace_seconds = max(0, approval_settle_seconds)
    consumed: list[str] = list(
        dict.fromkeys((initial_provisional or {}).get("consumed_message_ids") or [])
    )
    provisional = dict(initial_provisional) if initial_provisional else None
    settle_deadline: float | None = None
    last_chat_scan_at: float | None = None
    if provisional is not None:
        remaining = max(0.0, grace_seconds - max(0.0, initial_provisional_elapsed_seconds))
        settle_deadline = time.monotonic() + remaining

    def order_key(item: tuple[dict[str, Any], str]) -> tuple[int, int, str]:
        message, _source = item
        try:
            created = int(message.get("create_time") or 0)
        except (TypeError, ValueError):
            created = 0
        position = _position(message) or 0
        return created, position, str(message.get("message_id") or "")

    while True:
        iteration_started = time.monotonic()
        result = inspect_messages(message_ids, app_id, open_bot_id)
        candidates: list[tuple[dict[str, Any], str]] = [
            (message, "trigger_thread")
            for message in result["bot_messages"]
            if message.get("message_id") not in seen
        ]
        chat_scan_due = (
            last_chat_scan_at is None
            or chat_scan_interval <= 0
            or iteration_started - last_chat_scan_at >= chat_scan_interval
        )
        if chat_id and after_position is not None and chat_scan_due:
            chat_bot_messages = inspect_chat_bot_messages(
                chat_id, app_id, open_bot_id, after_position
            )
            last_chat_scan_at = iteration_started
            candidates.extend(
                (message, "chat_scan")
                for message in chat_bot_messages
                if message.get("message_id") not in seen
            )
        deduplicated: dict[str, tuple[dict[str, Any], str]] = {}
        for candidate in candidates:
            message_id = str(candidate[0].get("message_id") or "")
            if message_id:
                deduplicated[message_id] = candidate
        ordered = sorted(deduplicated.values(), key=order_key)
        if ordered:
            for message, _source in ordered:
                message_id = str(message.get("message_id") or "")
                seen.add(message_id)
                consumed.append(message_id)
            message, source = ordered[-1]
            feedback = feedback_result(
                message,
                source,
                message_ids,
                branch_url,
                branch,
                head,
            )
            feedback["consumed_message_ids"] = list(dict.fromkeys(consumed))
            if feedback["status"] in {"review_approved", "waiting_confirmation"}:
                provisional = feedback
                settle_deadline = time.monotonic() + grace_seconds
                if grace_seconds <= 0:
                    feedback["approval_settled"] = True
                    if on_progress is not None:
                        on_progress(
                            progress_event(
                                "feedback_detected",
                                feedback,
                                branch,
                                head,
                                grace_seconds,
                            )
                        )
                    return feedback
                if on_progress is not None:
                    on_progress(
                        progress_event(
                            "feedback_detected",
                            feedback,
                            branch,
                            head,
                            grace_seconds,
                        )
                    )
            else:
                if on_progress is not None:
                    event_name = (
                        "feedback_superseded"
                        if provisional is not None
                        else "feedback_detected"
                    )
                    on_progress(
                        progress_event(
                            event_name,
                            feedback,
                            branch,
                            head,
                            grace_seconds,
                        )
                    )
                return feedback
        if provisional is not None and settle_deadline is not None:
            if time.monotonic() >= settle_deadline:
                provisional["approval_settled"] = True
                provisional["consumed_message_ids"] = list(dict.fromkeys(consumed))
                if on_progress is not None:
                    on_progress(
                        progress_event(
                            "feedback_settled",
                            provisional,
                            branch,
                            head,
                            grace_seconds,
                        )
                    )
                return provisional
        if time.monotonic() >= deadline:
            timed_out: dict[str, Any] = {
                "status": "timeout",
                "watched_message_ids": message_ids,
                "consumed_message_ids": list(dict.fromkeys(consumed)),
            }
            if provisional is not None:
                timed_out["provisional_feedback"] = provisional
            return timed_out
        time.sleep(interval)


def state_path(branch: str) -> Path:
    safe_branch = branch.replace("/", "-").replace("\\", "-")
    return DEFAULT_STATE_ROOT / f"{safe_branch}.json"


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise WorkflowError(f"状态文件不存在：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def update_state_from_progress(
    path: Path,
    state: dict[str, Any],
    event: dict[str, Any],
) -> None:
    """Persist observed feedback before exposing it to the caller."""
    feedback = dict(event.get("feedback") or {})
    consumed_ids = list(feedback.get("consumed_message_ids") or [])
    if feedback.get("message_id") and not consumed_ids:
        consumed_ids = [str(feedback["message_id"])]
    if consumed_ids:
        state["seen_bot_message_ids"] = list(
            dict.fromkeys(
                [
                    *list(state.get("seen_bot_message_ids") or []),
                    *consumed_ids,
                ]
            )
        )
    position = _position(feedback)
    if position is not None:
        state["listener_after_position"] = max(
            int(state.get("listener_after_position") or 0),
            position,
        )
    state["last_progress_event"] = event
    grace_seconds = int(event.get("retraction_grace_seconds") or 0)
    is_pending_approval = (
        feedback.get("status") in {"review_approved", "waiting_confirmation"}
        and not feedback.get("approval_settled")
        and grace_seconds > 0
    )
    if is_pending_approval:
        state["pending_feedback"] = feedback
        state["pending_feedback_observed_at_epoch"] = time.time()
        state["retraction_grace_seconds"] = grace_seconds
    else:
        state.pop("pending_feedback", None)
        state.pop("pending_feedback_observed_at_epoch", None)
    save_state(path, state)


def state_progress_handler(
    path: Path | None,
    state: dict[str, Any] | None,
) -> Callable[[dict[str, Any]], None]:
    def handle(event: dict[str, Any]) -> None:
        if path is not None and state is not None:
            update_state_from_progress(path, state, event)
        emit_progress_event(event)

    return handle


def add_wait_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL_SECONDS)
    parser.add_argument(
        "--chat-scan-interval",
        type=int,
        default=DEFAULT_CHAT_SCAN_INTERVAL_SECONDS,
        help="群级兜底扫描间隔秒数；根消息仍按 --interval 快速轮询",
    )
    parser.add_argument(
        "--retraction-grace",
        "--approval-settle",
        dest="retraction_grace",
        type=int,
        default=None,
        help="批准后继续等待撤回消息的可选宽限期；默认 0 秒立即返回",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    common_send = argparse.ArgumentParser(add_help=False)
    common_send.add_argument("--chat-name", default=DEFAULT_CHAT_NAME)
    common_send.add_argument("--bot-name", default=DEFAULT_BOT_NAME)
    common_send.add_argument("--branch-url")
    common_send.add_argument("--note", default="", help="附加给评审机器人的本轮变更说明")

    subparsers.add_parser("send", parents=[common_send], help="发送幂等评审请求")

    for command in ("wait", "inspect"):
        child = subparsers.add_parser(command, help=f"{command} 已发送消息")
        child.add_argument("--message-id", action="append", default=[])
        child.add_argument("--state-file", type=Path)
        child.add_argument("--bot-app-id")
        child.add_argument("--bot-open-id")
        child.add_argument("--chat-id")
        child.add_argument("--after-position", type=int)
        if command == "wait":
            add_wait_arguments(child)

    run_parser = subparsers.add_parser("run", parents=[common_send], help="发送并等待一轮反馈")
    add_wait_arguments(run_parser)
    return parser


def _watch_context(
    args: argparse.Namespace,
) -> tuple[
    list[str], str, str, str, int | None, list[str], str, str, str
]:
    state = load_state(args.state_file) if args.state_file else {}
    message_ids = args.message_id or state.get("message_ids") or []
    app_id = args.bot_app_id or state.get("bot_app_id") or ""
    open_bot_id = args.bot_open_id or state.get("bot_open_id") or ""
    chat_id = args.chat_id or state.get("chat_id") or ""
    after_position = args.after_position
    if after_position is None:
        saved_position = state.get("listener_after_position")
        if saved_position is None:
            saved_position = state.get("trigger_message_position")
        if saved_position is not None:
            after_position = int(saved_position)
    seen_bot_message_ids = list(state.get("seen_bot_message_ids") or [])
    branch = str(state.get("branch") or "")
    head = str(state.get("head") or "")
    branch_url = str(state.get("branch_url") or "")
    if not app_id and not open_bot_id:
        raise WorkflowError("需要 --bot-app-id / --bot-open-id 或包含机器人 ID 的状态文件")
    return (
        message_ids,
        app_id,
        open_bot_id,
        chat_id,
        after_position,
        seen_bot_message_ids,
        branch_url,
        branch,
        head,
    )


def resolve_retraction_grace(
    configured: int | None,
    state: dict[str, Any] | None = None,
) -> int:
    if configured is not None:
        return max(0, configured)
    if state and state.get("retraction_grace_seconds") is not None:
        return max(0, int(state["retraction_grace_seconds"]))
    return max(0, DEFAULT_RETRACTION_GRACE_SECONDS)


def provisional_elapsed_seconds(state: dict[str, Any]) -> float:
    started = state.get("pending_feedback_observed_at_epoch")
    if started is None:
        return 0
    try:
        return max(0.0, time.time() - float(started))
    except (TypeError, ValueError):
        return 0


def main() -> int:
    # PowerShell 重定向时 Python 可能沿用 GBK；固定 UTF-8，避免正确解析后再次乱码输出。
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    args = build_parser().parse_args()
    try:
        if args.command in {"send", "run"}:
            sent = send_review_request(args.chat_name, args.bot_name, args.branch_url, args.note)
            path = state_path(sent["branch"])
            existing_state = load_state(path) if path.exists() else {}
            same_review = (
                existing_state.get("head") == sent["head"]
                and existing_state.get("message_id") == sent["message_id"]
            )
            state = {
                **(existing_state if same_review else {}),
                **sent,
                "message_ids": [sent["message_id"]],
                "seen_bot_message_ids": (
                    list(existing_state.get("seen_bot_message_ids") or [])
                    if same_review
                    else []
                ),
            }
            grace_seconds = resolve_retraction_grace(
                getattr(args, "retraction_grace", None),
                state,
            )
            state["retraction_grace_seconds"] = grace_seconds
            save_state(path, state)
            if not sent["trigger_verified"]:
                raise WorkflowError(
                    f"已发送消息 {sent['message_id']}，但回读未发现机器人 mention；"
                    "已保存状态并停止等待，禁止直接重发"
                )
            if args.command == "send":
                result: dict[str, Any] = {"status": "sent", "state_file": str(path), **sent}
            else:
                feedback = wait_for_feedback(
                    state["message_ids"],
                    sent["bot_app_id"],
                    sent["bot_open_id"],
                    args.timeout,
                    args.interval,
                    sent["chat_id"],
                    (
                        int(
                            state.get("listener_after_position")
                            or sent["trigger_message_position"]
                        )
                        if (
                            state.get("listener_after_position") is not None
                            or sent["trigger_message_position"] is not None
                        )
                        else None
                    ),
                    state["seen_bot_message_ids"],
                    sent["branch_url"],
                    sent["branch"],
                    sent["head"],
                    grace_seconds,
                    args.chat_scan_interval,
                    state_progress_handler(path, state),
                    state.get("pending_feedback"),
                    provisional_elapsed_seconds(state),
                )
                consumed_ids = list(feedback.get("consumed_message_ids") or [])
                if feedback.get("message_id") and not consumed_ids:
                    consumed_ids = [str(feedback["message_id"])]
                if consumed_ids:
                    state["seen_bot_message_ids"] = list(
                        dict.fromkeys(
                            [
                                *state["seen_bot_message_ids"],
                                *consumed_ids,
                            ]
                        )
                    )
                    save_state(path, state)
                result = {"state_file": str(path), **sent, "feedback": feedback}
        else:
            watch_state = load_state(args.state_file) if args.state_file else {}
            (
                message_ids,
                app_id,
                open_bot_id,
                chat_id,
                after_position,
                seen_bot_message_ids,
                branch_url,
                branch,
                head,
            ) = _watch_context(args)
            if args.command == "inspect":
                inspected = inspect_messages(message_ids, app_id, open_bot_id)
                chat_bot_messages = (
                    inspect_chat_bot_messages(
                        chat_id, app_id, open_bot_id, after_position
                    )
                    if chat_id and after_position is not None
                    else []
                )
                result = {
                    "status": "inspected",
                    "messages": inspected["messages"],
                    "bot_message_count": len(inspected["bot_messages"]),
                    "chat_bot_messages": chat_bot_messages,
                }
            else:
                grace_seconds = resolve_retraction_grace(
                    args.retraction_grace,
                    watch_state,
                )
                if args.state_file:
                    watch_state["retraction_grace_seconds"] = grace_seconds
                    save_state(args.state_file, watch_state)
                result = wait_for_feedback(
                    message_ids,
                    app_id,
                    open_bot_id,
                    args.timeout,
                    args.interval,
                    chat_id,
                    after_position,
                    seen_bot_message_ids,
                    branch_url,
                    branch,
                    head,
                    grace_seconds,
                    args.chat_scan_interval,
                    state_progress_handler(args.state_file, watch_state),
                    watch_state.get("pending_feedback"),
                    provisional_elapsed_seconds(watch_state),
                )
                consumed_ids = list(result.get("consumed_message_ids") or [])
                if result.get("message_id") and not consumed_ids:
                    consumed_ids = [str(result["message_id"])]
                if args.state_file and consumed_ids:
                    state = load_state(args.state_file)
                    state["seen_bot_message_ids"] = list(
                        dict.fromkeys(
                            [
                                *list(state.get("seen_bot_message_ids") or []),
                                *consumed_ids,
                            ]
                        )
                    )
                    save_state(args.state_file, state)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("status") != "timeout" else 2
    except (WorkflowError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(
            json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
