#!/usr/bin/env python3
"""Fail when a network of the lab has other addresses than compose.yaml gives it.

It is so in a lab from before 0.2.1, and after a change of SUBNET in .env. Compose would move the
running containers into the new networks without their names and call that a success, and then
nobody finds anybody. Everything has to stop once instead, which --renew sees to. The data stays.
"""

import argparse
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def docker(*arguments: str) -> str:
    done = subprocess.run(
        ["docker", *arguments], cwd=ROOT, capture_output=True, text=True, check=False
    )
    if done.returncode:
        raise SystemExit(f"docker {' '.join(arguments)}: {done.stderr.strip()}")
    return done.stdout


def stop_everything() -> None:
    subprocess.run(["docker", "compose", "--profile", "tests", "down"], cwd=ROOT, check=True)


def outdated() -> list[str]:
    """The networks that are there with other addresses than they should have."""
    config = json.loads(docker("compose", "config", "--format", "json"))
    wanted = {
        network["name"]: network["ipam"]["config"][0]["subnet"]
        for network in config["networks"].values()
    }
    there = wanted.keys() & set(docker("network", "ls", "--format", "{{.Name}}").split())
    if not there:
        return []
    return sorted(
        network["Name"]
        for network in json.loads(docker("network", "inspect", *there))
        if wanted[network["Name"]] not in {one["Subnet"] for one in network["IPAM"]["Config"]}
    )


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--renew", action="store_true", help="take the lab down, if it is so")
    renew = parser.parse_args(arguments).renew
    names = outdated()
    if not names:
        return 0
    print(f"compose.yaml has other addresses now for {', '.join(names)}.", file=sys.stderr)
    if not renew:
        print("To change them stops everything once, so it comes first: make up", file=sys.stderr)
        return 1
    print("So everything stops once and starts with new networks. The data stays.")
    stop_everything()
    return 0


if __name__ == "__main__":
    sys.exit(main())
