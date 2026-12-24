import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, api, UNAUTHORIZED_EVENT } from './api';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function stubFetch(impl: (input: RequestInfo | URL, init?: RequestInit) => Response | Promise<Response>) {
  const fn = vi.fn(impl);
  vi.stubGlobal('fetch', fn);
  return fn;
}

beforeEach(() => {
  vi.unstubAllGlobals();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('api client error handling', () => {
  it('throws ApiError with the detail message on 4xx', async () => {
    stubFetch(() => jsonResponse({ detail: 'Invalid credentials' }, 401));
    const err = await api.login('u', 'p').catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(401);
    expect((err as ApiError).message).toBe('Invalid credentials');
  });

  it('dispatches a global unauthorized event on 401', async () => {
    stubFetch(() => jsonResponse({ detail: 'no session' }, 401));
    const handler = vi.fn();
    window.addEventListener(UNAUTHORIZED_EVENT, handler);
    await api.me().catch(() => undefined);
    window.removeEventListener(UNAUTHORIZED_EVENT, handler);
    expect(handler).toHaveBeenCalledTimes(1);
  });

  it('falls back to a status message for non-JSON error bodies', async () => {
    stubFetch(() => new Response('Internal Server Error', { status: 500 }));
    const err = await api.listPrinters().catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(500);
    expect((err as ApiError).message).toContain('500');
  });

  it('surfaces network failures as ApiError with status 0', async () => {
    stubFetch(() => Promise.reject(new TypeError('Failed to fetch')));
    const err = await api.listPrinters().catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(0);
    expect((err as ApiError).message).toMatch(/network error/i);
  });

  it('returns parsed JSON on success', async () => {
    const printers = [{ id: 'p1', name: 'Printer 1' }];
    stubFetch(() => jsonResponse(printers));
    await expect(api.listPrinters()).resolves.toEqual(printers);
  });
});

describe('api client request building', () => {
  it('builds query strings from filters', async () => {
    const fetchMock = stubFetch(() => jsonResponse([]));
    await api.listJobs({ printerId: 'p1', status: 'failed', limit: 50 });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const url = fetchMock.mock.calls[0]?.[0] as string;
    expect(url).toBe('/api/jobs?printerId=p1&status=failed&limit=50');
  });

  it('omits empty filters from query strings', async () => {
    const fetchMock = stubFetch(() => jsonResponse([]));
    await api.listFailures({ printerId: '', limit: undefined });
    const url = fetchMock.mock.calls[0]?.[0] as string;
    expect(url).toBe('/api/failures');
  });

  it('sends DELETE bodies as JSON', async () => {
    const fetchMock = stubFetch(() => jsonResponse({ ok: true }));
    await api.deleteFiles('p1', ['a.gcode']);
    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(init.method).toBe('DELETE');
    expect(init.body).toBe(JSON.stringify({ paths: ['a.gcode'] }));
  });

  it('URL-encodes printer ids in paths', async () => {
    const fetchMock = stubFetch(() => jsonResponse({ ok: true }));
    await api.getPrinter('weird id/with spaces');
    const url = fetchMock.mock.calls[0]?.[0] as string;
    expect(url).toBe('/api/printers/weird%20id%2Fwith%20spaces');
  });

  it('does not set Content-Type for FormData uploads', async () => {
    const fetchMock = stubFetch(() => jsonResponse({ ok: true, name: 'f', size: 1 }));
    const file = new File(['x'], 'f.gcode');
    await api.uploadFile('p1', file);
    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(init.body).toBeInstanceOf(FormData);
    const headers = init.headers as Record<string, string>;
    expect(headers['Content-Type']).toBeUndefined();
  });

  it('sends AI test form values as a JSON body', async () => {
    const fetchMock = stubFetch(() => jsonResponse({ ok: true }));
    await api.testAISettings({ endpoint: 'http://ai.test/v1', model: 'm1' });
    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(init.method).toBe('POST');
    expect(init.body).toBe(JSON.stringify({ endpoint: 'http://ai.test/v1', model: 'm1' }));
  });

  it('sends an empty JSON body for testAISettings() with no arguments', async () => {
    const fetchMock = stubFetch(() => jsonResponse({ ok: true }));
    await api.testAISettings();
    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(init.body).toBe('{}');
  });
});
