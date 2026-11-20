# Управление сервером и клиентом из одного URL

Каждая роль имеет **собственный автономный скрипт** в ветке `main`:

- Server: `https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/server.sh`
- Client: `https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/client.sh`

> Команды заработают после публикации этих файлов в публичном репозитории `netward/maxmind-updater` (ветка `main`). Перед выполнением `curl | bash` проверьте содержимое скрипта и убедитесь, что URL действительно указывает на контролируемый репозиторий. Для воспроизводимости желательно фиксировать ревизию Git.

## Сервер: install / update / remove

Запускайте на сервере, формирующем базу GeoIP:

```bash
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/server.sh)" @ install
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/server.sh)" @ update
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/server.sh)" @ remove
```

## Клиент: install / update / remove

Запускайте на VPN-серверах, которые забирают готовую базу:

```bash
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/client.sh)" @ install
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/client.sh)" @ update
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/client.sh)" @ remove
```

Подстановка `@ install` работает так: `@` — `$0` для `bash -c`, а `install` — `$1` скрипта. На уже открытой root-сессии `sudo` можно опустить.

## Семантика команд

| Команда | Действие | Что остаётся |
| --- | --- | --- |
| `install` | Скачивает архив GitHub, устанавливает код/зависимости и systemd units | Существующие `.env`, `config.yaml` и данные сохраняются |
| `update` | Проверяет наличие установленной роли, скачивает актуальные исходники, повторно запускает её установщик | Настройки и данные сохраняются; состояние включения timer не меняется |
| `remove` | Отключает timer, останавливает oneshot service, удаляет установленные исполняемые файлы и systemd units | По умолчанию оставляет `.env`, `config.yaml`, базы и остальные данные |

**Важный момент:** `update` обновляет *код программы*, а не выполняет получение/генерацию свежей базы немедленно. Для ручного обновления базы запускайте соответствующий `systemctl start ...service`.

При первом `install` таймер намеренно **не включается автоматически**: сначала нужно заполнить `.env` и проверить первый успешный запуск. Если таймер уже включён в существующей инсталляции, установка или обновление не отключают его.

### Полное удаление вместе с данными

Для полного удаления задайте `MMU_PURGE=1` **перед** командой (это необратимо удаляет каталог `/opt/maxmind-updater` либо `/opt/mmu-client`, включая настоящие `.env` и локальные базы):

```bash
sudo MMU_PURGE=1 bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/server.sh)" @ remove
sudo MMU_PURGE=1 bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/client.sh)" @ remove
```

Удаление сервера **не удаляет** отдельно настроенные Nginx, TLS-сертификаты, Basic Auth или общесистемные зависимости. Удаление клиента **не трогает** Xray, Hysteria и установленные в их каталогах файлы `geoip.dat`, поскольку это данные других сервисов.

### Установка определённой версии

По умолчанию скачивается ветка `main`. Чтобы использовать тег/ветку/commit, укажите `MMU_REF`. Например:

```bash
sudo MMU_REF=v1.0.0 bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/server.sh)" @ update
```

Важно: переменная `MMU_REF` управляет **архивом приложения**, а bootstrap-скрипт по-прежнему загружается из указанной в URL ветки `main`. Для полностью зафиксированного развёртывания используйте URL bootstrap-скрипта на конкретный commit и такой же `MMU_REF`.

### Безопасность и ограничения

- Поддерживаются Ubuntu/Debian с systemd и `apt-get`.
- Для `install`/`update` нужен сетевой доступ к `api.github.com`; для `remove` сеть не нужна, если сам скрипт сохранён локально. При приведённом примере `curl | bash` URL entrypoint всё равно должен быть доступен, чтобы получить код скрипта удаления.
- Работа напрямую из публичного GitHub предполагает, что репозиторий доступен без токена. В приватном репозитории такой способ потребует другого механизма аутентификации.
- `curl -fsSL` предпочтительнее `curl -L`: HTTP-ошибки приводят к неуспешному завершению загрузки. При пустом результате командной подстановки `bash -c` может завершиться успешно, поэтому для критически важных операций безопаснее заранее скачать и проверить скрипт (`curl -fSLo /tmp/mmu-server.sh ... && sudo bash /tmp/mmu-server.sh install`).
- `remove` по умолчанию оставляет файлы данных, чтобы не уничтожить конфигурацию или опубликованный DAT без отдельного согласия.
- Реальные `.env` и пароли не публикуйте в GitHub.

## Первый запуск после install

На сервере:

```bash
sudo nano /opt/maxmind-updater/.env
sudo nano /opt/maxmind-updater/config.yaml
sudo systemctl start maxmind-updater.service
sudo journalctl -u maxmind-updater.service -n 100 --no-pager
sudo systemctl enable --now maxmind-updater.timer
```

На клиенте:

```bash
sudo nano /opt/mmu-client/.env
sudo systemctl start mmu-client.service
sudo journalctl -u mmu-client.service -n 100 --no-pager
sudo systemctl enable --now mmu-client.timer
```

Перед включением таймера убедитесь, что первый запуск завершился **успешно**, а на клиенте настроена HTTPS-публикация.

## Локальная альтернатива

После `git clone` можно установить без второго скачивания архива:

```bash
sudo bash deploy/install-server.sh
# или
sudo bash deploy/install-client.sh
```

Или можно вызвать entrypoint из локального checkout (он всё равно скачает архив выбранной ревизии):

```bash
sudo bash deploy/server.sh install
sudo bash deploy/client.sh update
```
