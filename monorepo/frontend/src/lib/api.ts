/** Minimal typed client. Same-origin /api/v1/* so no CORS in dev (Vite proxies to :8000). */
const API_ROOT = '/api/v1';

export class ApiError extends Error {
  status: number;
  code: string;
  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function parseError(res: Response): Promise<ApiError> {
  try {
    const data = (await res.json()) as { error?: { code?: string; message?: string } };
    return new ApiError(res.status, data.error?.code ?? `http_${res.status}`, data.error?.message ?? res.statusText);
  } catch {
    return new ApiError(res.status, `http_${res.status}`, res.statusText);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_ROOT}${path}`, {
    method,
    headers: { 'Content-Type': 'application/json', 'X-API-Version': 'v1' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw await parseError(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  health: () => request<{ status: string; app_env: string; api_version: string }>('GET', '/health'),
  items: () => request<{ id: number; name: string; description: string }[]>('GET', '/items'),
  createItem: (name: string) =>
    request<{ id: number; name: string }>('POST', '/items', { name }),
};
