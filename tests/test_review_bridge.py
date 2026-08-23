import subprocess
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).parents[1]
    / "skills"
    / "agent-review-bridge"
    / "scripts"
    / "review_bridge.py"
)
SPEC = spec_from_file_location("review_bridge", SCRIPT)
assert SPEC and SPEC.loader
WORKFLOW = module_from_spec(SPEC)
SPEC.loader.exec_module(WORKFLOW)


def test_flatten_messages_finds_bot_in_nested_thread_replies():
    roots = [
        {
            "message_id": "om_root",
            "sender": {"id": "ou_user"},
            "thread_replies": [
                {
                    "message_id": "om_bot",
                    "content": "修改后再合",
                    "sender": {
                        "id": "cli_bot",
                        "open_bot_id": "ou_bot",
                    },
                }
            ],
        }
    ]

    messages = WORKFLOW.flatten_messages(roots)

    assert [message["message_id"] for message in messages] == ["om_root", "om_bot"]
    assert WORKFLOW.is_bot_message(messages[1], "cli_bot", "ou_bot")


def test_flatten_messages_recurses_and_deduplicates_message_ids():
    duplicate = {"message_id": "om_duplicate", "sender": {"id": "ou_user"}}
    roots = [
        {
            "message_id": "om_root",
            "thread_replies": [
                {
                    "message_id": "om_parent",
                    "thread_replies": [duplicate],
                },
                duplicate,
            ],
        }
    ]

    messages = WORKFLOW.flatten_messages(roots)

    assert [item["message_id"] for item in messages] == [
        "om_root",
        "om_parent",
        "om_duplicate",
    ]


def test_parse_cli_json_ignores_progress_but_rejects_missing_envelope():
    payload = WORKFLOW.parse_cli_json('[page 1] fetching...\n{"ok":true,"data":{"messages":[]}}')
    assert payload["ok"] is True

    with pytest.raises(WORKFLOW.WorkflowError, match="JSON envelope"):
        WORKFLOW.parse_cli_json("[page 1] fetching...")


def test_decode_process_output_handles_utf8_and_windows_gb18030():
    text = "Review Agent：修改后再合"

    assert WORKFLOW.decode_process_output(text.encode("utf-8")) == text
    assert WORKFLOW.decode_process_output(text.encode("gb18030")) == text


def test_windows_cmd_wrapper_is_replaced_by_node_entrypoint(monkeypatch, tmp_path):
    executable = tmp_path / "lark-cli.cmd"
    node = tmp_path / "node.exe"
    entrypoint = tmp_path / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js"
    executable.write_text("wrapper", encoding="utf-8")
    node.write_text("node", encoding="utf-8")
    entrypoint.parent.mkdir(parents=True)
    entrypoint.write_text("cli", encoding="utf-8")
    monkeypatch.setattr(WORKFLOW.sys, "platform", "win32")

    assert WORKFLOW.lark_command_prefix(str(executable)) == [str(node), str(entrypoint)]


def test_bot_mention_requires_stable_app_id():
    message = {
        "mentions": [
            {"id": "cli_other", "name": "其他机器人"},
            {"id": "cli_review_bot", "name": "Review Agent"},
        ]
    }

    assert WORKFLOW.has_bot_mention(message, "cli_review_bot", "ou_review_bot") is True
    assert WORKFLOW.has_bot_mention(message, "", "") is False
    assert WORKFLOW.has_bot_mention({"content": "@Review Agent"}, "cli_review_bot") is False


def test_bot_mention_accepts_open_bot_id_from_send_echo():
    message = {"mentions": [{"id": "ou_review_bot", "name": "Review Agent"}]}

    assert WORKFLOW.has_bot_mention(message, "cli_review_bot", "ou_review_bot") is True


def test_review_message_discloses_frozen_head_and_optional_note():
    message = WORKFLOW.build_review_message(
        "fix/example",
        "https://gitlab.example.com/group/project/-/tree/fix/example",
        "abc123full",
        "updated validation and tests",
    )

    assert "冻结 head abc123full" in message
    assert "说明：updated validation and tests" in message
    assert message.startswith("[评审闭环]")


def test_branch_url_preserves_port_but_removes_embedded_userinfo(monkeypatch):
    values = {
        ("branch", "--show-current"): "fix/example",
        ("rev-parse", "HEAD"): "a" * 40,
        ("remote", "get-url", "origin"): (
            "https://user@gitlab.example.com:8443/group/project.git"
        ),
    }
    monkeypatch.setattr(WORKFLOW, "run_git", lambda arguments: values[tuple(arguments)])

    branch, head, url = WORKFLOW.current_branch_details(None)

    assert branch == "fix/example"
    assert head == "a" * 40
    assert url == "https://gitlab.example.com:8443/group/project/-/tree/fix/example"


def test_api_error_is_not_treated_as_empty_messages():
    with pytest.raises(WORKFLOW.WorkflowError, match="API 调用失败"):
        WORKFLOW.require_ok(
            {"ok": False, "error": {"code": 99992402, "message": "field validation failed"}},
            "request failed",
        )


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("<card>合不了——has_conflicts: true</card>", "changes_required"),
        ("六条整改通过，修改后再合", "changes_required"),
        ("冲突过了，但还是没发卡，卡在两件事上", "changes_required"),
        ("复看通过，已经发出合并确认卡", "waiting_confirmation"),
        ("MR 已合并，等待 CI", "verify_merge"),
        ("确认卡已发出。等合并完成后我会回写 SHA", "waiting_confirmation"),
        ("等待维护者点确认。合并完成后我会回写 pipeline", "waiting_confirmation"),
        ('{"status":"changes_required","summary":"tests failed"}', "changes_required"),
        ("上一轮判断错了，确认卡已作废", "changes_required"),
        ("旧卡已作废并重发；复核当前 head：结论建议合并", "waiting_confirmation"),
        ("MR!197 已经合进 main 了", "unknown_feedback"),
        ("结论：建议合并", "review_approved"),
        ("我看过了", "unknown_feedback"),
    ],
)
def test_classify_feedback_is_conservative(content, expected):
    assert WORKFLOW.classify_feedback(content) == expected


def test_chat_scan_finds_bot_root_after_trigger_position():
    messages = [
        {
            "message_id": "om_bot_outer",
            "message_position": "75",
            "content": "冲突过了，但还是没发卡",
            "sender": {"id": "cli_bot", "open_bot_id": "ou_bot"},
        },
        {
            "message_id": "om_trigger",
            "message_position": "74",
            "sender": {"id": "ou_user"},
            "thread_replies": [
                {
                    "message_id": "om_old_bot",
                    "message_position": "70",
                    "sender": {"id": "cli_bot", "open_bot_id": "ou_bot"},
                }
            ],
        },
    ]

    matched = WORKFLOW.bot_messages_after_position(messages, "cli_bot", "ou_bot", 74)

    assert [item["message_id"] for item in matched] == ["om_bot_outer"]


def test_wait_falls_back_to_chat_scan(monkeypatch):
    outer_reply = {
        "message_id": "om_outer",
        "message_position": "75",
        "thread_id": "omt_other",
        "content": "冲突过了，但还是没发卡",
    }
    monkeypatch.setattr(
        WORKFLOW,
        "inspect_messages",
        lambda *_args: {"messages": [], "bot_messages": [], "total": 0},
    )
    monkeypatch.setattr(
        WORKFLOW,
        "inspect_chat_bot_messages",
        lambda *_args: [outer_reply],
    )

    result = WORKFLOW.wait_for_feedback(
        ["om_trigger"], "cli_bot", "ou_bot", 1, 0, "oc_chat", 74
    )

    assert result["status"] == "changes_required"
    assert result["source"] == "chat_scan"
    assert result["thread_id"] == "omt_other"


def test_newer_chat_retraction_overrides_thread_confirmation(monkeypatch):
    confirmation = {
        "message_id": "om_confirmation",
        "message_position": "75",
        "create_time": "100",
        "content": "复看通过，已经发出合并确认卡",
    }
    retraction = {
        "message_id": "om_retraction",
        "message_position": "76",
        "create_time": "200",
        "content": "上一轮判断错了，确认卡已作废，需要继续修改",
    }
    monkeypatch.setattr(
        WORKFLOW,
        "inspect_messages",
        lambda *_args: {
            "messages": [confirmation],
            "bot_messages": [confirmation],
            "total": 1,
        },
    )
    monkeypatch.setattr(
        WORKFLOW,
        "inspect_chat_bot_messages",
        lambda *_args: [retraction],
    )

    result = WORKFLOW.wait_for_feedback(
        ["om_trigger"],
        "cli_bot",
        "ou_bot",
        1,
        0,
        "oc_chat",
        74,
        approval_settle_seconds=180,
    )

    assert result["status"] == "changes_required"
    assert result["message_id"] == "om_retraction"
    assert result["consumed_message_ids"] == ["om_confirmation", "om_retraction"]


def test_merge_claim_requires_structured_gitlab_merged_state(monkeypatch):
    message = {
        "message_id": "om_merge_claim",
        "content": "MR 已合并，等待 CI",
    }
    monkeypatch.setattr(
        WORKFLOW,
        "query_gitlab_mr_state",
        lambda *_args: {"state": "opened", "merged_at": None},
    )
    not_merged = WORKFLOW.feedback_result(
        message,
        "chat_scan",
        ["om_trigger"],
        "https://gitlab.example.com/group/project/-/tree/fix/example",
        "fix/example",
        "abc123",
    )
    assert not_merged["status"] == "unknown_feedback"

    monkeypatch.setattr(
        WORKFLOW,
        "query_gitlab_mr_state",
        lambda *_args: {"state": "merged", "merged_at": "2024-01-01T00:00:00Z"},
    )
    merged = WORKFLOW.feedback_result(
        message,
        "chat_scan",
        ["om_trigger"],
        "https://gitlab.example.com/group/project/-/tree/fix/example",
        "fix/example",
        "abc123",
    )
    assert merged["status"] == "merged"


def test_seen_bot_reply_is_not_reused(monkeypatch):
    old_reply = {
        "message_id": "om_old",
        "message_position": "75",
        "content": "修改后再合",
    }
    new_reply = {
        "message_id": "om_new",
        "message_position": "76",
        "content": "建议合并",
    }
    monkeypatch.setattr(
        WORKFLOW,
        "inspect_messages",
        lambda *_args: {"messages": [old_reply], "bot_messages": [old_reply], "total": 1},
    )
    monkeypatch.setattr(WORKFLOW, "inspect_chat_bot_messages", lambda *_args: [new_reply])

    result = WORKFLOW.wait_for_feedback(
        ["om_trigger"],
        "cli_bot",
        "ou_bot",
        1,
        0,
        "oc_chat",
        74,
        ["om_old"],
    )

    assert result["message_id"] == "om_new"
    assert result["status"] == "review_approved"


def test_chat_pagination_keeps_position_zero_as_boundary(monkeypatch):
    calls = []

    def _run_lark(arguments):
        calls.append(arguments)
        return {
            "ok": True,
            "data": {
                "messages": [{"message_id": "om_zero", "message_position": "0"}],
                "has_more": True,
                "page_token": "next-page",
            },
        }

    monkeypatch.setattr(WORKFLOW, "run_lark", _run_lark)

    result = WORKFLOW.inspect_chat_bot_messages(
        "oc_chat", "cli_bot", "ou_bot", after_position=0
    )

    assert result == []
    assert len(calls) == 1


def test_approval_is_reported_and_returned_immediately_by_default(monkeypatch):
    approval = {
        "message_id": "om_approval",
        "message_position": "75",
        "create_time": "100",
        "content": '{"status":"review_approved","summary":"ready"}',
    }
    events = []
    monkeypatch.setattr(
        WORKFLOW,
        "inspect_messages",
        lambda *_args: {
            "messages": [approval],
            "bot_messages": [approval],
            "total": 1,
        },
    )

    result = WORKFLOW.wait_for_feedback(
        ["om_trigger"],
        "cli_bot",
        "ou_bot",
        30,
        3,
        branch="fix/example",
        head="a" * 40,
        on_progress=events.append,
    )

    assert result["status"] == "review_approved"
    assert result["approval_settled"] is True
    assert len(events) == 1
    assert events[0]["event"] == "feedback_detected"
    assert events[0]["feedback"]["approval_settled"] is True
    assert events[0]["head"] == "a" * 40


def test_explicit_retraction_grace_emits_pending_then_settled(monkeypatch):
    approval = {
        "message_id": "om_approval",
        "message_position": "75",
        "create_time": "100",
        "content": "结论：建议合并",
    }
    inspections = iter(
        [
            {"messages": [approval], "bot_messages": [approval], "total": 1},
            {"messages": [approval], "bot_messages": [approval], "total": 1},
        ]
    )
    clock = iter([0, 0, 0, 0, 0, 181, 181])
    events = []
    monkeypatch.setattr(WORKFLOW, "inspect_messages", lambda *_args: next(inspections))
    monkeypatch.setattr(WORKFLOW.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(WORKFLOW.time, "sleep", lambda _seconds: None)

    result = WORKFLOW.wait_for_feedback(
        ["om_trigger"],
        "cli_bot",
        "ou_bot",
        300,
        3,
        approval_settle_seconds=180,
        on_progress=events.append,
    )

    assert [event["event"] for event in events] == [
        "feedback_detected",
        "feedback_settled",
    ]
    assert "approval_settled" not in events[0]["feedback"]
    assert result["approval_settled"] is True


def test_pending_approval_can_resume_remaining_grace(monkeypatch):
    pending = {
        "status": "waiting_confirmation",
        "message_id": "om_pending",
        "consumed_message_ids": ["om_pending"],
    }
    events = []
    clock = iter([0, 0, 0, 0])
    monkeypatch.setattr(
        WORKFLOW,
        "inspect_messages",
        lambda *_args: {"messages": [], "bot_messages": [], "total": 0},
    )
    monkeypatch.setattr(WORKFLOW.time, "monotonic", lambda: next(clock))

    result = WORKFLOW.wait_for_feedback(
        ["om_trigger"],
        "cli_bot",
        "ou_bot",
        30,
        3,
        approval_settle_seconds=10,
        initial_provisional=pending,
        initial_provisional_elapsed_seconds=15,
        on_progress=events.append,
    )

    assert result["approval_settled"] is True
    assert result["consumed_message_ids"] == ["om_pending"]
    assert events[0]["event"] == "feedback_settled"


def test_chat_scan_runs_less_often_than_thread_poll(monkeypatch):
    clock = iter([0, 0, 0, 1, 5])
    thread_calls = []
    chat_calls = []
    monkeypatch.setattr(WORKFLOW.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(WORKFLOW.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        WORKFLOW,
        "inspect_messages",
        lambda *_args: thread_calls.append(True)
        or {"messages": [], "bot_messages": [], "total": 0},
    )
    monkeypatch.setattr(
        WORKFLOW,
        "inspect_chat_bot_messages",
        lambda *_args: chat_calls.append(True) or [],
    )

    result = WORKFLOW.wait_for_feedback(
        ["om_trigger"],
        "cli_bot",
        "ou_bot",
        5,
        3,
        "oc_chat",
        74,
        chat_scan_interval=30,
    )

    assert result["status"] == "timeout"
    assert len(thread_calls) == 2
    assert len(chat_calls) == 1


def test_progress_state_persists_pending_feedback_and_clears_after_settlement(tmp_path):
    path = tmp_path / "state.json"
    state = {"seen_bot_message_ids": []}
    feedback = {
        "status": "waiting_confirmation",
        "message_id": "om_pending",
        "message_position": "75",
        "consumed_message_ids": ["om_pending"],
    }
    detected = WORKFLOW.progress_event(
        "feedback_detected", feedback, "fix/example", "a" * 40, 30
    )

    WORKFLOW.update_state_from_progress(path, state, detected)

    saved = WORKFLOW.load_state(path)
    assert saved["pending_feedback"]["message_id"] == "om_pending"
    assert saved["seen_bot_message_ids"] == ["om_pending"]
    assert saved["listener_after_position"] == 75

    settled_feedback = {**feedback, "approval_settled": True}
    settled = WORKFLOW.progress_event(
        "feedback_settled", settled_feedback, "fix/example", "a" * 40, 30
    )
    WORKFLOW.update_state_from_progress(path, state, settled)

    saved = WORKFLOW.load_state(path)
    assert "pending_feedback" not in saved
    assert "pending_feedback_observed_at_epoch" not in saved


def test_lark_cli_timeout_is_explicit(monkeypatch):
    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd="lark-cli", timeout=30)

    monkeypatch.setattr(WORKFLOW, "lark_command_prefix", lambda: ["lark-cli"])
    monkeypatch.setattr(WORKFLOW.subprocess, "run", timeout)

    with pytest.raises(WORKFLOW.WorkflowError, match="超过 30 秒"):
        WORKFLOW.run_lark(["im", "+messages-mget"])


def test_legacy_approval_settle_flag_maps_to_retraction_grace():
    parser = WORKFLOW.build_parser()

    legacy = parser.parse_args(["wait", "--approval-settle", "12"])
    current = parser.parse_args(["wait", "--retraction-grace", "7"])

    assert legacy.retraction_grace == 12
    assert current.retraction_grace == 7


def test_progress_event_uses_stderr_and_keeps_stdout_clean(capsys):
    WORKFLOW.emit_progress_event({"event": "feedback_detected", "status": "review_approved"})

    captured = capsys.readouterr()
    assert captured.out == ""
    assert '"event": "feedback_detected"' in captured.err
