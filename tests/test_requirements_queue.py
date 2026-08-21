import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = (
    Path(__file__).parents[1]
    / "skills"
    / "requirements-delivery-loop"
    / "scripts"
    / "requirements_queue.py"
)
SPEC = importlib.util.spec_from_file_location("requirements_queue", MODULE_PATH)
queue = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
sys.modules[SPEC.name] = queue
SPEC.loader.exec_module(queue)


QUEUE_TEXT = """# Queue

## REQ-001 | 第一个需求
- 状态: ready
- 类型: fix
- 依赖: none

### 需求
修复第一个问题。

### 验收标准
- 测试通过

### 补充说明
无

## REQ-002 | 第二个需求
- 状态: ready
- 类型: feature
- 依赖: none

### 需求
增加第二个功能。

### 验收标准
- 页面可见
"""


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.queue_path = self.root / "queue.md"
        self.questions = self.root / "questions.md"
        self.state_dir = self.root / "state"
        self.queue_path.write_text(QUEUE_TEXT, encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_parse_and_order(self):
        items = queue.parse_requirements(self.queue_path)
        self.assertEqual([item.requirement_id for item in items], ["REQ-001", "REQ-002"])
        self.assertEqual(items[0].kind, "fix")

    def test_duplicate_id_is_rejected(self):
        duplicate = QUEUE_TEXT.replace("## REQ-002 |", "## REQ-001 |")
        self.queue_path.write_text(duplicate, encoding="utf-8")
        with self.assertRaises(queue.QueueError):
            queue.parse_requirements(self.queue_path)

    def test_example_inside_code_fence_is_ignored(self):
        self.queue_path.write_text(f"```markdown\n{QUEUE_TEXT}\n```\n", encoding="utf-8")
        self.assertEqual(queue.parse_requirements(self.queue_path), [])

    def test_claim_is_resumed_not_duplicated(self):
        store = queue.StateStore(self.state_dir)
        state = store.load()
        queue.update_entry(store, state, "REQ-001", "developing", title="第一个需求")
        store.save(state)
        loaded = store.load()
        self.assertEqual(loaded["active_requirement_id"], "REQ-001")
        self.assertEqual(loaded["requirements"]["REQ-001"]["status"], "developing")

    def test_second_active_requirement_is_rejected(self):
        store = queue.StateStore(self.state_dir)
        state = store.load()
        queue.update_entry(store, state, "REQ-001", "developing")
        with self.assertRaises(queue.QueueError):
            queue.update_entry(store, state, "REQ-002", "developing")

    def test_question_answer_resume(self):
        store = queue.StateStore(self.state_dir)
        state = store.load()
        queue.update_entry(store, state, "REQ-001", "waiting_user",
                           title="第一个需求", question="哪个口径？")
        store.save(state)
        queue.render_questions(self.questions, state)
        text = self.questions.read_text(encoding="utf-8")
        text = text.replace("<!-- ANSWER:REQ-001:BEGIN -->\n",
                            "<!-- ANSWER:REQ-001:BEGIN -->\n采用年度口径\n")
        self.questions.write_text(text, encoding="utf-8")
        answers = queue.read_answers(self.questions)
        self.assertEqual(answers["REQ-001"], "采用年度口径")

    def test_lock_token_prevents_foreign_unlock(self):
        store = queue.StateStore(self.state_dir)
        acquired = store.acquire_lock("test", 3600)
        self.assertTrue(acquired["ok"])
        blocked = store.acquire_lock("other", 3600)
        self.assertEqual(blocked["result"], "locked")
        with self.assertRaises(queue.QueueError):
            store.release_lock("wrong")
        self.assertEqual(store.release_lock(acquired["lock"]["token"])["result"], "unlocked")

    def test_completed_releases_active_slot(self):
        store = queue.StateStore(self.state_dir)
        state = store.load()
        queue.update_entry(store, state, "REQ-001", "review_approved")
        queue.update_entry(store, state, "REQ-001", "completed", note="review approved")
        self.assertIsNone(state["active_requirement_id"])

    def test_done_requires_approved_current_head_evidence(self):
        store = queue.StateStore(self.state_dir)
        state = store.load()
        head = "a" * 40
        queue.update_entry(
            store,
            state,
            "REQ-001",
            "review_approved",
            title="第一个需求",
            head_sha=head,
        )
        store.save(state)
        args = type(
            "Args",
            (),
            {
                "queue": self.queue_path,
                "questions": self.questions,
                "state_dir": self.state_dir,
                "requirement_id": "REQ-001",
                "note": "Review Agent 建议合并",
                "review_status": "review_approved",
                "review_head": head,
                "review_message_id": "om_review",
            },
        )()

        with self.assertRaises(SystemExit) as completed:
            queue.cmd_done(args)

        self.assertEqual(completed.exception.code, 0)
        saved = store.load()
        self.assertEqual(saved["requirements"]["REQ-001"]["status"], "completed")
        self.assertEqual(saved["requirements"]["REQ-001"]["review_head_sha"], head)

    def test_done_rejects_stale_review_head(self):
        store = queue.StateStore(self.state_dir)
        state = store.load()
        queue.update_entry(
            store,
            state,
            "REQ-001",
            "review_approved",
            head_sha="b" * 40,
        )
        store.save(state)
        args = type(
            "Args",
            (),
            {
                "queue": self.queue_path,
                "questions": self.questions,
                "state_dir": self.state_dir,
                "requirement_id": "REQ-001",
                "note": "旧卡",
                "review_status": "waiting_confirmation",
                "review_head": "a" * 40,
                "review_message_id": "om_stale",
            },
        )()

        with self.assertRaises(queue.QueueError):
            queue.cmd_done(args)

    def test_paused_state_keeps_active_slot(self):
        store = queue.StateStore(self.state_dir)
        state = store.load()
        queue.update_entry(store, state, "REQ-001", "developing")
        queue.update_entry(store, state, "REQ-001", "paused", note="user paused")
        self.assertEqual(state["active_requirement_id"], "REQ-001")
        self.assertEqual(state["requirements"]["REQ-001"]["status"], "paused")


if __name__ == "__main__":
    unittest.main()
