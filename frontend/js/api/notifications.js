// === [DR11-FIX START] Đi qua Facade client.js + không ép redirect login ở trang công khai ===
// (Để demo lỗi gốc: xóa khối [DR11-FIX] này và bỏ comment khối [DR11-OLD-BUGGY] bên dưới)
import { ROUTES } from '../config.js';
import { request as apiRequest, ApiError } from './client.js';
import { getToken } from '../utils/storage.js';
import { redirectToLoginExpired } from '../utils/auth-guard.js';

function isPublicPage(pathname = '') {
  if (!pathname || pathname === '/') return true;
  if (
    pathname === ROUTES.home
    || pathname === ROUTES.userProfile
    || pathname === ROUTES.login
    || pathname === ROUTES.register
  ) {
    return true;
  }
  return /\/(?:index|pages\/(?:user|login|register))\.html$/.test(pathname);
}

async function request(path, options = {}) {
  const hadToken = Boolean(getToken());
  try {
    return await apiRequest(path, { ...options, auth: true });
  } catch (err) {
    // Chỉ chuyển về trang đăng nhập khi phiên thật sự hết hạn ở trang cần đăng nhập;
    // trên trang công khai (index.html, user.html) chỉ xóa phiên (client.js đã clearAuth) để giữ trạng thái khách.
    if (
      hadToken
      && err instanceof ApiError
      && err.status === 401
      && typeof window !== 'undefined'
      && window.location
      && !isPublicPage(window.location.pathname)
    ) {
      redirectToLoginExpired();
    }
    throw err;
  }
}
// === [DR11-FIX END] ===

/* === [DR11-OLD-BUGGY] (Bỏ comment khối này sau khi xóa khối [DR11-FIX] ở trên để demo lỗi gốc) ===
import { API_BASE } from '../config.js';
import { getToken } from '../utils/storage.js';
import { redirectToLoginExpired, isLockedError, redirectToLoginLocked } from '../utils/auth-guard.js';

async function request(path, options = {}) {
  const token = getToken();
  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(options.headers || {}),
    },
  });

  if (res.status === 401 || res.status === 403) {
    const data = await res.json().catch(() => ({}));
    if (res.status === 401) redirectToLoginExpired();
    else if (isLockedError(res.status, data?.message)) redirectToLoginLocked();
    throw new Error(data?.message || 'Không có quyền truy cập');
  }

  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error(data?.message || 'Có lỗi xảy ra');
  }
  return res.json();
}
=== [DR11-OLD-BUGGY END] === */

export function fetchUnreadCount() {
  return request('/users/me/notifications/unread-count');
}

export function fetchNotifications({ isRead = null, page = 1, limit = 12 } = {}) {
  const params = new URLSearchParams({ page: String(page), limit: String(limit) });
  if (isRead !== null) params.set('isRead', String(isRead));
  return request(`/users/me/notifications?${params.toString()}`);
}

export function markNotificationRead(id) {
  return request(`/notifications/${id}/read`, { method: 'PATCH' });
}

export function markAllNotificationsRead() {
  return request('/notifications/read-all', { method: 'PATCH' });
}