# P0 — безопасная серверная публикация GeoIP

Это продолжение клиентского P0. Сохраняются рабочие пути:
`/opt/maxmind-updater/geobase/geoip.dat` и `geoip.dat.sha256`.
Новые клиенты смогут получать согласованную пару из неизменяемого релиза.

## Что меняется

- Установщик **не выполняет `chmod` для уже существующих** каталогов
  `/opt/maxmind-updater` и `geobase/`, чтобы не сбрасывать ACL Nginx.
  Он не создаёт ACL самостоятельно: их задаёт оператор под фактического
  пользователя Nginx.
- Серверный скрипт `update-all.sh` использует неблокирующий `flock`.
  Зависимость `util-linux` устанавливается с другими пакетами.
- `build_geoip_dat.py` не публикует старый файл при ошибке сборщика;
  новый файл проверяется на структуру protobuf GeoIP, наличие обязательных
  категорий и ненулевые результаты для ASN-групп.
- Отдельный неизменяемый релиз находится в
  `geobase/releases/<SHA256>/`: `geoip.dat`, `geoip.dat.sha256`,
  `manifest.json`, `report.json`. Последним атомарно записывается
  `geobase/latest.json`. Повторная публикация того же хеша не перезаписывает
  релиз.
- Старые файлы `geoip.dat`, `geoip.dat.sha256`, `version.json` остаются
  совместимыми, но **их два отдельных HTTP-запроса НЕ являются атомарной парой**.
  Полная защита от гонки будет доступна после перехода клиента на latest.json.

## ВАЖНО: обязательный стандартный GeoIP

Если `build.preserve_builtin_geoip: true`, теперь отсутствие
`/opt/maxmind-updater/base/geoip-base.dat` — **ошибка**, а не предупреждение.
При таком режиме сборка проверяет как минимум категории `us` и `cn`.
Это предотвращает тихую потерю страновых категорий в продакшене.

До первого запуска **выбери режим**:

1. **Полная база** (предпочтительно, если Xray/Hysteria используют `geoip:us`,
   `geoip:cn` и другие стандартные категории): установи проверенный полный
   `geoip.dat` из доверенного официального источника по адресу
   `/opt/maxmind-updater/base/geoip-base.dat`. Не копируй туда текущий
   ASN-only geoip.dat с твоего сервера. В `config.yaml` оставь
   `preserve_builtin_geoip: true`.
2. **Только собственные ASN-группы**: явно установи
   `build.preserve_builtin_geoip: false`. В Xray не рассчитывай на обычные
   страновые категории в получаемом DAT.

Существующий `config.yaml` **не перезаписывается** установщиком. Дополнительные
параметры (`required_geoip_tags`, `max_group_drop_percent`,
`min_geoip_bytes`) опциональны, но для полной базы рекомендуется явно
указать набор обязательных категорий:

```yaml
build:
  preserve_builtin_geoip: true
  builtin_geoip_path: "/opt/maxmind-updater/base/geoip-base.dat"
  include_private: true
  required_geoip_tags: ["us", "cn", "ru"]
  max_group_drop_percent: 85
  min_geoip_bytes: 1024
```

Перед развертыванием проверь, что в источнике действительно есть выбранные
категории. Изменение дефолтов можно отложить: новая версия проверяет
`us` и `cn` при `preserve_builtin_geoip: true` автоматически.

## Безопасное развёртывание (отдельное окно обслуживания)

На `orchestrator`:

```bash
sudo systemctl stop maxmind-updater.timer
sudo mkdir -p /root/mmu-backup
sudo cp -a /opt/maxmind-updater/config.yaml /root/mmu-backup/server-config.yaml
sudo cp -a /opt/maxmind-updater/geobase /root/mmu-backup/geobase-before-p0
sudo getfacl /opt/maxmind-updater /opt/maxmind-updater/geobase
```

Подготовь встроенную базу или явно выбери ASN-only до запуска новой версии.
Из проверенной ветки/локального checkout:

```bash
sudo bash deploy/install-server.sh
sudo systemctl start maxmind-updater.service
sudo journalctl -u maxmind-updater.service -n 80 --no-pager
sudo cat /opt/maxmind-updater/geobase/latest.json
sudo sha256sum /opt/maxmind-updater/geobase/geoip.dat
```

После успешной генерации обнови **существующий** Nginx-конфиг (не перезаписывай
готовый SSL-конфиг примером): маршруты для `/latest.json` и `/releases/`
показаны в `deploy/nginx/geobase.conf.example`. Команды проверки:

```bash
sudo nginx -t
sudo systemctl reload nginx
sudo systemctl enable --now maxmind-updater.timer
```

Для Nginx-пользователя `www-data` (или другого реального worker user) должны
быть доступны на чтение `geobase/` и на проход все родительские каталоги;
не открывай доступ к `.env`. На старом сервере установка больше не должна
сбрасывать ACL.

## Проверки и критерии отказа

Новая публикация отклоняется до обновления `latest.json`, если:
- сгенерированный файл пуст, имеет некорректную protobuf-структуру или CIDR;
- обязательные группы отсутствуют или у них нулевой `cidr_count`;
- стандартные категории отсутствуют при запрошенной полной базе;
- размер меньше `min_geoip_bytes`;
- группа сократилась относительно предыдущего манифеста больше
  `max_group_drop_percent` (по умолчанию 85%);
- существующий релиз с таким же SHA256 был подменён или повреждён.

**Ограничения**: схема пока не подписывает манифест, логика загрузки MaxMind
ещё требует отдельного улучшения управления секретами и тайм-аутами,
а режим старых двух файлов не обеспечивает cross-request atomicity. До
переключения клиентов на манифест не удаляй legacy URL.
