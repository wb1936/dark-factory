"""Which upgrades go on a day's plan.

An upgrade is worth the weight it saves: that of the exposures it closes, less that of those it
newly opens. An exposure counts for its weight summed over the next `HORIZON` days, so one that is
about to become overdue already matters today. One that an upgrade would open and that no newer
release closes again counts for `STUCK_HORIZON` days, because it cannot be put right soon.

A plan spends slots, not upgrades. A slot is one plain upgrade, or one release of any other
package for every deployment that it helps. The planner fills one slot after the other with
whatever saves the most on top of the slots before it.
"""
from heapq import heapify, heappop, heappush, nsmallest

from .fleet import OVERDUE_FACTOR

HORIZON = 14
STUCK_HORIZON = 30


def _slot(deployment_id, package, version):
    """What tells the slot of one upgrade from that of another. `package` is a package id."""
    if package.startswith("plain/"):
        return deployment_id, package
    return package, version


def slots_taken(upgrades):
    """How many slots the upgrades of a plan take, given as the API shows them."""
    return len({_slot(u["deployment_id"], f"{u['ecosystem']}/{u['package']}", u["version"])
                for u in upgrades})


# What an upgrade saves --------------------------------------------------------------------------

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
    """The upgrades from one release that close something, newest first. What they newly open
    costs the same on every day; only the cost of what they close depends on the date.
    """
    def __init__(self, package, release):
        self.options = []
        held = release.affecting
        self.weights = [a.weight for a in held]
        positions = {a: i for i, a in enumerate(held)}
        stuck = None
        for candidate in reversed(package.upgrades_from(release)):
            affecting = candidate.affecting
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
    """What each choice saves per unit of criticality, for every deployment that runs the same
    release with the same fix-by days."""
    __slots__ = ("choices", "deadlines", "start", "until", "savings")

    def __init__(self, choices, deadlines):
        self.choices = choices
        self.deadlines = deadlines
        self.start = self.until = 0

    def on(self, day):
        """[(saved, release)], the best first; on a tie, the newest first."""
        if not self.start <= day < self.until:
            self._update(day)
        return self.savings

    def _update(self, day):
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
        savings = [(sum(costs[i] for i in closed) - opened, release)
                   for closed, opened, release in self.choices.options]
        if len(savings) > 1:
            savings.sort(key=lambda option: -option[0])
        self.start, self.until, self.savings = day, until, savings


def _inputs(fleet):
    """{package id: [(deployment, score)]} of the exposed packages that some release would help.
    Good until the feed or a scan changes something. Windows, freezes and criticality are not
    part of it: they are read for each plan.
    """
    shared = {}
    inputs = {}
    for deployment in fleet.deployments.values():
        for id, held in deployment.exposures.items():
            package, _, release = deployment.packages[id]
            choices = package.choices.get(release)
            if choices is None:
                choices = package.choices[release] = _Choices(package, release)
            if choices.options:
                deadlines = tuple(e.fix_by for e in held.values())
                score = shared.get((choices, deadlines))
                if score is None:
                    score = shared[choices, deadlines] = _Score(choices, deadlines)
                inputs.setdefault(id, []).append((deployment, score))
    return inputs


# Filling the slots ------------------------------------------------------------------------------

class _Candidate:
    """A deployment's exposed package, the upgrade planned for it so far and what that saves."""
    __slots__ = ("deployment", "package", "savings", "release", "saved")

    def __init__(self, deployment, package, savings):
        self.deployment = deployment
        self.package = package
        self.savings = savings
        self.release = None
        self.saved = 0

    def rank(self):
        """Orders candidates by what their best upgrade saves, most first."""
        saved, _ = self.savings[0]
        return -saved * self.deployment.criticality, self.deployment.id, self.package

    def take(self, option):
        self.saved, self.release = option


def _best_shared(candidates):
    """(what it saves on top of the plan so far, release) for the best next slot of a package."""
    gains = {}
    for candidate in candidates:
        criticality, already = candidate.deployment.criticality, candidate.saved
        for saved, release in candidate.savings:
            if saved <= already:
                break
            gains[release] = gains.get(release, 0) + (saved - already) * criticality
    release = max(gains, key=lambda r: (gains[r], r.key), default=None)
    return gains.get(release, 0), release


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


def _helpful(plain, shared, slots):
    """Fill up to `slots` slots with upgrades that save something. Returns how many it filled."""
    filled = 0
    singles = nsmallest(slots, (c for c in plain if c.savings[0][0] > 0), key=_Candidate.rank)
    singles.reverse()
    groups = []
    for package, candidates in shared.items():
        gain, release = _best_shared(candidates)
        if release:
            groups.append((-gain, package, release))
    heapify(groups)
    while filled < slots and (singles or groups):
        if singles and (not groups or singles[-1].rank()[0] <= groups[0][0]):
            single = singles.pop()
            single.take(single.savings[0])
            filled += 1
            continue
        _, package, release = heappop(groups)
        candidates = shared[package]
        before = _releases(candidates)
        _share(candidates, release)
        filled += len(_releases(candidates)) - len(before)
        gain, release = _best_shared(candidates)
        if release:
            heappush(groups, (-gain, package, release))
    return filled


def _releases(candidates):
    return {c.release for c in candidates if c.release}


def _harmless(deployments, taken, count):
    """Up to `count` upgrades from one release without known advisories to another, each of
    which takes a slot of its own."""
    found = []
    for deployment in deployments:
        for id, running in deployment.packages.items():
            if len(found) == count:
                return found
            if running.release.affecting:
                continue
            clean = [r for r in running.package.upgrades_from(running.release) if not r.affecting]
            if clean and _slot(deployment.id, id, clean[-1].version) not in taken:
                taken.add(_slot(deployment.id, id, clean[-1].version))
                candidate = _Candidate(deployment, id, [(0, clean[-1])])
                candidate.take(candidate.savings[0])
                found.append(candidate)
    return found


def _complete(deployments, candidates, free):
    """Make a plan with `free` slots left one that may stop there (§1, rule 4).

    Such a plan has to close whatever it still can, even where that opens something worse. A full
    plan need not. So where harmless upgrades can fill it, or all but a few slots of it, take
    those and, for the rest, the ones that do the least harm.
    """
    left = sorted((c for c in candidates if not c.release), key=_Candidate.rank)
    if not left:
        return []
    taken = {_slot(c.deployment.id, c.package, c.release.version) for c in candidates if c.release}
    forced = []
    for candidate in left:
        slot = _slot(candidate.deployment.id, candidate.package, candidate.savings[0][1].version)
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
    return harmless


def plan(fleet, day, slots):
    """The upgrades for `day`, as the API shows them, most valuable slot first."""
    if not slots:
        return []
    if fleet.plan_inputs is None:
        fleet.plan_inputs = _inputs(fleet)
    deployments = [fleet.deployments[id] for id in fleet.deployment_order
                   if fleet.deployments[id].upgradable_on(day)]
    upgradable = set(deployments)
    plain, shared = [], {}
    for id, exposed in fleet.plan_inputs.items():
        candidates = [_Candidate(deployment, id, score.on(day)) for deployment, score in exposed
                      if deployment in upgradable]
        if id.startswith("plain/"):
            plain += candidates
        elif candidates:
            shared[id] = candidates
    filled = _helpful(plain, shared, slots)
    everything = plain + [c for candidates in shared.values() for c in candidates]
    chosen = []
    if filled < slots:
        chosen = _complete(deployments, everything, slots - filled)
    chosen += (c for c in everything if c.release)
    return _in_order(fleet, chosen)


def _in_order(fleet, chosen):
    slots = {}
    for candidate in chosen:
        slot = _slot(candidate.deployment.id, candidate.package, candidate.release.version)
        slots.setdefault(slot, []).append(candidate)
    ranked = sorted(slots.items(), key=lambda item: (
        -sum(c.saved * c.deployment.criticality for c in item[1]), item[0]))
    upgrades = []
    for _, candidates in ranked:
        candidates.sort(key=lambda c: c.deployment.id)
        package = fleet.packages[candidates[0].package]
        upgrades += ({"deployment_id": c.deployment.id, "ecosystem": package.ecosystem,
                      "package": package.name, "version": c.release.version} for c in candidates)
    return upgrades
