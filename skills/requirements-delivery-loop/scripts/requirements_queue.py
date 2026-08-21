#!/usr/bin/env python3
"""Deterministic local state manager for an ordered requirement delivery loop."""

from __future__ import annotations

import argparse
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_QUEUE = Path(os.environ.get("AGENT_DELIVERY_QUEUE", "requirements-queue.md"))
DEFAULT_QUESTIONS = Path(
    os.environ.get("AGENT_DELIVERY_QUESTIONS", "requirements-to-confirm.md")
)
DEFAULT_STATE_DIR = Path(
    os.environ.get("AGENT_DELIVERY_STATE_DIR", ".agentic-delivery-state/queue")
)
TERMINAL = {"completed", "cancelled"}
ALLOWED_STATES = {
    "ready", "developing", "reviewing", "review_approved", "waiting_merge", "waiting_user",
    "paused", "failed", "completed", "cancelled",
}
QUEUE_STATUSES = {"ready", "paused", "cancelled"}


class QueueError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def print_json(payload: dict[str, Any], exit_code: int = 0) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    raise SystemExit(exit_code)


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


@dataclass(frozen=True)
class Requirement:
    requirement_id: str
    title: str
    status: str
    kind: str
    dependency: str
    requirement: str
    acceptance: str
    notes: str
    order: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.requirement_id, "title": self.title,
            "queue_status": self.status, "kind": self.kind,
            "dependency": self.dependency, "requirement": self.requirement,
            "acceptance": self.acceptance, "notes": self.notes, "order": self.order,
        }


HEADING_RE = re.compile(r"^##\s+(REQ-\d{3,})\s*[|｜]\s*(.+?)\s*$", re.MULTILINE)
META_RE = re.compile(r"^-\s*(状态|类型|依赖)\s*:\s*(.*?)\s*$", re.MULTILINE)
SECTION_RE = re.compile(r"^###\s+(需求|验收标准|补充说明)\s*$", re.MULTILINE)


def parse_requirements(path: Path) -> list[Requirement]:
    if not path.exists():
        raise QueueError(f"需求队列不存在: {path}")
    text = path.read_text(encoding="utf-8-sig")
    text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    matches = list(HEADING_RE.finditer(text))
    requirements: list[Requirement] = []
    seen: set[str] = set()
    for index, match in enumerate(matches):
        req_id, title = match.group(1), match.group(2).strip()
        if req_id in seen:
            raise QueueError(f"需求 ID 重复: {req_id}")
        seen.add(req_id)
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        block = text[match.end():end]
        metadata = {key: value.strip() for key, value in META_RE.findall(block)}
        status = metadata.get("状态", "").lower()
        kind = metadata.get("类型", "").lower()
        dependency = metadata.get("依赖", "none")
        if status not in QUEUE_STATUSES:
            raise QueueError(
                f"{req_id} 状态必须是 ready/paused/cancelled，当前为: {status or '空'}"
            )
        if kind not in {"fix", "feature"}:
            raise QueueError(f"{req_id} 类型必须是 fix/feature，当前为: {kind or '空'}")
        sections: dict[str, str] = {}
        section_matches = list(SECTION_RE.finditer(block))
        for section_index, section_match in enumerate(section_matches):
            section_end = (section_matches[section_index + 1].start()
                           if section_index + 1 < len(section_matches) else len(block))
            sections[section_match.group(1)] = block[section_match.end():section_end].strip()
        if not sections.get("需求"):
            raise QueueError(f"{req_id} 缺少需求正文")
        if not sections.get("验收标准"):
            raise QueueError(f"{req_id} 缺少验收标准")
        requirements.append(Requirement(
            requirement_id=req_id, title=title, status=status, kind=kind,
            dependency=dependency, requirement=sections["需求"],
            acceptance=sections["验收标准"], notes=sections.get("补充说明", ""),
            order=index + 1,
        ))
    return requirements


class StateStore:
    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self.state_path = state_dir / "state.json"
        self.lock_path = state_dir / "lock.json"

    def load(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {"version": 1, "active_requirement_id": None, "requirements": {}, "events": []}
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise QueueError(f"状态文件不可读: {exc}") from exc
        if state.get("version") != 1 or not isinstance(state.get("requirements"), dict):
            raise QueueError("状态文件结构不受支持")
        state.setdefault("events", [])
        state.setdefault("active_requirement_id", None)
        return state

    def save(self, state: dict[str, Any]) -> None:
        atomic_write(self.state_path, json.dumps(state, ensure_ascii=False, indent=2) + "\n")

    def event(
        self,
        state: dict[str, Any],
        event: str,
        requirement_id: str | None,
        **details: Any,
    ) -> None:
        state["events"].append({"at": now_iso(), "event": event,
                                "requirement_id": requirement_id, **details})
        state["events"] = state["events"][-500:]

    def acquire_lock(self, owner: str, ttl_seconds: int) -> dict[str, Any]:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if self.lock_path.exists():
            try:
                existing = json.loads(self.lock_path.read_text(encoding="utf-8"))
                age = time.time() - float(existing["created_epoch"])
            except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
                raise QueueError(f"锁文件损坏，需人工检查: {exc}") from exc
            if age <= ttl_seconds:
                return {"ok": False, "result": "locked", "lock": existing,
                        "age_seconds": round(age, 1)}
            stale_path = self.state_dir / f"lock.stale.{int(time.time())}.json"
            os.replace(self.lock_path, stale_path)
        token = uuid.uuid4().hex
        lock = {"owner": owner, "token": token, "created_at": now_iso(),
                "created_epoch": time.time()}
        try:
            with self.lock_path.open("x", encoding="utf-8") as handle:
                json.dump(lock, handle, ensure_ascii=False, indent=2)
        except FileExistsError:
            return {"ok": False, "result": "locked"}
        return {"ok": True, "result": "acquired", "lock": lock}

    def release_lock(self, token: str) -> dict[str, Any]:
        if not self.lock_path.exists():
            return {"ok": True, "result": "already_unlocked"}
        try:
            lock = json.loads(self.lock_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise QueueError(f"锁文件不可读: {exc}") from exc
        if lock.get("token") != token:
            raise QueueError("解锁 token 不匹配，拒绝删除其他运行实例的锁")
        self.lock_path.unlink()
        return {"ok": True, "result": "unlocked"}


def requirement_map(requirements: list[Requirement]) -> dict[str, Requirement]:
    return {item.requirement_id: item for item in requirements}


def get_entry(state: dict[str, Any], requirement_id: str) -> dict[str, Any]:
    return state["requirements"].setdefault(
        requirement_id,
        {"status": "ready", "created_at": now_iso(), "updated_at": now_iso(), "history": []},
    )


def update_entry(store: StateStore, state: dict[str, Any], requirement_id: str,
                 status: str, **fields: Any) -> None:
    if status not in ALLOWED_STATES:
        raise QueueError(f"不支持的状态: {status}")
    active = state.get("active_requirement_id")
    if status not in TERMINAL and active and active != requirement_id:
        raise QueueError(f"已有活动需求 {active}，不能激活 {requirement_id}")
    entry = get_entry(state, requirement_id)
    entry["status"] = status
    entry["updated_at"] = now_iso()
    for key, value in fields.items():
        if value is not None:
            entry[key] = value
    entry["history"].append({"at": now_iso(), "status": status, "note": fields.get("note")})
    if status not in TERMINAL:
        state["active_requirement_id"] = requirement_id
    elif state.get("active_requirement_id") == requirement_id:
        state["active_requirement_id"] = None
    store.event(state, "status_changed", requirement_id, status=status, note=fields.get("note"))


ANSWER_RE = re.compile(
    r"<!-- ANSWER:(REQ-\d{3,}):BEGIN -->\s*(.*?)\s*<!-- ANSWER:\1:END -->",
    re.DOTALL,
)


def read_answers(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8-sig")
    return {req_id: answer.strip() for req_id, answer in ANSWER_RE.findall(text) if answer.strip()}


def render_questions(path: Path, state: dict[str, Any]) -> None:
    existing_answers = read_answers(path)
    lines = ["# 需求待确认", "",
             "请在对应 ANSWER 标记之间填写答复；不要删除标记。下一次心跳会自动读取。", ""]
    waiting = [(req_id, entry) for req_id, entry in state["requirements"].items()
               if entry.get("status") == "waiting_user"]
    if not waiting:
        lines.append("当前没有待确认问题。")
    for req_id, entry in waiting:
        lines.extend([
            f"## {req_id} | {entry.get('title', '')}", "",
            f"- 提问时间: {entry.get('updated_at', '')}",
            f"- 当前分支: {entry.get('branch', '尚未创建')}", "",
            "### 具体疑问", "", entry.get("question", ""), "",
            "### 用户答复", "", f"<!-- ANSWER:{req_id}:BEGIN -->",
            existing_answers.get(req_id, ""), f"<!-- ANSWER:{req_id}:END -->", "",
        ])
    atomic_write(path, "\n".join(lines).rstrip() + "\n")


def cmd_validate(args: argparse.Namespace) -> None:
    requirements = parse_requirements(args.queue)
    print_json({"ok": True, "result": "valid", "count": len(requirements),
                "requirements": [r.as_dict() for r in requirements]})


def cmd_next(args: argparse.Namespace) -> None:
    requirements = parse_requirements(args.queue)
    by_id = requirement_map(requirements)
    store = StateStore(args.state_dir)
    state = store.load()
    active_id = state.get("active_requirement_id")
    if active_id:
        entry = state["requirements"].get(active_id, {})
        requirement = by_id.get(active_id)
        if not requirement:
            raise QueueError(f"活动需求 {active_id} 已从队列文档删除，需人工处理")
        if requirement.status == "cancelled":
            update_entry(store, state, active_id, "cancelled", note="用户在队列中取消")
            store.save(state)
            active_id = None
        elif requirement.status == "paused":
            if entry.get("status") != "paused":
                update_entry(store, state, active_id, "paused", note="用户在队列中暂停")
                store.save(state)
                entry = state["requirements"][active_id]
            print_json({"ok": True, "result": "paused",
                        "requirement": requirement.as_dict(), "state": entry})
        elif entry.get("status") == "paused":
            update_entry(store, state, active_id, "ready", note="用户在队列中恢复")
            store.save(state)
            entry = state["requirements"][active_id]
    if active_id:
        result = "waiting_user" if entry.get("status") == "waiting_user" else "resume"
        print_json({"ok": True, "result": result,
                    "requirement": requirement.as_dict(), "state": entry})
    for requirement in requirements:
        entry = state["requirements"].get(requirement.requirement_id)
        if requirement.status != "ready" or (entry and entry.get("status") in TERMINAL):
            continue
        if args.claim:
            update_entry(store, state, requirement.requirement_id, "developing",
                         title=requirement.title)
            store.save(state)
        print_json({"ok": True, "result": "claimed" if args.claim else "next",
                    "requirement": requirement.as_dict(),
                    "state": state["requirements"].get(requirement.requirement_id)})
    print_json({"ok": True, "result": "empty", "requirement": None})


def cmd_status(args: argparse.Namespace) -> None:
    requirements = parse_requirements(args.queue)
    by_id = requirement_map(requirements)
    if args.requirement_id not in by_id:
        raise QueueError(f"队列中不存在 {args.requirement_id}")
    store = StateStore(args.state_dir)
    state = store.load()
    update_entry(store, state, args.requirement_id, args.set,
                 title=by_id[args.requirement_id].title, branch=args.branch,
                 mr_iid=args.mr, head_sha=args.head, note=args.note)
    store.save(state)
    render_questions(args.questions, state)
    print_json({"ok": True, "result": "updated", "requirement_id": args.requirement_id,
                "state": state["requirements"][args.requirement_id]})


def cmd_question(args: argparse.Namespace) -> None:
    requirements = parse_requirements(args.queue)
    requirement = requirement_map(requirements).get(args.requirement_id)
    if not requirement:
        raise QueueError(f"队列中不存在 {args.requirement_id}")
    store = StateStore(args.state_dir)
    state = store.load()
    update_entry(store, state, args.requirement_id, "waiting_user",
                 title=requirement.title, question=args.text.strip(), note="等待用户澄清")
    store.save(state)
    render_questions(args.questions, state)
    print_json({"ok": True, "result": "waiting_user", "requirement_id": args.requirement_id,
                "questions_file": str(args.questions)})


def cmd_sync_answers(args: argparse.Namespace) -> None:
    store = StateStore(args.state_dir)
    state = store.load()
    answers = read_answers(args.questions)
    resumed: list[str] = []
    for req_id, answer in answers.items():
        entry = state["requirements"].get(req_id)
        if not entry or entry.get("status") != "waiting_user":
            continue
        update_entry(store, state, req_id, "ready", answer=answer, note="读取到用户答复")
        resumed.append(req_id)
    if resumed:
        store.save(state)
        render_questions(args.questions, state)
    print_json({"ok": True, "result": "synced", "resumed": resumed})


def cmd_done(args: argparse.Namespace) -> None:
    requirements = parse_requirements(args.queue)
    if args.requirement_id not in requirement_map(requirements):
        raise QueueError(f"队列中不存在 {args.requirement_id}")
    store = StateStore(args.state_dir)
    state = store.load()
    entry = state["requirements"].get(args.requirement_id, {})
    if entry.get("status") != "review_approved":
        raise QueueError("只有 review_approved 状态才能完成需求")
    if not re.fullmatch(r"[0-9a-fA-F]{40}", args.review_head):
        raise QueueError("--review-head 必须是完整 40 位 commit SHA")
    if entry.get("head_sha") != args.review_head:
        raise QueueError(
            f"评审 head {args.review_head} 与当前记录 head {entry.get('head_sha')} 不一致"
        )
    update_entry(
        store,
        state,
        args.requirement_id,
        "completed",
        note=args.note,
        review_status=args.review_status,
        review_head_sha=args.review_head,
        review_message_id=args.review_message_id,
    )
    store.save(state)
    render_questions(args.questions, state)
    print_json({"ok": True, "result": "completed", "requirement_id": args.requirement_id})


def cmd_summary(args: argparse.Namespace) -> None:
    requirements = parse_requirements(args.queue)
    state = StateStore(args.state_dir).load()
    rows = []
    for requirement in requirements:
        entry = state["requirements"].get(requirement.requirement_id, {})
        rows.append({"id": requirement.requirement_id, "title": requirement.title,
                     "queue_status": requirement.status,
                     "run_status": entry.get("status", "not_started"),
                     "branch": entry.get("branch"), "mr_iid": entry.get("mr_iid"),
                     "head_sha": entry.get("head_sha")})
    print_json({"ok": True, "active_requirement_id": state.get("active_requirement_id"),
                "requirements": rows})


def cmd_lock(args: argparse.Namespace) -> None:
    print_json(StateStore(args.state_dir).acquire_lock(args.owner, args.ttl_seconds))


def cmd_unlock(args: argparse.Namespace) -> None:
    print_json(StateStore(args.state_dir).release_lock(args.token))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, default=DEFAULT_QUEUE)
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate").set_defaults(func=cmd_validate)
    next_parser = sub.add_parser("next")
    next_parser.add_argument("--claim", action="store_true")
    next_parser.set_defaults(func=cmd_next)
    status = sub.add_parser("status")
    status.add_argument("requirement_id")
    status.add_argument("--set", required=True, choices=sorted(ALLOWED_STATES))
    status.add_argument("--branch")
    status.add_argument("--mr", type=int)
    status.add_argument("--head")
    status.add_argument("--note")
    status.set_defaults(func=cmd_status)
    question = sub.add_parser("question")
    question.add_argument("requirement_id")
    question.add_argument("--text", required=True)
    question.set_defaults(func=cmd_question)
    sub.add_parser("sync-answers").set_defaults(func=cmd_sync_answers)
    done = sub.add_parser("done")
    done.add_argument("requirement_id")
    done.add_argument("--note", required=True)
    done.add_argument(
        "--review-status",
        required=True,
        choices=("review_approved", "waiting_confirmation"),
    )
    done.add_argument("--review-head", required=True)
    done.add_argument("--review-message-id", required=True)
    done.set_defaults(func=cmd_done)
    sub.add_parser("summary").set_defaults(func=cmd_summary)
    lock = sub.add_parser("lock")
    lock.add_argument("--owner", required=True)
    lock.add_argument("--ttl-seconds", type=int, default=8 * 60 * 60)
    lock.set_defaults(func=cmd_lock)
    unlock = sub.add_parser("unlock")
    unlock.add_argument("--token", required=True)
    unlock.set_defaults(func=cmd_unlock)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    try:
        args.func(args)
    except QueueError as exc:
        print_json({"ok": False, "error": str(exc)}, exit_code=2)


if __name__ == "__main__":
    main()
