#!/usr/bin/env python3
"""Is there memory left for the lab? make up asks this before anything else.

    uv run stack/memory.py     fails if there is too little, and names what uses it

A computer that runs out of memory halfway through a start stops answering, or ends programs that
have nothing to do with the lab.
"""

import math
import re
import sys
from collections import Counter
from pathlib import Path

from networks import docker

MEMINFO = Path("/proc/meminfo")
LAB = "access-ops-lab"
UNITS = {"B": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30, "TiB": 2**40}
GIB = UNITS["GiB"]
# A start takes 2.1 GiB at its worst moment. The rest is for whatever else the computer does.
NEEDED = 3 * GIB
LARGEST = 10


def available() -> int:
    """What programs can still have, in bytes. Caches that the kernel can drop are a part of it."""
    found = re.search(r"^MemAvailable:\s+(\d+) kB$", MEMINFO.read_text(), re.MULTILINE)
    if not found:
        raise ValueError(f"{MEMINFO} does not say what is available")
    return int(found[1]) * 1024


def in_bytes(used: str) -> int:
    """From what docker stats says: 612.5MiB, or two dashes for a container that just stopped."""
    if used == "--":
        return 0
    found = re.fullmatch(rf"(\d+(?:\.\d+)?)({'|'.join(UNITS)})", used)
    if not found:
        raise ValueError(f"docker stats says {used!r}, and that is no amount of memory")
    return int(float(found[1]) * UNITS[found[2]])


def used_by_containers() -> Counter[str]:
    """What the running ones use, by the command that stops them."""
    label = '{{.Names}}\t{{.Label "com.docker.compose.project"}}'
    projects = dict(row.split("\t") for row in docker("ps", "--format", label).splitlines())
    used = Counter[str]()
    for row in docker("stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}").splitlines():
        name, usage = row.split("\t")
        project = projects.get(name)
        stops = f"docker compose -p {project} stop" if project else f"docker stop {name}"
        used[stops] += in_bytes(usage.split(" / ")[0])
    return used


def refusal(free: int, own: int, others: Counter[str]) -> str:
    needs = f"The lab needs {NEEDED / GIB:.1f} GiB of memory"
    left = f"only {free / GIB:.1f} GiB is available."
    # Rounded up, so that it is enough to free exactly this much.
    short = f"Free {math.ceil((NEEDED - own - free) / GIB * 10) / 10:.1f} GiB first"
    if own:
        lines = [
            f"{needs}. It has {own / GIB:.1f} GiB already, and {left}",
            f"Nothing more was started. {short}, or give back what the lab has: make down",
        ]
    else:
        lines = [f"{needs}, and {left}", f"Nothing was started. {short}."]
    named = [(size, stops) for stops, size in others.most_common(LARGEST) if size]
    if named:
        # Not said of a single container: one that was started with --rm loses its data.
        lines.append("What others use, and what stops them. A stopped project keeps its data:")
        lines += [f"  {size / GIB:4.1f} GiB  {stops}" for size, stops in named]
    lines += [
        "Programs outside Docker, the largest first: ps -eo rss,comm --sort=-rss | head",
        "To start the lab all the same: make up ANYWAY=1",
    ]
    return "\n".join(lines)


def main() -> int:
    if not MEMINFO.exists():
        return 0  # not Linux, and there Docker runs in a machine with a limit of its own
    free = available()
    if free >= NEEDED:
        return 0
    others = used_by_containers()
    own = others.pop(f"docker compose -p {LAB} stop", 0)
    if free + own >= NEEDED:
        return 0
    print(refusal(free, own, others), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
