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
sudo systemctl status mas-sidecar
sudo journalctl -u mas-sidecar -n 50 --no-pager
sudo curl -H "Authorization: Bearer $(sudo cat /var/lib/mas/api-token)" \
  http://127.0.0.1:8765/api/v1/health
```

## Доступ с ноутбука

```bash
ssh -N -L 8765:127.0.0.1:8765 avnosov@193.141.231.254
```

Второй терминал:

```bash
curl -H "Authorization: Bearer $(ssh avnosov@193.141.231.254 sudo cat /var/lib/mas/api-token)" \
  http://127.0.0.1:8765/api/v1/health
```

## Файлы

| Файл | Назначение |
|---|---|
| `install.sh` | установка и обновление |
| `mas-sidecar.service` | unit systemd |
| `mas.env.example` | настройки по умолчанию |
| `Caddyfile.example` | публичный HTTPS, не обязателен |
