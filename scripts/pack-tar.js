/**
 * Собирает tar-архив MAS для переноса на другую машину без установщика.
 *
 * В архив входит исходное дерево без node_modules, данных, записей и моделей.
 * Получатель распаковывает архив, ставит зависимости и запускает приложение.
 *
 * Запуск: npm.cmd run pack:tar
 * Результат: release/mas-<версия>.tar.gz
 */
const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');

const ROOT = path.resolve(__dirname, '..');
const OUT_DIR = path.join(ROOT, 'release');

// Что не попадает в архив: зависимости, данные, записи, кеши.
const SKIP_DIRS = new Set([
  'node_modules',
  '.git',
  'release',
  'dist',
  'out',
  'data',
  'recordings',
  'transcripts',
  'models',
  '__pycache__',
  '.pytest_cache',
  '.venv',
  'venv',
  '.tmp-impeccable',
  '.repowise',
  '.claude',
  '.mai-code',
]);

const SKIP_FILES = new Set([
  'package-lock.json',
  'asr-check.txt',
  'asr-small.txt',
  'asr-api.txt',
  'db-check.txt',
  'sidecar-out.log',
  'sidecar-err.log',
  'spike-out.log',
  'spike-err.log',
  'cdp-out.log',
  'cdp-err.log',
]);

const SKIP_EXT = new Set(['.log', '.wav', '.mp3', '.m4a', '.ogg', '.flac', '.db', '.pyc']);

/** Заголовок tar в формате ustar. */
function tarHeader(name, size, mode, mtime) {
  const header = Buffer.alloc(512, 0);
  header.write(name.slice(0, 100), 0, 'utf8');
  header.write(mode.toString(8).padStart(7, '0'), 100, 'ascii');
  header.write('0000000', 108, 'ascii'); // uid
  header.write('0000000', 116, 'ascii'); // gid
  header.write(size.toString(8).padStart(11, '0'), 124, 'ascii');
  header.write(Math.floor(mtime / 1000).toString(8).padStart(11, '0'), 136, 'ascii');
  header.write('        ', 148, 'ascii'); // контрольная сумма считается ниже
  header.write('0', 156, 'ascii'); // обычный файл
  header.write('ustar', 257, 'ascii');
  header.write('00', 263, 'ascii');

  let sum = 0;
  for (const byte of header) sum += byte;
  header.write(sum.toString(8).padStart(6, '0'), 148, 'ascii');
  header.write(' ', 154, 'ascii');
  return header;
}

function collect(dir, base = '') {
  const entries = [];
  for (const item of fs.readdirSync(dir, { withFileTypes: true })) {
    const rel = base ? `${base}/${item.name}` : item.name;
    if (item.isDirectory()) {
      if (SKIP_DIRS.has(item.name)) continue;
      entries.push(...collect(path.join(dir, item.name), rel));
      continue;
    }
    if (SKIP_FILES.has(item.name)) continue;
    if (SKIP_EXT.has(path.extname(item.name).toLowerCase())) continue;
    entries.push({ rel, abs: path.join(dir, item.name) });
  }
  return entries;
}

function main() {
  const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, 'package.json'), 'utf8'));
  const files = collect(ROOT).sort((a, b) => a.rel.localeCompare(b.rel));

  const chunks = [];
  for (const file of files) {
    const data = fs.readFileSync(file.abs);
    const stat = fs.statSync(file.abs);
    chunks.push(tarHeader(file.rel, data.length, 0o644, stat.mtimeMs));
    chunks.push(data);
    // Тело файла выравнивается по 512 байт.
    const pad = (512 - (data.length % 512)) % 512;
    if (pad) chunks.push(Buffer.alloc(pad, 0));
  }
  // Два пустых блока завершают архив.
  chunks.push(Buffer.alloc(1024, 0));

  const tar = Buffer.concat(chunks);
  const gz = zlib.gzipSync(tar, { level: 9 });

  fs.mkdirSync(OUT_DIR, { recursive: true });
  const target = path.join(OUT_DIR, `mas-${pkg.version}.tar.gz`);
  fs.writeFileSync(target, gz);

  console.log(`файлов: ${files.length}`);
  console.log(`tar: ${(tar.length / 1024 / 1024).toFixed(2)} МБ`);
  console.log(`архив: ${target} (${(gz.length / 1024 / 1024).toFixed(2)} МБ)`);
}

main();
