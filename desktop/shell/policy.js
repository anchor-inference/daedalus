'use strict';

// The decisions the shell makes, kept apart from Electron so that they are tested on their own
// (test/policy.test.js): which addresses stay in the window, what a line from the launcher means,
// where a window may reopen, what closing it does, and when the Linux sandbox cannot work.

const path = require('node:path');
const { fileURLToPath } = require('node:url');

const loopback = new Set(['127.0.0.1', 'localhost', '[::1]']);

// isInternal: the launcher's pages and the app, which are on loopback and nowhere else.
function isInternal(raw) {
  try {
    const url = new URL(raw);
    return (url.protocol === 'http:' || url.protocol === 'https:') && loopback.has(url.hostname);
  } catch {
    return false;
  }
}

// awayLoad: whether a failed load is the app being away, which the window waits out on the starting
// page. Only the main frame of an address on loopback: a frame inside the app, or a site, fails as
// itself. ERR_ABORTED (-3) is a load a newer one replaced, not a failure.
function awayLoad({ code, url, isMainFrame }) {
  return Boolean(isMainFrame) && code !== -3 && isInternal(url);
}

// isOwnFile: the shell's own pages (starting, message), and nothing else on the disk.
function isOwnFile(raw, dir) {
  try {
    const url = new URL(raw);
    if (url.protocol !== 'file:') return false;
    const file = path.resolve(fileURLToPath(url));
    const pages = path.resolve(dir, 'pages') + path.sep;
    return file.startsWith(pages);
  } catch {
    return false;
  }
}

// isExternal: what may be handed to the system — a web page or a mail address. A file:, a
// javascript: or a custom scheme a page tries to open is not followed anywhere.
function isExternal(raw) {
  try {
    const url = new URL(raw);
    return url.protocol === 'https:' || url.protocol === 'http:' || url.protocol === 'mailto:';
  } catch {
    return false;
  }
}

// revealAction decides what the window does when the app asks to show a path in the file manager:
// a folder is opened, a file is shown selected in its folder, and nothing else happens. A file is
// never handed to openPath, which would run it with its default application — the request comes
// from a page, and the host's confinement is the only check a page's word has been through. The
// path must be absolute and must exist; `stat` is fs.statSync, passed in so the decision is tested
// without a disk.
function revealAction(file, stat) {
  if (typeof file !== 'string' || !file || file.includes('\0') || !path.isAbsolute(file)) return null;
  let info;
  try {
    info = stat(file);
  } catch {
    return null;
  }
  if (info.isDirectory()) return 'open';
  if (info.isFile()) return 'show';
  return null;
}

function linkFrom(argv) {
  return (argv || []).find((arg) => typeof arg === 'string' && arg.toLowerCase().startsWith('daedalus://')) || null;
}

// parseEvent reads one line of the launcher's protocol. Anything that is not an event — a line a
// library printed to the wrong stream — is ignored, not shown.
function parseEvent(line) {
  try {
    const event = JSON.parse(line);
    return event && typeof event === 'object' && typeof event.event === 'string' ? event : null;
  } catch {
    return null;
  }
}

const defaultBounds = { width: 1180, height: 820 };

// restoreBounds puts the window back where it was, when that is still on a screen: a window saved on
// a monitor that has since been unplugged would open off every screen there is.
function restoreBounds(saved, workAreas) {
  const bounds = saved && saved.bounds;
  if (!bounds || ![bounds.x, bounds.y, bounds.width, bounds.height].every(Number.isFinite)) {
    return { bounds: { ...defaultBounds }, maximized: false };
  }
  const width = Math.max(480, Math.min(bounds.width, 8000));
  const height = Math.max(400, Math.min(bounds.height, 8000));
  const visible = (workAreas || []).some((area) => {
    const overlapX = Math.min(bounds.x + width, area.x + area.width) - Math.max(bounds.x, area.x);
    const overlapY = Math.min(bounds.y + height, area.y + area.height) - Math.max(bounds.y, area.y);
    return overlapX >= 120 && overlapY >= 80;
  });
  if (!visible) return { bounds: { width, height }, maximized: Boolean(saved.maximized) };
  return { bounds: { x: bounds.x, y: bounds.y, width, height }, maximized: Boolean(saved.maximized) };
}

// closeAction decides what closing the main window does: 'close' when it really closes, 'hide' when
// the application stays running in the background, and on a Mac, when the window is in full screen, the full screen
// it must leave first. Hiding a window that is in native full screen on macOS hides the window and
// keeps its Space: the operator was left looking at a black full-screen Space that nothing would
// close. So the window leaves full screen ('leave-full-screen', which is animated and ends with an
// event) and is hidden after that. Simple full screen has no Space of its own and is left at once
// ('leave-simple-full-screen'), so the window comes back as a window. Elsewhere a hidden full-screen
// window leaves nothing behind and is hidden as it is.
function closeAction({ platform, keep, fullScreen, simpleFullScreen }) {
  if (!keep) return 'close';
  if (platform !== 'darwin') return 'hide';
  if (fullScreen) return 'leave-full-screen';
  if (simpleFullScreen) return 'leave-simple-full-screen';
  return 'hide';
}

// windowStateToSave is what window.json gets. In full screen the window's own idea of its normal
// bounds cannot be trusted on a Mac — the window is the size of the screen, and a window that opened
// at that size would cover the screen without being in full screen — so the last bounds seen while
// the window was an ordinary window are kept instead, with whether it was maximized then. Without
// any, nothing is saved and the file keeps what it had.
function windowStateToSave({ fullScreen, normalBounds, maximized, lastNormal }) {
  if (fullScreen) return lastNormal ? { bounds: { ...lastNormal.bounds }, maximized: Boolean(lastNormal.maximized) } : null;
  return { bounds: { ...normalBounds }, maximized: Boolean(maximized) };
}

// leaveFullScreenThenHide takes a window out of native full screen and hides it once it is out,
// and returns what calls that off. 'leave-full-screen' is the end of the animation; a window hidden
// before it keeps its Space, which is the black screen closeAction exists to avoid. The timer is for
// a transition that never reports its end (the system refused it, the Space went away under it): the
// window is hidden anyway rather than left on screen after a close. onHidden runs only when the
// window was hidden, never after the call is off or on a window already destroyed.
function leaveFullScreenThenHide(window, { onHidden, timeoutMs = 2000, setTimer = setTimeout, clearTimer = clearTimeout } = {}) {
  let done = false;
  let timer = null;
  const stop = () => {
    done = true;
    clearTimer(timer);
    window.removeListener('leave-full-screen', finish);
  };
  function finish() {
    if (done) return;
    stop();
    if (window.isDestroyed()) return;
    window.hide();
    if (onHidden) onHidden();
  }
  timer = setTimer(finish, timeoutMs);
  window.once('leave-full-screen', finish);
  window.setFullScreen(false);
  return stop;
}

// sandboxUnavailable says that Chromium's sandbox cannot start on this Linux machine: unprivileged
// user namespaces are forbidden (Ubuntu 24.04 does it through AppArmor) and the setuid helper it
// would fall back to is not there — an AppImage cannot carry one, and a folder unpacked by hand has
// it without the setuid bit. The .deb keeps the sandbox: it installs an AppArmor profile that allows
// the namespaces where they are restricted, and the setuid helper where there are none.
function sandboxUnavailable(env, readFirstLine, helperIsSetuid, execPath) {
  // The .deb's own AppArmor profile gives the application under /opt the namespaces it needs.
  if (!env.APPIMAGE && String(execPath || '').startsWith('/opt/')) return false;
  const restricted =
    readFirstLine('/proc/sys/kernel/apparmor_restrict_unprivileged_userns') === '1' ||
    readFirstLine('/proc/sys/kernel/unprivileged_userns_clone') === '0' ||
    readFirstLine('/proc/sys/user/max_user_namespaces') === '0';
  if (!restricted) return false;
  if (env.APPIMAGE) return true;
  return !(helperIsSetuid && helperIsSetuid());
}

const dictionary = {
  en: {
    starting: 'Starting Daedalus…',
    away: 'Daedalus is restarting; the window comes back by itself…',
    fatalTitle: 'Daedalus could not start',
    engineMissing: 'The part of Daedalus that runs it is missing from the installation; install Daedalus again.',
    engineExited: 'The part of Daedalus that runs it stopped unexpectedly. Its log says why.',
    openLog: 'Show the log',
    retry: 'Try again',
    upgrading: 'Installing the new version of Daedalus. It opens again by itself when it is done — usually within a few minutes.',
    view: 'View',
    trayOpen: 'Open Daedalus',
    trayQuickChat: 'Quick Chat',
    trayAppshot: 'Appshot',
    trayRegion: 'Appshot of an area',
    trayVoice: 'Dictate to Quick Chat',
    trayQuickDrop: 'Quick Drop into Atlas',
    regionHint: 'Drag to select an area · Esc cancels',
    trayPause: 'Pause the companion',
    trayResume: 'Resume the companion',
    trayQuit: 'Quit Daedalus',
    trayIdle: 'Nothing running',
    trayRunning: 'Agents running: {n}',
    trayWaiting: 'Waiting for you: {n}',
    trayControlling: 'The agent is controlling the computer',
    trayStopAgent: 'Stop the agent',
    computerNote: 'Daedalus is controlling the computer — {chord} to stop',
    computerNoteTray: 'Daedalus is controlling the computer — Stop is in the tray',
    computerPaused: 'Daedalus is paused while you use the computer — {chord} to stop',
    computerPausedTray: 'Daedalus is paused while you use the computer',
  },
  ru: {
    starting: 'Daedalus запускается…',
    away: 'Daedalus перезапускается; окно вернётся само…',
    fatalTitle: 'Daedalus не смог запуститься',
    engineMissing: 'В установке нет части Daedalus, которая его запускает; установите Daedalus заново.',
    engineExited: 'Часть Daedalus, которая его запускает, неожиданно остановилась. Причина — в её журнале.',
    openLog: 'Показать журнал',
    retry: 'Попробовать снова',
    upgrading: 'Ставится новая версия Daedalus. Когда всё будет готово, он откроется сам — обычно в течение нескольких минут.',
    view: 'Вид',
    trayOpen: 'Открыть Daedalus',
    trayQuickChat: 'Быстрый чат',
    trayAppshot: 'Снимок экрана',
    trayRegion: 'Снимок области',
    trayVoice: 'Диктовка в быстрый чат',
    trayQuickDrop: 'Быстрый дроп в Атлас',
    regionHint: 'Выделите область мышью · Esc — отмена',
    trayPause: 'Приостановить компаньона',
    trayResume: 'Возобновить компаньона',
    trayQuit: 'Выйти из Daedalus',
    trayIdle: 'Ничего не выполняется',
    trayRunning: 'Агентов в работе: {n}',
    trayWaiting: 'Ждут вашего ответа: {n}',
    trayControlling: 'Агент управляет компьютером',
    trayStopAgent: 'Остановить агента',
    computerNote: 'Daedalus управляет компьютером — {chord}, чтобы остановить',
    computerNoteTray: 'Daedalus управляет компьютером — остановить можно в трее',
    computerPaused: 'Daedalus на паузе, пока вы пользуетесь компьютером — {chord}, чтобы остановить',
    computerPausedTray: 'Daedalus на паузе, пока вы пользуетесь компьютером',
  },
};

function strings(locale) {
  return String(locale || '').toLowerCase().startsWith('ru') ? dictionary.ru : dictionary.en;
}

module.exports = { awayLoad, isInternal, isOwnFile, isExternal, revealAction, linkFrom, parseEvent, restoreBounds, closeAction, leaveFullScreenThenHide, windowStateToSave, sandboxUnavailable, strings, dictionary };
