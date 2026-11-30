const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const html = fs.readFileSync('docs/index.html', 'utf8');
const script = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)].at(-1)[1];

test('battery estimates and settings precede the prediction', () => {
  assert.ok(html.indexOf('id="cards"') < html.indexOf('id="load-settings"'));
  assert.ok(html.indexOf('id="load-settings"') < html.indexOf('id="prediction"'));
  assert.doesNotMatch(html, /Longest heating run:/);
});

test('heat pump and baseload estimates update when settings change', () => {
  const elements = {};
  const element = id => elements[id] ||= {
    id, value: id === 'day' ? '0' : '', innerHTML: '', textContent: '',
    add() {},
    addEventListener(event, callback) { this[event] = callback; },
  };
  class Chart {
    destroy() {}
  }
  const context = {
    document: {getElementById: element}, Chart,
    Option: function() {},
    localStorage: {getItem: () => null, setItem() {}},
    fetch: () => new Promise(() => {}),
  };
  vm.runInNewContext(script, context);
  const cards = element('cards').innerHTML;
  assert.ok(cards.indexOf('Heat pump running') < cards.indexOf('Baseload only'));
  assert.match(cards, /Heat pump running \(800 W\)/);
  assert.match(cards, /With heating from 08:00/);
  assert.match(cards, /Baseload only \(200 W\)/);
  element('heat-pump-input').value = '200';
  element('heat-pump-input').input();
  assert.match(element('cards').innerHTML, /Heat pump running \(200 W\).*With heating from 08:00/);
});
