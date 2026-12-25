#!/usr/bin/env python3
"""Is there memory left for the lab? make up asks this before anything else.

    uv run stack/memory.py     fails if there is too little, and names what uses it

A computer that runs out of memory halfway through a start stops answering, or ends programs that
have nothing to do with the lab.
"""

import json
import math
import re
import subprocess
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
PATIENCE = 60  # seconds; everything is slow on a computer without memory


def available() -> int:
    """What programs can still have, in bytes. Caches that the kernel can drop are a part of it."""
    found = re.search(r"^MemAvailable:\s+(\d+) kB$", MEMINFO.read_text(), re.MULTILINE)
    if not found:
        raise ValueError(f"{MEMINFO} does not say what is available")
    return int(found[1]) * 1024


def in_bytes(used: str) -> int:
    """What stats says: 612.5MiB, or two dashes for a container that has just stopped."""
    if used == "--":
        return 0
    found = re.fullmatch(rf"(\d+(?:\.\d+)?)({'|'.join(UNITS)})", used)
    if not found:
        raise ValueError(f"stats says {used!r}, and that is no amount of memory")
    return int(float(found[1]) * UNITS[found[2]])


def added_up(stats: str, stops: dict[str, str]) -> Counter[str]:
    """What the containers use, by the command that stops them."""
    used = Counter[str]()
    for row in stats.splitlines():
        name, usage = row.split("\t")
        if name in stops:  # or it has started since the list was made
            used[stops[name]] += in_bytes(usage.split(" / ")[0])
    return used


def used_in_docker() -> Counter[str]:
    stops = {}
    label = '{{.Names}}\t{{.Label "com.docker.compose.project"}}'
    for row in docker("ps", "--format", label).splitlines():
        name, project = row.split("\t")
        stops[name] = f"docker compose -p {project} stop" if project else f"docker stop {name}"
    return added_up(docker("stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}"), stops)


def podman(*arguments: str) -> str:
    """Nothing if it does not answer: the rest of the message is needed all the same."""
    try:
        return subprocess.run(
            ["podman", *arguments], capture_output=True, text=True, check=True, timeout=PATIENCE
        ).stdout
    except FileNotFoundError:
        return ""  # this computer has none
    except subprocess.CalledProcessError as error:
        why = error.stderr.strip()
    except subprocess.TimeoutExpired:
        why = f"no answer in {PATIENCE} seconds"
    print(f"podman {arguments[0]}: {why}", file=sys.stderr)
    return ""


def used_in_podman() -> Counter[str]:
    """What systemd runs there it also starts again, so it has to be the one that stops it."""
    stops = {}
    for container in json.loads(podman("ps", "--format", "json") or "[]"):
        name = container["Names"][0]
        unit = (container["Labels"] or {}).get("PODMAN_SYSTEMD_UNIT")
        stops[name] = f"systemctl --user stop {unit}" if unit else f"podman stop {name}"
    if not stops:
        return Counter()
    usage = "{{.Name}}\t{{.MemUsageBytes}}"
    return added_up(podman("stats", "--no-stream", "--format", usage), stops)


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
    named = others.most_common(LARGEST)
    if named:
        # Not said of a single container: one that was started with --rm loses its data.
        lines.append("What others use, and what stops them. A stopped project keeps its data:")
        lines += [f"  {size / GIB:4.1f} GiB  {stops}" for stops, size in named]
    if rest := others.total() - sum(size for _, size in named):
        lines.append(f"  {rest / GIB:4.1f} GiB  in {len(others) - len(named)} smaller ones")
    lines += [
        "All programs, the largest first: ps -eo rss,comm --sort=-rss | head",
        "To start the lab all the same: make up ANYWAY=1",
    ]
    return "\n".join(lines)


def main() -> int:
    if not MEMINFO.exists():
        return 0  # not Linux, and there Docker runs in a machine with a limit of its own
    free = available()
    if free >= NEEDED:
        return 0
    others = used_in_docker()
    own = others.pop(f"docker compose -p {LAB} stop", 0)
    if free + own >= NEEDED:
        return 0
    print(refusal(free, own, others + used_in_podman()), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
