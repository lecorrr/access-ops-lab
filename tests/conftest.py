from pathlib import Path

import pytest
from pytest_django.plugin import DjangoDbBlocker

from accessops.registers.models import Person
from tests.world import World, forget_everything


@pytest.fixture
def empty(db: None) -> None:
    """No rows at all, whatever the tests before this one have left."""
    forget_everything()


@pytest.fixture
def world(empty: None, tmp_path: Path) -> World:
    """People are known; nobody has access yet."""
    world = World(tmp_path)
    world.sync()
    return world


@pytest.fixture(scope="session")
def settled_once(
    django_db_setup: None,
    django_db_blocker: DjangoDbBlocker,
    tmp_path_factory: pytest.TempPathFactory,
) -> World:
    """Settling takes hundreds of queries, so it is done once and its rows stay."""
    world = World(tmp_path_factory.mktemp("settled"))
    with django_db_blocker.unblock():
        forget_everything()
        world.settle()
    return world


@pytest.fixture
def settled(settled_once: World, db: None, tmp_path: Path) -> World:
    """Everybody has what the standard gives them."""
    if Person.objects.exists():
        return settled_once.copy_to(tmp_path)
    # A test with real transactions ran before and emptied the tables behind itself.
    world = World(tmp_path)
    world.settle()
    return world
