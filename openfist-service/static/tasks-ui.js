/* tasks-ui.js -- 11di: the long work, visible (PLAN 10ai).
 *
 * The owner, 2026-10-21: "continuously work on stuff uninterrupted for long periods of time, while showing little bits of
 * the thinking process to show the user it's making progress."
 *
 * Three surfaces, all reading /api/tasks (the stack owns the work; the page only watches it):
 *   - the header button "Tasks", with a live count;
 *   - a slim banner under the header while a task works: its newest thought, its step, its minutes -- or, when it is
 *     waiting, its question in the warn colour; a click opens the panel;
 *   - the panel: start a task, the list, and one task in full -- checklist, the live feed of thoughts and actions,
 *     the report, Pause / Resume / Stop / Keep going, and "Tell it..." to steer it or answer it.
 * Text from a task is model output and page text: it goes in with textContent, and the report through the chat's own
 * formatRichText (which escapes before it formats) when that is loaded.
 */
(function () {
  'use strict';
  var state = { tasks: [], openId: 0, lastEvent: 0, timer: null, detailTimer: null, open: false, feed: [] };
  var STATUS_WORD = { queued: 'queued', running: 'working', waiting: 'needs you', paused: 'paused', stopping: 'stopping',
                      done: 'done', stopped: 'stopped', failed: 'failed' };
  var KIND_ICON = { thought: '\u{1F4AD}', action: '▸', result: '↳', note: '✎', todo: '☑', ask: '?', told: '\u{1F5E3}',
                    started: '▶', finished: '✔', writing: '✍', paused: '⏸', resumed: '▶', stopping: '■',
                    yield: '⏸', error: '!', created: '+', review: '🔎', recipe: '\u{1F4CB}' };

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function live(t) { return t && (t.status === 'running' || t.status === 'queued' || t.status === 'stopping'); }
  function openish(t) { return t && ['queued', 'running', 'waiting', 'paused', 'stopping'].indexOf(t.status) >= 0; }
  function minutes(t) { var m = Number(t.minutes || 0); return m < 1 ? '<1 min' : (Math.round(m) + ' min'); }
  function rich(text) {
    var box = el('div', 'task-report');
    if (typeof window.formatRichText === 'function') { box.innerHTML = window.formatRichText(String(text || '')); }
    else { box.textContent = String(text || ''); box.style.whiteSpace = 'pre-wrap'; }
    return box;
  }
  async function api(method, path, body) {
    var res = await fetch(path, { method: method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
    var data = {};
    try { data = await res.json(); } catch (_) { data = {}; }
    if (!res.ok) { var e = new Error(String(data.detail || ('HTTP ' + res.status))); e.data = data; throw e; }
    return data;
  }

  // ------------------------------------------------------------------ styles (scoped to these surfaces)
  function injectStyles() {
    if ($('tasksUiStyles')) return;
    var s = document.createElement('style');
    s.id = 'tasksUiStyles';
    s.textContent = [
      '.tasks-modal{width:min(820px,calc(100vw - 2rem));}',
      '.task-banner{display:none;align-items:center;gap:.6rem;margin:.5rem 0 0;padding:.45rem .75rem;border:1px solid var(--panel-border);border-radius:10px;background:var(--panel-bg-raised,var(--panel-bg));cursor:pointer;font-size:.86rem;min-width:0;}',
      '.task-banner.waiting{border-color:var(--warn);background:var(--warn-soft);}',
      '.task-banner .tb-btn{flex:none;padding:.1rem .45rem;font-size:.8rem;}',
      '.task-banner .tb-dot{width:.55rem;height:.55rem;border-radius:50%;background:var(--accent);flex:none;animation:tbPulse 1.4s ease-in-out infinite;}',
      '.task-banner.waiting .tb-dot{background:var(--warn);animation:none;}',
      '.task-banner .tb-title{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:32%;flex:none;}',
      '.task-banner .tb-thought{color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;flex:1;min-width:0;}',
      '.task-banner .tb-meta{color:var(--muted-dim,var(--muted));white-space:nowrap;flex:none;font-size:.78rem;}',
      '@keyframes tbPulse{0%,100%{opacity:.35}50%{opacity:1}}',
      '.tasks-new{display:flex;gap:.5rem;margin:.25rem 0 .75rem;}',
      '.tasks-new textarea{flex:1;min-width:0;resize:vertical;min-height:2.4em;font:inherit;}',
      '.tasks-body{display:grid;grid-template-columns:240px 1fr;gap:.75rem;min-height:320px;}',
      '@media (max-width:720px){.tasks-body{grid-template-columns:1fr;}.task-banner .tb-title{max-width:45%;}.task-banner .tb-meta{display:none;}}',
      '.tasks-list{display:flex;flex-direction:column;gap:.4rem;max-height:62vh;overflow:auto;}',
      '.task-card{border:1px solid var(--panel-border);border-radius:8px;padding:.5rem .6rem;cursor:pointer;background:var(--surface-muted);}',
      '.task-card.active{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent) inset;}',
      '.task-card .tc-title{font-weight:600;font-size:.86rem;overflow:hidden;text-overflow:ellipsis;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;}',
      '.task-card .tc-meta{color:var(--muted);font-size:.75rem;margin-top:.2rem;}',
      '.task-chip{display:inline-block;font-size:.7rem;padding:.05rem .4rem;border-radius:999px;border:1px solid var(--panel-border);margin-right:.35rem;}',
      '.task-chip.running,.task-chip.queued{border-color:var(--accent);color:var(--accent-text,var(--accent));}',
      '.task-chip.waiting{border-color:var(--warn);color:var(--warn);}',
      '.task-chip.done{border-color:var(--success);color:var(--success);}',
      '.task-chip.failed{border-color:var(--danger);color:var(--danger);}',
      '.task-detail{min-width:0;display:flex;flex-direction:column;gap:.6rem;}',
      '.task-detail h4{margin:0;font-size:1rem;}',
      '.task-progress{height:4px;border-radius:2px;background:var(--panel-border);overflow:hidden;}',
      '.task-progress > div{height:100%;background:var(--accent);transition:width .4s;}',
      '.task-todo{list-style:none;margin:0;padding:0;font-size:.84rem;}',
      '.task-todo li{padding:.1rem 0;}',
      '.task-todo li.done{color:var(--muted);text-decoration:line-through;}',
      '.task-feed{border:1px solid var(--panel-border);border-radius:8px;padding:.5rem .6rem;max-height:40vh;overflow:auto;font-size:.82rem;background:var(--surface-muted);}',
      '.task-ev{display:flex;gap:.45rem;padding:.12rem 0;line-height:1.35;}',
      '.task-ev .te-i{flex:none;width:1.1rem;text-align:center;opacity:.8;}',
      '.task-ev .te-t{min-width:0;overflow-wrap:anywhere;}',
      '.task-ev.thought .te-t{color:var(--text-strong,var(--text));}',
      '.task-ev.action .te-t,.task-ev.result .te-t,.task-ev.todo .te-t,.task-ev.yield .te-t{color:var(--muted);}',
      '.task-ev.result .te-t{font-size:.76rem;}',
      '.task-ev.note .te-t{color:var(--accent-text,var(--accent));}',
      '.task-ev.review .te-t{color:var(--warn);font-style:italic;}',
      '.task-ev.ask .te-t,.task-ev.error .te-t{color:var(--warn);}',
      '.task-ev.finished .te-t{color:var(--success);}',
      '.task-actions{display:flex;gap:.4rem;flex-wrap:wrap;}',
      '.task-tell{display:flex;gap:.4rem;}',
      '.task-tell textarea{flex:1;min-width:0;resize:vertical;min-height:2.4em;font:inherit;}',
      '.task-question{border:1px solid var(--warn);background:var(--warn-soft);border-radius:8px;padding:.5rem .6rem;font-size:.86rem;}',
      '.task-report{border:1px solid var(--panel-border);border-radius:8px;padding:.6rem .75rem;font-size:.88rem;max-height:50vh;overflow:auto;}',
      '.task-empty{color:var(--muted);font-size:.86rem;padding:1rem .25rem;}'
    ].join('\n');
    document.head.appendChild(s);
  }

  // ------------------------------------------------------------------ the header button and the banner
  function renderButton() {
    var btn = $('openTasksBtn');
    if (!btn) return;
    var working = state.tasks.filter(live).length;
    var waiting = state.tasks.filter(function (t) { return t.status === 'waiting'; }).length;
    btn.textContent = '▶ Tasks' + (working || waiting ? ' (' + (working ? working + ' working' : '') + (working && waiting ? ', ' : '') + (waiting ? waiting + ' waiting' : '') + ')' : '');
    btn.classList.toggle('btn-primary', !!waiting);
  }

  // 11gg (10bi UI1): the banner can be cleared. Its ✕ hides that task's banner in this browser until the task's status
  // or question changes; a waiting task has ■ Stop beside it; a task waiting longer than the tray's 72 hours leaves the
  // banner by itself (it stays in the Tasks panel and is never stopped by itself).
  var BANNER_KEY = 'openfist.taskBannerHidden';
  var BANNER_STALE_MS = 72 * 3600 * 1000;
  function bannerSig(t) { return String(t.status || '') + '|' + String(t.question || ''); }
  function bannerHidden() {
    try { var v = JSON.parse(window.localStorage.getItem(BANNER_KEY) || '{}'); return v && typeof v === 'object' ? v : {}; }
    catch (_) { return {}; }
  }
  function hideBanner(t) {
    var h = bannerHidden();
    h[String(t.id)] = bannerSig(t);
    var keep = {};
    state.tasks.forEach(function (x) { if (h[String(x.id)]) keep[String(x.id)] = h[String(x.id)]; });   // forget tasks that are gone
    try { window.localStorage.setItem(BANNER_KEY, JSON.stringify(keep)); } catch (_) { /* private mode: hidden until reload */ }
    state.bannerSkip = keep;
    renderBanner();
  }
  function bannerShows(t, hidden) {
    if (hidden[String(t.id)] === bannerSig(t)) return false;
    if (t.status === 'waiting') {
      var since = Date.parse(t.updated_at || '');
      if (since && Date.now() - since > BANNER_STALE_MS) return false;
    }
    return true;
  }
  function bannerTask() {
    var hidden = Object.assign({}, bannerHidden(), state.bannerSkip || {});
    var shown = state.tasks.filter(function (x) { return bannerShows(x, hidden); });
    return shown.filter(function (x) { return x.status === 'waiting'; })[0] || shown.filter(live)[0];
  }

  function renderBanner() {
    var b = $('taskBanner');
    if (!b) return;
    var t = bannerTask();
    state.bannerId = t ? t.id : 0;
    if (!t) { b.style.display = 'none'; return; }
    b.style.display = 'flex';
    b.classList.toggle('waiting', t.status === 'waiting');
    b.textContent = '';
    b.appendChild(el('span', 'tb-dot'));
    b.appendChild(el('span', 'tb-title', 'Task ' + t.id + ' · ' + t.title));
    var line = t.status === 'waiting' ? ('Needs you: ' + (t.question || 'open it to answer')) :
               t.status === 'queued' && !t.steps ? 'Starting…' : (t.last_thought || 'Working…');
    b.appendChild(el('span', 'tb-thought', line));
    b.appendChild(el('span', 'tb-meta', 'step ' + t.steps + '/' + t.max_steps + ' · ' + minutes(t)));
    if (t.status === 'waiting') {
      var stop = button('■ Stop', 'btn-ghost tb-btn', async function (ev) { ev.stopPropagation(); await control(t.id, 'stop'); poll(); });
      stop.title = 'Stop task ' + t.id;
      b.appendChild(stop);
    }
    var x = button('✕', 'btn-ghost tb-btn', function (ev) { ev.stopPropagation(); hideBanner(t); });
    x.title = 'Hide this banner (it comes back if the task changes)';
    x.setAttribute('aria-label', 'Hide this banner');
    b.appendChild(x);
    b.title = 'Open the task';
  }

  async function poll() {
    try {
      var data = await api('GET', '/api/tasks');
      state.tasks = data.tasks || [];
      renderButton();
      renderBanner();
      if (state.open) renderList();
    } catch (_) { /* not signed in yet, or the service is restarting */ }
    schedule();
  }
  function schedule() {
    clearTimeout(state.timer);
    var busy = state.tasks.some(openish);
    state.timer = setTimeout(poll, busy || state.open ? 3000 : 15000);
  }

  // ------------------------------------------------------------------ the panel
  function openPanel(id) {
    state.open = true;
    $('tasksOverlay').style.display = 'block';
    $('tasksModal').style.display = 'block';
    var pick = id || (state.tasks.filter(function (x) { return x.status === 'waiting'; })[0] || state.tasks.filter(live)[0] || state.tasks[0] || {}).id || 0;
    renderList();
    if (pick) selectTask(pick); else renderDetail(null, []);
    poll();
  }
  function closePanel() {
    state.open = false;
    $('tasksOverlay').style.display = 'none';
    $('tasksModal').style.display = 'none';
    clearTimeout(state.detailTimer);
    state.openId = 0;
  }

  function renderList() {
    var list = $('tasksList');
    if (!list) return;
    list.textContent = '';
    if (!state.tasks.length) { list.appendChild(el('div', 'task-empty', 'No tasks yet.')); return; }
    state.tasks.forEach(function (t) {
      var c = el('div', 'task-card' + (t.id === state.openId ? ' active' : ''));
      c.appendChild(el('div', 'tc-title', t.title));
      var meta = el('div', 'tc-meta');
      meta.appendChild(el('span', 'task-chip ' + t.status, STATUS_WORD[t.status] || t.status));
      meta.appendChild(document.createTextNode('#' + t.id + (t.source === 'schedule' ? ' · on a schedule' : '') + ' · ' + t.steps + ' steps · ' + minutes(t)));
      c.appendChild(meta);
      c.addEventListener('click', function () { selectTask(t.id); });
      list.appendChild(c);
    });
  }

  async function selectTask(id) {
    clearTimeout(state.detailTimer);
    state.openId = id;
    state.lastEvent = 0;
    state.feed = [];
    renderList();
    await refreshDetail(true);
  }

  async function refreshDetail(first) {
    var id = state.openId;
    if (!id || !state.open) return;
    try {
      var data = await api('GET', '/api/tasks/' + id + '?after=' + state.lastEvent);
      if (id !== state.openId) return;
      (data.events || []).forEach(function (e) { state.feed.push(e); state.lastEvent = Math.max(state.lastEvent, e.id); });
      if (state.feed.length > 600) state.feed = state.feed.slice(-600);
      renderDetail(data.task, state.feed, first);
    } catch (e) {
      renderDetail(null, [], first, e.message);
    }
    state.detailTimer = setTimeout(function () { refreshDetail(false); }, 2000);
  }

  function button(label, cls, fn) {
    var b = el('button', cls || 'btn-ghost', label);
    b.type = 'button';
    b.addEventListener('click', fn);
    return b;
  }

  async function control(id, verb) {
    try { await api('POST', '/api/tasks/' + id + '/' + verb); } catch (e) { alertLine(e.message); }
    poll();
    refreshDetail(false);
  }
  function alertLine(text) {
    var d = $('tasksDetail');
    if (!d) return;
    var p = el('div', 'task-question', text);
    d.insertBefore(p, d.firstChild);
    setTimeout(function () { if (p.parentNode) p.parentNode.removeChild(p); }, 5000);
  }

  function renderDetail(t, feed, first, error) {
    var d = $('tasksDetail');
    if (!d) return;
    var feedBox = d.querySelector('.task-feed');
    var stick = !feedBox || (feedBox.scrollHeight - feedBox.scrollTop - feedBox.clientHeight < 40);
    var tellBox = d.querySelector('.task-tell textarea');
    var draft = tellBox ? tellBox.value : '';
    var hadFocus = tellBox && document.activeElement === tellBox;
    d.textContent = '';
    if (!t) { d.appendChild(el('div', 'task-empty', error || 'Pick a task, or start one above: say what you want worked on and OpenFist keeps at it in the background.')); return; }
    var head = el('div');
    head.appendChild(el('span', 'task-chip ' + t.status, STATUS_WORD[t.status] || t.status));
    head.appendChild(el('h4', '', 'Task ' + t.id + ': ' + t.title));
    d.appendChild(head);
    var frac = Math.min(1, Math.max(Number(t.steps || 0) / Math.max(1, Number(t.max_steps || 1)), Number(t.minutes || 0) / Math.max(1, Number(t.max_minutes || 1))));
    var bar = el('div', 'task-progress'); var fill = el('div'); fill.style.width = Math.round(frac * 100) + '%'; bar.appendChild(fill); d.appendChild(bar);
    d.appendChild(el('div', 'muted small', 'Step ' + t.steps + ' of ' + t.max_steps + ' · ' + minutes(t) + ' of ' + Math.round(Number(t.max_minutes || 0)) + ' min of work' +
                     (t.started_at ? ' · started ' + String(t.started_at).replace('T', ' ').replace('Z', ' UTC') : '')));
    if (t.status === 'waiting' && t.question) d.appendChild(el('div', 'task-question', 'It asks: ' + t.question));
    var acts = el('div', 'task-actions');
    if (t.status === 'running' || t.status === 'queued' || t.status === 'waiting') acts.appendChild(button('⏸ Pause', 'btn-ghost', function () { control(t.id, 'pause'); }));
    if (t.status === 'paused') acts.appendChild(button('▶ Resume', 'btn-primary', function () { control(t.id, 'resume'); }));
    if (['running', 'queued', 'waiting', 'paused'].indexOf(t.status) >= 0) acts.appendChild(button('■ Stop', 'btn-ghost', function () { control(t.id, 'stop'); }));
    if (['done', 'stopped', 'failed'].indexOf(t.status) >= 0) acts.appendChild(button('↻ Keep going', 'btn-ghost', function () { control(t.id, 'continue'); }));
    if (t.report) {
      acts.appendChild(button('Copy report', 'btn-ghost', function () { try { navigator.clipboard.writeText(t.report); } catch (_) { /* no clipboard */ } }));
      acts.appendChild(button('Download .md', 'btn-ghost', function () {
        var blob = new Blob(['# ' + t.title + '\n\n' + t.report + '\n'], { type: 'text/markdown' });
        var a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'task-' + t.id + '.md'; a.click();
        setTimeout(function () { URL.revokeObjectURL(a.href); }, 2000);
      }));
    }
    d.appendChild(acts);
    var tell = el('div', 'task-tell');
    var input = el('textarea'); input.rows = 2;   // 11fv: Enter is a new line here too; the button sends
    input.placeholder = t.status === 'waiting' ? 'Answer it…' : (['done', 'stopped', 'failed'].indexOf(t.status) >= 0 ? 'Ask for more (it picks up again)…' : 'Tell it something (steer it)…');
    input.value = draft;
    var send = button(t.status === 'waiting' ? 'Answer' : 'Tell', 'btn-primary', async function () {
      var text = input.value.trim();
      if (!text) return;
      input.value = '';
      try { await api('POST', '/api/tasks/' + t.id + '/tell', { text: text }); } catch (e) { alertLine(e.message); }
      poll(); refreshDetail(false);
    });
    input.addEventListener('keydown', function (ev) { if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey) && !ev.isComposing) { ev.preventDefault(); send.click(); } });
    tell.appendChild(input); tell.appendChild(send);
    d.appendChild(tell);
    if (hadFocus) input.focus();
    if (t.report) d.appendChild(rich(t.report));
    if (t.todo && t.todo.length) {
      var ul = el('ul', 'task-todo');
      t.todo.forEach(function (i) { ul.appendChild(el('li', i.done ? 'done' : '', (i.done ? '☑ ' : '☐ ') + i.text)); });
      d.appendChild(ul);
    }
    var box = el('div', 'task-feed');
    var shown = feed.filter(function (e) { return e.kind !== 'todo'; });
    if (!shown.length) box.appendChild(el('div', 'task-empty', 'Nothing yet.'));
    shown.forEach(function (e) {
      var row = el('div', 'task-ev ' + e.kind);
      row.appendChild(el('span', 'te-i', KIND_ICON[e.kind] || '·'));
      row.appendChild(el('span', 'te-t', e.text));
      row.title = String(e.at || '').replace('T', ' ').replace('Z', ' UTC');
      box.appendChild(row);
    });
    d.appendChild(box);
    if (stick || first) box.scrollTop = box.scrollHeight; else if (feedBox) box.scrollTop = feedBox.scrollTop;
  }

  async function startTask() {
    var input = $('tasksNewGoal');
    var goal = (input && input.value || '').trim();
    if (!goal) { if (input) input.focus(); return; }
    try {
      var data = await api('POST', '/api/tasks', { goal: goal });
      input.value = '';
      await poll();
      selectTask(data.task.id);
    } catch (e) { alertLine(e.message); }
  }

  // A task started, told or scheduled from the chat shows in the banner at once, not at the next quarter-minute poll.
  function hookChat() {
    var orig = window.addChatMessage;
    if (typeof orig !== 'function' || orig.tasksHooked) return;
    var hooked = function (role, text) {
      var out = orig.apply(this, arguments);
      if (role !== 'user' && /\btask \d+\b|\(schedule \d+\)/i.test(String(text || ''))) setTimeout(poll, 300);
      return out;
    };
    hooked.tasksHooked = true;
    window.addChatMessage = hooked;
  }

  function init() {
    if (!$('openTasksBtn') || !$('tasksModal')) return;
    injectStyles();
    $('openTasksBtn').addEventListener('click', function () { openPanel(0); });
    $('closeTasksBtn').addEventListener('click', closePanel);
    $('tasksOverlay').addEventListener('click', closePanel);
    $('taskBanner').addEventListener('click', function () { openPanel(state.bannerId || 0); });
    $('tasksNewBtn').addEventListener('click', startTask);
    // 11fv: Enter makes a new line; Start (or Ctrl/Cmd+Enter) starts the task
    $('tasksNewGoal').addEventListener('keydown', function (ev) { if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey) && !ev.isComposing) { ev.preventDefault(); startTask(); } });
    document.addEventListener('keydown', function (ev) { if (ev.key === 'Escape' && state.open) closePanel(); });
    document.addEventListener('visibilitychange', function () { if (!document.hidden) poll(); });
    window.openTasksPanel = openPanel;   // the chat's "Tasks" mentions and the tray can open it
    hookChat();
    poll();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
