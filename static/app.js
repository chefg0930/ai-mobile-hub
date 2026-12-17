const $ = (id) => document.getElementById(id);
const CLIENT_UI_VERSION = '20261217-7';

function updateNetBadge(health) {
  const el = $('netBadge');
  if (!el) return;
  const host = location.hostname;
  let lanHost = '';
  try {
    if (health?.lan_url) lanHost = new URL(health.lan_url).hostname;
  } catch (_) {}
  const isLan = host === '127.0.0.1' || host === 'localhost' || (lanHost && host === lanHost) || host.startsWith('192.168.') || host.startsWith('10.');
  el.textContent = isLan ? '局域网直连' : '云主机中转';
  el.className = `net-badge ${isLan ? 'lan' : 'pub'}`;
}

async function tryAutoSwitchToLan(health) {
  if (!health || health.auto_switch_lan === false || !health.lan_url) return false;
  let lanHost = '';
  try {
    lanHost = new URL(health.lan_url).hostname;
  } catch (_) {
    return false;
  }
  const curHost = location.hostname;
  if (!lanHost || curHost === '127.0.0.1' || curHost === 'localhost' || curHost === lanHost) {
    return false;
  }
  const target = health.lan_url.replace(/\/$/, '');
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 900);
  try {
    const res = await fetch(`${target}/api/health`, {
      mode: 'cors',
      cache: 'no-store',
      signal: ctrl.signal,
    });
    clearTimeout(timer);
    if (res.ok) {
      location.replace(`${target}/${location.hash || ''}`);
      return true;
    }
  } catch (_) {
    clearTimeout(timer);
  }
  return false;
}

async function checkUiVersionAndReload() {
  try {
    const res = await fetch('/api/health', { cache: 'no-store' });
    if (!res.ok) return false;
    const data = await res.json();
    updateNetBadge(data);
    if (await tryAutoSwitchToLan(data)) return true;
    if (data.ui_version && data.ui_version !== CLIENT_UI_VERSION) {
      location.reload();
      return true;
    }
  } catch (_) {}
  return false;
}

const state = {
  quota: null,
  settings: null,
  models: { antigravity: [], workbuddy: [] },
  tasks: [],
  currentTaskId: null,
  currentTask: null,
  currentExternal: null,
  currentTaskStatus: null,
  pendingRec: null,
  pollTimer: null,
  livePollTimer: null,
  syncTimer: null,
  lastRenderSig: '',
  resumeCommand: '',
  sidebarTree: null,
  activeTreeTab: 'antigravity',
  collapsedGroups: {},
  wbRecentExpanded: false,
  rates: [1.0, 1.25, 1.5, 2.0],
  rateIdx: 0,
};

const STATUS_LABELS = {
  pending_confirm: '待确认',
  running: '执行中...',
  waiting_input: '等待处理',
  completed: '已完成',
  failed: '失败',
};

async function copyTextReliable(text) {
  if (!text) return false;
  let copied = false;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      copied = true;
    }
  } catch (_) {}
  if (copied) return true;

  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.top = '0';
    ta.style.left = '0';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.removeAttribute('readonly');
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, text.length);
    copied = document.execCommand('copy');
    ta.remove();
  } catch (_) {}
  return copied;
}

function showToast(msg) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.remove('hidden');
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add('hidden'), 2600);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    credentials: 'include',
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  if (res.status === 401) {
    $('loginModal').classList.remove('hidden');
    throw new Error('UNAUTHORIZED');
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || data.message || `HTTP ${res.status}`);
  }
  return data;
}

async function login() {
  const pin = $('pinInput').value.trim();
  $('loginErr').classList.add('hidden');
  try {
    await api('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ pin }),
    });
    $('loginModal').classList.add('hidden');
    $('pinInput').value = '';
    await bootstrap();
  } catch (err) {
    $('loginErr').textContent = err.message === 'UNAUTHORIZED' ? '口令错误' : err.message;
    $('loginErr').classList.remove('hidden');
  }
}

function renderQuota(q) {
  state.quota = q;
  const wb = q.workbuddy || {};
  if (wb.status === 'ok') {
    $('wbQuotaVal').textContent = `${wb.remaining} Cr`;
    const uiTag = wb.last_ui_sync_at ? ' · UI已同步' : '';
    $('wbQuotaMeta').textContent = `基线 ${wb.baseline_balance} · 已扣 ${wb.consumed_since_calibration} · 每月${wb.reset_day}日重置${uiTag}`;
  } else if (wb.status === 'needs_calibration') {
    $('wbQuotaVal').textContent = '待校准';
    $('wbQuotaMeta').textContent = `点右上角「校准」填入余额（库内累计 ${wb.total_recorded_credits || 0} Cr）`;
  } else {
    $('wbQuotaVal').textContent = '未就绪';
    $('wbQuotaMeta').textContent = wb.db_error || '未检测到 WorkBuddy 本地数据库';
  }

  const agy = q.antigravity || {};
  $('agyQuotaTag').textContent = agy.status === 'ok' ? '实时' : (agy.status === 'needs_login' ? '待登录' : '离线');
  if (agy.status === 'ok') {
    $('agyQuotaVal').textContent = agy.headline || '可用';
    $('agyQuotaMeta').textContent = agy.summary || '已同步官方实时额度';
  } else if (agy.status === 'needs_login') {
    $('agyQuotaVal').textContent = '待登录';
    $('agyQuotaMeta').textContent = agy.summary || '需在电脑终端运行 agy 登录一次';
  } else {
    $('agyQuotaVal').textContent = '未就绪';
    $('agyQuotaMeta').textContent = agy.summary || '等待 agy CLI 就绪';
  }
}

function getSelectedWorkspaceInfo() {
  const sel = $('workspaceSelect');
  const opt = sel.options[sel.selectedIndex];
  return {
    path: sel.value,
    project_id: opt?.dataset?.projectId || null,
    engine: opt?.dataset?.engine || 'workbuddy',
    group_id: opt?.dataset?.groupId || '',
  };
}

function populateModelSelect(selectEl, engine, selectedModel = '') {
  if (!selectEl) return;
  const list = (state.models && state.models[engine]) || [{ id: '', label: '默认模型（自动）' }];
  selectEl.innerHTML = '';
  for (const m of list) {
    const opt = document.createElement('option');
    opt.value = m.id || '';
    opt.textContent = m.label || m.id || '默认模型（自动）';
    selectEl.appendChild(opt);
  }
  if (selectedModel && !list.some((m) => (m.id || '') === selectedModel)) {
    const extra = document.createElement('option');
    extra.value = selectedModel;
    extra.textContent = selectedModel;
    selectEl.appendChild(extra);
  }
  selectEl.value = selectedModel || '';
  selectEl.dataset.engine = engine;
}

function renderWorkspaces(settings) {
  if (settings.models) {
    state.models = settings.models;
  }
  const sel = $('workspaceSelect');
  const prev = sel.value;
  sel.innerHTML = '';
  const groups = settings.workspace_groups || [];
  if (groups.length) {
    for (const grp of groups) {
      const og = document.createElement('optgroup');
      og.label = grp.group;
      for (const item of grp.items || []) {
        const opt = document.createElement('option');
        opt.value = item.path;
        opt.textContent = `${item.name} · ${item.path}`;
        if (item.project_id) opt.dataset.projectId = item.project_id;
        if (item.engine) opt.dataset.engine = item.engine;
        if (item.id) opt.dataset.groupId = item.id;
        og.appendChild(opt);
      }
      if (og.children.length) sel.appendChild(og);
    }
  } else {
    for (const ws of settings.workspaces || []) {
      const opt = document.createElement('option');
      opt.value = ws.path;
      opt.textContent = `${ws.name} (${ws.path})`;
      sel.appendChild(opt);
    }
  }
  if (prev) sel.value = prev;
  const wsInfo = getSelectedWorkspaceInfo();
  populateModelSelect($('composerModelSelect'), wsInfo.engine, $('composerModelSelect').dataset.engine === wsInfo.engine ? $('composerModelSelect').value : '');
}

function fmtTokens(n) {
  if (!n || n <= 0) return '0';
  if (n >= 10000) return `${(n / 1000).toFixed(1)}k`;
  return String(n);
}

function formatRelativeTime(ts) {
  if (!ts) return '';
  const diff = Math.max(0, Math.floor(Date.now() / 1000) - ts);
  if (diff < 60) return '刚刚';
  if (diff < 3600) return `${Math.floor(diff / 60)}分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}小时前`;
  if (diff < 86400 * 10) return `${Math.floor(diff / 86400)}天前`;
  const d = new Date(ts * 1000);
  return `${d.getMonth() + 1}月${d.getDate()}日`;
}

function selectWorkspaceByPath(targetPath) {
  if (!targetPath) return;
  const sel = $('workspaceSelect');
  const norm = targetPath.replace(/\//g, '\\').toLowerCase();
  for (const opt of sel.options) {
    if (opt.value.replace(/\//g, '\\').toLowerCase() === norm) {
      sel.value = opt.value;
      break;
    }
  }
  $('taskPromptInput').focus();
  showToast('已切换工作目录，请输入新任务');
}

function makeTreeSessionRow(item, indent = true) {
  const row = document.createElement('div');
  row.className = 'tree-item';
  if (!indent) row.style.paddingLeft = '8px';
  const tagHtml = item.tag ? `<span class="tree-local-tag">${escapeHtml(item.tag)}</span>` : '';
  const dotHtml = item.status === 'running' ? '<span class="pulse-dot"></span>' : '';
  row.innerHTML = `
    <span class="tree-item-title">${escapeHtml(item.title)}</span>
    <span class="tree-item-right">${dotHtml}${tagHtml}<span class="tree-time">${formatRelativeTime(item.updated_at)}</span></span>
  `;
  row.onclick = () => openExternalSession(item.engine, item.id, { hideHistory: item.status !== 'running' });
  return row;
}

function makeTreeGroupNode(groupKey, iconText, name, path, sessions) {
  const wrap = document.createElement('div');
  wrap.className = 'tree-group';

  const head = document.createElement('div');
  head.className = 'tree-group-head';
  head.innerHTML = `
    <div class="tree-group-left">
      <span class="tree-group-icon">${iconText}</span>
      <span class="tree-group-name">${escapeHtml(name)}</span>
    </div>
  `;
  if (path) {
    const addBtn = document.createElement('button');
    addBtn.className = 'tree-add-btn';
    addBtn.textContent = '＋';
    addBtn.title = `选择目录：${path}`;
    addBtn.onclick = (e) => {
      e.stopPropagation();
      selectWorkspaceByPath(path);
    };
    head.appendChild(addBtn);
  }

  const list = document.createElement('div');
  const isCollapsed = Boolean(state.collapsedGroups[groupKey]);
  list.className = `tree-items ${isCollapsed ? 'collapsed' : ''}`;
  for (const s of sessions || []) {
    list.appendChild(makeTreeSessionRow(s, true));
  }

  head.onclick = () => {
    state.collapsedGroups[groupKey] = !state.collapsedGroups[groupKey];
    list.classList.toggle('collapsed', state.collapsedGroups[groupKey]);
  };

  wrap.appendChild(head);
  wrap.appendChild(list);
  return wrap;
}

function renderSidebarTree() {
  const body = $('sidebarTreeBody');
  const tree = state.sidebarTree;
  if (!tree) {
    body.innerHTML = '<div class="live-empty">正在同步项目与分组...</div>';
    return;
  }

  $('tabAgyBtn').classList.toggle('active', state.activeTreeTab === 'antigravity');
  $('tabWbBtn').classList.toggle('active', state.activeTreeTab === 'workbuddy');
  body.innerHTML = '';

  if (state.activeTreeTab === 'antigravity') {
    const agy = tree.antigravity || {};
    const projects = agy.projects || [];
    const standalone = agy.standalone || [];

    const lbl = document.createElement('div');
    lbl.className = 'tree-section-label';
    lbl.textContent = '项目列表';
    body.appendChild(lbl);

    if (!projects.length) {
      const empty = document.createElement('div');
      empty.className = 'live-empty';
      empty.textContent = '暂无 Antigravity 项目任务';
      body.appendChild(empty);
    } else {
      for (const p of projects) {
        body.appendChild(makeTreeGroupNode(`agy:${p.id}`, '📁', p.name, p.path, p.sessions));
      }
    }

    if (standalone.length) {
      const slbl = document.createElement('div');
      slbl.className = 'tree-section-label';
      slbl.textContent = '会话列表';
      body.appendChild(slbl);
      for (const s of standalone) {
        body.appendChild(makeTreeSessionRow(s, false));
      }
    }
  } else {
    const wb = tree.workbuddy || {};
    const recent = wb.recent || [];
    const groups = wb.groups || [];

    const rlbl = document.createElement('div');
    rlbl.className = 'tree-section-label';
    rlbl.textContent = '最近';
    body.appendChild(rlbl);

    if (!recent.length) {
      const empty = document.createElement('div');
      empty.className = 'live-empty';
      empty.textContent = '暂无最近任务';
      body.appendChild(empty);
    } else {
      const showLimit = state.wbRecentExpanded ? recent.length : 5;
      for (const s of recent.slice(0, showLimit)) {
        body.appendChild(makeTreeSessionRow(s, false));
      }
      if (recent.length > 5) {
        const moreBtn = document.createElement('button');
        moreBtn.className = 'tree-more-btn';
        moreBtn.textContent = state.wbRecentExpanded
          ? '收起'
          : `查看更多 (${recent.length - 5})`;
        moreBtn.onclick = () => {
          state.wbRecentExpanded = !state.wbRecentExpanded;
          renderSidebarTree();
        };
        body.appendChild(moreBtn);
      }
    }

    const glbl = document.createElement('div');
    glbl.className = 'tree-section-label';
    glbl.textContent = '分组';
    body.appendChild(glbl);

    const iconMap = { folder: '📁', project: '🔗', automation: '⏰' };
    for (const g of groups) {
      const icon = iconMap[g.kind] || '📁';
      body.appendChild(makeTreeGroupNode(`wb:${g.id}`, icon, g.name, g.path, g.sessions));
    }
  }
}

async function refreshSidebarTree() {
  try {
    const data = await api('/api/sidebar-tree');
    state.sidebarTree = data;
    renderSidebarTree();
  } catch (err) {
    if (err.message !== 'UNAUTHORIZED') {
      $('sidebarTreeBody').innerHTML = `<div class="live-empty">同步失败：${escapeHtml(err.message)}</div>`;
    }
  }
}

function formatTime(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

function renderLiveTasks(data) {
  const tasks = data.tasks || [];
  const dr = data.desktop_running || {};
  $('liveCount').textContent = String(tasks.length);

  const dotWb = $('dotWb');
  dotWb.textContent = dr.workbuddy ? '● WB 在线' : '○ WB 未开';
  dotWb.className = `dot-pill ${dr.workbuddy ? 'online' : ''}`;

  const dotAgy = $('dotAgy');
  dotAgy.textContent = dr.antigravity ? '● AGY 在线' : '○ AGY 未开';
  dotAgy.className = `dot-pill ${dr.antigravity ? 'online' : ''}`;

  const box = $('liveList');
  if (!tasks.length) {
    box.innerHTML = '<div class="live-empty">当前两个软件均空闲，暂无运行中任务</div>';
    return;
  }
  const srcLabels = { mobile: '手机', desktop: '电脑桌面', automation: '定时任务' };
  box.innerHTML = '';
  for (const item of tasks) {
    const row = document.createElement('div');
    const canOpen = Boolean(item.hub_task_id || item.session_id);
    row.className = `live-item ${canOpen ? 'clickable' : ''}`;
    const engLabel = item.engine === 'workbuddy' ? 'WorkBuddy' : 'Antigravity';
    const engCls = item.engine === 'workbuddy' ? 'wb' : 'agy';
    const srcText = srcLabels[item.source] || item.source;
    const dotCls = item.status === 'waiting_input' ? 'pulse-dot waiting' : 'pulse-dot';
    row.innerHTML = `
      <div class="live-item-main">
        <div class="live-item-top">
          <span class="engine-badge ${engCls}">${engLabel}</span>
          <span class="source-tag">${srcText}</span>
          <span class="live-item-sub">${escapeHtml(item.workspace || '')}</span>
        </div>
        <div class="live-item-title">${escapeHtml(item.title)}</div>
      </div>
      <span class="${dotCls}"></span>
    `;
    if (item.hub_task_id) {
      row.onclick = () => openTask(item.hub_task_id);
    } else if (item.session_id) {
      row.onclick = () => openExternalSession(item.engine, item.session_id);
    }
    box.appendChild(row);
  }
}

async function refreshLiveTasks() {
  if ((!isDesktopLayout() && (state.currentTaskId || state.currentExternal)) || document.hidden) return;
  try {
    const data = await api('/api/live-tasks');
    renderLiveTasks(data);
  } catch (err) {
    if (err.message === 'UNAUTHORIZED') {
      clearTimeout(state.livePollTimer);
    }
  }
}

function scheduleLivePoll() {
  clearTimeout(state.livePollTimer);
  if ((!isDesktopLayout() && (state.currentTaskId || state.currentExternal)) || document.hidden) return;
  state.livePollTimer = setTimeout(async () => {
    await refreshLiveTasks();
    scheduleLivePoll();
  }, 5000);
}

function isDesktopLayout() {
  return window.innerWidth >= 960;
}

function setDetailEmpty(isEmpty) {
  $('detailEmptyHint').classList.toggle('hidden', !isEmpty);
  $('detailBody').classList.toggle('hidden', isEmpty);
}

function updateResumeButton(engine, sessionId, workspace = '') {
  const copyBtn = $('copyResumeBtn');
  const openBtn = $('openPcTermBtn');
  const handoffBtn = $('copyHandoffBtn');
  handoffBtn.classList.remove('hidden');
  if (!sessionId) {
    state.resumeCommand = '';
    state.resumeMeta = null;
    copyBtn.classList.add('hidden');
    openBtn.classList.add('hidden');
    return;
  }
  state.resumeMeta = { engine, sessionId, workspace };
  const cbCmd = state.settings?.codebuddy_cmd || 'codebuddy';
  state.resumeCommand = engine === 'workbuddy'
    ? `& "${cbCmd}" --resume ${sessionId}`
    : `agy --resume ${sessionId}`;
  copyBtn.classList.remove('hidden');
  openBtn.classList.remove('hidden');
}

function scheduleCrossSync() {
  clearTimeout(state.syncTimer);
  if (document.hidden) return;
  state.syncTimer = setTimeout(async () => {
    try {
      if (isDesktopLayout()) {
        const [t] = await Promise.all([
          api('/api/tasks'),
          refreshLiveTasks(),
        ]);
        renderTasks(t.tasks || []);
      }
      if (state.currentTaskId) {
        await loadTaskDetail(true);
      } else if (state.currentExternal) {
        await loadExternalDetail(true);
      }
    } catch (_) {
    } finally {
      scheduleCrossSync();
    }
  }, 3000);
}

function renderTasks(tasks) {
  state.tasks = tasks;
  $('taskCount').textContent = String(tasks.length);
  const box = $('taskList');
  if (!tasks.length) {
    box.innerHTML = '<div class="card" style="color:var(--muted);text-align:center;">暂无任务，上方输入指令即可开始</div>';
    return;
  }
  box.innerHTML = '';
  for (const t of tasks) {
    const el = document.createElement('div');
    el.className = `task-item ${state.currentTaskId === t.id ? 'active' : ''}`;
    const engLabel = t.engine === 'workbuddy' ? 'WorkBuddy' : 'Antigravity';
    const engCls = t.engine === 'workbuddy' ? 'wb' : 'agy';
    const stLabel = STATUS_LABELS[t.status] || t.status;
    el.innerHTML = `
      <div class="task-top">
        <span class="engine-badge ${engCls}">${engLabel}</span>
        <span class="status-pill status-${t.status}">${stLabel}</span>
      </div>
      <div class="task-title">${escapeHtml(t.title)}</div>
      <div class="task-preview">${escapeHtml(t.last_message || t.error_message || '')}</div>
      <div class="quota-meta" style="margin-top:6px;">${formatTime(t.updated_at)} · ${escapeHtml(t.workspace)}${t.model ? ' · 模型: ' + escapeHtml(t.model) : ''}</div>
    `;
    el.onclick = () => openTask(t.id);
    box.appendChild(el);
  }
}

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

async function analyzeAndRecommend() {
  const prompt = $('taskPromptInput').value.trim();
  if (!prompt) {
    showToast('请先输入任务内容');
    return;
  }
  const btn = $('recommendBtn');
  btn.disabled = true;
  btn.textContent = '正在分析双端额度（约 5-10 秒）...';
  try {
    const wsInfo = getSelectedWorkspaceInfo();
    const rec = await api('/api/recommend', {
      method: 'POST',
      body: JSON.stringify({
        prompt,
        workspace: wsInfo.path,
      }),
    });
    state.pendingRec = {
      prompt,
      workspace: wsInfo.path,
      project_id: wsInfo.project_id,
      ...rec,
    };
    const recName = rec.recommended === 'workbuddy' ? 'WorkBuddy' : 'Antigravity';
    const altName = rec.recommended === 'workbuddy' ? 'Antigravity' : 'WorkBuddy';
    $('recSourceBadge').textContent = rec.source === 'flash_lite' ? 'flash_lite 智能推荐' : '本地规则推荐';
    $('recHeadline').textContent = `建议优先使用 ${recName}`;
    $('recReason').textContent = rec.reason;
    $('recQuotaCompare').textContent = rec.quota_compare || '';
    $('confirmRecBtn').textContent = `确认派发给 ${recName}`;
    $('switchRecBtn').textContent = `改用 ${altName}`;
    const presetModel = $('composerModelSelect').dataset.engine === rec.recommended ? $('composerModelSelect').value : '';
    populateModelSelect($('recModelSelect'), rec.recommended, presetModel);
    $('recommendBox').classList.remove('hidden');
    showToast(`推荐完成：建议优先使用 ${recName}`);
  } catch (err) {
    if (err.message !== 'UNAUTHORIZED') showToast(`分析失败：${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = '✨ 分析额度并推荐软件';
  }
}

async function dispatchTask(engine, prompt, workspace, recommendation = null, projectId = null, model = '') {
  try {
    const res = await api('/api/tasks', {
      method: 'POST',
      body: JSON.stringify({ engine, prompt, workspace, project_id: projectId, model, recommendation }),
    });
    $('recommendBox').classList.add('hidden');
    $('taskPromptInput').value = '';
    state.pendingRec = null;
    await refreshHome();
    openTask(res.task.id);
  } catch (err) {
    if (err.message !== 'UNAUTHORIZED') showToast(`派发失败：${err.message}`);
  }
}

function renderTelemetry(info) {
  const card = $('telemetryCard');
  if (!info) {
    card.classList.add('hidden');
    return;
  }
  card.classList.remove('hidden');
  $('telemetryActivity').textContent = info.current_activity || '运行状态同步中';
  $('telemetryModel').textContent = info.model || '默认模型';
  const ctx = info.context || {};
  const used = ctx.used || 0;
  const max = ctx.max || 0;
  const pct = ctx.pct || 0;
  $('telemetryCtxText').textContent = max > 0
    ? `${fmtTokens(used)} / ${fmtTokens(max)} (${pct}%)`
    : `${fmtTokens(used)}`;
  const bar = $('telemetryCtxBar');
  bar.style.width = `${Math.min(100, pct)}%`;
  bar.className = `ctx-bar-fill ${pct >= 90 ? 'danger' : (pct >= 75 ? 'warn' : '')}`;
}

async function openTask(taskId) {
  if (!isDesktopLayout()) clearTimeout(state.livePollTimer);
  state.currentExternal = null;
  state.currentTaskId = taskId;
  state.lastRenderSig = '';
  location.hash = `#task/${taskId}`;
  setDetailEmpty(false);
  if (!isDesktopLayout()) $('homeView').classList.add('hidden');
  $('detailView').classList.remove('hidden');
  $('replyInput').placeholder = '继续追问或补充指示...';
  renderTasks(state.tasks);
  await loadTaskDetail();
}

async function openExternalSession(engine, sessionId, options = {}) {
  if (!isDesktopLayout()) clearTimeout(state.livePollTimer);
  state.currentTaskId = null;
  state.lastRenderSig = '';
  state.currentExternal = {
    engine,
    session_id: sessionId,
    hideHistory: Boolean(options.hideHistory),
  };
  location.hash = `#ext/${engine}/${sessionId}`;
  setDetailEmpty(false);
  if (!isDesktopLayout()) $('homeView').classList.add('hidden');
  $('detailView').classList.remove('hidden');
  $('replyInput').placeholder = '接着这个任务继续提新需求...';
  renderTasks(state.tasks);
  await loadExternalDetail();
  if (state.currentExternal.hideHistory) {
    $('replyInput').focus();
  }
}

async function loadExternalDetail(silent = false) {
  if (!state.currentExternal) return;
  const { engine, session_id, hideHistory } = state.currentExternal;
  try {
    const data = await api(`/api/external-sessions/${engine}/${encodeURIComponent(session_id)}`);
    const s = data.session;
    const msgs = s.messages || [];
    const lastMsg = msgs[msgs.length - 1];
    const sig = `ext|${s.engine}|${s.session_id}|${s.status}|${msgs.length}|${lastMsg ? lastMsg.id + ':' + String(lastMsg.content || '').length : ''}|${s.current_activity || ''}`;
    if (silent && sig === state.lastRenderSig) {
      return;
    }
    state.lastRenderSig = sig;
    state.currentTask = null;
    state.currentExternal = { ...state.currentExternal, session: s };
    $('detailTitle').textContent = s.title;
    $('detailWorkspace').textContent = `${s.workspace || '本地工作区'} · ${formatTime(s.updated_at)}`;
    const engBadge = $('detailEngineBadge');
    engBadge.textContent = s.engine === 'workbuddy' ? 'WorkBuddy' : 'Antigravity';
    engBadge.className = `engine-badge ${s.engine === 'workbuddy' ? 'wb' : 'agy'}`;
    const stBadge = $('detailStatusBadge');
    stBadge.textContent = STATUS_LABELS[s.status] || s.status;
    stBadge.className = `status-pill status-${s.status}`;
    updateResumeButton(s.engine, s.resume_session_id || s.session_id, s.workspace || '');
    if (!silent) {
      populateModelSelect($('detailModelSelect'), s.engine, s.has_mobile_sync ? (s.model || '') : '');
    }
    renderTelemetry(s);

    const list = $('messageList');
    list.innerHTML = '';
    const shouldFold = hideHistory && s.status !== 'running' && !s.hub_task_id && !s.has_mobile_sync && !msgs.some((m) => m.synced_from_mobile);
    if (shouldFold) {
      const foldCard = document.createElement('div');
      foldCard.className = 'card';
      foldCard.style.color = 'var(--muted)';
      foldCard.innerHTML = '<div>已关联原任务上下文，直接在下方输入新需求即可继续执行。</div>';
      if (msgs.length) {
        const expBtn = document.createElement('button');
        expBtn.className = 'btn ghost sm';
        expBtn.style.marginTop = '8px';
        expBtn.textContent = `👁 查看历史对话 (${msgs.length})`;
        expBtn.onclick = () => {
          state.currentExternal.hideHistory = false;
          state.lastRenderSig = '';
          loadExternalDetail(false);
        };
        foldCard.appendChild(expBtn);
      }
      list.appendChild(foldCard);
    } else {
      if (!msgs.length) {
        list.innerHTML = '<div class="card" style="color:var(--muted);">暂无本地对话正文缓存，可在下方直接接着提新需求。</div>';
      }
      for (const m of msgs) {
        const div = document.createElement('div');
        div.className = `msg-bubble ${m.role}`;
        const roleText = m.role === 'user' ? '我' : (s.engine === 'workbuddy' ? 'WorkBuddy' : 'Antigravity');
        const syncTag = m.synced_from_mobile ? ' · 📱已同步' : '';
        div.innerHTML = `<div class="msg-role">${roleText} · ${formatTime(m.created_at)}${syncTag}</div><div>${escapeHtml(m.content)}</div>`;
        if (m.role === 'assistant') {
          const bar = document.createElement('div');
          bar.className = 'msg-tts-bar';
          const btnSum = document.createElement('button');
          btnSum.className = 'btn secondary sm';
          btnSum.textContent = '🔊 朗读摘要';
          btnSum.onclick = () => playExternalAudio(s.engine, s.session_id, m.id, 'summary', `${s.title} · 摘要`);
          const btnFull = document.createElement('button');
          btnFull.className = 'btn ghost sm';
          btnFull.textContent = '📄 朗读全文';
          btnFull.onclick = () => playExternalAudio(s.engine, s.session_id, m.id, 'full', `${s.title} · 全文`);
          bar.appendChild(btnSum);
          bar.appendChild(btnFull);
          div.appendChild(bar);
        }
        list.appendChild(div);
      }
    }

    if (s.status === 'running') {
      schedulePoll();
    } else {
      clearTimeout(state.pollTimer);
    }
  } catch (err) {
    if (err.message !== 'UNAUTHORIZED') showToast(`加载会话失败：${err.message}`);
  }
}

async function loadTaskDetail(silent = false) {
  if (!state.currentTaskId) return;
  try {
    const data = await api(`/api/tasks/${state.currentTaskId}`);
    const t = data.task;
    const msgs = t.messages || [];
    const lastMsg = msgs[msgs.length - 1];
    const sig = `${t.id}|${t.status}|${t.model || ''}|${msgs.length}|${lastMsg ? lastMsg.id + ':' + lastMsg.content.length : ''}|${t.external_session_id || ''}|${t.live_info?.current_activity || ''}`;
    if (silent && sig === state.lastRenderSig) {
      return;
    }
    state.lastRenderSig = sig;
    state.currentTask = t;

    $('detailTitle').textContent = t.title;
    $('detailWorkspace').textContent = `${t.workspace} · ${formatTime(t.updated_at)}`;
    const engBadge = $('detailEngineBadge');
    engBadge.textContent = t.engine === 'workbuddy' ? 'WorkBuddy' : 'Antigravity';
    engBadge.className = `engine-badge ${t.engine === 'workbuddy' ? 'wb' : 'agy'}`;
    const stBadge = $('detailStatusBadge');
    stBadge.textContent = STATUS_LABELS[t.status] || t.status;
    stBadge.className = `status-pill status-${t.status}`;
    updateResumeButton(t.engine, t.external_session_id || t.origin_session_id, t.workspace);
    populateModelSelect($('detailModelSelect'), t.engine, t.model || '');
    renderTelemetry(t.live_info || null);

    const list = $('messageList');
    list.innerHTML = '';
    for (const m of msgs) {
      const div = document.createElement('div');
      div.className = `msg-bubble ${m.role}`;
      const roleText = m.role === 'user' ? '我' : (t.engine === 'workbuddy' ? 'WorkBuddy' : 'Antigravity');
      div.innerHTML = `<div class="msg-role">${roleText} · ${formatTime(m.created_at)}</div><div>${escapeHtml(m.content)}</div>`;
      if (m.role === 'assistant') {
        const bar = document.createElement('div');
        bar.className = 'msg-tts-bar';
        const btnSum = document.createElement('button');
        btnSum.className = 'btn secondary sm';
        btnSum.textContent = '🔊 朗读摘要';
        btnSum.onclick = () => playMessageAudio(m.id, 'summary', `${t.title} · 摘要`);
        const btnFull = document.createElement('button');
        btnFull.className = 'btn ghost sm';
        btnFull.textContent = '📄 朗读全文';
        btnFull.onclick = () => playMessageAudio(m.id, 'full', `${t.title} · 全文`);
        bar.appendChild(btnSum);
        bar.appendChild(btnFull);
        div.appendChild(bar);
      }
      list.appendChild(div);
    }

    const wasRunning = state.currentTaskStatus === 'running';
    state.currentTaskStatus = t.status;
    if (t.status === 'running') {
      schedulePoll();
    } else {
      clearTimeout(state.pollTimer);
      if (wasRunning) {
        refreshQuotaOnly(true).catch(() => {});
      }
    }
  } catch (err) {
    if (err.message !== 'UNAUTHORIZED') showToast(`加载任务失败：${err.message}`);
  }
}

function schedulePoll() {
  clearTimeout(state.pollTimer);
  state.pollTimer = setTimeout(async () => {
    if (state.currentTaskId) {
      await loadTaskDetail();
    } else if (state.currentExternal) {
      await loadExternalDetail();
    }
  }, 2500);
}

async function sendReply() {
  const prompt = $('replyInput').value.trim();
  if (!prompt) return;
  const btn = $('sendReplyBtn');
  btn.disabled = true;
  try {
    const selectedModel = $('detailModelSelect').value || '';
    if (state.currentExternal) {
      const { engine, session_id, session } = state.currentExternal;
      const res = await api(`/api/external-sessions/${engine}/${encodeURIComponent(session_id)}/continue`, {
        method: 'POST',
        body: JSON.stringify({
          prompt,
          workspace: session?.workspace || '',
          title: session?.title || '',
          project_id: session?.project_id || null,
          model: selectedModel,
        }),
      });
      $('replyInput').value = '';
      await openTask(res.task.id);
      return;
    }
    if (!state.currentTaskId) return;
    await api(`/api/tasks/${state.currentTaskId}/reply`, {
      method: 'POST',
      body: JSON.stringify({ prompt, model: selectedModel }),
    });
    $('replyInput').value = '';
    await loadTaskDetail();
  } catch (err) {
    if (err.message !== 'UNAUTHORIZED') showToast(`发送失败：${err.message}`);
  } finally {
    btn.disabled = false;
  }
}

function playExternalAudio(engine, sessionId, msgId, mode, title) {
  const dock = $('audioDock');
  const audio = $('audioEl');
  dock.classList.remove('hidden');
  $('audioTitle').textContent = `正在生成语音：${title}...`;
  const url = `/api/external-sessions/${engine}/${encodeURIComponent(sessionId)}/tts?msg_id=${encodeURIComponent(msgId)}&mode=${mode}&t=${Date.now()}`;
  audio.src = url;
  audio.playbackRate = state.rates[state.rateIdx];
  audio.play().then(() => {
    $('audioTitle').textContent = title;
    $('audioPlayBtn').textContent = '⏸';
    if ('mediaSession' in navigator) {
      navigator.mediaSession.metadata = new MediaMetadata({
        title,
        artist: 'AI Mobile Hub',
        album: mode === 'summary' ? '口语摘要' : '完整回复',
      });
    }
  }).catch((err) => {
    showToast(`音频播放失败：${err.message}`);
  });
}

function playMessageAudio(messageId, mode, title) {
  const dock = $('audioDock');
  const audio = $('audioEl');
  dock.classList.remove('hidden');
  $('audioTitle').textContent = `正在生成语音：${title}...`;
  const url = `/api/messages/${messageId}/tts?mode=${mode}&t=${Date.now()}`;
  audio.src = url;
  audio.playbackRate = state.rates[state.rateIdx];
  audio.play().then(() => {
    $('audioTitle').textContent = title;
    $('audioPlayBtn').textContent = '⏸';
    if ('mediaSession' in navigator) {
      navigator.mediaSession.metadata = new MediaMetadata({
        title,
        artist: 'AI Mobile Hub',
        album: mode === 'summary' ? '口语摘要' : '完整回复',
      });
    }
  }).catch((err) => {
    showToast(`音频播放失败：${err.message}`);
  });
}

function fmtSec(sec) {
  if (!Number.isFinite(sec)) return '00:00';
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

async function refreshQuotaOnly(force = false) {
  const q = await api(force ? '/api/quota?refresh=1' : '/api/quota');
  renderQuota(q);
}

async function refreshHome(forceQuota = false) {
  const livePromise = refreshLiveTasks();
  const treePromise = refreshSidebarTree();
  const tasksPromise = api('/api/tasks').then((t) => renderTasks(t.tasks || []));
  const quotaPromise = refreshQuotaOnly(forceQuota).catch(() => {});
  await Promise.all([livePromise, treePromise, tasksPromise, quotaPromise]);
}

async function bootstrap() {
  try {
    if (await checkUiVersionAndReload()) return;
    const [settings, t] = await Promise.all([
      api('/api/settings'),
      api('/api/tasks'),
    ]);
    state.settings = settings;
    renderWorkspaces(settings);
    renderTasks(t.tasks || []);
    refreshSidebarTree();
    refreshLiveTasks().then(() => scheduleLivePoll());
    refreshQuotaOnly(false).catch(() => {});
    if (location.hash.startsWith('#task/')) {
      const id = location.hash.slice(6);
      if (id) await openTask(id);
    } else if (location.hash.startsWith('#ext/')) {
      const parts = location.hash.slice(5).split('/');
      if (parts.length >= 2) await openExternalSession(parts[0], decodeURIComponent(parts.slice(1).join('/')));
    } else if (isDesktopLayout()) {
      if ((t.tasks || []).length) {
        await openTask(t.tasks[0].id);
      } else {
        setDetailEmpty(true);
      }
    }
    scheduleCrossSync();
  } catch (err) {
    if (err.message !== 'UNAUTHORIZED') {
      showToast(`初始化失败：${err.message}`);
    }
  }
}

function bindEvents() {
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/static/sw.js').catch(() => {});
  }

  $('loginBtn').onclick = login;
  $('pinInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') login(); });
  $('refreshBtn').onclick = () => {
    checkUiVersionAndReload().then((reloading) => {
      if (reloading) return;
      if (state.currentTaskId) loadTaskDetail();
      else if (state.currentExternal) loadExternalDetail();
      refreshHome(true).then(() => showToast('已刷新')).catch(() => {});
    });
  };
  $('tabAgyBtn').onclick = () => {
    state.activeTreeTab = 'antigravity';
    renderSidebarTree();
  };
  $('tabWbBtn').onclick = () => {
    state.activeTreeTab = 'workbuddy';
    renderSidebarTree();
  };

  $('workspaceSelect').onchange = () => {
    const wsInfo = getSelectedWorkspaceInfo();
    populateModelSelect($('composerModelSelect'), wsInfo.engine, '');
  };
  $('detailModelSelect').onchange = async () => {
    if (!state.currentTaskId) return;
    try {
      await api(`/api/tasks/${state.currentTaskId}/model`, {
        method: 'PUT',
        body: JSON.stringify({ model: $('detailModelSelect').value || '' }),
      });
      showToast('已切换本任务模型');
    } catch (err) {
      showToast(`切换失败：${err.message}`);
    }
  };

  $('recommendBtn').onclick = analyzeAndRecommend;
  $('closeRecBtn').onclick = () => $('recommendBox').classList.add('hidden');
  $('recommendBox').onclick = (e) => {
    if (e.target === $('recommendBox')) $('recommendBox').classList.add('hidden');
  };
  $('confirmRecBtn').onclick = () => {
    if (!state.pendingRec) return;
    dispatchTask(
      state.pendingRec.recommended,
      state.pendingRec.prompt,
      state.pendingRec.workspace,
      state.pendingRec,
      state.pendingRec.project_id || null,
      $('recModelSelect').value || '',
    );
  };
  $('switchRecBtn').onclick = () => {
    if (!state.pendingRec) return;
    const alt = state.pendingRec.recommended === 'workbuddy' ? 'antigravity' : 'workbuddy';
    dispatchTask(
      alt,
      state.pendingRec.prompt,
      state.pendingRec.workspace,
      state.pendingRec,
      state.pendingRec.project_id || null,
      '',
    );
  };
  $('directWbBtn').onclick = () => {
    const p = $('taskPromptInput').value.trim();
    if (!p) return showToast('请先输入任务内容');
    const wsInfo = getSelectedWorkspaceInfo();
    const model = $('composerModelSelect').dataset.engine === 'workbuddy' ? ($('composerModelSelect').value || '') : '';
    dispatchTask('workbuddy', p, wsInfo.path, null, wsInfo.project_id, model);
  };
  $('directAgyBtn').onclick = () => {
    const p = $('taskPromptInput').value.trim();
    if (!p) return showToast('请先输入任务内容');
    const wsInfo = getSelectedWorkspaceInfo();
    const model = $('composerModelSelect').dataset.engine === 'antigravity' ? ($('composerModelSelect').value || '') : '';
    dispatchTask('antigravity', p, wsInfo.path, null, wsInfo.project_id, model);
  };

  $('backHomeBtn').onclick = () => {
    clearTimeout(state.pollTimer);
    state.currentTaskId = null;
    state.currentExternal = null;
    location.hash = '';
    $('detailView').classList.add('hidden');
    $('homeView').classList.remove('hidden');
    refreshHome().then(() => {
      scheduleLivePoll();
    });
  };
  $('openPcTermBtn').onclick = async () => {
    if (!state.resumeMeta) return;
    try {
      await api('/api/open-pc-terminal', {
        method: 'POST',
        body: JSON.stringify({
          engine: state.resumeMeta.engine,
          session_id: state.resumeMeta.sessionId,
          workspace: state.resumeMeta.workspace || '',
        }),
      });
      showToast('已在 PC 桌面打开终端续聊窗口');
    } catch (err) {
      showToast(`打开失败：${err.message}`);
    }
  };
  $('copyHandoffBtn').onclick = async () => {
    let text = '';
    if (state.currentTaskId && state.currentTask) {
      const t = state.currentTask;
      const engLabel = t.engine === 'workbuddy' ? 'WorkBuddy' : 'Antigravity';
      const msgs = (t.messages || []).slice(-8);
      if (msgs.length) {
        const parts = msgs.map((m) => `【${m.role === 'user' ? '我' : engLabel}】\n${m.content}`);
        text = `接续我在手机端处理的任务：${t.title}\n工作目录：${t.workspace || ''}\n\n--- 最近对话同步 ---\n${parts.join('\n\n')}\n\n---\n请基于以上手机端已同步的对话记录继续处理后续需求。`;
      } else {
        const res = await api(`/api/tasks/${state.currentTaskId}/handoff`).catch((err) => {
          showToast(`获取上下文失败：${err.message}`);
          return null;
        });
        if (!res) return;
        text = res.handoff_text || '';
      }
    } else if (state.currentExternal?.session) {
      const s = state.currentExternal.session;
      const msgs = (s.messages || []).slice(-8);
      if (msgs.length) {
        const engLabel = s.engine === 'workbuddy' ? 'WorkBuddy' : 'Antigravity';
        const parts = msgs.map((m) => `【${m.role === 'user' ? '我' : engLabel}】\n${m.content}`);
        text = `接续任务：${s.title}\n工作目录：${s.workspace || ''}\n\n--- 最近对话同步 ---\n${parts.join('\n\n')}\n\n---\n请基于以上已同步的对话记录继续处理后续需求。`;
      } else if (s.hub_task_id) {
        const res = await api(`/api/tasks/${s.hub_task_id}/handoff`).catch((err) => {
          showToast(`获取上下文失败：${err.message}`);
          return null;
        });
        if (!res) return;
        text = res.handoff_text || '';
      }
    }
    if (!text) return showToast('当前暂无可复制的对话内容');
    const ok = await copyTextReliable(text);
    showToast(ok ? '已复制完整交接上下文，可直接粘贴到 PC 客户端' : '浏览器拒绝自动复制，请重试或升级新版页面');
  };
  $('copyResumeBtn').onclick = async () => {
    if (!state.resumeCommand) return;
    const ok = await copyTextReliable(state.resumeCommand);
    showToast(ok ? '已复制终端续聊命令' : '复制失败，请手动复制');
  };
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      if (isDesktopLayout() || (!state.currentTaskId && !state.currentExternal)) {
        refreshLiveTasks().then(() => scheduleLivePoll());
      }
      scheduleCrossSync();
    }
  });
  $('sendReplyBtn').onclick = sendReply;

  $('syncWbUiBtn').onclick = async () => {
    const btn = $('syncWbUiBtn');
    btn.disabled = true;
    btn.textContent = '识别中...';
    try {
      const res = await api('/api/quota/workbuddy/sync-ui', { method: 'POST' });
      if (res.ok) {
        await refreshQuotaOnly();
        showToast(`已同步桌面积分：${res.balance} Cr`);
      } else {
        showToast(`识别未完成：${res.reason || '未知原因'}`);
      }
    } catch (err) {
      showToast(`识别失败：${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = '识别';
    }
  };

  $('calibrateWbBtn').onclick = () => {
    const wb = state.quota?.workbuddy || {};
    $('calBalanceInput').value = wb.remaining ?? wb.baseline_balance ?? '';
    $('calResetDayInput').value = wb.reset_day || 1;
    $('calibrateModal').classList.remove('hidden');
  };
  $('calCancelBtn').onclick = () => $('calibrateModal').classList.add('hidden');
  $('calSaveBtn').onclick = async () => {
    const bal = parseFloat($('calBalanceInput').value);
    const day = parseInt($('calResetDayInput').value || '1', 10);
    if (Number.isNaN(bal) || bal < 0) return showToast('请输入有效余额');
    try {
      await api('/api/quota/workbuddy/calibrate', {
        method: 'POST',
        body: JSON.stringify({ balance: bal, reset_day: day }),
      });
      $('calibrateModal').classList.add('hidden');
      await refreshQuotaOnly();
      showToast('WorkBuddy 余额基线已校准');
    } catch (err) {
      showToast(`校准失败：${err.message}`);
    }
  };

  $('settingsBtn').onclick = async () => {
    const s = state.settings || await api('/api/settings');
    $('setBarkUrl').value = s.bark_url || '';
    $('setBaseUrl').value = s.base_url || '';
    $('setPublicUrl').value = s.public_url || '';
    $('setAutoSwitchLan').checked = s.auto_switch_lan !== false;
    $('setTtsVoice').value = s.tts_voice || 'zh-CN-XiaoxiaoNeural';
    $('setWbAutoUiSync').checked = s.workbuddy_auto_ui_sync !== false;
    $('setNewPin').value = '';
    $('barkTestStatus').textContent = '';
    $('settingsModal').classList.remove('hidden');
  };
  $('settingsCloseBtn').onclick = () => $('settingsModal').classList.add('hidden');
  $('testBarkBtn').onclick = async () => {
    const url = $('setBarkUrl').value.trim();
    if (!url) return showToast('请先填入 Bark 推送地址');
    $('barkTestStatus').textContent = '发送中...';
    try {
      const r = await api('/api/settings/test-bark', {
        method: 'POST',
        body: JSON.stringify({ bark_url: url }),
      });
      $('barkTestStatus').textContent = r.sent ? '已推送，请看手机' : `失败：${r.reason || r.status_code}`;
    } catch (err) {
      $('barkTestStatus').textContent = err.message;
    }
  };
  $('saveSettingsBtn').onclick = async () => {
    const payload = {
      bark_url: $('setBarkUrl').value.trim(),
      base_url: $('setBaseUrl').value.trim(),
      public_url: $('setPublicUrl').value.trim(),
      auto_switch_lan: $('setAutoSwitchLan').checked,
      tts_voice: $('setTtsVoice').value,
      workbuddy_auto_ui_sync: $('setWbAutoUiSync').checked,
    };
    const newPin = $('setNewPin').value.trim();
    if (newPin) {
      if (newPin.length < 4) return showToast('口令至少 4 位');
      payload.pin = newPin;
    }
    try {
      state.settings = await api('/api/settings', {
        method: 'PUT',
        body: JSON.stringify(payload),
      });
      $('settingsModal').classList.add('hidden');
      showToast('设置已保存');
    } catch (err) {
      showToast(`保存失败：${err.message}`);
    }
  };

  const audio = $('audioEl');
  $('audioPlayBtn').onclick = () => {
    if (audio.paused) {
      audio.play().catch(() => {});
      $('audioPlayBtn').textContent = '⏸';
    } else {
      audio.pause();
      $('audioPlayBtn').textContent = '▶';
    }
  };
  $('audioRateBtn').onclick = () => {
    state.rateIdx = (state.rateIdx + 1) % state.rates.length;
    const rate = state.rates[state.rateIdx];
    audio.playbackRate = rate;
    $('audioRateBtn').textContent = `${rate}x`;
  };
  $('audioCloseBtn').onclick = () => {
    audio.pause();
    $('audioDock').classList.add('hidden');
  };
  $('audioSeek').oninput = (e) => {
    if (audio.duration) {
      audio.currentTime = (Number(e.target.value) / 100) * audio.duration;
    }
  };
  audio.ontimeupdate = () => {
    $('audioTime').textContent = `${fmtSec(audio.currentTime)} / ${fmtSec(audio.duration)}`;
    if (audio.duration) {
      $('audioSeek').value = String(Math.floor((audio.currentTime / audio.duration) * 100));
    }
  };
  audio.onended = () => {
    $('audioPlayBtn').textContent = '▶';
  };
}

bindEvents();
bootstrap();
