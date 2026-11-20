# Перенос существующего репозитория на единую структуру

Цель: сохранить историю `netward/maxmind-updater`, перенести текущие **рабочие** исходники сервера и клиента в отдельные каталоги и добавить развёртывание. Не перезаписывать историю, не переносить `.git` из архива рабочего сервера, не коммитить `.env` и готовые базы.

## На компьютере с доступом к GitHub

Скачайте подготовленный архив `maxmind-updater-unified.tar.gz` или `maxmind-updater-unified.zip` и распакуйте его. В примере архив распакован в `~/maxmind-updater-unified`.

```bash
cd ~
git clone https://github.com/netward/maxmind-updater.git maxmind-updater-checkout
bash ~/maxmind-updater-unified/scripts/apply-to-checkout.sh ~/maxmind-updater-checkout
cd ~/maxmind-updater-checkout
git add -A
git diff --cached --stat
git diff --cached --check
git status --short
```

Миграционный скрипт работает **только с чистым checkout**. Он удаляет из индекса только известные файлы старой плоской структуры (`downloader.py`, `install.sh`, `bin/update-all.sh` и т. д.), копирует готовый монорепозиторий и не меняет другие посторонние файлы. Он не выполняет `git commit`, `git push` и не удаляет ветки.

Обязательно проверьте staged-файлы и отсутствие секретов:

```bash
git diff --cached --name-only
# При необходимости подробно просмотреть изменения:
git diff --cached
```

После проверки:

```bash
git commit -m "Organize server and client into a single deployable repository"
git push origin main
```

Для репозитория с защитой `main` вместо прямого push создайте ветку (например, `git switch -c chore/unify-server-client` **до** коммита), опубликуйте её и откройте Pull Request. Если репозиторий уже менялся со времени clone, синхронизируйте его без `--force`.

## После публикации

- Сервер: `git pull --ff-only` в checkout исходников, затем `sudo bash deploy/install-server.sh`.
- Клиент: `git pull --ff-only` в checkout исходников, затем `sudo bash deploy/install-client.sh`.
- Проверьте сохранность `/opt/maxmind-updater/.env`, `config.yaml`, `/opt/mmu-client/.env`; установщики сохраняют их при повторном запуске.
- Сначала тестовые `systemctl start ...service`, затем проверьте активные таймеры.

Перенос истории и каталога исходников **не обновляет автоматически** рабочие `/opt/`-инсталляции: для них нужны отдельные команды установки.
