"""What a use case raises. The messages are for the person who asked, in Ukrainian."""


class DeskError(Exception):
    """The request cannot be done, and the message tells the person why."""


class NotAllowed(DeskError):
    """This person may not do this."""


class NotFound(DeskError):
    """There is no such thing, or not for this person."""


class Busy(DeskError):
    """Another run is working on the same service."""
