/* Operator app: wires the three screens to live/metrics.jsonl. */
(function () {
  'use strict';
  var C = window.OperatorCore;
  var REFRESH_MS = 5000;
  var params = new URLSearchParams(location.search);
  var SRC = params.get('src') || '../live/metrics.jsonl';
  var state = { record: null, change: null, changeName: null };
  var screens = ['live', 'preflight', 'blame'];

  function current() {
    var h = (location.hash || '#live').slice(1);
    return screens.indexOf(h) >= 0 ? h : 'live';
  }

  function updateGlobalLabel() {
    var label = C.sourceLabel(state.record), el = document.getElementById('global-replay-label');
    el.textContent = label.text;
    el.className = label.kind + '-label';
  }

  function render() {
    updateGlobalLabel();
    var s = current();
    screens.forEach(function (n) {
      document.getElementById('tab-' + n).classList.toggle('active', n === s);
    });
    var el = document.getElementById('screen');
    if (s === 'live') el.innerHTML = C.renderLive(state.record);
    else if (s === 'blame') el.innerHTML = C.renderBlame(state.record);
    else { el.innerHTML = C.renderPreflight(state.record, state.change, state.changeName); mountForm(); }
  }

  /* Refresh without destroying the pre-flight file picker. */
  function softRender() {
    var box = document.getElementById('preflight-stream');
    updateGlobalLabel();
    if (current() === 'preflight' && box) box.innerHTML = C.renderPreflightStream(state.record);
    else render();
  }

  function mountForm() {
    var box = document.getElementById('change-form');
    box.innerHTML = '<input type="file" id="change-file" accept=".json,application/json"> ' +
      '<button id="change-show" type="button">Show verdict</button> ' +
      '<button id="change-sample" type="button">Load sample file</button>';
    function show(obj, name) {
      state.change = C.evaluateChange(obj); state.changeName = name;
      document.getElementById('change-result').innerHTML = C.renderChange(state.change, name);
    }
    function fail(msg, name) {
      state.change = { verdict: null, reason: null, note: msg }; state.changeName = name;
      document.getElementById('change-result').innerHTML = C.renderChange(state.change, name);
    }
    document.getElementById('change-show').onclick = function () {
      var f = document.getElementById('change-file').files[0];
      if (!f) return fail('choose a change.json first', null);
      var r = new FileReader();
      r.onload = function () { try { show(JSON.parse(r.result), f.name); } catch (e) { fail('file is not valid JSON', f.name); } };
      r.onerror = function () { fail('could not read the file', f.name); };
      r.readAsText(f);
    };
    document.getElementById('change-sample').onclick = function () {
      var url = '../tests/fixtures/sample_change.json';
      fetch(url, { cache: 'no-store' }).then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      }).then(function (o) { show(o, 'sample_change.json (SAMPLE)'); })
        .catch(function () { fail('could not load the sample file', 'sample_change.json'); });
    };
  }

  function status(msg, bad) {
    var s = document.getElementById('status');
    s.textContent = msg; s.className = bad ? 'status bad' : 'status';
  }

  function refresh() {
    fetch(SRC, { cache: 'no-store' }).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.text();
    }).then(function (text) {
      var p = C.parseJsonl(text);
      state.record = C.latest(p.records);
      status('Source: ' + SRC + ' \u00b7 ' + p.records.length + ' valid line(s), ' + p.errors.length +
        ' skipped \u00b7 refreshed ' + new Date().toLocaleTimeString(), p.errors.length > 0 && p.records.length === 0);
      softRender();
    }).catch(function (e) {
      state.record = null;
      status('Cannot read ' + SRC + ' (' + e.message + '). Showing "not available yet". ' +
        'Sample: ?src=../tests/fixtures/sample_metrics.jsonl', true);
      softRender();
    });
  }

  window.addEventListener('hashchange', render);
  render();
  refresh();
  setInterval(refresh, REFRESH_MS);
})();