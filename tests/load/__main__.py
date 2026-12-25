"""Fill the running lab with people and measure what it does. Started by make load."""

import argparse
import sys

from tests.day.lab import Lab
from tests.day.people import Memory
from tests.day.story import Story
from tests.load.scenes import UNFINISHED, Load
from tests.load.visits import allow_connections


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.load", description=__doc__)
    parser.add_argument("people", type=int, help="how many work in the company; 34 at the start")
    size = parser.parse_args().people
    # Everybody keeps one to the desk and one to the sign-in service.
    allow_connections(2 * size + UNFINISHED)
    lab = Lab()
    load = Load(lab, Story(lab.company.about.timezone), Memory(), size)
    try:
        load.run()
    finally:
        load.close()
        lab.http.close()
    print()
    for promise in load.broken:
        print(f"не дотримано: {promise}", file=sys.stderr)
    print(
        f"У лабораторії лишилося {size} людей. Чат приймає лише 250, тому перед make day чи"
        " make test-stack почніть знову з 34: make clean, make up."
    )
    return 1 if load.broken else 0


if __name__ == "__main__":
    sys.exit(main())
