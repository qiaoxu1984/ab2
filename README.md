# AB2 Unity Build Tool

AB2 consists of a central Manager and one background Agent per Unity build machine.

## Install

```text
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

On macOS use `.venv/bin/pip` and `.venv/bin/python`.

## Start

Start the Manager with `run_manager.bat`, or run:

```text
python -m uvicorn manager.main:app --host 0.0.0.0 --port 8000
```

Start an Agent on each build machine. `run_agent.bat` automatically installs the Python dependencies on first launch. Replace the Manager address with the Manager machine's actual LAN IP:

```text
python -m agent.service --manager ws://172.18.67.71:8000/ws/agent --config data/agent.json
```

On macOS, use the one-command launcher (make it executable once with `chmod +x start_ab2.sh`):

```text
./start_ab2.sh
```

The launcher creates `.venv`, installs dependencies, starts the Agent and local control page, then opens `http://127.0.0.1:8010/`. It uses `ws://172.18.67.71:8000/ws/agent` by default and does not start a duplicate local Manager. Services already listening on ports 8000, 8010, or 8020 are reused. To run a local Manager instead, set `AB2_MANAGER_URL=ws://127.0.0.1:8000/ws/agent`; to force-start one, use `AB2_START_MANAGER=1`.

The Agent configuration page is available at `http://127.0.0.1:8020/`. Add Unity projects and channels there. Every online machine also shows a `配置` link on the Manager dashboard; the Manager proxies that Agent's local configuration page and its APIs through the existing Agent WebSocket, so port 8020 never needs to be reachable from the Manager browser. Restart the Manager and each Agent after upgrading; an old Agent is shown as `配置（需重启 Agent）` until it reports the new capability. Remote users should add projects with `浏览工程目录` (the Agent-side folder dialog is only usable on the Agent machine itself). The project platform is read from the newest Unity `Library/PlayerDataCache` target directory and is read-only. Generated Unity logs are saved under `<project>/Log/AB2-build.log`. A channel requires a name, `SwitchTo` (`android_dev`, `android_release`, `ios_dev`, `ios_release`, `openharmony_dev`, or `openharmony_release`), and Unity build method. AB2 invokes `HLS_Editor.ExportEditor.BuildFromAB2` and passes the selected `SwitchTo` value as `-ab2Agent`. AB2 does not inspect or upload output files; the configured Unity method owns its default output behavior. The supported platform label is `OpenHarmony`.

Every release channel card also shows a `预发布资源` button in its bottom-right corner. It runs the exact same preflight, Git sync, XLua and analysis pipeline, but calls `HLS_Editor.ExportEditor.BuildPreparePublishFromAB2` instead of the channel's `build_method`; that Unity entry switches to the channel and calls `BuildPreparePublishAsset`, or `BuildPreparePublishAssetWitherOtherVersion("3900")` for the 3800 Android release channel, so the delivered package keeps the `prepare` suffix and its Diff manifests are renamed with `_preparepublish`. The build is only accepted when `PackageManifest_DefaultPackage_preparepublish.version` appears under `Bundles/Diff`, which also proves the pre-release Unity method actually ran. Pre-release tasks are marked `pre_release` in the Manager and show a `预发布` badge on the card.

The Agent page also accepts an optional `feishu_webhook` (a Feishu custom bot URL), and each channel has a `notify_feishu` switch. When a build finishes successfully or fails, and the switch is on, the Agent posts the result (project, channel, branch, commit, duration, failure reason) straight to that bot without depending on the Manager. A successful build can also carry a `差异说明` (diff report) page: the commits since the previous build of the same branch plus an AI feature summary, linked from the message as `差异详情：<manager>/reports/<task_id>-diff.html`. Each channel has a `diff_report` switch that controls it; the switch defaults to on for release channels and off for dev/test channels, so a test channel gets the same report once you tick `差异说明` in the Agent page. The baseline is that machine's previous build of the same branch, so building a different branch shows `首次打包，无对比基准` instead of a report.

After a release-channel build succeeds, the Agent submits an O&M ticket through the bundled `tool/autoApproval-*` CLI. This also applies to pre-release builds: the ticket uses the uploaded package name, which carries the `prepare` marker. Each project keeps a `正式包自动建单` switch (`auto_ticket`, on by default), but the submitter is no longer a backend setting: the Release password dialog also asks for the packaging user (`qiaoxu`, `xueyoupeng`, `dengyapeng`, `chenjiaoling`, `chenlei`), the Manager binds that name to the unlock token, and every task carries its own `ticket_submitter`. People building in parallel therefore each get their own name on their ticket; the dashboard header shows the current name and its `更换` button reopens the dialog so a shared dashboard can switch users. Turning the switch off skips ticket creation for that project's release builds.

The Agent configuration file is created after the first project is saved in the Agent page. A project contains `id`, `name`, `path`, `unity_path`, `log_path`, `default_branch`, an optional `auto_ticket` switch (default `true`), and an optional `schedule` (`enabled`, `time` as `HH:MM`) for Agent-side daily builds; each channel contains `name`, read-only `platform` (`Android`, `iOS`, or `OpenHarmony`), `switch_to` (`android_dev`, `android_release`, `ios_dev`, `ios_release`, `openharmony_dev`, or `openharmony_release`), `branch_filter`, `build_method`, and optional `sync_mainline` / `notify_feishu` / `diff_report` switches. A scheduled build uses the project's first enabled channel and the same branch the Manager preselects, runs on the Agent's local clock even while the Manager is offline, and is skipped when the project is already building. With `sync_mainline` enabled, a suffixed branch such as `dev/9-2-26_鸿蒙` merges its parent `dev/9-2-26` (the name with only its last suffix removed) into the branch as a local merge commit before packing, records that merge commit as the task revision for traceability, and fails the build on merge conflicts. Multi-level names sync every ancestor level, date mainline first and immediate parent last, each as its own merge commit: `dev/11-4-26_4200_鸿蒙` merges `dev/11-4-26` and then `dev/11-4-26_4200`, so the packed revision already carries both updates. Each ancestor is fetched from `origin` right before it is merged, and an ancestor that does not exist on the remote is skipped with a log line instead of failing the build. The day part of the date may contain a dot, so `dev/11-1.5-26_4200` uses the parent `dev/11-1.5-26`; dotted branches also sort by their hotfix number in the branch list. A configured `default_branch` does not have to exist locally yet: when the branch is only known on the remote, the Agent fetches remote refs automatically (on heartbeat when the default branch is missing, and every five minutes in the background), so it shows up in the Manager and in scheduled builds without a manual `git fetch`. The Agent page lists the project's branches as suggestions for the default branch and offers a `同步远端分支` button for an immediate refresh. Builds fetch again before packing and create the local branch from `origin/<branch>`, so a freshly created remote branch can be built directly even from a single-branch clone.

The Manager dashboard is available at `http://localhost:8000/`. The current MVP exposes registration, heartbeat, configuration synchronization, task dispatch, task persistence, and task log snapshots. The dashboard's `资源版本` filter narrows channels by their `ab2_version` (3800 and 4200 are always offered, and any additional versions reported by Agents are added automatically); it combines with the Dev/Release tab. Build task creation is available through `POST /api/tasks` with `agent_id`, `project_id`, `channel`, `branch`, and an optional `pre_release` boolean that selects the pre-release Unity entry point.

The dashboard locks the Release tab behind a dialog that asks for the release password and the packaging user. `GET /api/release/submitters` returns the fixed list of allowed users, and `POST /api/release/unlock` verifies the password from `AB2_RELEASE_PASSWORD` (default `123456`) plus one of those users, then returns a 12-hour in-memory token bound to that user. Release-channel tasks without a valid token are rejected with 403; each dispatched task gets the token's `ticket_submitter`, and the token itself is stripped before the task reaches the Agent or database. Scheduled builds run on the Agent, never pass the dialog, and fall back to the Agent's system user for the ticket.

## 接入其他机器的 Agent

1. 在 Manager 机器上运行 `run_manager.bat`，确认 Manager 监听 `0.0.0.0:8000`。
2. 在 Manager 机器上运行 `open_firewall_8000.bat`，允许内网 Agent 连接 TCP 8000。
3. 在 Manager 机器执行 `ipconfig`，当前示例使用内网 IP `172.18.67.71`；如果 IP 变化，请替换下面命令中的地址。
4. 在远程构建机设置 Manager 地址并启动 Agent：

```text
set AB2_MANAGER_URL=ws://172.18.67.71:8000/ws/agent
run_agent.bat
```

macOS 或不使用批处理文件时直接运行：

```text
python -m agent.service --manager ws://172.18.67.71:8000/ws/agent --config data/agent.json --web-port 8020
```

5. 在 Manager 页面打开 `http://172.18.67.71:8000/`，刷新后即可看到远程 Agent。

Agent 使用本机局域网 IP 作为 Manager 中的唯一 Agent ID，避免复制配置文件导致机器互相覆盖。远程 Agent 的配置页也可以从 Manager 每台机器标题栏的“配置”入口打开（Manager 经 Agent 的 WebSocket 转发，Agent 无需暴露 8020）；在 Agent 本机仍可直接访问 `http://127.0.0.1:8020/`。当前版本适用于可信内网，尚未启用 Manager/Agent 身份认证，不要直接暴露到公网。

## 本机服务控制页

可以先启动控制页，再通过浏览器启停本机服务：

```text
python control.py --host 127.0.0.1 --port 8010
```

打开 `http://127.0.0.1:8010/`，页面提供 Manager 和 Agent 的启动、停止、状态刷新。Windows 也可以直接运行 `run_control.bat`。控制页只监听本机地址，且只允许启动项目内预设的 Manager/Agent 模块，不接受任意命令。
