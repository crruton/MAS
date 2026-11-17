# MAS sidecar на Ubuntu

Короткая шпаргалка. Полное описание — `docs/deploy-linux.md`.

## Установка

```bash
git clone <репозиторий> mas
cd mas
sudo bash deploy/linux/install.sh
```

Что делает скрипт:

1. Ставит `python3-venv`, `libgomp1`, `curl`.
2. Создаёт системного пользователя `mas`.
3. Копирует `sidecar/` в `/opt/mas/app`.
4. Ставит зависимости в `/opt/mas/venv`.
5. Кладёт настройки в `/etc/mas/mas.env`, службу — в systemd.
6. Ждёт ответ `/api/v1/health`.

## Проверка

```bash
sudo bash deploy/linux/verify.sh
```

Скрипт печатает OK, WARN и FAIL: служба, права, токен, `/health`, модель,
`/app/`, Funnel, диск и память. Код возврата 1, если есть FAIL.

По отдельности:

```bash
sudo systemctl status mas-sidecar
sudo journalctl -u mas-sidecar -n 50 --no-pager
sudo curl -H "Authorization: Bearer $(sudo cat /var/lib/mas/api-token)" \
  http://127.0.0.1:8765/api/v1/health
```

## Доступ с ноутбука

Локальный MAS занимает порт 8765, поэтому туннель берёт 18765.

```bash
ssh -N -L 18765:127.0.0.1:8765 avnosov@193.141.231.254
```

Второй терминал:

```bash
curl -H "Authorization: Bearer $(ssh avnosov@193.141.231.254 sudo cat /var/lib/mas/api-token)" \
  http://127.0.0.1:18765/api/v1/health
```

В MAI Code: «Адрес MAS» = `http://127.0.0.1:18765`, «Токен» = значение из
`/var/lib/mas/api-token`.

## Публичный адрес для телефона

Без домена и без открытых портов — Tailscale Funnel:

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
sudo bash deploy/linux/enable-funnel.sh
```

Скрипт печатает адрес `https://<имя>.<tailnet>.ts.net/app/`. На iPhone
откройте его в Safari, затем «Поделиться» → «На экран Домой». Токен:
`sudo cat /var/lib/mas/api-token`.

## Файлы

| Файл | Назначение |
|---|---|
| `install.sh` | установка и обновление |
| `verify.sh` | проверка установки без изменений |
| `mas-sidecar.service` | unit systemd |
| `mas.env.example` | настройки по умолчанию |
| `enable-funnel.sh` | публичный HTTPS через Tailscale Funnel |
| `Caddyfile.example` | публичный HTTPS с доменом, не обязателен |
