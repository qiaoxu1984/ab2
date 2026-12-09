/* Keep Manager rendering focused on channel actions and phase summaries. */
let selectedTask = '';
let lastTask = null;
let lastAgentSnapshot = '';
// Keep the selected build type in memory so refreshing Agent data preserves the active tab.
let activeBuildType = 'dev';
// Filter channel cards by the AB2 resource version while keeping Dev/Release independent.
let activeVersion = 'all';
const projectData = {};
// Pin the shared packaging machine and the daily Android test project to the top.
const FIRST_MACHINE_NAME = '公共打包机';
const FIRST_PROJECT_NAME = '【测试】【安卓】';
// Hold the release unlock token for this page session only.
let releaseToken = '';
// Remember which packaging user this page unlocked release builds with.
let releaseSubmitter = '';
// Fixed fallback list; the Manager owns the real allowed names.
let releaseSubmitters = ['qiaoxu', 'xueyoupeng', 'dengyapeng', 'chenjiaoling', 'chenlei'];
// Keep one dialog promise so a double click cannot open two prompts at once.
let releaseUnlockPromise = null;
let releaseUnlockResolve = null;

function esc(value) {
  /* Escape server values before inserting them into the dashboard. */
  return String(value ?? '').replace(/[&<>"']/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
}

function setChannelAction(key, running) {
  /* Hide the build actions while this channel has an active task. */
  const build = document.querySelector('#build-' + key);
  if (build) build.style.display = running ? 'none' : '';
  // 预发布按钮随正式打包一起隐藏，保证同一渠道同时只有一个任务。
  const preRelease = document.querySelector('#pre-' + key);
  if (preRelease) preRelease.style.display = running ? 'none' : '';
}

function getBuildType(channel) {
  /* Classify a configured channel by its final SwitchTo suffix. */
  const suffix = String(channel.switch_to || '').split('_').pop();
  return suffix === 'release' ? 'release' : 'dev';
}

function getVersion(channel) {
  /* Treat a missing resource version as the default 3800 like the channel card does. */
  return String(channel.ab2_version ?? '3800').trim() || '3800';
}

function preReleaseButton(key) {
  /* Render the pre-release action only for channels whose SwitchTo ends with _release. */
  if (!projectData[key]?.pre_release_available) return '';
  return `<button id="pre-${key}" class="pre-release" onclick="buildProject('${key}', true)">预发布资源</button>`;
}

function idleChannelHtml(key, text = '未开始构建') {
  /* Keep the pre-release action reachable while the channel has no task summary. */
  return `<div class="channel-idle"><span>${esc(text)}</span><div class="task-actions">${preReleaseButton(key)}</div></div>`;
}

function versionOrder(version) {
  /* Sort numeric resource versions ascending and leave any unusual labels last. */
  const match = String(version).match(/\d+/);
  return match ? Number(match[0]) : Number.MAX_SAFE_INTEGER;
}

function applyFilters() {
  /* Apply both the Dev/Release tab and the resource-version filter to every channel. */
  document.querySelectorAll('.machine-group').forEach(group => {
    const cards = [...group.querySelectorAll('.channel-card')];
    const matches = card => card.dataset.buildType === activeBuildType && (activeVersion === 'all' || card.dataset.version === activeVersion);
    const visible = cards.some(matches);
    group.hidden = !visible;
    group.style.display = visible ? '' : 'none';
    cards.forEach(card => {
      // Explicit display control prevents the card's display:grid rule from overriding hidden.
      const hidden = !matches(card);
      card.hidden = hidden;
      card.style.display = hidden ? 'none' : '';
    });
  });
}

function renderVersionFilter(agents) {
  /* Show every resource version present on the dashboard plus the two defaults. */
  const versions = new Set(['3800', '4200']);
  agents.forEach(agent => (agent.projects || []).forEach(project => (project.channels || []).forEach(channel => versions.add(getVersion(channel)))));
  if (activeVersion !== 'all' && !versions.has(activeVersion)) activeVersion = 'all';
  const ordered = ['all', ...[...versions].sort((left, right) => versionOrder(left) - versionOrder(right) || left.localeCompare(right))];
  const container = document.querySelector('#versionTabs');
  if (!container) return;
  container.innerHTML = ordered.map(version => {
    const label = version === 'all' ? '全部' : version;
    const selected = version === activeVersion;
    return `<button class="version-tab${selected ? ' active' : ''}" data-version="${esc(version)}" aria-pressed="${selected}" onclick="setVersionFilter('${esc(version)}')">${esc(label)}</button>`;
  }).join('');
}

function setVersionFilter(version) {
  /* Switch the resource-version filter without discarding the selected Dev/Release tab. */
  activeVersion = version || 'all';
  document.querySelectorAll('.version-tab').forEach(tab => {
    const selected = tab.dataset.version === activeVersion;
    tab.classList.toggle('active', selected);
    tab.setAttribute('aria-pressed', String(selected));
  });
  applyFilters();
}

async function loadReleaseSubmitters() {
  /* Refresh the allowed packaging users from the Manager. */
  try {
    const data = await fetch('/api/release/submitters').then(response => response.json());
    if (Array.isArray(data.submitters) && data.submitters.length) releaseSubmitters = data.submitters;
  } catch (error) {
    // Keep the built-in list when an older Manager does not expose the endpoint.
  }
}

function askReleaseUnlock() {
  /* Show the password + packaging-user dialog and resolve with the chosen values. */
  if (releaseUnlockPromise) return releaseUnlockPromise;
  const select = document.querySelector('#releaseSubmitter');
  const password = document.querySelector('#releasePassword');
  const error = document.querySelector('#releaseError');
  if (!select || !password || !error) return Promise.resolve(null);
  const options = releaseSubmitters.map(name => `<option value="${esc(name)}">${esc(name)}</option>`).join('');
  // A shared build machine keeps the last choice preselected but can always switch;
  // 第一次打开时不给默认值，必须显式选择，避免工单记到别人名下。
  const known = releaseSubmitters.includes(releaseSubmitter);
  select.innerHTML = known ? options : `<option value="">请选择打包用户名</option>${options}`;
  if (known) select.value = releaseSubmitter;
  password.value = '';
  error.textContent = '';
  document.querySelector('#releaseModal').hidden = false;
  password.focus();
  releaseUnlockPromise = new Promise(resolve => { releaseUnlockResolve = resolve; });
  return releaseUnlockPromise;
}

function finishReleaseUnlock(result) {
  /* Close the dialog and hand the chosen values back to the caller. */
  const modal = document.querySelector('#releaseModal');
  if (modal) modal.hidden = true;
  const resolve = releaseUnlockResolve;
  releaseUnlockResolve = null;
  releaseUnlockPromise = null;
  if (resolve) resolve(result);
}

function submitReleaseUnlock(event) {
  /* Validate inline so a missing user name or password never closes the dialog. */
  event.preventDefault();
  const password = document.querySelector('#releasePassword').value;
  const submitter = document.querySelector('#releaseSubmitter').value;
  const error = document.querySelector('#releaseError');
  if (!submitter) { error.textContent = '请选择打包用户名'; return false; }
  if (!password) { error.textContent = '请输入正式包口令'; return false; }
  finishReleaseUnlock({ password, submitter });
  return false;
}

function cancelReleaseUnlock() {
  /* Keep the release tab locked when the dialog is dismissed. */
  finishReleaseUnlock(null);
}

function showReleaseUser() {
  /* Show which packaging user the current release token reports on the next ticket. */
  const badge = document.querySelector('#releaseUser');
  const name = document.querySelector('#releaseUserName');
  if (!badge || !name) return;
  name.textContent = releaseSubmitter;
  badge.hidden = activeBuildType !== 'release' || !releaseToken || !releaseSubmitter;
}

async function changeReleaseUser() {
  /* Re-open the dialog on a shared dashboard so another person can take over. */
  if (activeBuildType !== 'release') return;
  await setBuildType('release', true);
}

function applyBuildType() {
  /* Reflect the active tab without triggering the release unlock dialog. */
  document.querySelectorAll('.build-tab').forEach(tab => {
    const selected = tab.dataset.buildType === activeBuildType;
    tab.classList.toggle('active', selected);
    tab.setAttribute('aria-selected', String(selected));
  });
  applyFilters();
  showReleaseUser();
}

async function setBuildType(buildType, forceUnlock = false) {
  /* Switch between development and release channels without reloading the page. */
  const wanted = buildType === 'release' ? 'release' : 'dev';
  // Release channels stay locked until the Manager verifies the release password;
  // 更换打包人时即使已有 token 也重新走一次校验。
  if (wanted === 'release' && (forceUnlock || !releaseToken)) {
    const choice = await askReleaseUnlock();
    if (!choice) return;
    const unlock = await fetch('/api/release/unlock', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(choice) });
    // A missing endpoint means the Manager process predates the release gate.
    if (unlock.status === 404) { window.alert('Manager 未加载口令接口，请重启 Manager 后重试'); return; }
    if (!unlock.ok) { window.alert(unlock.status === 403 ? '口令错误，无法切换到 Release' : '打包用户名校验失败，无法切换到 Release'); return; }
    releaseToken = (await unlock.json()).token || '';
    if (!releaseToken) { window.alert('口令校验失败，无法切换到 Release'); return; }
    releaseSubmitter = choice.submitter;
  }
  activeBuildType = wanted;
  applyBuildType();
}

async function loadAgents() {
  /* Render channels inside one collapsible group per machine. */
  const agents = await fetch('/api/agents').then(response => response.json());
  // Avoid rebuilding the DOM when only task status changed, which prevents visible flicker.
  const agentSnapshot = JSON.stringify(agents);
  if (agentSnapshot !== lastAgentSnapshot) {
    lastAgentSnapshot = agentSnapshot;
    // Remove stale channel references when an Agent or project disappears from the live snapshot.
    Object.keys(projectData).forEach(key => delete projectData[key]);
    // The API contains only live connections, so every rendered machine is currently online.
    // Show the shared machine first and keep Android channels first inside every machine.
    const orderedAgents = [...agents].sort((left, right) => (left.name === FIRST_MACHINE_NAME ? 0 : 1) - (right.name === FIRST_MACHINE_NAME ? 0 : 1));
    document.querySelector('#agents').innerHTML = orderedAgents.map(agent => {
    const channelCards = agent.projects.flatMap(project => (project.channels || []).map((channel, index) => ({ project, channel, index })));
    // Rank: pinned project first, then Android channels, then everything else.
    const cardRank = card => card.project.name === FIRST_PROJECT_NAME ? 0 : card.channel.platform === 'Android' ? 1 : 2;
    channelCards.sort((left, right) => cardRank(left) - cardRank(right));
    const cards = channelCards.map(({ project, channel, index }) => {
      const key = ('p_' + agent.id + '_' + project.id + '_' + (channel.name || channel.switch_to || index)).replace(/[^A-Za-z0-9_-]/g, '_');
      const channelName = channel.name || channel.switch_to;
      const reported = (project.channel_branches || {})[channelName] || [];
      const usesDefaultBranch = channel.branch_filter === 'default';
      // 默认分支可能只在远端新建：本机还没同步到该分支时也用配置值渲染，避免卡片显示“暂无符合条件的分支”。
      const branches = usesDefaultBranch && project.default_branch && !reported.includes(project.default_branch) ? [project.default_branch] : reported;
      // The Agent sorts branches newest first, so a rebuilt card preselects the newest version.
      const selected = usesDefaultBranch ? (project.default_branch || branches[0] || '') : (branches[0] || '');
      const buildType = getBuildType(channel);
      const version = getVersion(channel);
      projectData[key] = { ...(projectData[key] || {}), agent_id: agent.id, project_id: project.id, channel: channelName, branch_filter: channel.branch_filter || 'all_dev', default_branch: project.default_branch || '', pre_release_available: buildType === 'release' };
      return `<div class="channel-card" data-build-type="${buildType}" data-version="${esc(version)}"><div class="channel-main"><div class="channel-title">${esc(channel.switch_to || channel.name || '未命名渠道')}</div><div class="project-title">${esc(project.name)}</div><div class="channel-meta">资源版本：${esc(version)}</div><div class="channel-actions"><select id="branch-${key}" ${usesDefaultBranch ? 'disabled' : ''}>${branches.map(branch => `<option value="${esc(branch)}" ${branch === selected ? 'selected' : ''}>${esc(branch)}</option>`).join('') || '<option value="">暂无符合条件的分支</option>'}</select><button id="build-${key}" onclick="buildProject('${key}')">打资源包</button></div></div><div class="channel-phase" data-channel-phase="${key}">${idleChannelHtml(key)}</div></div>`;
    }).join('');
    const configUrl = '/agents/' + encodeURIComponent(agent.id) + '/config/';
    // Old Agents cannot serve the proxy request, so only offer a live link after they are restarted.
    const configSupported = Array.isArray(agent.capabilities) && agent.capabilities.includes('config_proxy');
    const configLink = configSupported
      ? `<a class="machine-config" href="${esc(configUrl)}" target="_blank" rel="noopener" onclick="event.stopPropagation()">配置</a>`
      : '<span class="machine-config disabled" title="请重启该机器的 Agent 以启用远程配置">配置（需重启 Agent）</span>';
    return `<details class="machine-group online" open><summary><span class="machine-name">${esc(agent.name)}</span><span class="machine-status">在线</span><span class="machine-meta">${esc(agent.hostname)} · ${esc(agent.platform)}</span>${configLink}</summary><div class="machine-channels">${cards || '暂无已配置渠道'}</div></details>`;
  }).join('') || '暂无已配置渠道';
    renderVersionFilter(agents);
    // Never reopen the release dialog from a background refresh; only user clicks unlock it.
    applyBuildType();
  }
  // Agent-side scheduled builds appear without any dashboard action, so always restore newest tasks.
  restoreLatestTasks();
}

async function restoreLatestTasks() {
  /* Restore the newest task for every channel from Manager persistence. */
  const entries = await Promise.all(Object.entries(projectData).map(async ([key, data]) => {
    const query = new URLSearchParams(data).toString();
    const task = await fetch('/api/tasks/latest?' + query).then(response => response.json());
    return [key, task];
  }));
  let newest = null;
  entries.forEach(([key, task]) => {
    if (!task.id) return;
    projectData[key].task_id = task.id;
    const panel = document.querySelector('[data-channel-phase="' + key + '"]');
    if (panel) { panel.innerHTML = taskHtml(task, key); panel.dataset.taskId = task.id; }
    setChannelAction(key, ['queued', 'running', 'cancel_requested'].includes(task.status));
    if (!newest || task.created_at > newest.created_at) newest = task;
  });
  if (!selectedTask && newest) { selectedTask = newest.id; }
}

async function buildProject(key, preRelease = false) {
  /* Create a task using only the selected branch and Agent-side channel config. */
  const data = projectData[key];
  // Use the project default branch directly when the channel locks branch selection.
  const branch = data.branch_filter === 'default' ? data.default_branch : document.querySelector('#branch-' + key)?.value;
  if (!data || !branch) return;
  const response = await fetch('/api/tasks', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...data, branch, release_token: releaseToken, pre_release: Boolean(preRelease) }) });
  const result = await response.json();
  if (response.status === 403) {
    // The token expired (for example after a Manager restart); require the password again.
    releaseToken = '';
    showReleaseUser();
    showTaskMessage(key, '正式包口令已失效，请重新切换 Release 页签后重试');
    return;
  }
  if (!response.ok) { showTaskMessage(key, '创建任务失败：' + (result.detail || result.error)); return; }
  data.task_id = result.task_id;
  const panel = document.querySelector('[data-channel-phase="' + key + '"]');
  if (panel) panel.dataset.taskId = result.task_id;
  selectedTask = result.task_id;
  setChannelAction(key, true);
  loadTask();
}

async function clearCurrentTask(key, taskId) {
  /* Clear the channel's current task association while preserving task history. */
  if (!window.confirm('确定要清除当前任务吗？任务历史记录不会被删除。')) return;
  const response = await fetch('/api/tasks/' + taskId + '/clear', { method: 'POST' });
  if (!response.ok) { showTaskMessage(key, '清除任务失败'); return; }
  delete projectData[key].task_id;
  const panel = document.querySelector('[data-channel-phase="' + key + '"]');
  if (panel) { panel.innerHTML = idleChannelHtml(key); delete panel.dataset.taskId; }
}

async function triggerAiAnalysis(taskId) {
  /* Trigger a fresh read-only AI analysis for a completed task. */
  const button = document.querySelector('[data-analysis-task="' + taskId + '"]');
  if (button) { button.disabled = true; button.textContent = '分析请求中...'; }
  const response = await fetch('/api/tasks/' + taskId + '/analyze', { method: 'POST' });
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    if (button) { button.disabled = false; button.textContent = '主动分析'; }
    window.alert('主动分析失败：' + (result.detail || 'Agent 不可用'));
    return;
  }
  loadTask();
}

function showTaskMessage(key, message) {
  /* Show task errors in the corresponding channel panel without losing its actions. */
  const panel = document.querySelector('[data-channel-phase="' + key + '"]');
  if (panel) panel.innerHTML = idleChannelHtml(key, message);
}

function phaseDuration(task, phase) {
  /* Format the persisted duration of one phase, including live elapsed time. */
  const timing = (task.phase_times || {})[phase];
  if (!timing) return '';
  // Recover historical phase durations from the next phase when older events omitted finished_at.
  const phases = ['preflight', 'git', 'xlua', 'ab', 'analysis'];
  // 差异概括会在打包中途写入 analysis 事件，早于当前阶段开始时间，不能当成本阶段结束时间。
  const nextStart = phases.slice(phases.indexOf(phase) + 1)
    .map(name => task.phase_times?.[name]?.started_at)
    .find(start => start && start >= timing.started_at) || null;
  const terminalEnd = ['success', 'failed', 'cancelled', 'unknown'].includes(task.status) ? task.finished_at : null;
  const end = timing.finished_at || nextStart || terminalEnd || Date.now() / 1000;
  const seconds = Math.max(0, Math.round(end - timing.started_at));
  return ' · ' + Math.floor(seconds / 60) + '分' + (seconds % 60) + '秒';
}

function formatTaskTime(timestamp) {
  /* Format persisted Unix timestamps as readable local time for the task summary. */
  if (!timestamp) return '-';
  return new Date(timestamp * 1000).toLocaleString('zh-CN', { hour12: false });
}

function taskHtml(task, key = '') {
  /* Render phase states and a compact summary without the log stream. */
  const phases = ['preflight', 'git', 'xlua', 'ab', 'analysis'];
  const names = { preflight: '环境预检', git: '同步 Git 资源', xlua: '清空并重新生成 XLua', ab: '生成 AB 资源包', analysis: 'AI 结果分析' };
  const effectiveStage = phases.includes(task.stage) ? task.stage : (task.status === 'failed' ? 'ab' : '');
  const current = phases.indexOf(effectiveStage);
  const analysis = task.logs.filter(log => log.stage === 'analysis' && log.message !== '__AB2_ANALYSIS_STARTED__');
  const started = task.logs.some(log => log.message === '__AB2_ANALYSIS_STARTED__');
  const analysisDone = Boolean(task.report_available) || analysis.some(log => log.message.includes('根因') || log.message.includes('关键证据'));
  const analysisFailed = !analysisDone && analysis.some(log => log.message.includes('分析失败') || log.message.includes('未返回分析结果') || log.message.includes('未找到 OpenCode') || log.message.includes('分析超时'));
  const cards = phases.map((phase, index) => {
    let state = 'pending';
    if (phase === 'analysis' && analysisFailed) state = 'failed';
    else if (phase === 'analysis' && analysisDone) state = 'success';
    else if (phase === 'analysis' && started) state = 'running';
    else if (task.status === 'failed' && phase === effectiveStage) state = 'failed';
    else if (task.status === 'success' && index < 4) state = 'success';
    else if (index < current) state = 'success';
    else if (phase === effectiveStage && task.status !== 'failed') state = 'running';
    const analysisAction = phase === 'analysis' && (analysisDone || analysisFailed || (!started && ['success', 'failed', 'cancelled', 'cleared'].includes(task.status))) ? ` <button class="analysis-trigger" data-analysis-task="${task.id}" onclick="triggerAiAnalysis('${task.id}')">主动分析</button>` : '';
    const detail = phase === 'analysis' && analysisDone ? `分析完成 <button class="report" onclick="openAiReport('${task.id}')">查看报告</button>${analysisAction}` : phase === 'analysis' && started ? `报告分析中...${analysisAction}` : state === 'success' ? '已完成' : state === 'failed' ? '失败' : phase === effectiveStage ? '执行中' : '未执行';
    return `<div class="phase ${state}"><b>${names[phase]}</b><span>${state === 'skipped' ? '已禁用' : state === 'pending' ? '未执行' : state === 'running' ? '执行中' : state === 'success' ? '成功' : '失败'}${phaseDuration(task, phase)}</span><small>${detail}</small></div>`;
  }).join('');
    const clearButton = key ? `<button class="clear-task" onclick="clearCurrentTask('${key}','${task.id}')">清除当前任务</button>` : '';
    const actions = `<div class="task-actions">${clearButton}${preReleaseButton(key)}</div>`;
    return `<div class="task-inline-head"><span>${task.status} · ${(phases.includes(task.stage) ? task.stage : task.status === 'failed' ? 'ab' : 'waiting')}</span>${task.pre_release ? '<span class="pre-release-tag">预发布</span>' : ''}</div><div class="phases">${cards}</div><div class="task-summary"><div class="task-summary-text">开始时间：${esc(formatTaskTime(task.started_at))} · 完成时间：${esc(formatTaskTime(task.finished_at))}<br>分支：${esc(task.branch)} · Commit：${esc(task.commit_sha || '-')}</div>${actions}</div>`;
}

async function loadTask() {
  /* Refresh every channel task so one selected task cannot hide other states. */
  await Promise.all(Object.keys(projectData).filter(key => projectData[key].task_id).map(key => loadTaskForKey(key)));
}

async function loadTaskForKey(key) {
  /* Poll and render the durable task belonging to one channel card. */
  const taskId = projectData[key].task_id;
  const response = await fetch('/api/tasks/' + taskId);
  if (!response.ok) return;
  const task = await response.json();
  if (task.id !== taskId) return;
  lastTask = task;
  const panel = document.querySelector('[data-channel-phase="' + key + '"]');
  if (panel) panel.innerHTML = taskHtml(task, key);
  const analysisRunning = task.status === 'failed' && task.logs.some(log => log.message === '__AB2_ANALYSIS_STARTED__') && !task.logs.some(log => log.stage === 'analysis' && log.message !== '__AB2_ANALYSIS_STARTED__');
  setChannelAction(key, analysisRunning || ['queued', 'running', 'cancel_requested'].includes(task.status));
}

async function loadSelectedTask() {
  /* Keep the selected task variable for report context while cards poll independently. */
  if (!selectedTask) return;
  const response = await fetch('/api/tasks/' + selectedTask);
  if (!response.ok) return;
  lastTask = await response.json();
   const panel = document.querySelector('[data-channel-phase="' + Object.keys(projectData).find(key => projectData[key].task_id === lastTask.id) + '"]');
   if (panel) panel.innerHTML = taskHtml(lastTask, Object.keys(projectData).find(key => projectData[key].task_id === lastTask.id) || '');
   const analysisRunning = lastTask.status === 'failed' && lastTask.logs.some(log => log.message === '__AB2_ANALYSIS_STARTED__') && !lastTask.logs.some(log => log.stage === 'analysis' && log.message !== '__AB2_ANALYSIS_STARTED__');
   Object.keys(projectData).forEach(key => { if (projectData[key].task_id === lastTask.id) setChannelAction(key, analysisRunning || ['queued', 'running', 'cancel_requested'].includes(lastTask.status)); });
}

async function openAiReport(taskId) {
  /* Open the durable HTML report generated for this task. */
  const popup = window.open('about:blank', 'ab2-ai-report', 'width=900,height=700');
  if (!popup) return;
  const result = await fetch('/api/tasks/' + taskId + '/report').then(response => response.json());
  if (result.url) popup.location.href = result.url;
}

document.querySelector('#refresh').onclick = loadAgents;
loadReleaseSubmitters();
loadAgents();
// Refresh live Agent and project membership independently from task polling.
setInterval(loadAgents, 5000);
setInterval(loadTask, 2000);
