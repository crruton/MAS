# Changelog

Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/).
Версии следуют [Semantic Versioning](https://semver.org/lang/ru/).

Правило проекта: любое изменение поведения, инфраструктуры или публичных
интерфейсов попадает сюда и в `docs/adr/` (см. `AGENTS.md`).

## [Unreleased]

### Added

- Каркас репозитория: `README.md`, `LICENSE` (MIT), `.gitignore`, `AGENTS.md`,
  `CHANGELOG.md`, `package.json` со скриптом `docs:check`.
- Правила MAI Code наследованы в `AGENTS.md`: ADR, changelog, OpenSpec,
  ASD-STE100, отчёт из трёх частей. Добавлены правила про запись звука:
  видимый индикатор, согласие участников, запрет скрытой записи.
- `docs/`: оглавление, архитектура, дорожная карта, реестр ADR и шаблон ADR.
- ADR 0001: архитектура MAS — Electron-оболочка плюс Python-sidecar,
  переиспользование конвейера sirin.
- ADR 0002: локальная расшифровка через faster-whisper, облачные провайдеры
  как опция.
- ADR 0003: раздельная запись микрофона и системного звука вместо диаризации
  на первом этапе.
- `openspec/changes/mas-mvp/`: предложение, дизайн и задачи первого этапа.
