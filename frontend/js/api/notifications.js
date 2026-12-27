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