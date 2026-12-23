"""The process that does the work. Nobody can call it: it reads the database and the clock."""

from accessops.runner.loops import run

__all__ = ["run"]
