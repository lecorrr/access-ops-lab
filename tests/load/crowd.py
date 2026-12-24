"""A company of any size: invented people, written into the HR table the way HR would do it."""

import random
from collections import Counter
from collections.abc import Sequence
from datetime import date
from itertools import product

from accessops.core.logins import login_for

FIRST = (
    "Адам Аліна Арсен Богдана Борис Вадим Валерія Вероніка Віктор Вікторія Віталій Геннадій Гліб "
    "Григорій Данило Діана Едуард Єлизавета Захар Злата Ігор Ілля Інна Карина Кирило Костянтин "
    "Лариса Лев Лілія Лука Любов Матвій Мирослава Михайло Наталія Олександр Олена Петро Поліна "
    "Руслан Світлана Сергій Тамара Тимофій Уляна Федір Яна Ярослав"
)
LAST = (
    "Бабенко Базилюк Бойко Бондаренко Василенко Вовк Гаврилюк Головко Гуменюк Демченко Дзюба "
    "Дорошенко Ємець Захарченко Іваненко Ільчук Калина Карпенко Клименко Ковальчук Колісник "
    "Король Костенко Кравченко Кузьменко Кучер Литвин Луценко Макаренко Марчук Мельничук "
    "Москаленко Назаренко Нестеренко Онищенко Павленко Панасюк Петренко Пономаренко Приходько "
    "Романенко Руденко Савченко Семенюк Скиба Стельмах Тарасенко Терещенко Тимошенко Тищенко "
    "Усенко Федоренко Харченко Хоменко Цимбал Черненко Шаповал Шульга Юрченко Яременко Яценко"
)
# Of every hundred people: department, who leads it, position, how many.
SHARES = (
    ("Розробка", "D002", "Backend Developer", 22),
    ("Розробка", "D002", "Frontend Developer", 12),
    ("Розробка", "D002", "QA Engineer", 12),
    ("Розробка", "D002", "Data Analyst", 4),
    ("Розробка", "D002", "DevOps Engineer", 3),
    ("Продукт", "D017", "Product Manager", 4),
    ("Продукт", "D017", "Product Designer", 4),
    ("Продажі", "D021", "Sales Manager", 10),
    ("Підтримка", "D025", "Support Specialist", 16),
    ("Маркетинг", "D029", "Content Manager", 5),
    ("HR", "D031", "Recruiter", 3),
    ("Фінанси", "D034", "Accountant", 3),
    ("ІТ та безпека", "D003", "Infrastructure Engineer", 1),
    ("ІТ та безпека", "D003", "Security Engineer", 1),
)
TEAM = 12


def grown(staff: Sequence[dict[str, str]], size: int, since: date) -> list[dict[str, str]]:
    """The same table with as many invented people as it takes to have `size` working there."""
    rows = [dict(row) for row in staff]
    missing = size - sum(not row["last_day"] for row in rows)
    taken = {login_for(row["full_name"]) for row in rows}
    everybody = map(" ".join, product(FIRST.split(), LAST.split()))
    names = [name for name in everybody if login_for(name) not in taken]
    if missing > len(names):
        raise SystemExit(f"names for {len(names)} more people at most, asked for {missing}")
    places = [share[:3] for share in SHARES for _ in range(share[3])]
    # The same order every time, so that a table that has grown once can grow further.
    order = random.Random(34)
    order.shuffle(names)
    order.shuffle(places)
    number = max(int(row["employee_id"][1:]) for row in rows)
    seen: Counter[str] = Counter()
    leads: dict[str, str] = {}
    for index in range(max(missing, 0)):
        department, head, position = places[index % len(places)]
        number += 1
        employee_id = f"D{number:03d}"
        if seen[department] % TEAM == 0:
            leads[department] = employee_id
        seen[department] += 1
        lead = leads[department]
        name = names[index]
        rows.append(
            {
                "employee_id": employee_id, "full_name": name,
                "email": f"{login_for(name)}@dzvin.example",
                "department": department, "position": position,
                "manager_id": head if lead == employee_id else lead,
                "start_date": since.isoformat(), "last_day": "",
            }
        )  # fmt: skip
    return rows
