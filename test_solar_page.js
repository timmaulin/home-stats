const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const html = fs.readFileSync('docs/index.html', 'utf8');
const script = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)].at(-1)[1];

function load(solar) {
  const elements = {};
  const element = id => elements[id] ||= {
    id,
    value: '',
    textContent: '',
    add() {},
    addEventListener(event, callback) { this[event] = callback; },
  };
  const context = {
    document: {getElementById: element, documentElement: {}},
    Chart: class { destroy() {} },
    Option: function() {},
    getComputedStyle: () => ({getPropertyValue: () => ''}),
  };
  vm.runInNewContext(script.replace(/const D = .*;\n/, 'const D = ' + JSON.stringify({
    updated: 'x',
    battery_wh: 3000,
    baseload_w: 200,
    heat_pump_w: 800,
    window: '07:00-13:00',
    panels: ['Roof panels'],
    days: [{
      date: '2026-12-01',
      label: 'Tue',
      total_kwh: 0,
      obstruction: null,
      hours: Array.from({length: 6}, (_, i) => ({
        hour: String(7 + i).padStart(2, '0') + ':00',
        total: solar,
      })),
    }],
  }) + ';\n'), context);
  return element;
}

test('shows the earliest heat-pump start that lasts until 13:00', () => {
  const element = load(0);
  assert.equal(element('heat-start').textContent, '10:30');
  element('heat-pump').value = '600';
  element('heat-pump').input();
  assert.equal(element('heat-start').textContent, '09:15');
});

test('strong sun can start the heat pump at 07:00', () => {
  const element = load(5000);
  assert.equal(element('heat-start').textContent, '07:00');
  assert.match(element('heat-detail').textContent, /100% remains/);
});

test('obstruction hours render as grey bars and remain excluded in the text', () => {
  const page = fs.readFileSync('docs/index.html', 'utf8');
  assert.match(page, /Assumed shade/);
  assert.match(page, /excluded from the total/);
  assert.match(page, /#ded4c3/);
  assert.match(page, /#cbd3d8/);
});

test('solar page includes a compact overnight heat-pump recommendation at the bottom', () => {
  assert.match(html, /overnight-panel/);
  assert.match(html, /overnight-recommendation/);
  assert.match(html, /overnight-date/);
  assert.match(html, /Tomorrow ·/);
  assert.doesNotMatch(html, /75% of comparable nights/);
});

test('solar page has no prediction tracker', () => {
  assert.equal(html.includes('Prediction tracker'), false);
  assert.equal(html.includes('predictions.html'), false);
  assert.equal(html.includes('predicted'), false);
});
