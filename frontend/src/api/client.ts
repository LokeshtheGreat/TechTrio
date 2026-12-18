import { ApiError } from './errors';
import type { ApiErrorPayload } from './types';

export const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || '/api/v1'
).replace(/\/$/, '');

let csrfTokenCache: string | null = null;
let csrfInflightPromise: Promise<string> | null = null;
let onUnauthorizedCallback: (() => void) | null = null;

export function setCsrfTokenCache(token: string | null): void {
  csrfTokenCache = token;
}

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  onUnauthorizedCallback = handler;
}

export async function ensureCsrfToken(forceRefresh = false): Promise<string> {
  if (csrfTokenCache && !forceRefresh) {
    return csrfTokenCache;
  }
  if (csrfInflightPromise && !forceRefresh) {
    return csrfInflightPromise;
  }
  csrfInflightPromise = (async () => {
    const res = await fetch(`${API_BASE_URL}/auth/csrf`, {
      method: 'GET',
      credentials: 'include',
    });
    const data = (await res.json().catch(() => ({}))) as { csrf_token?: string };
    if (!res.ok || !data.csrf_token) {
      throw new ApiError(res.status, {
        code: 'CSRF_FETCH_FAILED',
        message: 'Unable to verify your security session. Please refresh the page.',
      });
    }
    csrfTokenCache = data.csrf_token;
    return data.csrf_token;
  })();

  try {
    return await csrfInflightPromise;
  } finally {
    csrfInflightPromise = null;
  }
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'PUT' | 'DELETE';
  body?: unknown;
  query?: Record<string, string | number | boolean | undefined | null>;
  skipAuthRedirect?: boolean;
}

function buildUrl(
  path: string,
  query?: Record<string, string | number | boolean | undefined | null>,
): string {
  const cleanPath = path.startsWith('/') ? path : `/${path}`;
  const full = `${API_BASE_URL}${cleanPath}`;
  if (!query) return full;
  const params = new URLSearchParams();
  for (const [key, val] of Object.entries(query)) {
    if (val !== undefined && val !== null && val !== '') {
      params.set(key, String(val));
    }
  }
  const qs = params.toString();
  return qs ? `${full}?${qs}` : full;
}

async function parseErrorResponse(res: Response): Promise<ApiError> {
  const raw = await res.json().catch(() => null);
  if (raw && typeof raw === 'object' && 'error' in raw) {
    const errObj = (raw as { error: ApiErrorPayload }).error;
    return new ApiError(res.status, errObj);
  }
  return new ApiError(res.status, {
    code: res.status === 401 ? 'UNAUTHORIZED' : res.status === 403 ? 'FORBIDDEN' : 'HTTP_ERROR',
    message: 'Something went wrong while contacting EventSync. Please try again.',
  });
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method ?? 'GET';
  const url = buildUrl(path, options.query);
  const mutating = method !== 'GET';

  const execute = async (csrfToken?: string): Promise<Response> => {
    const headers: Record<string, string> = {};
    if (options.body !== undefined) {
      headers['Content-Type'] = 'application/json';
    }
    if (csrfToken) {
      headers['X-CSRF-Token'] = csrfToken;
    }
    return fetch(url, {
      method,
      credentials: 'include',
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    });
  };

  let token = mutating ? await ensureCsrfToken(false) : undefined;
  let res = await execute(token);

  if (mutating && res.status === 403) {
    const cloned = await res.clone().json().catch(() => null);
    const code = (cloned as { error?: { code?: string } } | null)?.error?.code;
    if (code === 'CSRF_INVALID') {
      token = await ensureCsrfToken(true);
      res = await execute(token);
    }
  }

  if (!res.ok) {
    const apiErr = await parseErrorResponse(res);
    if (res.status === 401 && !options.skipAuthRedirect && onUnauthorizedCallback) {
      onUnauthorizedCallback();
    }
    throw apiErr;
  }

  const data = (await res.json()) as T & { csrf_token?: string };
  if (data && typeof data === 'object' && 'csrf_token' in data && typeof data.csrf_token === 'string') {
    csrfTokenCache = data.csrf_token;
  }
  return data;
}
