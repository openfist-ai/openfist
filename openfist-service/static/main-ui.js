const result = document.getElementById('result');
const trace = document.getElementById('trace');
const memory = document.getElementById('memory');
const memoryDetails = document.getElementById('agentContextDetails');
const filesStatus = document.getElementById('filesStatus');
const filesList = document.getElementById('filesList');
const deleteAllFilesBtn = document.getElementById('deleteAllFilesBtn');
const agents = document.getElementById('agents');
const agentsStatus = document.getElementById('agentsStatus');
const protocolWarning = document.getElementById('protocolWarning');
const connectionStatus = document.getElementById('connectionStatus');
const jsStatus = document.getElementById('jsStatus');
const desktopStatus = document.getElementById('desktopStatus');
const desktopFrame = document.getElementById('desktopFrame');
const desktopShellStatus = document.getElementById('desktopShellStatus');
const desktopNativePanel = document.getElementById('desktopNativePanel');
const nativeShellResult = document.getElementById('nativeShellResult');
const runAgentBtn = document.getElementById('runAgentBtn');
const stopAgentBtn = document.getElementById('stopAgentBtn');
const openDesktopAppBtn = document.getElementById('openDesktopAppBtn');
const gpuEnabledToggle = document.getElementById('gpuEnabledToggle');
const gpuUsageSlider = document.getElementById('gpuUsageSlider');
const gpuUsageValue = document.getElementById('gpuUsageValue');
const gpuMaxLayersSlider = document.getElementById('gpuMaxLayersSlider');
const gpuMaxLayersValue = document.getElementById('gpuMaxLayersValue');
const accelerationStatus = document.getElementById('accelerationStatus');
const chatHistory = document.getElementById('chatHistory');
const openSettingsBtn = document.getElementById('openSettingsBtn');
const settingsOverlay = document.getElementById('settingsOverlay');
const settingsModal = document.getElementById('settingsModal');
const closeSettingsBtn = document.getElementById('closeSettingsBtn');
const themeSelect = document.getElementById('themeSelect');
const userGoalBgInput = document.getElementById('userGoalBgInput');
const userGoalColorInput = document.getElementById('userGoalColorInput');
const aiReasoningBgInput = document.getElementById('aiReasoningBgInput');
const aiReasoningColorInput = document.getElementById('aiReasoningColorInput');
const aiResultBgInput = document.getElementById('aiResultBgInput');
const aiResultColorInput = document.getElementById('aiResultColorInput');
const reasoningSummaryVerbositySelect = document.getElementById('reasoningSummaryVerbositySelect');
const reasoningSummaryDisplayModeSelect = document.getElementById('reasoningSummaryDisplayModeSelect');
const resetChatStyleBtn = document.getElementById('resetChatStyleBtn');
const resetReasoningSummaryBtn = document.getElementById('resetReasoningSummaryBtn');
const uiVersion = (document.body && document.body.dataset && document.body.dataset.uiVersion) || '';
let liveTimer = null;
let agentStatusTimer = null;
let agentRunning = false;
let memoryNeedsRefresh = false;
let desktopShellInfoCache = null;
let deferredInstallPrompt = null;
const CHAT_HISTORY_STORAGE_KEY = 'openfist_chat_history_v1';
const UI_SETTINGS_STORAGE_KEY = 'openfist_ui_settings_v1';
const DEFAULT_UI_SETTINGS = {
  theme: 'dark',
  themePreset: 'openfist-dark',
  aiResponse: {
    readbackDetail: 'summary'
  },
  reasoningSummary: {
    requestVerbosity: 'auto',
    displayMode: 'server'
  },
  chat: {
    userGoalBg: '#1f2937',
    userGoalColor: '#e5e7eb',
    aiReasoningBg: '#111827',
    aiReasoningColor: '#9ca3af',
    aiResultBg: '#052e16',
    aiResultColor: '#bbf7d0'
  },
  voice: {
    enabled: false,
    autoSend: true,
    speakResponses: true,
    voiceId: 'en_US-lessac-medium',
    speed: 1.0,
    vadThreshold: 0.5,
    vadSilenceMs: 1200,
    inputMode: 'push_to_talk',
    audioInputDeviceId: '',
    audioOutputDeviceId: ''
  }
};
let uiSettings = JSON.parse(JSON.stringify(DEFAULT_UI_SETTINGS));
let chatMessages = [];

function setAgentRunning(running) {
  agentRunning = Boolean(running);
  if (runAgentBtn) runAgentBtn.disabled = agentRunning;
  if (stopAgentBtn) stopAgentBtn.disabled = !agentRunning;
}

function markJsReady() {
  if (!jsStatus) return;
  jsStatus.textContent = 'JavaScript status: ready at ' + new Date().toLocaleTimeString();
}

function formatClientError(err) {
  const raw = String(err);
  // This used to append "the stack is HTTP only, open http://localhost:8080" to every error on an
  // https page. That was true when the UI was only ever loaded on the machine itself; behind a
  // reverse proxy (Tailscale Serve, a cert on the LAN) https is the *goal*, and the advice sent you
  // to a localhost that does not exist on your phone.
  return raw;
}

function isExpectedHostControlFrameIssue(framePayload) {
  const payload = (framePayload && typeof framePayload === 'object') ? framePayload : {};
  const errorText = String(payload.error || payload.detail || '').toLowerCase();
  const attempts = Array.isArray(payload.attempts) ? payload.attempts : [];

  if (errorText.includes('host control frame unavailable')) return true;
  if (errorText.includes('host control is disabled')) return true;

  return attempts.some((item) => {
    const attemptError = String((item && item.error) || '').toLowerCase();
    return attemptError.includes('connection refused')
      || attemptError.includes('host control frame unavailable')
      || attemptError.includes('host control is disabled');
  });
}

function getOptionalFrameUnavailableMessage() {
  return 'host-control-agent not connected (desktop live view is optional)';
}

// --- insecure origins --------------------------------------------------------
// Browsers grant clipboard, microphone and service workers only to a "secure context": HTTPS, or
// http://localhost (which is special-cased by spec). Reaching this page over the LAN as
// http://192.168.x.x:8080 is NOT one, so those APIs are missing or throw — which is why some things
// work on the machine itself and quietly do nothing from a phone or laptop.
function secureContextReport() {
  var secure = (typeof window.isSecureContext === 'boolean') ? window.isSecureContext : true;
  if (secure) return { secure: true, missing: [] };
  var missing = [];
  if (!navigator.clipboard) missing.push('one-click copy (a fallback is used instead)');
  if (!navigator.mediaDevices) missing.push('voice input (microphone access is blocked)');
  if (!('serviceWorker' in navigator)) missing.push('offline / installable app');
  return { secure: false, missing: missing };
}

function copyText(text) {
  var value = String(text == null ? '' : text);
  if (navigator.clipboard && window.isSecureContext !== false) {
    return navigator.clipboard.writeText(value);
  }
  // Insecure origin: navigator.clipboard is undefined. The old hidden-textarea trick still works.
  return new Promise(function(resolve, reject) {
    try {
      var scratch = document.createElement('textarea');
      scratch.value = value;
      scratch.setAttribute('readonly', '');
      scratch.style.position = 'fixed';
      scratch.style.top = '-1000px';
      document.body.appendChild(scratch);
      scratch.select();
      var ok = document.execCommand('copy');
      document.body.removeChild(scratch);
      ok ? resolve() : reject(new Error('copy rejected by the browser'));
    } catch (err) {
      reject(err);
    }
  });
}
window.copyText = copyText;

// --- restarting the stack from inside the app --------------------------------
// The service cannot recreate its own container: the moment compose replaces it, the process
// answering this request is gone. The host control agent runs natively on Windows, outside Docker,
// so it survives the restart and does it for us. All the page has to do is wait and reconnect.
function stackOut(text, append) {
  var box = document.getElementById('stackStatusOut');
  if (!box) return;
  box.style.display = 'block';
  box.textContent = append ? (box.textContent + '\n' + text) : text;
}

// 11ba: what "it came back" has to mean.
//
// The old check was `fetch('/health').ok`, and for `rebuild openfist` that was always true
// immediately -- because `docker compose up --build --force-recreate` BUILDS FIRST and only
// swaps the container at the very end. So the OLD container answered /health two seconds
// after the click, the page said "back up -- reloading", reloaded onto the same code, and the
// build was still running (or had already failed) behind it. Every rebuild looked like it
// worked. The owner clicked it, re-tested, and got the old behaviour back, which is exactly what
// that code guarantees.
//
// The build's own exit code was never read either: the only branch that polls job_status is
// `else if (data.job_id)`, and a self-restarting service never reaches it. A compose build
// that cannot reach the registry fails silently and leaves the old container running -- that
// has shipped stale code here before, and nothing in the UI could say so.
//
// Both are fixed by asking a question the old container cannot answer correctly: 11az made the
// service publish a fingerprint of the bytes it loaded, so "it came back" now means the
// fingerprint MOVED. A container that never got replaced reports the fingerprint it started
// with, however healthy it is.

async function buildFingerprint() {
  try {
    var res = await fetch('/health', { cache: 'no-store' });
    if (!res.ok) return null;
    var data = await res.json();
    var build = data && data.build;
    if (!build || !build.loaded_at) return { unsupported: true };
    return {
      loadedAt: build.loaded_at,
      sourceSha: (build.source && build.source.sha256) || '',
      staticSha: (build.static && build.static.sha256) || ''
    };
  } catch (err) {
    return null;
  }
}

function fingerprintsDiffer(before, after) {
  if (!before || !after || before.unsupported || after.unsupported) return null;
  return before.loadedAt !== after.loadedAt;
}

// Poll until the fingerprint is not the one we started with. Health coming back is necessary
// and nowhere near sufficient.
async function waitForNewBuild(seconds, before) {
  var deadline = Date.now() + (seconds * 1000);
  var attempt = 0;
  var sawDown = false;
  while (Date.now() < deadline) {
    attempt += 1;
    await new Promise(function(r) { setTimeout(r, 2000); });
    var now = await buildFingerprint();
    if (now === null) {
      sawDown = true;
      stackOut('waiting -- the service is down, which is the container being replaced (' + attempt + ')...', true);
      continue;
    }
    if (now.unsupported || !before || before.unsupported) {
      // A build too old to carry a fingerprint. Fall back to liveness, and SAY that the check
      // is weaker, rather than quietly reporting a success we cannot actually see.
      if (sawDown) return { ok: true, weak: true };
      stackOut('waiting -- this build predates the build fingerprint, so "replaced" cannot be '
               + 'confirmed from here (' + attempt + ')...', true);
      continue;
    }
    var moved = fingerprintsDiffer(before, now);
    if (moved) return { ok: true, weak: false, after: now };
    stackOut('waiting -- still the build that was running when you clicked (' + attempt + ')...', true);
  }
  return { ok: false };
}

// The host control agent holds the job, not the service, so this still answers after the
// container is replaced -- and it is the only place the build's exit code and stderr exist.
async function readStackJob(jobId) {
  try {
    var res = await fetch('/api/stack/control', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'job_status', job_id: jobId })
    });
    if (!res.ok) return null;
    return await res.json();
  } catch (err) {
    return null;
  }
}

function describeStackJob(job) {
  if (!job) return '';
  var parts = [];
  if (job.state) parts.push('build ' + job.state);
  if (job.exit_code !== undefined && job.exit_code !== null) parts.push('exit ' + job.exit_code);
  if (job.duration_seconds) parts.push(job.duration_seconds + 's');
  var head = parts.join(', ');
  var err = (job.stderr || '').trim();
  return head + (err ? ('\n' + err.slice(-1500)) : '');
}

async function stackControl(action, service) {
  var buttons = document.querySelectorAll('#stackControl button');
  buttons.forEach(function(b) { b.disabled = true; });
  stackOut(action + (service ? (' ' + service) : '') + ' ...');
  try {
    // Read the fingerprint BEFORE anything moves, so there is something to compare against.
    var before = await buildFingerprint();

    var res = await fetch('/api/stack/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: action, service: service || null })
    });
    var data = await res.json();
    if (!res.ok) {
      stackOut('failed: ' + (data.detail || JSON.stringify(data)), true);
      return;
    }
    if (action === 'status' || action === 'logs') {
      stackOut(data.stdout || '(no output)', false);
      return;
    }
    stackOut(data.note || 'started', true);

    if (data.self_restart) {
      var outcome = await waitForNewBuild(Math.max(90, (data.reconnect_after_seconds || 20) * 9), before);
      if (outcome.ok && !outcome.weak) {
        var changed = before && outcome.after && before.sourceSha !== outcome.after.sourceSha;
        stackOut('back up on a new build' + (changed ? ' (the code changed) -- reloading.'
                                                     : ' (same code, recreated) -- reloading.'), true);
        setTimeout(function() { window.location.reload(); }, 1200);
        return;
      }
      if (outcome.ok && outcome.weak) {
        stackOut('back up. This build cannot report its fingerprint, so it cannot be confirmed as '
                 + 'the new one -- reloading.', true);
        setTimeout(function() { window.location.reload(); }, 1200);
        return;
      }
      // It never got replaced. The job is where the reason is, so go and read it rather than
      // telling him to go and look -- an alarm nobody reads is not an alarm.
      var failedJob = data.job_id ? await readStackJob(data.job_id) : null;
      var why = describeStackJob(failedJob);
      stackOut('NOT replaced -- the service is still running the build it was running before you '
               + 'clicked. Nothing was deployed.' + (why ? ('\n' + why) : ''), true);
      if (failedJob && failedJob.state === 'running') {
        stackOut('The build is still going. Click Status in a minute; if it fails, the reason '
                 + 'lands here.', true);
      }
      return;
    }

    if (data.job_id) {
      for (var i = 0; i < 60; i++) {
        await new Promise(function(r) { setTimeout(r, 3000); });
        var job = await readStackJob(data.job_id);
        if (job && job.state && job.state !== 'running') {
          stackOut(describeStackJob(job), true);
          break;
        }
      }
    }
  } catch (err) {
    stackOut('failed: ' + formatClientError(err), true);
  } finally {
    buttons.forEach(function(b) { b.disabled = false; });
  }
}

function wireStackControls() {
  var pairs = [
    ['stackRestartBtn', 'recreate', 'openfist'],
    ['stackRebuildBtn', 'rebuild', 'openfist'],
    ['stackRestartLlmBtn', 'restart', 'llm'],
    ['stackRestartAllBtn', 'restart_all', null],
    ['stackStatusBtn', 'status', null]
  ];
  pairs.forEach(function(p) {
    var el = document.getElementById(p[0]);
    if (el) el.addEventListener('click', function() { stackControl(p[1], p[2]); });
  });
  // Shut down is the one action nothing undoes from inside the app -- by design, since the
  // app is part of what stops. So it asks first, in words that say what happens next.
  var shutdownBtn = document.getElementById('stackShutdownBtn');
  if (shutdownBtn) shutdownBtn.addEventListener('click', function() {
    var ok = window.confirm(
      'Shut down OpenFist?\n\nEvery container and native service stops, and this page goes dark. ' +
      'Nothing restarts on its own: bring it back with scripts\\start-stack.ps1 (or .sh), or at your next logon.');
    if (ok) stackControl('shutdown', null);
  });
}

function renderProtocolWarning() {
  if (!protocolWarning) return;
  // https is the supported way to reach this from a phone: every request the page makes is
  // same-origin and relative, so whatever terminates TLS in front of the service just works.
  var report = secureContextReport();
  if (!report.secure && report.missing.length) {
    protocolWarning.style.display = 'block';
    // Deliberately not styled or worded as an error: nothing has gone wrong. It is a note about
    // what this particular origin is allowed to do. Red made it read as "https is broken".
    protocolWarning.textContent =
      'Note — this page is served over plain http at ' + window.location.host + ', so the browser '
      + 'withholds a few APIs from it. Not available here: ' + report.missing.join('; ')
      + '. Nothing is broken; the agent, tools and files all work normally. The stack also serves '
      + 'https -- trust its certificate once at ' + window.location.origin + '/trust and use the https '
      + 'address; on the machine itself http://localhost:8080 has them too.';
  }
}

function normalizePossibleUrl(raw) {
  const input = (raw || '').trim();
  if (!input) return null;
  if (/^https?:\/\//i.test(input)) return input;

  const direct = input.match(/([a-z0-9.-]+\.[a-z]{2,}(?:\/[^\s]*)?)/i);
  if (direct && direct[1]) {
    return 'https://' + direct[1];
  }
  return null;
}

function setDesktopShellStatus(message) {
  if (!desktopShellStatus) return;
  desktopShellStatus.textContent = String(message || '');
  // Only show desktop shell status when running inside Tauri desktop app
  if (window.__TAURI__) {
    desktopShellStatus.style.display = '';
  }
}

function setNativeShellResult(message) {
  if (!nativeShellResult) return;
  nativeShellResult.textContent = String(message || 'Desktop native API status: idle');
}

function setAccelerationStatus(message) {
  if (!accelerationStatus) return;
  accelerationStatus.textContent = String(message || 'Acceleration status: idle');
}

function setFilesStatus(message) {
  if (!filesStatus) return;
  filesStatus.textContent = String(message || 'Your files: idle');
}

function setDeleteAllFilesDisabled(disabled) {
  if (!deleteAllFilesBtn) return;
  deleteAllFilesBtn.disabled = Boolean(disabled);
}

function safeJsonParse(raw, fallback) {
  try {
    return JSON.parse(raw);
  } catch (_) {
    return fallback;
  }
}

function mergeUiSettings(raw) {
  const merged = JSON.parse(JSON.stringify(DEFAULT_UI_SETTINGS));
  if (!raw || typeof raw !== 'object') return merged;

  if (raw.theme === 'light' || raw.theme === 'dark') {
    merged.theme = raw.theme;
  }

  if (typeof raw.themePreset === 'string' && themePresetById(raw.themePreset)) {
    merged.themePreset = raw.themePreset;
    merged.theme = themePresetById(raw.themePreset).base;
  }

  if (raw.reasoningSummary && typeof raw.reasoningSummary === 'object') {
    const summary = raw.reasoningSummary;
    if (typeof summary.requestVerbosity === 'string') {
      merged.reasoningSummary.requestVerbosity = summary.requestVerbosity;
    }
    if (typeof summary.displayMode === 'string') {
      merged.reasoningSummary.displayMode = summary.displayMode;
    }
  }

  if (raw.chat && typeof raw.chat === 'object') {
    const chat = raw.chat;
    if (typeof chat.userGoalBg === 'string') merged.chat.userGoalBg = chat.userGoalBg;
    if (typeof chat.userGoalColor === 'string') merged.chat.userGoalColor = chat.userGoalColor;
    if (typeof chat.aiReasoningBg === 'string') merged.chat.aiReasoningBg = chat.aiReasoningBg;
    if (typeof chat.aiReasoningColor === 'string') merged.chat.aiReasoningColor = chat.aiReasoningColor;
    if (typeof chat.aiResultBg === 'string') merged.chat.aiResultBg = chat.aiResultBg;
    if (typeof chat.aiResultColor === 'string') merged.chat.aiResultColor = chat.aiResultColor;
  }

  if (raw.aiResponse && typeof raw.aiResponse === 'object') {
    const ai = raw.aiResponse;
    if (typeof ai.readbackDetail === 'string') merged.aiResponse.readbackDetail = ai.readbackDetail;
  }

  if (raw.voice && typeof raw.voice === 'object') {
    const v = raw.voice;
    if (typeof v.enabled === 'boolean') merged.voice.enabled = v.enabled;
    if (typeof v.autoSend === 'boolean') merged.voice.autoSend = v.autoSend;
    if (typeof v.speakResponses === 'boolean') merged.voice.speakResponses = v.speakResponses;
    // Legacy migration: move readbackDetail from voice to aiResponse
    if (typeof v.readbackDetail === 'string') merged.aiResponse.readbackDetail = v.readbackDetail;
    if (typeof v.voiceId === 'string') merged.voice.voiceId = v.voiceId;
    if (typeof v.speed === 'number') merged.voice.speed = v.speed;
    if (typeof v.vadThreshold === 'number') merged.voice.vadThreshold = v.vadThreshold;
    if (typeof v.vadSilenceMs === 'number') merged.voice.vadSilenceMs = v.vadSilenceMs;
    if (typeof v.inputMode === 'string') merged.voice.inputMode = v.inputMode;
    if (typeof v.audioInputDeviceId === 'string') merged.voice.audioInputDeviceId = v.audioInputDeviceId;
    if (typeof v.audioOutputDeviceId === 'string') merged.voice.audioOutputDeviceId = v.audioOutputDeviceId;
  }

  return merged;
}

function saveUiSettings() {
  try {
    localStorage.setItem(UI_SETTINGS_STORAGE_KEY, JSON.stringify(uiSettings));
  } catch (_) {
    // best effort
  }
}

function loadUiSettings() {
  const raw = safeJsonParse(localStorage.getItem(UI_SETTINGS_STORAGE_KEY) || '', null);
  uiSettings = mergeUiSettings(raw);
}

function applyUiSettings() {
  const theme = uiSettings.theme === 'light' ? 'light' : 'dark';
  if (document.body) {
    document.body.setAttribute('data-theme', theme);
  }

  // §11aw: the preset paints the token layer first; the six chat colours below are the user's
  // own overrides and are applied after it, so a hand-picked bubble colour survives.
  applyThemePresetTokens(uiSettings.themePreset);

  // Same reason as the preset tokens: the light block redefines every --chat-* too, so these
  // have to land on body or a light theme ignores the colours the owner picked.
  const chatVars = {
    '--chat-user-bg': uiSettings.chat.userGoalBg,
    '--chat-user-color': uiSettings.chat.userGoalColor,
    '--chat-reasoning-bg': uiSettings.chat.aiReasoningBg,
    '--chat-reasoning-color': uiSettings.chat.aiReasoningColor,
    '--chat-result-bg': uiSettings.chat.aiResultBg,
    '--chat-result-color': uiSettings.chat.aiResultColor
  };
  [document.documentElement, document.body].forEach(function (el) {
    if (!el) return;
    Object.keys(chatVars).forEach(function (name) { el.style.setProperty(name, chatVars[name]); });
  });

  if (themeSelect) themeSelect.value = theme;
  renderThemePresetGallery();
  if (userGoalBgInput) userGoalBgInput.value = uiSettings.chat.userGoalBg;
  if (userGoalColorInput) userGoalColorInput.value = uiSettings.chat.userGoalColor;
  if (aiReasoningBgInput) aiReasoningBgInput.value = uiSettings.chat.aiReasoningBg;
  if (aiReasoningColorInput) aiReasoningColorInput.value = uiSettings.chat.aiReasoningColor;
  if (aiResultBgInput) aiResultBgInput.value = uiSettings.chat.aiResultBg;
  if (aiResultColorInput) aiResultColorInput.value = uiSettings.chat.aiResultColor;

  const requestVerbosity = normalizeReasoningSummaryMode(
    uiSettings.reasoningSummary && uiSettings.reasoningSummary.requestVerbosity,
    true
  );
  const displayMode = normalizeReasoningSummaryMode(
    uiSettings.reasoningSummary && uiSettings.reasoningSummary.displayMode,
    true
  );
  if (reasoningSummaryVerbositySelect) reasoningSummaryVerbositySelect.value = requestVerbosity;
  if (reasoningSummaryDisplayModeSelect) reasoningSummaryDisplayModeSelect.value = displayMode;

  // Voice settings
  const v = uiSettings.voice || {};
  const voiceEnabledToggle = document.getElementById('voiceEnabledToggle');
  const voiceAutoSendToggle = document.getElementById('voiceAutoSendToggle');
  const voiceSpeakResponsesToggle = document.getElementById('voiceSpeakResponsesToggle');
  const voiceIdSelect = document.getElementById('voiceIdSelect');
  const voiceSpeedSlider = document.getElementById('voiceSpeedSlider');
  const voiceSpeedValue = document.getElementById('voiceSpeedValue');
  const voiceVadThresholdSlider = document.getElementById('voiceVadThresholdSlider');
  const voiceVadThresholdValue = document.getElementById('voiceVadThresholdValue');
  const voiceVadSilenceSlider = document.getElementById('voiceVadSilenceSlider');
  const voiceVadSilenceValue = document.getElementById('voiceVadSilenceValue');
  const voiceInputModeSelect = document.getElementById('voiceInputModeSelect');

  if (voiceEnabledToggle) voiceEnabledToggle.checked = !!v.enabled;
  if (voiceAutoSendToggle) voiceAutoSendToggle.checked = v.autoSend !== false;
  if (voiceSpeakResponsesToggle) voiceSpeakResponsesToggle.checked = v.speakResponses !== false;
  if (voiceIdSelect) voiceIdSelect.value = v.voiceId || '';
  if (voiceSpeedSlider) voiceSpeedSlider.value = v.speed || 1.0;
  if (voiceSpeedValue) voiceSpeedValue.textContent = (v.speed || 1.0).toFixed(1) + 'x';
  if (voiceVadThresholdSlider) voiceVadThresholdSlider.value = v.vadThreshold || 0.5;
  if (voiceVadThresholdValue) voiceVadThresholdValue.textContent = (v.vadThreshold || 0.5).toFixed(2);
  if (voiceVadSilenceSlider) voiceVadSilenceSlider.value = v.vadSilenceMs || 1200;
  if (voiceVadSilenceValue) voiceVadSilenceValue.textContent = (v.vadSilenceMs || 1200) + 'ms';
  if (voiceInputModeSelect) voiceInputModeSelect.value = v.inputMode || 'push_to_talk';

  // AI Response settings
  var aiResp = uiSettings.aiResponse || {};
  var readbackDetailSelect = document.getElementById('aiResponseReadbackDetailSelect');
  if (readbackDetailSelect) readbackDetailSelect.value = aiResp.readbackDetail || 'summary';

  var audioInputDevSel = document.getElementById('audioInputDeviceSelect');
  if (audioInputDevSel && v.audioInputDeviceId) audioInputDevSel.value = v.audioInputDeviceId;
  var audioOutputDevSel = document.getElementById('audioOutputDeviceSelect');
  if (audioOutputDevSel && v.audioOutputDeviceId) audioOutputDevSel.value = v.audioOutputDeviceId;

  // Show/hide voice mic button based on enabled state
  const micBtn = document.getElementById('voiceMicBtn');
  if (micBtn) micBtn.style.display = v.enabled ? 'inline-flex' : 'none';
}

// ---------------------------------------------------------------------------
// Settings is a full overlay (REQUIREMENTS 11p): a rail of sections, one
// section shown at a time, X / Esc / backdrop to leave. The rail is built
// from the sections that exist, so a new section needs no wiring here.
// ---------------------------------------------------------------------------
const SETTINGS_TAB_KEY = 'openfist_settings_tab_v1';

function settingsSections() {
  const content = document.getElementById('settingsContent');
  if (!content) return [];
  return Array.from(content.querySelectorAll(':scope > .settings-section'))
    .filter((section) => section.style.display !== 'none' && !section.hidden);
}

function settingsSectionLabel(section) {
  const heading = section.querySelector('h4');
  const text = (heading ? heading.textContent : 'Section').trim();
  // Leading emoji is the icon; the rest is the label.
  const match = text.match(/^(\p{Extended_Pictographic}\uFE0F?|[\u2600-\u27BF]\uFE0F?|&#\d+;)\s*(.*)$/u);
  if (match) return { icon: match[1], label: match[2] || text };
  return { icon: '', label: text };
}

function settingsTabId(section, index) {
  if (section.id) return section.id;
  const { label } = settingsSectionLabel(section);
  return 'tab-' + (label || String(index)).toLowerCase().replace(/[^a-z0-9]+/g, '-');
}

function showSettingsTab(id) {
  const sections = settingsSections();
  if (!sections.length) return;
  let target = sections.find((section, index) => settingsTabId(section, index) === id);
  if (!target) target = sections[0];
  sections.forEach((section) => section.classList.toggle('active', section === target));
  const nav = document.getElementById('settingsNav');
  if (nav) {
    Array.from(nav.querySelectorAll('button')).forEach((button) => {
      const active = button.dataset.tab === settingsTabId(target, sections.indexOf(target));
      button.classList.toggle('active', active);
      if (active && typeof button.scrollIntoView === 'function') {
        try { button.scrollIntoView({ block: 'nearest', inline: 'center' }); } catch (_) {}
      }
    });
  }
  const crumb = document.getElementById('settingsCrumb');
  if (crumb) crumb.textContent = settingsSectionLabel(target).label;
  const content = document.getElementById('settingsContent');
  if (content) content.scrollTop = 0;
  try { localStorage.setItem(SETTINGS_TAB_KEY, settingsTabId(target, sections.indexOf(target))); } catch (_) {}
  if (target.id === 'modelsSection' && typeof loadModelsList === 'function') loadModelsList();
  if (target.id === 'browserSection' && typeof loadBrowserPicker === 'function') loadBrowserPicker();
}

function buildSettingsNav() {
  const nav = document.getElementById('settingsNav');
  if (!nav) return;
  nav.innerHTML = '';
  settingsSections().forEach((section, index) => {
    const { icon, label } = settingsSectionLabel(section);
    const id = settingsTabId(section, index);
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.tab = id;
    if (icon) {
      const iconEl = document.createElement('span');
      iconEl.className = 'nav-icon';
      iconEl.textContent = icon;
      button.appendChild(iconEl);
    }
    const labelEl = document.createElement('span');
    labelEl.textContent = label;
    button.appendChild(labelEl);
    button.addEventListener('click', () => showSettingsTab(id));
    nav.appendChild(button);
  });
}

function openSettings(tabId) {
  if (!settingsOverlay || !settingsModal) return;
  settingsOverlay.style.display = 'block';
  settingsModal.style.display = '';
  settingsModal.classList.add('open');
  buildSettingsNav();
  let wanted = typeof tabId === 'string' ? tabId : '';
  if (!wanted) { try { wanted = localStorage.getItem(SETTINGS_TAB_KEY) || ''; } catch (_) {} }
  showSettingsTab(wanted);
  // Read the file fresh every time: another session, the installer, or a hand
  // edit may have changed it since this page loaded.
  if (typeof loadEnvSettings === 'function') loadEnvSettings();
}

function closeSettings() {
  if (!settingsOverlay || !settingsModal) return;
  settingsOverlay.style.display = 'none';
  settingsModal.classList.remove('open');
  settingsModal.style.display = '';
}

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && settingsModal && settingsModal.classList.contains('open')) {
    event.preventDefault();
    closeSettings();
  }
});

function saveChatHistory() {
  try {
    const capped = chatMessages.slice(-300);
    localStorage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify(capped));
  } catch (_) {
    // best effort
  }
}

function loadChatHistory() {
  const raw = safeJsonParse(localStorage.getItem(CHAT_HISTORY_STORAGE_KEY) || '', []);
  chatMessages = Array.isArray(raw) ? raw.slice(-300) : [];
  renderChatHistory();
}

function normalizeChatText(value) {
  return String(value || '').trim();
}

function escapeHtml(str) {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function cleanUrl(href) {
  try {
    var u = new URL(href);
    var host = u.hostname.toLowerCase();
    // For Google search, keep only 'q' and optional 'tbm' (search type: images, news, etc.)
    if ((host === 'www.google.com' || host === 'google.com') && u.pathname === '/search') {
      var q = u.searchParams.get('q');
      var tbm = u.searchParams.get('tbm');
      u.search = '';
      if (q) u.searchParams.set('q', q);
      if (tbm) u.searchParams.set('tbm', tbm);
      return u.toString();
    }
    // For Bing search, keep only 'q'
    if ((host === 'www.bing.com' || host === 'bing.com') && u.pathname === '/search') {
      var qb = u.searchParams.get('q');
      u.search = '';
      if (qb) u.searchParams.set('q', qb);
      return u.toString();
    }
    // For DuckDuckGo, keep only 'q'
    if (host === 'duckduckgo.com' || host === 'www.duckduckgo.com') {
      var qd = u.searchParams.get('q');
      u.search = '';
      if (qd) u.searchParams.set('q', qd);
      return u.toString();
    }
    // Strip universal tracking/session parameters from all other URLs
    ['utm_source','utm_medium','utm_campaign','utm_term','utm_content',
     'fbclid','gclid','gclsrc','dclid','gbraid','wbraid','msclkid','twclid',
     'sca_esv','sca_upv','emsg','sei','ie','oe','rlz','oq','aqs','sourceid',
     'gs_lp','gs_lcrp','sclient','ved','ei','sa','biw','bih','dpr'].forEach(function(p) {
       u.searchParams.delete(p);
    });
    return u.toString();
  } catch (e) {
    return href;
  }
}

function formatRichText(raw) {
  // Extract fenced code blocks before escaping HTML
  var codeSlots = [];
  var codePlaceholder = function(idx) { return '\x00CODE' + idx + '\x00'; };
  raw = raw.replace(/```(\w*)\n([\s\S]*?)```/g, function(_, lang, code) {
    var idx = codeSlots.length;
    codeSlots.push({ lang: lang || '', code: code.replace(/\n$/, '') });
    return codePlaceholder(idx);
  });

  // Extract workspace file links before escaping so backtick wrapping is handled
  var fileSlots = [];
  var filePlaceholder = function(idx) { return '\x00FILE' + idx + '\x00'; };
  raw = raw.replace(/`?(\/workspace\/[^\s<>"'`*\]\)]+)`?/g, function(full, wsPath) {
    var relPath = wsPath.replace(/^\/workspace\//, '').replace(/\*+$/, '').replace(/\.+$/, '');
    if (!relPath) return full;
    var idx = fileSlots.length;
    fileSlots.push(relPath);
    return filePlaceholder(idx);
  });

  // Extract math blocks before escaping HTML so LaTeX is preserved
  var mathSlots = [];
  var placeholder = function(idx) { return '\x00MATH' + idx + '\x00'; };
  // Block math: $$...$$
  raw = raw.replace(/\$\$([\s\S]+?)\$\$/g, function(_, tex) {
    var idx = mathSlots.length;
    mathSlots.push({ tex: tex.trim(), display: true });
    return placeholder(idx);
  });
  // §11ay: single-$ inline math is GONE, deliberately.
  //
  // 2026-09-12, reported with screenshots: a PowerShell answer rendered as
  //     $process = $_          ->   *process =_*        (serif italics)
  //     $windowHandle = ...    ->   *windowHandle =*
  // because `$process = $` is a perfectly good inline-math match, and KaTeX duly typeset it.
  // Every shell variable in this app is a $, and so is every price. On a desktop-automation
  // assistant whose whole job is PowerShell and bash, single-$ math is a liability that fires
  // constantly and pays off never. $$...$$ still renders, which is what real LaTeX uses for
  // display math anyway.

  let s = escapeHtml(raw);
  // URLs -> clickable links (http, https, ftp)
  s = s.replace(/(https?:\/\/[^\s<>"'`\]\)]+)/g, function(match) {
    // Un-escape HTML entities in href so browser gets a clean URL
    var href = match.replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>');
    // Strip trailing dots/ellipsis (truncation artifacts)
    href = href.replace(/\.{2,}$/, '');
    // Strip tracking/junk query parameters
    href = cleanUrl(href);
    // Truncate display text for readability
    var display = href.length > 80 ? href.substring(0, 77) + '...' : href;
    var safeHref;
    try { safeHref = encodeURI(decodeURI(href)); } catch (_) { safeHref = href; }
    return '<a href="' + safeHref + '" target="_blank" rel="noopener noreferrer" class="chat-link" title="' + href + '">' + display + '</a>';
  });
  // Horizontal rules: *** or --- on their own line
  s = s.replace(/^(\*{3,}|-{3,})$/gm, '<hr class="chat-hr">');
  // Blockquotes (the artifact gate's `> **Blocked:** ...` line) -- a callout, not a literal '>'
  s = s.replace(/^&gt;\s?(.+)$/gm, '<span class="chat-quote">$1</span>');
  // Markdown bold **text**
  s = s.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  // Unordered list items: lines starting with * or -
  s = s.replace(/^[*\-]\s+(.+)$/gm, '<span class="chat-list-item">\u2022 $1</span>');
  // Ordered list items: lines starting with 1. 2. etc.
  s = s.replace(/^(\d+)\.\s+(.+)$/gm, '<span class="chat-list-item">$1. $2</span>');
  // HTML details/summary pass-through (for collapsible sections)
  s = s.replace(/&lt;details&gt;/g, '<details>');
  s = s.replace(/&lt;\/details&gt;/g, '</details>');
  s = s.replace(/&lt;summary&gt;(.+?)&lt;\/summary&gt;/g, '<summary>$1</summary>');
  // Markdown italic *text* (but not inside bold)
  s = s.replace(/(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)/g, '<em>$1</em>');
  // Markdown inline code `text`
  s = s.replace(/`([^`]+?)`/g, '<code class="chat-inline-code">$1</code>');
  // Markdown headings: lines starting with # (up to ###)
  s = s.replace(/^(#{1,3})\s+(.+)$/gm, function(_, hashes, content) {
    var level = hashes.length;
    return '<strong class="chat-heading chat-heading-' + level + '">' + content + '</strong>';
  });

  // Restore fenced code blocks with syntax highlighting
  for (var ci = 0; ci < codeSlots.length; ci++) {
    var cslot = codeSlots[ci];
    var codeHtml = escapeHtml(cslot.code);
    var langClass = cslot.lang ? ' class="language-' + escapeHtml(cslot.lang) + '"' : '';
    var langLabel = cslot.lang ? '<span class="code-lang-label">' + escapeHtml(cslot.lang) + '</span>' : '';
    var copyBtn = '<button class="code-copy-btn" onclick="copyText(this.parentElement.querySelector(\'code\').textContent).catch(function(){}); this.textContent=\'Copied!\'; var b=this; setTimeout(function(){b.textContent=\'Copy\';},1500);">Copy</button>';
    var block = '<div class="code-block-wrapper">'
      + '<div class="code-block-header">' + langLabel + copyBtn + '</div>'
      + '<pre class="code-block"><code' + langClass + '>' + codeHtml + '</code></pre></div>';
    s = s.replace(escapeHtml(codePlaceholder(ci)), block);
  }

  // Restore math slots, rendering with KaTeX if available
  for (var i = 0; i < mathSlots.length; i++) {
    var slot = mathSlots[i];
    var rendered;
    if (typeof katex !== 'undefined') {
      try {
        rendered = katex.renderToString(slot.tex, { displayMode: slot.display, throwOnError: false });
      } catch (_) {
        rendered = escapeHtml(slot.tex);
      }
    } else {
      rendered = escapeHtml(slot.tex);
    }
    var wrapper = slot.display
      ? '<span class="chat-math-block">' + rendered + '</span>'
      : '<span class="chat-math-inline">' + rendered + '</span>';
    s = s.replace(escapeHtml(placeholder(i)), wrapper);
  }

  // Restore workspace file link slots
  for (var fi = 0; fi < fileSlots.length; fi++) {
    var relPath = fileSlots[fi];
    var ext = relPath.split('.').pop().toLowerCase();
    var icon = ({svg:'🖼️',png:'🖼️',jpg:'🖼️',jpeg:'🖼️',gif:'🖼️',webp:'🖼️',txt:'📄',md:'📄',json:'📄',csv:'📄',py:'📄',js:'📄',html:'📄',css:'📄',sh:'📄',ps1:'📄',pdf:'📄'})[ext] || '📁';
    var fileHref = '/api/files/download?path=' + encodeURIComponent(relPath);
    var fileLink = '<a href="' + fileHref + '" target="_blank" class="chat-file-link" title="Download /workspace/' + escapeHtml(relPath) + '">' + icon + ' ' + escapeHtml(relPath) + '</a>';
    s = s.replace(escapeHtml(filePlaceholder(fi)), fileLink);
  }
  return s;
}

// Highlight code blocks after rendering
function highlightCodeBlocks() {
  if (typeof hljs === 'undefined') return;
  document.querySelectorAll('.code-block code').forEach(function(block) {
    if (!block.dataset.highlighted) {
      hljs.highlightElement(block);
      block.dataset.highlighted = 'true';
    }
  });
}

function renderChatHistory() {
  if (!chatHistory) return;
  clearElement(chatHistory);

  if (!chatMessages.length) {
    const empty = document.createElement('div');
    empty.className = 'chat-empty';
    empty.textContent = 'No chat history yet. Enter a Goal below to start.';
    chatHistory.appendChild(empty);
    return;
  }

  // Find the index of the last ai_result for the regenerate button
  let lastAiResultIdx = -1;
  chatMessages.forEach((item, idx) => {
    if (String(item.role || '') === 'ai_result') lastAiResultIdx = idx;
  });

  // Consecutive reasoning/system rows collapse into one "Thinking" block. On 2026-09-06 a
  // song request rendered as eight near-identical AI REASONING rows between the goal and the
  // result -- on a phone that is three screens of scrolling to find the answer. The steps are
  // kept (expand to read them) but the transcript reads goal -> answer.
  const groups = [];
  chatMessages.forEach((item, idx) => {
    const role = String(item.role || 'system');
    const quiet = role === 'ai_reasoning' || role === 'system';
    const last = groups[groups.length - 1];
    if (quiet && last && last.kind === 'thinking') { last.items.push({ item, idx }); return; }
    groups.push(quiet ? { kind: 'thinking', items: [{ item, idx }] } : { kind: 'message', item, idx });
  });
  const isLastGroupThinking = groups.length && groups[groups.length - 1].kind === 'thinking';

  const fmtTime = function(ts) {
    const d = ts ? new Date(String(ts)) : null;
    return (d && !Number.isNaN(d.getTime())) ? d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : '';
  };

  groups.forEach((group, gi) => {
    if (group.kind === 'thinking') {
      const n = group.items.length;
      const details = document.createElement('details');
      details.className = 'chat-thinking';
      // While the run is still going, the newest step stays visible as a one-liner so the
      // block is live status, not a closed box. Once a result lands it folds up.
      const stillRunning = isLastGroupThinking && gi === groups.length - 1;
      if (stillRunning) details.open = false;
      const summary = document.createElement('summary');
      const lastItem = group.items[n - 1].item;
      const lastText = String(lastItem.text || '').replace(/^[\u2022\u2022\s]*/, '').replace(/\s+/g, ' ').trim();
      summary.innerHTML = '<span class="chat-thinking-label">' + (stillRunning ? 'Working' : 'Thinking') + '</span>'
        + '<span class="chat-thinking-count">' + n + (n === 1 ? ' step' : ' steps') + '</span>'
        + '<span class="chat-thinking-last">' + escapeHtml(lastText).slice(0, 140) + '</span>';
      details.appendChild(summary);
      group.items.forEach(({ item }) => {
        const row = document.createElement('div');
        row.className = 'chat-thinking-row chat-' + String(item.role || 'system');
        row.innerHTML = '<span class="chat-time">' + fmtTime(item.ts) + '</span>'
          + '<span class="chat-thinking-text">' + formatRichText(String(item.text || '')) + '</span>';
        details.appendChild(row);
      });
      chatHistory.appendChild(details);
      return;
    }

    const item = group.item, idx = group.idx;
    const line = document.createElement('div');
    const role = String(item.role || 'system');
    line.className = 'chat-line chat-' + role;

    // One small header line -- who, when -- then the message at full width. The old
    // three-column grid (label | time | bubble) gave the bubble 40% of a phone.
    const head = document.createElement('div');
    head.className = 'chat-head';
    const roleTag = document.createElement('span');
    roleTag.className = 'chat-role';
    if (role === 'user') roleTag.textContent = 'You';
    else if (role === 'ai_result') roleTag.textContent = 'Open Fist';
    else roleTag.textContent = 'System';
    const timeTag = document.createElement('span');
    timeTag.className = 'chat-time';
    timeTag.textContent = fmtTime(item.ts);
    head.appendChild(roleTag);
    head.appendChild(timeTag);

    const text = document.createElement('div');
    text.className = 'chat-text';
    text.innerHTML = formatRichText(String(item.text || ''));

    // Action buttons — Edit + Copy, right side of the footer row
    const actions = document.createElement('div');
    actions.className = 'chat-actions';
    if (role === 'user') {
      const editBtn = document.createElement('button');
      editBtn.className = 'chat-action-btn';
      editBtn.textContent = '✏️ Edit';
      editBtn.title = 'Edit this message';
      editBtn.onclick = function() { editChatMessage(idx); };
      actions.appendChild(editBtn);
    }
    const copyBtn = document.createElement('button');
    copyBtn.className = 'chat-action-btn';
    copyBtn.textContent = '📋';
    copyBtn.title = 'Copy message';
    copyBtn.onclick = function() {
      copyText(item.text).then(function() {
        copyBtn.textContent = '✓';
        setTimeout(function() { copyBtn.textContent = '📋'; }, 1500);
      }).catch(function() {
        copyBtn.textContent = '✗';
        setTimeout(function() { copyBtn.textContent = '📋'; }, 1500);
      });
    };
    actions.appendChild(copyBtn);

    // Footer row: Regenerate (left, last reply only) and Edit/Copy (right). Flow layout —
    // the buttons never overlap the bubble text.
    const foot = document.createElement('div');
    foot.className = 'chat-foot';
    if (role === 'ai_result' && idx === lastAiResultIdx) {
      const regenWrap = document.createElement('div');
      regenWrap.className = 'chat-regen';
      const regenBtn = document.createElement('button');
      regenBtn.className = 'chat-action-btn';
      regenBtn.textContent = '🔄 Regenerate';
      regenBtn.title = 'Regenerate this response';
      regenBtn.onclick = function() { regenerateResponse(idx); };
      regenWrap.appendChild(regenBtn);
      foot.appendChild(regenWrap);
    }
    foot.appendChild(actions);

    line.appendChild(head);
    line.appendChild(text);
    line.appendChild(foot);
    chatHistory.appendChild(line);
  });

  // §11at: only follow the conversation when the reader is already at the bottom. Yanking the
  // view down mid-sentence because a token arrived is what made this feel like a log, not a chat.
  if (window.__ofStickToBottom !== false) {
    chatHistory.scrollTop = chatHistory.scrollHeight;
  } else if (window.__ofShowJumpLatest) {
    window.__ofShowJumpLatest();
  }
  highlightCodeBlocks();
}

function editChatMessage(idx) {
  if (idx < 0 || idx >= chatMessages.length) return;
  var msg = chatMessages[idx];
  var newText = prompt('Edit message:', msg.text);
  if (newText !== null && newText.trim()) {
    msg.text = newText.trim();
    msg.ts = new Date().toISOString();
    renderChatHistory();
    saveChatHistory();
    // Re-submit as a new goal
    var goalInput = document.getElementById('goal');
    if (goalInput) goalInput.value = newText.trim();
  }
}

function regenerateResponse(idx) {
  // Find the last user message before this response
  var userGoal = '';
  for (var i = idx - 1; i >= 0; i--) {
    if (chatMessages[i].role === 'user') {
      userGoal = chatMessages[i].text;
      break;
    }
  }
  if (!userGoal) return;
  // Remove messages from this index onward
  chatMessages.splice(idx);
  renderChatHistory();
  saveChatHistory();
  // Re-submit the goal
  var goalInput = document.getElementById('goal');
  if (goalInput) {
    goalInput.value = userGoal;
    var runBtn = document.getElementById('runAgentBtn');
    if (runBtn && !runBtn.disabled) runBtn.click();
  }
}

function addChatMessage(role, text, options = {}) {
  const normalized = normalizeChatText(text);
  if (!normalized) return;

  const mergeWithLast = Boolean(options.mergeWithLast);
  if (mergeWithLast && chatMessages.length) {
    const last = chatMessages[chatMessages.length - 1];
    if (last && last.role === role) {
      last.text = normalized;
      last.ts = new Date().toISOString();
      renderChatHistory();
      saveChatHistory();
      return;
    }
  }

  chatMessages.push({
    role,
    text: normalized,
    ts: new Date().toISOString(),
  });

  if (chatMessages.length > 300) {
    chatMessages = chatMessages.slice(-300);
  }

  renderChatHistory();
  saveChatHistory();

  // Persist to server-side conversation
  if (typeof saveMessageToServer === 'function') {
    try { saveMessageToServer(role, normalized); } catch (_) {}
  }
}

function appendSystemMessage(text, options = {}) {
  // once: do not stack the same notice -- a failure that repeats on every tap is one fact.
  if (options.once && chatMessages.length) {
    const last = chatMessages[chatMessages.length - 1];
    if (last && last.role === 'system' && normalizeChatText(last.text) === normalizeChatText(text)) return;
  }
  addChatMessage('system', text);
}

function normalizeReasoningSummaryMode(value, allowAuto = true) {
  const raw = String(value || '').trim().toLowerCase();
  const aliases = {
    short: 'concise',
    brief: 'concise',
    compact: 'concise',
    concise: 'concise',
    normal: 'balanced',
    default: 'balanced',
    standard: 'balanced',
    balanced: 'balanced',
    verbose: 'detailed',
    full: 'detailed',
    detailed: 'detailed',
    server: 'server',
    auto: 'auto'
  };
  const normalized = aliases[raw] || '';
  if (normalized === 'server' || normalized === 'auto') {
    return allowAuto ? normalized : 'balanced';
  }
  if (normalized === 'concise' || normalized === 'balanced' || normalized === 'detailed') {
    return normalized;
  }
  return allowAuto ? 'auto' : 'balanced';
}

function buildReasoningSummaryFallbackText(summary, mode) {
  const safeSummary = (summary && typeof summary === 'object') ? summary : {};
  const intent = String(safeSummary.intent || 'working').trim() || 'working';
  const hypothesis = String(safeSummary.hypothesis || '').trim();
  const nextAction = String(safeSummary.next_action || '').trim();
  const action = String(safeSummary.action || '').trim();
  const evidence = String(safeSummary.evidence || '').trim();
  const fallbackReason = String(safeSummary.fallback_reason || '').trim();
  const blocker = String(safeSummary.blocker || '').trim();
  const stepRaw = safeSummary.step;
  const maxStepsRaw = safeSummary.max_steps;
  const step = Number.isFinite(Number(stepRaw)) ? Math.max(0, Math.trunc(Number(stepRaw))) : null;
  const maxSteps = Number.isFinite(Number(maxStepsRaw)) ? Math.max(0, Math.trunc(Number(maxStepsRaw))) : null;
  const progress = (step !== null && maxSteps !== null && maxSteps > 0)
    ? (String(step) + '/' + String(maxSteps))
    : (step !== null ? String(step) : '');
  const confidence = safeSummary.confidence;
  const status = blocker ? 'blocked' : (fallbackReason ? 'recovering' : 'in_progress');

  if (mode === 'concise') {
    const conciseFocus = nextAction || action || hypothesis || 'continue execution';
    const concisePrefix = progress ? (progress + ' ') : '';
    return '[' + status + '] ' + concisePrefix + intent + ' → ' + conciseFocus + ' (confidence=' + String(confidence ?? '-') + ')';
  }

  if (mode === 'detailed') {
    const lines = [
      'Reasoning summary',
      '- Status: ' + status,
      '- Intent: ' + intent,
    ];
    if (progress) lines.push('- Progress: ' + progress);
    if (action) lines.push('- Current action: ' + action);
    if (hypothesis) lines.push('- Current hypothesis: ' + hypothesis);
    if (nextAction) lines.push('- Next action: ' + nextAction);
    if (evidence) lines.push('- Evidence signal: ' + evidence);
    if (fallbackReason) lines.push('- Recovery context: ' + fallbackReason);
    if (blocker) lines.push('- Blocker: ' + blocker);
    lines.push('- Confidence: ' + String(confidence ?? '-'));
    lines.push('- Visibility: safe reasoning summary (no chain-of-thought details).');
    return lines.join('\n');
  }

  const bits = ['Status: ' + status, 'Intent: ' + intent];
  if (progress) bits.push('Progress: ' + progress);
  if (action) bits.push('Action: ' + action);
  if (hypothesis) bits.push('Hypothesis: ' + hypothesis);
  if (nextAction) bits.push('Next: ' + nextAction);
  if (evidence) bits.push('Evidence: ' + evidence);
  if (fallbackReason) bits.push('Recovery: ' + fallbackReason);
  if (blocker) bits.push('Blocker: ' + blocker);
  bits.push('Confidence: ' + String(confidence ?? '-'));
  return bits.join(' | ');
}

function resolveReasoningSummaryEventText(payload) {
  const safePayload = (payload && typeof payload === 'object') ? payload : {};
  const summary = (safePayload.summary && typeof safePayload.summary === 'object') ? safePayload.summary : {};
  const templates = (safePayload.templates && typeof safePayload.templates === 'object') ? safePayload.templates : {};

  const eventVerbosity = normalizeReasoningSummaryMode(safePayload.verbosity, false);
  const requestVerbosity = normalizeReasoningSummaryMode(
    uiSettings.reasoningSummary && uiSettings.reasoningSummary.requestVerbosity,
    true
  );
  const displayMode = normalizeReasoningSummaryMode(
    uiSettings.reasoningSummary && uiSettings.reasoningSummary.displayMode,
    true
  );

  let resolvedMode = displayMode;
  if (resolvedMode === 'auto') {
    resolvedMode = eventVerbosity || (requestVerbosity === 'auto' ? 'balanced' : requestVerbosity);
  }

  if (resolvedMode !== 'server') {
    const candidate = templates[resolvedMode];
    if (typeof candidate === 'string' && candidate.trim()) {
      return candidate.trim();
    }
    return buildReasoningSummaryFallbackText(summary, resolvedMode);
  }

  const payloadText = String(safePayload.text || '').trim();
  if (payloadText) {
    return payloadText;
  }
  return buildReasoningSummaryFallbackText(summary, eventVerbosity || 'balanced');
}


// =====================================================================
// §11aw — theme presets, the way a terminal has profiles
// =====================================================================
// "We have light and dark, which is great, but the settings are spread out. It would be awesome
// to get some single click themes that are by default, very popular, similar to customizing the
// terminal on a Mac." (2026-09-12)
//
// A preset is SEVEN seed colours, not forty tokens. Forty hand-written tokens per theme is forty
// chances to forget one, twelve times over -- and the one you forget is invisible until someone
// opens the panel it belongs to. deriveThemeTokens() computes every token from the seeds, so a
// new theme is one short line and can never be half-finished.
const THEME_PRESETS = [
  { id: 'openfist-dark',   name: 'Open Fist',       base: 'dark',
    bg: '#0a0d14', panel: '#12161f', text: '#e6e9ef', muted: '#8b94a7',
    accent: '#5e6ad2', success: '#3dd68c', warn: '#f5a524', danger: '#f0616d' },
  { id: 'openfist-light',  name: 'Open Fist Light', base: 'light',
    bg: '#f7f8fa', panel: '#ffffff', text: '#1c2027', muted: '#5b6472',
    accent: '#4f5abd', success: '#128a58', warn: '#a96a06', danger: '#c0303c' },
  { id: 'dracula',         name: 'Dracula',         base: 'dark',
    bg: '#282a36', panel: '#343746', text: '#f8f8f2', muted: '#9aa0b5',
    accent: '#bd93f9', success: '#50fa7b', warn: '#f1fa8c', danger: '#ff5555' },
  { id: 'nord',            name: 'Nord',            base: 'dark',
    bg: '#2e3440', panel: '#3b4252', text: '#d8dee9', muted: '#8893a5',
    accent: '#88c0d0', success: '#a3be8c', warn: '#ebcb8b', danger: '#bf616a' },
  { id: 'solarized-dark',  name: 'Solarized Dark',  base: 'dark',
    bg: '#002b36', panel: '#073642', text: '#93a1a1', muted: '#657b83',
    accent: '#268bd2', success: '#859900', warn: '#b58900', danger: '#dc322f' },
  { id: 'solarized-light', name: 'Solarized Light', base: 'light',
    bg: '#fdf6e3', panel: '#eee8d5', text: '#073642', muted: '#657b83',
    accent: '#268bd2', success: '#859900', warn: '#b58900', danger: '#dc322f' },
  { id: 'gruvbox-dark',    name: 'Gruvbox',         base: 'dark',
    bg: '#282828', panel: '#3c3836', text: '#ebdbb2', muted: '#a89984',
    accent: '#83a598', success: '#b8bb26', warn: '#fabd2f', danger: '#fb4934' },
  { id: 'monokai',         name: 'Monokai',         base: 'dark',
    bg: '#272822', panel: '#3e3d32', text: '#f8f8f2', muted: '#a6a28c',
    accent: '#66d9ef', success: '#a6e22e', warn: '#e6db74', danger: '#f92672' },
  { id: 'one-dark',        name: 'One Dark',        base: 'dark',
    bg: '#282c34', panel: '#21252b', text: '#abb2bf', muted: '#7f8798',
    accent: '#61afef', success: '#98c379', warn: '#e5c07b', danger: '#e06c75' },
  { id: 'tokyo-night',     name: 'Tokyo Night',     base: 'dark',
    bg: '#1a1b26', panel: '#24283b', text: '#c0caf5', muted: '#7f87ad',
    accent: '#7aa2f7', success: '#9ece6a', warn: '#e0af68', danger: '#f7768e' },
  { id: 'catppuccin',      name: 'Catppuccin',      base: 'dark',
    bg: '#1e1e2e', panel: '#313244', text: '#cdd6f4', muted: '#9399b2',
    accent: '#89b4fa', success: '#a6e3a1', warn: '#f9e2af', danger: '#f38ba8' },
  { id: 'homebrew',        name: 'Homebrew',        base: 'dark',
    bg: '#000000', panel: '#0d1a0d', text: '#28c728', muted: '#1d8f1d',
    accent: '#33ff33', success: '#33ff33', warn: '#cccc33', danger: '#ff5f5f' },
  { id: 'novel',           name: 'Novel',           base: 'light',
    bg: '#dfdbc3', panel: '#efeada', text: '#3b2322', muted: '#7b6a55',
    accent: '#77714f', success: '#5a6b2f', warn: '#9a6b20', danger: '#8f3a2f' },
  { id: 'github-light',    name: 'GitHub Light',    base: 'light',
    bg: '#ffffff', panel: '#f6f8fa', text: '#1f2328', muted: '#636c76',
    accent: '#0969da', success: '#1a7f37', warn: '#9a6700', danger: '#cf222e' }
];

function themePresetById(id) {
  for (var i = 0; i < THEME_PRESETS.length; i++) {
    if (THEME_PRESETS[i].id === id) return THEME_PRESETS[i];
  }
  return null;
}

// --- the small amount of colour maths the derivation needs ----------------
function hexToRgb(hex) {
  var h = String(hex || '').trim().replace('#', '');
  if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
  var n = parseInt(h, 16);
  if (isNaN(n) || h.length !== 6) return { r: 0, g: 0, b: 0 };
  return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 };
}

function rgbToHex(c) {
  var f = function (v) {
    var x = Math.max(0, Math.min(255, Math.round(v))).toString(16);
    return x.length === 1 ? '0' + x : x;
  };
  return '#' + f(c.r) + f(c.g) + f(c.b);
}

function mixHex(a, b, amount) {
  var x = hexToRgb(a), y = hexToRgb(b), t = Math.max(0, Math.min(1, amount));
  return rgbToHex({ r: x.r + (y.r - x.r) * t, g: x.g + (y.g - x.g) * t, b: x.b + (y.b - x.b) * t });
}

function alphaHex(hex, alpha) {
  var c = hexToRgb(hex);
  return 'rgba(' + c.r + ', ' + c.g + ', ' + c.b + ', ' + alpha + ')';
}

// WCAG relative luminance and contrast ratio -- the real formula, not a BT.601 approximation.
// The approximation picked black text on Solarized's #268bd2 at 2.5:1, which is unreadable; a
// mid-tone accent is exactly where a threshold guess fails, because NEITHER black nor white
// clears 4.5:1 on it.
function relativeLuminance(hex) {
  var c = hexToRgb(hex);
  var channel = function (v) {
    v = v / 255;
    return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  };
  return 0.2126 * channel(c.r) + 0.7152 * channel(c.g) + 0.0722 * channel(c.b);
}

function contrastRatio(a, b) {
  var l1 = relativeLuminance(a), l2 = relativeLuminance(b);
  return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}

function readableOn(hex) {
  return contrastRatio('#ffffff', hex) >= contrastRatio('#101010', hex) ? '#ffffff' : '#101010';
}

// The primary button is readable on EVERY theme, including ones whose accent is a mid-tone that
// neither black nor white can sit on. Pick the better of the two, then walk the BACKGROUND away
// from it until the pair clears 4.5:1. --accent itself is left alone, so borders, rings and links
// still show the theme's real colour.
function accessibleButtonPair(accent) {
  var fg = readableOn(accent);
  var towards = fg === '#ffffff' ? '#000000' : '#ffffff';
  var bg = accent;
  for (var step = 0; step < 12 && contrastRatio(fg, bg) < 4.5; step++) {
    bg = mixHex(accent, towards, 0.06 * (step + 1));
  }
  return { bg: bg, fg: fg };
}

function deriveThemeTokens(preset) {
  var dark = preset.base !== 'light';
  var lighten = function (hex, amount) { return mixHex(hex, '#ffffff', amount); };
  var darken = function (hex, amount) { return mixHex(hex, '#000000', amount); };

  // Named by DIRECTION, not by "more/less contrast". The first version had one helper that meant
  // "toward the foreground", which on a light theme means toward black -- so --input-bg came out
  // as dark grey and Solarized Light rendered a mud-brown composer. Each token now says plainly
  // which way it goes on each base.
  var buttonPair = accessibleButtonPair(preset.accent);
  var raised = dark ? lighten(preset.panel, 0.06) : lighten(preset.panel, 0.55);
  var border = dark ? lighten(preset.panel, 0.14) : darken(preset.panel, 0.12);

  return {
    '--bg': preset.bg,
    '--bg-subtle': dark ? mixHex(preset.bg, preset.panel, 0.5) : darken(preset.bg, 0.03),
    '--panel-bg': preset.panel,
    '--panel-bg-raised': raised,
    '--surface-muted': dark ? mixHex(preset.bg, preset.panel, 0.35) : darken(preset.bg, 0.04),
    '--panel-border': border,
    '--hairline': dark ? 'rgba(255, 255, 255, 0.07)' : 'rgba(0, 0, 0, 0.08)',

    '--text': preset.text,
    '--text-strong': dark ? lighten(preset.text, 0.25) : darken(preset.text, 0.25),
    '--muted': preset.muted,
    '--muted-dim': dark ? darken(preset.muted, 0.22) : lighten(preset.muted, 0.22),

    '--accent': preset.accent,
    '--accent-hover': dark ? lighten(preset.accent, 0.14) : darken(preset.accent, 0.10),
    '--accent-active': darken(preset.accent, dark ? 0.12 : 0.20),
    '--accent-soft': alphaHex(preset.accent, dark ? 0.16 : 0.12),
    '--accent-text': dark ? lighten(preset.accent, 0.30) : darken(preset.accent, 0.18),
    '--ring': alphaHex(preset.accent, 0.45),

    '--success': preset.success,
    '--success-soft': alphaHex(preset.success, dark ? 0.14 : 0.16),
    '--warn': preset.warn,
    '--warn-soft': alphaHex(preset.warn, dark ? 0.14 : 0.16),
    '--danger': preset.danger,
    '--danger-soft': alphaHex(preset.danger, dark ? 0.14 : 0.16),

    // An input sits BELOW the panel on a dark theme and ABOVE it on a light one -- that is what
    // makes it read as an input either way.
    '--input-bg': dark ? darken(preset.panel, 0.28) : lighten(preset.panel, 0.6),
    '--input-border': dark ? lighten(preset.panel, 0.18) : darken(preset.panel, 0.16),
    '--terminal-bg': dark ? darken(preset.bg, 0.25) : lighten(preset.panel, 0.35),
    '--terminal-border': border,

    '--button-bg': buttonPair.bg,
    '--button-text': buttonPair.fg,
    '--button-border': 'transparent',
    '--button-bg-hover': buttonPair.fg === '#ffffff'
      ? darken(buttonPair.bg, 0.10)
      : lighten(buttonPair.bg, 0.12)
  };
}

// The six chat colours a preset also owns, so picking a profile styles the transcript too --
// that is the whole point of a profile. They stay editable afterwards.
function deriveThemeChatColors(preset) {
  var dark = preset.base !== 'light';
  var toward = dark ? '#ffffff' : '#000000';
  return {
    userGoalBg: mixHex(preset.panel, preset.accent, dark ? 0.16 : 0.1),
    userGoalColor: preset.text,
    aiReasoningBg: mixHex(preset.bg, preset.panel, 0.6),
    aiReasoningColor: preset.muted,
    aiResultBg: mixHex(preset.panel, preset.success, dark ? 0.14 : 0.16),
    aiResultColor: dark ? mixHex(preset.success, toward, 0.35) : mixHex(preset.success, '#000000', 0.35)
  };
}

function applyThemePresetTokens(presetId) {
  var preset = themePresetById(presetId) || THEME_PRESETS[0];
  var tokens = deriveThemeTokens(preset);
  // On BODY as well as :root, and this is not belt-and-braces. The stylesheet carries a
  // `body[data-theme="light"] { --bg: … }` block, and for anything inside body that block is a
  // nearer ancestor than :root -- so a light preset set only on :root was overruled and every
  // light theme rendered in Open Fist Light's greys. An inline style on body outranks it.
  var targets = [document.documentElement, document.body];
  for (var t = 0; t < targets.length; t++) {
    if (!targets[t]) continue;
    for (var name in tokens) {
      if (Object.prototype.hasOwnProperty.call(tokens, name)) targets[t].style.setProperty(name, tokens[name]);
    }
  }
  return preset;
}

function applyThemePreset(presetId) {
  var preset = themePresetById(presetId);
  if (!preset) return;
  uiSettings.themePreset = preset.id;
  uiSettings.theme = preset.base;
  // A profile sets the transcript colours too. Picking "Dracula" and getting the old green result
  // bubbles would not be Dracula.
  uiSettings.chat = deriveThemeChatColors(preset);
  applyUiSettings();
  saveUiSettings();
  renderThemePresetGallery();
}

function renderThemePresetGallery() {
  var host = document.getElementById('themePresetGallery');
  if (!host) return;
  host.innerHTML = '';
  THEME_PRESETS.forEach(function (preset) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'theme-swatch' + (uiSettings.themePreset === preset.id ? ' is-active' : '');
    btn.setAttribute('aria-pressed', uiSettings.themePreset === preset.id ? 'true' : 'false');
    btn.title = preset.name + ' (' + preset.base + ')';
    // A one-click theme has to be judged at a glance, so the swatch is the theme: its own
    // background, its own panel, its own text and accent.
    btn.style.background = preset.bg;
    btn.style.borderColor = mixHex(preset.panel, preset.base === 'light' ? '#000000' : '#ffffff', 0.16);
    btn.innerHTML =
      '<span class="theme-swatch-dots">' +
        '<i style="background:' + preset.panel + '"></i>' +
        '<i style="background:' + preset.accent + '"></i>' +
        '<i style="background:' + preset.success + '"></i>' +
        '<i style="background:' + preset.danger + '"></i>' +
      '</span>' +
      '<span class="theme-swatch-name" style="color:' + preset.text + '"></span>';
    btn.querySelector('.theme-swatch-name').textContent = preset.name;
    btn.addEventListener('click', function () { applyThemePreset(preset.id); });
    host.appendChild(btn);
  });
}

function applyThemeSetting(theme) {
  // The Light/Dark select is still here and still works; it now means "the default profile of
  // that base", so the two controls can never disagree about which mode is on.
  var wanted = theme === 'light' ? 'light' : 'dark';
  var current = themePresetById(uiSettings.themePreset);
  if (current && current.base === wanted) return;
  applyThemePreset(wanted === 'light' ? 'openfist-light' : 'openfist-dark');
}

function applyChatStyleSetting(key, value) {
  if (!uiSettings.chat || !(key in uiSettings.chat)) return;
  uiSettings.chat[key] = String(value || '').trim() || uiSettings.chat[key];
  applyUiSettings();
  saveUiSettings();
}

function applyReasoningSummarySetting(key, value) {
  if (!uiSettings.reasoningSummary || !Object.prototype.hasOwnProperty.call(uiSettings.reasoningSummary, key)) {
    return;
  }

  const normalizedValue = normalizeReasoningSummaryMode(
    value,
    true
  );

  if (key === 'requestVerbosity') {
    uiSettings.reasoningSummary.requestVerbosity = normalizedValue;
  } else if (key === 'displayMode') {
    if (normalizedValue === 'auto') {
      uiSettings.reasoningSummary.displayMode = 'server';
    } else {
      uiSettings.reasoningSummary.displayMode = normalizedValue;
    }
  }

  applyUiSettings();
  saveUiSettings();
}

function resetChatStyleSettings() {
  uiSettings.chat = JSON.parse(JSON.stringify(DEFAULT_UI_SETTINGS.chat));
  applyUiSettings();
  saveUiSettings();
}

function resetReasoningSummarySettings() {
  uiSettings.reasoningSummary = JSON.parse(JSON.stringify(DEFAULT_UI_SETTINGS.reasoningSummary));
  applyUiSettings();
  saveUiSettings();
}

// =========================================================================
// Voice System — mic capture, VAD, STT, TTS, WebSocket streaming
// =========================================================================
const VoiceSystem = (function() {
  let mediaStream = null;
  let audioContext = null;
  let mediaRecorder = null;
  let voiceWs = null;
  let isListening = false;
  let isSpeaking = false;        // VAD: user is speaking
  let isTtsPlaying = false;      // TTS audio is playing
  // 11br: while our reply plays through the speaker -- and for a tail after -- the mic hears US.
  // Nothing captured then is the user. Enforced here (chunks are not sent) AND on the server
  // (it is told tts_playing true/false), so a lost message on either side cannot reopen the loop.
  const MIC_MUTE_TAIL_MS = 800;
  // 11ct: a tts_start whose tts_end never came (a closed socket, a playback that never fired
  // onended) left isTtsPlaying true for the life of the page: every later session connected and
  // sent nothing. The mute is per session (reset on start/stop) and never outlives the safety cap.
  const MIC_MUTE_SAFETY_MS = 120000;
  let micMutedUntil = 0;
  let ttsPlayingSince = 0;
  let silenceNoteShown = false;
  function micIsMuted() {
    if (isTtsPlaying && ttsPlayingSince && Date.now() - ttsPlayingSince > MIC_MUTE_SAFETY_MS) {
      console.warn('[Voice] TTS mute exceeded the safety cap; unmuting the mic');
      isTtsPlaying = false;
    }
    return isTtsPlaying || Date.now() < micMutedUntil;
  }
  function tellServerTtsPlaying(playing) {
    if (!playing) micMutedUntil = Date.now() + MIC_MUTE_TAIL_MS;
    try {
      if (voiceWs && voiceWs.readyState === WebSocket.OPEN) {
        voiceWs.send(JSON.stringify({ type: 'tts_playing', playing: !!playing }));
      }
    } catch (_) {}
  }
  let recordedChunks = [];
  let availableVoices = [];
  let voiceServiceAvailable = false;
  let pushToTalkActive = false;
  let ttsQueue = [];
  let ttsPlaying = false;

  // Audio playback
  let playbackContext = null;

  function getWsUrl() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    return proto + '//' + location.host + '/ws/voice';
  }

  async function checkVoiceService() {
    try {
      const resp = await fetch('/api/voice/voices', { signal: AbortSignal.timeout(5000) });
      if (resp.ok) {
        const data = await resp.json();
        availableVoices = data.voices || [];
        voiceServiceAvailable = true;
        return true;
      }
    } catch (_) {}
    voiceServiceAvailable = false;
    return false;
  }

  async function loadVoices() {
    try {
      const resp = await fetch('/api/voice/voices');
      if (resp.ok) {
        const data = await resp.json();
        availableVoices = data.voices || [];
        voiceServiceAvailable = true;
        populateVoiceSelect();
      }
    } catch (_) {
      voiceServiceAvailable = false;
    }
  }

  function populateVoiceSelect() {
    const sel = document.getElementById('voiceIdSelect');
    if (!sel) return;
    sel.innerHTML = '';
    // Grouped by gender rather than a flat list with the gender in brackets: the point of
    // having male and female voices is being able to pick between them at a glance.
    const groups = { female: [], male: [], other: [] };
    availableVoices.forEach(function(v) {
      const g = (v.gender || '').toLowerCase();
      (groups[g] || groups.other).push(v);
    });
    [['female', 'Female voices'], ['male', 'Male voices'], ['other', 'Other voices']].forEach(function(pair) {
      const list = groups[pair[0]];
      if (!list.length) return;
      const og = document.createElement('optgroup');
      og.label = pair[1];
      list.forEach(function(v) {
        const opt = document.createElement('option');
        opt.value = v.id;
        opt.textContent = v.name + ' \u2014 ' + v.language + ', ' + v.quality;
        og.appendChild(opt);
      });
      sel.appendChild(og);
    });
    sel.value = uiSettings.voice.voiceId || '';
    if (!sel.value && availableVoices.length) sel.value = availableVoices[0].id;
  }

  // A voice is something you hear, not a label you read. Play a sentence in whichever voice
  // is currently selected, without changing the saved setting until they choose it.
  let previewAudio = null;
  async function previewSelectedVoice() {
    const sel = document.getElementById('voiceIdSelect');
    const btn = document.getElementById('voicePreviewBtn');
    if (!sel || !sel.value) return;
    if (previewAudio) { try { previewAudio.pause(); } catch (_) {} previewAudio = null; }
    if (btn) { btn.disabled = true; btn.textContent = '\u2026'; }
    try {
      const resp = await fetch('/api/voice/synthesize', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          text: 'Hi, this is how I sound. I can read your replies out loud in this voice.',
          voice: sel.value,
          speed: uiSettings.voice.speed || 1.0,
        }),
      });
      if (!resp.ok) throw new Error('voice service answered ' + resp.status);
      const blob = await resp.blob();
      previewAudio = new Audio(URL.createObjectURL(blob));
      previewAudio.onended = function() { if (btn) { btn.disabled = false; btn.textContent = '\u25B6 Preview'; } };
      await previewAudio.play();
    } catch (e) {
      if (btn) { btn.disabled = false; btn.textContent = '\u25B6 Preview'; }
      addChatMessage('system', '\u274c Could not preview that voice: ' + e);
    }
  }
  document.addEventListener('DOMContentLoaded', function() {
    const btn = document.getElementById('voicePreviewBtn');
    if (btn) btn.addEventListener('click', previewSelectedVoice);
  });

  // --- Microphone Capture ---
  async function enumerateAudioDevices() {
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      const inputs = devices.filter(function(d) { return d.kind === 'audioinput'; });
      const outputs = devices.filter(function(d) { return d.kind === 'audiooutput'; });

      var inputSel = document.getElementById('audioInputDeviceSelect');
      if (inputSel) {
        var savedInput = (uiSettings.voice && uiSettings.voice.audioInputDeviceId) || '';
        inputSel.innerHTML = '<option value="">System default</option>';
        inputs.forEach(function(d) {
          var opt = document.createElement('option');
          opt.value = d.deviceId;
          opt.textContent = d.label || ('Microphone ' + (inputSel.options.length));
          if (d.deviceId === savedInput) opt.selected = true;
          inputSel.appendChild(opt);
        });
      }

      var outputSel = document.getElementById('audioOutputDeviceSelect');
      if (outputSel) {
        var savedOutput = (uiSettings.voice && uiSettings.voice.audioOutputDeviceId) || '';
        outputSel.innerHTML = '<option value="">System default</option>';
        outputs.forEach(function(d) {
          var opt = document.createElement('option');
          opt.value = d.deviceId;
          opt.textContent = d.label || ('Speaker ' + (outputSel.options.length));
          if (d.deviceId === savedOutput) opt.selected = true;
          outputSel.appendChild(opt);
        });
      }
    } catch (err) {
      console.warn('[Voice] Could not enumerate audio devices:', err);
    }
  }

  async function startMicCapture() {
    if (mediaStream) return;
    try {
      var audioConstraints = {
        channelCount: 1,
        sampleRate: 16000,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true
      };
      var selectedInput = (uiSettings.voice && uiSettings.voice.audioInputDeviceId) || '';
      if (selectedInput) {
        audioConstraints.deviceId = { exact: selectedInput };
      }
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        // Not "no microphone" — the browser withholds the API entirely on an insecure origin.
        throw new Error(window.isSecureContext === false
          ? 'Microphone access needs a secure origin. This page is ' + window.location.origin
            + '; use https or open it at http://localhost:8080 on the machine itself.'
          : 'This browser does not expose microphone access.');
      }
      mediaStream = await navigator.mediaDevices.getUserMedia({ audio: audioConstraints });
      // Re-enumerate after getUserMedia to get labels
      enumerateAudioDevices();

      audioContext = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 16000 });
      const source = audioContext.createMediaStreamSource(mediaStream);
      // 11ct: a browser may refuse the 16 kHz context (iOS Safari runs at 44.1/48 kHz and ignores
      // the option). The server's VAD and Whisper expect 16 kHz; 48 kHz labelled as 16 kHz is
      // speech at a third of its speed and detects as nothing. Resample here when that happens.
      var captureRate = audioContext.sampleRate || 16000;
      var resampleRatio = captureRate / 16000;
      var track = mediaStream.getAudioTracks()[0];
      console.info('[Voice] capture: ' + captureRate + ' Hz' + (resampleRatio !== 1 ? ' (resampling to 16 kHz)' : '') + ', input: ' + (track && track.label ? track.label : 'default'));

      // Use ScriptProcessor for raw PCM (widely supported)
      const processor = audioContext.createScriptProcessor(4096, 1, 1);
      processor.onaudioprocess = function(e) {
        if (!isListening) return;
        const inputData = e.inputBuffer.getChannelData(0);
        // 11cz: the level meter on the Voice button moves with what the microphone delivers, every buffer.
        var peak = 0;
        for (let j = 0; j < inputData.length; j += 8) { var a = inputData[j] < 0 ? -inputData[j] : inputData[j]; if (a > peak) peak = a; }
        if (typeof window.renderVoiceLevel === 'function') window.renderVoiceLevel(peak);
        // Convert to 16-bit PCM (resampled to 16 kHz when the context runs faster)
        const outLen = resampleRatio === 1 ? inputData.length : Math.floor(inputData.length / resampleRatio);
        const pcm16 = new Int16Array(outLen);
        for (let i = 0; i < outLen; i++) {
          const v = resampleRatio === 1 ? inputData[i] : inputData[Math.min(inputData.length - 1, Math.floor(i * resampleRatio))];
          pcm16[i] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
        }
        // 11br: the speaker is not the user. Drop the chunk while our reply plays (+ tail).
        if (micIsMuted()) return;
        // Send to WebSocket for server-side VAD
        if (voiceWs && voiceWs.readyState === WebSocket.OPEN) {
          voiceWs.send(pcm16.buffer);
        }
        // Also accumulate for fallback HTTP transcription
        recordedChunks.push(new Int16Array(pcm16));
      };

      source.connect(processor);
      processor.connect(audioContext.destination);

      return true;
    } catch (err) {
      console.error('Mic capture failed:', err);
      // Say WHY, once. "Microphone access denied" was the message for every failure mode,
      // including the one where the browser never offered a microphone at all (plain http on
      // a phone), and it was appended again on every tap.
      var why = (err && err.name === 'NotAllowedError')
        ? 'Microphone permission was refused. Allow the microphone for this site and try again.'
        : (err && err.message) ? err.message : 'Microphone capture failed.';
      appendSystemMessage('\u274c ' + why, { once: true });
      return false;
    }
  }

  function stopMicCapture() {
    if (mediaStream) {
      mediaStream.getTracks().forEach(function(t) { t.stop(); });
      mediaStream = null;
    }
    if (audioContext && audioContext.state !== 'closed') {
      audioContext.close().catch(function() {});
      audioContext = null;
    }
  }

  let lastServerError = '';

  // --- WebSocket Voice Connection ---
  function connectVoiceWs() {
    if (voiceWs && voiceWs.readyState <= WebSocket.OPEN) return;

    const url = getWsUrl();
    voiceWs = new WebSocket(url);
    voiceWs.binaryType = 'arraybuffer';

    let ttsAudioChunks = [];
    let receivingTts = false;

    voiceWs.onopen = function() {
      console.log('[Voice] WebSocket connected');
      voiceWs.send(JSON.stringify({
        type: 'config',
        voice: uiSettings.voice.voiceId,
        speed: uiSettings.voice.speed,
        vad_threshold: uiSettings.voice.vadThreshold,
        vad_silence_ms: uiSettings.voice.vadSilenceMs
      }));
    };

    voiceWs.onmessage = function(event) {
      if (typeof event.data === 'string') {
        try {
          const msg = JSON.parse(event.data);
          handleVoiceMessage(msg);
        } catch (_) {}
      } else if (event.data instanceof ArrayBuffer) {
        // TTS audio chunk
        if (receivingTts) {
          ttsAudioChunks.push(new Uint8Array(event.data));
        }
      }
    };

    voiceWs.onclose = function() {
      console.log('[Voice] WebSocket closed');
      // Auto-reconnect if voice is enabled -- but never after the service refused us.
      if (isListening && uiSettings.voice.enabled && !lastServerError) {
        setTimeout(connectVoiceWs, 2000);
      }
    };

    voiceWs.onerror = function(err) {
      console.error('[Voice] WebSocket error:', err);
    };

    function handleVoiceMessage(msg) {
      if (msg.type === 'vad') {
        isSpeaking = msg.speaking;
        updateVoiceIndicator();
      } else if (msg.type === 'transcript' && msg.final) {
        // Got final transcription
        const text = (msg.text || '').trim();
        if (text) {
          onTranscriptReceived(text);
        }
      } else if (msg.type === 'input_level') {
        // 11ct: the server says what it is hearing. Silence for a whole window while we are
        // listening means the microphone is delivering nothing -- say so once, where he is looking.
        if (msg.silent && isListening && !silenceNoteShown) {
          silenceNoteShown = true;
          var trk = mediaStream && mediaStream.getAudioTracks()[0];
          var label = trk && trk.label ? trk.label : 'the default input';
          appendSystemMessage('\ud83c\udfa4 Connected, but the microphone is delivering silence \u2014 OpenFist hears nothing. Input: ' + label
            + '. Check Settings \u2192 Voice \u2192 input device, the mute switch on the headset, and the OS microphone privacy setting.', { once: true });
          console.warn('[Voice] server reports silence:', JSON.stringify(msg));
        } else if (!msg.silent && !msg.first) {
          silenceNoteShown = false;
        }
      } else if (msg.type === 'transcript_dropped') {
        // 11br: the server heard something and decided it was not the user (a Whisper
        // hallucination, speaker bleed, a sub-second blip). Say so quietly -- a dropped
        // transcript nobody can see would be the next "how did this happen".
        console.info('[Voice] ignored transcript:', msg.reason, JSON.stringify(msg.text || ''));
        appendSystemMessage('(voice ignored: "' + String(msg.text || '').slice(0, 60) + '" \u2014 ' + (msg.reason || 'not speech') + ')');
      } else if (msg.type === 'tts_start') {
        receivingTts = true;
        ttsAudioChunks = [];
        isTtsPlaying = true; ttsPlayingSince = Date.now();
        updateVoiceIndicator();
      } else if (msg.type === 'tts_end') {
        receivingTts = false;
        isTtsPlaying = false;
        // Play accumulated TTS audio
        if (ttsAudioChunks.length > 0) {
          const totalLen = ttsAudioChunks.reduce(function(s, c) { return s + c.length; }, 0);
          const combined = new Uint8Array(totalLen);
          let offset = 0;
          ttsAudioChunks.forEach(function(c) {
            combined.set(c, offset);
            offset += c.length;
          });
          playWavAudio(combined.buffer);
          ttsAudioChunks = [];
        }
        updateVoiceIndicator();
      } else if (msg.type === 'error') {
        // The service is telling us it cannot do voice. Console-only was an alarm nobody read:
        // on 2026-09-06 every connection died with "VAD load failed" and the page silently
        // reconnected every 2 s while he talked to it from his phone. Stop, and say so where
        // he is looking.
        console.error('[Voice] Server error:', msg.detail);
        lastServerError = String(msg.detail || 'voice service error');
        stopListening();
        if (typeof window.showVoiceNote === 'function') window.showVoiceNote('\u274c Voice service: ' + lastServerError);
        else appendSystemMessage('\u274c Voice service: ' + lastServerError, { once: true });
      }
    }
  }

  function disconnectVoiceWs() {
    if (voiceWs) {
      voiceWs.close();
      voiceWs = null;
    }
  }

  // --- Transcript handling ---
  function onTranscriptReceived(text) {
    const goalInput = document.getElementById('goal');
    if (!goalInput) return;

    if (uiSettings.voice.autoSend) {
      // Auto-submit the transcribed text as a goal. runAgent() adds the user bubble itself --
      // adding one here too is why every voice message showed twice (11br).
      goalInput.value = text;
      appendSystemMessage('(voice input transcribed)');
      // Trigger agent run
      const runBtn = document.getElementById('runAgentBtn');
      if (runBtn && !runBtn.disabled) {
        runBtn.click();
      }
    } else {
      // Just fill the goal field
      goalInput.value = (goalInput.value ? goalInput.value + ' ' : '') + text;
      appendSystemMessage('Voice transcribed: "' + text + '"');
    }
  }

  // --- TTS Playback ---
  async function setOutputDevice() {
    var outputId = (uiSettings.voice && uiSettings.voice.audioOutputDeviceId) || '';
    if (!outputId) return;
    try {
      var audioEl = document.getElementById('voiceAudioOutput');
      if (audioEl && typeof audioEl.setSinkId === 'function') {
        await audioEl.setSinkId(outputId);
      }
    } catch (err) {
      console.warn('[Voice] Could not set output device:', err);
    }
  }

  async function playWavAudio(arrayBuffer) {
    try {
      if (!playbackContext || playbackContext.state === 'closed') {
        playbackContext = new (window.AudioContext || window.webkitAudioContext)();
      }
      var outputId = (uiSettings.voice && uiSettings.voice.audioOutputDeviceId) || '';
      if (outputId && typeof playbackContext.setSinkId === 'function') {
        try { await playbackContext.setSinkId(outputId); } catch (_) {}
      }
      const audioBuffer = await playbackContext.decodeAudioData(arrayBuffer);
      const source = playbackContext.createBufferSource();
      source.buffer = audioBuffer;
      source.connect(playbackContext.destination);
      source.start(0);
      isTtsPlaying = true; ttsPlayingSince = Date.now();
      tellServerTtsPlaying(true);
      updateVoiceIndicator();
      source.onended = function() {
        isTtsPlaying = false;
        tellServerTtsPlaying(false);
        updateVoiceIndicator();
        playNextTts();
      };
    } catch (err) {
      console.error('[Voice] Playback error:', err);
      isTtsPlaying = false;
      tellServerTtsPlaying(false);
      updateVoiceIndicator();
      playNextTts();
    }
  }

  function playNextTts() {
    if (ttsQueue.length > 0) {
      const next = ttsQueue.shift();
      speakText(next);
    }
  }

  async function speakText(text) {
    if (!text || !uiSettings.voice.speakResponses) return;
    if (isTtsPlaying) {
      ttsQueue.push(text);
      return;
    }
    try {
      // If WebSocket is connected, use it
      if (voiceWs && voiceWs.readyState === WebSocket.OPEN) {
        voiceWs.send(JSON.stringify({ type: 'synthesize', text: text }));
        return;
      }
      // Fallback: HTTP API
      const resp = await fetch('/api/voice/synthesize', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          text: text,
          voice: uiSettings.voice.voiceId,
          speed: uiSettings.voice.speed
        })
      });
      if (resp.ok) {
        const buf = await resp.arrayBuffer();
        await playWavAudio(buf);
      }
    } catch (err) {
      console.error('[Voice] TTS request failed:', err);
    }
  }

  window.openfistPcmToWav = pcmToWav;   // 11fv: dictation (static/dictation.js) sends the same 16 kHz WAV
  // --- HTTP fallback transcription (for push-to-talk) ---
  async function transcribeRecordedChunks() {
    if (recordedChunks.length === 0) return;
    // Combine all PCM chunks
    const totalLen = recordedChunks.reduce(function(s, c) { return s + c.length; }, 0);
    const combined = new Int16Array(totalLen);
    let offset = 0;
    recordedChunks.forEach(function(c) {
      combined.set(c, offset);
      offset += c.length;
    });
    recordedChunks = [];

    // Create WAV blob
    const wavBytes = pcmToWav(combined, 16000);
    const blob = new Blob([wavBytes], { type: 'audio/wav' });
    const formData = new FormData();
    formData.append('file', blob, 'recording.wav');

    try {
      appendSystemMessage('Transcribing voice input...');
      const resp = await fetch('/api/voice/transcribe', {
        method: 'POST',
        body: formData
      });
      if (resp.ok) {
        const data = await resp.json();
        if (data.text) {
          onTranscriptReceived(data.text);
        } else {
          appendSystemMessage('No speech detected.');
        }
      } else {
        appendSystemMessage('Transcription failed.');
      }
    } catch (err) {
      console.error('[Voice] HTTP transcription error:', err);
      appendSystemMessage('Transcription error: ' + err.message);
    }
  }

  function pcmToWav(pcm16, sampleRate) {
    const numChannels = 1;
    const bitsPerSample = 16;
    const byteRate = sampleRate * numChannels * bitsPerSample / 8;
    const blockAlign = numChannels * bitsPerSample / 8;
    const dataSize = pcm16.length * 2;
    const buffer = new ArrayBuffer(44 + dataSize);
    const view = new DataView(buffer);
    // RIFF header
    writeString(view, 0, 'RIFF');
    view.setUint32(4, 36 + dataSize, true);
    writeString(view, 8, 'WAVE');
    writeString(view, 12, 'fmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, numChannels, true);
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, byteRate, true);
    view.setUint16(32, blockAlign, true);
    view.setUint16(34, bitsPerSample, true);
    writeString(view, 36, 'data');
    view.setUint32(40, dataSize, true);
    for (let i = 0; i < pcm16.length; i++) {
      view.setInt16(44 + i * 2, pcm16[i], true);
    }
    return buffer;
  }

  function writeString(view, off, str) {
    for (let i = 0; i < str.length; i++) {
      view.setUint8(off + i, str.charCodeAt(i));
    }
  }

  // --- UI indicator ---
  function updateVoiceIndicator() {
    const btn = document.getElementById('voiceMicBtn');
    const indicator = document.getElementById('voiceStatusIndicator');
    if (!btn) return;

    if (!isListening) {
      btn.className = 'voice-mic-btn';
      btn.title = 'Start voice input';
      if (indicator) indicator.textContent = '';
    } else if (isTtsPlaying) {
      btn.className = 'voice-mic-btn voice-tts-playing';
      btn.title = 'AI is speaking...';
      if (indicator) indicator.textContent = 'AI speaking...';
    } else if (isSpeaking) {
      btn.className = 'voice-mic-btn voice-speaking';
      btn.title = 'Listening... (speaking detected)';
      if (indicator) indicator.textContent = 'Listening...';
    } else {
      btn.className = 'voice-mic-btn voice-active';
      btn.title = 'Voice active — waiting for speech';
      if (indicator) indicator.textContent = 'Voice active';
    }
  }

  // --- Public API ---
  async function startListening() {
    if (isListening) return;
    lastServerError = '';
    isTtsPlaying = false;      // 11ct: a new session starts with the mic open, whatever the last one left behind
    micMutedUntil = 0;
    ttsPlayingSince = 0;
    silenceNoteShown = false;
    if (!voiceServiceAvailable) {
      const ok = await checkVoiceService();
      if (!ok) {
        appendSystemMessage('Voice service not available. Make sure openfist-voice container is running.');
        return;
      }
    }
    const micOk = await startMicCapture();
    if (!micOk) return;
    isListening = true;
    recordedChunks = [];
    connectVoiceWs();
    updateVoiceIndicator();
  }

  function stopListening() {
    if (!isListening) return;
    isListening = false;
    isSpeaking = false;
    isTtsPlaying = false;      // 11ct: the mute belongs to the session that ends here
    micMutedUntil = 0;

    // In push-to-talk mode, transcribe the accumulated audio
    if (uiSettings.voice.inputMode === 'push_to_talk' && recordedChunks.length > 0) {
      transcribeRecordedChunks();
    }

    stopMicCapture();
    disconnectVoiceWs();
    updateVoiceIndicator();
  }

  function toggleListening() {
    if (isListening) {
      stopListening();
    } else {
      startListening();
    }
  }

  // Hook into agent final response for TTS
  function onAgentFinalResponse(text) {
    if (uiSettings.voice.enabled && uiSettings.voice.speakResponses && text) {
      var detail = ((uiSettings.aiResponse || {}).readbackDetail || 'summary');
      var filtered = filterTextForReadback(text, detail);
      // Limit TTS to first 2000 chars to avoid very long speech
      var trimmed = filtered.length > 2000 ? filtered.substring(0, 2000) + '...' : filtered;
      speakText(trimmed);
    }
  }

  function stopPlayback() {
    ttsQueue = [];
    isTtsPlaying = false;
    if (playbackContext && playbackContext.state !== 'closed') {
      playbackContext.close().catch(function() {});
      playbackContext = null;
    }
    updateVoiceIndicator();
  }

  return {
    checkVoiceService: checkVoiceService,
    loadVoices: loadVoices,
    enumerateAudioDevices: enumerateAudioDevices,
    startListening: startListening,
    stopListening: stopListening,
    toggleListening: toggleListening,
    speakText: speakText,
    stopPlayback: stopPlayback,
    onAgentFinalResponse: onAgentFinalResponse,
    updateVoiceIndicator: updateVoiceIndicator,
    get isListening() { return isListening; },
    get isTtsPlaying() { return isTtsPlaying; },
    get availableVoices() { return availableVoices; },
    get voiceServiceAvailable() { return voiceServiceAvailable; },
    populateVoiceSelect: populateVoiceSelect
  };
})();

// Filter final response text based on readback detail level
function filterTextForReadback(text, detail) {
  if (!text) return '';
  if (detail === 'full') return text;

  var lines = text.split('\n');
  var sections = { summary: [], criteria: [], unmet: [], evidence: [] };
  var current = 'summary';
  for (var i = 0; i < lines.length; i++) {
    var line = lines[i];
    if (/^Completion criteria mapping:/i.test(line)) { current = 'criteria'; sections.criteria.push(line); continue; }
    if (/^Unmet criteria:/i.test(line)) { current = 'unmet'; sections.unmet.push(line); continue; }
    if (/^Evidence summary:/i.test(line)) { current = 'evidence'; sections.evidence.push(line); continue; }
    if (/^Next best action:/i.test(line)) { sections[current].push(line); continue; }
    sections[current].push(line);
  }

  if (detail === 'criteria_only') {
    var parts = [];
    if (sections.criteria.length) parts = parts.concat(sections.criteria);
    if (sections.unmet.length) parts = parts.concat([''], sections.unmet);
    return parts.join('\n').trim() || text;
  }

  // Default: 'summary' — summary + criteria + unmet (no evidence)
  var result = [];
  if (sections.summary.length) result = result.concat(sections.summary);
  if (sections.criteria.length) result = result.concat(sections.criteria);
  if (sections.unmet.length) result = result.concat([''], sections.unmet);
  return result.join('\n').trim() || text;
}

function resetAiResponseSettings() {
  uiSettings.aiResponse = JSON.parse(JSON.stringify(DEFAULT_UI_SETTINGS.aiResponse));
  applyUiSettings();
  saveUiSettings();
}

function resetVoiceSettings() {
  uiSettings.voice = JSON.parse(JSON.stringify(DEFAULT_UI_SETTINGS.voice));
  applyUiSettings();
  saveUiSettings();
  VoiceSystem.stopListening();
  VoiceSystem.stopPlayback();
}

function applyVoiceSetting(key, value) {
  if (!uiSettings.voice) uiSettings.voice = {};
  uiSettings.voice[key] = value;
  applyUiSettings();
  saveUiSettings();
}

function parseSseBlock(blockText) {
  const lines = String(blockText || '').split('\n');
  let eventName = 'message';
  const dataLines = [];
  lines.forEach((lineRaw) => {
    const line = lineRaw.replace(/\r$/, '');
    if (!line || line.startsWith(':')) return;
    if (line.startsWith('event:')) {
      eventName = line.slice(6).trim() || 'message';
      return;
    }
    if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trim());
    }
  });

  const dataText = dataLines.join('\n');
  const parsed = safeJsonParse(dataText, { raw: dataText });
  return { eventName, payload: parsed };
}

// 2026-09-09 (§11ac): minimizing the client froze this page's stream; some phone browsers kill
// the fetch, others just suspend the reader with no error, so the run appeared to "fail" with no
// recovery. The stream now runs under an AbortController; when the page returns to the foreground
// mid-run we abort the (possibly frozen) reader so the drop path fires and reattach takes over.
// The run itself keeps going on the server (it is pinned there), so reattach always has a run to
// find — still-running or finished.
var _activeStreamAbort = null;
var _activeStreamReader = null;

// Force the in-flight stream to unblock: abort the fetch and cancel the reader. Used when the page
// returns to the foreground, because a suspended reader may never resolve on its own. The run keeps
// going on the server; runAgent's catch then routes into reattachToRun.
function abortActiveStream(reason) {
  try { if (_activeStreamAbort) _activeStreamAbort.abort(); } catch (_) {}
  try { if (_activeStreamReader) _activeStreamReader.cancel(reason || 'foreground-reattach'); } catch (_) {}
}

async function streamAgentRun(goal) {
  const requestedVerbosity = normalizeReasoningSummaryMode(
    uiSettings.reasoningSummary && uiSettings.reasoningSummary.requestVerbosity,
    true
  );
  const requestPayload = { goal };
  // 11br: the goal continues this chat; the service reads the last turns from it so a
  // follow-up ("no, I meant in computer science terms") is answered in context.
  if (_currentConversationId) requestPayload.conversation_id = _currentConversationId;
  if (requestedVerbosity !== 'auto') {
    requestPayload.reasoning_summary_verbosity = requestedVerbosity;
  }

  const controller = (typeof AbortController !== 'undefined') ? new AbortController() : null;
  _activeStreamAbort = controller;
  const res = await fetch('/api/agent/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(requestPayload),
    signal: controller ? controller.signal : undefined
  });

  if (!res.ok) {
    let detail = 'Agent stream failed';
    try {
      const err = await res.json();
      detail = err.detail || JSON.stringify(err);
    } catch (_) {
      detail = await res.text();
    }
    throw new Error(detail || 'Agent stream failed');
  }

  if (!res.body) {
    throw new Error('Streaming unsupported by browser/runtime.');
  }

  const reader = res.body.getReader();
  _activeStreamReader = reader;
  const decoder = new TextDecoder();
  let buffer = '';
  let finalPayload = null;
  let finalTextSoFar = '';
  // 2026-09-09: a stream that simply ENDS (done, no `final`/`error`) is a dropped connection,
  // not a finished run. Some phone browsers close the body cleanly instead of throwing, and
  // this function then returned {} — the chat showed "Agent stream started..." and nothing else
  // while the run finished on the server. Treat it as the drop it is so the re-attach path runs.
  let sawTerminalEvent = false;

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.indexOf('\n\n');
    while (boundary !== -1) {
      const chunk = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      boundary = buffer.indexOf('\n\n');

      const trimmed = chunk.trim();
      if (!trimmed || trimmed.startsWith(':')) continue;   // ':keepalive' comment lines carry nothing
      const evt = parseSseBlock(trimmed);
      const payload = evt.payload || {};

      if (evt.eventName === 'done') {
        sawTerminalEvent = true;
      } else if (evt.eventName === 'reasoning') {
        addChatMessage('ai_reasoning', payload.text || payload.detail || 'Working...', { mergeWithLast: true });
      } else if (evt.eventName === 'reasoning_summary') {
        const text = resolveReasoningSummaryEventText(payload);
        addChatMessage('ai_reasoning', '💡 ' + text, { mergeWithLast: false });
      } else if (evt.eventName === 'status') {
        appendSystemMessage('Agent status: ' + String(payload.state || 'starting'));
      } else if (evt.eventName === 'llm_runtime') {
        const runtimeText = String(payload.text || '').trim();
        if (runtimeText) addChatMessage('ai_reasoning', '• ' + runtimeText, { mergeWithLast: false });
      } else if (evt.eventName === 'agent_event') {
        const eventType = String(payload.type || 'event').trim();
        const eventLevel = String(payload.level || 'info').trim();
        const eventText = String(payload.text || payload.detail || '').trim();
        if (eventType === 'action_needed' && eventText) {
          // Something only the owner can do (sign in to a site). A threaded marker stays in the
          // transcript (and is spoken); the actionable choice is a pop-up so it is never missed,
          // on a phone or after the transcript has scrolled (REQUIREMENTS 11x).
          addChatMessage('ai_result', '🔔 ' + eventText, { mergeWithLast: false });
          try { VoiceSystem.onAgentFinalResponse(eventText); } catch (_) {}
          if (Array.isArray(payload.choices) && payload.choices.length) {
            openSignInModal(payload);
          } else {
            clearPendingInputChoices();
          }
        } else if (eventText) {
          const levelPrefix = eventLevel === 'warning' ? '⚠' : (eventLevel === 'error' ? '⛔' : '•');
          const typePrefix = eventType ? ('[' + eventType + '] ') : '';
          addChatMessage('ai_reasoning', levelPrefix + ' ' + typePrefix + eventText, { mergeWithLast: false });
        }
      } else if (evt.eventName === 'final_chunk') {
        const chunkText = String(payload.text || '');
        if (chunkText) {
          finalTextSoFar += chunkText;
          addChatMessage('ai_result', finalTextSoFar, { mergeWithLast: true });
        }
      } else if (evt.eventName === 'final') {
        finalPayload = payload;
        sawTerminalEvent = true;
        const finalText = String(payload.final_response || '').trim();
        if (finalText) {
          addChatMessage('ai_result', finalText, { mergeWithLast: finalTextSoFar.length > 0 });
          finalTextSoFar = finalText;
          // Voice: speak the final response
          VoiceSystem.onAgentFinalResponse(finalText);
        } else {
          addChatMessage('ai_result', 'Agent finished without a final response.');
        }
        if (trace) trace.textContent = JSON.stringify(payload.trace || [], null, 2);
      } else if (evt.eventName === 'error') {
        sawTerminalEvent = true;
        var serverErr = new Error(String(payload.detail || 'Agent stream error'));
        serverErr._openfistServerError = true;   // a real failure, not a dropped connection
        throw serverErr;
      }
    }
  }

  if (!sawTerminalEvent) {
    throw new TypeError('connection closed before the run finished');
  }
  return finalPayload || {};
}

async function streamQuickRun(prompt) {
  const res = await fetch('/api/generate/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ prompt })
  });

  if (!res.ok) {
    let detail = 'Quick stream failed';
    try {
      const err = await res.json();
      detail = err.detail || JSON.stringify(err);
    } catch (_) {
      detail = await res.text();
    }
    throw new Error(detail || 'Quick stream failed');
  }

  if (!res.body) {
    throw new Error('Streaming unsupported by browser/runtime.');
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let finalPayload = null;
  let resultTextSoFar = '';

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.indexOf('\n\n');
    while (boundary !== -1) {
      const chunk = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      boundary = buffer.indexOf('\n\n');

      const trimmed = chunk.trim();
      if (!trimmed) continue;
      const evt = parseSseBlock(trimmed);
      const payload = evt.payload || {};

      if (evt.eventName === 'reasoning') {
        addChatMessage('ai_reasoning', payload.text || payload.detail || 'Thinking...', { mergeWithLast: true });
      } else if (evt.eventName === 'status') {
        appendSystemMessage('Quick status: ' + String(payload.state || 'running'));
      } else if (evt.eventName === 'llm_runtime') {
        const runtimeText = String(payload.text || '').trim();
        if (runtimeText) addChatMessage('ai_reasoning', '• ' + runtimeText, { mergeWithLast: false });
      } else if (evt.eventName === 'token') {
        const tokenText = String(payload.text || '');
        if (tokenText) {
          resultTextSoFar += tokenText;
          addChatMessage('ai_result', resultTextSoFar, { mergeWithLast: true });
        }
      } else if (evt.eventName === 'final') {
        finalPayload = payload;
        const finalText = String(payload.response || '').trim();
        if (finalText) {
          addChatMessage('ai_result', finalText, { mergeWithLast: resultTextSoFar.length > 0 });
          resultTextSoFar = finalText;
          // Voice: speak the quick ask response
          VoiceSystem.onAgentFinalResponse(finalText);
        }
      } else if (evt.eventName === 'error') {
        throw new Error(String(payload.detail || 'Quick stream error'));
      }
    }
  }

  return finalPayload || {};
}

function clearElement(el) {
  if (!el) return;
  while (el.firstChild) el.removeChild(el.firstChild);
}

function formatBytes(bytes) {
  const size = Number(bytes || 0);
  if (!Number.isFinite(size) || size <= 0) return '0 B';
  if (size < 1024) return String(size) + ' B';
  if (size < 1024 * 1024) return (size / 1024).toFixed(1) + ' KB';
  if (size < 1024 * 1024 * 1024) return (size / (1024 * 1024)).toFixed(1) + ' MB';
  return (size / (1024 * 1024 * 1024)).toFixed(1) + ' GB';
}

async function deleteFile(path) {
  const safePath = String(path || '').trim();
  if (!safePath) return;

  const confirmed = window.confirm('Delete this file?\n\n' + safePath);
  if (!confirmed) return;

  setFilesStatus('Your files: deleting ' + safePath + '...');
  setDeleteAllFilesDisabled(true);
  try {
    const res = await fetch('/api/files?path=' + encodeURIComponent(safePath), {
      method: 'DELETE'
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      throw new Error(data.detail || data.error || ('HTTP ' + res.status));
    }
    await loadFiles();
  } catch (err) {
    setFilesStatus('Your files: delete failed\n' + formatClientError(err));
  }
}

async function deleteAllFiles() {
  const confirmed = window.confirm('Delete all files listed under "Your Files (Task Outputs)"?');
  if (!confirmed) return;

  setFilesStatus('Your files: deleting all files...');
  setDeleteAllFilesDisabled(true);
  try {
    const res = await fetch('/api/files', {
      method: 'DELETE'
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      throw new Error(data.detail || data.error || ('HTTP ' + res.status));
    }
    await loadFiles();
  } catch (err) {
    setFilesStatus('Your files: delete-all failed\n' + formatClientError(err));
  }
}

/* ---------------------------------------------------------------------------
 * Desktop frame placeholder, image viewer, and the output drawer.
 * ------------------------------------------------------------------------- */

const IMAGE_EXTENSIONS = ['.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.svg', '.avif'];

function isImagePath(path) {
  const lower = String(path || '').toLowerCase();
  return IMAGE_EXTENSIONS.some((ext) => lower.endsWith(ext));
}

/* An <img> with no src renders as a broken-image icon, which reads as "this is
 * broken" rather than "nothing has been captured yet". Keep the image hidden
 * until it actually has a frame. */
function showDesktopFrame(hasFrame) {
  const img = document.getElementById('desktopFrame');
  const placeholder = document.getElementById('desktopFramePlaceholder');
  if (img) img.hidden = !hasFrame;
  if (placeholder) placeholder.style.display = hasFrame ? 'none' : 'flex';
}

function openImageViewer(src, title, downloadHref) {
  const overlay = document.getElementById('imageViewerOverlay');
  const img = document.getElementById('imageViewerImg');
  const label = document.getElementById('imageViewerTitle');
  const dl = document.getElementById('imageViewerDownload');
  if (!overlay || !img) return;
  img.src = src;
  img.alt = title || 'image';
  if (label) label.textContent = title || '';
  if (dl) {
    if (downloadHref) {
      dl.href = downloadHref;
      dl.style.display = '';
    } else {
      dl.style.display = 'none';
    }
  }
  overlay.classList.add('open');
  document.body.style.overflow = 'hidden';
}

function closeImageViewer() {
  const overlay = document.getElementById('imageViewerOverlay');
  const img = document.getElementById('imageViewerImg');
  if (overlay) overlay.classList.remove('open');
  if (img) img.src = '';
  // Only release the scroll lock if the drawer underneath is not still holding it.
  const rp = document.getElementById('rightPanel');
  document.body.style.overflow = (rp && rp.classList.contains('drawer-open')) ? 'hidden' : '';
}

/* Below 1000px the vertical rail handle is hidden, which left everything in the
 * right panel -- live desktop, direct control, agent activity, your files --
 * unreachable on a phone. The header button opens the same panel as a drawer. */
function openOutputPanel() {
  const rightPanel = document.getElementById('rightPanel');
  const handle = document.getElementById('sidePanelHandle');
  if (!rightPanel) return;
  rightPanel.style.display = 'block';
  if (window.matchMedia('(max-width: 1000px)').matches) {
    rightPanel.classList.add('drawer-open');
    document.body.style.overflow = 'hidden';
  } else if (handle) {
    handle.style.display = 'none';
  }
  loadFiles();
}

function closeOutputPanel() {
  const rightPanel = document.getElementById('rightPanel');
  const handle = document.getElementById('sidePanelHandle');
  if (!rightPanel) return;
  rightPanel.classList.remove('drawer-open');
  rightPanel.style.display = 'none';
  document.body.style.overflow = '';
  if (handle && !window.matchMedia('(max-width: 1000px)').matches) handle.style.display = 'flex';
}

function renderFiles(payload) {
  if (!filesList) return;
  clearElement(filesList);

  const items = Array.isArray(payload && payload.artifacts) ? payload.artifacts : [];
  setDeleteAllFilesDisabled(!items.length);
  if (!items.length) {
    filesList.textContent = 'No output files yet. Run a task that creates a file, then click Refresh Files.';
    return;
  }

  items.forEach((item) => {
    const path = String((item && item.path) || '').trim();
    if (!path) return;

    const row = document.createElement('div');
    row.style.display = 'flex';
    row.style.justifyContent = 'space-between';
    row.style.alignItems = 'center';
    row.style.gap = '0.5rem';
    row.style.padding = '0.45rem 0';
    row.className = 'file-row';   // divider colour comes from the theme, not a hex

    const left = document.createElement('div');
    left.style.minWidth = '0';

    const name = document.createElement('div');
    name.textContent = path;
    name.style.fontFamily = 'Consolas, monospace';
    name.style.fontSize = '0.9rem';
    name.style.wordBreak = 'break-word';

    const meta = document.createElement('div');
    const sizeLabel = formatBytes(item && item.size);
    meta.textContent = 'Size: ' + sizeLabel;
    meta.className = 'muted small';

    left.appendChild(name);
    left.appendChild(meta);

    const link = document.createElement('a');
    const downloadPath = String((item && item.download_path) || ('/api/files/download?path=' + encodeURIComponent(path)));
    link.href = downloadPath;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.className = 'file-action-btn';
    link.textContent = 'Download';

    // An image the agent just made should be viewable without a round trip
    // through the downloads folder.
    let openBtn = null;
    if (isImagePath(path)) {
      openBtn = document.createElement('button');
      openBtn.type = 'button';
      openBtn.className = 'file-action-btn';
      openBtn.textContent = 'Open';
      openBtn.addEventListener('click', () => openImageViewer(downloadPath, path, downloadPath));
    }

    const deleteBtn = document.createElement('button');
    deleteBtn.type = 'button';
    deleteBtn.className = 'file-action-btn';
    deleteBtn.textContent = 'Delete';
    deleteBtn.addEventListener('click', async () => {
      deleteBtn.disabled = true;
      try {
        await deleteFile(path);
      } finally {
        deleteBtn.disabled = false;
      }
    });

    const actions = document.createElement('div');
    actions.style.display = 'flex';
    actions.style.alignItems = 'center';
    actions.style.gap = '0.5rem';
    actions.style.flexShrink = '0';
    if (openBtn) actions.appendChild(openBtn);
    actions.appendChild(link);
    actions.appendChild(deleteBtn);

    row.appendChild(left);
    row.appendChild(actions);
    filesList.appendChild(row);
  });
}

/* ---------------------------------------------------------------------------
 * Environment settings editor.
 *
 * Two things this deliberately does NOT pretend:
 *   - Saving is not applying. env_file is read when the container is created,
 *     so a saved value is marked "restart to apply" until the process actually
 *     has it. The server reports that per key; the UI just shows it.
 *   - Secrets are masked until asked for. This page gets screenshotted.
 * ------------------------------------------------------------------------- */

const ENV_MASK = '________';
let envEntries = [];          // as loaded from the server
let envEdits = {};            // key -> edited value, only while different

function envGroupOf(key) {
  const parts = String(key).split('_');
  if (parts.length <= 2) return parts[0] || 'OTHER';
  return parts.slice(0, 2).join('_');
}

function envIsDirty() {
  return Object.keys(envEdits).length > 0;
}

function envSyncButtons() {
  const dirty = envIsDirty();
  const save = document.getElementById('envSaveBtn');
  const revert = document.getElementById('envRevertBtn');
  if (save) {
    save.disabled = !dirty;
    save.textContent = dirty ? ('Save ' + Object.keys(envEdits).length + ' change(s)') : 'Save';
  }
  if (revert) revert.disabled = !dirty;
}

function envSetStatus(text, kind) {
  const el = document.getElementById('envSaveStatus');
  if (!el) return;
  el.textContent = text || '';
  el.className = 'small' + (kind ? ' env-status-' + kind : '');
}

function envRenderList() {
  const list = document.getElementById('envList');
  if (!list) return;
  const filterEl = document.getElementById('envFilter');
  const changedOnlyEl = document.getElementById('envChangedOnly');
  const needle = (filterEl && filterEl.value || '').trim().toLowerCase();
  const changedOnly = Boolean(changedOnlyEl && changedOnlyEl.checked);

  clearElement(list);

  // Group headers are emitted when the group changes, so entries have to be
  // sorted by group or a header repeats every time the file interleaves them
  // (OLLAMA, OPENFIST, OLLAMA again). File order is kept inside each group.
  const ordered = envEntries.map((entry, index) => ({ entry, index })).sort((a, b) => {
    const ga = envGroupOf(a.entry.key), gb = envGroupOf(b.entry.key);
    if (ga !== gb) return ga < gb ? -1 : 1;
    return a.index - b.index;
  }).map((item) => item.entry);

  const visible = ordered.filter((entry) => {
    if (changedOnly && !(entry.key in envEdits) && !entry.pending_restart) return false;
    if (!needle) return true;
    return entry.key.toLowerCase().includes(needle)
        || String(entry.value || '').toLowerCase().includes(needle)
        || String(entry.comment || '').toLowerCase().includes(needle);
  });

  if (!visible.length) {
    const empty = document.createElement('div');
    empty.className = 'muted small';
    empty.style.padding = '0.6rem 0.3rem';
    empty.textContent = needle ? ('Nothing matches "' + needle + '".') : 'No settings to show.';
    list.appendChild(empty);
    return;
  }

  let lastGroup = null;
  visible.forEach((entry) => {
    const group = envGroupOf(entry.key);
    if (group !== lastGroup) {
      const head = document.createElement('div');
      head.className = 'env-group';
      head.textContent = group;
      list.appendChild(head);
      lastGroup = group;
    }

    const item = document.createElement('div');
    item.className = 'env-item' + ((entry.key in envEdits) ? ' dirty' : '');

    const keyRow = document.createElement('div');
    keyRow.className = 'env-key';
    const keyName = document.createElement('span');
    keyName.textContent = entry.key;
    keyRow.appendChild(keyName);
    if (entry.secret) {
      const tag = document.createElement('span');
      tag.className = 'env-tag secret';
      tag.textContent = 'secret';
      keyRow.appendChild(tag);
    }
    if (entry.protected) {
      const tag = document.createElement('span');
      tag.className = 'env-tag locked';
      tag.textContent = 'locked';
      tag.title = 'Changing this from the page you are viewing it on would make the app unreachable.';
      keyRow.appendChild(tag);
    }
    if (entry.pending_restart) {
      const tag = document.createElement('span');
      tag.className = 'env-tag pending';
      tag.textContent = 'restart to apply';
      tag.title = 'The file says one thing and the running app another. Restart to close the gap.';
      keyRow.appendChild(tag);
    }
    item.appendChild(keyRow);

    if (entry.comment) {
      const note = document.createElement('div');
      note.className = 'env-note';
      note.textContent = entry.comment;
      item.appendChild(note);
    }

    const row = document.createElement('div');
    row.className = 'env-input-row';
    const input = document.createElement('input');
    input.type = 'text';
    input.value = (entry.key in envEdits) ? envEdits[entry.key] : (entry.value || '');
    input.disabled = Boolean(entry.protected);
    input.spellcheck = false;
    input.autocapitalize = 'off';
    input.autocomplete = 'off';
    input.setAttribute('aria-label', entry.key);
    input.addEventListener('input', () => {
      const original = entry.value || '';
      if (input.value === original) delete envEdits[entry.key];
      else envEdits[entry.key] = input.value;
      item.classList.toggle('dirty', entry.key in envEdits);
      envSyncButtons();
    });
    row.appendChild(input);

    if (entry.secret && entry.masked) {
      const reveal = document.createElement('button');
      reveal.type = 'button';
      reveal.className = 'btn-ghost';
      reveal.textContent = 'Reveal';
      reveal.addEventListener('click', async () => {
        reveal.disabled = true;
        try {
          const res = await fetch('/api/env?reveal=' + encodeURIComponent(entry.key));
          const data = await res.json();
          const found = (data.entries || []).find((e) => e.key === entry.key);
          if (found) {
            entry.value = found.value;
            entry.masked = false;
            envRenderList();
          }
        } catch (err) {
          envSetStatus('Could not reveal ' + entry.key + ': ' + formatClientError(err), 'bad');
          reveal.disabled = false;
        }
      });
      row.appendChild(reveal);
    }

    item.appendChild(row);
    list.appendChild(item);
  });
}

async function loadEnvSettings() {
  const list = document.getElementById('envList');
  const meta = document.getElementById('envMeta');
  try {
    const res = await fetch('/api/env');
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
    envEntries = data.entries || [];
    envEdits = {};
    if (meta) {
      if (!data.present) {
        meta.textContent = 'No .env is visible to the service at ' + data.path
          + ' — the compose file needs to bind-mount it before settings can be edited here.';
      } else {
        meta.textContent = data.count + ' settings in ' + data.path
          + (data.writable ? '' : ' (read-only — the mount is not writable)');
      }
    }
    envRenderList();
    envSyncButtons();
    envSetStatus('');
  } catch (err) {
    if (list) list.textContent = 'Could not load settings: ' + formatClientError(err);
  }
}

async function saveEnvSettings() {
  if (!envIsDirty()) return;
  const save = document.getElementById('envSaveBtn');
  if (save) save.disabled = true;
  envSetStatus('Saving...');
  try {
    const res = await fetch('/api/env', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ changes: envEdits }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
    envSetStatus((data.detail || 'Saved.') + ' Changed: ' + (data.applied || []).join(', '), 'warn');
    await loadEnvSettings();
  } catch (err) {
    envSetStatus('Save failed: ' + formatClientError(err), 'bad');
  } finally {
    envSyncButtons();
  }
}

function revertEnvSettings() {
  envEdits = {};
  envRenderList();
  envSyncButtons();
  envSetStatus('Reverted to what is in the file.', 'ok');
}

async function restartForEnvSettings() {
  if (envIsDirty() && !window.confirm('You have unsaved changes. Restart anyway and lose them?')) return;
  envSetStatus('Restarting the app so saved settings take effect...', 'warn');
  // recreate, not restart: env_file is read when the container is created.
  if (typeof stackControl === 'function') stackControl('recreate');
  else envSetStatus('Restart control is unavailable — use Status → Restart app.', 'bad');
}

async function loadFiles() {
  setFilesStatus('Your files: loading...');
  setDeleteAllFilesDisabled(true);
  try {
    const res = await fetch('/api/files?limit=60');
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || ('HTTP ' + res.status));
    }

    renderFiles(data);
    const total = Number(data.total_count || 0);
    if (total <= 0) {
      setFilesStatus('Your files: no outputs yet');
    } else {
      setFilesStatus('Your files: ' + total + ' file(s) available. Use Download, Delete, or Delete All Files.');
    }
  } catch (err) {
    setFilesStatus('Your files: unavailable\n' + formatClientError(err));
    setDeleteAllFilesDisabled(true);
    if (filesList) filesList.textContent = 'Could not load files list.';
  }
}

function syncAccelerationUiLabels() {
  if (gpuUsageSlider && gpuUsageValue) {
    gpuUsageValue.textContent = String(gpuUsageSlider.value || '0');
  }
  if (gpuMaxLayersSlider && gpuMaxLayersValue) {
    gpuMaxLayersValue.textContent = String(gpuMaxLayersSlider.value || '1');
  }
}

function formatAccelerationSnapshot(payload, prefix) {
  const settings = (payload && payload.settings) || {};
  const runtime = (payload && payload.runtime) || {};
  const options = (payload && payload.effective_ollama_options) || {};

  const lines = [prefix || 'Acceleration status:'];
  lines.push('GPU enabled: ' + String(Boolean(settings.gpu_enabled)));
  lines.push('GPU usage fader: ' + String(settings.gpu_usage_percent ?? '-') + '%');
  lines.push('GPU max layers: ' + String(settings.gpu_max_layers ?? '-'));
  lines.push('Effective Ollama num_gpu: ' + String(options.num_gpu ?? '-'));

  if (runtime && runtime.reachable) {
    lines.push('Runtime reachable: true');
    lines.push('Runtime processors active -> GPU: ' + String(Boolean(runtime.gpu_active)) + ', CPU: ' + String(Boolean(runtime.cpu_active)));
    const mc = runtime.model_count ?? 0;
    lines.push('Loaded models: ' + String(mc));
    if (mc === 0) {
      lines.push('(Models load on first request and stay for 30 min — send a query to see live GPU status)');
    }
  } else {
    lines.push('Runtime reachable: false');
    if (runtime && runtime.error) {
      lines.push('Runtime error: ' + String(runtime.error));
    }
  }

  return lines.join('\n');
}

async function loadAccelerationSettings() {
  setAccelerationStatus('Acceleration status: loading...');
  try {
    const res = await fetch('/api/acceleration');
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || ('HTTP ' + res.status));
    }

    const settings = data.settings || {};
    if (gpuEnabledToggle) gpuEnabledToggle.checked = Boolean(settings.gpu_enabled);
    if (gpuUsageSlider && settings.gpu_usage_percent !== undefined) {
      gpuUsageSlider.value = String(settings.gpu_usage_percent);
    }
    if (gpuMaxLayersSlider && settings.gpu_max_layers !== undefined) {
      gpuMaxLayersSlider.value = String(settings.gpu_max_layers);
    }
    syncAccelerationUiLabels();
    setAccelerationStatus(formatAccelerationSnapshot(data, 'Acceleration settings loaded.'));
  } catch (err) {
    setAccelerationStatus('Failed to load acceleration settings\n' + formatClientError(err));
  }
}

async function applyAccelerationSettings() {
  const payload = {
    gpu_enabled: gpuEnabledToggle ? Boolean(gpuEnabledToggle.checked) : true,
    gpu_usage_percent: gpuUsageSlider ? Number(gpuUsageSlider.value || 0) : 100,
    gpu_max_layers: gpuMaxLayersSlider ? Number(gpuMaxLayersSlider.value || 80) : 80,
  };

  setAccelerationStatus('Applying acceleration settings...');
  try {
    const res = await fetch('/api/acceleration', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || ('HTTP ' + res.status));
    }

    const settings = data.settings || {};
    if (gpuEnabledToggle) gpuEnabledToggle.checked = Boolean(settings.gpu_enabled);
    if (gpuUsageSlider && settings.gpu_usage_percent !== undefined) {
      gpuUsageSlider.value = String(settings.gpu_usage_percent);
    }
    if (gpuMaxLayersSlider && settings.gpu_max_layers !== undefined) {
      gpuMaxLayersSlider.value = String(settings.gpu_max_layers);
    }
    syncAccelerationUiLabels();
    setAccelerationStatus(formatAccelerationSnapshot(data, 'Acceleration settings updated.'));
  } catch (err) {
    setAccelerationStatus('Failed to apply acceleration settings\n' + formatClientError(err));
  }
}

function openBrowserAppWindow(targetUrl = '/?desktop_mode=1') {
  const features = [
    'popup=yes',
    'noopener=yes',
    'noreferrer=yes',
    'resizable=yes',
    'scrollbars=yes',
    'width=1440',
    'height=920'
  ].join(',');

  const opened = window.open(targetUrl, 'openfist_desktop_window', features);
  if (opened && typeof opened.focus === 'function') {
    opened.focus();
    return true;
  }
  return false;
}

async function maybePromptPwaInstall() {
  if (!deferredInstallPrompt) return false;
  try {
    const prompt = deferredInstallPrompt;
    deferredInstallPrompt = null;
    await prompt.prompt();
    const choice = await prompt.userChoice;
    return Boolean(choice && choice.outcome === 'accepted');
  } catch (_) {
    return false;
  }
}

function initAppInstallSupport() {
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/service-worker.js').catch(() => {});
  }

  window.addEventListener('beforeinstallprompt', (event) => {
    event.preventDefault();
    deferredInstallPrompt = event;
  });

  window.addEventListener('appinstalled', () => {
    deferredInstallPrompt = null;
    setDesktopShellStatus('Open Fist app installed. Use this button to relaunch anytime.');
  });
}

function getTauriInvoke() {
  const tauriV2 = window.__TAURI__;
  if (tauriV2 && tauriV2.core && typeof tauriV2.core.invoke === 'function') {
    return tauriV2.core.invoke;
  }

  const tauriV1 = window.__TAURI__;
  if (tauriV1 && typeof tauriV1.invoke === 'function') {
    return tauriV1.invoke;
  }

  const internals = window.__TAURI_INTERNALS__;
  if (internals && typeof internals.invoke === 'function') {
    return internals.invoke;
  }

  return null;
}

function initDesktopNativePanel() {
  if (!desktopNativePanel) return;
  const invoke = getTauriInvoke();
  if (!invoke) {
    desktopNativePanel.style.display = 'none';
    return;
  }

  desktopNativePanel.style.display = 'block';
  setNativeShellResult('Desktop native API detected. You can start/stop stack from this shell.');
}

async function startStackNative() {
  const invoke = getTauriInvoke();
  if (!invoke) {
    setNativeShellResult('Desktop native API unavailable in browser mode.');
    return;
  }

  setNativeShellResult('Starting stack via desktop shell...');
  try {
    const data = await invoke('start_stack_cmd');
    setNativeShellResult(JSON.stringify(data, null, 2));
  } catch (err) {
    setNativeShellResult('Failed to start stack\n' + formatClientError(err));
  }
}

async function stopStackNative() {
  const invoke = getTauriInvoke();
  if (!invoke) {
    setNativeShellResult('Desktop native API unavailable in browser mode.');
    return;
  }

  setNativeShellResult('Stopping stack via desktop shell...');
  try {
    const data = await invoke('stop_stack_cmd');
    setNativeShellResult(JSON.stringify(data, null, 2));
  } catch (err) {
    setNativeShellResult('Failed to stop stack\n' + formatClientError(err));
  }
}

async function testDesktopNotification() {
  const invoke = getTauriInvoke();
  if (!invoke) {
    setNativeShellResult('Desktop native API unavailable in browser mode.');
    return;
  }

  try {
    await invoke('send_native_notification', {
      title: 'Open Fist Desktop',
      body: 'Desktop shell integration is active.'
    });
    setNativeShellResult('Desktop notification sent.');
  } catch (err) {
    setNativeShellResult('Failed to send desktop notification\n' + formatClientError(err));
  }
}

async function fetchDesktopShellInfo() {
  try {
    const res = await fetch('/api/desktop-shell-info');
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || ('HTTP ' + res.status));
    }
    desktopShellInfoCache = data;
    const scheme = data.protocol_scheme || 'openfist';
    setDesktopShellStatus('Desktop shell protocol: ' + scheme + '://launch');
    return data;
  } catch (err) {
    setDesktopShellStatus('Desktop shell status: unavailable\n' + formatClientError(err));
    throw err;
  }
}

async function launchDesktopShell() {
  if (openDesktopAppBtn) openDesktopAppBtn.disabled = true;
  try {
    const info = desktopShellInfoCache || await fetchDesktopShellInfo();
    const launchUri = info.launch_uri;
    const uiUrl = (info.ui_url || '/').trim() || '/';
    const fallbackUrl = uiUrl.includes('?') ? (uiUrl + '&desktop_mode=1') : (uiUrl + '?desktop_mode=1');

    if (!launchUri) {
      const popupOpened = openBrowserAppWindow(fallbackUrl);
      setDesktopShellStatus(
        popupOpened
          ? 'Desktop protocol is unavailable. Opened standalone Open Fist app window instead.'
          : 'Desktop protocol unavailable and popup was blocked. Allow popups for this site.'
      );
      return;
    }

    let likelyOpened = false;
    const markLikelyOpened = () => {
      likelyOpened = true;
    };
    const onVisibility = () => {
      if (document.hidden) {
        likelyOpened = true;
      }
    };

    window.addEventListener('blur', markLikelyOpened, { once: true });
    document.addEventListener('visibilitychange', onVisibility);

    const iframe = document.createElement('iframe');
    iframe.style.display = 'none';
    iframe.src = launchUri;
    document.body.appendChild(iframe);

    await new Promise((resolve) => setTimeout(resolve, 1600));

    document.removeEventListener('visibilitychange', onVisibility);
    if (iframe && iframe.parentNode) {
      iframe.parentNode.removeChild(iframe);
    }

    if (likelyOpened) {
      setDesktopShellStatus('Launch requested.');
      return;
    }

    const popupOpened = openBrowserAppWindow(fallbackUrl);
    if (!popupOpened) {
      setDesktopShellStatus('Desktop app not detected and popup was blocked. Allow popups for this site.');
      return;
    }

    const installed = await maybePromptPwaInstall();
    if (installed) {
      setDesktopShellStatus('Desktop app installed. You can launch it from your OS app menu next time.');
      return;
    }

    setDesktopShellStatus('Desktop app not detected. Opened standalone Open Fist app window (no setup needed).');
  } catch (err) {
    setDesktopShellStatus('Desktop shell launch failed\n' + formatClientError(err));
  } finally {
    if (openDesktopAppBtn) openDesktopAppBtn.disabled = false;
  }
}

/* ---------------------------------------------------------------------------
 * Capabilities panel.
 *
 * "Load Agents" used to sit here. It did not load agents: it printed one
 * agent's recent runs into #agents, which lives in the right rail -- collapsed
 * by default -- so clicking it produced no visible change at all. The endpoints
 * that answer "what can this system actually do" (/api/skills, /api/routes,
 * /api/tools/reliability) were built and never wired to anything. This is that
 * surface, in a modal, so its output cannot land somewhere the user cannot see.
 * ------------------------------------------------------------------------- */

function capRow(name, meta, enabled) {
  const row = document.createElement('div');
  row.className = 'cap-row';
  if (enabled !== undefined) {
    const pill = document.createElement('span');
    pill.className = 'cap-pill ' + (enabled ? 'on' : 'off');
    pill.textContent = enabled ? 'on' : 'off';
    row.appendChild(pill);
  }
  const label = document.createElement('span');
  label.className = 'cap-name';
  label.textContent = name;
  row.appendChild(label);
  if (meta) {
    const m = document.createElement('span');
    m.className = 'cap-meta';
    m.textContent = meta;
    row.appendChild(m);
  }
  return row;
}

function capRender(el, rows, emptyText) {
  if (!el) return;
  el.textContent = '';
  if (!rows.length) {
    const empty = document.createElement('div');
    empty.className = 'cap-empty';
    empty.textContent = emptyText;
    el.appendChild(empty);
    return;
  }
  rows.forEach((r) => el.appendChild(r));
}

function capFail(el, err) {
  if (!el) return;
  el.textContent = '';
  const d = document.createElement('div');
  d.className = 'cap-empty';
  // Say it could not be read. An empty list and a failed fetch are not the same thing.
  d.textContent = 'Could not read this: ' + formatClientError(err);
  el.appendChild(d);
}

async function capLoadSkills() {
  const el = document.getElementById('capSkills');
  try {
    const res = await fetch('/api/skills?include_disabled=true');
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.status);
    const rows = (data.skills || []).map((sk) => {
      const uses = sk.uses ?? sk.use_count ?? 0;
      const rel = sk.reliability;
      const meta = (rel === undefined || rel === null ? '' : (Math.round(rel * 100) + '% · ')) + uses + ' use(s)';
      return capRow(sk.name || sk.goal_pattern || ('skill #' + sk.id), meta, sk.enabled !== false);
    });
    capRender(el, rows, 'No skills compiled yet. They are built from verified runs.');
  } catch (err) { capFail(el, err); }
}

async function capLoadRoutes() {
  const el = document.getElementById('capRoutes');
  try {
    const res = await fetch('/api/routes');
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.status);
    const rows = (data.routes || []).map((rt) => {
      const meta = [rt.capability, (rt.successes ?? 0) + 'W/' + (rt.failures ?? 0) + 'L']
        .filter(Boolean).join(' · ');
      return capRow(rt.route || rt.target || ('route #' + rt.id), meta, rt.enabled !== false);
    });
    capRender(el, rows, 'No routes learned yet. Correct the agent ("use X instead") and it records one.');
  } catch (err) { capFail(el, err); }
}

async function capLoadTools() {
  const el = document.getElementById('capTools');
  try {
    const res = await fetch('/api/tools/reliability');
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.status);
    const list = data.tools || data.reliability || [];
    const rows = (Array.isArray(list) ? list : Object.keys(list).map((k) => Object.assign({ tool: k }, list[k])))
      .map((t) => {
        const calls = t.calls ?? t.total ?? 0;
        const rate = t.reliability ?? t.success_rate;
        const meta = (rate === undefined || rate === null ? '' : (Math.round(rate * 100) + '% · ')) + calls + ' call(s)';
        return capRow(t.tool || t.name || 'tool', meta, t.enabled !== false);
      });
    capRender(el, rows, 'No tool calls recorded yet.');
  } catch (err) { capFail(el, err); }
}

async function capLoadAgents() {
  const el = document.getElementById('capAgents');
  try {
    const res = await fetch('/api/agents?limit=8');
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.status);
    const rows = [];
    (data.agents || []).forEach((agent) => {
      rows.push(capRow(
        agent.name || agent.agent_id || 'agent',
        (agent.status || 'unknown') + ' · step ' + (agent.current_step ?? '-') + '/' + (agent.max_steps ?? '-')
      ));
      (agent.recent_runs || []).slice(0, 5).forEach((run) => {
        rows.push(capRow('  #' + (run.run_id ?? '-') + ' ' + (run.goal || '(no goal)').slice(0, 70),
                         run.status || 'unknown'));
      });
    });
    capRender(el, rows, 'No agent activity yet.');
  } catch (err) { capFail(el, err); }
}

/* §11ai: drafts the system wrote from its own clean runs. The owner's click is the only thing
 * that turns a draft into a route -- so the button is here, next to what it would enable. */
async function capDraftAction(name, action, btn) {
  if (btn) btn.disabled = true;
  try {
    const opts = action === 'discard'
      ? { method: 'DELETE' }
      : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled: action === 'enable' }) };
    const url = '/api/skill-packs/drafts/' + encodeURIComponent(name) + (action === 'discard' ? '' : '/enable');
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || res.status);
  } catch (err) {
    alert('Could not ' + action + ' draft "' + name + '": ' + formatClientError(err));
  } finally {
    await Promise.all([capLoadSkillDrafts(), capLoadSkillPacks()]);
  }
}

function capButton(label, onClick, cls) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = cls || 'btn-ghost';
  b.textContent = label;
  b.addEventListener('click', () => onClick(b));
  return b;
}

async function capLoadSkillDrafts() {
  const el = document.getElementById('capSkillDrafts');
  try {
    const res = await fetch('/api/skill-packs/drafts');
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.status);
    const rows = (data.drafts || []).map((d) => {
      const goal = (d.draft && d.draft.goal) ? d.draft.goal : (d.examples && d.examples[0]) || '';
      const meta = [goal ? '"' + goal + '"' : '', (d.platforms || []).join('/'),
        d.read_only ? 'read-only' : (d.confirm ? 'changes the machine · asks first' : 'changes the machine'),
        d.error ? 'BROKEN: ' + d.error : ''].filter(Boolean).join(' · ');
      const row = capRow(d.name, meta, d.enabled === true);
      const actions = document.createElement('div');
      actions.className = 'cap-actions';
      if (!d.error) {
        actions.appendChild(capButton(d.enabled ? 'Turn off' : 'Enable', (b) => capDraftAction(d.name, d.enabled ? 'disable' : 'enable', b),
          d.enabled ? 'btn-ghost' : 'btn-primary'));
      }
      actions.appendChild(capButton('Discard', (b) => { if (confirm('Discard draft "' + d.name + '"? The file is deleted.')) capDraftAction(d.name, 'discard', b); }));
      row.appendChild(actions);
      return row;
    });
    capRender(el, rows, 'No drafts yet. When a run works out a question about this computer with one script, its draft appears here.');
  } catch (err) { capFail(el, err); }
}

async function capLoadSkillPacks() {
  const el = document.getElementById('capSkillPacks');
  try {
    const res = await fetch('/api/skill-packs');
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.status);
    const rows = (data.skills || []).map((sk) => {
      const rate = sk.success_rate;
      const meta = [sk.kind, (sk.platforms || []).join('/'),
        sk.confirm ? 'asks first' : (sk.read_only ? 'read-only' : 'acts'),
        (rate === undefined || rate === null) ? (sk.runs ? sk.runs + ' run(s)' : 'never run') : (Math.round(rate * 100) + '% of ' + sk.runs + ' run(s)'),
        sk.last_error ? 'last error: ' + sk.last_error : ''].filter(Boolean).join(' · ');
      return capRow(sk.name, meta, sk.enabled !== false);
    });
    (data.errors || []).forEach((e) => rows.push(capRow('!! ' + e.file, e.error, false)));
    capRender(el, rows, 'No skill packs loaded. Files go in skill-packs/ and load on reload.');
  } catch (err) { capFail(el, err); }
}

/* 11fr SI0: the improvement scoreboard -- if these numbers do not move, nothing improved. */
async function capLoadImprovement() {
  const el = document.getElementById('capImprovement');
  try {
    const res = await fetch('/api/improvement');
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.status);
    const rate = (b) => (b ? (b.passed + '/' + b.total) : 'not run');
    const rows = (data.weeks || []).map((w) => {
      const share = (w.no_model_share === null || w.no_model_share === undefined) ? '-' : (Math.round(w.no_model_share * 100) + '%');
      const meta = 'bench ' + rate(w.bench) + ' · held-out ' + rate(w.heldout) + ' · ' + w.requests + ' request(s), '
        + w.answered_well + ' well · ' + share + ' no model call · ' + w.corrections + ' correction(s)';
      return capRow('Week of ' + w.week, meta);
    });
    (data.nights || []).slice(0, 3).forEach((n) => {
      rows.push(capRow('Night ' + String(n.finished_at || n.armed_at || '').slice(0, 10) + ': ' + n.status,
        String(n.summary || n.note || '').slice(0, 160)));
    });
    capRender(el, rows, data.enabled === false ? 'Self-improvement is off (OPENFIST_SELF_IMPROVE=false).' : 'No records to score yet.');
  } catch (err) { capFail(el, err); }
}

async function loadCapabilities() {
  await Promise.all([capLoadImprovement(), capLoadSkillDrafts(), capLoadSkillPacks(), capLoadSkills(), capLoadRoutes(), capLoadTools(), capLoadAgents()]);
}

function openCapabilities() {
  const overlay = document.getElementById('capabilitiesOverlay');
  const modal = document.getElementById('capabilitiesModal');
  if (overlay) overlay.style.display = 'block';
  if (modal) modal.style.display = 'block';
  loadCapabilities();
}

function closeCapabilities() {
  const overlay = document.getElementById('capabilitiesOverlay');
  const modal = document.getElementById('capabilitiesModal');
  if (overlay) overlay.style.display = 'none';
  if (modal) modal.style.display = 'none';
}

/* The agent's own replies say "It is in Your Files, and shown below" -- but that
 * panel lives in the right rail, which is collapsed by default. Give the phrase
 * somewhere to point. */
function showYourFiles() {
  const rightPanel = document.getElementById('rightPanel');
  if (!rightPanel || rightPanel.offsetParent === null) openOutputPanel();
  loadFiles();
  const list = document.getElementById('filesList');
  if (list && list.scrollIntoView) list.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

/* Status modal: render /api/diagnostics/reachability, which knows whether the
 * image backend is reachable and what is blocking remote access. It existed and
 * nothing in the UI called it. */
async function loadDiagnostics() {
  const el = document.getElementById('diagnosticsPanel');
  if (!el) return;
  try {
    const res = await fetch('/api/diagnostics/reachability');
    const data = await res.json();
    el.textContent = '';

    const img = data.image_backend || {};
    const rows = [[
      Boolean(img.ready), 'Image generation',
      img.ready ? (img.detail || 'ready') : (img.detail || 'not reachable')
    ]];
    rows.push([Boolean(data.secure_context), 'Secure context',
               data.secure_context ? 'clipboard, mic and install-to-home-screen available'
                                   : 'needs HTTPS or localhost']);
    (((data.remote_access || {}).checks) || []).forEach((c) => {
      rows.push([Boolean(c.ok), c.check, c.ok ? (c.why || '') : (c.fix || c.why || '')]);
    });

    rows.forEach(([ok, name, why]) => {
      const row = document.createElement('div');
      row.className = 'diag-row';
      const dot = document.createElement('span');
      dot.className = 'diag-dot ' + (ok ? 'ok' : 'no');
      const label = document.createElement('span');
      label.textContent = name;
      const detail = document.createElement('span');
      detail.className = 'diag-why';
      detail.textContent = why || '';
      row.appendChild(dot); row.appendChild(label); row.appendChild(detail);
      el.appendChild(row);
    });
  } catch (err) {
    el.textContent = 'Diagnostics unavailable: ' + formatClientError(err);
  }
}

async function runConnectivityCheck(options = {}) {
  const includeFrame = options.includeFrame !== false;
  if (connectionStatus) connectionStatus.textContent = 'Connection status: checking...';
  const lines = [];
  lines.push('Page protocol: ' + window.location.protocol);
  lines.push('Page URL: ' + window.location.href);

  try {
    const uiRes = await fetch('/api/ui-version');
    const uiInfo = await uiRes.json();
    lines.push('/api/ui-version: ' + (uiRes.ok ? 'ok' : 'error'));
    lines.push('ui version: ' + (uiInfo.ui_version || 'unknown'));
  } catch (err) {
    lines.push('/api/ui-version: error -> ' + formatClientError(err));
  }

  try {
    const healthRes = await fetch('/health');
    const health = await healthRes.json();
    lines.push('/health: ' + (healthRes.ok ? 'ok' : 'error'));
    lines.push('service status: ' + (health.status || 'unknown'));
  } catch (err) {
    lines.push('/health: error -> ' + formatClientError(err));
  }

  if (includeFrame) {
    try {
      const frameRes = await fetch('/api/frame?image_format=jpeg&timeout_seconds=5');
      const frame = await frameRes.json();
      const frameOk = Boolean(frameRes.ok && frame.ok && frame.frame && frame.frame.ok);
      if (frameOk) {
        lines.push('/api/frame: ok');
      } else if (isExpectedHostControlFrameIssue(frame)) {
        lines.push('/api/frame: ' + getOptionalFrameUnavailableMessage());
      } else {
        lines.push('/api/frame: unavailable');
        lines.push('frame detail: ' + JSON.stringify(frame).slice(0, 450));
      }
    } catch (err) {
      lines.push('/api/frame: error -> ' + formatClientError(err));
    }
  }

  if (connectionStatus) connectionStatus.textContent = lines.join('\n');
}

// =====================================================================
// §11av — the composer hands its text over exactly once
// =====================================================================
// "When I send text, I think we should clear the text field. As it is today, I send the message
// and it stays in the field, so I need to select all and type a new message." (2026-09-12)
//
// FOUR buttons read #goal -- Run Agent, Quick Ask, Search, Image -- and not one of them cleared
// it. Clearing in four places is how three of them end up doing it and the fourth does not, so
// there is one function now: it reads, trims, clears, and puts the composer back to one line.
var lastSentGoal = '';

function takeGoalFromComposer() {
  var el = document.getElementById('goal');
  if (!el) return '';
  var text = String(el.value || '').trim();
  if (!text) return '';
  lastSentGoal = text;
  el.value = '';
  if (window.__ofResetComposer) window.__ofResetComposer();
  return text;
}

function restoreComposerText(text) {
  // Anything that fails BEFORE the message reaches the transcript puts it back. Losing what
  // someone typed because an upload 500'd is not an acceptable way to clear a box.
  var el = document.getElementById('goal');
  if (!el || !text) return;
  el.value = text;
  if (window.__ofResetComposer) window.__ofResetComposer();
}

async function runQuick() {
  var goal = takeGoalFromComposer();
  if (!goal) {
    if (result) result.textContent = 'Goal is required.';
    return;
  }
  if (result) result.textContent = 'Running quick ask...';
  if (trace) trace.textContent = '(not used in quick mode)';

  // Handle file uploads
  var uploadedFiles = await uploadPendingFiles();
  if (uploadedFiles.length) {
    var fileContext = uploadedFiles.map(function(f) {
      var info = '[Attached: ' + f.name + ' (' + formatSize(f.size) + ')]';
      if (f.is_text && f.preview) info += '\\n```\\n' + f.preview + '\\n```';
      return info;
    }).join('\\n');
    goal = goal.trim() + '\\n\\n' + fileContext;
  }

  if (goal.trim()) {
    addChatMessage('user', goal.trim());
  }
  try {
    const data = await streamQuickRun(goal);
    const finalText = data.response || JSON.stringify(data, null, 2);
    if (result) result.textContent = finalText;
  } catch (err) {
    const errorText = formatClientError(err);
    if (result) result.textContent = errorText;
    addChatMessage('ai_result', 'Quick ask failed: ' + errorText);
  }
}

// --- agent screenshots -------------------------------------------------------
// A screenshot the agent takes lands on the host PC as a file the service cannot read and the
// browser cannot open (C:\...). The service now returns the frames inline as base64, and they are
// rendered here rather than pushed into chat history, which is persisted to localStorage.
function renderAgentScreenshots(shots) {
  if (!result || !result.parentNode) return 0;
  var host = document.getElementById('agent-screenshots');
  if (!host) {
    host = document.createElement('div');
    host.id = 'agent-screenshots';
    host.className = 'agent-screenshots';
    result.parentNode.insertBefore(host, result.nextSibling);
  }
  clearElement(host);
  if (!Array.isArray(shots) || !shots.length) {
    host.style.display = 'none';
    return 0;
  }
  host.style.display = 'block';

  var heading = document.createElement('div');
  heading.className = 'agent-screenshots-heading';
  heading.textContent = shots.length === 1 ? 'Screenshot' : (shots.length + ' screenshots');
  host.appendChild(heading);

  var shown = 0;
  shots.forEach(function(shot) {
    if (!shot) return;
    // Saved into the runner workspace it is a real downloadable file that survives a reload; the
    // inline base64 is only the fallback for when that write failed.
    var src = shot.url
      ? shot.url
      : ((typeof shot.b64 === 'string' && shot.b64)
          ? ('data:' + (shot.mime_type || 'image/png') + ';base64,' + shot.b64)
          : '');
    if (!src) return;
    var figure = document.createElement('figure');
    figure.className = 'agent-screenshot';

    var img = document.createElement('img');
    img.src = src;
    img.alt = 'Screenshot from step ' + (shot.step != null ? shot.step : '?');
    img.loading = 'lazy';
    img.style.maxWidth = '100%';
    img.style.borderRadius = '6px';
    img.style.cursor = 'zoom-in';
    img.addEventListener('click', function() {
      var w = window.open('');
      if (w) w.document.write('<img src="' + img.src + '" style="max-width:100%">');
    });
    figure.appendChild(img);

    var caption = document.createElement('figcaption');
    caption.className = 'agent-screenshot-caption';
    var bits = [];
    if (shot.step != null) bits.push('step ' + shot.step);
    if (shot.tool) bits.push(shot.tool);
    if (shot.file) bits.push('/workspace/' + shot.file);
    if (shot.path) bits.push('host: ' + shot.path);
    caption.textContent = bits.join(' · ');
    figure.appendChild(caption);

    if (shot.url) {
      var dl = document.createElement('a');
      dl.href = shot.url;
      dl.textContent = 'download';
      dl.className = 'agent-screenshot-download';
      dl.setAttribute('download', '');
      caption.appendChild(document.createTextNode(' · '));
      caption.appendChild(dl);
    }

    host.appendChild(figure);
    shown += 1;
  });
  if (!shown) host.style.display = 'none';
  return shown;
}

// The owner's answer to "sign in or abort". Two real buttons, because a run that is waiting on a
// person must give that person a way to say no (stated 2026-09-07: "who can sign in or choose to
// abort"). The buttons disappear once answered, and the run continues or stops on the server.
// The run this pop-up is currently showing, and a guard so the background poll never clobbers a
// click that is mid-flight.
let signInCurrentRunId = null;
let signInAnswering = false;

// --- Remote sign-in live view (11z-B) ------------------------------------------------
// The owner completes a one-time sign-in from here: OpenFist streams the page and forwards the
// owner's own taps and keystrokes. The AI never types a credential (11v) -- these calls go to the
// login-gated /api/agent/sign-in-* endpoints, and the AI's own path is hard-refused server-side.
let signInViewTimer = null;
let signInViewInFlight = false;
const signInViewMeta = { session_id: '', run_id: '', viewport: { width: 1280, height: 900 } };
let signInLiveWired = false;
let signInMaskManual = false;   // the owner pressed the eye; stop auto-switching until the field changes
let signInLastFocusKey = '';

function signInLiveEls() {
  return {
    here: document.getElementById('signInHere'),
    live: document.getElementById('signInLive'),
    view: document.getElementById('signInView'),
    empty: document.getElementById('signInViewEmpty'),
    field: document.getElementById('signInTypeField'),
    send: document.getElementById('signInSend'),
    mask: document.getElementById('signInMask'),
    focusBox: document.getElementById('signInFocusBox'),
    focusCap: document.getElementById('signInFocus'),
    status: document.getElementById('signInStatus'),
    pageLabel: document.getElementById('signInPageLabel'),
  };
}

async function refreshSignInView() {
  const el = signInLiveEls();
  if (!el.view || !el.live || el.live.hidden || signInViewInFlight) return;
  signInViewInFlight = true;
  try {
    const q = new URLSearchParams();
    if (signInViewMeta.session_id) q.set('session_id', signInViewMeta.session_id);
    if (signInViewMeta.run_id) q.set('run_id', signInViewMeta.run_id);
    const res = await fetch('/api/agent/sign-in-view?' + q.toString());
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const data = await res.json();
    if (data.image_base64) {
      el.view.src = 'data:' + (data.mime_type || 'image/png') + ';base64,' + data.image_base64;
      el.view.hidden = false;
      if (el.empty) el.empty.hidden = true;
      if (data.viewport && data.viewport.width) signInViewMeta.viewport = data.viewport;
      if (el.pageLabel) {
        // Name the tab being streamed. A click that opens a new tab used to leave the picture on the
        // old one with nothing to say so -- he tapped Sign in three times (2026-09-07).
        let host = '';
        try { host = data.url ? new URL(data.url).host : ''; } catch (_) { host = ''; }
        const tabs = Number(data.tab_count || 1);
        el.pageLabel.textContent = 'Showing: ' + (data.title || host || 'the page')
          + (host && data.title ? ' \u2014 ' + host : '')
          + (tabs > 1 ? '  (newest of ' + tabs + ' tabs)' : '');
      }
      renderSignInFocus(data.focused, el);
    }
  } catch (err) {
    // Once a frame has rendered, a failed refresh is a passing hiccup -- report it beside the box,
    // not as a black slab under the page he is reading (2026-09-07).
    const msg = String((err && err.message) ? err.message : err);
    if (el.view && !el.view.hidden) {
      signInStatus('The picture paused (' + msg + '). It will catch up.', true);
    } else if (el.empty) {
      el.empty.hidden = false;
      el.empty.textContent = 'Could not load the page: ' + msg;
    }
  } finally {
    signInViewInFlight = false;
  }
}

// Show WHICH box on the page the owner's tap landed in. Without this the type box is a guess --
// "there's a spot for a password, where does my username go?" (asked 2026-09-07). The answer is
// that the box types into whatever field you tapped, so the UI has to say which one that is.
function renderSignInFocus(focused, el) {
  const f = (focused && typeof focused === 'object') ? focused : null;
  const key = f ? (String(f.label) + '|' + String(f.type)) : '';
  if (key !== signInLastFocusKey) { signInLastFocusKey = key; signInMaskManual = false; }
  if (!f || !el.view || el.view.hidden) {
    if (el.focusBox) el.focusBox.hidden = true;
    if (el.focusCap) { el.focusCap.textContent = 'Tap a field on the page to start.'; el.focusCap.classList.add('idle'); }
    if (el.field) el.field.placeholder = 'Tap a field above first';
    return;
  }
  // Percentages of the page viewport, NOT measured pixels: the frame is set as an <img> src and the
  // first render happens before layout settles, so getBoundingClientRect() put the box over the wrong
  // field. A percentage box tracks the image through load and every resize with no measurement.
  const vp = signInViewMeta.viewport || { width: 1280, height: 900 };
  const pct = (v, total) => (Math.max(0, v || 0) / (total || 1)) * 100;
  if (el.focusBox) {
    el.focusBox.style.left = pct(f.x, vp.width).toFixed(2) + '%';
    el.focusBox.style.top = pct(f.y, vp.height).toFixed(2) + '%';
    el.focusBox.style.width = Math.min(100, pct(f.width, vp.width)).toFixed(2) + '%';
    el.focusBox.style.height = Math.min(100, pct(f.height, vp.height)).toFixed(2) + '%';
    el.focusBox.hidden = false;
  }
  if (el.focusCap) {
    el.focusCap.textContent = 'Typing into: ' + String(f.label || 'this field') + (f.secret ? ' — hidden as you type' : '');
    el.focusCap.classList.remove('idle');
  }
  if (el.field) {
    el.field.placeholder = 'Type your ' + String(f.label || 'entry').toLowerCase();
    if (!signInMaskManual) {
      el.field.type = f.secret ? 'password' : 'text';
      if (el.mask) el.mask.textContent = f.secret ? '🙈' : '👁';
    }
  }
}

function startSignInLiveView() {
  const el = signInLiveEls();
  if (!el.live) return;
  el.live.hidden = false;
  if (el.here) el.here.textContent = 'Hide the page';
  refreshSignInView();
  if (signInViewTimer) clearInterval(signInViewTimer);
  signInViewTimer = setInterval(refreshSignInView, 1300);
}

function stopSignInLiveView() {
  if (signInViewTimer) { clearInterval(signInViewTimer); signInViewTimer = null; }
  const el = signInLiveEls();
  if (el.live) el.live.hidden = true;
  if (el.here) el.here.textContent = 'Sign in here on my phone';
}

async function sendSignInInput(body) {
  const payload = Object.assign({}, body);
  if (signInViewMeta.session_id) payload.session_id = signInViewMeta.session_id;
  if (signInViewMeta.run_id) payload.run_id = signInViewMeta.run_id;
  try {
    const res = await fetch('/api/agent/sign-in-input', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || ('HTTP ' + res.status));
    signInStatus('', false);
  } catch (err) {
    // An input error belongs next to the box you typed in -- not over the page you are reading.
    signInStatus(String((err && err.message) ? err.message : err), true);
  }
  setTimeout(refreshSignInView, 250);
}

function signInStatus(text, isError) {
  const el = signInLiveEls();
  if (!el.status) return;
  if (!text) { el.status.hidden = true; el.status.textContent = ''; return; }
  el.status.hidden = false;
  el.status.textContent = text;
  el.status.classList.toggle('ok', !isError);
}

function wireSignInLiveOnce() {
  if (signInLiveWired) return;
  const el = signInLiveEls();
  if (!el.view || !el.here) return;
  signInLiveWired = true;
  el.here.addEventListener('click', () => {
    const live = document.getElementById('signInLive');
    if (live && live.hidden) startSignInLiveView(); else stopSignInLiveView();
  });
  el.view.addEventListener('click', (e) => {
    const rect = el.view.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const vp = signInViewMeta.viewport || { width: 1280, height: 900 };
    const x = Math.round(((e.clientX - rect.left) / rect.width) * vp.width);
    const y = Math.round(((e.clientY - rect.top) / rect.height) * vp.height);
    sendSignInInput({ action: 'click', x: x, y: y });
    if (el.field) el.field.focus();
  });
  if (el.send && el.field) {
    const doSend = () => { const t = el.field.value; if (t) { sendSignInInput({ action: 'type', text: t }); el.field.value = ''; } };
    el.send.addEventListener('click', doSend);
    el.field.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); doSend(); setTimeout(() => sendSignInInput({ action: 'key', key: 'Enter' }), 120); }
    });
  }
  if (el.mask && el.field) {
    el.mask.addEventListener('click', () => {
      signInMaskManual = true;
      el.field.type = (el.field.type === 'password') ? 'text' : 'password';
      el.mask.textContent = (el.field.type === 'password') ? '🙈' : '👁';
      el.field.focus();
    });
  }
  document.querySelectorAll('#signInLive .signin-key').forEach((btn) => {
    btn.addEventListener('click', () => sendSignInInput({ action: 'key', key: btn.getAttribute('data-key') }));
  });
}

function _signInEls() {
  return {
    modal: document.getElementById('signInModal'),
    chip: document.getElementById('signInChip'),
    body: document.getElementById('signInBody'),
    note: document.getElementById('signInNote'),
    wait: document.getElementById('signInWait'),
    cont: document.getElementById('signInContinue'),
    abort: document.getElementById('signInAbort'),
    min: document.getElementById('signInMinimize'),
  };
}

// Back-compat: some callers still ask to clear the choice. Close the pop-up and drop the old
// inline box if a previous build left one.
function clearPendingInputChoices() {
  const legacy = document.getElementById('pendingInputChoices');
  if (legacy && legacy.parentNode) legacy.parentNode.removeChild(legacy);
  closeSignInModal();
}

function closeSignInModal() {
  const el = _signInEls();
  if (el.modal) el.modal.classList.remove('open');
  if (el.chip) el.chip.classList.remove('show');
  stopSignInLiveView();
  const rf = document.getElementById('restartFields'); if (rf) rf.hidden = true;
  const sv = document.getElementById('secretValue'); if (sv) { sv.value = ''; sv.dataset.runId = ''; }   // 11fm.2: a key never waits in a closed dialog
  const jf = document.getElementById('jobFields'); if (jf) { jf.hidden = true; jf.dataset.runId = ''; }
  const sf = document.getElementById('secretFields'); if (sf) sf.hidden = true;
  signInCurrentRunId = null;
}

function minimizeSignInModal() {
  const el = _signInEls();
  if (el.modal) el.modal.classList.remove('open');
  if (el.chip && signInCurrentRunId) el.chip.classList.add('show');
  stopSignInLiveView();
}

async function answerSignIn(action, button) {
  const el = _signInEls();
  signInAnswering = true;
  [el.cont, el.abort].forEach((b) => { if (b) b.disabled = true; });
  if (button) button.textContent = action === 'abort' ? 'Stopping…' : 'Checking…';
  try {
    const res = await fetch('/api/agent/pending-input', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: action, run_id: signInCurrentRunId ? String(signInCurrentRunId) : undefined }),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || ('HTTP ' + res.status));
    appendSystemMessage(action === 'abort' ? 'You chose to stop this task.' : 'You said you have signed in; checking the page.');
    closeSignInModal();
  } catch (err) {
    if (button) button.textContent = 'Failed: ' + err.message;
    [el.cont, el.abort].forEach((b) => { if (b) b.disabled = false; });
  } finally {
    signInAnswering = false;
  }
}

// Open (or refresh) the pop-up for a pending-input entry. Idempotent: called from the live
// stream event AND from the background poll, so it must not reset a modal already showing this
// run or fight a click in flight.

// 11bu: the owner authorises a LAN restart here -- types the server name back plus an admin
// username and password. The password is sent once with the answer and never held by the page.
async function answerRemoteRestart(action, button) {
  const el = _signInEls();
  if (action !== 'continue') { return answerSignIn('abort', button); }
  const server = (document.getElementById('restartServerConfirm') || {}).value || '';
  const username = (document.getElementById('restartUser') || {}).value || '';
  const password = (document.getElementById('restartPass') || {}).value || '';
  signInAnswering = true;
  [el.cont, el.abort].forEach((b) => { if (b) b.disabled = true; });
  if (button) button.textContent = 'Restarting…';
  try {
    const res = await fetch('/api/agent/pending-input', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'continue', run_id: signInCurrentRunId ? String(signInCurrentRunId) : undefined,
                             server_confirm: server, username: username, password: password }),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || ('HTTP ' + res.status));
    const pw = document.getElementById('restartPass'); if (pw) pw.value = '';
    appendSystemMessage('Restart authorised; the command is being sent.');
    closeSignInModal();
  } catch (err) {
    if (button) { button.textContent = 'Failed: ' + err.message; button.disabled = false; }
    if (el.abort) el.abort.disabled = false;
  } finally {
    signInAnswering = false;
  }
}

// 11bv: questions a job form asked that OpenFist has never seen. Labels come from a third-party page,
// so everything is built with textContent, never innerHTML. Answered once, remembered for every form.
function renderJobQuestions(box, questions) {
  while (box.firstChild) box.removeChild(box.firstChild);
  (questions || []).forEach((q) => {
    const label = document.createElement('label');
    label.className = 'restart-label';
    label.textContent = String(q.label || q.key || 'Question');
    let input;
    if (q.options && q.options.length) {
      input = document.createElement('select');
      const blank = document.createElement('option'); blank.value = ''; blank.textContent = 'Choose…'; input.appendChild(blank);
      q.options.forEach((o) => { const opt = document.createElement('option'); opt.value = String(o); opt.textContent = String(o); input.appendChild(opt); });
    } else if (q.long) {
      input = document.createElement('textarea'); input.rows = 6;
      if (q.draft) { input.value = String(q.draft); input.title = 'Drafted from your documents — edit before saving.'; }
    } else {
      input = document.createElement('input'); input.type = 'text'; input.autocomplete = 'off';
    }
    input.className = 'restart-input';
    input.dataset.key = String(q.key || '');
    label.appendChild(input);
    box.appendChild(label);
  });
  const hint = document.createElement('p');
  hint.className = 'restart-hint';
  hint.textContent = 'Answered once, remembered for every application after this. Nothing is submitted until you confirm.';
  box.appendChild(hint);
}

async function answerJobQuestions(action, button) {
  const el = _signInEls();
  if (action !== 'continue') { return answerSignIn('abort', button); }
  const answers = {};
  document.querySelectorAll('#jobFields [data-key]').forEach((i) => { answers[i.dataset.key] = String(i.value || '').trim(); });
  signInAnswering = true;
  [el.cont, el.abort].forEach((b) => { if (b) b.disabled = true; });
  if (button) button.textContent = 'Saving…';
  try {
    const res = await fetch('/api/agent/pending-input', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'continue', run_id: signInCurrentRunId ? String(signInCurrentRunId) : undefined, answers: answers }),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || ('HTTP ' + res.status));
    appendSystemMessage('Answers saved; continuing the application.');
    closeSignInModal();
  } catch (err) {
    if (button) { button.textContent = 'Fix: ' + err.message; button.disabled = false; }
    if (el.abort) el.abort.disabled = false;
  } finally {
    signInAnswering = false;
  }
}

// 11bu / 11bv: the owner-facing dialogs that share the sign-in pop-up.
// Hide only -- the job box keeps its render key, so a poll never wipes answers being typed.
function hideOwnerFields() {
  ['restartFields', 'jobFields', 'secretFields'].forEach((id) => { const box = document.getElementById(id); if (box) box.hidden = true; });
  ['signInChoice3', 'signInChoice4'].forEach((id) => { const b = document.getElementById(id); if (b) { b.hidden = true; b.onclick = null; } });   // 11fa
  setSignInTitle('🔔 Sign-in needed');
  [['signInContinue', 'btn-primary'], ['signInAbort', 'btn-ghost']].forEach(([id, cls]) => { const b = document.getElementById(id); if (b) { b.hidden = false; b.className = cls; } });
}

// 11fa: the owner's permissions -- Just once / Always / Deny / Never (three buttons when it is set to never:
// Allow just once / Always allow / Keep it never). Each button sends its own answer.
async function answerPermission(action, button) {
  const el = _signInEls();
  const all = [el.cont, el.abort, document.getElementById('signInChoice3'), document.getElementById('signInChoice4')];
  signInAnswering = true;
  all.forEach((b) => { if (b) b.disabled = true; });
  if (button) button.textContent = '…';
  try {
    const res = await fetch('/api/agent/pending-input', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: action, run_id: signInCurrentRunId ? String(signInCurrentRunId) : undefined }),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || ('HTTP ' + res.status));
    const said = { once: 'Allowed just this once.', always: 'Allowed from now on.', deny: 'Not this time.', never: 'Set to never. Say "always allow …" any time to change it.' };
    appendSystemMessage(said[action] || 'Answered.');
    closeSignInModal();
  } catch (err) {
    if (button) button.textContent = 'Failed: ' + err.message;
    all.forEach((b) => { if (b) b.disabled = false; });
  } finally {
    signInAnswering = false;
  }
}

// 11fa: the pop-up's title is its first text node (the minimise button sits inside the same heading).
function setSignInTitle(text) {
  const t = document.getElementById('signInTitle');
  if (t && t.firstChild && t.firstChild.nodeType === 3) t.firstChild.textContent = text;
}

function openPermissionDialog(el, payload, runId) {
  setSignInTitle('🔔 OpenFist is asking');
  const choices = (payload && Array.isArray(payload.choices) && payload.choices.length) ? payload.choices : ['once', 'always', 'deny', 'never'];
  const labels = (payload && payload.labels) || {};
  const label = String((payload && payload.category_label) || 'this');
  el.note.textContent = payload && payload.never
    ? 'You set "' + label + '" to never earlier. People change their minds; choose again here.'
    : (choices.indexOf('always') < 0 && choices.indexOf('never') < 0)   // 10bj GA1 (3): the read-content door answers for this request only
      ? 'Your answer is for this request only.'
      : 'Always and Never are remembered for "' + label + '". Change them any time: "what are my permissions".';
  el.wait.textContent = 'Nothing happens until you answer. This stays here even if you close the app and come back.';
  const buttons = [el.cont, el.abort, document.getElementById('signInChoice3'), document.getElementById('signInChoice4')];
  buttons.forEach((b, i) => {
    if (!b) return;
    const c = choices[i];
    b.hidden = !c;
    if (!c) return;
    b.disabled = false;
    b.textContent = String(labels[c] || c);
    b.className = (c === 'once' || c === 'always') ? 'btn-primary' : 'btn-ghost';
    b.onclick = () => answerPermission(c, b);
  });
  if (el.live) el.live.hidden = true;
  if (el.min) el.min.onclick = minimizeSignInModal;
  if (el.chip) el.chip.onclick = () => { el.chip.classList.remove('show'); el.modal.classList.add('open'); };
  signInCurrentRunId = runId || signInCurrentRunId;
  const wasChipP = el.chip && el.chip.classList.contains('show');
  if (!wasChipP) { el.modal.classList.add('open'); if (el.chip) el.chip.classList.remove('show'); }
}

function openConfirmDialog(el, payload, runId) {
  // §11ag: a skill that changes the machine asks first through this same pop-up. No sign-in
  // wording, no live browser view -- just the question and two buttons, reachable on the phone.
  const skillName = String((payload && (payload.skill || (payload.metadata && payload.metadata.skill))) || 'this action').replace(/_/g, ' ');
  el.note.textContent = 'OpenFist will not change anything until you answer. (' + skillName + ')';
  el.wait.textContent = 'This request stays here until you answer, even if you close the app and come back.';
  if (el.cont) { el.cont.disabled = false; el.cont.textContent = 'Yes — do it'; el.cont.onclick = () => answerSignIn('continue', el.cont); }
  if (el.abort) { el.abort.disabled = false; el.abort.textContent = 'No — skip it'; el.abort.onclick = () => answerSignIn('abort', el.abort); }
  if (el.live) el.live.hidden = true;
  if (el.min) el.min.onclick = minimizeSignInModal;
  if (el.chip) el.chip.onclick = () => { el.chip.classList.remove('show'); el.modal.classList.add('open'); };
  signInCurrentRunId = runId || signInCurrentRunId;
  const wasChipC = el.chip && el.chip.classList.contains('show');
  if (!wasChipC) { el.modal.classList.add('open'); if (el.chip) el.chip.classList.remove('show'); }
  return;
}

function openFleetJoinDialog(el, payload, runId) {
  // 11da: a machine wants to join the fleet. The code is typed on THAT machine; here the owner reads it or refuses.
  el.note.textContent = 'Nothing is paired until the code is typed on the joining machine. (fleet join)';
  el.wait.textContent = 'The code is good for five minutes; this stays here until the join completes or you refuse it.';
  if (el.cont) { el.cont.disabled = false; el.cont.textContent = 'OK — I will type it there'; el.cont.onclick = () => minimizeSignInModal(); }
  if (el.abort) { el.abort.disabled = false; el.abort.textContent = 'Refuse this machine'; el.abort.onclick = () => answerSignIn('abort', el.abort); }
  if (el.live) el.live.hidden = true;
  if (el.min) el.min.onclick = minimizeSignInModal;
  if (el.chip) el.chip.onclick = () => { el.chip.classList.remove('show'); el.modal.classList.add('open'); };
  signInCurrentRunId = runId || signInCurrentRunId;
  const wasChipF = el.chip && el.chip.classList.contains('show');
  if (!wasChipF) { el.modal.classList.add('open'); if (el.chip) el.chip.classList.remove('show'); }
  return;
}

function openRestartDialog(el, payload, runId) {
  // A LAN reboot: show the name-match + credential fields, wire the buttons to the restart sender.
  const rf = document.getElementById('restartFields');
  if (rf) rf.hidden = false;
  const server = String((payload && payload.server) || '');
  const sc = document.getElementById('restartServerConfirm'); if (sc) sc.placeholder = server || 'server name';
  el.note.textContent = 'Nothing restarts until you confirm. Type the exact name (' + (server || 'server') + '), then the admin login.';
  el.wait.textContent = 'The password is used once for this restart and is never stored, logged, or kept.';
  if (el.cont) { el.cont.disabled = false; el.cont.textContent = 'Yes — restart it'; el.cont.onclick = () => answerRemoteRestart('continue', el.cont); }
  if (el.abort) { el.abort.disabled = false; el.abort.textContent = 'No — cancel'; el.abort.onclick = () => answerRemoteRestart('abort', el.abort); }
  if (el.live) el.live.hidden = true;
  if (el.min) el.min.onclick = minimizeSignInModal;
  if (el.chip) el.chip.onclick = () => { el.chip.classList.remove('show'); el.modal.classList.add('open'); };
  signInCurrentRunId = runId || signInCurrentRunId;
  const wasChipR = el.chip && el.chip.classList.contains('show');
  if (!wasChipR) { el.modal.classList.add('open'); if (el.chip) el.chip.classList.remove('show'); }
  return;
}

// 11cr/11cw: a one-time secret dialog (kind `secret`): a key the owner types once. The value is posted once under
// `secret` (the field the service's scrub knows) and handed to the host's credential store; nothing keeps it after
// this request. The service names the field (payload.label), the note and the button.
function openSecretDialog(el, payload, runId) {
  const sf = document.getElementById('secretFields');
  if (sf) sf.hidden = false;
  const label = document.getElementById('secretLabel');
  if (label) label.textContent = String((payload && payload.label) || 'Secret');
  const hint = document.getElementById('secretHint');
  if (hint) hint.textContent = String((payload && payload.hint) || 'It goes into this PC\'s credential store, never a file, and is never shown again.');
  const input = document.getElementById('secretValue');
  // 11fm.2: this runs on every 2.5 s poll; clearing the field each time erased a pasted key before Save could be
  // pressed (2026-12-05, the Discord token). Clear it only when a NEW request opens the dialog.
  if (input) {
    if (input.dataset.runId !== String(runId || '')) { input.value = ''; input.dataset.runId = String(runId || ''); }
    input.placeholder = String((payload && payload.placeholder) || '');
  }
  el.note.textContent = String((payload && payload.note) || '');
  el.wait.textContent = 'Stored on this PC only, never in a file, never shown again.';
  if (el.cont) { el.cont.disabled = false; el.cont.textContent = String((payload && payload.button) || 'Save'); el.cont.onclick = () => answerSecret('continue', el.cont); }
  if (el.abort) { el.abort.disabled = false; el.abort.textContent = 'Cancel'; el.abort.onclick = () => answerSecret('abort', el.abort); }
  if (el.live) el.live.hidden = true;
  if (el.min) el.min.onclick = minimizeSignInModal;
  if (el.chip) el.chip.onclick = () => { el.chip.classList.remove('show'); el.modal.classList.add('open'); };
  signInCurrentRunId = runId || signInCurrentRunId;
  const wasChipC = el.chip && el.chip.classList.contains('show');
  if (!wasChipC) { el.modal.classList.add('open'); if (el.chip) el.chip.classList.remove('show'); }
  return;
}

async function answerSecret(action, button) {
  const el = _signInEls();
  if (action !== 'continue') { return answerSignIn('abort', button); }
  const valueEl = document.getElementById('secretValue');
  const value = (valueEl || {}).value || '';
  signInAnswering = true;
  [el.cont, el.abort].forEach((b) => { if (b) b.disabled = true; });
  if (button) button.textContent = 'Saving…';
  try {
    const res = await fetch('/api/agent/pending-input', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'continue', run_id: signInCurrentRunId ? String(signInCurrentRunId) : undefined, secret: value }),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || ('HTTP ' + res.status));
    if (valueEl) { valueEl.value = ''; valueEl.dataset.runId = ''; }
    appendSystemMessage('Handed to this PC\'s credential store.');
    closeSignInModal();
  } catch (err) {
    if (button) { button.textContent = 'Failed: ' + err.message; button.disabled = false; }
    if (el.abort) el.abort.disabled = false;
  } finally {
    signInAnswering = false;
  }
}

function openJobQuestionsDialog(el, payload, runId) {
  const jf = document.getElementById('jobFields');
  if (jf) {
    jf.hidden = false;
    if (jf.dataset.runId !== runId) { renderJobQuestions(jf, payload && payload.questions); jf.dataset.runId = runId; }
  }
  el.note.textContent = String((payload && payload.company) || '') + (payload && payload.title ? ' — ' + payload.title : '');
  el.wait.textContent = 'This stays here until you answer, even if you close the app and come back.';
  if (el.cont) { el.cont.disabled = false; el.cont.textContent = 'Save answers'; el.cont.onclick = () => answerJobQuestions('continue', el.cont); }
  if (el.abort) { el.abort.disabled = false; el.abort.textContent = 'Stop this application'; el.abort.onclick = () => answerJobQuestions('abort', el.abort); }
  if (el.min) el.min.onclick = minimizeSignInModal;
  if (el.chip) el.chip.onclick = () => { el.chip.classList.remove('show'); el.modal.classList.add('open'); };
  signInCurrentRunId = runId || signInCurrentRunId;
  const wasChipJ = el.chip && el.chip.classList.contains('show');
  if (!wasChipJ) { el.modal.classList.add('open'); if (el.chip) el.chip.classList.remove('show'); }
  return;
}

function openSignInModal(payload) {
  const el = _signInEls();
  if (!el.modal || !el.body) return;
  if (signInAnswering) return;
  const runId = payload && payload.run_id != null ? String(payload.run_id) : '';
  const kind = String((payload && (payload.kind || (payload.metadata && payload.metadata.kind))) || 'sign_in');
  el.body.textContent = String((payload && (payload.prompt || payload.text)) || 'A site is asking you to sign in.');
  hideOwnerFields();
  if (kind === 'remote_restart') return openRestartDialog(el, payload, runId);
  if (kind === 'job_questions') return openJobQuestionsDialog(el, payload, runId);
  if (kind === 'secret') return openSecretDialog(el, payload, runId);
  if (kind === 'confirm') return openConfirmDialog(el, payload, runId);
  if (kind === 'permission') return openPermissionDialog(el, payload, runId);
  if (kind === 'fleet_join') return openFleetJoinDialog(el, payload, runId);
  const browser = (payload && payload.browser_label) ? String(payload.browser_label) : 'the browser';
  const site = (payload && payload.site) ? String(payload.site) : 'the site';
  el.note.textContent = 'You only sign in once per site — it stays signed in, so this task and future ones then run without asking. (' + browser + ' on the PC.)';
  el.wait.textContent = 'This request stays here until you answer, even if you close the app and come back.';
  if (el.cont) { el.cont.disabled = false; el.cont.textContent = "I've signed in — continue"; el.cont.onclick = () => answerSignIn('continue', el.cont); }
  if (el.abort) { el.abort.disabled = false; el.abort.textContent = 'Abort this task'; el.abort.onclick = () => answerSignIn('abort', el.abort); }
  if (el.min) el.min.onclick = minimizeSignInModal;
  if (el.chip) el.chip.onclick = () => { el.chip.classList.remove('show'); el.modal.classList.add('open'); };
  signInCurrentRunId = runId || signInCurrentRunId;
  signInViewMeta.run_id = runId || signInViewMeta.run_id || '';
  if (payload && payload.session_id) signInViewMeta.session_id = String(payload.session_id);
  wireSignInLiveOnce();
  // If it was minimised to the chip for this same run, leave it minimised (don't yank it back
  // open on every 2.5s poll); otherwise show it.
  const wasChip = el.chip && el.chip.classList.contains('show');
  if (!wasChip) { el.modal.classList.add('open'); if (el.chip) el.chip.classList.remove('show'); }
}

// The server is the source of truth: open the pop-up when a run is waiting, close it when none
// is. Runs on the same 2.5s cadence as the agent-status poll, so a phone whose live stream has
// dropped (iOS "Load failed") still gets the request, and the pop-up clears itself once the run
// moves on. Called on load too, so a cold open or a woken phone sees a waiting run.
async function pollPendingInput() {
  if (signInAnswering) return;
  try {
    const res = await fetch('/api/agent/pending-input');
    if (!res.ok) return;
    const data = await res.json();
    const first = (data.pending || [])[0];
    if (first) {
      openSignInModal(first);
    } else if (signInCurrentRunId) {
      closeSignInModal();   // the run answered, finished or moved on
    }
  } catch (_) { /* nothing pending, or the service is not up yet */ }
}

// Kept for older call sites (init, reattach): now just polls the server truth once.
async function restorePendingInputChoices() { await pollPendingInput(); }

// 11cc: the needs-you tray. Durable items (sign-ins, confirms, job questions, mails that named two
// companies, schedules that failed) from /api/tray; the button carries the count. Text goes in with
// textContent only -- an item's title came from a page or a mail and is never HTML here.
let trayCount = -1;
function trayItemNode(it) {
  const row = document.createElement('div');
  row.style.cssText = 'border:1px solid var(--panel-border); border-radius:var(--radius); padding:0.6rem; margin-bottom:0.5rem;';
  const head = document.createElement('div');
  head.style.cssText = 'display:flex; justify-content:space-between; gap:0.5rem; align-items:baseline;';
  const kind = document.createElement('strong');
  kind.textContent = String(it.kind || 'note').replace(/_/g, ' ');
  const when = document.createElement('span');
  when.className = 'muted';
  when.textContent = String(it.at || '').replace('T', ' ').replace('Z', ' UTC');
  head.appendChild(kind); head.appendChild(when);
  const title = document.createElement('div');
  title.textContent = String(it.title || '');
  row.appendChild(head); row.appendChild(title);
  if (it.detail) { const d = document.createElement('div'); d.className = 'muted'; d.textContent = String(it.detail); row.appendChild(d); }
  const actions = document.createElement('div');
  actions.style.cssText = 'display:flex; gap:0.5rem; margin-top:0.4rem; flex-wrap:wrap;';
  if (it.live) {
    const open = document.createElement('button'); open.type = 'button'; open.textContent = 'Answer now';
    open.addEventListener('click', async function () { closeTray(); await pollPendingInput(); });
    actions.appendChild(open);
  } else if (it.say) {
    const say = document.createElement('button'); say.type = 'button'; say.className = 'btn-ghost'; say.textContent = 'Say: ' + it.say;
    say.addEventListener('click', function () {
      const box = document.getElementById('goal');
      if (box) { box.value = String(it.say); box.focus(); }
      closeTray();
    });
    actions.appendChild(say);
  }
  const dismiss = document.createElement('button'); dismiss.type = 'button'; dismiss.className = 'btn-ghost'; dismiss.textContent = 'Set aside';
  dismiss.addEventListener('click', async function () {
    try { await fetch('/api/tray/' + encodeURIComponent(it.id) + '/dismiss', { method: 'POST' }); } catch (_) { /* offline */ }
    await refreshTray(true);
  });
  actions.appendChild(dismiss);
  row.appendChild(actions);
  return row;
}
async function refreshTray(render) {
  try {
    const res = await fetch('/api/tray');
    if (!res.ok) return;
    const data = await res.json();
    // 11gg (10bi UI1): the badge counts only what needs him (the service's tray_group decides); reports and
    // notes come as `updates`, listed below it and never counted.
    const items = data.open || [];
    const updates = data.updates || [];
    const btn = document.getElementById('openTrayBtn');
    if (btn && items.length !== trayCount) {
      trayCount = items.length;
      btn.textContent = items.length ? ('☑ Needs you (' + items.length + ')') : '☐ Needs you';
    }
    if (render) {
      const list = document.getElementById('trayList');
      if (list) {
        list.textContent = '';
        if (!items.length) { const p = document.createElement('p'); p.className = 'muted'; p.textContent = 'Nothing needs you right now.'; list.appendChild(p); }
        items.forEach(function (it) { list.appendChild(trayItemNode(it)); });
      }
      const ulist = document.getElementById('trayUpdatesList');
      const uhead = document.getElementById('trayUpdatesHead');
      if (uhead) uhead.textContent = updates.length ? ('Updates (' + updates.length + ')') : 'Updates';
      if (ulist) {
        ulist.textContent = '';
        if (!updates.length) { const p = document.createElement('p'); p.className = 'muted'; p.textContent = 'No updates.'; ulist.appendChild(p); }
        updates.forEach(function (it) { ulist.appendChild(trayItemNode(it)); });
      }
    }
  } catch (_) { /* service not up */ }
}
function openTray() {
  const o = document.getElementById('trayOverlay'); const m = document.getElementById('trayModal');
  if (o) o.style.display = 'block';
  if (m) m.style.display = 'block';
  refreshTray(true);
}
function closeTray() {
  const o = document.getElementById('trayOverlay'); const m = document.getElementById('trayModal');
  if (o) o.style.display = 'none';
  if (m) m.style.display = 'none';
}
function renderPendingInputChoices(payload) { openSignInModal(payload); }

// A network-level failure of the stream, as opposed to an error the server sent. During a live
// stream ANY thrown error is a transport failure (a real agent failure arrives as an SSE `error`
// event, which streamAgentRun re-throws with `_openfistServerError` set so we can tell them apart);
// an AbortError from our own foreground-abort is a drop too.
function isStreamDropError(err) {
  if (err && err._openfistServerError) return false;
  const text = String(err && err.message ? err.message : err).toLowerCase();
  return err instanceof TypeError
    || (err && (err.name === 'AbortError' || err.name === 'TypeError'))
    || /load failed|network ?error|failed to fetch|connection (?:reset|closed|dropped)|abort|the network connection was lost|cancel/.test(text);
}

// Poll the server for the run this page started — whether it is still RUNNING (wait it out) or has
// already FINISHED (return it). 2026-09-09 (§11ac): the old version only looked at finished runs,
// so a run still in progress when the phone came back was never reattached — it just "failed".
async function reattachToRun(goal, startedAt, timeoutMs) {
  const deadline = Date.now() + (timeoutMs || 15 * 60 * 1000);
  const wanted = String(goal || '').trim();
  let idleSince = 0;
  let sawActive = false;
  while (Date.now() < deadline) {
    try {
      const resp = await fetch('/api/agents?limit=8');
      if (resp.ok) {
        const data = await resp.json();
        const agent = (data.agents || [])[0] || {};
        const runs = agent.recent_runs || [];
        const match = runs.find(function(r) {
          const finished = r.finished_at ? Date.parse(r.finished_at) : 0;
          return String(r.goal || '').trim() === wanted && finished >= startedAt - 5000;
        });
        if (match) { noteRunShown(match.run_id); return match; }
        // A run is still executing on the server. If it is ours (single agent; match the goal, or
        // just trust that the one active run is the one we started), keep waiting through it rather
        // than giving up — this is the minimize-mid-run case.
        var st = String(agent.status || '');
        if (st === 'running' || st === 'stopping') {
          var activeGoal = String(agent.current_goal || '').trim();
          if (!activeGoal || activeGoal === wanted || !sawActive) {
            sawActive = true;
            idleSince = 0;
            if (result) result.textContent = 'Reattached — the run is still working on the server…';
            await new Promise(function(resolve) { setTimeout(resolve, 2000); });
            continue;
          }
        }
        // 2026-09-09: the server is idle and has no such run — it restarted, or the run was
        // stopped before it left a record. Fifteen minutes of "waiting for the run to finish"
        // for a run that is not there is the "app is not updating" he saw. Give it 20 s of idle
        // (a finishing run's record lands within one poll) and then say so.
        if (String(agent.status || '') === 'idle') {
          if (!idleSince) idleSince = Date.now();
          if (Date.now() - idleSince > 20000) return null;
        } else {
          idleSince = 0;
        }
      }
    } catch (_) { /* server unreachable for a moment: keep waiting */ }
    await new Promise(function(resolve) { setTimeout(resolve, 3000); });
  }
  return null;
}

// 2026-09-09: the transcript was fed ONLY by the page's own stream. A run that finished while
// this page was closed, backgrounded on a phone, or started from another device never reached
// the chat; the status poll saw it and rendered a rail nobody reads. Now the poll surfaces any
// finished run the transcript has not shown, once.
var _shownRunIds = {};
function noteRunShown(runId) { if (runId != null) _shownRunIds[String(runId)] = true; }
function surfaceUnshownRun(agent) {
  try {
    if (agentRunning) return;                       // the stream owns the transcript while it lives
    const runs = Array.isArray(agent.recent_runs) ? agent.recent_runs : [];
    if (!runs.length) return;
    const newest = runs[0];
    if (newest.run_id == null || _shownRunIds[String(newest.run_id)]) return;
    const finished = newest.finished_at ? Date.parse(newest.finished_at) : 0;
    const lastMsg = chatMessages.length ? chatMessages[chatMessages.length - 1] : null;
    const lastTs = lastMsg && lastMsg.ts ? Date.parse(lastMsg.ts) : 0;
    noteRunShown(newest.run_id);                    // decide once per run, whatever the answer
    // Only a run newer than the last thing in this transcript is "missing" from it; an old run
    // on a fresh page is history, not news.
    if (!finished || !lastTs || finished <= lastTs) return;
    const text = String(newest.final_response || newest.final_response_preview || '').trim();
    addChatMessage('ai_result', text || ('Run #' + newest.run_id + ' finished (' + (newest.status || 'unknown') + ') without a final response.'));
    if (text) { try { VoiceSystem.onAgentFinalResponse(text); } catch (_) {} }
  } catch (_) { /* best effort */ }
}

async function runAgent() {
  if (agentRunning) {
    if (result) result.textContent = 'Agent is already running. Use Stop Agent to cancel current run.';
    return;
  }

  var goal = takeGoalFromComposer();
  if (!goal) {
    if (result) result.textContent = 'Goal is required.';
    return;
  }

  // Handle file uploads
  var uploadedFiles;
  try {
    uploadedFiles = await uploadPendingFiles();
  } catch (err) {
    restoreComposerText(goal);                  // nothing reached the transcript; keep his words
    if (result) result.textContent = 'Attachment upload failed: ' + err;
    return;
  }
  if (uploadedFiles.length) {
    var fileContext = uploadedFiles.map(function(f) {
      var info = '[Attached: ' + f.name + ' (' + formatSize(f.size) + ')]';
      if (f.is_text && f.preview) info += '\\n```\\n' + f.preview + '\\n```';
      return info;
    }).join('\\n');
    goal = goal.trim() + '\\n\\n' + fileContext;
  }

  addChatMessage('user', goal.trim());
  appendSystemMessage('Agent stream started...');

  setAgentRunning(true);
  if (result) result.textContent = 'Running agent...';
  renderAgentScreenshots([]);
  if (trace) trace.textContent = 'Working...';
  const startedAt = Date.now();
  try {
    const data = await streamAgentRun(goal.trim());
    noteRunShown(data.run_id);

    const runSuffix = data.run_id ? ('\n(run_id: ' + data.run_id + ')') : '';
    const artifactCount = Number((data.artifacts && data.artifacts.count) || 0);
    const filesSuffix = artifactCount > 0
      ? ('\n\nSaved ' + artifactCount + ' file(s). See "Your Files" below.')
      : '';
    const shotCount = renderAgentScreenshots(data.screenshots);
    const shotSuffix = shotCount > 0
      ? ('\n\n' + shotCount + ' screenshot(s) shown below.')
      : '';
    if (data.cancelled) {
      if (result) result.textContent = (data.final_response || 'Agent run cancelled.') + runSuffix + filesSuffix + shotSuffix;
    } else {
      if (result) result.textContent = (data.final_response || JSON.stringify(data, null, 2)) + runSuffix + filesSuffix + shotSuffix;
    }
    if (trace && data.trace) trace.textContent = JSON.stringify(data.trace, null, 2);
    if (memoryDetails && memoryDetails.open) {
      await loadMemory();
    } else {
      memoryNeedsRefresh = true;
    }
    await loadFiles();
    await loadAgents();
  } catch (err) {
    const errorText = formatClientError(err);
    // 2026-09-07: from a phone the stream dropped ("TypeError: Load failed" — the browser cut the
    // connection when the screen locked) while the run carried on and finished on the server.
    // A lost connection is not a failed run: re-attach and show what the server produced.
    if (isStreamDropError(err)) {
      appendSystemMessage('Connection to the server dropped; the run continues there. Re-attaching…');
      if (result) result.textContent = 'Connection dropped; waiting for the run to finish on the server…';
      const reattached = await reattachToRun(goal.trim(), startedAt);
      if (reattached) {
        const text = String(reattached.final_response || reattached.final_response_preview || '').trim();
        addChatMessage('ai_result', text || ('Run #' + reattached.run_id + ' finished (' + reattached.status + ') without a final response.'));
        if (result) result.textContent = text + (reattached.run_id ? ('\n(run_id: ' + reattached.run_id + ', re-attached after the connection dropped)') : '');
        if (text) VoiceSystem.onAgentFinalResponse(text);
      } else {
        addChatMessage('ai_result', 'The connection to the server dropped and the run could not be found afterwards: ' + errorText);
        if (result) result.textContent = errorText;
      }
    } else {
      if (result) result.textContent = errorText;
      addChatMessage('ai_result', 'Agent failed: ' + errorText);
    }
  } finally {
    setAgentRunning(false);
    _activeStreamAbort = null;
    _activeStreamReader = null;
    clearPendingInputChoices();
    await loadFiles();
    await loadAgents();
  }
}

// 2026-09-09 (§11ac): when the page returns to the foreground while a run is in flight, a phone's
// suspended stream reader may never resolve on its own — the run looked stuck or "failed". Abort it
// so runAgent's catch routes into reattachToRun, which finds the run (still running or finished) on
// the server and shows it. Runs are pinned server-side, so nothing is lost by aborting the reader.
(function wireForegroundReattach() {
  var wasHidden = false;
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) { wasHidden = true; return; }
    if (wasHidden && agentRunning) {
      wasHidden = false;
      appendSystemMessage('Back in the foreground — reattaching to the running task…', { once: true });
      abortActiveStream('foreground-reattach');
    } else {
      wasHidden = false;
    }
    // Whether or not a run of ours is live, refresh the server truth on return.
    try { loadAgents(); pollPendingInput(); } catch (_) {}
  });
  // Safari/iOS fire pageshow on bfcache restore without a visibilitychange.
  window.addEventListener('pageshow', function () {
    if (agentRunning) abortActiveStream('pageshow-reattach');
  });
})();

async function stopAgentRun() {
  if (result) result.textContent = 'Requesting agent stop...';
  appendSystemMessage('Stop requested...');
  try {
    const res = await fetch('/api/agent/stop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' }
    });
    const data = await res.json();
    if (!res.ok) {
      if (result) result.textContent = data.detail || JSON.stringify(data, null, 2);
      return;
    }

    if (data.status === 'idle') {
      if (result) result.textContent = data.message || 'No active agent run to stop.';
      setAgentRunning(false);
      await loadAgents();
      return;
    }

    if (result) result.textContent = 'Stop requested for run ' + data.run_id + '. Waiting for current step to finish...';
    await loadAgents();
  } catch (err) {
    if (result) result.textContent = formatClientError(err);
  }
}

async function loadMemory() {
  try {
    const res = await fetch('/api/memory?limit=30');
    const data = await res.json();
    if (memory) memory.textContent = JSON.stringify(data, null, 2);
    memoryNeedsRefresh = false;
  } catch (err) {
    if (memory) memory.textContent = String(err);
  }
}

async function clearMemory() {
  try {
    const res = await fetch('/api/memory', { method: 'DELETE' });
    const data = await res.json();
    if (memory) memory.textContent = JSON.stringify(data, null, 2);
    memoryNeedsRefresh = false;
  } catch (err) {
    if (memory) memory.textContent = String(err);
  }
}

function formatAgentLine(key, value) {
  return '  ' + key + ': ' + (value === null || value === undefined || value === '' ? '-' : String(value));
}

async function loadAgents() {
  if (agentsStatus) agentsStatus.textContent = 'Agents status: loading...';
  try {
    const res = await fetch('/api/agents?limit=8');
    const data = await res.json();
    if (!res.ok) {
      if (agentsStatus) agentsStatus.textContent = 'Agents status: unavailable';
      if (agents) agents.textContent = JSON.stringify(data, null, 2);
      return;
    }

    const list = Array.isArray(data.agents) ? data.agents : [];
    if (list.length) surfaceUnshownRun(list[0]);
    const lines = [];
    list.forEach((agent, index) => {
      lines.push('[' + (index + 1) + '] ' + (agent.name || agent.agent_id || 'agent') + ' [' + (agent.status || 'unknown') + ']');
      lines.push(formatAgentLine('run_id', agent.run_id));
      lines.push(formatAgentLine('current_goal', agent.current_goal));
      lines.push(formatAgentLine('current_action', agent.current_action));
      lines.push(formatAgentLine('current_detail', agent.current_detail));
      lines.push(formatAgentLine('step', ((agent.current_step ?? '-') + '/' + (agent.max_steps ?? '-'))));
      lines.push(formatAgentLine('last_status', agent.last_status));
      lines.push(formatAgentLine('last_goal', agent.last_goal));
      lines.push(formatAgentLine('last_response', agent.last_response_preview));

      const recentRuns = Array.isArray(agent.recent_runs) ? agent.recent_runs.slice(0, 5) : [];
      if (recentRuns.length) {
        lines.push('  recent_runs:');
        recentRuns.forEach((run) => {
          lines.push(
            '    - #' + (run.run_id ?? '-') +
            ' [' + (run.status || 'unknown') + '] ' +
            (run.goal || '(no goal)')
          );
        });
      } else {
        lines.push('  recent_runs: (none)');
      }
      lines.push('');
    });

    if (agents) {
      agents.textContent = lines.length ? lines.join('\n') : 'No agent activity yet.';
    }

    if (agentsStatus) {
      agentsStatus.textContent = 'Agents status: ' + list.length + ' agent(s), updated at ' + new Date().toLocaleTimeString();
    }
  } catch (err) {
    if (agentsStatus) agentsStatus.textContent = 'Agents status: error';
    if (agents) agents.textContent = 'Failed to load agents: ' + formatClientError(err);
  }
}

function startAgentStatusPolling() {
  if (agentStatusTimer) return;
  loadAgents();
  pollPendingInput();   // a run may already be waiting on the owner
  agentStatusTimer = setInterval(function () { loadAgents(); pollPendingInput(); }, 2500);
}

async function openUrlNow() {
  const openUrlInput = document.getElementById('openUrl');
  const goalInput = document.getElementById('goal');
  const raw = ((openUrlInput && openUrlInput.value) || '').trim() || ((goalInput && goalInput.value) || '').trim();
  if (!raw) {
    if (result) result.textContent = 'Provide a URL in the Open URL input or goal box.';
    return;
  }

  const url = normalizePossibleUrl(raw);
  if (!url) {
    if (result) result.textContent = 'Could not detect a valid URL. Example: https://www.amazon.com or amazon.com';
    return;
  }

  if (result) result.textContent = 'Opening URL via host tool...';
  try {
    const res = await fetch('/api/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tool: 'browser_open', args: { url } })
    });
    const data = await res.json();
    if (result) result.textContent = JSON.stringify(data, null, 2);
    await refreshDesktopFrameOnce();
  } catch (err) {
    if (result) result.textContent = formatClientError(err);
  }
}

async function takeScreenshot() {
  if (result) result.textContent = 'Taking screenshot via host tool...';
  try {
    const res = await fetch('/api/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tool: 'screenshot', args: { return_base64: false, save_to_disk: true } })
    });
    const data = await res.json();
    if (result) result.textContent = JSON.stringify(data, null, 2);
    await refreshDesktopFrameOnce();
  } catch (err) {
    if (result) result.textContent = formatClientError(err);
  }
}

async function refreshDesktopFrameOnce() {
  if (desktopStatus) desktopStatus.textContent = 'Desktop: fetching frame...';
  try {
    const res = await fetch('/api/frame?image_format=jpeg&timeout_seconds=8');
    const data = await res.json();
    if (!res.ok || !data.ok || !data.frame || !data.frame.ok) {
      if (isExpectedHostControlFrameIssue(data)) {
        if (desktopStatus) {
          desktopStatus.textContent = 'Desktop: ' + getOptionalFrameUnavailableMessage() + '.';
        }
        return;
      }
      if (desktopStatus) desktopStatus.textContent = 'Desktop: frame unavailable\n' + JSON.stringify(data, null, 2);
      return;
    }

    const payload = data.frame.frame || data.frame;
    const mime = payload.mime_type || 'image/jpeg';
    const b64 = payload.image_base64;
    if (!b64) {
      if (desktopStatus) desktopStatus.textContent = 'Desktop: frame response missing image_base64';
      return;
    }
    if (desktopFrame) {
      desktopFrame.src = 'data:' + mime + ';base64,' + b64;
      showDesktopFrame(true);
    }
    if (desktopStatus) desktopStatus.textContent = 'Desktop: frame updated at ' + new Date().toLocaleTimeString();
  } catch (err) {
    if (desktopStatus) desktopStatus.textContent = 'Desktop: error\n' + formatClientError(err);
  }
}

function startLiveView() {
  if (liveTimer) {
    return;
  }
  if (desktopStatus) desktopStatus.textContent = 'Desktop: live view started';
  refreshDesktopFrameOnce();
  liveTimer = setInterval(refreshDesktopFrameOnce, 1400);
}

function stopLiveView() {
  if (liveTimer) {
    clearInterval(liveTimer);
    liveTimer = null;
  }
  if (desktopStatus) desktopStatus.textContent = 'Desktop: live view stopped';
}

function wireUiEvents() {
  const bind = (id, fn) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('click', fn);
  };

  bind('quickAskBtn', runQuick);
  bind('runAgentBtn', runAgent);
  bind('stopAgentBtn', stopAgentRun);

  // 11fv (2026-12-08): Enter makes a new line; only the Send button sends. "The user should be able to
  // press enter without sending a message and when they are ready to send it, they will press the
  // send button." Ctrl/Cmd+Enter stays a keyboard way to send (Enter alone never does).
  const goalBox = document.getElementById('goal');
  if (goalBox) {
    goalBox.addEventListener('keydown', function(event) {
      if (event.key !== 'Enter' || !(event.ctrlKey || event.metaKey)) return;   // plain Enter: the textarea's own new line
      // IME composition uses Enter to accept a candidate; sending there would eat the word.
      if (event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      if (agentRunning) return;                 // the Run button is disabled mid-run; match it
      if (!goalBox.value.trim()) return;
      runAgent();
    });
    // Clearing the box is only safe if the last message is one keystroke away. Up-arrow in an
    // EMPTY composer recalls it, the way a shell recalls the last command.
    goalBox.addEventListener('keydown', function(event) {
      if (event.key !== 'ArrowUp' || event.shiftKey || event.ctrlKey || event.metaKey) return;
      if (goalBox.value.length || !lastSentGoal) return;
      event.preventDefault();
      restoreComposerText(lastSentGoal);
      goalBox.setSelectionRange(goalBox.value.length, goalBox.value.length);
    });
  }
  bind('webSearchBtn', function() {
    var q = takeGoalFromComposer();
    if (q) webSearchFromChat(q);
  });
  bind('imageGenBtn', function() {
    var q = takeGoalFromComposer();
    if (q) generateImageFromChat(q);
  });
  bind('openDebugUiBtn', () => window.open('/debug-ui?v=' + encodeURIComponent(uiVersion), '_blank'));
  bind('openCapabilitiesBtn', openCapabilities);
  bind('refreshCapabilitiesBtn', loadCapabilities);
  bind('openFilesBtn', showYourFiles);
  bind('openOutputPanelBtn', openOutputPanel);
  bind('envSaveBtn', saveEnvSettings);
  bind('envRevertBtn', revertEnvSettings);
  bind('envReloadBtn', loadEnvSettings);
  bind('envRestartBtn', restartForEnvSettings);
  const envFilterEl = document.getElementById('envFilter');
  if (envFilterEl) envFilterEl.addEventListener('input', envRenderList);
  const envChangedEl = document.getElementById('envChangedOnly');
  if (envChangedEl) envChangedEl.addEventListener('change', envRenderList);
  bind('closeOutputPanelBtn', closeOutputPanel);
  bind('imageViewerClose', closeImageViewer);
  const viewerOverlay = document.getElementById('imageViewerOverlay');
  if (viewerOverlay) {
    // Click the backdrop (not the image or the toolbar) to dismiss.
    viewerOverlay.addEventListener('click', (e) => {
      if (e.target === viewerOverlay || e.target.classList.contains('image-viewer-stage')) closeImageViewer();
    });
  }
  const frameImg = document.getElementById('desktopFrame');
  if (frameImg) {
    frameImg.addEventListener('click', () => {
      if (frameImg.src) openImageViewer(frameImg.src, 'Live desktop frame', '');
    });
  }
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const overlay = document.getElementById('imageViewerOverlay');
    if (overlay && overlay.classList.contains('open')) { closeImageViewer(); return; }
    const capModalEl = document.getElementById('capabilitiesModal');
    if (capModalEl && capModalEl.style.display === 'block') { closeCapabilities(); return; }
    const rp = document.getElementById('rightPanel');
    if (rp && rp.classList.contains('drawer-open')) closeOutputPanel();
  });
  showDesktopFrame(false);
  bind('loadMemoryBtn', loadMemory);
  bind('refreshFilesBtn', loadFiles);
  bind('deleteAllFilesBtn', deleteAllFiles);
  bind('clearMemoryBtn', clearMemory);
  bind('openUrlBtn', openUrlNow);
  bind('takeScreenshotBtn', takeScreenshot);
  bind('applyAccelerationBtn', applyAccelerationSettings);
  bind('refreshAccelerationBtn', loadAccelerationSettings);
  bind('refreshFrameBtn', refreshDesktopFrameOnce);
  bind('startLiveViewBtn', startLiveView);
  bind('stopLiveViewBtn', stopLiveView);
  bind('openDesktopAppBtn', launchDesktopShell);
  bind('nativeStartStackBtn', startStackNative);
  bind('nativeStopStackBtn', stopStackNative);
  bind('nativeNotifyBtn', testDesktopNotification);

  if (openSettingsBtn) openSettingsBtn.addEventListener('click', openSettings);
  if (closeSettingsBtn) closeSettingsBtn.addEventListener('click', closeSettings);
  if (settingsOverlay) settingsOverlay.addEventListener('click', closeSettings);
  if (settingsModal) {
    settingsModal.addEventListener('click', (event) => {
      event.stopPropagation();
    });
  }

  // 11cc: the needs-you tray
  const openTrayBtn = document.getElementById('openTrayBtn');
  if (openTrayBtn) openTrayBtn.addEventListener('click', openTray);
  // 11fd (S13): one kill switch -- the same words the phone takes, sent at once (it cancels a run in flight too)
  const stopEverythingBtn = document.getElementById('stopEverythingBtn');
  if (stopEverythingBtn) stopEverythingBtn.addEventListener('click', () => {
    const goalInput = document.getElementById('goal');
    const runBtn = document.getElementById('runAgentBtn');
    if (!goalInput || !runBtn) return;
    goalInput.value = 'stop everything';
    runBtn.disabled = false;
    runBtn.click();
  });
  const closeTrayBtn = document.getElementById('closeTrayBtn');
  if (closeTrayBtn) closeTrayBtn.addEventListener('click', closeTray);
  const trayOverlay = document.getElementById('trayOverlay');
  if (trayOverlay) trayOverlay.addEventListener('click', closeTray);
  const trayRefreshBtn = document.getElementById('trayRefreshBtn');
  if (trayRefreshBtn) trayRefreshBtn.addEventListener('click', function () { refreshTray(true); });
  const trayDismissAllBtn = document.getElementById('trayDismissAllBtn');
  if (trayDismissAllBtn) trayDismissAllBtn.addEventListener('click', async function () {
    try { await fetch('/api/tray/0/dismiss?group=needs_you', { method: 'POST' }); } catch (_) { /* offline */ }
    refreshTray(true);
  });
  const trayClearUpdatesBtn = document.getElementById('trayClearUpdatesBtn');
  if (trayClearUpdatesBtn) trayClearUpdatesBtn.addEventListener('click', async function () {
    try { await fetch('/api/tray/0/dismiss?group=updates', { method: 'POST' }); } catch (_) { /* offline */ }
    refreshTray(true);
  });
  refreshTray(false);
  setInterval(function () { refreshTray(false); }, 30000);

  // Status menu
  const openStatusBtn = document.getElementById('openStatusBtn');
  const closeStatusBtn = document.getElementById('closeStatusBtn');
  const statusOverlay = document.getElementById('statusOverlay');
  const statusModal = document.getElementById('statusModal');
  if (openStatusBtn) openStatusBtn.addEventListener('click', () => {
    if (statusOverlay) statusOverlay.style.display = 'block';
    if (statusModal) statusModal.style.display = 'block';
    runConnectivityCheck();
    loadDiagnostics();
  });
  const closeCapBtn = document.getElementById('closeCapabilitiesBtn');
  const capOverlay = document.getElementById('capabilitiesOverlay');
  const capModal = document.getElementById('capabilitiesModal');
  if (closeCapBtn) closeCapBtn.addEventListener('click', closeCapabilities);
  if (capOverlay) capOverlay.addEventListener('click', closeCapabilities);
  if (capModal) capModal.addEventListener('click', (e) => e.stopPropagation());
  if (closeStatusBtn) closeStatusBtn.addEventListener('click', () => {
    if (statusOverlay) statusOverlay.style.display = 'none';
    if (statusModal) statusModal.style.display = 'none';
  });
  if (statusOverlay) statusOverlay.addEventListener('click', () => {
    if (statusOverlay) statusOverlay.style.display = 'none';
    if (statusModal) statusModal.style.display = 'none';
  });
  if (statusModal) statusModal.addEventListener('click', (e) => e.stopPropagation());

  // Chat history resize handle (drag to change height)
  (function initChatResize() {
    const handle = document.getElementById('chatResizeHandle');
    const chatHistory = document.getElementById('chatHistory');
    if (!handle || !chatHistory) return;
    // §11at: in the app shell the chat fills whatever is between the app bar and the composer,
    // so there is no height to drag. The handle is hidden; this stops it fighting the layout.
    if (getComputedStyle(handle).display === 'none') return;
    let startY = 0, startH = 0, dragging = false;
    handle.addEventListener('mousedown', (e) => {
      e.preventDefault();
      dragging = true;
      startY = e.clientY;
      startH = chatHistory.offsetHeight;
      handle.classList.add('dragging');
      document.body.style.cursor = 'ns-resize';
      document.body.style.userSelect = 'none';
    });
    handle.addEventListener('touchstart', (e) => {
      if (!e.touches || !e.touches[0]) return;
      e.preventDefault();
      dragging = true;
      startY = e.touches[0].clientY;
      startH = chatHistory.offsetHeight;
      handle.classList.add('dragging');
    }, { passive: false });
    const onMove = (clientY) => {
      if (!dragging) return;
      const delta = clientY - startY;
      const newH = Math.max(120, startH + delta);
      chatHistory.style.height = newH + 'px';
    };
    document.addEventListener('mousemove', (e) => onMove(e.clientY));
    document.addEventListener('touchmove', (e) => {
      if (dragging && e.touches && e.touches[0]) onMove(e.touches[0].clientY);
    }, { passive: true });
    const onEnd = () => {
      if (!dragging) return;
      dragging = false;
      handle.classList.remove('dragging');
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
      try { localStorage.setItem('openfist_chat_height', chatHistory.style.height); } catch(_) {}
    };
    document.addEventListener('mouseup', onEnd);
    document.addEventListener('touchend', onEnd);
    // Restore saved height
    try {
      const saved = localStorage.getItem('openfist_chat_height');
      if (saved) chatHistory.style.height = saved;
    } catch(_) {}
  })();

  // Side panel toggle
  const sidePanelHandle = document.getElementById('sidePanelHandle');
  const rightPanel = document.getElementById('rightPanel');
  const closeSidePanelBtn = document.getElementById('closeSidePanelBtn');
  if (sidePanelHandle) {
    sidePanelHandle.addEventListener('click', () => {
      if (rightPanel) rightPanel.style.display = 'block';
      sidePanelHandle.style.display = 'none';
    });
    sidePanelHandle.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); sidePanelHandle.click(); }
    });
  }
  if (closeSidePanelBtn) {
    closeSidePanelBtn.addEventListener('click', () => {
      closeOutputPanel();
    });
  }

  if (themeSelect) {
    themeSelect.addEventListener('change', (event) => {
      applyThemeSetting((event && event.target && event.target.value) || 'dark');
    });
  }

  const bindColorInput = (el, key) => {
    if (!el) return;
    el.addEventListener('input', (event) => {
      applyChatStyleSetting(key, (event && event.target && event.target.value) || '');
    });
  };

  bindColorInput(userGoalBgInput, 'userGoalBg');
  bindColorInput(userGoalColorInput, 'userGoalColor');
  bindColorInput(aiReasoningBgInput, 'aiReasoningBg');
  bindColorInput(aiReasoningColorInput, 'aiReasoningColor');
  bindColorInput(aiResultBgInput, 'aiResultBg');
  bindColorInput(aiResultColorInput, 'aiResultColor');

  if (resetChatStyleBtn) {
    resetChatStyleBtn.addEventListener('click', () => {
      resetChatStyleSettings();
    });
  }

  if (resetReasoningSummaryBtn) {
    resetReasoningSummaryBtn.addEventListener('click', () => {
      resetReasoningSummarySettings();
    });
  }

  if (reasoningSummaryVerbositySelect) {
    reasoningSummaryVerbositySelect.addEventListener('change', (event) => {
      applyReasoningSummarySetting(
        'requestVerbosity',
        (event && event.target && event.target.value) || 'auto'
      );
    });
  }

  if (reasoningSummaryDisplayModeSelect) {
    reasoningSummaryDisplayModeSelect.addEventListener('change', (event) => {
      applyReasoningSummarySetting(
        'displayMode',
        (event && event.target && event.target.value) || 'server'
      );
    });
  }

  // --- Voice settings event listeners ---
  const voiceMicBtn = document.getElementById('voiceMicBtn');
  const voiceEnabledToggle = document.getElementById('voiceEnabledToggle');
  const voiceAutoSendToggle = document.getElementById('voiceAutoSendToggle');
  const voiceSpeakResponsesToggle = document.getElementById('voiceSpeakResponsesToggle');
  const voiceIdSelect = document.getElementById('voiceIdSelect');
  const voiceSpeedSlider = document.getElementById('voiceSpeedSlider');
  const voiceSpeedValue = document.getElementById('voiceSpeedValue');
  const voiceVadThresholdSlider = document.getElementById('voiceVadThresholdSlider');
  const voiceVadThresholdValue = document.getElementById('voiceVadThresholdValue');
  const voiceVadSilenceSlider = document.getElementById('voiceVadSilenceSlider');
  const voiceVadSilenceValue = document.getElementById('voiceVadSilenceValue');
  const voiceInputModeSelect = document.getElementById('voiceInputModeSelect');
  const resetVoiceSettingsBtn = document.getElementById('resetVoiceSettingsBtn');

  // Voice mode: one flip. On = continuous listening + spoken replies; off = back to typing.
  // Everything it sets is the same settings the Settings panel edits, so the two agree, and
  // the state survives a reload because it is persisted like any other setting.
  const voiceModeBtn = document.getElementById('voiceModeBtn');
  // 11cz: the live level meter inside the Voice button. `peak` is 0..1 from the capture callback; the bars follow it
  // on the next frame (one style write per frame, whatever the buffer rate), and fall back to the idle pulse when
  // the microphone goes quiet so "on but hearing nothing" still reads as "on".
  var voiceLevelPending = null;
  var voiceLevelLast = 0;
  var voiceLevelQuietAt = 0;
  window.renderVoiceLevel = function(peak) {
    if (!voiceModeBtn) return;
    var lvl = Math.min(1, Math.max(0, (peak || 0) * 4));          // speech peaks sit around 0.1-0.3 of full scale
    if (lvl > voiceLevelLast) voiceLevelLast = lvl; else voiceLevelLast = voiceLevelLast * 0.6 + lvl * 0.4;   // quick up, soft down
    if (voiceLevelPending !== null) return;
    voiceLevelPending = window.requestAnimationFrame(function() {
      voiceLevelPending = null;
      var v = voiceLevelLast;
      voiceModeBtn.style.setProperty('--lvl', v.toFixed(2));
      if (v < 0.04) {
        if (!voiceLevelQuietAt) voiceLevelQuietAt = Date.now();
        if (Date.now() - voiceLevelQuietAt > 1500) voiceModeBtn.dataset.level = '0';
      } else {
        voiceLevelQuietAt = 0;
        voiceModeBtn.dataset.level = v < 0.35 ? '1' : (v < 0.7 ? '2' : '3');
      }
    });
  };
  function renderVoiceMode() {
    if (!voiceModeBtn) return;
    const on = !!(uiSettings.voice && uiSettings.voice.enabled);
    voiceModeBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
    const label = voiceModeBtn.querySelector('.voice-mode-label');
    const unavailable = voiceUnavailableReason();
    if (label) label.textContent = unavailable ? 'Voice needs https' : (on ? 'Voice on' : 'Voice');
    voiceModeBtn.title = on
      ? 'Voice mode is on: speak and the reply is read back. Click to go back to typing.'
      : 'Voice mode: talk instead of typing, and hear replies';
    if (voiceMicBtn) voiceMicBtn.style.display = on ? 'inline-flex' : 'none';
    if (!on) { voiceModeBtn.dataset.level = '0'; voiceModeBtn.style.setProperty('--lvl', '0'); voiceLevelLast = 0; }
    voiceModeBtn.classList.toggle('voice-unavailable', !!unavailable);
    if (unavailable) voiceModeBtn.title = unavailable;
  }
  // The reason voice cannot work goes UNDER the button, where the person who tapped it is
  // looking -- not into the transcript, where system rows fold into the Thinking block and
  // the button just looks broken (his phone, 2026-09-06 12:46).
  window.showVoiceNote = showVoiceNote;
  function showVoiceNote(text) {
    let note = document.getElementById('voiceNote');
    if (!note) {
      note = document.createElement('div');
      note.id = 'voiceNote';
      note.className = 'voice-note';
      const row = voiceModeBtn && voiceModeBtn.closest('.goal-input-row');
      if (row && row.parentNode) row.parentNode.insertBefore(note, row.nextSibling);
      else return;
    }
    note.innerHTML = escapeHtml(text).replace(/(https?:\/\/[^\s]+)/g, '<a href="$1">$1</a>');
    note.hidden = !text;
  }
  // Filled from /api/tls so the note can point at the https address this stack serves.
  let tlsInfo = null;
  fetch('/api/tls').then(r => r.ok ? r.json() : null).then(info => { tlsInfo = info; window.__tlsInfo = info; renderVoiceMode(); }).catch(() => {});
  function voiceUnavailableReason() {
    if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) return '';
    if (window.isSecureContext === false) {
      const httpsUrl = tlsInfo && tlsInfo.https_url;
      return 'Voice needs a secure page. This is ' + window.location.origin + ' over plain http, so the '
        + 'browser hides the microphone. '
        + (httpsUrl
          ? 'Use ' + httpsUrl + ' instead -- first trust the OpenFist certificate on this device: ' + location.origin + '/trust'
          : 'Open it over https (http://localhost:8080 only works on the machine itself).');
    }
    return 'This browser does not offer microphone access.';
  }
  async function setVoiceMode(on) {
    uiSettings.voice = uiSettings.voice || {};
    if (on) {
      const reason = voiceUnavailableReason();
      if (reason) {
        showVoiceNote(reason);
        renderVoiceMode();
        return;
      }
      showVoiceNote('');
    }
    uiSettings.voice.enabled = !!on;
    if (on) {
      // "Talk instead of typing" means it listens on its own and answers out loud.
      uiSettings.voice.inputMode = 'continuous';
      uiSettings.voice.speakResponses = true;
      uiSettings.voice.autoSend = true;
    }
    if (typeof saveUiSettings === 'function') saveUiSettings();
    if (typeof applyUiSettings === 'function') applyUiSettings();
    renderVoiceMode();
    if (on) {
      if (!VoiceSystem.voiceServiceAvailable) await VoiceSystem.checkVoiceService();
      if (!VoiceSystem.voiceServiceAvailable) {
        addChatMessage('system', '\u26a0\ufe0f Voice mode needs the voice service, and it is not answering.');
        return;
      }
      try { await VoiceSystem.startListening(); }
      catch (e) { addChatMessage('system', '\u274c Could not start listening: ' + e); }
    } else {
      VoiceSystem.stopListening();
      VoiceSystem.stopPlayback();
    }
  }
  if (voiceModeBtn) {
    voiceModeBtn.addEventListener('click', function() {
      setVoiceMode(!(uiSettings.voice && uiSettings.voice.enabled));
    });
    renderVoiceMode();
  }

  if (voiceMicBtn) {
    // Push-to-talk: mousedown starts, mouseup stops
    let lastTouchAt = 0;
    voiceMicBtn.addEventListener('mousedown', (e) => {
      e.preventDefault();
      if (Date.now() - lastTouchAt < 700) return;  // synthesized mouse event after a touch
      if (uiSettings.voice.inputMode === 'push_to_talk') {
        VoiceSystem.startListening();
      } else {
        VoiceSystem.toggleListening();
      }
    });
    voiceMicBtn.addEventListener('mouseup', () => {
      if (uiSettings.voice.inputMode === 'push_to_talk') {
        VoiceSystem.stopListening();
      }
    });
    voiceMicBtn.addEventListener('mouseleave', () => {
      if (uiSettings.voice.inputMode === 'push_to_talk' && VoiceSystem.isListening) {
        VoiceSystem.stopListening();
      }
    });
    // Touch support for mobile
    voiceMicBtn.addEventListener('touchstart', (e) => {
      e.preventDefault();
      lastTouchAt = Date.now();
      if (uiSettings.voice.inputMode === 'push_to_talk') {
        VoiceSystem.startListening();
      } else {
        VoiceSystem.toggleListening();
      }
    });
    voiceMicBtn.addEventListener('touchend', () => {
      if (uiSettings.voice.inputMode === 'push_to_talk') {
        VoiceSystem.stopListening();
      }
    });
  }

  if (voiceEnabledToggle) {
    voiceEnabledToggle.addEventListener('change', (e) => {
      applyVoiceSetting('enabled', e.target.checked);
      if (e.target.checked) {
        VoiceSystem.loadVoices();
        VoiceSystem.checkVoiceService().then((ok) => {
          const status = document.getElementById('voiceServiceStatus');
          if (status) status.textContent = ok ? 'Voice service: connected ✓' : 'Voice service: unavailable ✗';
        });
      } else {
        VoiceSystem.stopListening();
        VoiceSystem.stopPlayback();
      }
    });
  }

  if (voiceAutoSendToggle) {
    voiceAutoSendToggle.addEventListener('change', (e) => {
      applyVoiceSetting('autoSend', e.target.checked);
    });
  }

  if (voiceSpeakResponsesToggle) {
    voiceSpeakResponsesToggle.addEventListener('change', (e) => {
      applyVoiceSetting('speakResponses', e.target.checked);
      if (!e.target.checked) VoiceSystem.stopPlayback();
    });
  }

  // --- AI Response settings event listeners ---
  const aiResponseReadbackDetailSelect = document.getElementById('aiResponseReadbackDetailSelect');
  if (aiResponseReadbackDetailSelect) {
    aiResponseReadbackDetailSelect.addEventListener('change', (e) => {
      if (!uiSettings.aiResponse) uiSettings.aiResponse = {};
      uiSettings.aiResponse.readbackDetail = e.target.value;
      applyUiSettings();
      saveUiSettings();
    });
  }
  const resetAiResponseBtn = document.getElementById('resetAiResponseSettingsBtn');
  if (resetAiResponseBtn) {
    resetAiResponseBtn.addEventListener('click', () => {
      resetAiResponseSettings();
    });
  }

  if (voiceIdSelect) {
    voiceIdSelect.addEventListener('change', (e) => {
      applyVoiceSetting('voiceId', e.target.value);
    });
  }

  if (voiceSpeedSlider) {
    voiceSpeedSlider.addEventListener('input', (e) => {
      const val = parseFloat(e.target.value);
      applyVoiceSetting('speed', val);
      if (voiceSpeedValue) voiceSpeedValue.textContent = val.toFixed(1) + 'x';
    });
  }

  if (voiceVadThresholdSlider) {
    voiceVadThresholdSlider.addEventListener('input', (e) => {
      const val = parseFloat(e.target.value);
      applyVoiceSetting('vadThreshold', val);
      if (voiceVadThresholdValue) voiceVadThresholdValue.textContent = val.toFixed(2);
    });
  }

  if (voiceVadSilenceSlider) {
    voiceVadSilenceSlider.addEventListener('input', (e) => {
      const val = parseInt(e.target.value, 10);
      applyVoiceSetting('vadSilenceMs', val);
      if (voiceVadSilenceValue) voiceVadSilenceValue.textContent = val + 'ms';
    });
  }

  if (voiceInputModeSelect) {
    voiceInputModeSelect.addEventListener('change', (e) => {
      applyVoiceSetting('inputMode', e.target.value);
      VoiceSystem.stopListening();
    });
  }

  const audioInputDeviceSelect = document.getElementById('audioInputDeviceSelect');
  if (audioInputDeviceSelect) {
    audioInputDeviceSelect.addEventListener('change', (e) => {
      applyVoiceSetting('audioInputDeviceId', e.target.value);
    });
  }

  const audioOutputDeviceSelect = document.getElementById('audioOutputDeviceSelect');
  if (audioOutputDeviceSelect) {
    audioOutputDeviceSelect.addEventListener('change', (e) => {
      applyVoiceSetting('audioOutputDeviceId', e.target.value);
    });
  }

  if (resetVoiceSettingsBtn) {
    resetVoiceSettingsBtn.addEventListener('click', () => {
      resetVoiceSettings();
    });
  }

  // Check voice service on load if enabled
  if (uiSettings.voice && uiSettings.voice.enabled) {
    VoiceSystem.loadVoices();
    VoiceSystem.checkVoiceService().then((ok) => {
      const status = document.getElementById('voiceServiceStatus');
      if (status) status.textContent = ok ? 'Voice service: connected ✓' : 'Voice service: unavailable ✗';
    });
  }

  // Enumerate audio devices (request permission first by attempting getUserMedia briefly)
  if (navigator.mediaDevices && navigator.mediaDevices.enumerateDevices) {
    VoiceSystem.enumerateAudioDevices();
  }

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      closeSettings();
      const sOverlay = document.getElementById('statusOverlay');
      const sModal = document.getElementById('statusModal');
      if (sOverlay) sOverlay.style.display = 'none';
      if (sModal) sModal.style.display = 'none';
    }
  });

  if (gpuUsageSlider) gpuUsageSlider.addEventListener('input', syncAccelerationUiLabels);
  if (gpuMaxLayersSlider) gpuMaxLayersSlider.addEventListener('input', syncAccelerationUiLabels);

  if (memoryDetails) {
    memoryDetails.addEventListener('toggle', () => {
      if (memoryDetails.open && (memoryNeedsRefresh || (memory && !String(memory.textContent || '').trim()))) {
        loadMemory();
      }
    });
  }
}

setAgentRunning(false);
loadUiSettings();
applyUiSettings();
loadChatHistory();
wireUiEvents();
syncAccelerationUiLabels();
markJsReady();
loadFiles();
startAgentStatusPolling();
renderProtocolWarning();
wireStackControls();
runConnectivityCheck({ includeFrame: false });
loadAccelerationSettings();
initDesktopNativePanel();
initAppInstallSupport();
fetchDesktopShellInfo().catch(() => {});

// ---------------------------------------------------------------------------
// Model Management
// ---------------------------------------------------------------------------
var _currentConversationId = null;

var _modelsPollTimer = null;
var _modelsCatalog = null;

function escapeHtmlText(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function modelsFitBadge(fit) {
  if (!fit) return '';
  if (fit.now === true) return '<span class="badge fit-yes" title="' + escapeHtmlText(fit.reason) + '">fits now</span>';
  if (fit.now === null) return '<span class="badge" title="' + escapeHtmlText(fit.reason) + '">no GPU reading</span>';
  if (fit.after_swap) return '<span class="badge fit-swap" title="' + escapeHtmlText(fit.reason) + '">after unload</span>';
  return '<span class="badge fit-no" title="' + escapeHtmlText(fit.reason) + '">does not fit</span>';
}

async function modelsApi(method, url, body) {
  var resp = await fetch(url, {
    method: method,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  var data = null;
  try { data = await resp.json(); } catch (_) { data = null; }
  if (!resp.ok) {
    var detail = (data && (data.detail || data.error)) || ('HTTP ' + resp.status);
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return data;
}

function showModelsWarn(text) {
  var warn = document.getElementById('modelsWarn');
  if (!warn) return;
  if (!text) { warn.hidden = true; warn.textContent = ''; return; }
  warn.hidden = false;
  warn.textContent = text;
}

function renderModelRoles(data) {
  var host = document.getElementById('modelRoles');
  if (!host) return;
  host.innerHTML = '';
  var roles = data.roles || {};
  var help = data.role_help || {};
  var enabled = (data.models || []).filter(function(m) { return !m.disabled; });
  Object.keys(data.role_keys || roles).forEach(function(role) {
    var box = document.createElement('div');
    box.className = 'model-role';
    var label = document.createElement('label');
    label.textContent = role === 'main' ? 'Main model' : role + ' model';
    var select = document.createElement('select');
    if (role !== 'main') {
      var none = document.createElement('option');
      none.value = '';
      none.textContent = '(use the main model)';
      select.appendChild(none);
    }
    var current = roles[role] || '';
    var seen = false;
    enabled.forEach(function(m) {
      var opt = document.createElement('option');
      opt.value = m.name;
      opt.textContent = m.name + (m.resident ? '  · on GPU' : '');
      if (current && m.name.replace(/:latest$/, '').toLowerCase() === current.replace(/:latest$/, '').toLowerCase()) { opt.selected = true; seen = true; }
      select.appendChild(opt);
    });
    if (current && !seen) {
      var missing = document.createElement('option');
      missing.value = current;
      missing.textContent = current + '  · NOT ON DISK';
      missing.selected = true;
      select.appendChild(missing);
    }
    select.onchange = async function() {
      select.disabled = true;
      try {
        await modelsApi('POST', '/api/models/roles', { role: role, name: select.value });
        showModelsWarn('');
        await loadModelsList();
      } catch (e) {
        showModelsWarn('Could not change the ' + role + ' model: ' + e.message);
        select.disabled = false;
      }
    };
    var hint = document.createElement('span');
    hint.className = 'role-help';
    hint.textContent = help[role] || '';
    box.appendChild(label);
    box.appendChild(select);
    box.appendChild(hint);
    host.appendChild(box);
  });
}

function renderModelRows(data) {
  var body = document.getElementById('modelsList');
  if (!body) return;
  var models = data.models || [];
  if (!models.length) {
    body.innerHTML = '<tr><td colspan="5" class="muted">No models on disk yet. Download one below.</td></tr>';
    return;
  }
  body.innerHTML = '';
  models.forEach(function(m) {
    var tr = document.createElement('tr');
    if (m.disabled) tr.className = 'is-disabled';
    var meta = [m.parameter_size, m.quantization, m.family].filter(Boolean).join(' · ');
    var state = '';
    (m.roles || []).forEach(function(r) { state += '<span class="badge role">' + escapeHtmlText(r) + '</span>'; });
    if (m.resident) state += '<span class="badge resident">on GPU' + (m.resident_vram_mb ? ' ' + m.resident_vram_mb.toLocaleString() + ' MB' : '') + '</span>';
    if (m.disabled) state += '<span class="badge disabled">disabled</span>';
    if (!state) state = '<span class="badge">on disk</span>';
    tr.innerHTML =
      '<td><div class="model-name">' + escapeHtmlText(m.name) + '</div>' + (meta ? '<div class="model-meta">' + escapeHtmlText(meta) + '</div>' : '') + '</td>' +
      '<td>' + escapeHtmlText(formatSize(m.size || 0)) + '</td>' +
      '<td>' + state + '</td>' +
      '<td>' + modelsFitBadge(m.fit) + '</td>' +
      '<td><div class="row-actions"></div></td>';
    var actions = tr.querySelector('.row-actions');
    var holdsRole = (m.roles || []).length > 0;
    var toggle = document.createElement('button');
    toggle.className = 'btn-ghost';
    toggle.textContent = m.disabled ? 'Enable' : 'Disable';
    toggle.title = m.disabled ? 'Let the router and roles use this model again' : (holdsRole ? 'Give its role to another model first' : 'Keep on disk, but no role or fallback may use it');
    toggle.disabled = !m.disabled && holdsRole;
    toggle.onclick = async function() {
      toggle.disabled = true;
      try {
        await modelsApi('POST', m.disabled ? '/api/models/enable' : '/api/models/disable', { name: m.name });
        showModelsWarn('');
        await loadModelsList();
      } catch (e) { showModelsWarn(e.message); toggle.disabled = false; }
    };
    var del = document.createElement('button');
    del.className = 'btn-ghost';
    del.textContent = 'Delete';
    del.title = holdsRole ? 'Holds a role — give it to another model first' : 'Remove from disk (' + formatSize(m.size || 0) + ')';
    del.disabled = holdsRole;
    del.onclick = async function() {
      if (!confirm('Delete ' + m.name + ' from disk? (' + formatSize(m.size || 0) + ')')) return;
      del.disabled = true;
      try {
        await modelsApi('DELETE', '/api/models/' + encodeURIComponent(m.name));
        showModelsWarn('');
        await loadModelsList();
      } catch (e) { showModelsWarn('Could not delete ' + m.name + ': ' + e.message); del.disabled = false; }
    };
    actions.appendChild(toggle);
    actions.appendChild(del);
    body.appendChild(tr);
  });
}

function renderPullJobs(jobs) {
  var host = document.getElementById('pullJobs');
  if (!host) return;
  host.innerHTML = '';
  var running = false;
  (jobs || []).forEach(function(job) {
    if (job.state === 'running') running = true;
    var box = document.createElement('div');
    box.className = 'pull-job ' + (job.state || '');
    var pct = job.percent || 0;
    var label = job.state === 'done' ? 'downloaded' : job.state === 'failed' ? 'FAILED' : (job.status || 'starting');
    var bytes = job.total ? ' ' + formatSize(job.completed || 0) + ' / ' + formatSize(job.total) : '';
    box.innerHTML =
      '<div class="pull-head"><span><b>' + escapeHtmlText(job.name) + '</b> — ' + escapeHtmlText(label) + escapeHtmlText(bytes) + (job.state === 'running' ? ' (' + pct + '%)' : '') + '</span></div>' +
      '<div class="pull-bar"><div style="width:' + (job.state === 'done' ? 100 : pct) + '%"></div></div>' +
      (job.error ? '<div class="pull-detail">' + escapeHtmlText(job.error) + '</div>' : '');
    if (job.state !== 'running') {
      var dismiss = document.createElement('button');
      dismiss.className = 'btn-ghost';
      dismiss.textContent = '✕';
      dismiss.title = 'Dismiss';
      dismiss.style.cssText = 'padding:0 0.4rem;';
      dismiss.onclick = async function() {
        try { await modelsApi('DELETE', '/api/models/pulls/' + encodeURIComponent(job.name)); } catch (_) {}
        loadModelsList();
      };
      box.querySelector('.pull-head').appendChild(dismiss);
    }
    host.appendChild(box);
  });
  if (running && !_modelsPollTimer) {
    _modelsPollTimer = setInterval(function() {
      var section = document.getElementById('modelsSection');
      if (!section || !section.classList.contains('active')) return;
      loadModelsList();
    }, 1500);
  } else if (!running && _modelsPollTimer) {
    clearInterval(_modelsPollTimer);
    _modelsPollTimer = null;
  }
}

async function loadModelsList() {
  var body = document.getElementById('modelsList');
  if (!body) return;
  try {
    var data = await modelsApi('GET', '/api/models');
    _modelsCatalog = data;
    var gpu = document.getElementById('modelsGpu');
    if (gpu) {
      if (data.gpu && data.gpu.available) {
        gpu.textContent = 'GPU: ' + data.gpu.free_mb.toLocaleString() + ' MB free of ' + data.gpu.total_mb.toLocaleString() + ' MB. "Fits" is measured against that, with what is resident counted as swappable.';
      } else {
        gpu.textContent = 'No GPU reading' + (data.gpu && data.gpu.detail ? ' (' + data.gpu.detail + ')' : '') + ' — fit cannot be judged.';
      }
    }
    var missing = data.roles_missing_on_disk || {};
    var missingKeys = Object.keys(missing);
    if (missingKeys.length) {
      showModelsWarn('A role points at a model Ollama does not have: ' + missingKeys.map(function(r) { return r + ' → ' + missing[r]; }).join(', ') + '. Download it or pick another.');
    }
    renderModelRoles(data);
    renderModelRows(data);
    renderPullJobs(data.pulls || []);
  } catch (e) {
    body.innerHTML = '<tr><td colspan="5" style="color:#ef4444;">Could not read the model list: ' + escapeHtmlText(e.message) + '</td></tr>';
  }
}

/* 11an: type the first few letters of a model, pick it from the list.
 *
 * The list is `model-catalog.json`, filtered in the service -- no keystroke reaches the registry.
 * Each row says what the model is for, what it weighs and whether it fits the card RIGHT NOW, so
 * the answer to "will this run here" arrives before the download rather than after it. Selecting a
 * row fills the box; downloading still takes a press on something labelled Download, because a pull
 * is an outbound path and those are never incidental. */
(function wireModelManagement() {
  var pullBtn = document.getElementById('pullModelBtn');
  var pullInput = document.getElementById('pullModelInput');
  var suggestBox = document.getElementById('pullSuggestions');
  if (!pullBtn || !pullInput) return;
  var suggestions = [];
  var activeIndex = -1;
  var searchTimer = null;
  var searchToken = 0;

  async function startPull(name) {
    var wanted = String(name || pullInput.value || '').trim();
    if (!wanted) return;
    pullBtn.disabled = true;
    closeSuggestions();
    try {
      await modelsApi('POST', '/api/models/pull', { name: wanted });
      pullInput.value = '';
      showModelsWarn('');
      await loadModelsList();
    } catch (e) {
      showModelsWarn('Could not start the download: ' + e.message);
    } finally {
      pullBtn.disabled = false;
    }
  }

  function closeSuggestions() {
    suggestions = [];
    activeIndex = -1;
    if (searchTimer) { clearTimeout(searchTimer); searchTimer = null; }
    if (suggestBox) { suggestBox.hidden = true; suggestBox.textContent = ''; }
    pullInput.setAttribute('aria-expanded', 'false');
    pullInput.removeAttribute('aria-activedescendant');
  }

  function fitClass(fit) {
    if (!fit || fit.now === null || fit.now === undefined) return '';
    if (fit.now) return 'yes';
    return fit.after_swap ? 'swap' : 'no';
  }

  function fitWords(fit) {
    if (!fit || fit.now === null || fit.now === undefined) return 'fit unknown (no GPU reading)';
    if (fit.now) return 'fits now';
    return fit.after_swap ? 'fits once Ollama unloads what is resident' : 'does not fit this card';
  }

  function gb(bytes) {
    var value = Number(bytes || 0) / (1024 * 1024 * 1024);
    return (value >= 10 ? value.toFixed(0) : value.toFixed(1)) + ' GB';
  }

  /* The typed letters are shown in bold inside the name, so it is obvious WHY a row is here. */
  function nameWithMatch(name, query) {
    var wrap = document.createElement('div');
    wrap.className = 'suggest-name';
    var at = query ? name.toLowerCase().indexOf(query.toLowerCase()) : -1;
    if (at < 0) { wrap.textContent = name; return wrap; }
    wrap.appendChild(document.createTextNode(name.slice(0, at)));
    var hit = document.createElement('b');
    hit.textContent = name.slice(at, at + query.length);
    wrap.appendChild(hit);
    wrap.appendChild(document.createTextNode(name.slice(at + query.length)));
    return wrap;
  }

  function renderSuggestions(rows, query, note) {
    if (!suggestBox) return;
    suggestions = rows || [];
    activeIndex = -1;
    suggestBox.textContent = '';
    if (!suggestions.length) {
      var empty = document.createElement('div');
      empty.className = 'suggest-empty';
      empty.textContent = note || ('Nothing in the suggestion list matches "' + query + '"' + (catalogUpdated ? ' (list dated ' + catalogUpdated + ')' : '') +
                                   '. The list is only a convenience: press Download to pull "' + query + '" as typed -- any tag Ollama accepts works.');
      suggestBox.appendChild(empty);
      if (!note) {   // 11de: sizes and gone tags re-read from the registry on request; new families arrive by an edit to model-catalog.json
        var refreshLink = document.createElement('button');
        refreshLink.type = 'button';
        refreshLink.className = 'suggest-refresh';
        refreshLink.textContent = 'Re-check the list against the registry';
        refreshLink.addEventListener('mousedown', function(event) { event.preventDefault(); refreshCatalog(query); });
        suggestBox.appendChild(refreshLink);
      }
      suggestBox.hidden = false;
      pullInput.setAttribute('aria-expanded', 'true');
      return;
    }
    suggestions.forEach(function(row, index) {
      var el = document.createElement('div');
      el.className = 'suggest-row';
      el.id = 'pullSuggestion' + index;
      el.setAttribute('role', 'option');
      el.setAttribute('aria-selected', 'false');
      el.addEventListener('mousedown', function(event) { event.preventDefault(); select(index); });

      var main = document.createElement('div');
      main.className = 'suggest-main';
      main.appendChild(nameWithMatch(row.name, query));
      var meta = document.createElement('div');
      meta.className = 'suggest-meta';
      var bits = [row.parameter_size, row.quantization, gb(row.size)].filter(Boolean);
      meta.appendChild(document.createTextNode(bits.join(' · ') + (bits.length ? ' · ' : '')));
      var fit = document.createElement('span');
      fit.className = 'suggest-fit ' + fitClass(row.fit);
      fit.textContent = fitWords(row.fit);
      meta.appendChild(fit);
      if (row.size_source === 'catalog') meta.appendChild(document.createTextNode(' · size approx.'));
      main.appendChild(meta);
      var why = document.createElement('div');
      why.className = 'suggest-why';
      why.textContent = row.purpose || '';
      main.appendChild(why);
      el.appendChild(main);

      if (row.on_disk) {
        var have = document.createElement('span');
        have.className = 'suggest-ondisk';
        have.textContent = row.disabled ? 'on disk · disabled' : 'already on disk';
        el.appendChild(have);
      } else {
        var action = document.createElement('div');
        action.className = 'suggest-action';
        var go = document.createElement('button');
        go.type = 'button';
        go.className = 'btn-primary';
        go.textContent = 'Download';
        go.addEventListener('mousedown', function(event) { event.preventDefault(); event.stopPropagation(); startPull(row.name); });
        action.appendChild(go);
        el.appendChild(action);
      }
      suggestBox.appendChild(el);
    });
    suggestBox.hidden = false;
    pullInput.setAttribute('aria-expanded', 'true');
    // On a phone the box sits low in the panel and the list opened below the fold -- you had
    // to scroll to see what you just searched for.
    if (suggestBox.scrollIntoView) { try { suggestBox.scrollIntoView({ block: 'nearest' }); } catch (_) {} }
  }

  function highlight(index) {
    if (!suggestBox) return;
    var rows = suggestBox.querySelectorAll('.suggest-row');
    for (var i = 0; i < rows.length; i++) {
      var on = i === index;
      rows[i].classList.toggle('active', on);
      rows[i].setAttribute('aria-selected', on ? 'true' : 'false');
      if (on) {
        pullInput.setAttribute('aria-activedescendant', rows[i].id);
        if (rows[i].scrollIntoView) rows[i].scrollIntoView({ block: 'nearest' });
      }
    }
    if (index < 0) pullInput.removeAttribute('aria-activedescendant');
  }

  function move(step) {
    if (!suggestions.length) return;
    activeIndex = (activeIndex + step + suggestions.length) % suggestions.length;
    highlight(activeIndex);
  }

  /* Selecting fills the box and leaves the download to an explicit press. */
  function select(index) {
    var row = suggestions[index];
    if (!row) return;
    pullInput.value = row.name;
    closeSuggestions();
    if (row.on_disk) {
      showModelsWarn(row.name + ' is already on disk — pick it for a role in the table above, or press Download to re-pull it.');
    } else {
      showModelsWarn('');
      pullBtn.focus();
    }
  }

  var catalogUpdated = '';
  async function refreshCatalog(query) {
    showModelsWarn('Re-checking every listed model against the registry (one manifest each, logged)...');
    try {
      var rep = await modelsApi('POST', '/api/models/catalog/refresh', {});
      showModelsWarn(rep.summary || 'The model list was re-checked.');
    } catch (e) {
      showModelsWarn('Could not re-check the list: ' + e.message);
    }
    search(query);
  }

  async function search(query) {
    var token = ++searchToken;
    try {
      var data = await modelsApi('GET', '/api/models/catalog?q=' + encodeURIComponent(query) +
                                 '&limit=' + (query ? 8 : 6));
      if (token !== searchToken) return;   // a slower earlier keystroke must not overwrite a newer one
      catalogUpdated = String(data.updated || '');
      renderSuggestions(data.suggestions || [], query,
        query ? null : 'No model list is installed on this machine — type an exact Ollama tag to download one.');
    } catch (e) {
      if (token !== searchToken) return;
      renderSuggestions([], query, 'Could not read the model list: ' + e.message + '. An exact tag still downloads.');
    }
  }

  pullInput.addEventListener('input', function() {
    var query = pullInput.value.trim();
    if (searchTimer) clearTimeout(searchTimer);
    searchTimer = setTimeout(function() { search(query); }, 120);
  });
  pullInput.addEventListener('focus', function() { if (!pullInput.value.trim()) search(''); });
  pullInput.addEventListener('blur', function() { setTimeout(closeSuggestions, 120); });
  pullInput.addEventListener('keydown', function(event) {
    if (event.key === 'ArrowDown') { event.preventDefault(); if (!suggestions.length) { search(pullInput.value.trim()); } else { move(1); } return; }
    if (event.key === 'ArrowUp') { event.preventDefault(); move(-1); return; }
    if (event.key === 'Escape') { if (suggestions.length || (suggestBox && !suggestBox.hidden)) { event.stopPropagation(); closeSuggestions(); } return; }
    if (event.key === 'Enter') {
      event.preventDefault();
      if (activeIndex >= 0) { select(activeIndex); return; }   // highlighted row -> fill the box
      startPull();                                            // nothing highlighted -> download what is typed
    }
  });
  pullBtn.onclick = function() { startPull(); };
})();

// ---------------------------------------------------------------------------
// System Presets Management
// ---------------------------------------------------------------------------
var _activePresetId = null;

async function loadPresetsList() {
  var container = document.getElementById('presetsList');
  if (!container) return;
  try {
    var resp = await fetch('/api/presets');
    var data = await resp.json();
    var presets = data.presets || [];
    container.innerHTML = '';
    presets.forEach(function(p) {
      var row = document.createElement('div');
      var isActive = p.is_default || p.id === _activePresetId;
      row.style.cssText = 'display:flex; align-items:center; gap:0.5rem; padding:0.4rem 0.5rem; border-radius:6px; cursor:pointer; border:1px solid ' + (isActive ? 'var(--button-bg)' : 'transparent') + '; background:' + (isActive ? 'rgba(29,78,216,0.1)' : 'transparent') + ';';
      row.innerHTML = '<span style="font-size:1.2rem;">' + escapeHtml(p.icon || '🤖') + '</span><div style="flex:1;"><strong style="font-size:0.9em;">' + escapeHtml(p.name) + '</strong><div style="color:var(--muted);font-size:0.78em;">' + escapeHtml(p.description || '') + '</div></div>';
      row.onclick = function() {
        _activePresetId = p.id;
        fetch('/api/presets/' + p.id, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ is_default: true }),
        }).then(function() { loadPresetsList(); });
      };
      var delBtn = document.createElement('button');
      delBtn.textContent = '✕';
      delBtn.style.cssText = 'background:transparent; border:none; color:var(--muted); cursor:pointer; font-size:0.8em; padding:0.2rem;';
      delBtn.onclick = function(e) {
        e.stopPropagation();
        if (confirm('Delete preset "' + p.name + '"?')) {
          fetch('/api/presets/' + p.id, { method: 'DELETE' }).then(function() { loadPresetsList(); });
        }
      };
      row.appendChild(delBtn);
      container.appendChild(row);
    });
  } catch (e) {
    container.innerHTML = '<span style="color:var(--muted);">Failed to load presets.</span>';
  }
}

(function wirePresetManagement() {
  var createBtn = document.getElementById('createPresetBtn');
  if (createBtn) {
    createBtn.onclick = async function() {
      var name = (document.getElementById('newPresetName') || {}).value || '';
      var prompt = (document.getElementById('newPresetPrompt') || {}).value || '';
      if (!name.trim() || !prompt.trim()) { alert('Name and prompt are required.'); return; }
      try {
        await fetch('/api/presets', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: name.trim(), system_prompt: prompt.trim() }),
        });
        document.getElementById('newPresetName').value = '';
        document.getElementById('newPresetPrompt').value = '';
        loadPresetsList();
      } catch (e) {
        alert('Failed to create preset: ' + e);
      }
    };
  }
  loadPresetsList();
})();

// ---------------------------------------------------------------------------
// Conversation Management
// ---------------------------------------------------------------------------
async function loadConversationsList(search) {
  var container = document.getElementById('conversationsList');
  if (!container) return;
  try {
    var url = '/api/conversations?limit=50';
    if (search) url += '&search=' + encodeURIComponent(search);
    var resp = await fetch(url);
    var data = await resp.json();
    var convs = data.conversations || [];
    container.innerHTML = '';
    if (!convs.length) {
      container.innerHTML = '<span style="color:var(--muted); font-size:0.85em;">No conversations yet.</span>';
      return;
    }
    convs.forEach(function(c) {
      var row = document.createElement('div');
      var isActive = c.id === _currentConversationId;
      row.style.cssText = 'display:flex; justify-content:space-between; align-items:center; padding:0.35rem 0.5rem; border-radius:4px; cursor:pointer; margin-bottom:0.2rem; background:' + (isActive ? 'rgba(29,78,216,0.15)' : 'transparent') + ';';
      var title = document.createElement('span');
      title.style.cssText = 'flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-size:0.85em;';
      title.textContent = (c.pinned ? '📌 ' : '') + (c.title || 'Untitled');
      title.title = c.title || '';
      row.appendChild(title);
      var time = document.createElement('span');
      time.style.cssText = 'color:var(--muted); font-size:0.75em; margin-left:0.5rem; white-space:nowrap;';
      var d = new Date(c.updated_at);
      time.textContent = !isNaN(d.getTime()) ? d.toLocaleDateString() : '';
      row.appendChild(time);
      var delBtn = document.createElement('button');
      delBtn.textContent = '✕';
      delBtn.style.cssText = 'background:transparent; border:none; color:var(--muted); cursor:pointer; font-size:0.75em; padding:0.1rem 0.3rem; margin-left:0.3rem;';
      delBtn.onclick = function(e) {
        e.stopPropagation();
        if (confirm('Delete this conversation?')) {
          fetch('/api/conversations/' + c.id, { method: 'DELETE' }).then(function() { loadConversationsList(); });
        }
      };
      row.appendChild(delBtn);
      row.onclick = function() { loadConversation(c.id); };
      row.onmouseenter = function() { if (!isActive) row.style.background = 'rgba(255,255,255,0.03)'; };
      row.onmouseleave = function() { if (!isActive) row.style.background = 'transparent'; };
      container.appendChild(row);
    });
  } catch (e) {
    container.innerHTML = '<span style="color:#ef4444; font-size:0.85em;">Failed to load conversations.</span>';
  }
}

async function loadConversation(convId) {
  try {
    var resp = await fetch('/api/conversations/' + convId);
    var data = await resp.json();
    _currentConversationId = convId;
    chatMessages.length = 0;
    var msgs = data.messages || [];
    msgs.forEach(function(m) {
      chatMessages.push({ role: m.role, text: m.content, ts: m.created_at });
    });
    renderChatHistory();
    loadConversationsList();
  } catch (e) {
    console.error('Failed to load conversation:', e);
  }
}

// 2026-09-09: one send fires several messages at once (the goal, "Agent stream started...",
// the first status). Each call saw no conversation yet and created its own — the log showed
// four `POST /api/conversations` in 30 ms and the messages scattered across them. Saves now
// run one after another, so the first one creates the conversation and the rest join it.
var _saveMessageChain = Promise.resolve();
function saveMessageToServer(role, content) {
  _saveMessageChain = _saveMessageChain.then(function () {
    return _saveMessageToServerNow(role, content);
  }).catch(function () { /* best effort */ });
  return _saveMessageChain;
}

async function _saveMessageToServerNow(role, content) {
  if (!_currentConversationId) {
    // Auto-create a conversation
    try {
      var resp = await fetch('/api/conversations', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: content.substring(0, 80) }),
      });
      var data = await resp.json();
      _currentConversationId = data.id;
    } catch (e) { return; }
  }
  try {
    await fetch('/api/conversations/' + _currentConversationId + '/messages', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ role: role, content: content }),
    });
  } catch (e) { /* best effort */ }
}

(function wireConversationManagement() {
  var searchInput = document.getElementById('convSearchInput');
  if (searchInput) {
    var debounce = null;
    searchInput.addEventListener('input', function() {
      clearTimeout(debounce);
      debounce = setTimeout(function() { loadConversationsList(searchInput.value.trim()); }, 300);
    });
  }
  var newBtn = document.getElementById('newConversationBtn');
  if (newBtn) {
    newBtn.onclick = function() {
      _currentConversationId = null;
      chatMessages.length = 0;
      renderChatHistory();
      saveChatHistory();
      loadConversationsList();
    };
  }
  var exportBtn = document.getElementById('exportConversationsBtn');
  if (exportBtn) {
    exportBtn.onclick = async function() {
      try {
        var resp = await fetch('/api/conversations/export', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: '{}',
        });
        var data = await resp.json();
        var blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
        var url = URL.createObjectURL(blob);
        var a = document.createElement('a');
        a.href = url;
        a.download = 'openfist-conversations-' + new Date().toISOString().split('T')[0] + '.json';
        a.click();
        URL.revokeObjectURL(url);
      } catch (e) {
        alert('Export failed: ' + e);
      }
    };
  }
  loadConversationsList();
})();

// ---------------------------------------------------------------------------
// File Upload Management
// ---------------------------------------------------------------------------
var _pendingFiles = [];

(function wireFileUpload() {
  var input = document.getElementById('fileUploadInput');
  var preview = document.getElementById('fileUploadPreview');
  if (!input || !preview) return;

  input.addEventListener('change', function() {
    var files = Array.from(input.files || []);
    _pendingFiles = files;
    if (!files.length) {
      preview.style.display = 'none';
      preview.innerHTML = '';
      return;
    }
    preview.style.display = 'block';
    preview.innerHTML = files.map(function(f, i) {
      return '<span style="display:inline-flex;align-items:center;gap:0.3rem;background:var(--panel-bg);border:1px solid var(--panel-border);border-radius:4px;padding:0.15rem 0.4rem;margin:0.1rem;">'
        + escapeHtml(f.name) + ' <small style="color:var(--muted);">(' + formatSize(f.size) + ')</small>'
        + ' <button onclick="_removeFile(' + i + ')" style="background:none;border:none;color:var(--muted);cursor:pointer;font-size:0.8em;padding:0;">✕</button>'
        + '</span>';
    }).join(' ');
  });

  // Enable drag & drop on chatHistory
  var chatEl = document.getElementById('chatHistory');
  if (chatEl) {
    chatEl.addEventListener('dragover', function(e) { e.preventDefault(); chatEl.style.outline = '2px dashed var(--button-bg)'; });
    chatEl.addEventListener('dragleave', function() { chatEl.style.outline = ''; });
    chatEl.addEventListener('drop', function(e) {
      e.preventDefault();
      chatEl.style.outline = '';
      if (e.dataTransfer && e.dataTransfer.files.length) {
        _pendingFiles = Array.from(e.dataTransfer.files);
        input.files = e.dataTransfer.files;
        input.dispatchEvent(new Event('change'));
      }
    });
  }
})();

function _removeFile(index) {
  _pendingFiles.splice(index, 1);
  var preview = document.getElementById('fileUploadPreview');
  if (!_pendingFiles.length) {
    preview.style.display = 'none';
    preview.innerHTML = '';
    document.getElementById('fileUploadInput').value = '';
    return;
  }
  preview.innerHTML = _pendingFiles.map(function(f, i) {
    return '<span style="display:inline-flex;align-items:center;gap:0.3rem;background:var(--panel-bg);border:1px solid var(--panel-border);border-radius:4px;padding:0.15rem 0.4rem;margin:0.1rem;">'
      + escapeHtml(f.name) + ' <small style="color:var(--muted);">(' + formatSize(f.size) + ')</small>'
      + ' <button onclick="_removeFile(' + i + ')" style="background:none;border:none;color:var(--muted);cursor:pointer;font-size:0.8em;padding:0;">✕</button>'
      + '</span>';
  }).join(' ');
}

async function uploadPendingFiles() {
  if (!_pendingFiles.length) return [];
  var formData = new FormData();
  _pendingFiles.forEach(function(f) { formData.append('files', f); });
  try {
    var resp = await fetch('/api/upload', { method: 'POST', body: formData });
    var data = await resp.json();
    _pendingFiles = [];
    var preview = document.getElementById('fileUploadPreview');
    if (preview) { preview.style.display = 'none'; preview.innerHTML = ''; }
    var input = document.getElementById('fileUploadInput');
    if (input) input.value = '';
    return data.files || [];
  } catch (e) {
    console.error('Upload failed:', e);
    return [];
  }
}

// ---------------------------------------------------------------------------
// LLM Provider Management
// ---------------------------------------------------------------------------
async function loadProvidersList() {
  var container = document.getElementById('providersList');
  if (!container) return;
  try {
    var resp = await fetch('/api/providers');
    var data = await resp.json();
    var providers = data.providers || [];
    container.innerHTML = '';
    if (!providers.length) {
      container.innerHTML = '<span class="muted small">No providers configured.</span>';
      return;
    }
    providers.forEach(function(p) {
      var row = document.createElement('div');
      var isActive = p.is_active;
      row.style.cssText = 'display:flex;align-items:center;gap:0.5rem;padding:0.4rem 0.5rem;border-radius:6px;cursor:pointer;border:1px solid ' + (isActive ? 'var(--button-bg)' : 'transparent') + ';background:' + (isActive ? 'rgba(29,78,216,0.1)' : 'transparent') + ';margin-bottom:0.3rem;';
      var icon = p.provider_type === 'ollama' ? '🦙' : p.provider_type === 'openai' ? '🟢' : p.provider_type === 'anthropic' ? '🟠' : p.provider_type === 'google' ? '🔵' : '⚡';
      row.innerHTML = '<span style="font-size:1.1rem;">' + icon + '</span>'
        + '<div style="flex:1;"><strong style="font-size:0.85em;">' + escapeHtml(p.display_name || p.name) + '</strong>'
        + '<div style="color:var(--muted);font-size:0.75em;">' + escapeHtml(p.provider_type) + (p.api_base_url ? ' • ' + escapeHtml(p.api_base_url.substring(0, 40)) : '') + '</div></div>'
        + (isActive ? '<span style="font-size:0.75em;color:#22c55e;">● Active</span>' : '');
      row.onclick = function() {
        // Activate this provider (deactivate others)
        fetch('/api/providers/' + p.id, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ is_active: true }),
        }).then(function() {
          // Deactivate all others
          providers.forEach(function(other) {
            if (other.id !== p.id && other.is_active) {
              fetch('/api/providers/' + other.id, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ is_active: false }),
              });
            }
          });
          setTimeout(loadProvidersList, 300);
        });
      };
      var delBtn = document.createElement('button');
      delBtn.textContent = '✕';
      delBtn.style.cssText = 'background:transparent;border:none;color:var(--muted);cursor:pointer;font-size:0.8em;padding:0.2rem;';
      delBtn.onclick = function(e) {
        e.stopPropagation();
        if (confirm('Delete provider "' + (p.display_name || p.name) + '"?')) {
          fetch('/api/providers/' + p.id, { method: 'DELETE' }).then(function() { loadProvidersList(); });
        }
      };
      row.appendChild(delBtn);
      container.appendChild(row);
    });
  } catch (e) {
    container.innerHTML = '<span style="color:#ef4444; font-size:0.85em;">Failed to load providers.</span>';
  }
}

(function wireProviderManagement() {
  var addBtn = document.getElementById('addProviderBtn');
  if (addBtn) {
    addBtn.onclick = async function() {
      var pType = (document.getElementById('newProviderType') || {}).value || 'openai';
      var pName = (document.getElementById('newProviderName') || {}).value || '';
      var pUrl = (document.getElementById('newProviderUrl') || {}).value || '';
      var pKey = (document.getElementById('newProviderKey') || {}).value || '';
      var pModel = (document.getElementById('newProviderModel') || {}).value || '';
      if (!pName.trim()) { alert('Display name is required.'); return; }
      var configObj = {};
      if (pModel.trim()) configObj.default_model = pModel.trim();
      try {
        await fetch('/api/providers', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name: pName.trim().toLowerCase().replace(/[^a-z0-9]/g, '_'),
            display_name: pName.trim(),
            provider_type: pType,
            api_base_url: pUrl.trim(),
            api_key: pKey.trim(),
            is_active: false,
            config_json: JSON.stringify(configObj),
          }),
        });
        document.getElementById('newProviderName').value = '';
        document.getElementById('newProviderUrl').value = '';
        document.getElementById('newProviderKey').value = '';
        document.getElementById('newProviderModel').value = '';
        loadProvidersList();
      } catch (e) {
        alert('Failed to add provider: ' + e);
      }
    };
  }
  loadProvidersList();
})();

// ---------------------------------------------------------------------------
// Web Search (from chat)
// ---------------------------------------------------------------------------
async function webSearchFromChat(query) {
  addChatMessage('system', '🔍 Searching: ' + query + '...');
  try {
    var resp = await fetch('/api/search/summarize', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query: query }),
    });
    var data = await resp.json();
    var msg = '**Search Results: ' + escapeHtml(query) + '**\\n\\n' + (data.summary || 'No results.');
    if (data.results && data.results.length) {
      msg += '\\n\\n**Sources:**\\n';
      data.results.forEach(function(r, i) {
        msg += (i+1) + '. [' + r.title + '](' + r.url + ')\\n';
      });
    }
    addChatMessage('result', msg);
  } catch (e) {
    addChatMessage('system', '❌ Search failed: ' + e);
  }
}

// ---------------------------------------------------------------------------
// Image Generation (from chat)
// ---------------------------------------------------------------------------
async function generateImageFromChat(prompt) {
  addChatMessage('system', '🎨 Generating image: ' + escapeHtml(prompt) + '...');
  try {
    var resp = await fetch('/api/image/generate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt: prompt }),
    });
    if (!resp.ok) {
      var err = await resp.json().catch(function() { return {}; });
      addChatMessage('system', '❌ Image generation failed: ' + (err.detail || resp.statusText));
      return;
    }
    var data = await resp.json();
    if (data.images && data.images.length) {
      var html = '<strong>🎨 ' + escapeHtml(prompt) + '</strong><br>';
      data.images.forEach(function(img) {
        if (img.url) {
          html += '<img src="' + escapeHtml(img.url) + '" alt="Generated image" style="max-width:100%;border-radius:8px;margin-top:0.5rem;">';
        } else if (img.b64) {
          html += '<img src="data:image/png;base64,' + img.b64 + '" alt="Generated image" style="max-width:100%;border-radius:8px;margin-top:0.5rem;">';
        }
      });
      addChatMessage('ai_result', html);
    } else if (data.message) {
      addChatMessage('ai_result', data.message);
    } else {
      addChatMessage('system', '⚠️ No images returned.');
    }
  } catch (e) {
    addChatMessage('system', '❌ Image generation error: ' + e);
  }
}

// ---------------------------------------------------------------------------
// RAG / Knowledge Base Management
// ---------------------------------------------------------------------------
async function loadRagDocsList() {
  var container = document.getElementById('ragDocsList');
  if (!container) return;
  try {
    var resp = await fetch('/api/rag/documents');
    var data = await resp.json();
    var docs = data.documents || [];
    if (!docs.length) {
      container.innerHTML = '<span class="muted small">No documents uploaded yet.</span>';
      return;
    }
    container.innerHTML = '';
    docs.forEach(function(d) {
      var row = document.createElement('div');
      row.style.cssText = 'display:flex;justify-content:space-between;align-items:center;padding:0.25rem 0;border-bottom:1px solid var(--panel-border);font-size:0.85em;';
      var info = document.createElement('span');
      info.innerHTML = '📄 ' + escapeHtml(d.filename) + ' <small style="color:var(--muted);">(' + d.chunk_count + ' chunks)</small>';
      var delBtn = document.createElement('button');
      delBtn.textContent = '✕';
      delBtn.style.cssText = 'background:transparent;border:none;color:var(--muted);cursor:pointer;font-size:0.8em;padding:0.1rem;';
      delBtn.onclick = function() {
        if (confirm('Remove "' + d.filename + '" from knowledge base?')) {
          fetch('/api/rag/documents/' + d.id, { method: 'DELETE' }).then(function() { loadRagDocsList(); });
        }
      };
      row.appendChild(info);
      row.appendChild(delBtn);
      container.appendChild(row);
    });
  } catch (e) {
    container.innerHTML = '<span style="color:#ef4444;font-size:0.85em;">Failed to load documents.</span>';
  }
}

(function wireRagUpload() {
  var input = document.getElementById('ragUploadInput');
  var status = document.getElementById('ragUploadStatus');
  if (input) {
    input.addEventListener('change', async function() {
      var files = Array.from(input.files || []);
      if (!files.length) return;
      if (status) { status.style.display = 'block'; status.textContent = 'Ingesting ' + files.length + ' document(s)...'; }
      var formData = new FormData();
      files.forEach(function(f) { formData.append('files', f); });
      try {
        var resp = await fetch('/api/rag/ingest', { method: 'POST', body: formData });
        var data = await resp.json();
        var docs = data.documents || [];
        if (status) status.textContent = 'Ingested ' + docs.length + ' document(s) (' + docs.reduce(function(s,d){return s+d.chunks;}, 0) + ' chunks total).';
        loadRagDocsList();
      } catch (e) {
        if (status) status.textContent = 'Ingestion failed: ' + e;
      }
      input.value = '';
    });
  }
  loadRagDocsList();
})();

async function askDocsFromChat(query) {
  addChatMessage('system', '📚 Searching knowledge base...');
  try {
    var resp = await fetch('/api/rag/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query: query }),
    });
    var data = await resp.json();
    var msg = data.answer || 'No answer.';
    if (data.sources && data.sources.length) {
      msg += '\\n\\n**Sources:** ' + data.sources.map(function(s) { return s.filename; }).join(', ');
    }
    addChatMessage('ai_result', msg);
  } catch (e) {
    addChatMessage('system', '❌ Document query failed: ' + e);
  }
}

// ---------------------------------------------------------------------------
// Auth / User Management
// ---------------------------------------------------------------------------
(async function initAuthUI() {
  try {
    var resp = await fetch('/api/auth/status');
    var data = await resp.json();
    var section = document.getElementById('authSettingsSection');
    if (!data.auth_enabled) { if (section) section.style.display = 'none'; return; }
    if (section) section.style.display = '';
    var info = document.getElementById('authStatusInfo');
    if (info) {
      if (data.user) {
        info.innerHTML = 'Logged in as <strong>' + escapeHtml(data.user.username) + '</strong> (' + data.user.role + ', from ' + escapeHtml(data.client_address || '?') + ') <button id="authLogoutBtn" style="margin-left:0.5rem;font-size:0.8em;padding:0.15rem 0.4rem;background:transparent;border:1px solid var(--panel-border);color:var(--muted);border-radius:3px;cursor:pointer;">Logout</button>';
        var logoutBtn = document.getElementById('authLogoutBtn');
        if (logoutBtn) logoutBtn.onclick = async function() { await fetch('/api/auth/logout', {method:'POST'}); location.reload(); };
      } else {
        info.innerHTML = '<span style="color:#f59e0b;">Not logged in.</span> <a href="/login">Sign in</a>';
      }
    }
    if (data.masqueraded && info) {
      info.innerHTML += '<div style="margin-top:0.4rem; padding:0.4rem 0.6rem; border-left:3px solid #f59e0b; background:var(--surface-muted); border-radius:6px;">'
        + 'Client addresses reach OpenFist masqueraded by Docker networking (' + escapeHtml(data.client_address || '') + '), so bans cannot tell visitors apart. '
        + '<strong>Do not forward a router port to this yet</strong> — the native TLS front (next phase) is what makes internet access safe.</div>';
    }
    // Second factor (REQUIREMENTS.md 11m)
    if (data.user) {
      var status = document.getElementById('totpStatus');
      var setupBtn = document.getElementById('totpSetupBtn');
      var enroll = document.getElementById('totpEnroll');
      if (status) {
        status.innerHTML = data.totp_enrolled
          ? '<span style="color:#22c55e;">Authenticator app is set up.</span> Every sign-in asks for a code.'
          : '<span style="color:#f59e0b;">No authenticator app yet.</span> Sign-in from outside the house is refused until one is set up.';
      }
      if (setupBtn) {
        setupBtn.textContent = data.totp_enrolled ? 'Replace authenticator app' : 'Set up authenticator app';
        setupBtn.onclick = async function() {
          var r = await fetch('/api/auth/totp/setup', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({replace: !!data.totp_enrolled})});
          var d = await r.json();
          if (!r.ok) { alert(d.detail || 'Failed'); return; }
          document.getElementById('totpQr').innerHTML = d.qr_svg || '';
          document.getElementById('totpSecret').textContent = d.secret;
          enroll.hidden = false; document.getElementById('totpCode').focus();
        };
      }
      var confirmBtn = document.getElementById('totpConfirmBtn');
      if (confirmBtn) confirmBtn.onclick = async function() {
        var errEl = document.getElementById('totpErr'); errEl.textContent = '';
        var r = await fetch('/api/auth/totp/confirm', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({code: document.getElementById('totpCode').value.trim()})});
        var d = await r.json();
        if (!r.ok) { errEl.textContent = d.detail || 'Failed'; return; }
        enroll.hidden = true;
        document.getElementById('totpRecoveryCodes').textContent = (d.recovery_codes || []).join('\n');
        document.getElementById('totpRecovery').hidden = false;
        if (status) status.innerHTML = '<span style="color:#22c55e;">Authenticator app is set up.</span> Every sign-in asks for a code.';
      };
      if (!data.totp_enrolled && location.search.indexOf('enroll=1') !== -1 && typeof openSettings === 'function') {
        openSettings(); if (setupBtn) setupBtn.click();
      }
    }
    // Internet access readiness (REQUIREMENTS.md 11n) -- the same truth the installer prints
    if (data.user && data.user.role === 'admin' && info) {
      try {
        var rr = await fetch('/api/auth/readiness'); var ready = await rr.json();
        if (rr.ok) {
          info.innerHTML += '<div style="margin-top:0.4rem; padding:0.4rem 0.6rem; border-left:3px solid ' + (ready.ready ? '#22c55e' : '#f59e0b') + '; background:var(--surface-muted); border-radius:6px;">'
            + '<strong>Internet access:</strong> ' + (ready.ready
              ? 'ready on this side. Forward TCP ' + escapeHtml(String((window.__tlsInfo && window.__tlsInfo.port) || 8443)) + ' on the router to this PC, and set OPENFIST_EXPOSURE=internet plus a house name (OPENFIST_TLS_DOMAIN / _TARGET) in .env for the installer to confirm.'
              : 'not ready — ' + escapeHtml((ready.problems || []).join('; ')) + '.') + '</div>';
        }
      } catch (_) {}
    }
    // Bans (admin; lifting works only from the local network)
    if (data.user && data.user.role === 'admin') {
      try {
        var bansResp = await fetch('/api/auth/bans'); var bans = await bansResp.json();
        var panel = document.getElementById('authBansPanel'), list = document.getElementById('authBansList');
        if (panel && list) {
          panel.hidden = false;
          list.innerHTML = (bans.bans && bans.bans.length) ? '' : '<span style="color:var(--muted);">none — a wrong password from outside bans after ' + bans.ban_after + ' attempt(s)' + (bans.ban_seconds ? ' for ' + bans.ban_seconds + ' s' : ', permanently') + '.</span>';
          (bans.bans || []).forEach(function(b) {
            var row = document.createElement('div');
            row.style.cssText = 'display:flex; justify-content:space-between; gap:0.5rem; align-items:center; padding:0.2rem 0; border-bottom:1px solid var(--panel-border);';
            row.innerHTML = '<span><code>' + escapeHtml(b.address) + '</code> <small style="color:var(--muted);">' + escapeHtml(b.reason || '') + '</small></span>';
            var lift = document.createElement('button'); lift.textContent = 'Lift'; lift.className = 'chat-action-btn';
            lift.onclick = async function() { var r = await fetch('/api/auth/bans/' + encodeURIComponent(b.address), {method:'DELETE'}); var d = await r.json(); if (!r.ok) alert(d.detail || 'Failed'); initAuthUI(); };
            row.appendChild(lift); list.appendChild(row);
          });
        }
      } catch (_) {}
    }
    // Load users list (admin only)
    if (data.user && data.user.role === 'admin') {
      var usersResp = await fetch('/api/auth/users');
      var usersData = await usersResp.json();
      var listEl = document.getElementById('authUsersList');
      if (listEl && usersData.users) {
        listEl.innerHTML = '';
        usersData.users.forEach(function(u) {
          var row = document.createElement('div');
          row.style.cssText = 'display:flex;justify-content:space-between;align-items:center;padding:0.2rem 0;border-bottom:1px solid var(--panel-border);font-size:0.85em;';
          row.innerHTML = '<span>' + escapeHtml(u.display_name || u.username) + ' <small style="color:var(--muted);">(' + u.role + (u.totp_enrolled ? ', 2FA' : ', no 2FA') + ')</small></span>' +
            '<span style="color:' + (u.is_active ? '#22c55e' : '#ef4444') + ';font-size:0.75em;">' + (u.is_active ? 'active' : 'disabled') + '</span>';
          listEl.appendChild(row);
        });
      }
    }
    // Wire add-user button
    var addBtn = document.getElementById('addAuthUserBtn');
    if (addBtn) addBtn.onclick = async function() {
      var u = document.getElementById('newAuthUsername').value.trim();
      var p = document.getElementById('newAuthPassword').value;
      var d = document.getElementById('newAuthDisplayName').value.trim();
      if (!u || p.length < 10) { alert('Username required, password at least 10 characters'); return; }
      try {
        var r = await fetch('/api/auth/register', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({username:u, password:p, display_name:d||u})});
        if (!r.ok) { var err = await r.json(); alert(err.detail || 'Failed'); return; }
        document.getElementById('newAuthUsername').value = '';
        document.getElementById('newAuthPassword').value = '';
        document.getElementById('newAuthDisplayName').value = '';
        initAuthUI();
      } catch(e) { alert('Error: ' + e); }
    };
  } catch(e) { /* auth not available */ }
})();

// ---------------------------------------------------------------------------
// Plugin Management
// ---------------------------------------------------------------------------
async function loadPluginsList() {
  var container = document.getElementById('pluginsList');
  if (!container) return;
  try {
    var resp = await fetch('/api/plugins');
    var data = await resp.json();
    var plugins = data.plugins || [];
    if (!plugins.length) {
      container.innerHTML = '<span class="muted small">No plugins installed.</span>';
      return;
    }
    container.innerHTML = '';
    plugins.forEach(function(p) {
      var row = document.createElement('div');
      row.style.cssText = 'display:flex;justify-content:space-between;align-items:center;padding:0.3rem 0;border-bottom:1px solid var(--panel-border);font-size:0.85em;';
      var info = document.createElement('div');
      info.innerHTML = '<strong>' + escapeHtml(p.name) + '</strong> <small style="color:var(--muted);">v' + escapeHtml(p.version) + '</small>' +
        (p.description ? '<br><span style="color:var(--muted);font-size:0.8em;">' + escapeHtml(p.description) + '</span>' : '');
      var actions = document.createElement('div');
      actions.style.cssText = 'display:flex;gap:0.3rem;align-items:center;';
      var toggleBtn = document.createElement('button');
      toggleBtn.textContent = p.enabled ? '✅' : '⏸';
      toggleBtn.title = p.enabled ? 'Disable' : 'Enable';
      toggleBtn.style.cssText = 'background:transparent;border:none;cursor:pointer;font-size:0.9em;padding:0.1rem;';
      toggleBtn.onclick = function() {
        fetch('/api/plugins/' + p.id + '/toggle', {method:'PUT'}).then(function() { loadPluginsList(); });
      };
      var delBtn = document.createElement('button');
      delBtn.textContent = '✕';
      delBtn.style.cssText = 'background:transparent;border:none;color:var(--muted);cursor:pointer;font-size:0.8em;padding:0.1rem;';
      delBtn.onclick = function() {
        if (confirm('Uninstall plugin "' + p.name + '"?')) {
          fetch('/api/plugins/' + p.id, {method:'DELETE'}).then(function() { loadPluginsList(); });
        }
      };
      actions.appendChild(toggleBtn);
      actions.appendChild(delBtn);
      row.appendChild(info);
      row.appendChild(actions);
      container.appendChild(row);
    });
  } catch(e) {
    container.innerHTML = '<span style="color:#ef4444;font-size:0.85em;">Failed to load plugins.</span>';
  }
}

(function wirePluginManagement() {
  var btn = document.getElementById('installPluginBtn');
  if (btn) btn.onclick = async function() {
    var name = document.getElementById('newPluginName').value.trim();
    var desc = document.getElementById('newPluginDesc').value.trim();
    var author = document.getElementById('newPluginAuthor').value.trim();
    var hooksRaw = document.getElementById('newPluginHooks').value.trim();
    if (!name) { alert('Plugin name is required'); return; }
    var hooks = [];
    if (hooksRaw) { try { hooks = JSON.parse(hooksRaw); } catch(e) { alert('Invalid hooks JSON'); return; } }
    try {
      var resp = await fetch('/api/plugins', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({name:name, description:desc, author:author, hooks:hooks})});
      if (!resp.ok) { var err = await resp.json(); alert(err.detail || 'Failed'); return; }
      document.getElementById('newPluginName').value = '';
      document.getElementById('newPluginDesc').value = '';
      document.getElementById('newPluginAuthor').value = '';
      document.getElementById('newPluginHooks').value = '';
      loadPluginsList();
    } catch(e) { alert('Error: ' + e); }
  };
  loadPluginsList();
})();

// ---------------------------------------------------------------------------
// Internationalization (i18n)
// ---------------------------------------------------------------------------
var _i18nStrings = {};
var _currentLocale = localStorage.getItem('openfist_locale') || 'en';

async function loadI18nStrings(locale) {
  try {
    var resp = await fetch('/api/i18n/' + locale);
    var data = await resp.json();
    _i18nStrings = data.strings || {};
    _currentLocale = locale;
    localStorage.setItem('openfist_locale', locale);
    applyI18n();
  } catch(e) { /* fallback to en */ }
}

function t(key) {
  return _i18nStrings[key] || key;
}

function applyI18n() {
  // Apply translations to data-i18n attributed elements
  document.querySelectorAll('[data-i18n]').forEach(function(el) {
    var key = el.getAttribute('data-i18n');
    var translated = t(key);
    if (translated !== key) {
      if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
        el.placeholder = translated;
      } else {
        el.textContent = translated;
      }
    }
  });
  // Apply to specific known elements
  var goal = document.getElementById('goal');
  if (goal && _i18nStrings['chat.placeholder']) goal.placeholder = t('chat.placeholder');
  var runBtn = document.getElementById('runAgentBtn');
  if (runBtn && _i18nStrings['chat.run_agent']) runBtn.textContent = t('chat.run_agent');
  var quickBtn = document.getElementById('quickAskBtn');
  if (quickBtn && _i18nStrings['chat.quick_ask']) quickBtn.textContent = t('chat.quick_ask');
  var stopBtn = document.getElementById('stopAgentBtn');
  if (stopBtn && _i18nStrings['chat.stop']) stopBtn.textContent = t('chat.stop');
}

(function initI18n() {
  var sel = document.getElementById('localeSelect');
  if (sel) {
    sel.value = _currentLocale;
    sel.addEventListener('change', function() { loadI18nStrings(sel.value); });
  }
  if (_currentLocale !== 'en') loadI18nStrings(_currentLocale);
})();

// ---------------------------------------------------------------------------
// Setup Wizard Logic
// ---------------------------------------------------------------------------
var _wizSelectedPreset = null;

function wizardNext(step) {
  document.querySelectorAll('.wiz-step').forEach(function(el) { el.style.display = 'none'; });
  var target = document.getElementById('wizStep' + step);
  if (target) target.style.display = 'block';
  if (step === 2) wizardCheckLlm();
  if (step === 3) wizardLoadPresets();
}

async function wizardCheckLlm() {
  var icon = document.getElementById('wizLlmIcon');
  var text = document.getElementById('wizLlmText');
  var modelList = document.getElementById('wizModelList');
  var modelSelect = document.getElementById('wizModelSelect');
  try {
    var resp = await fetch('/api/models');
    var data = await resp.json();
    var models = data.models || [];
    if (models.length > 0) {
      icon.textContent = '✅';
      text.textContent = 'Connected! Found ' + models.length + ' model(s).';
      modelList.style.display = 'block';
      modelSelect.innerHTML = '';
      models.forEach(function(m) {
        var opt = document.createElement('option');
        opt.value = m.name || m.model || '';
        opt.textContent = (m.name || m.model || 'unknown') + ' (' + formatSize(m.size || 0) + ')';
        modelSelect.appendChild(opt);
      });
    } else {
      icon.textContent = '⚠️';
      text.textContent = 'Ollama connected but no models installed. Pull a model from the Models panel after setup.';
    }
  } catch (e) {
    icon.textContent = '❌';
    text.textContent = 'Cannot reach Ollama. Make sure the LLM service is running.';
  }
}

function formatSize(bytes) {
  if (bytes > 1e9) return (bytes / 1e9).toFixed(1) + ' GB';
  if (bytes > 1e6) return (bytes / 1e6).toFixed(1) + ' MB';
  return bytes + ' B';
}

async function wizardLoadPresets() {
  var list = document.getElementById('wizPresetList');
  if (!list) return;
  try {
    var resp = await fetch('/api/presets');
    var data = await resp.json();
    var presets = data.presets || [];
    list.innerHTML = '';
    presets.forEach(function(p) {
      var btn = document.createElement('button');
      btn.style.cssText = 'display:flex; align-items:center; gap:0.75rem; padding:0.75rem 1rem; background:var(--surface-muted); border:2px solid ' + (p.is_default ? 'var(--button-bg)' : 'transparent') + '; border-radius:8px; cursor:pointer; text-align:left; color:var(--text); width:100%;';
      btn.innerHTML = '<span style="font-size:1.5rem;">' + escapeHtml(p.icon || '🤖') + '</span><div><strong>' + escapeHtml(p.name) + '</strong><div style="color:var(--muted);font-size:0.85em;">' + escapeHtml(p.description || '') + '</div></div>';
      btn.onclick = function() {
        _wizSelectedPreset = p;
        list.querySelectorAll('button').forEach(function(b) { b.style.borderColor = 'transparent'; });
        btn.style.borderColor = 'var(--button-bg)';
      };
      if (p.is_default) _wizSelectedPreset = p;
      list.appendChild(btn);
    });
  } catch (e) {
    list.innerHTML = '<p style="color:var(--muted);">Could not load presets.</p>';
  }
}

async function wizardFinish() {
  var modelSelect = document.getElementById('wizModelSelect');
  var voiceCheckbox = document.getElementById('wizVoiceEnable');
  var payload = {};
  if (modelSelect && modelSelect.value) payload.default_model = modelSelect.value;
  if (voiceCheckbox) payload.voice_enabled = voiceCheckbox.checked;
  try {
    await fetch('/api/setup/complete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
  } catch (e) {
    console.warn('Setup save failed:', e);
  }
  var wizard = document.getElementById('setupWizard');
  if (wizard) wizard.style.display = 'none';
  // Apply voice setting
  if (voiceCheckbox && voiceCheckbox.checked && uiSettings && uiSettings.voice) {
    uiSettings.voice.enabled = true;
    applyUiSettings();
    saveUiSettings();
  }
}

// Check if setup wizard should be shown
(async function checkSetupWizard() {
  try {
    var resp = await fetch('/api/setup/status');
    var data = await resp.json();
    if (!data.setup_completed) {
      var wizard = document.getElementById('setupWizard');
      if (wizard) wizard.style.display = 'block';
    }
  } catch (e) {
    // If check fails, skip wizard
  }
})();

// ---------------------------------------------------------------------------
// Keyboard Shortcuts
// ---------------------------------------------------------------------------
document.addEventListener('keydown', function(e) {
  // Ctrl+/ — Focus goal input
  if (e.ctrlKey && e.key === '/') {
    e.preventDefault();
    var goalInput = document.getElementById('goal');
    if (goalInput) goalInput.focus();
  }
  // Ctrl+Shift+N — New conversation (clear chat)
  if (e.ctrlKey && e.shiftKey && e.key === 'N') {
    e.preventDefault();
    if (typeof chatMessages !== 'undefined') {
      chatMessages.length = 0;
      renderChatHistory();
      saveChatHistory();
    }
  }
  // Ctrl+Shift+S — Toggle settings
  if (e.ctrlKey && e.shiftKey && e.key === 'S') {
    e.preventDefault();
    var modal = document.getElementById('settingsModal');
    if (modal) {
      if (modal.classList.contains('open')) {
        if (typeof closeSettings === 'function') closeSettings();
      } else {
        if (typeof openSettings === 'function') openSettings();
      }
    }
  }
  // ? — Show shortcuts help (only when not in input)
  if (e.key === '?' && !e.ctrlKey && !e.altKey && !e.metaKey) {
    var tag = (e.target.tagName || '').toLowerCase();
    if (tag !== 'input' && tag !== 'textarea' && tag !== 'select') {
      e.preventDefault();
      alert(
        'Keyboard Shortcuts\\n\\n' +
        'Ctrl + /          Focus goal input\\n' +
        'Ctrl + Shift + N  New conversation\\n' +
        'Ctrl + Shift + S  Toggle settings\\n' +
        'Ctrl + Shift + V  Toggle voice\\n' +
        'Escape            Close modals\\n' +
        '?                 Show this help'
      );
    }
  }
  // Ctrl+Shift+V — Toggle voice
  if (e.ctrlKey && e.shiftKey && e.key === 'V') {
    e.preventDefault();
    if (uiSettings && uiSettings.voice) {
      uiSettings.voice.enabled = !uiSettings.voice.enabled;
      applyUiSettings();
      saveUiSettings();
    }
  }
});


// --- Browser picker (REQUIREMENTS 11z) --------------------------------------
// Which web browser OpenFist drives: an installed native browser (Edge/Chrome/Brave) or its own
// bundled Chromium. The list comes from the host agent (only it can see the host's browsers); the
// choice is saved to .env, which the agent reads fresh on the next browser open -- no restart.
const BROWSER_SUBTITLES = {
  msedge: 'Installed on this computer',
  chrome: 'Installed on this computer',
  brave: 'Installed on this computer',
  bundled: "OpenFist's own — always available, no other browser needed",
};

async function loadBrowserPicker() {
  const host = document.getElementById('browserList');
  const note = document.getElementById('browserNote');
  if (!host) return;
  host.innerHTML = '<p class="muted small">Loading browsers…</p>';
  if (note) note.textContent = '';
  let data;
  try {
    const res = await fetch('/api/browsers');
    data = await res.json();
    if (!res.ok) throw new Error(data && data.detail ? data.detail : ('HTTP ' + res.status));
  } catch (err) {
    host.innerHTML = '<p class="small" style="color:var(--danger,#dc2626)">Could not reach the host agent to list browsers: ' + (err && err.message ? err.message : err) + '</p>';
    return;
  }
  if (!data.reachable || !Array.isArray(data.installed) || !data.installed.length) {
    host.innerHTML = '<p class="small muted">The host control agent is not reachable, so browsers cannot be listed right now.</p>';
    return;
  }
  const choice = String(data.choice || 'auto');
  const rows = [{ id: 'auto', label: 'Automatic (first installed)', kind: 'auto', installed: true }].concat(data.installed);
  host.innerHTML = '';
  rows.forEach((b) => {
    const selected = (choice === b.id) || (choice === 'edge' && b.id === 'msedge')
      || (['chromium', 'openfist', 'own'].indexOf(choice) !== -1 && b.id === 'bundled');
    const opt = document.createElement('label');
    opt.className = 'browser-opt' + (selected ? ' selected' : '') + (b.installed ? '' : ' disabled');
    const radio = document.createElement('input');
    radio.type = 'radio'; radio.name = 'browserChoice'; radio.value = b.id;
    radio.checked = selected; radio.disabled = !b.installed;
    const body = document.createElement('div');
    const label = document.createElement('div'); label.className = 'b-label'; label.textContent = b.label || b.id;
    const sub = document.createElement('div'); sub.className = 'b-sub';
    sub.textContent = b.id === 'auto' ? 'Let OpenFist pick a browser that is installed'
      : (b.installed ? (BROWSER_SUBTITLES[b.id] || 'Installed on this computer') : 'Not installed on this computer');
    body.appendChild(label); body.appendChild(sub);
    opt.appendChild(radio); opt.appendChild(body);
    radio.addEventListener('change', () => { if (radio.checked) saveBrowserChoice(b.id); });
    host.appendChild(opt);
  });
  if (note) {
    note.textContent = data.fallback_reason
      ? ('Heads up: ' + data.fallback_reason)
      : ('Currently using: ' + (data.label || data.target || choice) + '.');
  }
}

async function saveBrowserChoice(choice) {
  const host = document.getElementById('browserList');
  const note = document.getElementById('browserNote');
  if (note) note.textContent = 'Saving…';
  try {
    const res = await fetch('/api/browsers', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ choice: choice }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data && data.detail ? data.detail : ('HTTP ' + res.status));
    if (note) note.textContent = data.detail || 'Saved.';
    // reflect the new selection
    if (host) Array.from(host.querySelectorAll('.browser-opt')).forEach((el) => {
      const r = el.querySelector('input');
      el.classList.toggle('selected', !!(r && r.checked));
    });
  } catch (err) {
    if (note) note.textContent = 'Could not save: ' + (err && err.message ? err.message : err);
  }
}


// =====================================================================
// §11at — app-shell behaviour: a composer that behaves like a chat app's
// =====================================================================
(function initAppShell() {
  function ready(fn) {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', fn);
    else fn();
  }

  ready(function () {
    var goal = document.getElementById('goal');
    var sendBtn = document.getElementById('sendBtn');
    var moreBtn = document.getElementById('moreActionsBtn');
    var runBtn = document.getElementById('runAgentBtn');
    var entry = document.querySelector('.goal-entry');
    var chat = document.getElementById('chatHistory');
    var jump = document.getElementById('jumpLatestBtn');

    // --- the send arrow is the Run Agent button, wearing a chat app's clothes -------------
    // 11fv: it is always a Send button (disabled while the box is empty or a run is going). It used to
    // turn into the Voice-mode mic on an empty box; dictation has its own button now (#dictateBtn).
    if (sendBtn && runBtn) {
      sendBtn.addEventListener('click', function () {
        if (sendBtn.disabled) return;
        runBtn.click();
      });
      var syncSend = function () {
        var hasText = !!(goal && goal.value.trim());
        sendBtn.setAttribute('aria-label', 'Send');
        sendBtn.title = 'Send (Ctrl+Enter)';
        sendBtn.disabled = runBtn.disabled || !hasText;
      };
      if (goal) goal.addEventListener('input', syncSend);
      // Run Agent flips runBtn.disabled while a run is in flight; mirror it.
      try {
        new MutationObserver(syncSend).observe(runBtn, { attributes: true, attributeFilter: ['disabled'] });
      } catch (e) { /* older engine: the input handler still covers the common case */ }
      syncSend();
    }

    // --- "+" reveals the secondary actions instead of them owning two rows of the screen ---
    if (moreBtn && entry) {
      moreBtn.addEventListener('click', function () {
        var open = entry.classList.toggle('actions-open');
        moreBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
      });
    }

    // --- a composer that grows with the message and stops at a third of the screen ---------
    if (goal) {
      var autoGrow = function () {
        goal.style.height = 'auto';
        goal.style.height = Math.min(goal.scrollHeight, Math.round(window.innerHeight * 0.35)) + 'px';
      };
      goal.addEventListener('input', autoGrow);
      window.addEventListener('resize', autoGrow);
      autoGrow();
      // §11av: after a send, the box has to shrink back to one line and the send arrow has to
      // turn back into a mic. Both live here, so the sender just asks for a reset.
      window.__ofResetComposer = function () {
        autoGrow();
        if (typeof syncSend === 'function') syncSend();
      };
    }

    // --- stick to the bottom unless the reader has scrolled up -----------------------------
    if (chat) {
      window.__ofStickToBottom = true;
      var atBottom = function () {
        return (chat.scrollHeight - chat.scrollTop - chat.clientHeight) < 48;
      };
      window.__ofShowJumpLatest = function () { if (jump) jump.hidden = false; };
      chat.addEventListener('scroll', function () {
        window.__ofStickToBottom = atBottom();
        if (jump && window.__ofStickToBottom) jump.hidden = true;
      }, { passive: true });
      if (jump) {
        jump.addEventListener('click', function () {
          chat.scrollTop = chat.scrollHeight;
          window.__ofStickToBottom = true;
          jump.hidden = true;
        });
      }
    }

    // --- the on-screen keyboard changes the viewport, not the window ------------------------
    // Without this the composer sits under the keyboard on iOS: the visual viewport shrinks but
    // the layout viewport does not, so 100dvh still reaches below the keyboard.
    if (window.visualViewport) {
      var fitToKeyboard = function () {
        var vv = window.visualViewport;
        var hidden = Math.max(0, (window.innerHeight - vv.height - vv.offsetTop));
        document.body.style.paddingBottom = hidden ? hidden + 'px' : '';
        if (window.__ofStickToBottom && chat) chat.scrollTop = chat.scrollHeight;
      };
      window.visualViewport.addEventListener('resize', fitToKeyboard);
      window.visualViewport.addEventListener('scroll', fitToKeyboard);
    }
  });
})();
