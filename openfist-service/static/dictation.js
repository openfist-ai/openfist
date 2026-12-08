/* dictation.js -- 11fv (REQUIREMENTS 11fv, PLAN 10ax): speech to text into the chat box.

   The owner, 2026-12-08: "We have ability to talk to the AI, but ... the ability to be able to dictate text to chat
   interface." Voice mode is a spoken conversation; dictation only turns his speech into text at the cursor, for him to
   edit and send himself. Nothing is sent.

   The audio goes to OpenFist's own Whisper through /api/voice/transcribe (multipart "file", a 16 kHz mono WAV -- the
   same capture and resampling Voice mode uses), never to the browser's built-in speech recognition, which sends the
   audio to Google or Apple. Tap to start; tap again, or pause for about two seconds after speaking, to stop. */
(function () {
  'use strict';
  var TARGET_RATE = 16000;
  var SILENCE_MS = 2000;          // a pause this long after speech ends the dictation
  var NOTHING_MS = 10000;         // no speech at all in this long: stop and say so
  var MAX_MS = 5 * 60 * 1000;     // one dictation is at most five minutes (the transcriber takes 25 MB)
  var SPEECH_PEAK = 0.04;         // a buffer whose peak is above this is speech

  var st = { on: false, busy: false, stream: null, ctx: null, src: null, proc: null, chunks: [], heard: false,
             lastVoice: 0, started: 0 };

  function $(id) { return document.getElementById(id); }

  function note(text, kind) {
    var n = $('dictateNote');
    if (!n) return;
    n.textContent = text || '';
    n.hidden = !text;
    n.setAttribute('data-kind', kind || '');
  }

  function unavailableReason() {
    if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) return '';
    if (window.isSecureContext === false) {
      var https = window.__tlsInfo && window.__tlsInfo.https_url;
      return 'Dictation needs a secure page: this is ' + location.origin + ' over plain http, so the browser hides the '
        + 'microphone. ' + (https ? 'Open ' + https + ' instead.' : 'Open OpenFist over https (plain http works only on the PC itself, at localhost).');
    }
    return 'This browser does not offer a microphone, so dictation cannot listen here.';
  }

  // The same 16 kHz conversion Voice mode does (11ct: iOS Safari ignores a 16 kHz context and runs at 44.1/48 kHz).
  function toPcm16(input, ratio) {
    var outLen = ratio === 1 ? input.length : Math.floor(input.length / ratio);
    var pcm = new Int16Array(outLen);
    for (var i = 0; i < outLen; i++) {
      var v = ratio === 1 ? input[i] : input[Math.min(input.length - 1, Math.floor(i * ratio))];
      pcm[i] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
    }
    return pcm;
  }

  function wav(pcm, rate) {
    if (typeof window.openfistPcmToWav === 'function') return window.openfistPcmToWav(pcm, rate);
    var buf = new ArrayBuffer(44 + pcm.length * 2), v = new DataView(buf);
    function s(o, t) { for (var i = 0; i < t.length; i++) v.setUint8(o + i, t.charCodeAt(i)); }
    s(0, 'RIFF'); v.setUint32(4, 36 + pcm.length * 2, true); s(8, 'WAVE'); s(12, 'fmt ');
    v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true);
    v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); s(36, 'data');
    v.setUint32(40, pcm.length * 2, true);
    for (var i = 0; i < pcm.length; i++) v.setInt16(44 + i * 2, pcm[i], true);
    return buf;
  }

  function render() {
    var b = $('dictateBtn');
    if (!b) return;
    b.setAttribute('aria-pressed', st.on ? 'true' : 'false');
    b.classList.toggle('is-busy', st.busy);
    b.setAttribute('aria-label', st.on ? 'Stop dictating' : (st.busy ? 'Transcribing' : 'Dictate'));
    if (!st.on) { b.style.setProperty('--dictate-level', '0'); b.setAttribute('data-level', '0'); }
  }

  function level(peak) {
    var b = $('dictateBtn');
    if (!b) return;
    var x = Math.min(1, peak * 4);
    b.style.setProperty('--dictate-level', x.toFixed(2));
    b.setAttribute('data-level', String(Math.min(3, Math.round(x * 3))));
  }

  // The words go where the cursor is, with a space on either side when they would run into a word.
  function insertAtCursor(text) {
    var box = $('goal');
    text = String(text || '').trim();
    if (!box || !text) return false;
    var start = typeof box.selectionStart === 'number' ? box.selectionStart : box.value.length;
    var end = typeof box.selectionEnd === 'number' ? box.selectionEnd : start;
    var before = box.value.slice(0, start), after = box.value.slice(end);
    var lead = before && !/\s$/.test(before) ? ' ' : '';
    var trail = after && !/^\s/.test(after) ? ' ' : '';
    box.value = before + lead + text + trail + after;
    var pos = (before + lead + text).length;
    try { box.setSelectionRange(pos, pos); } catch (e) { /* not focusable yet */ }
    box.dispatchEvent(new Event('input', { bubbles: true }));   // the Send button and the box's height follow
    box.focus();
    return true;
  }

  function teardown() {
    try { if (st.proc) { st.proc.onaudioprocess = null; st.proc.disconnect(); } } catch (e) {}
    try { if (st.src) st.src.disconnect(); } catch (e) {}
    try { if (st.stream) st.stream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) {}
    try { if (st.ctx && st.ctx.close) st.ctx.close(); } catch (e) {}
    st.proc = st.src = st.stream = st.ctx = null;
  }

  async function transcribe(chunks) {
    var total = chunks.reduce(function (n, c) { return n + c.length; }, 0);
    var pcm = new Int16Array(total), at = 0;
    chunks.forEach(function (c) { pcm.set(c, at); at += c.length; });
    var form = new FormData();
    form.append('file', new Blob([wav(pcm, TARGET_RATE)], { type: 'audio/wav' }), 'dictation.wav');
    st.busy = true; render(); note('Turning your words into text…');
    try {
      var resp = await fetch('/api/voice/transcribe', { method: 'POST', body: form });
      var data = resp.ok ? await resp.json() : null;
      if (!resp.ok) {
        var why = '';
        try { why = (await resp.json()).detail || ''; } catch (e) { /* not JSON */ }
        note('Dictation could not reach OpenFist’s speech-to-text' + (why ? ': ' + why : ' (HTTP ' + resp.status + ')') + '.', 'error');
      } else if (data && String(data.text || '').trim()) {
        insertAtCursor(data.text);
        note('');
      } else {
        note('No words came through. Try again a little closer to the microphone.', 'error');
      }
    } catch (err) {
      note('Dictation could not reach OpenFist’s speech-to-text: ' + (err && err.message ? err.message : err) + '.', 'error');
    } finally {
      st.busy = false; render();
    }
  }

  async function stop() {
    if (!st.on) return;
    st.on = false;
    var chunks = st.chunks, heard = st.heard;
    st.chunks = [];
    teardown(); render();
    if (!heard || !chunks.length) { note('I didn’t hear anything, so nothing was added.', 'error'); return; }
    await transcribe(chunks);
  }

  async function start() {
    var why = unavailableReason();
    if (why) { note(why, 'error'); return; }
    var voice = $('voiceModeBtn');
    if (voice && voice.getAttribute('aria-pressed') === 'true') {
      note('Voice mode is listening already. Turn it off to dictate into the box.', 'error');
      return;
    }
    var constraints = { channelCount: 1, sampleRate: TARGET_RATE, echoCancellation: true, noiseSuppression: true, autoGainControl: true };
    try {
      var chosen = (typeof uiSettings !== 'undefined' && uiSettings && uiSettings.voice && uiSettings.voice.audioInputDeviceId) || '';
      if (chosen) constraints.deviceId = { exact: chosen };
    } catch (e) { /* settings not loaded: the default microphone */ }
    try {
      st.stream = await navigator.mediaDevices.getUserMedia({ audio: constraints });
    } catch (err) {
      var name = err && err.name;
      note(name === 'NotAllowedError' ? 'The browser was not allowed to use the microphone. Allow it for this page, then tap Dictate again.'
        : (name === 'NotFoundError' ? 'No microphone was found on this device.'
          : 'The microphone could not be opened: ' + (err && err.message ? err.message : err) + '.'), 'error');
      teardown();
      return;
    }
    var Ctx = window.AudioContext || window.webkitAudioContext;
    st.ctx = new Ctx({ sampleRate: TARGET_RATE });
    var ratio = (st.ctx.sampleRate || TARGET_RATE) / TARGET_RATE;
    st.src = st.ctx.createMediaStreamSource(st.stream);
    st.proc = st.ctx.createScriptProcessor(4096, 1, 1);
    st.chunks = []; st.heard = false; st.started = Date.now(); st.lastVoice = st.started;
    st.proc.onaudioprocess = function (e) {
      if (!st.on) return;
      var input = e.inputBuffer.getChannelData(0), peak = 0;
      for (var j = 0; j < input.length; j += 8) { var a = input[j] < 0 ? -input[j] : input[j]; if (a > peak) peak = a; }
      level(peak);
      var now = Date.now();
      if (peak > SPEECH_PEAK) { st.heard = true; st.lastVoice = now; }
      st.chunks.push(toPcm16(input, ratio));
      if ((st.heard && now - st.lastVoice > SILENCE_MS) || (!st.heard && now - st.started > NOTHING_MS) || now - st.started > MAX_MS) stop();
    };
    st.src.connect(st.proc);
    st.proc.connect(st.ctx.destination);
    st.on = true; render();
    note('Listening… tap the microphone again, or pause, to finish. Nothing is sent.');
  }

  function toggle() {
    if (st.busy) return;
    if (st.on) stop(); else start();
  }

  function init() {
    var b = $('dictateBtn');
    if (!b) return;
    b.addEventListener('click', toggle);
    if (unavailableReason()) {
      b.classList.add('dictate-unavailable');
      b.title = unavailableReason();
    }
    render();
  }

  window.openfistDictation = { toggle: toggle, insertAtCursor: insertAtCursor, isOn: function () { return st.on; } };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
