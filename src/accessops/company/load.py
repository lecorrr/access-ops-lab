"""Read the company's files. Whatever is wrong is reported with the file and the place in it."""

from collections.abc import Hashable
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from accessops.company.models import Company


class CompanyError(ValueError):
    """The files under company/ cannot be used as they are."""


class _Loader(yaml.SafeLoader):
    """YAML keeps the last of two equal keys and says nothing; here that is an error."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        keys = [key.value for key, _ in node.value]
        repeated = sorted({key for key in keys if keys.count(key) > 1})
        if repeated:
            raise yaml.constructor.ConstructorError(
                None, None, f"written twice: {', '.join(repeated)}", node.start_mark
            )
        return super().construct_mapping(node, deep)


def _read(path: Path) -> Any:
    try:
        with path.open(encoding="utf-8") as file:
            return yaml.load(file, _Loader)  # noqa: S506 - a SafeLoader with one more check
    except OSError as error:
        raise CompanyError(f"{path}: {error.strerror}") from error
    except yaml.YAMLError as error:
        raise CompanyError(f"{path}: {error}") from error


FILES = {
    "about": "company.yaml",
    "policy": "policy.yaml",
    "standards": "standards.yaml",
    "credentials": "credentials.yaml",
    "watched": "watched.yaml",
    "controls": "controls.yaml",
}


def load(directory: Path) -> Company:
    services = []
    for path in sorted((directory / "services").glob("*.yaml")):
        content = _read(path)
        if not isinstance(content, dict):
            raise CompanyError(f"{path}: expected keys and values")
        # The file name is the id, so two services cannot claim the same one.
        services.append({**content, "id": path.stem})
    raw = {name: _read(directory / file) for name, file in FILES.items()}
    try:
        return Company.model_validate({**raw, "services": services})
    except ValidationError as error:
        lines = [_describe(problem, services) for problem in error.errors()]
        raise CompanyError(f"{directory}:\n  " + "\n  ".join(lines)) from error


def _describe(problem: Any, services: list[dict[str, Any]]) -> str:
    place = [str(part) for part in problem["loc"]]
    unknown = problem["type"] == "extra_forbidden"
    message = "unknown key" if unknown else problem["msg"].removeprefix("Value error, ")
    if len(place) > 1 and place[0] == "services":
        file, inside = f"services/{services[int(place[1])]['id']}.yaml", place[2:]
    elif place:
        file, inside = FILES.get(place[0], place[0]), place[1:]
    else:
        return message
    return ": ".join(part for part in (file, ".".join(inside), message) if part)
