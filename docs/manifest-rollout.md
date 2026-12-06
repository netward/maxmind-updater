# P0 — клиент с immutable GeoIP releases

## Смысл

Старый клиент скачивал два независимо изменяемых URL:
\`/geoip.dat\` и \`/geoip.dat.sha256\`. На стыке публикаций эти запросы
могли относиться к разным версиям, несмотря на корректную работу сервера.

Новый режим \`GEODATA_MODE="manifest"\` выполняет:

1. Получает \`/latest.json\` с той же базовой HTTPS-точки и Basic Auth.
2. Строго валидирует \`schema_version: 1\`, поля \`sha256\`, \`version\`,
   \`size_bytes\`, \`files.geoip\` и \`files.sha256\`.
3. **Конструирует**, а не извлекает произвольные URL из JSON:
   \`/releases/<SHA256>/geoip.dat\` и
   \`/releases/<SHA256>/geoip.dat.sha256\`.
4. Сверяет хеш и размер DAT с манифестом, а хеш с immutable \`.sha256\`.
5. Использует прежний client transaction: staging, atomic rename,
   дедупликация путей, два рестарта для общего DAT, rollback при ошибках.

\`GEODATA_MODE="legacy"\` сохраняет прежнее поведение и остаётся значением
по умолчанию при отсутствии этой опции. Нет автоматического fallback из
\`manifest\` в \`legacy\` на 403/404/ошибке TLS/JSON/хеша.

Ограничение: ни HTTP Basic Auth, ни SHA256 не являются независимой
криптографической подписью издателя; доверяем TLS и собственному серверу.
\`is-active\` проверяет состояние службы, а не качество маршрутизации.

## Порядок внедрения

1. Убедись, что на \`orchestrator\` опубликованы
   \`/opt/maxmind-updater/geobase/latest.json\` и
   \`geobase/releases/<sha>/geoip.dat\` после успешной **реальной**
   сборки MaxMind Country + ASN. Убедись, что Xray использует нужные теги.
2. Добавь в **существующий** Nginx HTTPS server block (а не вместо
   действующих SSL-настроек) правила из \`deploy/nginx/geobase.conf.example\`
   для \`/latest.json\` и \`/releases/\`. Проверить \`nginx -t\`, reload.
   У Nginx должен быть проход \`--x\` через \`/opt/maxmind-updater\` и
   чтение директории \`geobase/releases\`; \`.env\` не открывать.
3. На отдельном \`watchtower\` проверь с теми же клиентскими настройками,
   но с тестовыми destination и тестовыми systemd-services, что скачивание
   проходит по immutable URL и рестарты/rollback работают.
4. На \`daring-marten\` создай резервную копию
   \`/opt/mmu-client/.env\` и настоящего DAT. Останови только
   \`mmu-client.timer\` (не Xray и не Hysteria), установи новую версию:
   \`sudo bash deploy/install-client.sh\`.
5. Добавь строку \`GEODATA_MODE="manifest"\` к существующей
   \`/opt/mmu-client/.env\`, не меняя адрес, пароль, пути и флаги.
6. Выполни \`sudo systemctl start mmu-client.service\`; проверь
   \`journalctl -u mmu-client.service -n 60 --no-pager\`, SHA256 DAT и
   \`systemctl is-active xray hysteria-server\` (если оба включены).
   Затем \`sudo systemctl enable --now mmu-client.timer\`.

Если \`latest.json\` отвечает 403/404, сначала проверь Nginx ACL и
роутинг. Не отключай проверку SHA256 и не переключайся в legacy для
сокрытия отказа. При необходимости временно оставь действующего клиента
в legacy до настройки сервера.

## Локальные тесты

\`\`\`bash
python3 -m unittest discover -s tests -v
bash -n client/pull-geobase.sh deploy/install-client.sh
\`\`\`

Тесты используют фиктивные curl/systemctl, покрывают ложный манифест,
подмену SHA256, несовпадающий размер, запрещённые пути, отсутствие JSON,
успешный rollout, отсутствие лишних рестартов и сохранение rollback.

**Публикация и настройка сервера являются условием.** CI не проверяет
наличие рабочих endpoints на твоём VPS.

## P1: пропуск неизменённых загрузок

После проверки манифеста клиент вычисляет SHA256 и проверяет размер каждого
локального назначения. Если все выбранные DAT-файлы совпадают, не скачивает
DAT и его checksum; если хотя бы один не совпадает, загружает релиз один раз
и обновляет только изменённые назначения. Аналогично для module.txt.
Legacy DAT-режим сохраняет прежнее поведение. Пропущенный payload не
проверяется на сервере повторно; соответствие локального файла проверяется
по аутентифицированному манифесту. Если локальный файл изменился между
проверками, клиент завершает транзакцию до замены файлов.
