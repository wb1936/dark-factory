"""Which upgrades go on a day's plan.

For every package that has an open exposure and may be upgraded today, pick the newer release
that leaves the least weight behind, counting the exposures the upgrade would close, keep and
newly open. The upgrades that save the most go on the plan.

An exposure counts for its weight summed over the next `HORIZON` days, so one that is about to
become overdue already matters today. One that an upgrade would open and that no newer release
closes again counts for `STUCK_HORIZON` days, because it cannot be put right soon.
"""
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


def _best_release(package, version, overdue):
    """(cost saved per unit of criticality, release) for the best newer release that closes at
    least one open exposure, the newest on a tie; None when no newer release closes any.

    `overdue` holds the overdue days of the exposures `version` has, in publication order.
    """
    held = {advisory: _cost(advisory, days)
            for advisory, days in zip(package.affecting[version], overdue)}
    best = left_by_best = None
    stuck = None  # the advisories containing every release from the candidate to the newest
    for candidate in reversed(package.newer_than(version)):
        affecting = package.affecting[candidate]
        stuck = set(affecting) if stuck is None else stuck.intersection(affecting)
        kept = left = 0
        for advisory in affecting:
            if advisory in held:
                kept += 1
                left += held[advisory]
            else:
                left += _opened_cost(advisory, advisory in stuck)
        if kept < len(held) and (best is None or left < left_by_best):
            best, left_by_best = candidate, left
        if not affecting:
            break  # nothing older can do better
    return None if best is None else (sum(held.values()) - left_by_best, best)


def _closing_upgrades(fleet, deployments, day):
    """(cost saved, deployment id, package, release) for each exposed package that has a
    release to go to, best first."""
    upgrades = []
    for deployment in deployments:
        for name, held in deployment.exposures.items():
            package = fleet.packages[name]
            # A scan and a publication both add exposures in publication order.
            overdue = [_overdue_days(exposure.fix_by - day, HORIZON) for exposure in held.values()]
            case = (deployment.packages[name], tuple(overdue))
            if case not in package.best_releases:
                package.best_releases[case] = _best_release(package, *case)
            if package.best_releases[case]:
                saved, release = package.best_releases[case]
                upgrades.append((-saved * deployment.criticality, deployment.id, name, release))
    upgrades.sort()
    return [(-negated, *rest) for negated, *rest in upgrades]


def _harmless_upgrades(fleet, deployments, count):
    """Up to `count` upgrades from one release without known advisories to another."""
    upgrades = []
    for deployment in deployments:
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
    deployments = [fleet.deployments[deployment_id] for deployment_id in fleet.deployment_order
                   if day % 7 in fleet.deployments[deployment_id].windows]
    upgrades = _closing_upgrades(fleet, deployments, day)[:slots]

    # A plan with free slots must close whatever it can, even where that opens something worse.
    # A full plan need not, so fill the plan with harmless upgrades instead when there are enough.
    helpful = [upgrade for upgrade in upgrades if upgrade[0] >= 0]
    if len(helpful) < len(upgrades):
        harmless = _harmless_upgrades(fleet, deployments, slots - len(helpful))
        if len(helpful) + len(harmless) == slots:
            upgrades = helpful + harmless
    return [{"deployment_id": deployment_id, "package": name, "version": release}
            for _, deployment_id, name, release in upgrades]
