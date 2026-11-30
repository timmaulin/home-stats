const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const html = fs.readFileSync('docs/predictions.html', 'utf8');
const script = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)].at(-1)[1];

async function loadPage(predictions, days, fail = false, alternateDateFormat = false) {
  const elements = {};
  const defaults = {fuel: 'electricity', lead: '1', range: 'all'};
  const node = () => ({
    children: [], textContent: '',
    appendChild(child) { this.children.push(child); },
    replaceChildren() { this.children = []; },
    addEventListener(event, callback) { this[event] = callback; }
  });
  const element = id => elements[id] ||= {...node(), id, value: defaults[id]};
  let chart;
  class Chart {
    static defaults = {font: {}};
    constructor(canvas, config) { chart = config; }
    destroy() {}
  }
  vm.runInNewContext(script, {
    Intl: {DateTimeFormat: function(locale, options) {
      return new Intl.DateTimeFormat(alternateDateFormat && locale === 'en-CA' ? 'en-US' : locale, options);
    }},
    document: {getElementById: element, createElement: node, documentElement: {}, body: {}},
    getComputedStyle: () => ({getPropertyValue: () => '#123456', fontFamily: 'sans-serif'}),
    Chart, window: {matchMedia: () => ({addEventListener() {}})},
    fetch: async path => ({
      ok: !fail, status: fail ? 503 : 200,
      json: async () => path === 'prediction-history.json' ? {predictions} : {updated: 'now', days}
    })
  });
  await new Promise(resolve => setImmediate(resolve));
  return {element, get chart() { return chart; }};
}

test('tracker uses the latest prior-day snapshot, keeps missing actuals pending and permits zero', async () => {
  const predictions = [
    {date: '2026-12-01', issued_at: '2026-11-29T21:00:00+00:00', electricity_kwh: 90},
    {date: '2026-12-01', issued_at: '2026-11-30T20:00:00+00:00', electricity_kwh: 80},
    {date: '2026-12-01', issued_at: '2026-11-30T21:00:00+00:00', electricity_kwh: 8, electricity_recent_average_kwh: 7},
    {date: '2026-12-01', issued_at: '2026-12-01T01:00:00+00:00', electricity_kwh: 100},
    {date: '2026-12-02', issued_at: '2026-12-01T21:00:00+00:00', electricity_kwh: 0, electricity_recent_average_kwh: 0},
    {date: '2026-12-03', issued_at: '2026-12-02T21:00:00+00:00', electricity_kwh: 5, electricity_recent_average_kwh: 6}
  ];
  const page = await loadPage(predictions, [
    {date: '2026-12-01', electricity_kwh: 10}, {date: '2026-12-02', electricity_kwh: 0}
  ]);
  assert.equal(page.element('compared').textContent, 2);
  assert.equal(page.element('pending').textContent, '1 waiting for actual usage');
  assert.equal(page.element('mae').textContent, '1 kWh');
  assert.equal(page.element('bias').textContent, '-1 kWh');
  assert.equal(page.element('baseline').textContent, '1.5 kWh');
  assert.deepEqual(Array.from(page.chart.data.datasets[0].data), [8, 0, 5]);
  assert.deepEqual(Array.from(page.chart.data.datasets[1].data), [10, 0, null]);
  assert.equal(page.element('rows').children[0].children[3].textContent, 'Awaiting usage');

  page.element('lead').value = '2';
  page.element('lead').change();
  assert.equal(page.element('mae').textContent, '80 kWh');
});

test('total energy waits for both fuels and summer lead times use the UK calendar day', async () => {
  const page = await loadPage([
    // At 23:30 UTC it is already 2 June in London, so this is a day-before forecast.
    {date: '2026-06-03', issued_at: '2026-06-01T23:30:00Z', electricity_kwh: 5, gas_kwh: 10}
  ], [{date: '2026-06-03', electricity_kwh: 4, gas_kwh: null}]);
  assert.equal(page.element('compared').textContent, 1);
  page.element('fuel').value = 'total';
  page.element('fuel').change();
  assert.equal(page.element('compared').textContent, 0);
  assert.equal(page.element('pending').textContent, '1 waiting for actual usage');
  assert.equal(page.element('mae').textContent, '-');
  assert.equal(page.chart.data.datasets[0].data[0], 15);
  assert.equal(page.chart.data.datasets[1].data[0], null);
});

test('empty archives explain tracking starts now and failed loads display errors', async () => {
  const empty = await loadPage([], []);
  assert.match(empty.element('status').textContent, /past predictions are not invented/);
  const failed = await loadPage([], [], true);
  assert.match(failed.element('status').textContent, /HTTP 503/);
});

test('historical replay appears alongside saved forecasts in the default view', async () => {
  const page = await loadPage([
    {date: '2026-11-29', issued_at: '2026-11-28T21:02:00+00:00', electricity_kwh: 20, reconstructed: true},
    {date: '2026-11-30', issued_at: '2026-11-29T21:02:00+00:00', electricity_kwh: 9}
  ], [
    {date: '2026-11-29', electricity_kwh: 10},
    {date: '2026-11-30', electricity_kwh: 10}
  ]);
  assert.equal(page.element('mae').textContent, '5.5 kWh');
  assert.equal(page.element('compared').textContent, 2);
  assert.equal(page.element('replay-note').hidden, false);
  assert.match(page.element('rows').children[1].children[1].textContent, /Simulated:/);
});

test('a genuine forecast takes priority over a later simulated snapshot for the same day', async () => {
  const page = await loadPage([
    {date: '2026-11-29', issued_at: '2026-11-28T20:00:00+00:00', electricity_kwh: 9},
    {date: '2026-11-29', issued_at: '2026-11-28T21:02:00+00:00', electricity_kwh: 20, reconstructed: true}
  ], [{date: '2026-11-29', electricity_kwh: 10}]);
  assert.equal(page.element('mae').textContent, '1 kWh');
  assert.equal(page.element('compared').textContent, 1);
  assert.equal(page.element('replay-note').hidden, true);
});

test('calendar matching works when the browser formats en-CA dates with slashes', async () => {
  const page = await loadPage([
    {date: '2026-11-29', issued_at: '2026-11-28T21:02:00+00:00', electricity_kwh: 9}
  ], [{date: '2026-11-29', electricity_kwh: 10}], false, true);
  page.element('range').value = '30';
  page.element('range').change();
  assert.equal(page.element('status').textContent, '');
  assert.equal(page.element('compared').textContent, 1);
  assert.equal(page.element('rows').children.length, 1);
  assert.equal(page.chart.data.datasets[0].data[0], 9);
});
