# Де використовується кожен секрет

Перечитано: 2026-12-24, artur.zinchenko

Щоб змінити пароль, треба знати все, що на ньому тримається. Самих значень тут немає. Як їх міняти,
описано в інструкції [«Змінити пароль або ключ»](rotation.md).

## У файлі .env на сервері

Читають адміністратори сервера. Кожен контейнер отримує лише те, що стоїть у його рядку: за цим стежить
`make check`.

| Секрет | Що відчиняє | Контейнери |
|---|---|---|
| `POSTGRES_PASSWORD` | головна роль PostgreSQL: усе в усіх базах | `postgres` |
| `DB_KEYCLOAK_PASSWORD` | база Keycloak | `keycloak`, `postgres` |
| `DB_GITEA_PASSWORD` | база Gitea | `gitea`, `postgres` |
| `DB_MATTERMOST_PASSWORD` | база Mattermost | `mattermost`, `postgres` |
| `DB_GRAFANA_PASSWORD` | база Grafana | `grafana`, `postgres` |
| `DB_OWNER_PASSWORD` | таблиці служби доступів, зокрема їх зміна | `migrate`, `postgres` |
| `DB_APP_PASSWORD` | записи служби доступів; таблиць і журналу не змінить | `web`, `runner`, `postgres` |
| `KEYCLOAK_ADMIN_PASSWORD` | аварійний вхід, усі області | `keycloak` |
| `GRAFANA_ADMIN_PASSWORD` | аварійний вхід | `grafana` |
| `GITEA_ADMIN_PASSWORD` | аварійний вхід | жоден, лише людина |
| `MATTERMOST_ADMIN_PASSWORD` | аварійний вхід | жоден, лише людина |
| `OPENBAO_ADMIN_PASSWORD` | впускає хранителів, сам паролів не читає | `openbao` |
| `OPENBAO_SEAL_KEY` | розпечатує OpenBao: без нього вміст не прочитати | `openbao` |
| `OPENBAO_ROLE_ID`, `OPENBAO_SECRET_ID` | паролі, якими служба ходить у сервіси | `runner`, `openbao` |
| `OPENBAO_WEB_ROLE_ID`, `OPENBAO_WEB_SECRET_ID` | конверти з першими паролями, більше нічого | `web`, `openbao` |
| `GITEA_SECRET_KEY` | другі фактори людей, які зберігає Gitea | `gitea` |
| `RESTIC_PASSWORD` | розшифровує всі копії | `runner`, `backup-disk` |
| `REST_SERVER_PASSWORD` | додає копії на сервер копій, видаляти не може | `runner`, `backup-server` |
| `SCRATCH_DB_PASSWORD` | окремий сервер баз для пробних відновлень | `runner`, `scratch-db` |
| `DESK_SECRET_KEY` | підписує сесії служби доступів | `web`, `runner`, `migrate` |
| `DESK_OIDC_CLIENT_SECRET` | дозволяє службі питати Keycloak, хто увійшов | `web` |
| `DESK_ALERT_TOKEN` | приймає сповіщення моніторингу | `web`, `alertmanager` |
| `CHAT_ALERT_HOOK` | пише в канал `it-desk`, більше нічого | `alertmanager` |

## В OpenBao

Читають виконавець і хранителі. Кожне прочитання лишається в [журналі](openbao.md#хто-що-читав).

| Секрет | Що відчиняє | Хто користується |
|---|---|---|
| `ops/services/gitea` | запис `desk`, адміністратор Gitea | виконавець |
| `ops/services/grafana` | запис `desk`, адміністратор Grafana | виконавець |
| `ops/services/mattermost` | токен бота `desk` | виконавець |
| `ops/services/keycloak` | клієнт `access-ops`: люди й групи, без налаштувань | виконавець |
| `ops/databases/backup` | читає всі бази, нічого не змінює | нічна копія |

## Поза службою

| Секрет | Де лежить | Хто користується |
|---|---|---|
| Спільний вхід до реєстратора | менеджер паролів, група «Реєстратор» | ІТ |
| Головний обліковий запис хмари | конверт у сейфі | керівниця ІТ і безпека, удвох |
| Копія `.env` | конверт у сейфі | той, хто збирає сервер наново |
| Ключ відновлення менеджера паролів | сейф | керівниця ІТ і безпека, удвох |
