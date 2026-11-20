# Архитектура

## Управление жизненным циклом

`deploy/server.sh` и `deploy/client.sh` — автономные entrypoint-скрипты. При `install` и `update` они скачивают GitHub-архив выбранной ревизии (`MMU_REF`, по умолчанию `main`) во временный каталог, запускают `deploy/install-server.sh` или `deploy/install-client.sh`, затем удаляют временные файлы. При `remove` обращение к GitHub не требуется: отключаются соответствующие systemd-единицы и удаляются управляемые файлы только нужной роли. По умолчанию конфигурация и данные сохраняются; полный purge — только с `MMU_PURGE=1`. Детали: [management.md](management.md).

## Роли

- **Server (`orchestrator` в текущем развёртывании)**: MaxMind GeoLite2 ASN CSV → SHA256 → распаковка → CIDR-группы → `v2fly/geoip` → опубликованный `geoip.dat`.
- **Client (`daring-marten` в текущем развёртывании)**: HTTPS + Basic Auth → SHA256 → копирование на сервер → перезапуск сервисов при обнаружении изменения файла.
- **HTTP(S)-сервер**: например, Nginx, раздающий три файла из `geobase`. Код HTTP-сервера не входит в Python-пайплайн.

## Серверный конвейер

`/opt/maxmind-updater/bin/update-all.sh` последовательно вызывает:

1. `downloader.py` — скачивает ZIP и SHA256 с MaxMind с учётными данными из `.env`.
2. `verify.py` — проверяет SHA256 ZIP.
3. `extract.py` — извлекает CSV в `current/data`.
4. `generate_asn_groups.py` — классифицирует сети по `config.yaml`, пишет `generated/text/*.txt`, `generated/report.json`.
5. `build_geoip_dat.py` — вызывает `/usr/local/bin/geoip`, публикует `geobase/geoip.dat`, `.sha256`, `version.json`.

Все Python-файлы содержат фиксированный путь `/opt/maxmind-updater`; текущий установщик использует именно его.

## Системные службы

- `maxmind-updater.timer` → `maxmind-updater.service`: ежедневно **04:10**.
- `mmu-client.timer` → `mmu-client.service`: ежедневно **04:40**.
- Время интерпретируется локально на каждом сервере; текущие рабочие машины используют `Europe/Berlin`.
- `Type=oneshot`, `Persistent=true`: systemd может выполнять пропущенное задание при последующем включении таймера.

## Каталоги рабочего сервера

- `.env` — MaxMind Account ID и License Key; только root.
- `config.yaml` — группы, настройки и пути.
- `downloads/`, `work/`, `current/`, `generated/` — промежуточные данные (не для Git).
- `base/geoip-base.dat` — **не предоставлен**; отсутствие влияет на стандартные категории.
- `geobase/geoip.dat`, `geoip.dat.sha256`, `version.json` — файлы публикации.

## Каталоги клиента

- `/opt/mmu-client/.env` — URL, HTTPS Basic Auth, пути файлов, имена сервисов.
- `/opt/mmu-client/pull-geobase.sh` — оригинальная логика получения файла.
- `/usr/local/share/xray/geoip.dat` — целевой путь в предоставленной клиентской конфигурации.

**Важное ограничение:** запуск успешен по exit code, но это не означает проверки фактической работоспособности Xray/Hysteria. Список доработок: [known-issues.md](known-issues.md).
