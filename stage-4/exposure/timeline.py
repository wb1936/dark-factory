"""Sparse event-time history and the versions preceding a late observation.

The accepted high-water day never goes down. A query for 'known K' cuts the journal before
that day first exceeded K. For as_of <= K, only late scans and backdated exploit flags from
the discarded suffix can affect the result. Discovery dates handle flags. A late scan received
at high-water H can affect earlier answers only on [H - 14, H), so save that narrow window
once, before the first correction of each deployment at H. The first such window after K
has exactly the prefix we need, or is already too late to affect the requested date.
"""
from bisect import bisect_right, insort_right
from heapq import merge
from operator import itemgetter

LATENESS = 14
_day = itemgetter(0)
_moment = itemgetter(0, 1)


def _after(entries, day):
    return bisect_right(entries, day, key=_day)


class Timeline:
    __slots__ = ("views", "corrections", "events")

    def __init__(self):
        self.views = []        # (exclusive end day, snapshot)
        self.corrections = []  # (arrival day, previous suffix of views)
        self.events = []       # recent (day, serial, full inventory or configuration change)

    def at(self, current, day, known=None):
        views = self.views
        if known is not None and self.corrections and known < self.corrections[-1][0]:
            arrival, previous = self.corrections[_after(self.corrections, known)]
            if day >= arrival - LATENESS:
                views = previous
        if not views or day >= views[-1][0]:
            return current
        return views[_after(views, day)][1]

    def changing(self, current, day):
        if day and (not self.views or self.views[-1][0] < day):
            self.views.append((day, current.snapshot()))

    def rewind(self, current, day, arrival):
        """Return to just before inserting the last accepted event of `day`."""
        if not self.corrections or self.corrections[-1][0] != arrival:
            previous = self.views[_after(self.views, arrival - LATENESS):]
            if not previous or previous[-1][0] < arrival:
                previous.append((arrival, current.snapshot()))
            self.corrections.append((arrival, previous))
        first_later = _after(self.views, day)
        if first_later < len(self.views):
            current.restore(self.views[first_later][1])
            del self.views[first_later:]

    def remember(self, day, serial, value, arrival):
        # A future late insertion is last among events of its day: older/equal events
        # at the earliest admissible day never need replay, only their resulting view.
        floor = arrival - LATENESS
        if self.events and self.events[0][0] <= floor:
            del self.events[:_after(self.events, floor)]
        if day > floor:
            insort_right(self.events, (day, serial, value), key=_moment)

    def later(self, day, revisions):
        """Merge later deployment events and feed revisions by day then acceptance order."""
        return merge(self.events[_after(self.events, day):],
                     revisions[_after(revisions, day):], key=_moment)
