# maxmind-updater

Автоматическое обновление GeoLite2 ASN CSV через MaxMind Permalink, генерация custom geoip.dat для Xray/Hysteria2 и фильтрация ASN по именам организаций.

## Структура

- downloader.py — скачивает GeoLite2-ASN-CSV.zip
- verify.py — проверяет SHA256
- extract.py — распаковывает CSV
- generate_asn_groups.py — генерирует CIDR-группы по autonomous_system_organization
- build_geoip_dat.py — собирает geoip.dat
- config.yaml — группы ASN и пути
- bin/update-all.sh — полный пайплайн
