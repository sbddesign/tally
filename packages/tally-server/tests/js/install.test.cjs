/* Browser-independent lifecycle tests; real rendering/worker checks are documented in docs/PWA.md. */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const staticDir = path.resolve(__dirname, '../../src/tally_server/ui/static');

function controller({ ua = 'iPhone', platform = '', touch = 0, secure = true, mode = false, storage = new Map(), blocked = false } = {}) {
  const windowEvents = {}, documentEvents = {}, elements = {};
  const names = ['invitation', 'link', 'options', 'installed', 'button', 'insecure', 'description', 'status'];
  names.forEach(name => { elements[name] = { hidden: true, textContent: '', disabled: false }; });
  const methods = { ios: {}, android: {}, desktop: {} };
  const display = { matches: mode, addEventListener: (_, fn) => { windowEvents.mode = fn; } };
  const window = { isSecureContext: secure, matchMedia: () => display,
    addEventListener: (name, fn) => { windowEvents[name] = fn; } };
  const document = {
    querySelectorAll: selectors => selectors.split(', ').map(selector => elements[selector.slice(14, -1)]).filter(Boolean),
    querySelector: selector => methods[selector.match(/="(.*?)"/)[1]],
    addEventListener: (name, fn) => { documentEvents[name] = fn; }
  };
  vm.runInNewContext(fs.readFileSync(path.join(staticDir, 'install.js'), 'utf8'), {
    window, document, navigator: { userAgent: ua, platform, maxTouchPoints: touch }, Promise,
    localStorage: {
      getItem: key => { if (blocked) throw Error('denied'); return storage.get(key); },
      setItem: (key, value) => { if (blocked) throw Error('denied'); storage.set(key, value); }
    }
  });
  return {
    elements, methods, display, storage,
    emit: (name, event = {}) => windowEvents[name](event),
    click: name => documentEvents.click({ target: { closest: selector => selector === `[data-install-${name}]` } })
  };
}

test('manual iOS and iPad guidance; dismissal persists across full-page navigation', () => {
  const app = controller();
  assert.equal(app.elements.invitation.hidden, false);
  assert.equal(app.elements.button.hidden, true);
  assert.equal(app.methods.ios.open, true);
  app.click('dismiss');
  assert.equal(app.elements.invitation.hidden, true);
  const next = controller({ storage: app.storage });
  assert.equal(next.elements.invitation.hidden, true);
  assert.equal(next.elements.link.hidden, false); // Settings can still reach the guide.
  assert.equal(controller({ ua: 'Macintosh', platform: 'MacIntel', touch: 5 }).methods.ios.open, true);
});

test('standalone and insecure contexts suppress promotion; blocked storage stays usable', () => {
  const installed = controller({ mode: true });
  assert.equal(installed.elements.invitation.hidden, true);
  assert.equal(installed.elements.options.hidden, true);
  assert.equal(installed.elements.installed.hidden, false);
  const insecure = controller({ secure: false });
  assert.equal(insecure.elements.invitation.hidden, true);
  assert.equal(insecure.elements.insecure.hidden, false);
  const blocked = controller({ blocked: true });
  blocked.click('dismiss');
  assert.equal(blocked.elements.invitation.hidden, true);
});

test('native prompt runs in the click, is single-use, and accepted is not reported as installed', async () => {
  const app = controller({ ua: 'Chrome' });
  let calls = 0, prevented = false;
  app.emit('beforeinstallprompt', { preventDefault: () => { prevented = true; },
    prompt: () => { calls++; }, userChoice: Promise.resolve({ outcome: 'accepted' }) });
  assert.equal(prevented, true);
  assert.equal(app.elements.button.hidden, false);
  app.click('button');
  assert.equal(calls, 1); // Synchronous user activation.
  app.click('button');
  assert.equal(calls, 1);
  await new Promise(setImmediate);
  assert.match(app.elements.status.textContent, /Installation requested/);
  assert.equal(app.elements.installed.hidden, true);
  app.emit('appinstalled');
  assert.equal(app.elements.options.hidden, true);
  assert.equal(app.elements.installed.hidden, false);
});

test('native rejection and cancellation leave manual installation reachable', async () => {
  for (const fails of [false, true]) {
    const app = controller({ ua: 'Android' });
    app.emit('beforeinstallprompt', { preventDefault() {},
      prompt: () => fails ? Promise.reject(Error('unavailable')) : Promise.resolve(),
      userChoice: Promise.resolve({ outcome: 'dismissed' }) });
    app.click('button');
    await new Promise(setImmediate);
    assert.equal(app.elements.options.hidden, false);
    assert.equal(app.elements.button.hidden, true);
    assert.equal(app.elements.installed.hidden, true);
    assert.match(app.elements.status.textContent, fails ? /couldn’t open/ : /No problem/);
  }
});

function worker() {
  const events = {}, stores = new Map([['unrelated-cache', new Map()], ['tally-offline-old', new Map()]]);
  const saved = [];
  let network = async request => new Response('live:' + request.url);
  const caches = {
    keys: async () => [...stores.keys()],
    delete: async key => stores.delete(key),
    open: async key => {
      if (!stores.has(key)) stores.set(key, new Map());
      return {
        add: async request => { saved.push(request); stores.get(key).set(request.url, new Response('Reconnect')); },
        match: async url => stores.get(key).get('https://tally.test' + url)?.clone()
      };
    }
  };
  vm.runInNewContext(fs.readFileSync(path.join(staticDir, 'service-worker.js'), 'utf8'), {
    self: { location: { origin: 'https://tally.test' }, clients: { claim: async () => {} },
      addEventListener: (name, fn) => { events[name] = fn; } },
    caches, URL, Response, Promise,
    Request: class extends Request { constructor(url, options) { super(new URL(url, 'https://tally.test'), options); } },
    fetch: request => network(request)
  });
  return {
    stores, saved,
    offline: () => { network = async () => { throw Error('offline'); }; },
    lifecycle: name => { let work; events[name]({ waitUntil: promise => { work = promise; } }); return work; },
    fetch: (url, options = {}) => {
      let response;
      events.fetch({ request: { url: 'https://tally.test' + url, method: 'GET', mode: 'navigate', ...options },
        respondWith: promise => { response = promise; } });
      return response;
    }
  };
}

test('worker caches only the generic page, preserves unrelated caches and uses live authenticated documents', async () => {
  const app = worker();
  await app.lifecycle('install');
  await app.lifecycle('activate');
  assert.equal(app.saved.length, 1);
  assert.equal(app.saved[0].url, 'https://tally.test/static/offline.html');
  assert.equal(app.saved[0].credentials, 'omit');
  assert.equal(app.stores.has('unrelated-cache'), true);
  assert.equal(app.stores.has('tally-offline-old'), false);
  const live = await app.fetch('/b/default/');
  assert.equal(await live.text(), 'live:https://tally.test/b/default/');
  assert.equal(app.saved.length, 1);
  app.offline();
  assert.equal(await (await app.fetch('/b/default/')).text(), 'Reconnect');
  assert.equal(await (await app.fetch('/login')).text(), 'Reconnect');
});

test('worker never substitutes offline HTML for mutations, API requests, fragments, or downloads', async () => {
  const app = worker();
  await app.lifecycle('install');
  app.offline();
  assert.equal(app.fetch('/b/default/accounts', { method: 'POST' }), undefined);
  assert.equal(app.fetch('/v1/books'), undefined);
  assert.equal(app.fetch('/b/default/activity', { mode: 'cors' }), undefined);
  assert.equal(app.fetch('/install.sh'), undefined);
  assert.equal(app.fetch('/static/tally.js'), undefined);
});
