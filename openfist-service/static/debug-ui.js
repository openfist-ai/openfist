const out = document.getElementById('out');
const warn = document.getElementById('warn');
const js = document.getElementById('js');
const uiVersion = (document.body && document.body.dataset && document.body.dataset.uiVersion) || '';

function showReady() {
  if (js) js.textContent = 'JavaScript status: ready at ' + new Date().toLocaleTimeString();
}

function showProtocolWarning() {
  if (!warn) return;
  if (window.location.protocol === 'https:') {
    warn.style.display = 'block';
    warn.textContent = 'You are on HTTPS. This stack is HTTP-only. Open: http://localhost:8080/debug-ui?v=' + uiVersion;
  }
}

async function check() {
  const lines = [];
  lines.push('URL: ' + window.location.href);
  lines.push('Protocol: ' + window.location.protocol);
  try {
    const r = await fetch('/api/ui-version');
    lines.push('/api/ui-version status: ' + r.status);
    lines.push('body: ' + JSON.stringify(await r.json()));
  } catch (e) {
    lines.push('/api/ui-version error: ' + String(e));
  }
  try {
    const r = await fetch('/health');
    lines.push('/health status: ' + r.status);
    lines.push('body: ' + JSON.stringify(await r.json()));
  } catch (e) {
    lines.push('/health error: ' + String(e));
  }
  try {
    const r = await fetch('/api/frame?image_format=jpeg&timeout_seconds=4');
    const d = await r.json();
    lines.push('/api/frame status: ' + r.status + ' ok=' + Boolean(d.ok));
  } catch (e) {
    lines.push('/api/frame error: ' + String(e));
  }
  if (out) out.textContent = lines.join('\n');
}

async function agent() {
  const goal = (document.getElementById('goal') || {}).value || '';
  if (out) out.textContent = 'Running agent...';
  try {
    const r = await fetch('/api/agent', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ goal })
    });
    const d = await r.json();
    if (out) out.textContent = JSON.stringify(d, null, 2);
  } catch (e) {
    if (out) out.textContent = 'Agent error: ' + String(e);
  }
}

async function openAmazon() {
  if (out) out.textContent = 'Opening amazon.com using browser_open...';
  try {
    const r = await fetch('/api/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tool: 'browser_open', args: { url: 'https://www.amazon.com' } })
    });
    const d = await r.json();
    if (out) out.textContent = JSON.stringify(d, null, 2);
  } catch (e) {
    if (out) out.textContent = 'Control error: ' + String(e);
  }
}

function wireDebugEvents() {
  const bind = (id, fn) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('click', fn);
  };

  bind('debugCheckBtn', check);
  bind('debugAgentBtn', agent);
  bind('debugOpenAmazonBtn', openAmazon);
}

showReady();
showProtocolWarning();
wireDebugEvents();
check();
