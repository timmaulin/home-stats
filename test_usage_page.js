const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const html = fs.readFileSync('docs/usage.html', 'utf8');
const script = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)].at(-1)[1];

function days(start, end) {
  const rows = [];
  for (let d = new Date(start + 'T00:00:00Z'); d.toISOString().slice(0, 10) <= end; d.setUTCDate(d.getUTCDate() + 1)) {
    rows.push({
      date: d.toISOString().slice(0, 10),
      electricity_kwh: 4,
      gas_kwh: 1,
      temperature_c: 5,
      sunshine_hours: 3,
    });
  }
  return rows;
}

async function loadPage(rows, advisory) {
  const elements = {};
  const defaults = {range: '30', mode: 'daily'};
  const element = id => elements[id] ||= {
    id,
    value: defaults[id],
    textContent: '',
    hidden: false,
    addEventListener() {},
  };
  const charts = {};
  class Chart {
    static defaults = {font: {}};
    constructor(canvas, config) { charts[canvas.id] = config; }
    destroy() {}
  }
  const context = {
    document: {getElementById: element, documentElement: {}, body: {}},
    getComputedStyle: () => ({getPropertyValue: () => '#123456', fontFamily: 'sans-serif'}),
    Chart,
    window: {matchMedia: () => ({addEventListener() {}})},
    fetch: async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        updated: 'now',
        days: rows,
        overnight_advisory: advisory,
      }),
    }),
  };
  vm.runInNewContext(script, context);
  await new Promise(resolve => setImmediate(resolve));
  return {element, charts};
}

test('past usage page has the combined gas, electric, temperature and sun chart', async () => {
  const page = await loadPage(days('2026-03-01', '2026-03-31'), null);
  const chart = page.charts['usage-chart'];
  assert.equal(chart.data.labels.length, 30);
  assert.deepEqual(
    Array.from(chart.data.datasets, dataset => dataset.label),
    ['Temperature (°C)', 'Sunshine (h)', 'Electricity (kWh)', 'Gas (kWh)'],
  );
  assert.equal(html.includes('electricity-total'), false);
  assert.equal(html.includes('predictions.html'), false);
  assert.equal(html.includes('Prediction tracker'), false);
});

test('overnight check is shown as the main advice', async () => {
  const page = await loadPage(days('2026-03-01', '2026-03-31'), {
    recommendation: 'Run the heat pump overnight',
    detail: '80% of comparable nights used no more than 5 kWh of gas before midday.',
    comparable_nights: 10,
    forecast_temperature_c: 5,
  });
  assert.equal(page.element('overnight-recommendation').textContent, 'Run the heat pump overnight');
  assert.match(page.element('overnight-detail').textContent, /5 kWh/);
  assert.equal(page.element('overnight-temperature').textContent, '5 °C forecast');
});
