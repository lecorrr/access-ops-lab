"""The whole register as one Markdown page, for people who read the repository."""

from collections.abc import Iterable, Iterator

from accessops.company import words
from accessops.company.models import Company, Pair
from accessops.core.access import Entitlement


def register_page(company: Company) -> str:
    """The same register always gives the same text, so a check can tell when it is stale."""
    parts = [
        f"# Реєстр компанії «{company.about.name}»",
        "Сторінку створено з файлів у `company/`, тож руками її не змінюють: після зміни в "
        "реєстрі виконайте `make docs`. Компанія, люди й ціни вигадані.",
        *_services(company),
        *_access(company),
        *_credentials(company),
        *_money_and_dates(company),
        *_backups(company),
        *_duties(company),
    ]
    return "\n\n".join(parts) + "\n"


def _table(heads: Iterable[str], rows: Iterable[Iterable[str]]) -> str:
    lines = [list(heads), *(list(row) for row in rows)]
    lines.insert(1, ["---"] * len(lines[0]))
    return "\n".join(f"| {' | '.join(cell.replace('|', '/') for cell in line)} |" for line in lines)


def _pair(one: Pair) -> str:
    return f"{one.owner}, {one.deputy}"


def _services(company: Company) -> Iterator[str]:
    yield "## Сервіси"
    yield _table(
        ("Сервіс", "Для чого", "Де працює", "Власник, заступник", "Важливість", "Дані",
         "Доступи веде"),
        (
            (
                f"[{one.name}](runbooks/{one.runbook}.md)", one.what_for, words.KINDS[one.kind],
                _pair(one), words.CRITICALITY[one.criticality], words.DATA[one.data],
                "—" if not one.roles else "людина" if one.by_hand else "служба сама",
            )
            for one in company.services
        ),
    )  # fmt: skip


def _access(company: Company) -> Iterator[str]:
    yield "## Ролі"
    yield _table(
        ("Сервіс", "Роль", "Що можна", "Хто погоджує", "Найдовше"),
        (
            (one.name, role.name, role.can, words.approval(role), words.longest(role))
            for one in company.services
            for role in one.roles
        ),
    )
    standards = company.standards
    yield "## Що людина отримує без заявки"
    yield (
        f"Кожен: {_given(company, standards.everyone)}. Відділи й посади, яких немає в таблиці, "
        "нічого до цього не додають."
    )
    yield _table(
        ("Відділ або посада", "Доступ"),
        (
            (name, _given(company, given))
            for name, given in (*standards.departments.items(), *standards.positions.items())
            if given
        ),
    )


def _given(company: Company, access: Iterable[Entitlement]) -> str:
    given = ((company.service(one.service), one.role) for one in access)
    return ", ".join(f"{service.name} ({service.role(role).name})" for service, role in given)


def _credentials(company: Company) -> Iterator[str]:
    yield "## Паролі, токени й ключі"
    yield "Самих значень тут немає: лише де кожне лежить, хто відповідає й коли його міняти."
    yield _table(
        ("Що", "Де лежить", "Хто користується", "Власник, заступник", "Міняти", "Як"),
        (
            (
                one.name, one.kept_in, one.used_by, _pair(one),
                f"кожні {words.count(one.rotate_every_days, 'день,дні,днів')}",
                "служба сама" if one.how_to is None else one.how_to,
            )
            for one in company.credentials
        ),
    )  # fmt: skip


def _money_and_dates(company: Company) -> Iterator[str]:
    yield "## Підписки"
    yield _table(
        ("Сервіс", "Ціна", "Поновлюється", "Як", "Звідки платимо"),
        (
            (
                one.name, words.price(one.plan), f"{one.contract.renews_on:%d.%m.%Y}",
                "саме" if one.contract.renews_itself else "вручну", one.contract.paid_from,
            )
            for one in company.services
            if one.plan is not None and one.contract is not None
        ),
    )  # fmt: skip
    yield "## Домени й сертифікати"
    yield "Дат тут немає навмисно: служба читає їх у реєстрі доменів і в самому сертифікаті."
    watched = company.watched
    yield _table(
        ("Що", "Вид", "Власник, заступник"),
        [
            *((one.name, "домен", _pair(one)) for one in watched.domains),
            *((f"{one.host}:{one.port}", "сертифікат", _pair(one)) for one in watched.certificates),
        ],
    )


def _backups(company: Company) -> Iterator[str]:
    yield "## Резервні копії"
    yield _table(
        ("Сервіс", "Бази", "Файли", "Копія не старша за", "Відновити за"),
        (
            (
                one.name, ", ".join(one.backup.databases) or "—",
                ", ".join(one.backup.files) or "—",
                words.count(one.backup.max_age_hours, "годину,години,годин"),
                words.count(one.backup.restore_within_minutes, "хвилину,хвилини,хвилин"),
            )
            for one in company.services
            if one.backup is not None
        ),
    )  # fmt: skip
    yield "Чого не копіюємо й чому:"
    yield "\n".join(
        f"- **{one.name}**: {one.no_backup_because}"
        for one in company.services
        if one.no_backup_because is not None
    )


def _duties(company: Company) -> Iterator[str]:
    yield "## Регулярні перевірки"
    yield _table(
        ("Перевірка", "Навіщо", "Коли"),
        ((one.name, one.why, words.timetable(one.when)) for one in company.controls),
    )
