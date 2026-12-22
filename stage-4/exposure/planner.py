"""Which upgrades go on a day's plan.

An upgrade is worth the weight it saves: that of the exposures it closes, less that of those it
newly opens. An exposure counts for its weight summed over the next `HORIZON` days, so one that is
about to become overdue already matters today. One that an upgrade would open and that no newer
release closes again counts for `STUCK_HORIZON` days, because it cannot be put right soon.

A plan spends slots, not upgrades. A slot is one plain upgrade, or one release of any other
package for every deployment that it helps. The planner fills one slot after the other with
whatever saves the most on top of the slots before it.

Deployments that run the same release of a package with the same fix-by days are planned as one
group, because an upgrade saves the same for each of them per unit of criticality.
"""
from heapq import heapify, heappop, heappush, nsmallest

from . import bundles
from .fleet import OVERDUE_FACTOR, is_plain

HORIZON = 14
STUCK_HORIZON = 30

# How many releases the planner weighs against each other for a deployment's package. Few packages
# have more that are worth a look, and with hundreds of them a plan would take too long.
SHORTLIST = 40


# What an upgrade saves --------------------------------------------------------------------------

def _opened_cost(advisory, horizon):
    """The weight, per unit of criticality, that an exposure opened today has over the horizon."""
    overdue_days = max(0, horizon - 1 - advisory.days_to_fix)
    return advisory.weight * (horizon + (OVERDUE_FACTOR - 1) * overdue_days)


def _targets(package):
    """The releases worth an upgrade, newest first: [(release, {advisory: cost of opening it},
    the sum of these costs)].

    Left out is a release that a newer one beats for every deployment: whatever is open or would
    be opened at the newer one is so at this one too, at the same cost or a higher one.
    """
    fixable = {a: _opened_cost(a, HORIZON) for a in package.advisories}
    unfixable = {a: _opened_cost(a, STUCK_HORIZON) for a in package.advisories}
    targets = []
    stuck = None
    for release in reversed(package.in_order):
        if release.yanked:
            continue
        stuck = set(release.affecting) if stuck is None else stuck.intersection(release.affecting)
        costs = {a: unfixable[a] if a in stuck else fixable[a] for a in release.affecting}
        if not any(newer.keys() <= costs.keys() and all(costs[a] >= newer[a] for a in newer)
                   for _, newer, _ in targets[-SHORTLIST:]):
            targets.append((release, costs, sum(costs.values())))
        if not costs:
            break  # nothing older can do better
    return targets


class _Choices:
    """The upgrades from one release that close something, newest first. What they newly open
    costs the same on every day; only the cost of what they close depends on the date.
    """
    def __init__(self, targets, release):
        held = release.affecting
        self.weights = [a.weight for a in held]
        self.options = []  # [(positions in `held` of what it closes, what it opens, release)]
        newer = [target for target in targets if target[0].key > release.key]
        if len(newer) > SHORTLIST:
            least = nsmallest(SHORTLIST, [total for _, _, total in newer])[-1]
            self._weigh([target for target in newer if target[2] <= least], held)
        if not self.options:
            self._weigh(newer, held)

    def _weigh(self, targets, held):
        for target, costs, total in targets:
            closed = [i for i, a in enumerate(held) if a not in costs]
            if closed:
                if len(closed) < len(held):
                    total -= sum([costs[a] for a in held if a in costs])
                self.options.append((closed, total, target))


class _Group:
    """The deployments that run one release of a package with the same fix-by days."""
    __slots__ = ("choices", "deadlines", "deployments", "start", "until", "savings")

    def __init__(self, choices, deadlines):
        self.choices = choices
        self.deadlines = deadlines
        self.deployments = []
        self.start = self.until = 0  # `savings` holds from the one day to before the other
        self.savings = None

    def update(self, day):
        """Set `savings`, [(saved per unit of criticality, release)], to what they are on `day`:
        the best first and, on a tie, the newest."""
        # An exposure's cost is flat until its fix-by day enters the horizon, and flat again
        # once it is overdue. In between it changes every day.
        until = float("inf")
        costs = []
        for deadline, weight in zip(self.deadlines, self.choices.weights):
            start = deadline - HORIZON + 1
            if day <= start:
                overdue = 0
                until = min(until, start + 1)
            elif day > deadline:
                overdue = HORIZON
            else:
                overdue = day - start
                until = day + 1
            costs.append(weight * (HORIZON + (OVERDUE_FACTOR - 1) * overdue))
        savings = [(sum([costs[i] for i in closed]) - opened, release)
                   for closed, opened, release in self.choices.options]
        if len(savings) > 1:
            savings.sort(key=_most_saved)
        self.start, self.until, self.savings = day, until, savings


def _most_saved(option):
    return -option[0]


def _groups(fleet):
    """{package id: [group]} of the exposed packages that some release would help."""
    groups = {}
    by_package = {}
    for deployment in fleet.deployments.values():
        for id, held in deployment.exposures.items():
            running = deployment.packages[id]
            package, release = running.package, running.release
            if package.targets is None:
                package.targets, package.choices = _targets(package), {}
            choices = package.choices.get(release)
            if choices is None:
                choices = package.choices[release] = _Choices(package.targets, release)
            if choices.options:
                key = choices, tuple([e.fix_by for e in held.values()])
                group = groups.get(key)
                if group is None:
                    group = groups[key] = _Group(*key)
                    by_package.setdefault(id, []).append(group)
                group.deployments.append(deployment)
    return by_package


class _Inputs:
    """What planning starts from. Good until the feed or a scan changes something. Windows,
    freezes and criticality are not part of it: they are read for each plan.
    """
    def __init__(self, fleet):
        self._groups = _groups(fleet)
        self._rosters = {}  # what may be upgraded, for the last few different sets of deployments

    def candidates(self, deployments, day):
        """(the plain candidates, {package id: the others}) when these may be upgraded."""
        key = tuple([(d, d.criticality) for d in deployments])
        if key not in self._rosters:
            if len(self._rosters) == 7:  # one for each day of a week without freezes
                self._rosters.clear()
            self._rosters[key] = self._roster(set(deployments))
        plain, shared = self._rosters[key]
        for candidates in plain, *shared.values():
            for candidate in candidates:
                group = candidate.group
                if not group.start <= day < group.until:
                    group.update(day)
                candidate.savings = group.savings
                candidate.saved, candidate.release = 0, None
        return plain, shared

    def _roster(self, upgradable):
        plain, shared = [], {}
        for id, groups in self._groups.items():
            candidates = []
            for group in groups:
                members = [d for d in group.deployments if d in upgradable]
                if members:
                    candidates.append(_Candidate(id, group, members))
            if is_plain(id):
                plain += [single for c in candidates for single in c.split()]
            elif candidates:
                shared[id] = candidates
        return plain, shared


# Filling the slots ------------------------------------------------------------------------------

class _Candidate:
    """Deployments that get the same upgrade of a package, if any: the one planned so far."""
    __slots__ = ("package", "group", "deployments", "criticality", "own_slot",
                 "savings", "saved", "release")

    def __init__(self, package, group, deployments, savings=None):
        self.package = package
        self.group = group
        self.deployments = deployments
        self.criticality = sum([d.criticality for d in deployments])
        self.own_slot = deployments[0].id if is_plain(package) else None
        self.savings = savings
        self.saved, self.release = 0, None

    def take(self, option):
        self.saved, self.release = option

    def slot(self, release):
        """What tells the slot of one upgrade from that of another."""
        return self.package, self.own_slot or release.version

    def split(self):
        return [_Candidate(self.package, self.group, [d], self.savings) for d in self.deployments]


def _ranks(candidates):
    """Tuples that order candidates of one deployment by what their best upgrade saves, most
    first. No two agree in deployment and package, so the candidates are never compared."""
    return [(-c.savings[0][0] * c.criticality, c.deployments[0].id, c.package, c)
            for c in candidates]


def _next_shared(candidates):
    """The next slot for a package: (what it saves on top of those before it, release)."""
    gains = {}
    for candidate in candidates:
        already = candidate.saved
        for saved, release in candidate.savings:
            if saved <= already:
                break
            gains[release] = gains.get(release, 0) + (saved - already) * candidate.criticality
    if not gains:
        return 0, None
    release = max(gains, key=lambda release: (gains[release], release.key))
    return gains[release], release


def _share(candidates, release):
    """Move every candidate that `release` helps more than its upgrade so far onto it."""
    for candidate in candidates:
        for option in candidate.savings:
            if option[0] < candidate.saved:
                break
            if option[1] is release:
                if option[0] > candidate.saved or candidate.release is None:
                    candidate.take(option)
                break


def _releases(candidates):
    return {c.release for c in candidates if c.release}


def _fill(plain, shared, slots):
    """Fill up to `slots` slots with upgrades that save something. Returns how many it filled."""
    filled = 0
    singles = [rank for rank in nsmallest(slots, _ranks(plain)) if rank[0] < 0]
    singles.reverse()
    queue = []
    for package, candidates in shared.items():
        gain, release = _next_shared(candidates)
        if release:
            queue.append((-gain, package, release))
    heapify(queue)
    while filled < slots and (singles or queue):
        if singles and (not queue or singles[-1][0] <= queue[0][0]):
            single = singles.pop()[-1]
            single.take(single.savings[0])
            filled += 1
            continue
        _, package, release = heappop(queue)
        candidates = shared[package]
        before = len(_releases(candidates))
        _share(candidates, release)
        filled += len(_releases(candidates)) - before  # an earlier slot may have become empty
        gain, release = _next_shared(candidates)
        if release:
            heappush(queue, (-gain, package, release))
    return filled


def _harmless(deployments, taken, count):
    """Up to `count` upgrades from one release without known advisories to another, each of
    which takes a slot of its own."""
    found = []
    best = {}
    for deployment in deployments:
        for id, running in deployment.packages.items():
            if len(found) == count:
                return found
            release = running.release
            if release.affecting:
                continue
            if release not in best:
                newer = running.package.upgrades_from(release)
                best[release] = next((r for r in reversed(newer) if not r.affecting), None)
            if best[release]:
                candidate = _Candidate(id, None, [deployment])
                slot = candidate.slot(best[release])
                if slot not in taken:
                    taken.add(slot)
                    candidate.take((0, best[release]))
                    found.append(candidate)
    return found


def _complete(candidates, deployments, free):
    """What to add to a plan with `free` slots left, so that it may stop there (§1, rule 4).

    Such a plan has to close whatever it still can, even where that opens something worse. A full
    plan need not. So where harmless upgrades can fill it, or all but a few slots of it, take
    those and, for the rest, the ones that do the least harm.
    """
    left = [single for c in candidates if not c.release for single in c.split()]
    if not left:
        return []
    left = [candidate for *_, candidate in sorted(_ranks(left))]
    taken = {c.slot(c.release) for c in candidates if c.release}
    forced = []
    for candidate in left:
        slot = candidate.slot(candidate.savings[0][1])
        if slot not in taken:
            taken.add(slot)
            forced.append(candidate)
    harmless = _harmless(deployments, taken, free)
    still_free = free - len(harmless)
    if still_free <= len(forced) and still_free < len(left):
        left = forced[:still_free]
    else:
        harmless = []
    for candidate in left:
        candidate.take(candidate.savings[0])
    return harmless + left


def plan(fleet, day, slots):
    """The upgrades for `day`: [[package id, version, [deployment id]]], one item for each slot,
    the one that saves the most first."""
    if not slots:
        return []
    if fleet.needs_bundle_planner:
        return bundles.inputs(fleet).plan(fleet, day, slots)
    if fleet.plan_inputs is None:
        fleet.plan_inputs = _Inputs(fleet)
    deployments = [d for d in fleet.deployments.values() if d.upgradable_on(day)]
    plain, shared = fleet.plan_inputs.candidates(deployments, day)
    filled = _fill(plain, shared, slots)
    candidates = plain + [c for package in shared.values() for c in package]
    chosen = [c for c in candidates if c.release]
    if filled < slots:
        chosen += _complete(candidates, deployments, slots - filled)
    return _by_slot(chosen)


def _by_slot(chosen):
    slots = {}
    for candidate in chosen:
        slots.setdefault(candidate.slot(candidate.release), []).append(candidate)
    ranked = sorted([(-sum([c.saved * c.criticality for c in candidates]), slot, candidates)
                     for slot, candidates in slots.items()])
    return [[slot[0], candidates[0].release.version,
             sorted([d.id for c in candidates for d in c.deployments])]
            for _, slot, candidates in ranked]
