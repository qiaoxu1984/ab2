"""正式包口令与打包用户名绑定的单元测试（标准库 unittest）。"""

import os
import tempfile
import unittest
import uuid
from unittest.mock import patch

# manager.main creates its SQLite database at import time; keep tests out of the runtime data dir.
if not os.environ.get("AB2_DATA_DIR"):
    os.environ["AB2_DATA_DIR"] = tempfile.mkdtemp(prefix="ab2-release-test-")

from fastapi import HTTPException

import manager.main as manager_main
from manager.main import ManagerState, ReleaseUnlock, create_task, unlock_release
from shared.models import RELEASE_SUBMITTERS, BuildRequest


class FakeSocket:
    """Capture the commands the Manager sends to one Agent socket."""

    def __init__(self) -> None:
        """Start with no recorded commands."""
        self.sent: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        """Record one outgoing Manager command."""
        self.sent.append(payload)


class FakeConnection:
    """Stand in for AgentConnection with an in-memory pending request map."""

    def __init__(self, info: dict) -> None:
        """Create the socket and the Agent registration snapshot."""
        self.socket = FakeSocket()
        self.pending: dict = {}
        self.info = info


class ReleaseUnlockTests(unittest.IsolatedAsyncioTestCase):
    """覆盖口令校验、用户名绑定以及任务下发时的提单人字段。"""

    def setUp(self) -> None:
        """为每个用例准备独立的数据目录、令牌表和在线 Agent。"""
        suffix = uuid.uuid4().hex[:8]
        self.agent_id = f"agent-{suffix}"
        self.project_id = f"project-{suffix}"
        self.second_project_id = f"project-second-{suffix}"
        env = patch.dict(os.environ, {"AB2_DATA_DIR": tempfile.mkdtemp(prefix=f"ab2-release-{suffix}-"), "AB2_RELEASE_PASSWORD": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.state = ManagerState()
        patcher = patch.object(manager_main, "state", self.state)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.connection = FakeConnection({
            "id": self.agent_id,
            "name": self.agent_id,
            "projects": [
                {"id": self.project_id, "channels": [{"name": "android_release", "switch_to": "android_release"}, {"name": "android_dev", "switch_to": "android_dev"}]},
                {"id": self.second_project_id, "channels": [{"name": "android_release", "switch_to": "android_release"}]},
            ],
        })
        self.state.connections[self.agent_id] = self.connection

    async def _unlock(self, submitter: str) -> str:
        """Unlock with one packaging user and return the issued token."""
        result = await unlock_release(ReleaseUnlock(password="secret", submitter=submitter))
        return result["token"]

    async def _create(self, project_id: str, channel: str, token: str = "") -> dict:
        """Create one task and return the last command sent to the Agent."""
        await create_task(BuildRequest(agent_id=self.agent_id, project_id=project_id, channel=channel, branch="dev/9-2-26", release_token=token))
        return self.connection.socket.sent[-1]

    def test_submitter_list_is_fixed(self) -> None:
        """允许的打包用户名必须是约定的五个人。"""
        self.assertEqual(("qiaoxu", "xueyoupeng", "dengyapeng", "chenjiaoling", "chenlei"), RELEASE_SUBMITTERS)

    async def test_unknown_submitter_is_rejected(self) -> None:
        """名单之外的用户名不能换取正式包 token。"""
        with self.assertRaises(HTTPException) as caught:
            await unlock_release(ReleaseUnlock(password="secret", submitter="nobody"))
        self.assertEqual(400, caught.exception.status_code)

    async def test_empty_submitter_is_rejected(self) -> None:
        """未选择打包用户名时不能进入 Release，避免工单缺少提单人。"""
        with self.assertRaises(HTTPException) as caught:
            await unlock_release(ReleaseUnlock(password="secret", submitter=""))
        self.assertEqual(400, caught.exception.status_code)

    async def test_wrong_password_is_rejected(self) -> None:
        """口令错误仍然按原行为拒绝。"""
        with self.assertRaises(HTTPException) as caught:
            await unlock_release(ReleaseUnlock(password="wrong", submitter="qiaoxu"))
        self.assertEqual(403, caught.exception.status_code)

    async def test_unlock_binds_submitter_to_token(self) -> None:
        """token 必须记住本次选择的打包用户名。"""
        token = await self._unlock("dengyapeng")
        self.assertTrue(self.state.valid_release_token(token))
        self.assertEqual("dengyapeng", self.state.release_submitter(token))

    async def test_release_task_carries_chosen_submitter(self) -> None:
        """正式任务下发时必须带上所选用户名，且不能带 token 本身。"""
        command = await self._create(self.project_id, "android_release", await self._unlock("chenlei"))
        self.assertEqual("build_task", command["type"])
        self.assertEqual("chenlei", command["ticket_submitter"])
        self.assertNotIn("release_token", command)

    async def test_two_users_keep_their_own_submitter(self) -> None:
        """多人同时操作正式打包时，各自的任务使用各自选择的用户名。"""
        first = await self._unlock("qiaoxu")
        second = await self._unlock("dengyapeng")
        await self._create(self.project_id, "android_release", first)
        await self._create(self.second_project_id, "android_release", second)
        self.assertEqual(["qiaoxu", "dengyapeng"], [command["ticket_submitter"] for command in self.connection.socket.sent])

    async def test_release_task_requires_token(self) -> None:
        """没有有效 token 的正式任务继续被拒绝。"""
        with self.assertRaises(HTTPException) as caught:
            await self._create(self.project_id, "android_release")
        self.assertEqual(403, caught.exception.status_code)

    async def test_dev_task_has_no_submitter(self) -> None:
        """开发渠道不建单，任务里也不应该出现提单人字段。"""
        command = await self._create(self.project_id, "android_dev")
        self.assertNotIn("ticket_submitter", command)


if __name__ == "__main__":
    unittest.main()
