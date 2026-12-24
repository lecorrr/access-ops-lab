# Моніторинг

Перечитано: 2026-12-24, artur.zinchenko

Prometheus вимірює, Alertmanager розсилає, служба доступів робить зі сповіщень інциденти. Сама служба
теж під наглядом: сповіщення про неї йдуть у чат напряму.

- що вимірюється: <http://localhost:8405/targets>
- що спрацювало: <http://localhost:8406>
- графіки: <http://localhost:8404>

Усі команди виконують на сервері, у папці проєкту.

## Моніторинг мовчить

Кожні п'ять хвилин він каже службі, що живий. Якщо 15 хвилин тиша, вона сама відкриває критичний
інцидент. Поки це так, про поломки ви не дізнаєтеся: перевірте сервіси очима.

```bash
docker compose ps prometheus alertmanager
docker compose logs --tail 50 prometheus alertmanager
docker compose restart prometheus alertmanager
docker compose up --detach --wait prometheus alertmanager
```

## Ціль не відповідає (TargetDown)

Чим закінчилася спроба, написано на <http://localhost:8405/targets>. `connection refused`: сервіс лежить
або слухає не там. `context deadline exceeded`: відповідає надто довго. `401`, `404`: змінилася адреса
метрик, так буває після оновлення.

## Планові роботи

Щоб не розбудити другу лінію, заглушіть сповіщення про сервіс на час робіт:

```bash
docker compose exec alertmanager amtool --alertmanager.url=http://127.0.0.1:9093 \
  silence add service=gitea --duration=1h --author=artur.zinchenko --comment="Оновлення Gitea"
```

Закінчили раніше: `silence query` покаже номер, `silence expire НОМЕР` зніме тишу. Не ставте тишу
довшу за роботи: про неї забувають.

## Змінити або додати правило

Правила лежать у `stack/prometheus/rules`, до кожного є перевірка в `stack/prometheus/tests`. Поля
`summary` і `first_step` обов'язкові: сповіщення, з яким незрозуміло що робити, лише шум.

```bash
make check-stack
docker compose restart prometheus
```

## Чого він не бачить

- Якщо впаде весь сервер, скаже про це лише хтось іззовні. Зовнішньої перевірки поки що немає, це
  відомий ризик.
- Якщо не працює Mattermost, сповіщення видно тільки на сторінках служби й у Prometheus.
