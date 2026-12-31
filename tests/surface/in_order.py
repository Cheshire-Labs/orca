"""The cases of a surface module build on each other, so each one checks that the cases before it ran first.

A standalone case needs only its world, so it may run alone.
"""

from collections.abc import Collection, Sequence


class InOrder:
    def __init__(self, worlds: Sequence[str], standalone: Collection[int] = ()) -> None:
        self._worlds = list(worlds)
        self._standalone = set(standalone)
        self._ran: set[int] = set()

    def start(self, index: int) -> None:
        if index in self._standalone:
            self._ran.add(index)
            return
        world = self._worlds[index]
        missing = [i for i in range(index) if self._worlds[i] == world and i not in self._ran]
        self._ran.add(index)
        assert not missing, (
            f"case {index} needs the cases before it in the {world!r} world to run first in this process, "
            f"and {len(missing)} did not (first: case {missing[0]}). Run the whole module, on one worker."
        )
