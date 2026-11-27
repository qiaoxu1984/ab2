# 默认分支远端同步设计规格

## 1. 问题与目标

后台（Agent 配置页 / Manager 代理）可以为工程配置默认分支，用于 `branch_filter = default` 的渠道。但分支列表一直来自本机 git 引用（`refs/heads` + `refs/remotes`）：如果默认分支只在远端新建、本机从未 fetch 过，本机就没有该分支名，于是

- `_filter_branches(..., "default", ...)` 返回空，Manager 卡片显示"暂无符合条件的分支"；
- 定时打包因为分支列表为空被跳过；
- 必须先人工 `git fetch`，分支才能"看到"。

目标：远端已有、本机还没有引用的分支（尤其是配置的默认分支）不需要人工 fetch，Agent 自动同步远端引用；即使同步暂时失败，界面和打包路径也不能被卡死。

范围：Agent 侧 git 引用同步、分支列表上报、Agent 配置页默认分支选择、Manager 卡片展示、打包前的按分支同步。

非目标：Manager 侧保存默认分支、远程仓库认证方式变更、把远端全部分支预取到本地（仍按需 fetch）。

## 2. 设计

### 2.1 Git 适配层（`agent/git.py`）

- `run_git` 增加 `timeout` 与 `env`：访问远端的命令必须有超时，且禁用交互式凭据输入（`GIT_TERMINAL_PROMPT=0`），后台服务不能停在凭据提示上。
- 新增 `list_branches`：只读本地引用，返回本地分支 + 远端跟踪分支（去掉 `origin/` 前缀），并排除 `refs/remotes/origin/HEAD`（`%(refname:short)` 会把它缩成 `origin`，因此按完整 refname 解析）。
- 新增 `fetch_remotes`（`fetch --all --prune`）、`fetch_branch`（`+refs/heads/<b>:refs/remotes/origin/<b>` 定向 fetch）、`remote_branch_commit`（读取 `origin/<b>` 的 SHA）。
- `sync_branch` 改为：`reset --hard` → `clean` → `fetch --all --prune`；若 `origin/<b>` 仍不存在则定向 fetch，仍不存在则明确失败；随后 `checkout -B <b> origin/<b>` 并 `clean`。这样本地没有该分支时也能直接从远端最新提交建立并检出，等价于原来的 `checkout` + `reset --hard origin/<b>`，同时覆盖单分支克隆（`clone --single-branch`，`fetch --all` 不会带回其它分支）。

### 2.2 Agent 服务（`agent/service.py`）

- `_branches(project, wait=False)` 读缓存/本地引用；当工程配置了默认分支而本地列表里没有它时触发远端同步：
  - 心跳与配置页路径（`wait=False`）只调 `schedule_remote_sync`，在守护线程里 fetch，**不阻塞**心跳（fetch 可能耗时数十秒，同步会漏回 keepalive）；
  - 定时打包路径（`wait=True`）先同步再返回，保证不会因为"分支还没 fetch 到"被跳过。
- `sync_remote_branches(project, force=False)`：`fetch --all --prune`，再对配置的默认分支做定向 fetch。远端同步时间记录在 `remote_sync_times`，默认 300 秒内不重复访问远端（`REMOTE_SYNC_SECONDS`），超时 60 秒（`REMOTE_SYNC_TIMEOUT_SECONDS`）。失败只记录日志并保留本地已知分支。
- `schedule_remote_sync` 用 `remote_sync_pending` 保证同一工程同一时刻只有一个后台 fetch，并受同步间隔限制（配置保存清掉时间戳后立即允许下一次）。
- `_remote_sync_loop`：后台每 300 秒同步各工程远端引用，远端新建的普通分支也会自动出现在列表里，不必等下一次打包。
- `refresh_project_branches(path, force)` / `invalidate_branch_cache(paths)` 供配置页使用；保存配置后清缓存与同步时间，下一次心跳立即同步并上报新的默认分支。
- 定时打包因过滤为空被跳过时，日志带上渠道过滤规则与默认分支名，便于定位。

### 2.3 Agent 配置页（`agent/web.py`、`agent/config.html`）

- 新增 `GET /api/branches?path=`（按需同步远端后返回分支名）与 `POST /api/sync-branches`（强制 fetch 后返回分支名）；`POST /api/config` 保存成功后清分支缓存。
- 配置页默认分支输入框绑定 `datalist` 候选分支，并在旁显示状态：分支已在本机可见 / 本机还没有该分支（打包时会自动同步）；另有"同步远端分支"按钮立即拉取。保存成功后自动刷新候选列表。

### 2.4 Manager 卡片（`manager/static/app.js`）

- `branch_filter = default` 且上报的分支列表里没有配置值时，卡片用配置的默认分支渲染选项，不再显示"暂无符合条件的分支"；手动打包本来就使用 `default_branch`，因此该分支可立即打包。

## 3. 错误与恢复

- 远端不可达/无权限：列表退回本机已知分支，界面仍可用；默认分支同步失败只打印日志，定时打包按原规则（列表为空）跳过。
- 分支名写错或远端确实不存在：打包在 Git 阶段以 `origin/<branch> does not exist` 失败，任务日志可见，不再静默跳过。
- 同步仍是只读远端引用，不改动本地分支指针；本地分支只在打包的 `sync_branch` 中重建。

## 4. 测试策略

- `tests/test_branch_sync.py`（临时裸仓库 + 克隆）：
  - 未 fetch 时本地列表看不到远端新建分支，且不把 `origin/HEAD` 当分支；
  - 配置的默认分支本地没有时 `_branches` 自动同步并上报，`default` 过滤可返回该分支；
  - 远端同步受间隔限制，`force=True` 才连续访问远端；
  - `sync_branch` 能检出只在远端存在的分支并落到远端最新提交；
  - 单分支克隆下定向 fetch 生效；
  - 配置页 `/api/branches`、`/api/sync-branches`、保存后清缓存三个接口行为，以及页面已接入这两个接口。
