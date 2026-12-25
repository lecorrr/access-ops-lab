"""The same desk with more people at it. Every scene measures something and holds it to a promise.

Nothing here knows how the desk is built: people come through the HR table and the sign-in page,
alerts through Alertmanager, and what became of them is read in the register.
"""

import time
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial

import httpx

from tests.day.lab import Lab
from tests.day.people import Colleague, Door, Memory, Refused
from tests.day.scenes import OPERATOR
from tests.day.story import Story
from tests.load.crowd import grown
from tests.load.visits import Look, Waits, unfinished, visit

ALERTMANAGER = "http://localhost:8406/api/v2/alerts"
ALERTS = 500
AT_ONCE = 50  # people who sign in at the same moment
READS_SECONDS = 5  # how long somebody looks at a page
PAGES_A_SECOND = 40  # with more people than this allows, each of them reads for longer
IMPATIENT = 30  # people who open the next page as soon as they have one
UNFINISHED = 200  # requests that somebody has begun and never ends
PROMISED_MS = 1000  # for 95 pages of 100; the alert DeskSlow says the same


@dataclass(frozen=True, slots=True)
class Run:
    """One run of a regular duty, as the register has it."""

    seconds: float
    summary: str


class Load:
    def __init__(self, lab: Lab, story: Story, memory: Memory, size: int) -> None:
        self.lab, self.story, self.memory, self.size = lab, story, memory, size
        self._connections: list[httpx.Client] = []
        self.operator = self._colleague(OPERATOR)
        self.door = Door(self.operator)
        self.people: list[Colleague] = []
        self.broken: list[str] = []

    def _colleague(self, login: str) -> Colleague:
        # People who come at the same time need a connection each.
        self._connections.append(httpx.Client(timeout=60, trust_env=False))
        return Colleague(login, self.lab, self.story, self.memory, self._connections[-1])

    def run(self) -> None:
        self.door.lets_in(self.operator)
        self.growth()
        self.nothing_to_change()
        self.everybody_signs_in()
        self.everybody_reads()
        self.nobody_waits()
        self.others_never_finish()
        self.flood()

    def close(self) -> None:
        for connection in self._connections:
            connection.close()

    def _promises(self, kept: object, text: str) -> None:
        """Unlike in the day, the others are still worth measuring when one is broken."""
        self.story.tell(f"{'✓' if kept else '✗'} {text}")
        if not kept:
            self.broken.append(text)

    # --- the scenes

    def growth(self) -> None:
        staff = self.lab.staff()
        table = grown(staff, self.size, datetime.now(self.lab.company.about.timezone).date())
        came = len(table) - len(staff)
        self.story.scene(f"Через таблицю HR приходить людей: {came}")
        if not came:
            return
        self.lab.save_staff(table)
        # Whoever comes makes the desk look at the accounts without waiting for its turn.
        people, access = self._duties("people", "access")
        self.story.tell(f"реєстр: {people.seconds:.1f} с, {people.summary}")
        self.story.tell(f"записи: {access.seconds:.1f} с, {access.summary}")

    def nothing_to_change(self) -> None:
        self.story.scene("Звірка всіх сервісів, коли міняти нічого")
        before = self._written()
        [run] = self._duties("access")
        self.story.tell(f"{run.seconds:.1f} с, {run.summary}")
        self._promises(self._written() == before, "у журналі й завданнях нічого не додалося")

    def everybody_signs_in(self) -> None:
        working = self.lab.table(
            "SELECT login, login IN (SELECT actor FROM journal_entries WHERE action = 'signed_in')"
            " FROM people WHERE closes_at IS NULL ORDER BY id"
        )
        # Whoever runs the lab may have signed in as one of them, and keeps that password.
        own = [
            login
            for login, been_in in working
            if been_in == "t" and not self.memory.get(login, "password")
        ]
        self.people = [
            self._colleague(login) for login, _ in working if login not in {OPERATOR, *own}
        ]
        self.story.scene(f"Входять {len(self.people)} людей, по {AT_ONCE} одночасно")
        if own:
            self.story.tell(f"без тих, хто вже ввійшов сам: {', '.join(own)}")
        new = [who.login for who in self.people if not self.memory.get(who.login, "password")]
        began = time.monotonic()
        for login in new:
            # An envelope opens only once. What was in it is written down before the next one, so
            # that a test which is broken off here can begin again without new passwords for all.
            self.memory.put(login, "password", self.door.first_password(login))
        if new:
            took = time.monotonic() - began
            self.story.tell(f"перших паролів видано: {len(new)} за {took:.0f} с")
        began = time.monotonic()
        with ThreadPoolExecutor(AT_ONCE) as pool:
            looks = list(pool.map(_signs_in, self.people))
        self._tell(looks, time.monotonic() - began, "входів")
        self._promises(not _problems(looks), f"увійшли всі {_problems(looks)}".strip())

    def everybody_reads(self) -> None:
        reads = max(READS_SECONDS, len(self.people) / PAGES_A_SECOND)
        self.story.scene(f"Усі одразу, кожен відкриває сторінку раз на {reads:.0f} с")
        self._in_time(self._visit(self.people, reads, 30 + reads))

    def nobody_waits(self) -> None:
        impatient = self.people[:IMPATIENT]
        self.story.scene(f"Межа: {len(impatient)} людей відкривають сторінку за сторінкою")
        self._visit(impatient, 0, 20)

    def others_never_finish(self) -> None:
        """A phone that has lost its network does the same, one connection at a time."""
        self.story.scene(f"Ще {UNFINISHED} відвідувачів почали запит і замовкли")
        with unfinished(self.operator.desk, UNFINISHED):
            self._in_time(self._visit(self.people[:IMPATIENT], 2, 20))

    def flood(self) -> None:
        alert = f"LoadTest{datetime.now(UTC):%H%M%S}"
        ours = f"FROM incidents WHERE alert = '{alert}'"

        def count(which: str) -> int:
            return int(self.lab.table(f"SELECT count(*) {ours} AND {which}")[0][0])

        self.story.scene(f"Одразу {ALERTS} сповіщень")
        began = time.monotonic()
        self._alert(alert, timedelta(hours=1))
        self._until_all(lambda: count("closed_at IS NULL"))
        took, arrived = time.monotonic() - began, count("closed_at IS NULL")
        self._promises(arrived == ALERTS, f"інцидентів {arrived} із {ALERTS}, за {took:.0f} с")
        told = f"SELECT count(*) FROM notices WHERE text LIKE '%{alert}%'"
        self.story.tell(f"повідомлень у канал: {self.lab.table(told)[0][0]}")

        self._alert(alert, timedelta(seconds=-1))
        self._until_all(lambda: count("calmed_at IS NOT NULL"))
        [[number]] = self.lab.table(f"SELECT min(id) {ours}")
        self.operator.open(f"/incidents/{number}/")
        self.operator.press("Закрити всі такі самі", note="Навантажувальний тест")
        self._promises(not count("closed_at IS NULL"), "усі закрито одним натисканням")

    # --- how it is done

    def _duties(self, asked: str, *led_to: str) -> list[Run]:
        """Ask for a regular duty; how it went, and how those went that it led to."""
        [[newest]] = self.lab.table("SELECT coalesce(max(id), 0) FROM control_runs")
        self.lab.compose("exec", "-T", "runner", "accessops", "ask", asked)

        def finished(control: str) -> list[list[str]]:
            return self.lab.table(
                "SELECT extract(epoch FROM finished_at - started_at), summary FROM control_runs"
                f" WHERE control = '{control}' AND id > {newest} AND finished_at IS NOT NULL"
                " ORDER BY id LIMIT 1"
            )

        runs = []
        for control in (asked, *led_to):
            [[seconds, summary]] = self.story.until(
                f"перевірка {control}", partial(finished, control), 120 + self.size
            )
            runs.append(Run(float(seconds), summary))
        return runs

    def _written(self) -> list[list[str]]:
        """How much a comparison has written down so far."""
        return self.lab.table(
            "SELECT (SELECT count(*) FROM journal_entries WHERE action LIKE 'account.%'"
            " OR action LIKE 'task.%'), (SELECT count(*) FROM access_steps)"
        )

    def _visit(self, people: Sequence[Colleague], reads: float, seconds: float) -> list[Look]:
        looks = visit(people, [self.operator], reads, seconds)
        self._tell(looks, seconds, "сторінок")
        self._promises(not _problems(looks), f"відкрилися всі {_problems(looks)}".strip())
        return looks

    def _in_time(self, looks: Sequence[Look]) -> None:
        within = Waits.of(looks).most < PROMISED_MS
        self._promises(within, f"95 сторінок зі 100 швидші за {PROMISED_MS / 1000:.0f} с")

    def _tell(self, looks: Sequence[Look], seconds: float, what: str) -> None:
        waits = Waits.of(looks)
        self.story.tell(
            f"{what}: {waits.looks} за {seconds:.0f} с, {waits.looks / seconds:.1f} на секунду; "
            f"половина за {waits.half:.0f} мс, 95 зі 100 за {waits.most:.0f} мс, "
            f"найдовше {waits.longest:.0f} мс"
        )

    def _alert(self, name: str, lasts: timedelta) -> None:
        now = datetime.now(UTC)
        alerts = [
            {
                "labels": {
                    "alertname": name, "service": "server", "severity": "warning",
                    "instance": f"node-{number:04d}.dzvin.example:9100",
                },
                "annotations": {
                    "summary": f"{name}: node-{number:04d} не відповідає.",
                    "first_step": "Це навантажувальний тест, робити нічого не треба.",
                    "runbook": "monitoring",
                },
                "startsAt": (now - timedelta(minutes=5)).isoformat(),
                "endsAt": (now + lasts).isoformat(),
            }
            for number in range(ALERTS)
        ]  # fmt: skip
        self.lab.http.post(ALERTMANAGER, json=alerts).raise_for_status()

    def _until_all(self, count: Callable[[], int]) -> None:
        """Alertmanager sends the first of a group soon and the rest a minute later."""
        deadline = time.monotonic() + 180
        while count() < ALERTS and time.monotonic() < deadline:
            time.sleep(1)


def _problems(looks: Sequence[Look]) -> str:
    kinds = Counter(one.problem for one in looks if one.problem)
    return ", ".join(f"{problem}: {count}" for problem, count in kinds.most_common(5))


def _signs_in(who: Colleague) -> Look:
    started = time.perf_counter()
    try:
        problem = "" if who.sign_in() else "refused"
    except (Refused, httpx.HTTPError) as error:
        problem = f"{type(error).__name__}: {error}"[:200]
    return Look("sign-in", time.perf_counter() - started, problem)
