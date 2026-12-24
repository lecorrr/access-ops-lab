"""The scenes of the day. Each one acts on the pages and then asks the service itself."""

import csv
import secrets
import subprocess
import sys
from datetime import datetime, timedelta

from accessops.connectors.grafana import GrafanaPassword
from accessops.core.logins import login_for
from tests.day.lab import ROOT, Lab
from tests.day.people import SECOND_FACTOR, Colleague, Memory
from tests.day.story import Story

OPERATOR, OWNER, SECURITY = "artur.zinchenko", "taras.melnyk", "roman.bondar"
MANAGER = "olha.sydorenko"
NEWCOMERS = (
    "Остап Згурський", "Соломія Ґалаґан", "Юрій Їжакевич", "Марта Щербина", "Лук'ян Жук",
    "Єва Яцків", "Зіна Розгон",
)  # fmt: skip
FIRST_TO_LEAVE = "vira.ostapchuk"  # afterwards it is whoever the day before took on
ACCOUNTS = ("Keycloak", "Gitea", "Grafana", "Mattermost")
SITE = "api.dzvin.example"


class Day:
    def __init__(self, lab: Lab, story: Story, memory: Memory) -> None:
        self.lab, self.story, self.memory = lab, story, memory
        self.zone = lab.company.about.timezone
        self.operator = self._colleague(OPERATOR)
        staff = {row["email"].partition("@")[0]: row for row in lab.staff()}
        taken_on = [login_for(name) for name in NEWCOMERS if login_for(name) in staff]
        still_here = [login for login in taken_on if not staff[login]["last_day"]]
        if len(taken_on) == len(NEWCOMERS):
            raise SystemExit("усіх новачків уже наймали; почніть лабораторію з початку: make clean")
        self.newcomer_name = NEWCOMERS[len(taken_on)]
        self.newcomer = self._colleague(login_for(self.newcomer_name))
        self.leaver = self._colleague(still_here[-1] if still_here else FIRST_TO_LEAVE)
        self.chats: dict[str, str] = {}  # login -> the token of a session in Mattermost

    def _colleague(self, login: str) -> Colleague:
        return Colleague(login, self.lab, self.story, self.memory)

    def today(self) -> datetime:
        return datetime.now(self.zone)

    def play(self) -> None:
        self.morning()
        self.joiner()
        self.admin_for_a_day()
        self.stranger()
        self.service_goes_down()
        self.new_password_for_a_service()
        self.copy_and_restore()
        self.certificate()
        self.licences()
        self.incident()
        self.leaver_goes()
        self.evening()

    # --- getting in

    def _comes_in(self, who: Colleague) -> None:
        if who.sign_in():
            return
        password = self._console_password(who) if who is self.operator else self._handed_over(who)
        if not who.sign_in(password):
            raise RuntimeError(f"{who.login}: the first password was refused")

    def _console_password(self, who: Colleague) -> str:
        """For the first operator nobody else can open an envelope yet."""
        hand_over = ("exec", "-T", "web", "accessops", "hand-over", who.login)

        def printed() -> str:
            try:
                return self.lab.compose(*hand_over)
            except RuntimeError as error:
                if "no unopened" not in str(error):
                    raise
                return ""

        if password := printed():
            return password
        self.lab.compose("exec", "-T", "runner", "accessops", "new-password", who.login)
        return self.story.until("пароль із консолі", printed)

    def _handed_over(self, who: Colleague) -> str:
        """The operator reads the password out to them."""
        if not self.operator.open("/envelopes/").row(who.login):
            self.operator.open(f"/people/{who.login}/")
            self.operator.order("Новий перший пароль", beside="Keycloak")
            self.operator.open("/envelopes/")
        self.operator.press("Показати пароль", beside=who.login)
        return self.operator.shown_password()

    def _settles_in(self, who: Colleague) -> None:
        """Opens the envelopes and signs in to the services with what is in them."""
        self._comes_in(who)
        chosen = self.memory.get(who.login, "gitea")
        if not (chosen and self.lab.gitea_knows(who.login, chosen)):
            chosen = secrets.token_urlsafe(18)
            self.lab.enter_gitea(who.login, self._from_envelope(who, "Gitea"), chosen)
            self.memory.put(who.login, "gitea", chosen)
        first = self.memory.get(who.login, "mattermost")
        session = first and self.lab.enter_mattermost(who.login, first)
        if not session:  # a new person, or a restore from an old copy has made the account anew
            first = self._from_envelope(who, "Mattermost")
            self.memory.put(who.login, "mattermost", first)
            session = self.lab.enter_mattermost(who.login, first)
        self.chats[who.login] = session

    def _from_envelope(self, who: Colleague, service: str) -> str:
        def waits() -> bool:
            blocks = who.open("/mine/").blocks["li"]
            return any(one.startswith(service) for one in blocks)

        if not waits():
            self.operator.open(f"/people/{who.login}/")
            self.operator.order("Новий перший пароль", beside=service)
            self.story.until(f"конверт для {service}", waits)
        who.press("Показати пароль", beside=service)
        return who.shown_password()

    # --- the scenes

    def morning(self) -> None:
        self.story.scene("Початок зміни: Артур Зінченко, Infrastructure Engineer")
        self._comes_in(self.operator)
        self.story.proves(SECOND_FACTOR in self.operator.asked_for, "без другого фактора не ввійти")
        tiles = self.operator.open("/").blocks["li"]
        shift = [one for one in tiles if one[:1].isdigit()][:5]
        self.story.tell(f"На сторінці «Сьогодні»: {', '.join(shift)}")

    def joiner(self) -> None:
        who, email = self.newcomer, f"{self.newcomer.login}@{self.lab.company.about.domain}"
        self.story.scene(f"Нова людина: {self.newcomer_name}, Backend Developer")
        self.lab.hire(self.newcomer_name, email, "Backend Developer", MANAGER, self.today().date())
        self.operator.run_control("people")

        def has_accounts() -> bool:
            card = self.operator.open(f"/people/{who.login}/")
            return all(card.row(service, who.login, "працює") for service in ACCOUNTS)

        self.story.until("облікові записи", has_accounts, 90)
        self.story.proves(has_accounts(), f"за стандартом посади відкрито: {', '.join(ACCOUNTS)}")
        tasks = [row for row in self.operator.open("/tasks/").blocks["tr"] if who.login in row]
        self.story.proves(len(tasks) == 2, "сервіси без API стали завданнями: пошта й помилки")
        for _ in tasks:
            self.operator.press("Зроблено", beside=who.login, note="Створено в адмін-консолі")
        self._settles_in(who)
        self.story.proves("own password" in who.asked_for, "вхід попросив вигадати свій пароль")
        self.story.proves(
            self.lab.gitea_knows(who.login, self.memory.get(who.login, "gitea")),
            "пароль із конверта відчинив Gitea, далі там свій",
        )
        self.story.proves(
            self.lab.mattermost_knows(self.chats[who.login]), "пароль із конверта відчинив чат"
        )

    def admin_for_a_day(self) -> None:
        who = self.newcomer
        password = self.memory.get(who.login, "gitea")
        self.story.scene("Права адміністратора Gitea на один день")
        self.story.proves(
            not self.lab.gitea_knows(who.login, password)["is_admin"], "до заявки прав немає"
        )
        who.open("/services/gitea/ask/")
        page = who.press(
            "Подати заявку", role="admin", days="1", reason="Перенести вебхуки на нову адресу CI"
        )
        request = page.address.partition(self.lab.address("desk"))[2]
        for login, words in ((OWNER, "Погоджую на день"), (SECURITY, "Без зауважень")):
            voice = self._colleague(login)
            self._comes_in(voice)
            self.story.proves(
                voice.open("/").row("Gitea", self.newcomer_name), f"заявка чекає на {login}"
            )
            voice.open(request)
            voice.press("Погодити", note=words)

        def is_admin() -> bool:
            return bool(self.lab.gitea_knows(who.login, password)["is_admin"])

        self.story.until("права в Gitea", is_admin, 90)
        self.story.proves(is_admin(), "після двох погоджень Gitea каже: адміністратор")
        self.story.proves(
            "діє до" in who.open(request).text, "строк записано, наступного дня права зникнуть самі"
        )
        who.open("/mine/")
        who.press("Більше не потрібен", beside="Gitea", note="Вебхуки перенесено")
        self.story.until("права забрано", lambda: not is_admin(), 90)
        self.story.proves(not is_admin(), "віддав раніше, і Gitea каже: звичайний користувач")

    def stranger(self) -> None:
        login = f"temp-{self.today():%H%M%S}"
        password = secrets.token_urlsafe(18)
        self.story.scene("Обліковий запис, про який ніхто не казав")
        self.lab.make_admin_behind_the_desk(login, password)
        self.story.proves(
            self.lab.gitea_knows(login, password)["is_admin"],
            f"у Gitea з'явився адміністратор {login} повз службу доступів",
        )
        self.operator.run_control("access")
        self.story.proves(self.operator.open("/findings/").row(login), "звірка його побачила")
        self.operator.order("Закрити доступ", beside=login)
        self.story.proves(
            not self.lab.gitea_knows(login, password), "оператор закрив, вхід більше не працює"
        )

    def service_goes_down(self) -> None:
        self.story.scene(
            "Gitea перестає відповідати. Моніторинг спершу переконується, що це не мить"
        )
        self.lab.compose("stop", "gitea")

    def new_password_for_a_service(self) -> None:
        self.story.scene("Заміна пароля, з яким служба ходить у Grafana")
        old = self.lab.kept_password("ops/services/grafana")
        self.operator.open("/credentials/")
        self.operator.order("Змінити зараз", beside="у Grafana")
        grafana = GrafanaPassword(self.lab.address("grafana"), "desk")
        # The new one first: five wrong passwords in five minutes and Grafana refuses the right
        # one too. Two days played one right after the other come close to that.
        self.story.proves(
            grafana.works(self.lab.kept_password("ops/services/grafana")), "новий пароль працює"
        )
        self.story.proves(not grafana.works(old), "старий Grafana більше не приймає")

    def copy_and_restore(self) -> None:
        self.story.scene("Резервна копія Mattermost і відновлення з неї")
        self.operator.open("/backups/")
        self.operator.order("Зробити копію", beside="Mattermost")
        self.operator.open("/backups/")
        result = self.operator.order("Пробно відновити", beside="Mattermost")
        self.story.proves("збіглося" in result, result.partition("зроблено ")[2])

    def certificate(self) -> None:
        self.story.scene(f"Сертифікат {SITE} закінчується")
        self.story.tell(self.operator.open("/deadlines/").row(SITE)[:75])
        script = [sys.executable, "scripts/make_certificates.py", "--renew"]
        subprocess.run(script, cwd=ROOT, check=True, capture_output=True)
        self.lab.compose("restart", "outside")
        self.operator.run_control("renewals")
        until = self.today() + timedelta(days=90)
        self.story.proves(
            self.operator.open("/deadlines/").row(SITE, f"{until:%d.%m.%Y}"),
            f"після продовження служба прочитала із сервера нову дату: {until:%d.%m.%Y}",
        )

    def licences(self) -> None:
        self.story.scene("Звірка ліцензій CRM")
        old, fresh = self._crm_lists()
        self.operator.open("/tasks/")
        self.operator.upload("/services/crm/users/", "crm.csv", old)
        self.story.proves(
            "denys.savenko" in self._to_do_in("CRM"),
            "у вивантаженому списку є людина, яка вже не працює: завдання закрити запис",
        )
        before = self._could_save()
        self.operator.open("/tasks/")
        self.operator.upload("/services/crm/users/", "crm.csv", fresh)
        self.story.proves(
            "denys.savenko" not in self._to_do_in("CRM"),
            "запис закрили в CRM, свіжий список це довів",
        )
        after = self._could_save()
        self.story.proves(
            before != after, f"місце звільнилося: можна не платити {after} на місяць, було {before}"
        )

    def _could_save(self) -> str:
        self.operator.run_control("seats")
        words = " можна не платити"
        told = self.operator.open("/costs/").blocks["li"]
        return next(one for one in told if one.endswith(words)).removesuffix(words)

    def _by_hand(self, who: Colleague) -> list[str]:
        """Services without an API in which something is left to do for this person."""
        services = [one for one in self.lab.company.services if one.by_hand and one.roles]
        return [one.name for one in services if who.login in self._to_do_in(one.name)]

    def _to_do_in(self, service: str) -> str:
        """What the page of work by hand says about one service."""
        sections = self.operator.open("/tasks/").blocks["section"]
        return next(one for one in sections if one.startswith(service))

    def _crm_lists(self) -> tuple[str, str]:
        """What the CRM's admin page exports, before and after the leaver is closed there."""
        text = (ROOT / "stack/saas/crm.csv").read_text(encoding="utf-8")
        rows = list(csv.reader(text.splitlines()))
        if not any(row[0] == "denys.savenko" for row in rows):
            raise RuntimeError("stack/saas/crm.csv has lost its slip: uv run stack/saas.py")
        kept = [row for row in rows if row[0] != "denys.savenko"]
        return text, "\n".join(",".join(row) for row in kept) + "\n"

    def incident(self) -> None:
        self.story.scene("Інцидент")

        def alerted() -> str:
            row = self.operator.open("/incidents/").row("gitea не відповідає", "критичний")
            return "" if "сповіщення зникло" in row else row

        number = self.story.until("інцидент про Gitea", alerted, 240).split()[0]
        page = self.operator.open(f"/incidents/{number}/")
        self.story.proves(
            "Перший крок" in page.text and "Інструкція" in page.text,
            f"сповіщення стало інцидентом №{number} із першим кроком та інструкцією",
        )
        self.operator.press("Взяти собі")
        self.operator.press(
            "Записати", note="docker compose ps: контейнер зупинено, у журналі помилок немає"
        )
        self.lab.compose("start", "gitea")
        self.story.until(
            "Gitea знову працює",
            lambda: "Сповіщення зникло" in self.operator.open(f"/incidents/{number}/").text, 240,
        )  # fmt: skip
        self.operator.press("Закрити інцидент", note="Контейнер зупинили вручну й забули запустити")
        self.story.proves(
            "закрито" in self.operator.open(f"/incidents/{number}/").text,
            f"інцидент №{number} закрито із записаною причиною",
        )

    def leaver_goes(self) -> None:
        who = self.leaver
        self.story.scene(f"Звільнення: {who.login}")
        self._settles_in(who)
        password = self.memory.get(who.login, "gitea")
        self.story.proves(
            self.lab.gitea_knows(who.login, password)
            and self.lab.mattermost_knows(self.chats[who.login]),
            "зранку людина ще всюди заходить",
        )
        self.operator.open(f"/people/{who.login}/")
        self.operator.press(
            "Закрити весь доступ", note="Останній день сьогодні, техніку здано; просить керівник"
        )
        # One service after the other, so each is asked until it is its turn.
        self.story.until(
            "закриття в Gitea", lambda: not self.lab.gitea_knows(who.login, password), 90
        )
        self.story.proves(True, "пароль Gitea більше не працює")
        self.story.until(
            "закриття в чаті",
            lambda: not self.lab.mattermost_knows(self.chats[who.login]), 90,
        )  # fmt: skip
        self.story.proves(True, "відкрита сесія в чаті померла")
        self.story.proves(not who.sees("/mine/"), "служба доступів людину більше не пускає")
        for service in self._by_hand(who):
            self.operator.press("Зроблено", beside=who.login, note="Заблоковано в адмін-консолі")
            self.story.tell(f"{service}: закрито руками й позначено")
        email = next(
            row["email"] for row in self.lab.staff() if row["email"].startswith(f"{who.login}@")
        )
        self.lab.ends_work(email, self.today().date())
        self.memory.forget(who.login)

    def evening(self) -> None:
        self.story.scene("Кінець зміни")
        self.operator.open("/")
        self.operator.press("Надіслати підсумок зміни в канал")
        self.story.until(
            "підсумок у чаті", lambda: "Підсумок зміни" in self.lab.newest_in_channel()
        )
        _, title, rest = self.lab.newest_in_channel().partition("**Підсумок зміни")
        for line in f"{title}{rest}".splitlines():
            self.story.tell(line)
        self.story.proves(True, "наступна зміна бачить це в каналі it-desk")
