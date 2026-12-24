"""What the day prints, and how it waits."""

import time
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo


class Story:
    def __init__(self, zone: ZoneInfo) -> None:
        self._zone = zone
        self._started = time.monotonic()
        self.proved = 0

    def scene(self, title: str) -> None:
        print(f"\n{datetime.now(self._zone):%H:%M:%S}  {title}", flush=True)

    def tell(self, text: str) -> None:
        print(f"            {text}", flush=True)

    def proves(self, fact: object, text: str) -> None:
        """A check of something that happened, best in the service it happened in."""
        if not fact:
            raise AssertionError(f"не підтвердилося: {text}")
        self.proved += 1
        print(f"          ✓ {text}", flush=True)

    def until[Found](self, what: str, look: Callable[[], Found], seconds: float = 60) -> Found:
        """Look every second until there is something to see."""
        deadline = time.monotonic() + seconds
        while not (found := look()):
            if time.monotonic() > deadline:
                raise TimeoutError(f"за {seconds:.0f} с не дочекалися: {what}")
            time.sleep(1)
        return found

    def ends(self) -> None:
        minutes, seconds = divmod(int(time.monotonic() - self._started), 60)
        print(f"\nДень зіграно за {minutes} хв {seconds} с, підтверджено: {self.proved}.")
