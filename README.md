# MaxMind Updater

Централизованное формирование собственного полного `geoip.dat` на основе MaxMind GeoLite2 Country и ASN CSV с доставкой на VPS, где работают Xray и/или Hysteria 2.

Репозиторий объединяет **существующие рабочие реализации** сервера и клиента. После объединения реализован клиентский P0 (атомарная замена и rollback), серверный P0 разрабатывается с валидацией и версионированными релизами.

## Компоненты

| Каталог | Содержимое |
| --- | --- |
| `server/` | Оригинальные Python-скрипты, `config.yaml`, `bin/update-all.sh` и `.env.example` |
| `client/` | Оригинальный `pull-geobase.sh` и обезличенный `.env.example` |
| `deploy/` | Самостоятельные точки входа `server.sh`/`client.sh`, установщики Ubuntu/Debian, systemd units и пример Nginx |
| `docs/` | Архитектура, развёртывание и список известных проблем |
| `scripts/` | Безопасный перенос в существующий Git checkout |
| `tests/` | Проверки структуры и секретов |

### Последовательность

`MaxMind Country CSV + ASN CSV` → `server` (04:10) → `geoip.dat` + SHA256 → `Nginx HTTPS / Basic Auth` → `client` (04:40) → `Xray / Hysteria`.

## Дорожная карта и приёмка

[Статус этапов](docs/roadmap.md) · [Изолированное восстановление и обслуживание](docs/publication-operations-host.md) · [Проверка развёртывания](docs/publication-readiness.md) · [Сборка пакета](docs/release-package.md)

## P2.7. Публикация MaxMind

По умолчанию сохраняется действующий режим. Для раздельной подготовки GeoIP и модуля добавлен [координированный режим](docs/publication-writer.md). Он требует отдельной [миграции](docs/publication-migration.md) и переключения HTTP после проверки. Кандидаты сторонних провайдеров остаются в приватном контуре.

Перед развёртыванием выполните [изолированную приёмку на сервере](docs/p27-host.md) и [проверку клиента по HTTPS](docs/publication-e2e.md). Установка обновлённых файлов сама по себе режим не включает.

## Управление через URL (install / update / remove)

Два независимых entrypoint-скрипта работают без предварительного `git clone`.

**Server:**

```bash
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/server.sh)" @ install
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/server.sh)" @ update
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/server.sh)" @ remove
```

**Client:**

```bash
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/client.sh)" @ install
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/client.sh)" @ update
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/client.sh)" @ remove
```

При обычном `remove` сохраняются конфигурация и данные. Полное удаление выполняется с `MMU_PURGE=1`. `install` не включает таймер, пока не выполнен первый успешный запуск; `update` сохраняет его текущее состояние. Скрипты доступны по этим URL **после публикации в GitHub**. Инструкция, варианты версий и ограничения: **[docs/management.md](docs/management.md)**.

## Установка

На сервере формирования:

```bash
git clone https://github.com/netward/maxmind-updater.git
cd maxmind-updater
sudo bash deploy/install-server.sh
sudo nano /opt/maxmind-updater/.env
sudo systemctl start maxmind-updater.service
sudo systemctl enable --now maxmind-updater.timer
```

На VPN-клиенте:

```bash
git clone https://github.com/netward/maxmind-updater.git
cd maxmind-updater
sudo bash deploy/install-client.sh
sudo nano /opt/mmu-client/.env
sudo systemctl start mmu-client.service
sudo systemctl enable --now mmu-client.timer
```

**Выполняйте включение таймеров только после успешного первого запуска**, настройки HTTPS-раздачи и проверки учётных данных. Примеры Nginx и пошаговая процедура: **[docs/deployment.md](docs/deployment.md)**.

Поддерживаются Ubuntu/Debian с `apt-get` и systemd. Текущие исполняемые скрипты используют фиксированные пути `/opt/maxmind-updater` и `/opt/mmu-client`.

## Документация

- [Перенос в существующий GitHub-репозиторий](docs/migration-to-monorepo.md)
- [Архитектура и назначение файлов](docs/architecture.md)
- [Управление install / update / remove](docs/management.md)
- [Подробное развёртывание](docs/deployment.md)
- [Серверный P0: сборка, валидация и безопасная публикация](docs/server-p0.md)
- [Клиентский P0: immutable release через latest.json](docs/manifest-rollout.md)
- [Известные проблемы и план исправлений](docs/known-issues.md)

**Безопасность:** реальные `.env`, ключи MaxMind, пароли публикации, скачанные CSV и сгенерированные DAT не включены. Настоящие значения сохраняйте только на целевых серверах, с правами `0600`.

**Новый серверный P0:** полная база формируется непосредственно из официальных **GeoLite2 Country CSV + ASN CSV** MaxMind. Сторонний `geoip-base.dat` больше не нужен в режиме `build.country_source: maxmind`. Подробности: [server-p0.md](docs/server-p0.md). Старые клиентские URL пока не являются атомарной парой.

This product includes GeoLite Data created by MaxMind, available from https://www.maxmind.com.

### Optional release retention (P1)

See [release retention](docs/release-retention.md) for opt-in cleanup and dry runs.

### Build fingerprint cache (P1)

See [build cache](docs/build-cache.md) for conditional server builds and recovery.
