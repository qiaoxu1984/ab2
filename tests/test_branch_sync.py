"""远端分支同步的单元测试（标准库 unittest）。

覆盖后台配置的默认分支只存在于远端、本地 git 还没有该分支名时必须先 fetch 的场景：
Agent 应自动同步远端引用并上报该分支，打包同步也应能直接检出远端新建的分支。
"""

import json
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

from agent.config import AgentConfig
from agent.git import current_revision, list_branches, sync_branch
from agent.service import AgentService
from agent.web import AgentWebHandler, start_config_server

# 只在远端创建、本地从未 fetch 过的分支名。
REMOTE_ONLY_BRANCH = "dev/12-31-26"


def run(command: list[str], cwd: str) -> str:
    """在临时仓库里执行一条 Git 命令并返回标准输出。"""
    result = subprocess.run(["git", *command], cwd=cwd, text=True, capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError(result.stdout + result.stderr)
    return result.stdout.strip()


def commit(cwd: str, message: str) -> str:
    """用唯一命名的文件提交一次，避免不同分支合并时产生冲突。"""
    (Path(cwd) / f"{message.replace(' ', '_')}.txt").write_text(message, encoding="utf-8")
    run(["add", "-A"], cwd)
    run(["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", message], cwd)
    return run(["rev-parse", "HEAD"], cwd)


class RemoteOnlyBranchTests(unittest.TestCase):
    """覆盖"远端已有、本地没有"的分支在列表和检出两处的表现。"""

    def setUp(self) -> None:
        """构造一个带裸仓库远端的工程，并在远端单独新建一个分支。"""
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.origin = root / "origin.git"
        self.work = root / "work"
        run(["init", "--bare", "-b", "main", str(self.origin)], str(root))
        run(["clone", str(self.origin), str(self.work)], str(root))
        commit(str(self.work), "first")
        run(["push", "-u", "origin", "main"], str(self.work))
        other = root / "other"
        run(["clone", str(self.origin), str(other)], str(root))
        run(["checkout", "-b", REMOTE_ONLY_BRANCH], str(other))
        self.remote_sha = commit(str(other), "remote only")
        run(["push", "origin", REMOTE_ONLY_BRANCH], str(other))

    def tearDown(self) -> None:
        """删除临时仓库。"""
        self.temp.cleanup()

    def make_service(self) -> AgentService:
        """Create an Agent service without starting its WebSocket or config server."""
        service = AgentService.__new__(AgentService)
        service.branch_cache = {}
        service.branch_cache_lock = threading.Lock()
        service.remote_sync_times = {}
        service.remote_sync_pending = set()
        return service

    def test_local_list_ignores_unfetched_remote_branch(self) -> None:
        """没有 fetch 过时，本地引用里看不到远端新建的分支，也不应把 origin/HEAD 当成分支。"""
        branches = list_branches(str(self.work))
        self.assertNotIn(REMOTE_ONLY_BRANCH, branches)
        self.assertNotIn("HEAD", branches)
        self.assertNotIn("origin", branches)
        self.assertIn("main", branches)

    def test_default_branch_triggers_remote_sync(self) -> None:
        """配置的默认分支本地没有时，_branches 必须自动同步远端后再上报。"""
        service = self.make_service()
        project = {"id": "p1", "path": str(self.work), "default_branch": REMOTE_ONLY_BRANCH, "channels": []}
        branches = service._branches(project, wait=True)
        self.assertIn(REMOTE_ONLY_BRANCH, branches)
        self.assertEqual([REMOTE_ONLY_BRANCH], service._filter_branches(branches, "default", REMOTE_ONLY_BRANCH))

    def test_heartbeat_path_syncs_in_background(self) -> None:
        """心跳路径不能阻塞在 fetch 上：先返回旧列表，后台同步完成后缓存里就有新分支。"""
        service = self.make_service()
        project = {"id": "p1", "path": str(self.work), "default_branch": REMOTE_ONLY_BRANCH, "channels": []}
        self.assertNotIn(REMOTE_ONLY_BRANCH, service._branches(project))
        deadline = time.time() + 30
        while time.time() < deadline and REMOTE_ONLY_BRANCH not in service._branches(project, wait=True):
            time.sleep(0.2)
        self.assertIn(REMOTE_ONLY_BRANCH, service._branches(project, wait=True))

    def test_remote_sync_is_throttled_until_forced(self) -> None:
        """远端同步受间隔限制，只有强制刷新才会连续访问远端。"""
        service = self.make_service()
        project = {"id": "p1", "path": str(self.work), "default_branch": REMOTE_ONLY_BRANCH, "channels": []}
        with mock.patch("agent.service.fetch_remotes", return_value=(0, "")) as fetch:
            service.sync_remote_branches(project)
            service.sync_remote_branches(project)
            self.assertEqual(1, fetch.call_count)
            service.sync_remote_branches(project, force=True)
            self.assertEqual(2, fetch.call_count)

    def test_sync_branch_checks_out_remote_only_branch(self) -> None:
        """打包前的同步要能创建本地还不存在的分支并落到远端最新提交。"""
        sha = sync_branch(str(self.work), REMOTE_ONLY_BRANCH)
        branch, head = current_revision(str(self.work))
        self.assertEqual(REMOTE_ONLY_BRANCH, branch)
        self.assertEqual(self.remote_sha, sha)
        self.assertEqual(self.remote_sha, head)

    def test_refresh_project_branches_ignores_unknown_path(self) -> None:
        """配置页传入未配置的路径时返回空列表，不执行 git 命令。"""
        service = self.make_service()
        service.config = type("Config", (), {"data": {"projects": []}})()
        self.assertEqual([], service.refresh_project_branches("D:/not-configured", True))

    def test_single_branch_clone_fetches_requested_branch(self) -> None:
        """单分支克隆只跟踪一个分支，fetch --all 不会带回其它分支，定向 fetch 必须补上。"""
        narrow = Path(self.temp.name) / "narrow"
        run(["clone", "--single-branch", "--branch", "main", str(self.origin), str(narrow)], self.temp.name)
        self.assertNotIn(REMOTE_ONLY_BRANCH, list_branches(str(narrow)))
        service = self.make_service()
        project = {"id": "p2", "path": str(narrow), "default_branch": REMOTE_ONLY_BRANCH, "channels": []}
        self.assertIn(REMOTE_ONLY_BRANCH, service._branches(project, wait=True))
        sha = sync_branch(str(narrow), REMOTE_ONLY_BRANCH)
        self.assertEqual(self.remote_sha, sha)


class StubBranchSource:
    """记录配置页调用的分支来源，替代真实 Agent 服务。"""

    def __init__(self) -> None:
        """Start with empty call records."""
        self.refreshed: list[tuple[str, bool]] = []
        self.invalidated: list[str] = []

    def refresh_project_branches(self, project_path: str, force: bool = False) -> list[str]:
        """Report the branches the page should render."""
        self.refreshed.append((project_path, force))
        return ["main", REMOTE_ONLY_BRANCH]

    def invalidate_branch_cache(self, project_paths: list[str]) -> None:
        """Record which projects were invalidated by a configuration save."""
        self.invalidated.extend(project_paths)


class ConfigBranchApiTests(unittest.TestCase):
    """覆盖 Agent 配置页读取与同步分支列表的两个接口。"""

    def setUp(self) -> None:
        """Start the real config server with a stub branch source."""
        self.temp = tempfile.TemporaryDirectory()
        self.source = StubBranchSource()
        self.page = Path(__file__).resolve().parent.parent / "agent" / "config.html"
        config = AgentConfig(str(Path(self.temp.name) / "agent.json"))
        # 关闭默认的逐请求日志，测试输出只保留断言结果。
        original_log_message = AgentWebHandler.log_message
        AgentWebHandler.log_message = lambda *args, **kwargs: None
        self.addCleanup(setattr, AgentWebHandler, "log_message", original_log_message)
        self.server = start_config_server(config, "127.0.0.1", 0, self.page, branch_source=self.source)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        """Stop the server and delete its temporary files."""
        self.server.shutdown()
        self.server.server_close()
        self.temp.cleanup()

    def get_json(self, path: str) -> dict:
        """Call the config server and decode its JSON response."""
        with urllib.request.urlopen(self.base + path, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))

    def post_json(self, path: str, payload: dict) -> dict:
        """POST JSON to the config server and decode its JSON response."""
        request = urllib.request.Request(self.base + path, data=json.dumps(payload).encode("utf-8"), method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))

    def test_get_branches_returns_synced_list(self) -> None:
        """页面读取分支列表时按需同步远端，但不需要强制刷新。"""
        result = self.get_json("/api/branches?path=" + urllib.parse.quote("D:/client"))
        self.assertEqual(["main", REMOTE_ONLY_BRANCH], result["branches"])
        self.assertEqual([("D:/client", False)], self.source.refreshed)

    def test_sync_endpoint_forces_remote_fetch(self) -> None:
        """"同步远端分支"按钮必须强制 fetch，不受同步间隔限制。"""
        result = self.post_json("/api/sync-branches", {"path": "D:/client"})
        self.assertEqual(["main", REMOTE_ONLY_BRANCH], result["branches"])
        self.assertEqual([("D:/client", True)], self.source.refreshed)

    def test_config_save_invalidates_branch_cache(self) -> None:
        """保存配置后清掉分支缓存，下一次心跳才能同步并上报新的默认分支。"""
        project = {"id": "d:/client", "name": "client", "path": "D:/client", "unity_path": "C:/Unity.exe", "default_branch": REMOTE_ONLY_BRANCH,
                   "channels": [{"name": "android_dev", "platform": "Android", "switch_to": "android_dev", "branch_filter": "default", "build_method": "HLS_Editor.ExportEditor.BuildFromAB2"}]}
        result = self.post_json("/api/config", {"id": "agent", "name": "agent", "projects": [project]})
        self.assertTrue(result["ok"])
        self.assertEqual(["D:/client"], self.source.invalidated)


    def test_config_page_wires_branch_helpers(self) -> None:
        """配置页必须提供默认分支候选和"同步远端分支"入口。"""
        page = self.page.read_text(encoding="utf-8")
        self.assertIn("/api/branches?path=", page)
        self.assertIn("/api/sync-branches", page)
        self.assertIn("同步远端分支", page)


if __name__ == "__main__":
    unittest.main()
