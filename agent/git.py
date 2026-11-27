"""Safe Git command adapter used by the Agent build executor."""

import os
import re
import subprocess
from typing import Callable

# A branch may carry several suffixes (dev/11-1-26_4200_鸿蒙); its parent is the name with only the last suffix removed.
# 日期里的“日”允许带小数点（如 dev/11-1.5-26_4200），点号属于主线名而不是后缀。
MAINLINE_PATTERN = re.compile(r"(?P<base>(?:dev|feature)/\d{1,2}-\d{1,2}(?:\.\d+)?-\d{2})(?P<suffix>.+)$")

# 差异说明的采集上限：明细最多保留最新 80 条、总长不超过 6000 字符，避免飞书消息和 AI 提示词过长。
MAX_CHANGE_COMMITS = 80
MAX_CHANGE_CHARS = 6000

# 访问远端的超时（秒）：网络卡住时要尽快返回，不能让心跳线程无限等待而掉线。
FETCH_TIMEOUT_SECONDS = 120

# 后台服务不能停在凭据输入上：没有可用凭据时直接失败，由调用方提示。
NON_INTERACTIVE_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


def run_git(project_path: str, *args: str, timeout: float | None = None, env: dict[str, str] | None = None) -> tuple[int, str]:
    """Run Git without a shell and return its exit code and combined output."""
    try:
        result = subprocess.run(["git", *args], cwd=project_path, text=True, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        # 超时按失败返回，调用方统一当作"这次 git 操作没成功"处理。
        return 124, f"git {' '.join(args)} timed out after {timeout:g}s"
    return result.returncode, (result.stdout + result.stderr).strip()


def list_branches(project_path: str) -> list[str]:
    """Return every branch name already known locally: local heads plus remote-tracking refs.

    只读本地引用，不访问网络：远端新建但还没 fetch 过的分支不会出现在这里，
    需要时由调用方先执行 fetch_remotes 把远端引用同步下来。
    """
    code, output = run_git(project_path, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes")
    if code:
        return []
    names = set()
    for line in output.splitlines():
        ref = line.strip()
        # refs/remotes/origin/HEAD 只是默认分支的符号引用，不是可选分支。
        if not ref or ref.endswith("/HEAD"):
            continue
        if ref.startswith("refs/heads/"):
            names.add(ref.removeprefix("refs/heads/"))
        elif ref.startswith("refs/remotes/"):
            names.add(ref.removeprefix("refs/remotes/").removeprefix("origin/"))
    return sorted(names)


def fetch_remotes(project_path: str, timeout: float | None = FETCH_TIMEOUT_SECONDS) -> tuple[int, str]:
    """Fetch every remote and prune deleted refs so new remote branches become visible locally."""
    return run_git(project_path, "fetch", "--all", "--prune", timeout=timeout, env=NON_INTERACTIVE_ENV)


def fetch_branch(project_path: str, branch: str, timeout: float | None = FETCH_TIMEOUT_SECONDS) -> tuple[int, str]:
    """Fetch one branch straight into its remote-tracking ref.

    单分支克隆（clone --single-branch）或远端引用缺失时，fetch --all 不会带回该分支，
    这里按分支名定向 fetch，保证后续 checkout 能落到远端最新提交。
    """
    if not branch or branch.startswith("-"):
        raise ValueError("invalid branch")
    return run_git(project_path, "fetch", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", timeout=timeout, env=NON_INTERACTIVE_ENV)


def remote_branch_commit(project_path: str, branch: str) -> str:
    """Return the commit SHA of origin/<branch>, or an empty string when it is not fetched yet."""
    code, output = run_git(project_path, "rev-parse", "--verify", f"refs/remotes/origin/{branch}")
    return output.strip() if code == 0 else ""


def sync_branch(project_path: str, branch: str, on_output: Callable[[str], None] | None = None) -> str:
    """Fetch and reset a clean local branch, returning its resulting commit SHA."""
    if not branch or branch.startswith("-"):
        raise ValueError("invalid branch")
    # Clear build-generated worktree changes before checkout, otherwise Git refuses to overwrite tracked files.
    # Preserve the legacy shared log because another process may still hold it; new tasks use per-task logs.
    clean_args = ("clean", "-df", "-e", "Log/AB2-build.log")

    def report(args: tuple[str, ...], code: int, output: str) -> None:
        """Forward one step's output and fail the build when it did not succeed."""
        if on_output:
            for line in output.splitlines():
                on_output(line)
        if code:
            raise RuntimeError(f"git {' '.join(args)} failed: {output}")

    for args in (("reset", "--hard"), clean_args):
        code, output = run_git(project_path, *args)
        report(args, code, output)
    code, output = fetch_remotes(project_path)
    report(("fetch", "--all", "--prune"), code, output)
    # 目标分支可能只在远端存在（从未 fetch 或单分支克隆），补一次定向 fetch 再检出。
    if not remote_branch_commit(project_path, branch):
        code, output = fetch_branch(project_path, branch)
        report(("fetch", "origin", branch), code, output)
        if not remote_branch_commit(project_path, branch):
            raise RuntimeError(f"origin/{branch} does not exist")
    # 直接以 origin/<branch> 重建本地分支：既能创建本地还不存在的分支，也等价于原来的 reset --hard origin/<branch>。
    for args in (("checkout", "-B", branch, f"origin/{branch}"), clean_args):
        code, output = run_git(project_path, *args)
        report(args, code, output)
    code, current_branch = run_git(project_path, "branch", "--show-current")
    if code or current_branch != branch:
        raise RuntimeError(f"git checkout did not select requested branch: expected {branch}, got {current_branch}")
    code, sha = run_git(project_path, "rev-parse", "HEAD")
    if code:
        raise RuntimeError(f"cannot resolve commit: {sha}")
    return sha


def mainline_branch(branch: str) -> str:
    """Return the parent branch of a suffixed branch name, or an empty string.

    只去掉最后一级后缀：`dev/11-1-26_4200_鸿蒙` 的父分支是 `dev/11-1-26_4200`。
    多级后缀的完整同步链由 mainline_chain 逐级展开。
    """
    name = branch.strip()
    match = MAINLINE_PATTERN.fullmatch(name)
    # A plain mainline branch has no suffix and therefore nothing to merge.
    if not match:
        return ""
    suffix = match.group("suffix")
    # 最后一个 _ 或 / 之后的部分是一级后缀，其余保留在父分支名里。
    cut = max(suffix.rfind("_"), suffix.rfind("/"))
    return match.group("base") + suffix[:cut] if cut > 0 else match.group("base")


def mainline_chain(branch: str) -> list[str]:
    """Return every ancestor branch to merge into a suffixed branch, mainline first.

    多级后缀要逐级向上同步：`dev/11-4-26_4200_鸿蒙` 先合并日期主线 `dev/11-4-26`，
    再合并父分支 `dev/11-4-26_4200`。父分支排在最后，最后一次合并提交即本次打包版本。
    纯主线分支没有上级，返回空列表。
    """
    chain: list[str] = []
    parent = mainline_branch(branch)
    # mainline_branch 每次只去掉一级后缀，循环到日期主线为止。
    while parent:
        chain.append(parent)
        parent = mainline_branch(parent)
    chain.reverse()
    return chain


def merge_mainline(project_path: str, mainline: str, on_output: Callable[[str], None] | None = None) -> str:
    """Merge the latest origin mainline into the current branch and commit the result.

    Returns the merge commit SHA so the task record can show the synced revision.
    """
    if not mainline or mainline.startswith("-"):
        raise ValueError("invalid mainline branch")
    # 单分支克隆或还没同步过的分支，本地 origin 引用可能缺失或过期，先定向 fetch 再判断。
    code, fetch_output = fetch_branch(project_path, mainline)
    if on_output:
        for line in fetch_output.splitlines():
            on_output(line)
    code, _ = run_git(project_path, "rev-parse", "--verify", f"refs/remotes/origin/{mainline}")
    if code:
        # A missing mainline is a caller-side skip instead of a build failure.
        raise LookupError(f"origin/{mainline} does not exist")
    # Build machines may have no Git identity, so fall back to a stable AB2 author.
    code, email = run_git(project_path, "config", "user.email")
    setup = () if code == 0 and email else ("-c", "user.email=ab2@local", "-c", "user.name=AB2")
    args = (*setup, "merge", "--no-ff", "--no-edit", f"origin/{mainline}")
    code, output = run_git(project_path, *args)
    if on_output:
        for line in output.splitlines():
            on_output(line)
    if code:
        # Abort so a conflicted merge cannot leak into the next build.
        run_git(project_path, "merge", "--abort")
        raise RuntimeError(f"git {' '.join(args)} failed: {output}")
    code, sha = run_git(project_path, "rev-parse", "HEAD")
    if code:
        raise RuntimeError(f"cannot resolve merge commit: {sha}")
    return sha


def file_changed(project_path: str, old_sha: str, new_sha: str, file_path: str) -> bool:
    """Check whether one tracked file changed between the pre-sync and post-sync commits."""
    code, output = run_git(project_path, "diff", "--name-only", old_sha, new_sha, "--", file_path)
    if code != 0:
        raise RuntimeError(f"cannot inspect Git file change: {output}")
    return any(line.replace("\\", "/") == file_path for line in output.splitlines())


def current_revision(project_path: str) -> tuple[str, str]:
    """Return the checked-out branch and HEAD commit, or empty strings when Git cannot answer."""
    code, branch = run_git(project_path, "branch", "--show-current")
    if code or not branch:
        return "", ""
    code, sha = run_git(project_path, "rev-parse", "HEAD")
    if code or not sha:
        return "", ""
    return branch, sha


def is_ancestor(project_path: str, old_sha: str, new_sha: str) -> bool:
    """Check whether the baseline commit is still an ancestor of the new revision."""
    code, _ = run_git(project_path, "merge-base", "--is-ancestor", old_sha, new_sha)
    return code == 0


def revision_changes(project_path: str, old_sha: str, new_sha: str) -> tuple[str, str, int]:
    """Collect non-merge commits and the diffstat between two revisions for release notes.

    Returns the newest-first commit detail text, the shortstat line, and the untruncated count.
    """
    code, output = run_git(project_path, "log", "--no-merges", "--date=format:%m-%d", "--pretty=format:%h %ad %an %s", f"{old_sha}..{new_sha}")
    if code:
        raise RuntimeError(f"cannot list revision commits: {output}")
    commits = [line.strip() for line in output.splitlines() if line.strip()]
    total = len(commits)
    # 只保留最新的一批提交，防止极端情况下提示词和飞书消息过长。
    detail = "\n".join(commits[:MAX_CHANGE_COMMITS])
    if len(detail) > MAX_CHANGE_CHARS:
        detail = detail[:MAX_CHANGE_CHARS] + "\n…"
    code, stat = run_git(project_path, "diff", "--shortstat", old_sha, new_sha)
    return detail, (stat.strip() if code == 0 else ""), total
