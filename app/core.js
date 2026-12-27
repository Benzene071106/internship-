/* Operator app core: JSONL parsing + HTML rendering helpers.
 * Pure functions (no DOM) so they can be tested under Node. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.OperatorCore = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var NA = 'not available yet';
  var REPLAY_LABEL = 'REPLAY \u2014 not live GPU traffic';
  var LIVE_LABEL = 'LIVE \u2014 gateway and vLLM scrape';
  var STALE_LABEL = 'LIVE \u2014 STALE: gateway or vLLM not ready';

  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function isNum(v) { return typeof v === 'number' && isFinite(v); }
  function isObj(v) { return v !== null && typeof v === 'object' && !Array.isArray(v); }
  function na() { return '<span class="na">' + NA + '</span>'; }

  /* Parse JSONL text. Never throws. Bad lines are reported, not fatal. */
  function parseJsonl(text) {
    var out = { records: [], errors: [], lines: 0 };
    if (typeof text !== 'string' || text.trim() === '') return out;
    var lines = text.split(/\r?\n/);
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i].trim();
      if (line === '') continue;
      out.lines++;
      try {
        var obj = JSON.parse(line);
        if (!isObj(obj)) { out.errors.push({ line: i + 1, message: 'not a JSON object' }); continue; }
        out.records.push(obj);
      } catch (e) {
        out.errors.push({ line: i + 1, message: 'invalid JSON' });
      }
    }
    return out;
  }

  function latest(records) {
    return records && records.length ? records[records.length - 1] : null;
  }

  /* Formatters: anything missing / non-numeric -> "not available yet". */
  function fmtMs(v) { return isNum(v) ? esc(v.toFixed(1)) + ' ms' : na(); }
  function fmtRate(v) { return isNum(v) ? esc(v.toFixed(2)) + ' req/s' : na(); }
  function fmtPct(v) { return isNum(v) ? esc((v * 100).toFixed(1)) + ' %' : na(); }
  function fmtDuration(s) {
    if (!isNum(s) || s < 0) return null;
    if (s < 90) return s.toFixed(0) + ' s';
    var m = Math.floor(s / 60);
    return m + ' min ' + Math.round(s - m * 60) + ' s';
  }

  /* Banner follows the frame's source. Anything not explicitly live (replay,
   * missing, unknown) keeps the REPLAY label, so the app never claims live
   * traffic without a live frame. A live frame marked stale says so. */
  function sourceLabel(record) {
    if (isObj(record) && record.source === 'live') {
      return record.stale === true ? { kind: 'stale', text: STALE_LABEL } : { kind: 'live', text: LIVE_LABEL };
    }
    return { kind: 'replay', text: REPLAY_LABEL };
  }
  function sourceBanner(record) {
    var l = sourceLabel(record);
    return '<div class="' + l.kind + '-label">' + esc(l.text) + '</div>';
  }
  function sampleBanner(record) {
    return record && record.sample === true
      ? '<div class="sample-label">SAMPLE DATA \u2014 fixture, not measured</div>' : '';
  }
  function header(record) {
    if (!record) return '<p class="meta">' + na() + '</p>';
    var parts = [];
    parts.push('window end: ' + (typeof record.t === 'string' ? esc(record.t) : na()));
    parts.push('source: ' + (typeof record.source === 'string' ? esc(record.source) : na()));
    parts.push('speedup: ' + (isNum(record.speedup) ? esc(record.speedup) + 'x' : na()));
    parts.push('window: ' + (isNum(record.window_s) ? esc(record.window_s) + ' s' : na()));
    return '<p class="meta">' + parts.join(' &middot; ') + '</p>';
  }

  /* ---------- Screen 1: live ---------- */
  function renderLive(record) {
    var h = sourceBanner(record) + sampleBanner(record) + '<h2>Live \u2014 per-group metrics</h2>' + header(record);
    var groups = record && isObj(record.groups) ? record.groups : null;
    if (!groups || Object.keys(groups).length === 0) {
      h += '<p>' + na() + '</p>';
    } else {
      h += '<table><thead><tr><th>Group</th><th>Requests</th><th>TTFT p95</th><th>ITL p95</th><th>KV use</th></tr></thead><tbody>';
      Object.keys(groups).forEach(function (name) {
        var g = isObj(groups[name]) ? groups[name] : {};
        var kv = isNum(g.kv_frac)
          ? '<div class="bar"><span style="width:' + Math.max(0, Math.min(100, g.kv_frac * 100)) + '%"></span></div> ' + fmtPct(g.kv_frac)
          : na();
        h += '<tr><td>' + esc(name) + '</td><td>' + fmtRate(g.req_s) + '</td><td>' + fmtMs(g.ttft_p95_ms) +
          '</td><td>' + fmtMs(g.itl_p95_ms) + '</td><td>' + kv + '</td></tr>';
      });
      h += '</tbody></table>';
    }
    h += '<h3>Active alerts</h3>';
    if (!record || !Array.isArray(record.alerts)) h += '<p>' + na() + '</p>';
    else if (record.alerts.length === 0) h += '<p>No active alerts in this window.</p>';
    else {
      h += '<ul class="alerts">';
      record.alerts.forEach(function (a) {
        a = isObj(a) ? a : {};
        var lvl = typeof a.level === 'string' ? a.level : null;
        h += '<li class="lvl-' + esc(lvl || 'unknown') + '"><b>' + (a.name ? esc(a.name) : na()) + '</b> \u2014 group: ' +
          (a.group ? esc(a.group) : na()) + ' \u2014 level: ' + (lvl ? esc(lvl) : na()) + '</li>';
      });
      h += '</ul>';
    }
    return h;
  }

  /* ---------- Screen 2: pre-flight ---------- */
  function verdictClass(v) {
    var s = String(v || '').toUpperCase();
    if (s.indexOf('PASS') === 0 || s.indexOf('SAFE') === 0) return 'v-pass';
    if (s.indexOf('RISKY') === 0) return 'v-risky';
    if (s.indexOf('BLOCK') === 0 || s.indexOf('FAIL') === 0 || s.indexOf('INVALID') === 0) return 'v-block';
    return 'v-unknown';
  }
  function verdictBadge(v) {
    return typeof v === 'string' && v !== ''
      ? '<span class="badge ' + verdictClass(v) + '">' + esc(v) + '</span>' : na();
  }
  /* Read a verdict from a loaded change.json object. Does NOT compute one. */
  function evaluateChange(obj) {
    if (!isObj(obj)) return { verdict: null, reason: null, note: 'change file is not a JSON object' };
    var verdict = typeof obj.verdict === 'string' ? obj.verdict : null;
    var reason = typeof obj.reason === 'string' ? obj.reason : null;
    return {
      verdict: verdict, reason: reason,
      note: verdict ? null : 'this file carries no verdict; the F2 CLI is not wired in yet'
    };
  }
  function renderChange(result, fileName) {
    if (!result) return '<p>No change file loaded.</p>';
    return '<div class="card"><h3>Loaded: ' + (fileName ? esc(fileName) : na()) + '</h3>' +
      '<p>Verdict: ' + verdictBadge(result.verdict) + '</p>' +
      '<p>Reason: ' + (result.reason ? esc(result.reason) : na()) + '</p>' +
      (result.note ? '<p class="meta">' + esc(result.note) + '</p>' : '') + '</div>';
  }
  function renderPreflightStream(record) {
    var gate = record && isObj(record.gate) ? record.gate : {};
    return sampleBanner(record) + header(record) +
      '<div class="card"><h3>Last F2 verdict (from stream)</h3><p>Verdict: ' + verdictBadge(gate.last_verdict) +
      '</p><p>Reason: ' + (typeof gate.reason === 'string' && gate.reason ? esc(gate.reason) : na()) + '</p></div>';
  }
  function renderPreflight(record, changeResult, changeName) {
    return sourceBanner(record) + '<h2>Pre-flight \u2014 F2 verdict</h2><div id="preflight-stream">' + renderPreflightStream(record) + '</div>' +
      '<h3>Load a change.json</h3><div id="change-form"></div><div id="change-result">' + renderChange(changeResult, changeName) + '</div>';
  }

  /* ---------- Screen 3: blame + forecast ---------- */
  function renderBlame(record) {
    var h = sourceBanner(record) + sampleBanner(record) + '<h2>Blame + forecast</h2>' + header(record);
    h += '<h3>F3 blame per group</h3>';
    var blame = record && isObj(record.blame) ? record.blame : null;
    if (!blame || Object.keys(blame).length === 0) h += '<p>' + na() + '</p>';
    else {
      var vals = Object.keys(blame).map(function (k) { return isNum(blame[k]) ? Math.abs(blame[k]) : 0; });
      var max = Math.max.apply(null, vals.concat([1e-12]));
      h += '<div class="blame">';
      Object.keys(blame).forEach(function (k) {
        var v = blame[k];
        h += '<div class="blame-row"><span class="blame-name">' + esc(k) + '</span>';
        if (isNum(v)) {
          h += '<div class="bar wide ' + (v < 0 ? 'neg' : '') + '"><span style="width:' + (Math.abs(v) / max * 100) + '%"></span></div>' +
            '<span class="blame-val">' + esc(v.toFixed(3)) + '</span>';
        } else h += '<span class="blame-val">' + na() + '</span>';
        h += '</div>';
      });
      h += '</div>';
    }
    h += '<h3>F4 early warning</h3>';
    var f = record && isObj(record.forecast) ? record.forecast : null;
    if (!f) h += '<p>' + na() + '</p>';
    else {
      h += '<div class="card"><p><b>' + (f.warning ? 'Slow first tokens expected soon' : 'No trouble expected in the next minute') +
        '</b></p><p>KV cache now: ' + (isNum(f.kv) ? esc(fmtPct(f.kv)) : na()) + '</p>' +
        (f.warning && isNum(f.eta_s) ? '<p>Cache full in about ' + esc(fmtDuration(f.eta_s)) + '</p>' : '') +
        '<p>Evidence: <span class="badge conf">' + esc(String(f.evidence)) + '</span></p></div>';
    }
    h += '<h3>Latency trend (F4 v1, not a reliable forecast)</h3>';
    var t = record && isObj(record.trend) ? record.trend : null;
    if (!t) { h += '<p>' + na() + '</p>'; return h; }
    var conf = typeof t.confidence === 'string' ? t.confidence : null;
    var eta;
    if (isNum(t.slo_breach_eta_s)) eta = esc(fmtDuration(t.slo_breach_eta_s));
    else if (!('slo_breach_eta_s' in t)) eta = na();
    else if (conf === 'INSUFFICIENT_DATA') eta = 'insufficient history for a forecast';
    else eta = 'no breach forecast';
    var range = (isNum(t.eta_low_s) && isNum(t.eta_high_s))
      ? esc(fmtDuration(t.eta_low_s)) + ' \u2013 ' + esc(fmtDuration(t.eta_high_s)) : na();
    h += '<div class="card"><p>Breach ETA: <b>' + eta + '</b></p><p>Interval (low \u2013 high): ' + range +
      '</p><p>Confidence: ' + (conf ? '<span class="badge conf">' + esc(conf) + '</span>' : na()) + '</p></div>';
    return h;
  }

  return {
    NA: NA, REPLAY_LABEL: REPLAY_LABEL, LIVE_LABEL: LIVE_LABEL, STALE_LABEL: STALE_LABEL,
    sourceLabel: sourceLabel,
    parseJsonl: parseJsonl, latest: latest, evaluateChange: evaluateChange,
    fmtMs: fmtMs, fmtRate: fmtRate, fmtPct: fmtPct, fmtDuration: fmtDuration,
    renderLive: renderLive, renderPreflight: renderPreflight, renderPreflightStream: renderPreflightStream, renderBlame: renderBlame,
    renderChange: renderChange, esc: esc
  };
});