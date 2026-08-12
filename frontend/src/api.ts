// Thin fetch wrapper for the Yoru 创作执行台 backend.
//
// The backend uses cookie-based sessions with a rotating CSRF token:
//   1. GET  /api/auth/login-csrf     — signs a login-csrf cookie and returns the token to embed in the body.
//   2. POST /api/auth/login          — body { password, csrf } → returns { csrf_token } for the session.
//   3. GET  /api/auth/me             — refreshes the session csrf_token (or 401 if unauthenticated).
//   4. Any non-GET request must send X-CSRF-Token: <session csrf_token>.
//
// The session csrf_token lives in a module-level variable and is injected automatically. All requests use
// `credentials: "include"` so cookies flow.

export class ApiError extends Error {
  status: number;
  detail: string;
  responseDetail: unknown;
  constructor(status: number, detail: string, message: string, responseDetail?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
    this.responseDetail = responseDetail;
  }
}

let sessionCsrfToken: string | null = null;
let loginCsrfToken: string | null = null;

export function getSessionCsrfToken(): string | null {
  return sessionCsrfToken;
}

function setSessionCsrfToken(token: string | null): void {
  sessionCsrfToken = token;
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  // Multipart uploads: the browser sets Content-Type itself (with the
  // boundary), so we must NOT set the header when form is present.
  form?: FormData;
}

async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const method = opts.method ?? 'GET';
  const headers: Record<string, string> = {};
  const init: RequestInit = { method, credentials: 'include' };

  if (opts.form !== undefined) {
    init.body = opts.form;
  } else if (opts.body !== undefined) {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opts.body);
  }
  if (method !== 'GET' && method !== 'HEAD' && sessionCsrfToken) {
    headers['X-CSRF-Token'] = sessionCsrfToken;
  }
  init.headers = headers;

  let response: Response;
  try {
    response = await fetch(path, init);
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    throw new ApiError(0, message, `${method} ${path} 网络请求失败`);
  }

  const text = await response.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }

  if (!response.ok) {
    let detail = '';
    let responseDetail: unknown;
    if (data && typeof data === 'object') {
      const obj = data as Record<string, unknown>;
      responseDetail = obj.detail;
      if (typeof obj.detail === 'string') detail = obj.detail;
      else if (obj.detail && typeof obj.detail === 'object') {
        const nested = obj.detail as Record<string, unknown>;
        if (typeof nested.message === 'string') detail = nested.message;
      }
      else if (typeof obj.message === 'string') detail = obj.message;
    } else if (typeof data === 'string') {
      detail = data;
    }
    throw new ApiError(
      response.status,
      detail,
      `${method} ${path} → ${response.status}`,
      responseDetail,
    );
  }

  return data as T;
}

export function apiGet<T>(path: string): Promise<T> {
  return request<T>(path);
}

export function apiPost<T>(path: string, body?: unknown): Promise<T> {
  return request<T>(path, { method: 'POST', body });
}

export function apiPatch<T>(path: string, body?: unknown): Promise<T> {
  return request<T>(path, { method: 'PATCH', body });
}

// Multipart POST (file uploads). Same CSRF header as any non-GET request;
// Content-Type is left to the browser so the boundary comes along.
export function apiUpload<T>(path: string, form: FormData): Promise<T> {
  return request<T>(path, { method: 'POST', form });
}

export interface HealthResponse {
  status: string;
  version: string;
}

export interface MeResponse {
  authenticated: boolean;
  username: string;
  csrf_token: string;
}

interface LoginCsrfResponse {
  csrf: string;
}

export interface LoginResponse {
  ok: boolean;
  csrf_token: string;
  expires_at: string;
}

export function fetchHealth(): Promise<HealthResponse> {
  return apiGet<HealthResponse>('/health');
}

export async function fetchMe(): Promise<MeResponse | null> {
  try {
    const me = await apiGet<MeResponse>('/api/auth/me');
    setSessionCsrfToken(me.csrf_token);
    return me;
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) {
      setSessionCsrfToken(null);
      return null;
    }
    throw err;
  }
}

// Fetches a fresh login-csrf token from the backend and caches it in memory. The backend also sets a
// signed cookie that must match the token echoed in the login body.
export async function fetchLoginCsrf(): Promise<string> {
  const { csrf } = await apiGet<LoginCsrfResponse>('/api/auth/login-csrf');
  loginCsrfToken = csrf;
  return csrf;
}

// One CSRF-expired retry: if the cached token is stale (403), pull a fresh one and try once more.
export async function login(password: string): Promise<LoginResponse> {
  if (loginCsrfToken === null) {
    await fetchLoginCsrf();
  }
  const attempt = async (): Promise<LoginResponse> => {
    const resp = await apiPost<LoginResponse>('/api/auth/login', {
      password,
      csrf: loginCsrfToken,
    });
    loginCsrfToken = null;
    setSessionCsrfToken(resp.csrf_token);
    return resp;
  };
  try {
    return await attempt();
  } catch (err) {
    if (err instanceof ApiError && err.status === 403) {
      loginCsrfToken = null;
      await fetchLoginCsrf();
      return await attempt();
    }
    throw err;
  }
}

export async function logout(): Promise<void> {
  try {
    await apiPost<unknown>('/api/auth/logout');
  } finally {
    setSessionCsrfToken(null);
  }
}
