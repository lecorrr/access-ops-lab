"""Play the day, or say how to sign in as one of its people. Started by make day and make who."""

import argparse
import sys
import time

from tests.browser import CODE_SECONDS, one_time_code
from tests.day.lab import Lab
from tests.day.people import SECOND_FACTOR, Memory
from tests.day.scenes import OPERATOR, Day
from tests.day.story import Story


def show(memory: Memory, login: str) -> int:
    password = memory.get(login, "password")
    if not password:
        print(f"{login} не входив у цій лабораторії: спершу make day", file=sys.stderr)
        return 1
    print(f"логін:  {login}\nпароль: {password}")
    if secret := memory.get(login, SECOND_FACTOR):
        left = CODE_SECONDS - int(time.time()) % CODE_SECONDS
        print(f"код:    {one_time_code(secret.encode())} (ще {left} с)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.day", description=__doc__)
    parser.add_argument(
        "--who", metavar="LOGIN", nargs="?", const=OPERATOR,
        help="print the password and the one-time code of somebody who was in the day",
    )  # fmt: skip
    chosen = parser.parse_args()
    memory = Memory()
    if chosen.who:
        return show(memory, chosen.who)
    lab = Lab()
    story = Story(lab.company.about.timezone)
    try:
        Day(lab, story, memory).play()
        story.ends()
    finally:
        # One scene stops it, and a day that breaks off must not leave it like that.
        lab.compose("start", "gitea")
        lab.http.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
