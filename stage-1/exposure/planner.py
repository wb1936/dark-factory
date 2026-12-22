"""Which upgrades go on a day's plan.

For every package that has an open exposure and may be upgraded today, pick the newer release
that leaves the least weight behind, counting the exposures the upgrade would close, keep and
newly open. The upgrades that save the most go on the plan.

An exposure counts for its weight summed over the next `HORIZON` days, so one that is about to
become overdue already matters today. One that an upgrade would open and that no newer release
closes again counts for `STUCK_HORIZON` days, because it cannot be put right soon.
"""
from heapq import nsmallest

from .fleet import OVERDUE_FACTOR

HORIZON = 14
STUCK_HORIZON = 30


def _overdue_days(days_left, horizon):
    """How many of the next `horizon` days, today included, come after a fix-by day that is
    `days_left` days away."""
    return min(horizon, max(0, horizon - 1 - days_left))


def _cost(advisory, overdue_days, horizon=HORIZON):
    """The weight, per unit of criticality, summed over the horizon."""
    return advisory.weight * (horizon + (OVERDUE_FACTOR - 1) * overdue_days)


def _opened_cost(advisory, stuck):
    horizon = STUCK_HORIZON if stuck else HORIZON
    return _cost(advisory, _overdue_days(advisory.days_to_fix, horizon), horizon)


class _Choices:
    """Newer releases that close something, newest first. The cost of opening new
    exposures does not depend on today's date. Only the costs of those closed do.
    """
    def __init__(self, package, version):
        self.options = []
        held = package.affecting[version]
        self.weights = [a.weight for a in held]
        positions = {a: i for i, a in enumerate(held)}
        stuck = None
        for candidate in reversed(package.newer_than(version)):
            affecting = package.affecting[candidate]
            stuck = set(affecting) if stuck is None else stuck.intersection(affecting)
            kept = {positions[a] for a in affecting if a in positions}
            if len(kept) == len(held):
                continue
            opened = sum(_opened_cost(a, a in stuck) for a in affecting if a not in positions)
            closed = [i for i in range(len(held)) if i not in kept]
            self.options.append((closed, opened, candidate))
            if not affecting:
                break  # nothing older can do better


class _Score:
    __slots__ = ("choices", "deadlines", "start", "until", "saved", "release")

    def __init__(self, choices, deadlines):
        self.choices = choices
        self.deadlines = deadlines
        self.start = self.until = 0

    def update(self, day):
        """Share an exact score among deployments with the same fix-by dates. A
        deadline's contribution is flat before and after its HORIZON-day ramp.
        """
        until = float('inf')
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
        best = None
        for closed, opened, release in self.choices.options:
            saved = sum(costs[i] for i in closed) - opened
            if best is None or saved > best[0]:
                best = saved, release
        self.start, self.until = day, until
        self.saved, self.release = best


def _inputs(fleet):
    """Compile once between inventory/feed changes. A score depends only on
    the package, running version and fixed deadlines in publication order.
    Windows and criticality are read live, so metadata changes need no rebuild.
    """
    shared = {}
    rows = []
    for deployment in fleet.deployments.values():
        items = []
        for name, held in deployment.exposures.items():
            package = fleet.packages[name]
            version = deployment.packages[name]
            choices = package.best_releases.get(version)
            if choices is None:
                choices = package.best_releases[version] = _Choices(package, version)
            if choices.options:
                deadlines = tuple(e.fix_by for e in held.values())
                key = choices, deadlines
                if key not in shared:
                    shared[key] = _Score(choices, deadlines)
                items.append((name, shared[key]))
        rows.append((deployment, items))
    return rows


def _closing_upgrades(fleet, day, slots):
    if fleet.plan_inputs is None:
        fleet.plan_inputs = _inputs(fleet)
    upgrades = []
    weekday = day % 7
    for deployment, items in fleet.plan_inputs:
        if weekday not in deployment.windows:
            continue
        criticality, did = deployment.criticality, deployment.id
        for name, score in items:
            if not score.start <= day < score.until:
                score.update(day)
            upgrades.append((-score.saved * criticality, did, name, score.release))
    return [(-cost, dep, name, release)
            for cost, dep, name, release in nsmallest(slots, upgrades)]


def _harmless_upgrades(fleet, day, count):
    """Up to `count` upgrades from one release without known advisories to another."""
    upgrades = []
    for did in fleet.deployment_order:
        deployment = fleet.deployments[did]
        if day % 7 not in deployment.windows:
            continue
        for name, version in deployment.packages.items():
            if len(upgrades) == count:
                return upgrades
            package = fleet.packages[name]
            if not package.affecting[version]:
                clean = [release for release in package.newer_than(version)
                         if not package.affecting[release]]
                if clean:
                    upgrades.append((0, deployment.id, name, clean[-1]))
    return upgrades


def plan(fleet, day, slots):
    """The upgrades for `day`, most valuable first."""
    if not slots:
        return []
    upgrades = _closing_upgrades(fleet, day, slots)

    # A plan with free slots must close whatever it can, even where that opens something worse.
    # A full plan need not, so fill the plan with harmless upgrades instead when there are enough.
    helpful = [upgrade for upgrade in upgrades if upgrade[0] >= 0]
    if len(helpful) < len(upgrades):
        harmless = _harmless_upgrades(fleet, day, slots - len(helpful))
        if len(helpful) + len(harmless) == slots:
            upgrades = helpful + harmless
    return [{"deployment_id": deployment_id, "package": name, "version": release}
            for _, deployment_id, name, release in upgrades]
