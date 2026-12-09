"""打包前多级分支同步的集成测试（标准库 unittest）。

覆盖 `dev/11-4-26_4200_鸿蒙` 这类多级后缀分支：打包前既要同步父分支
`dev/11-4-26_4200`，也要同步日期主线 `dev/11-4-26`，先主线后父分支。
"""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent.executor import BuildExecutor
from agent.git import mainline_branch, mainline_chain, merge_mainline, sync_branch

# 被测的三级分支名：主线、父分支、鸿蒙分支。
MAINLINE = "dev/11-4-26"
PARENT = "dev/11-4-26_4200"
TARGET = "dev/11-4-26_4200_鸿蒙"


def run(command: list[str], cwd: str) -> str:
    """在临时仓库里执行一条 Git 命令并返回标准输出。"""
    result = subprocess.run(["git", *command], cwd=cwd, text=True, capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError(result.stdout + result.stderr)
    return result.stdout.strip()


def commit(cwd: str, message: str) -> str:
    """按提交说明命名一个新文件并提交，避免分支合并时互相冲突。"""
    return commit_file(cwd, f"{message.replace(' ', '_')}.txt", message)


def commit_file(cwd: str, name: str, message: str) -> str:
    """写入指定文件并提交，返回新的提交 SHA。"""
    (Path(cwd) / name).write_text(message, encoding="utf-8")
    run(["add", "-A"], cwd)
    run(["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", message], cwd)
    return run(["rev-parse", "HEAD"], cwd)


class MainlineChainTests(unittest.TestCase):
    """覆盖同步链的推导顺序。"""

    def test_chain_lists_mainline_before_parent(self) -> None:
        """三级后缀展开为完整链条，日期主线排在最前、父分支排在最后。"""
        self.assertEqual([MAINLINE, PARENT], mainline_chain(TARGET))

    def test_chain_keeps_dotted_day_and_slash_suffix(self) -> None:
        """带点日期的分支和斜杠后缀分支同样逐级展开。"""
        self.assertEqual(["dev/11-1.5-26", "dev/11-1.5-26_4200"], mainline_chain("dev/11-1.5-26_4200_鸿蒙"))
        self.assertEqual(["feature/7-1-26", "feature/7-1-26/S35"], mainline_chain("feature/7-1-26/S35/S36"))

    def test_single_level_chain_matches_parent(self) -> None:
        """只有一级后缀时链条仅含主线，与父分支推导一致。"""
        self.assertEqual([mainline_branch("dev/9-2-26_鸿蒙")], mainline_chain("dev/9-2-26_鸿蒙"))

    def test_plain_branch_has_empty_chain(self) -> None:
        """纯主线分支没有可同步的上级。"""
        self.assertEqual([], mainline_chain(MAINLINE))
        self.assertEqual([], mainline_chain("main"))


class MainlineChainSyncTests(unittest.TestCase):
    """在真实临时仓库里验证打包前的逐级合并行为。"""

    def setUp(self) -> None:
        """构造远端仓库：主线、父分支、鸿蒙分支，且主线与父分支之后各前进一步。"""
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.origin = root / "origin.git"
        self.work = root / "work"
        self.other = root / "other"
        run(["init", "--bare", "-b", "main", str(self.origin)], str(root))
        run(["clone", str(self.origin), str(self.work)], str(root))
        commit(str(self.work), "base")
        run(["push", "-u", "origin", "main"], str(self.work))
        run(["checkout", "-b", MAINLINE], str(self.work))
        commit(str(self.work), "mainline base")
        run(["checkout", "-b", PARENT], str(self.work))
        commit(str(self.work), "parent base")
        run(["checkout", "-b", TARGET], str(self.work))
        commit(str(self.work), "harmony base")
        run(["push", "origin", MAINLINE, PARENT, TARGET], str(self.work))
        # 另一个克隆让主线与父分支各自前进一次，打包前必须把这两处更新都合进来。
        run(["clone", str(self.origin), str(self.other)], str(root))
        run(["checkout", MAINLINE], str(self.other))
        commit(str(self.other), "mainline new")
        run(["push", "origin", MAINLINE], str(self.other))
        run(["checkout", PARENT], str(self.other))
        commit(str(self.other), "parent new")
        run(["push", "origin", PARENT], str(self.other))

    def tearDown(self) -> None:
        """删除临时仓库。"""
        self.temp.cleanup()

    def executor(self, events: list[dict]) -> BuildExecutor:
        """构造一个把事件写进列表的构建执行器。"""
        return BuildExecutor(events.append)

    def test_pack_merges_both_parent_and_mainline(self) -> None:
        """打包前同步必须同时合入父分支和主线，并以最后一次合并提交作为打包版本。"""
        events: list[dict] = []
        executor = self.executor(events)
        project = {"id": "p1", "name": "client", "path": str(self.work)}
        task = {"branch": TARGET}
        sha = sync_branch(str(self.work), TARGET)
        merged = executor._merge_mainline("t1", project, task, [0], sha)
        self.assertNotEqual(sha, merged)
        self.assertEqual(merged, run(["rev-parse", "HEAD"], str(self.work)))
        # 父分支与主线的新提交都进入了工作区。
        self.assertTrue((self.work / "parent_new.txt").is_file())
        self.assertTrue((self.work / "mainline_new.txt").is_file())
        # 两级各产生一个合并提交，最后一次合并的是父分支。
        self.assertEqual(2, len(run(["rev-list", "--merges", "HEAD"], str(self.work)).splitlines()))
        self.assertIn(PARENT, run(["log", "-1", "--merges", "--pretty=%s"], str(self.work)))
        merged_events = [event["message"] for event in events if event.get("message", "").startswith("mainline merged")]
        self.assertEqual(2, len(merged_events))
        self.assertIn(f"origin/{MAINLINE}", merged_events[0])
        self.assertIn(f"origin/{PARENT}", merged_events[1])
        self.assertEqual(merged, [event for event in events if event.get("commit_sha")][-1]["commit_sha"])

    def test_single_branch_clone_fetches_every_ancestor(self) -> None:
        """单分支克隆里上级分支没有本地引用，定向 fetch 必须把它们带回来再合并。"""
        narrow = Path(self.temp.name) / "narrow"
        run(["clone", "--single-branch", "--branch", TARGET, str(self.origin), str(narrow)], self.temp.name)
        executor = self.executor([])
        sha = sync_branch(str(narrow), TARGET)
        merged = executor._merge_mainline("t1", {"id": "p2", "path": str(narrow)}, {"branch": TARGET}, [0], sha)
        self.assertNotEqual(sha, merged)
        self.assertTrue((narrow / "mainline_new.txt").is_file())
        self.assertTrue((narrow / "parent_new.txt").is_file())

    def test_missing_parent_is_skipped_but_mainline_still_merges(self) -> None:
        """父分支在远端不存在时只跳过这一级，主线仍要合并且构建不失败。"""
        root = Path(self.temp.name) / "partial"
        root.mkdir()
        origin = root / "origin.git"
        work = root / "work"
        run(["init", "--bare", "-b", "main", str(origin)], str(root))
        run(["clone", str(origin), str(work)], str(root))
        commit(str(work), "base")
        run(["push", "-u", "origin", "main"], str(work))
        run(["checkout", "-b", MAINLINE], str(work))
        commit(str(work), "mainline base")
        # 直接从主线拉出鸿蒙分支，父分支 dev/11-4-26_4200 从未建立。
        run(["checkout", "-b", TARGET], str(work))
        commit(str(work), "harmony base")
        run(["push", "origin", MAINLINE, TARGET], str(work))
        run(["checkout", MAINLINE], str(work))
        commit(str(work), "mainline new")
        run(["push", "origin", MAINLINE], str(work))
        events: list[dict] = []
        executor = self.executor(events)
        sha = sync_branch(str(work), TARGET)
        merged = executor._merge_mainline("t1", {"id": "p3", "path": str(work)}, {"branch": TARGET}, [0], sha)
        self.assertNotEqual(sha, merged)
        self.assertTrue((work / "mainline_new.txt").is_file())
        messages = [event.get("message", "") for event in events]
        self.assertTrue(any(message.startswith(f"mainline merge skipped: origin/{PARENT}") for message in messages))
        self.assertTrue(any(message.startswith(f"mainline merged: origin/{MAINLINE}") for message in messages))

    def test_conflicting_merge_fails_and_aborts(self) -> None:
        """主线与分支改同一文件时合并失败，且现场被 abort 清理干净。"""
        run(["checkout", TARGET], str(self.work))
        commit_file(str(self.work), "shared.txt", "target side")
        run(["push", "origin", TARGET], str(self.work))
        run(["checkout", MAINLINE], str(self.other))
        commit_file(str(self.other), "shared.txt", "mainline side")
        run(["push", "origin", MAINLINE], str(self.other))
        sha = sync_branch(str(self.work), TARGET)
        with self.assertRaises(RuntimeError):
            merge_mainline(str(self.work), MAINLINE)
        self.assertEqual("", run(["status", "--porcelain"], str(self.work)))
        self.assertEqual(sha, run(["rev-parse", "HEAD"], str(self.work)))


class RunMainlineSyncWiringTests(unittest.TestCase):
    """覆盖 run() 打开 sync_mainline 时把当前版本交给逐级合并（防漏参回归）。"""

    def setUp(self) -> None:
        """准备一个最小工程目录和事件收集器。"""
        self.temp = tempfile.TemporaryDirectory()
        self.project_path = Path(self.temp.name) / "project"
        self.project_path.mkdir()
        (self.project_path / "Unity.exe").write_text("", encoding="utf-8")
        self.events: list[dict] = []
        self.executor = BuildExecutor(self.events.append)

    def tearDown(self) -> None:
        """清理临时工程目录。"""
        self.temp.cleanup()

    def _run(self, branch: str, sync_mainline: bool) -> list[str]:
        """跑一遍构建流水线，只记录逐级合并真正请求的上级分支。"""
        merged: list[str] = []
        project = {"id": "p1", "path": str(self.project_path), "unity_path": str(self.project_path / "Unity.exe"), "default_branch": "main"}
        channel = {"switch_to": "openharmony_release", "build_method": "HLS_Editor.ExportEditor.BuildFromAB2", "branch_filter": "all_dev", "sync_mainline": sync_mainline}
        task = {"task_id": "t1", "branch": branch, "project_id": "p1", "channel": "openharmony_release"}

        def fake_merge(path: str, mainline: str, log=None) -> str:
            """记录被同步的上级分支，并返回一个可辨识的合并版本。"""
            merged.append(mainline)
            return f"merged-{mainline}"

        with patch("agent.executor.close_unity_for_project", return_value=[]), \
             patch("agent.executor.sync_branch", return_value="abc123"), \
             patch("agent.executor.merge_mainline", side_effect=fake_merge), \
             patch.object(self.executor, "_clear_build_caches"), \
             patch.object(self.executor, "_prepare_diff_output"), \
             patch.object(self.executor, "_wait_before_next_stage"), \
             patch.object(self.executor, "_invoke_unity"), \
             patch.object(self.executor, "_submit_release_ticket"), \
             patch.object(self.executor, "_start_failure_analysis"):
            self.executor.run(task, project, channel)
        return merged

    def test_run_passes_current_sha_and_merges_every_ancestor(self) -> None:
        """run() 必须传入当前版本号，并按主线→父分支的顺序合并。"""
        self.assertEqual([MAINLINE, PARENT], self._run(TARGET, True))
        self.assertFalse(any(event.get("status") == "failed" for event in self.events))
        # 合并结果要继续作为本次打包版本上报（running 状态事件不带 status 字段）。
        reported = [event.get("message") for event in self.events if event.get("kind") == "status" and not event.get("status")]
        self.assertIn(f"merged merged-{PARENT}", reported)

    def test_run_skips_merge_when_switch_is_off(self) -> None:
        """未开启 sync_mainline 时不触发合并。"""
        self.assertEqual([], self._run(TARGET, False))

    def test_plain_mainline_branch_needs_no_merge(self) -> None:
        """纯主线分支开启开关也只是原样返回版本号。"""
        self.assertEqual([], self._run(MAINLINE, True))
        self.assertFalse(any(event.get("status") == "failed" for event in self.events))


if __name__ == "__main__":
    unittest.main()
