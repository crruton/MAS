const { spawn } = require('node:child_process');
const path = require('node:path');
const fs = require('node:fs');

/**
 * Управление Python-sidecar.
 *
 * Sidecar — дочерний процесс. Он печатает PORT=<n> в stdout, оболочка читает
 * эту строку и запоминает порт. Слушает только 127.0.0.1.
 *
 * В режиме разработки запускается `python -m mas_sidecar.server`. В собранном
 * приложении — один исполняемый файл PyInstaller из resources/sidecar.
 *
 * Правило деградации: если sidecar не стартовал, приложение продолжает
 * работать. Запись звука не зависит от sidecar.
 */

const START_TIMEOUT_MS = 30000;
const EXPECTED_PROTOCOL = 2;

class Sidecar {
  constructor(options = {}) {
    this.root = options.root || process.cwd();
    this.exePath = options.exePath || null;
    this.dataDir = options.dataDir || null;
    this.extraEnv = options.env || {};
    this.port = null;
    this.process = null;
    this.ready = false;
    this.lastError = null;
    this.protocol = null;
    this.logs = [];
  }

  get baseUrl() {
    return this.port ? `http://127.0.0.1:${this.port}` : null;
  }

  _log(line) {
    const text = String(line).trim();
    if (!text) return;
    this.logs.push(text);
    if (this.logs.length > 200) this.logs.shift();
  }

  /**
   * Ищет интерпретатор Python. Порядок: переменная окружения, python.
   * Используется только в режиме разработки.
   */
  _pythonCommand() {
    if (process.env.MAS_PYTHON) return { cmd: process.env.MAS_PYTHON, args: [] };
    return { cmd: 'python', args: [] };
  }

  _spawnTarget() {
    if (this.exePath && fs.existsSync(this.exePath)) {
      return { cmd: this.exePath, args: [], cwd: path.dirname(this.exePath), packaged: true };
    }
    const sidecarDir = path.join(this.root, 'sidecar');
    if (!fs.existsSync(sidecarDir)) {
      return { error: `Папка sidecar не найдена: ${sidecarDir}` };
    }
    const { cmd, args } = this._pythonCommand();
    return { cmd, args: [...args, '-m', 'mas_sidecar.server'], cwd: sidecarDir, packaged: false };
  }

  async start() {
    if (this.process) return this.info();

    const target = this._spawnTarget();
    if (target.error) {
      this.lastError = target.error;
      return this.info();
    }

    const env = {
      ...process.env,
      ...this.extraEnv,
      PYTHONUNBUFFERED: '1',
      PYTHONIOENCODING: 'utf-8',
      MAS_DATA_DIR: process.env.MAS_DATA_DIR || this.dataDir || path.join(this.root, 'data'),
    };

    this.process = spawn(target.cmd, target.args, {
      cwd: target.cwd,
      env,
      windowsHide: true,
    });

    this.process.stdout.on('data', (chunk) => {
      for (const line of chunk.toString('utf8').split(/\r?\n/)) {
        this._log(line);
        const match = line.match(/^PORT=(\d+)$/);
        if (match) this.port = Number(match[1]);
      }
    });

    this.process.stderr.on('data', (chunk) => {
      this._log(chunk.toString('utf8'));
    });

    this.process.on('error', (error) => {
      this.lastError = `Не удалось запустить sidecar: ${error.message}`;
      this._log(this.lastError);
    });

    this.process.on('exit', (code) => {
      this._log(`sidecar завершился с кодом ${code}`);
      this.ready = false;
      this.process = null;
      this.port = null;
    });

    // Ждём порт и успешный /health.
    const deadline = Date.now() + START_TIMEOUT_MS;
    while (Date.now() < deadline) {
      if (this.port) {
        try {
          const response = await fetch(`${this.baseUrl}/health`, {
            signal: AbortSignal.timeout(2000),
          });
          if (response.ok) {
            const body = await response.json();
            this.protocol = body.protocol ?? null;
            this.ready = true;
            this.lastError = null;
            if (this.protocol !== null && this.protocol !== EXPECTED_PROTOCOL) {
              this._log(
                `Версия протокола ${this.protocol}, ожидалась ${EXPECTED_PROTOCOL}. ` +
                  'Обновите sidecar или приложение.',
              );
            }
            return { ...this.info(), health: body };
          }
        } catch {
          // Ещё не поднялся, ждём дальше.
        }
      }
      await new Promise((resolve) => setTimeout(resolve, 300));
    }

    this.lastError = this.lastError || `Sidecar не ответил за ${START_TIMEOUT_MS / 1000} с`;
    return this.info();
  }

  info() {
    return {
      ready: this.ready,
      port: this.port,
      protocol: this.protocol,
      baseUrl: this.baseUrl,
      error: this.lastError,
      logs: this.logs.slice(-20),
    };
  }

  /**
   * Ждёт готовности sidecar. Нужно, когда запись стартует раньше Python:
   * окно открывается быстрее, чем поднимается sidecar.
   */
  async waitReady(timeoutMs = 20000) {
    if (this.ready) return true;
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (this.ready) return true;
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
    return this.ready;
  }

  async _fetch(pathname, options = {}) {
    if (!this.ready || !this.baseUrl) {
      throw new Error(this.lastError || 'Sidecar не запущен');
    }
    const response = await fetch(`${this.baseUrl}${pathname}`, {
      ...options,
      signal: AbortSignal.timeout(options.timeout || 120000),
    });
    if (!response.ok) {
      let detail = `HTTP ${response.status}`;
      try {
        const body = await response.json();
        if (body.detail) detail = body.detail;
      } catch {
        // Тело не JSON, оставляем код.
      }
      throw new Error(detail);
    }
    return response;
  }

  async request(pathname, options = {}) {
    const response = await this._fetch(pathname, options);
    return response.json();
  }

  async requestText(pathname, options = {}) {
    const response = await this._fetch(pathname, options);
    return response.text();
  }

  stop() {
    if (this.process) {
      this.process.kill();
      this.process = null;
    }
    this.ready = false;
    this.port = null;
  }
}

module.exports = { Sidecar };
