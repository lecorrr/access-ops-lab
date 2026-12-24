# PostgreSQL

Перечитано: 2026-12-24, nina.kozak

Спільний сервер баз для Gitea, Grafana, Keycloak, Mattermost і служби доступів. Лежить він, лежить усе
це разом.

Усі команди виконують на сервері, у папці проєкту.

## Не приймає підключень (DatabaseDown)

1. ```bash
   docker compose ps postgres
   docker compose logs --tail 50 postgres
   df -h /
   ```

2. `No space left on device`: спершу [звільніть місце](server.md#закінчується-місце-diskalmostfull-diskfillssoon).
3. Перезапустіть. Сервіси підключаться знову самі, їх чіпати не треба:

   ```bash
   docker compose restart postgres
   docker compose up --detach --wait postgres
   ```

4. Не запускається, а в журналі `PANIC` чи `corrupted`: нічого не видаляйте й телефонуйте другій
   лінії. Далі буде [повернення з копій](backups.md#повернути-сервіс-із-копії).

## Повільно або забагато підключень

Хто скільки тримає:

```bash
docker compose exec postgres psql -U postgres -c "SELECT datname, state, count(*) FROM pg_stat_activity WHERE datname IS NOT NULL GROUP BY 1, 2 ORDER BY 3 DESC"
```

Що виконується довше за хвилину:

```bash
docker compose exec postgres psql -U postgres -c "SELECT pid, datname, now() - query_start AS runs, left(query, 60) AS query FROM pg_stat_activity WHERE state = 'active' AND now() - query_start > interval '1 minute'"
```

Перервати один запит, не чіпаючи решту:

```bash
docker compose exec postgres psql -U postgres -c "SELECT pg_cancel_backend(12345)"
```

Уночі о другій довгі запити ролі `backup` звичайні: це копіювання.

## Хто сюди заходить

У кожного сервісу своя роль і своя база, чужої він не відкриє. Роль `backup` читає всі й нічого не
змінює. Під `postgres` не заходить жоден сервіс, лише людина й лише з самого сервера.

Служба доступів ходить під роллю `accessops_app`, яка не може ані змінити таблиці, ані переписати
журнал. Таблиці змінює `accessops_owner`, і лише під час оновлення.

## Оновити

У межах версії 18 [як будь-який сервіс](server.md#оновити-версію-сервісу). Перехід на 19 ми ще не
пробували. Йому потрібен новий `pg_dump` в образі виконавця й перенесення даних через копії, тож спершу
на стенді.
