# Развёртывание (Ubuntu / Debian, systemd)

В репозитории **нет** действующих ключей MaxMind, паролей Basic Auth, скачанных CSV или собранного DAT. Развёртывание разделено на сервер формирования, HTTPS-публикацию и VPN-клиенты.

Установка, обновление и удаление каждой роли по `curl` без `git clone` описаны в **[management.md](management.md)**. Ниже показан вариант установки из локального checkout и настройка рабочих служб.

## 1. Сервер формирования GeoIP

```bash
sudo apt-get update
sudo apt-get install -y git
sudo git clone https://github.com/netward/maxmind-updater.git /usr/local/src/maxmind-updater
cd /usr/local/src/maxmind-updater
sudo bash deploy/install-server.sh
sudo nano /opt/maxmind-updater/.env
sudo nano /opt/maxmind-updater/config.yaml
```

В `/opt/maxmind-updater/.env` укажите **реальные** `MAXMIND_ACCOUNT_ID`, `MAXMIND_LICENSE_KEY`. Для аккаунта MaxMind должна быть разрешена загрузка GeoLite2 ASN CSV.

Проверка и первый запуск:

```bash
sudo systemctl start maxmind-updater.service
sudo systemctl status maxmind-updater.service --no-pager
sudo journalctl -u maxmind-updater.service -n 100 --no-pager
sudo ls -lh /opt/maxmind-updater/geobase/
sudo sha256sum /opt/maxmind-updater/geobase/geoip.dat
sudo cat /opt/maxmind-updater/geobase/geoip.dat.sha256
```

После **успешного** первого запуска включите расписание:

```bash
sudo systemctl enable --now maxmind-updater.timer
systemctl list-timers --all | grep maxmind-updater
```

Таймер — 04:10 по локальному времени сервера. `Persistent=true` может выполнить пропущенный запуск вскоре после активации.

При повторной установке не перезаписываются `config.yaml` и `.env`, а готовые базы сохраняются. Скрипт обновляет исходники и unit-файлы; уже включённые таймеры остаются включёнными.

**Важно:** в `config.yaml` стоит `preserve_builtin_geoip: true`, но исходный файл `/opt/maxmind-updater/base/geoip-base.dat` **не поставляется**. Без него собираются только собственные группы и PRIVATE; это известная проблема, а не ошибка установки.

## 2. HTTPS-публикация через Nginx

Клиенту требуются `geoip.dat` и `geoip.dat.sha256` по HTTPS с Basic Auth. Серверный установщик намеренно **не меняет** существующую конфигурацию Nginx или TLS-сертификаты.

Пример для **новой** установки (сертификат и DNS должны быть настроены предварительно):

```bash
sudo apt-get install -y nginx apache2-utils acl
sudo htpasswd -c /etc/nginx/mmu.htpasswd mmu-client
sudo chown root:www-data /etc/nginx/mmu.htpasswd
sudo chmod 640 /etc/nginx/mmu.htpasswd
sudo setfacl -m u:www-data:--x /opt/maxmind-updater
sudo cp /usr/local/src/maxmind-updater/deploy/nginx/geobase.conf.example /etc/nginx/sites-available/mmu-geodata
sudo nano /etc/nginx/sites-available/mmu-geodata
sudo ln -s /etc/nginx/sites-available/mmu-geodata /etc/nginx/sites-enabled/mmu-geodata
sudo nginx -t
sudo systemctl reload nginx
```

Замените `geodata.example.com` на свой домен, укажите **существующие** TLS-сертификаты. Пример разрешает читать только три конкретных файла; `.bak`, `.env` и каталог сборки через него не раздаются. Для Nginx от иного пользователя, чем `www-data`, ACL необходимо скорректировать. Если существующая HTTPS-раздача уже работает, этот шаг **пропустите**.

Проверьте доступ с другого узла (без `-k`, проверка TLS обязательна):

```bash
curl -fSL -u 'mmu-client' https://geodata.example.com/version.json
curl -fSL -u 'mmu-client' https://geodata.example.com/geoip.dat.sha256
```

## 3. Клиент Xray / Hysteria

```bash
sudo apt-get update
sudo apt-get install -y git
sudo git clone https://github.com/netward/maxmind-updater.git /usr/local/src/maxmind-updater
cd /usr/local/src/maxmind-updater
sudo bash deploy/install-client.sh
sudo nano /opt/mmu-client/.env
```

Настройте `GEODATA_URL` (без завершающего `/`), `GEODATA_USER`, `GEODATA_PASS`, пути установки и имена systemd-сервисов. Укажите `RESTART_XRAY=true` для Xray. В примере `RESTART_HYSTERIA=false` до исправления известного дефекта общего пути. Для Hysteria проверьте, что конфигурация ACL действительно ссылается на установленный DAT, если используете её GeoIP.

Проверка:

```bash
sudo systemctl start mmu-client.service
sudo systemctl status mmu-client.service --no-pager
sudo journalctl -u mmu-client.service -n 100 --no-pager
sudo sha256sum /usr/local/share/xray/geoip.dat
```

После успешной загрузки:

```bash
sudo systemctl enable --now mmu-client.timer
systemctl list-timers --all | grep mmu-client
```

Таймер — 04:40 по локальному времени клиента. Для согласованности проверьте `timedatectl` на обоих серверах. Старый `maxmind-asn-update.timer` **не входит** в развёртывание.

## 4. Обновление уже развернутого приложения

Рекомендуемый способ без локального checkout — отдельные bootstrap-команды `@ update` из **[management.md](management.md)**. Они скачивают выбранную ревизию GitHub и вызывают нужный установщик, не меняя `.env` и данные.

Альтернатива с локальным checkout:

В checkout исходников (`/usr/local/src/maxmind-updater`):

```bash
git pull --ff-only
sudo bash deploy/install-server.sh  # только на сервере сборки
# либо:
sudo bash deploy/install-client.sh  # только на клиенте
```

Рекомендуется сохранять резервные копии `.env`, `config.yaml` и DAT перед крупными обновлениями. Установщик сохраняет конфигурацию; он не меняет работающие экземпляры до следующего таймера или ручного запуска сервиса.

## 5. Диагностика

```bash
systemctl list-timers --all | grep -E 'maxmind-updater|mmu-client'
sudo journalctl -u maxmind-updater.service -n 100 --no-pager
sudo journalctl -u mmu-client.service -n 100 --no-pager
```

Если клиент сообщает `SHA256 mismatch`, сравните два скачанных файла и дату публикации. Если сервер пишет `builtin geoip.dat not found`, проверьте настройки `preserve_builtin_geoip` и наличие файла, не отключая проверки вслепую. Не публикуйте клиентские `.env` в issue или логи.
