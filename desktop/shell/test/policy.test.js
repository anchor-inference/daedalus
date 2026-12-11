'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const policy = require('../policy');

test('the launcher and the app stay in the window; nothing else does', () => {
  for (const url of ['http://127.0.0.1:8770/setup', 'http://localhost:48765/app/', 'http://[::1]:8770/']) {
    assert.equal(policy.isInternal(url), true, url);
  }
  for (const url of ['https://github.com/anchor-inference/daedalus', 'http://127.0.0.1.example.com/', 'file:///etc/passwd', 'javascript:alert(1)', 'not a url']) {
    assert.equal(policy.isInternal(url), false, url);
  }
});

test('only web pages and mail addresses are handed to the system', () => {
  assert.equal(policy.isExternal('https://example.com/'), true);
  assert.equal(policy.isExternal('mailto:someone@example.com'), true);
  for (const url of ['file:///C:/Windows/System32/calc.exe', 'javascript:alert(1)', 'ms-settings:', 'daedalus://open/x', '']) {
    assert.equal(policy.isExternal(url), false, url);
  }
});

test("the shell's own pages are its pages folder and nothing beside it", () => {
  const dir = path.resolve('/opt/Daedalus/resources/app.asar');
  assert.equal(policy.isOwnFile(pathToFileURL(path.join(dir, 'pages', 'message.html')).href, dir), true);
  assert.equal(policy.isOwnFile(pathToFileURL(path.join(dir, 'main.js')).href, dir), false);
  assert.equal(policy.isOwnFile(pathToFileURL(path.join(dir, 'pages', '..', '..', 'x.html')).href, dir), false);
  assert.equal(policy.isOwnFile('http://127.0.0.1:8770/', dir), false);
});

test('a link is found wherever the system put it in the arguments', () => {
  assert.equal(policy.linkFrom(['Daedalus.exe', '--flag', 'daedalus://open/abc']), 'daedalus://open/abc');
  assert.equal(policy.linkFrom(['Daedalus.exe', 'DAEDALUS://open/abc']), 'DAEDALUS://open/abc');
  assert.equal(policy.linkFrom(['Daedalus.exe']), null);
});

test("a line that is not one of the launcher's events is ignored", () => {
  assert.deepEqual(policy.parseEvent('{"event":"show","url":"http://127.0.0.1:1/"}'), { event: 'show', url: 'http://127.0.0.1:1/' });
  for (const line of ['', 'hello', '[]', '{"url":"x"}', '{"event":3}']) {
    assert.equal(policy.parseEvent(line), null, line);
  }
});

test('a window reopens where it was only when that is still on a screen', () => {
  const screen = [{ x: 0, y: 0, width: 1920, height: 1080 }];
  assert.deepEqual(policy.restoreBounds(null, screen), { bounds: { width: 1180, height: 820 }, maximized: false });
  const there = policy.restoreBounds({ bounds: { x: 100, y: 50, width: 1000, height: 700 }, maximized: true }, screen);
  assert.deepEqual(there, { bounds: { x: 100, y: 50, width: 1000, height: 700 }, maximized: true });
  const unplugged = policy.restoreBounds({ bounds: { x: 3000, y: 50, width: 1000, height: 700 } }, screen);
  assert.deepEqual(unplugged.bounds, { width: 1000, height: 700 });
  assert.deepEqual(policy.restoreBounds({ bounds: { x: 0, y: 0, width: 10, height: 10 } }, screen).bounds, { x: 0, y: 0, width: 480, height: 400 });
});

test('the Linux sandbox is turned off only where it cannot start', () => {
  const restricted = (file) => (file.endsWith('apparmor_restrict_unprivileged_userns') ? '1' : null);
  const open = () => null;
  assert.equal(policy.sandboxUnavailable({}, open, () => false, '/home/someone/Daedalus/daedalus'), false);
  assert.equal(policy.sandboxUnavailable({ APPIMAGE: '/home/someone/Daedalus.AppImage' }, restricted, () => false, '/tmp/.mount_x/daedalus'), true);
  // The .deb's AppArmor profile allows what the restriction forbids.
  assert.equal(policy.sandboxUnavailable({}, restricted, () => false, '/opt/Daedalus/daedalus'), false);
  // A folder unpacked by hand keeps the sandbox when its helper is setuid, and loses it when not.
  assert.equal(policy.sandboxUnavailable({}, restricted, () => true, '/home/someone/Daedalus/daedalus'), false);
  assert.equal(policy.sandboxUnavailable({}, restricted, () => false, '/home/someone/Daedalus/daedalus'), true);
});

test('every message exists in both languages', () => {
  assert.deepEqual(Object.keys(policy.dictionary.ru).sort(), Object.keys(policy.dictionary.en).sort());
  assert.equal(policy.strings('ru-RU'), policy.dictionary.ru);
  assert.equal(policy.strings('en-GB'), policy.dictionary.en);
  assert.equal(policy.strings(undefined), policy.dictionary.en);
});

test('a folder is opened, a file is shown in its folder, and nothing else is touched', () => {
  const dir = path.resolve('/opt/work/bakery');
  const file = path.join(dir, 'menu.html');
  const disk = new Map([[dir, 'dir'], [file, 'file'], [path.join(dir, 'pipe'), 'fifo']]);
  const stat = (p) => {
    const kind = disk.get(p);
    if (!kind) throw new Error('ENOENT');
    return { isDirectory: () => kind === 'dir', isFile: () => kind === 'file' };
  };
  assert.equal(policy.revealAction(dir, stat), 'open');
  assert.equal(policy.revealAction(file, stat), 'show');
  for (const bad of [path.join(dir, 'gone.txt'), path.join(dir, 'pipe'), 'menu.html', '', `${file}\0`, null, 42]) {
    assert.equal(policy.revealAction(bad, stat), null, String(bad));
  }
});

test('closing keeps the application in the tray, and a Mac window leaves full screen before it hides', () => {
  assert.equal(policy.closeAction({ platform: 'darwin', keep: false, fullScreen: true }), 'close');
  assert.equal(policy.closeAction({ platform: 'darwin', keep: true, fullScreen: false, simpleFullScreen: false }), 'hide');
  // Hidden as it was, a native full-screen window kept its Space: a black screen nothing closed.
  assert.equal(policy.closeAction({ platform: 'darwin', keep: true, fullScreen: true, simpleFullScreen: false }), 'leave-full-screen');
  assert.equal(policy.closeAction({ platform: 'darwin', keep: true, fullScreen: false, simpleFullScreen: true }), 'leave-simple-full-screen');
  for (const platform of ['win32', 'linux']) {
    assert.equal(policy.closeAction({ platform, keep: true, fullScreen: true }), 'hide', platform);
    assert.equal(policy.closeAction({ platform, keep: false, fullScreen: true }), 'close', platform);
  }
});

test('a full-screen window saves the bounds it had as an ordinary window', () => {
  const normalBounds = { x: 0, y: 0, width: 1512, height: 982 };
  const lastNormal = { bounds: { x: 100, y: 80, width: 1100, height: 760 }, maximized: true };
  assert.deepEqual(policy.windowStateToSave({ fullScreen: true, normalBounds, maximized: false, lastNormal }), lastNormal);
  assert.equal(policy.windowStateToSave({ fullScreen: true, normalBounds, maximized: false, lastNormal: null }), null);
  assert.deepEqual(policy.windowStateToSave({ fullScreen: false, normalBounds, maximized: true, lastNormal }), { bounds: normalBounds, maximized: true });
});

function fakeWindow() {
  const listeners = new Map();
  return {
    calls: [],
    destroyed: false,
    once(name, fn) {
      listeners.set(name, fn);
    },
    removeListener(name, fn) {
      if (listeners.get(name) === fn) listeners.delete(name);
    },
    emit(name) {
      const fn = listeners.get(name);
      listeners.delete(name);
      if (fn) fn();
    },
    listening(name) {
      return listeners.has(name);
    },
    setFullScreen(flag) {
      this.calls.push(`full screen ${flag}`);
    },
    hide() {
      this.calls.push('hide');
    },
    isDestroyed() {
      return this.destroyed;
    },
  };
}

function fakeTimers() {
  const timers = { pending: new Map(), next: 1 };
  timers.set = (fn, ms) => {
    const id = timers.next++;
    timers.pending.set(id, { fn, ms });
    return id;
  };
  timers.clear = (id) => timers.pending.delete(id);
  timers.fire = () => {
    for (const [id, { fn }] of [...timers.pending]) {
      timers.pending.delete(id);
      fn();
    }
  };
  return timers;
}

test('the window hides once it has left full screen, not before', () => {
  const window = fakeWindow();
  const timers = fakeTimers();
  let hidden = 0;
  policy.leaveFullScreenThenHide(window, { onHidden: () => hidden++, setTimer: timers.set, clearTimer: timers.clear });
  assert.deepEqual(window.calls, ['full screen false']);
  window.emit('leave-full-screen');
  assert.deepEqual(window.calls, ['full screen false', 'hide']);
  assert.equal(hidden, 1);
  assert.equal(timers.pending.size, 0);
  timers.fire();
  assert.equal(hidden, 1);
});

test('a transition that never ends still hides the window, once', () => {
  const window = fakeWindow();
  const timers = fakeTimers();
  let hidden = 0;
  policy.leaveFullScreenThenHide(window, { onHidden: () => hidden++, setTimer: timers.set, clearTimer: timers.clear });
  assert.equal([...timers.pending.values()][0].ms, 2000);
  timers.fire();
  assert.deepEqual(window.calls, ['full screen false', 'hide']);
  assert.equal(window.listening('leave-full-screen'), false);
  window.emit('leave-full-screen');
  assert.equal(hidden, 1);
});

test('a window shown again before it is out of full screen is not hidden', () => {
  const window = fakeWindow();
  const timers = fakeTimers();
  let hidden = 0;
  const cancel = policy.leaveFullScreenThenHide(window, { onHidden: () => hidden++, setTimer: timers.set, clearTimer: timers.clear });
  cancel();
  window.emit('leave-full-screen');
  timers.fire();
  assert.deepEqual(window.calls, ['full screen false']);
  assert.equal(hidden, 0);
});

test('a window destroyed during the transition is left alone', () => {
  const window = fakeWindow();
  const timers = fakeTimers();
  let hidden = 0;
  policy.leaveFullScreenThenHide(window, { onHidden: () => hidden++, setTimer: timers.set, clearTimer: timers.clear });
  window.destroyed = true;
  window.emit('leave-full-screen');
  assert.deepEqual(window.calls, ['full screen false']);
  assert.equal(hidden, 0);
});

test('a failed load of the app waits for it; a frame, a site or a replaced load does not', () => {
  assert.equal(policy.awayLoad({ code: -102, url: 'http://127.0.0.1:8765/app/', isMainFrame: true }), true);
  assert.equal(policy.awayLoad({ code: -3, url: 'http://127.0.0.1:8765/app/', isMainFrame: true }), false);
  assert.equal(policy.awayLoad({ code: -102, url: 'http://127.0.0.1:8765/app/', isMainFrame: false }), false);
  assert.equal(policy.awayLoad({ code: -105, url: 'https://example.com/', isMainFrame: true }), false);
});

test('every language says what the window does while the app is away', () => {
  for (const lang of ['en', 'ru']) assert.ok(policy.strings(lang).away);
});
