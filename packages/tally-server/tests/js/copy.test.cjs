/* Copy buttons (#159): every path either copies and says so, or leaves the value selected with an instruction. */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.resolve(__dirname, '../../src/tally_server/ui/static/copy.js'), 'utf8');

function page({ clipboard = 'missing', execCommand = false, platform = 'Linux x86_64' } = {}) {
  const events = {}, appended = [], timers = [], log = [];
  const value = { textContent: '  https://tally.example/invite/abc  ' };
  const attributes = { 'data-copy': '#invite-url' };
  const button = {
    textContent: 'Copy',
    getAttribute: name => attributes[name],
    setAttribute: (name, v) => { attributes[name] = v; },
    hasAttribute: name => name in attributes,
  };
  const selection = { ranges: [], removeAllRanges() { this.ranges = []; }, addRange(r) { this.ranges.push(r); } };
  const document = {
    addEventListener: (name, fn) => { events[name] = fn; },
    querySelector: selector => (selector === '#invite-url' ? value : null),
    createRange: () => ({ selectNodeContents(node) { this.node = node; } }),
    createElement: () => {
      const el = { attrs: {}, setAttribute(n, v) { this.attrs[n] = v; }, textContent: '' };
      return el;
    },
    body: { appendChild: el => appended.push(el) },
    execCommand: command => {
      log.push(['execCommand', command, selection.ranges.map(r => r.node)]);
      if (execCommand === 'throw') throw new Error('not allowed');
      return execCommand;
    },
  };
  const clip = {
    missing: undefined,
    resolves: { writeText: text => { log.push(['writeText', text]); return Promise.resolve(); } },
    rejects: { writeText: text => { log.push(['writeText', text]); return Promise.reject(new Error('denied')); } },
    throws: { writeText: () => { throw new Error('no focus'); } },
  }[clipboard];
  vm.runInNewContext(source, {
    document, window: { getSelection: () => selection }, Promise,
    navigator: { platform, userAgent: '', clipboard: clip },
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeout: () => {},
  });
  assert.equal(appended.length, 1, 'the live region exists before the first click');
  assert.equal(appended[0].textContent, '');
  const click = async () => {
    events.click({ target: { closest: selector => (selector === '[data-copy]' ? button : null) } });
    await new Promise(resolve => setImmediate(resolve));
  };
  return { button, value, selection, appended, timers, log, click, status: () => appended[0] };
}

test('the Clipboard API copies the trimmed value and the button says so', async () => {
  const p = page({ clipboard: 'resolves' });
  await p.click();
  assert.deepEqual(p.log, [['writeText', 'https://tally.example/invite/abc']]);
  assert.equal(p.button.textContent, 'Copied');
  assert.equal(p.status().attrs.role, 'status');
  assert.equal(p.status().textContent, 'Copied to the clipboard.');
  p.timers.at(-1).fn();
  assert.equal(p.button.textContent, 'Copy');
});

test('without the Clipboard API (plain http) the selection is copied with execCommand', async () => {
  const p = page({ clipboard: 'missing', execCommand: true });
  await p.click();
  assert.deepEqual(p.log, [['execCommand', 'copy', [p.value]]]);
  assert.equal(p.button.textContent, 'Copied');
});

test('a rejected writeText falls back to execCommand', async () => {
  const p = page({ clipboard: 'rejects', execCommand: true });
  await p.click();
  assert.equal(p.log[1][0], 'execCommand');
  assert.equal(p.button.textContent, 'Copied');
});

for (const [clipboard, execCommand] of [['missing', false], ['rejects', 'throw'], ['throws', false]]) {
  test(`when nothing can copy (${clipboard} clipboard, execCommand ${execCommand}) the value stays selected with an instruction`, async () => {
    const p = page({ clipboard, execCommand });
    await p.click();
    assert.equal(p.button.textContent, 'Press Ctrl+C');
    assert.deepEqual(p.selection.ranges.map(r => r.node), [p.value]);
    assert.match(p.status().textContent, /text is selected: press Ctrl\+C/);
    p.timers.at(-1).fn();
    assert.equal(p.button.textContent, 'Copy');
  });
}

test('Macs are told to press Command-C', async () => {
  const p = page({ platform: 'MacIntel' });
  await p.click();
  assert.equal(p.button.textContent, 'Press ⌘C');
});

test('a second click before the label resets still restores the original label', async () => {
  const p = page({ clipboard: 'resolves' });
  await p.click();
  await p.click();
  p.timers.at(-1).fn();
  assert.equal(p.button.textContent, 'Copy');
  assert.equal(p.appended.length, 1);
});
