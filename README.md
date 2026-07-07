# MaxMind Updater

Небольшая программа для создания пользовательских geoip.dat и их автоматического обновления.

## Структура

- bin/update-all.sh — главный скрипт для запуска
- downloader.py — скачивает GeoLite2-ASN-CSV.zip
- verify.py — проверяет SHA256
- extract.py — распаковывает CSV
- generate_asn_groups.py — генерирует CIDR-группы по autonomous_system_organization
- build_geoip_dat.py — собирает geoip.dat
- config.yaml — группы ASN и пути

## Установка
1. Скачивание и установка
```
git clone https://github.com/netward/maxmind-updater.git
cd maxmind-updater
chmod +x install.sh
./install.sh
```
*На этапе установки скрипт создает сервис maxmind-updater.service и таймер maxmind-updater.timer для автоматического обновления geoip.dat

2. Привязка аккаунта MaxMind
```
nano /opt/maxmind-updater/.env
```
  Указать ID и LicenseKey MaxMind :
```
MAXMIND_ACCOUNT_ID="..."
MAXMIND_LICENSE_KEY="..."
```
3. Запустить
```
/opt/maxmind-updater/bin/update-all.sh
```
