const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const html = fs.readFileSync('docs/index.html', 'utf8');
const script = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)].at(-1)[1];

test('start-time card and assumptions precede the prediction', () => {
  assert.ok(html.indexOf('id="heat-start"') < html.indexOf('id="load-settings"'));
  assert.ok(html.indexOf('id="load-settings"') < html.indexOf('id="prediction"'));
  assert.doesNotMatch(html.slice(0, html.indexOf('const D =')), /Baseload only|Longest heating run/);
});

function load(solar) {
  const elements = {};
  const element = id => elements[id] ||= {
    id, value: id === 'day' ? '0' : '', innerHTML: '', textContent: '',
    add() {},
    addEventListener(event, callback) { this[event] = callback; },
  };
  const context = {
    document: {getElementById: element}, Chart: class { destroy() {} },
    Option: function() {},
    localStorage: {getItem: () => null, setItem() {}},
    fetch: () => new Promise(() => {}),
  };
  vm.runInNewContext(script.replace(/const D = .*;\n/, 'const D = ' + JSON.stringify({
    updated: 'x', battery_wh: 3000, baseload_w: 200, heat_pump_w: 800, baseload_start: '07:00',
    window: '08:00-13:00', panels: ['Roof panels'],
    days: [{date: '2026-12-01', label: 'Tue', total_kwh: 0, obstruction: null,
      hours: Array.from({length: 6}, (_, i) => ({hour: String(7 + i).padStart(2, '0') + ':00', total: solar}))}],
  }) + ';\n'), context);
  return element;
}

test('shows the earliest heat pump start that lasts to 13:00 with charge left', () => {
  const element = load(0);
  assert.equal(element('heat-start').textContent, '10:30');
  assert.match(element('heat-left').innerHTML, /<b>0%<\/b> left at 13:00/);
  element('heat-pump-input').value = '600';
  element('heat-pump-input').input();
  assert.equal(element('heat-start').textContent, '09:15');
});

test('strong sun lets the heat pump start at 07:00 and shows the real charge left', () => {
  const element = load(5000);
  assert.equal(element('heat-start').textContent, '07:00');
  assert.match(element('heat-left').innerHTML, /<b>100%<\/b>/);
});
