"""A gap in the environment stops the process with a message that names the variable."""

from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured

from accessops import settings
from accessops.web import register


def test_a_missing_value_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DESK_ANYTHING", "")
    with pytest.raises(ImproperlyConfigured, match="DESK_ANYTHING is not set"):
        settings.required("DESK_ANYTHING")


@pytest.mark.parametrize(("given", "meant"), [("true", True), ("False", False), (None, True)])
def test_a_switch_is_on_or_off(
    monkeypatch: pytest.MonkeyPatch, given: str | None, meant: bool
) -> None:
    monkeypatch.delenv("DESK_SWITCH", raising=False)
    if given is not None:
        monkeypatch.setenv("DESK_SWITCH", given)
    assert settings.flag("DESK_SWITCH", default=True) is meant


def test_a_switch_that_is_neither_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DESK_SWITCH", "yes")
    with pytest.raises(ImproperlyConfigured, match="DESK_SWITCH must be true or false, got 'yes'"):
        settings.flag("DESK_SWITCH", default=True)


def test_a_folder_that_is_not_there_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DESK_FOLDER", str(tmp_path / "gone"))
    with pytest.raises(ImproperlyConfigured, match="gone is not a folder"):
        settings.folder("DESK_FOLDER")


def test_the_pages_read_everything_before_the_first_visitor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A page process without its way into the store of envelopes must not start."""
    monkeypatch.delenv("DESK_OPENBAO_URL", raising=False)
    register.envelopes.cache_clear()
    with pytest.raises(ImproperlyConfigured, match="DESK_OPENBAO_URL is not set"):
        register.prepare()
