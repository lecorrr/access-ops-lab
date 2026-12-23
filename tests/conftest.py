from pathlib import Path

import pytest

from tests.world import World


@pytest.fixture
def world(db: None, tmp_path: Path) -> World:
    """People are known; nobody has access yet."""
    world = World(tmp_path)
    world.sync()
    return world


@pytest.fixture
def settled(world: World) -> World:
    """Everybody has what the standard gives them."""
    world.settle()
    return world
