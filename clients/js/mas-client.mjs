/**
 * Клиент API v2 MAS для Node.js 18+ и браузера (API-13). Без зависимостей.
 *
 *   import { MasClient } from './mas-client.mjs';
 *   const mas = new MasClient({ baseUrl: 'http://127.0.0.1:8765', key: 'mas_...' });
 *   const { recording } = await mas.upload(new Blob([wav]), { source: 'api', filename: 'a.wav' });
 *   const done = await mas.wait(recording.id);
 *   console.log(await mas.transcript(done.id, 'txt'));
 *
 * Справочник — docs/API-V2.md.
 */

export class MasError extends Error {
  constructor(status, code, detail, retryAfter = null) {
    super(`${status} ${code}: ${detail}`);
    this.status = status;
    this.code = code;
    this.detail = detail;
    this.retryAfter = retryAfter;
  }
}

export class MasClient {
  /** @param {{baseUrl?: string, key: string, retries?: number, timeoutMs?: number}} options */
  constructor({ baseUrl = 'http://127.0.0.1:8765', key, retries = 3, timeoutMs = 60000 } = {}) {
    this.baseUrl = baseUrl.replace(/\/$/, '');
    this.key = key;
    this.retries = retries;
    this.timeoutMs = timeoutMs;
  }

  async request(method, path, { query, body, headers = {}, raw = false } = {}) {
    const url = new URL(this.baseUrl + path);
    for (const [name, value] of Object.entries(query || {})) {
      if (value !== undefined && value !== null) url.searchParams.set(name, String(value));
    }
    for (let attempt = 0; ; attempt += 1) {
      let response;
      try {
        response = await fetch(url, {
          method,
          body,
          headers: { Authorization: `Bearer ${this.key}`, ...headers },
          signal: AbortSignal.timeout(this.timeoutMs),
        });
      } catch (error) {
        if (attempt < this.retries) {
          await sleep(Math.min(2 ** attempt, 10) * 1000);
          continue;
        }
        throw new MasError(0, 'network', error.message);
      }
      if (response.ok) {
        if (raw) return response.text();
        const text = await response.text();
        return text ? JSON.parse(text) : null;
      }
      const retryAfter = Number(response.headers.get('Retry-After')) || null;
      if (attempt < this.retries && (response.status === 429 || response.status >= 500)) {
        await sleep((retryAfter || Math.min(2 ** attempt, 10)) * 1000);
        continue;
      }
      let problem = {};
      try {
        problem = await response.json();
      } catch {
        problem = { code: 'error', detail: response.statusText };
      }
      throw new MasError(response.status, problem.code || 'error', problem.detail, retryAfter);
    }
  }

  json(method, path, data, headers = {}) {
    return this.request(method, path, { body: JSON.stringify(data ?? {}), headers: { 'Content-Type': 'application/json', ...headers } });
  }

  health() { return this.request('GET', '/api/v2/health'); }

  /** @param {Blob} file  @param {Record<string, any> & {filename?: string, channel?: string, idempotencyKey?: string}} fields */
  upload(file, { filename = 'audio.wav', idempotencyKey, ...fields } = {}) {
    const form = new FormData();
    form.append('file', file, filename);
    for (const [name, value] of Object.entries(fields)) {
      if (value === undefined || value === null) continue;
      form.append(name, typeof value === 'object' ? JSON.stringify(value) : String(value));
    }
    return this.request('POST', '/api/v2/recordings', { body: form, headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {} });
  }

  createFromUrl(audioUrl, { idempotencyKey, ...fields } = {}) {
    return this.json('POST', '/api/v2/recordings', { audio_url: audioUrl, ...fields }, idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {});
  }

  async *recordings(filters = {}) {
    let cursor;
    do {
      const page = await this.request('GET', '/api/v2/recordings', { query: { ...filters, cursor } });
      yield* page.items;
      cursor = page.next_cursor;
    } while (cursor);
  }

  recording(id, include = '') { return this.request('GET', `/api/v2/recordings/${id}`, { query: { include: include || undefined } }); }
  update(id, fields) { return this.json('PATCH', `/api/v2/recordings/${id}`, fields); }
  delete(id, permanent = false) { return this.request('DELETE', `/api/v2/recordings/${id}`, { query: { permanent: permanent || undefined } }); }
  restore(id) { return this.request('POST', `/api/v2/recordings/${id}/restore`); }
  transcript(id, format = 'json') {
    return format === 'json'
      ? this.request('GET', `/api/v2/recordings/${id}/transcript`)
      : this.request('GET', `/api/v2/recordings/${id}/transcript`, { query: { format }, raw: true });
  }
  note(id) { return this.request('GET', `/api/v2/recordings/${id}/note`); }
  makeNote(id, template) { return this.json('POST', `/api/v2/recordings/${id}/note`, template ? { template } : {}); }
  search(q, limit = 50) { return this.request('GET', '/api/v2/search', { query: { q, limit } }).then((body) => body.items); }
  events({ after, types, limit = 100 } = {}) { return this.request('GET', '/api/v2/events', { query: { after, types, limit, stream: 'false' } }); }
  startCall(fields = {}, idempotencyKey) { return this.json('POST', '/api/v2/calls', fields, idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {}); }
  endCall(id) { return this.request('POST', `/api/v2/calls/${id}/end`); }
  addWebhook(url, events = ['*'], description = '') { return this.json('POST', '/api/v2/webhooks', { url, events, description }); }
  createKey(name, scopes, extra = {}) { return this.json('POST', '/api/v2/keys', { name, scopes, ...extra }); }

  async wait(id, { timeoutMs = 3600000, intervalMs = 2000 } = {}) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const current = await this.recording(id);
      if (current.status === 'done' || current.status === 'failed') return current;
      await sleep(intervalMs);
    }
    throw new Error(`Запись ${id} не готова за ${timeoutMs} мс`);
  }
}

/** Проверяет X-MAS-Signature (Node.js). */
export async function verifyWebhook(secret, body, timestamp, signature, toleranceSec = 300) {
  if (Math.abs(Date.now() / 1000 - Number(timestamp)) > toleranceSec) return false;
  const { createHmac, timingSafeEqual } = await import('node:crypto');
  const expected = 'sha256=' + createHmac('sha256', secret).update(`${timestamp}.`).update(body).digest('hex');
  const a = Buffer.from(expected);
  const b = Buffer.from(String(signature));
  return a.length === b.length && timingSafeEqual(a, b);
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}
