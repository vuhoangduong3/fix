import test from 'node:test';
import assert from 'node:assert/strict';
import { ApiError } from '../../js/api/client.js';
import {
  fetchUnreadCount,
  fetchNotifications,
  markAllNotificationsRead,
} from '../../js/api/notifications.js';
import { renderHeader } from '../../js/components/header.js';
import { saveAuth, clearAuth, getToken } from '../../js/utils/storage.js';

function makeValidToken(userId = 7) {
  const header = btoa(JSON.stringify({ alg: 'HS256', typ: 'JWT' }));
  const payload = btoa(JSON.stringify({ sub: userId, exp: Math.floor(Date.now() / 1000) + 3600 }));
  return `${header}.${payload}.sig`;
}

function createFakeDom(pathname = '/index.html') {
  const docListeners = new Map();
  const winListeners = new Map();
  const intervals = new Map();
  let nextIntervalId = 1;
  const replacedUrls = [];

  class FakeElement {
    constructor(tag) {
      this.tagName = tag.toUpperCase();
      this.attrs = {};
      this.children = [];
      this.listeners = new Map();
      this.style = {};
      this.className = '';
      this.textContent = '';
      this.disabled = false;
      this.parentNode = null;
    }
    setAttribute(k, v) {
      this.attrs[k] = String(v);
      if (k === 'class') this.className = String(v);
    }
    getAttribute(k) {
      return this.attrs[k] ?? null;
    }
    append(...nodes) {
      for (const n of nodes) {
        if (n && typeof n === 'object') {
          n.parentNode = this;
          this.children.push(n);
        }
      }
    }
    replaceChildren(...nodes) {
      this.children = [];
      this.append(...nodes);
    }
    remove() {
      if (!this.parentNode) return;
      const idx = this.parentNode.children.indexOf(this);
      if (idx >= 0) this.parentNode.children.splice(idx, 1);
      this.parentNode = null;
    }
    contains(target) {
      if (target === this) return true;
      return this.children.some((c) => c.contains(target));
    }
    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(fn);
    }
    async trigger(type, event = {}) {
      const evt = { stopPropagation() {}, preventDefault() {}, target: this, ...event };
      for (const fn of this.listeners.get(type) || []) {
        await fn(evt);
      }
    }
    querySelector(selector) {
      return this.querySelectorAll(selector)[0] || null;
    }
    querySelectorAll(selector) {
      const results = [];
      const match = (node) => {
        if (selector.startsWith('.')) {
          const cls = selector.slice(1);
          return (node.className || '').split(/\s+/).includes(cls);
        }
        return node.tagName.toLowerCase() === selector.toLowerCase();
      };
      const walk = (node) => {
        for (const child of node.children) {
          if (match(child)) results.push(child);
          walk(child);
        }
      };
      walk(this);
      return results;
    }
  }

  const storageMap = new Map();
  const fakeLocalStorage = {
    getItem: (k) => storageMap.get(k) ?? null,
    setItem: (k, v) => storageMap.set(k, String(v)),
    removeItem: (k) => storageMap.delete(k),
  };

  const fakeDocument = {
    createElement: (tag) => new FakeElement(tag),
    getElementById: () => null,
    addEventListener: (type, fn) => {
      if (!docListeners.has(type)) docListeners.set(type, new Set());
      docListeners.get(type).add(fn);
    },
    removeEventListener: (type, fn) => {
      docListeners.get(type)?.delete(fn);
    },
  };

  const fakeWindow = {
    location: {
      pathname,
      search: '',
      href: pathname,
      replace: (url) => replacedUrls.push(url),
      assign: (url) => replacedUrls.push(url),
    },
    addEventListener: (type, fn) => {
      if (!winListeners.has(type)) winListeners.set(type, new Set());
      winListeners.get(type).add(fn);
    },
    dispatchEvent: (ev) => {
      for (const fn of winListeners.get(ev.type) || []) fn(ev);
    },
  };

  const fakeSetInterval = (fn, ms) => {
    const id = nextIntervalId++;
    intervals.set(id, { fn, ms });
    return id;
  };
  const fakeClearInterval = (id) => {
    intervals.delete(id);
  };

  return {
    FakeElement,
    fakeLocalStorage,
    fakeDocument,
    fakeWindow,
    fakeSetInterval,
    fakeClearInterval,
    docListeners,
    intervals,
    replacedUrls,
  };
}

function installEnv(env, fetchImpl) {
  const prev = {
    localStorage: Object.getOwnPropertyDescriptor(globalThis, 'localStorage'),
    document: Object.getOwnPropertyDescriptor(globalThis, 'document'),
    window: Object.getOwnPropertyDescriptor(globalThis, 'window'),
    fetch: globalThis.fetch,
    setInterval: globalThis.setInterval,
    clearInterval: globalThis.clearInterval,
  };
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: env.fakeLocalStorage });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: env.fakeDocument });
  Object.defineProperty(globalThis, 'window', { configurable: true, value: env.fakeWindow });
  globalThis.fetch = fetchImpl;
  globalThis.setInterval = env.fakeSetInterval;
  globalThis.clearInterval = env.fakeClearInterval;

  return () => {
    for (const key of ['localStorage', 'document', 'window']) {
      if (prev[key]) Object.defineProperty(globalThis, key, prev[key]);
      else delete globalThis[key];
    }
    globalThis.fetch = prev.fetch;
    globalThis.setInterval = prev.setInterval;
    globalThis.clearInterval = prev.clearInterval;
  };
}

test('R11: fetchUnreadCount without token throws ApiError(401) without calling fetch or redirecting', async () => {
  const env = createFakeDom('/index.html');
  let fetchCalled = 0;
  const restore = installEnv(env, async () => {
    fetchCalled += 1;
    return new Response(JSON.stringify({ message: 'Unauthorized' }), { status: 401 });
  });
  try {
    clearAuth();
    await assert.rejects(
      () => fetchUnreadCount(),
      (err) => err instanceof ApiError && err.status === 401,
    );
    assert.equal(fetchCalled, 0, 'Should not call fetch when no token exists');
    assert.equal(env.replacedUrls.length, 0, 'Should not redirect when guest has no token');
  } finally {
    restore();
  }
});

test('R11: GET notifications uses Facade client (no Content-Type header) and network error yields ApiError(0)', async () => {
  const env = createFakeDom('/pages/profile.html');
  const seenCalls = [];
  let mode = 'ok';
  const restore = installEnv(env, async (url, opts) => {
    seenCalls.push({ url, opts });
    if (mode === 'neterr') throw new TypeError('Failed to fetch');
    return new Response(JSON.stringify({ data: [], unreadCount: 0 }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  });
  try {
    saveAuth(makeValidToken(), { id: 7, fullName: 'Tester' });
    await fetchNotifications({ page: 1, limit: 12 });
    assert.equal(seenCalls.length, 1);
    assert.equal(seenCalls[0].opts.headers['Content-Type'], undefined, 'GET must not send Content-Type: application/json');
    assert.equal(seenCalls[0].opts.headers.Accept, 'application/json');

    mode = 'neterr';
    await assert.rejects(
      () => fetchUnreadCount(),
      (err) => err instanceof ApiError && err.status === 0 && /Không kết nối được máy chủ/.test(err.message),
    );
  } finally {
    restore();
  }
});

test('R11: 401 on public homepage clears auth without kicking user to login; 401 on protected page redirects', async () => {
  // 1) Public homepage: must NOT redirect
  const pubEnv = createFakeDom('/index.html');
  const restorePub = installEnv(pubEnv, async () =>
    new Response(JSON.stringify({ message: 'Phiên đăng nhập hết hạn' }), {
      status: 401,
      headers: { 'Content-Type': 'application/json' },
    }),
  );
  try {
    saveAuth(makeValidToken(), { id: 7, fullName: 'Tester' });
    await assert.rejects(() => fetchUnreadCount(), (err) => err instanceof ApiError && err.status === 401);
    assert.equal(getToken(), null, 'Expired token must be cleared');
    assert.equal(pubEnv.replacedUrls.length, 0, 'Public homepage must NOT force redirect to login on 401');
  } finally {
    restorePub();
  }

  // 2) Protected page (/pages/profile.html): MUST redirect with ?expired=1&next=...
  const privEnv = createFakeDom('/pages/profile.html');
  const restorePriv = installEnv(privEnv, async () =>
    new Response(JSON.stringify({ message: 'Phiên đăng nhập hết hạn' }), {
      status: 401,
      headers: { 'Content-Type': 'application/json' },
    }),
  );
  try {
    saveAuth(makeValidToken(), { id: 7, fullName: 'Tester' });
    await assert.rejects(() => fetchUnreadCount(), (err) => err instanceof ApiError && err.status === 401);
    assert.equal(privEnv.replacedUrls.length, 1);
    assert.match(privEnv.replacedUrls[0], /login\.html\?expired=1&next=/);
  } finally {
    restorePriv();
  }
});

test('R12 + R9: renderHeader clears pollTimer on logout, avoids click-listener leak, and supports loading >12 notifications', async () => {
  const env = createFakeDom('/pages/my-posts.html');
  const makeItems = (start, count) =>
    Array.from({ length: count }, (_, idx) => ({
      id: start + idx,
      type: 'request_received',
      message: `Thông báo số ${start + idx}`,
      isRead: false,
      createdAt: new Date().toISOString(),
    }));

  const restore = installEnv(env, async (url) => {
    if (url.includes('/unread-count')) {
      return new Response(JSON.stringify({ unreadCount: 15 }), { status: 200 });
    }
    if (url.includes('/reviews/pending')) {
      return new Response(JSON.stringify({ data: [], pagination: { page: 1, limit: 1, total: 0, totalPages: 0 } }), { status: 200 });
    }
    if (url.includes('page=1')) {
      return new Response(
        JSON.stringify({
          data: makeItems(1, 12),
          unreadCount: 15,
          pagination: { page: 1, limit: 12, total: 15, totalPages: 2 },
        }),
        { status: 200 },
      );
    }
    if (url.includes('page=2')) {
      return new Response(
        JSON.stringify({
          data: makeItems(13, 3),
          unreadCount: 15,
          pagination: { page: 2, limit: 12, total: 15, totalPages: 2 },
        }),
        { status: 200 },
      );
    }
    return new Response(JSON.stringify({}), { status: 200 });
  });

  try {
    const header = new env.FakeElement('header');
    saveAuth(makeValidToken(), { id: 7, fullName: 'Tester' });

    // Re-render header twice while logged in -> must NOT accumulate document click listeners
    renderHeader(header);
    renderHeader(header);
    assert.equal(env.intervals.size, 1, 'Only 1 active poll interval');
    assert.equal(env.docListeners.get('click')?.size ?? 0, 1, 'Must not leak document click listeners across re-renders');

    // Open bell dropdown -> page 1 shows 12 items + "Xem thêm thông báo cũ" button
    const bellBtn = header.querySelector('.notif-bell-btn');
    assert.ok(bellBtn, 'Bell button rendered');
    await bellBtn.trigger('click');

    const loadMoreBtn = header.querySelector('.notif-load-more-btn');
    assert.ok(loadMoreBtn, 'Pagination button "Xem thêm thông báo cũ" must render when totalPages > 1');
    await loadMoreBtn.trigger('click');

    const items = header.querySelectorAll('.notif-item');
    assert.equal(items.length, 15, 'Should load all 15 notifications across page 1 + page 2');
    assert.equal(header.querySelector('.notif-load-more-btn'), null, 'Load-more button hides on final page');

    // Log out and re-render header -> pollTimer AND document click listener must be cleaned up
    clearAuth();
    renderHeader(header);
    assert.equal(env.intervals.size, 0, 'pollTimer must be cleared when rendering logged-out header');
    assert.equal(env.docListeners.get('click')?.size ?? 0, 0, 'document click listener must be removed on logged-out render');
  } finally {
    restore();
  }
});
