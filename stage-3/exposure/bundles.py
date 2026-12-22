"""Dependency-coherent upgrades.

A domain is a bit set of releases of one installed package. It starts with the installed
one (stay, even if yanked) and all newer non-yanked releases. Fixing an upgrade intersects
its neighbours' domains with *both* directions of the post-upgrade requirements. No constraint
is imposed between two packages that stay put.

A closing set can be found by forcing one exposed package off the versions that keep all its
exposures. Whenever another package can no longer stay, try each remaining possibility for
it. When all remaining packages can stay, the choices made already form a witness. This is
complete: each forced package must move in every completion, including in a dependency cycle.
"""
from bisect import bisect_left
from collections import defaultdict
from math import lcm

from .fleet import OVERDUE_FACTOR, is_plain

SCALE = lcm(*range(1, 31))  # max 30 installed packages per deployment


def _span(keys, lower, upper):
    first = bisect_left(keys, lower) if lower is not None else 0
    stop = bisect_left(keys, upper) if upper is not None else len(keys)
    return first, stop


def _mask(first, stop):
    return (1 << stop) - (1 << first)


class Catalog:
    """Compile release ranges once, not for every scan, advisory or search node."""
    def __init__(self, packages):
        self.versions = {p: pkg.in_order for p, pkg in packages.items()}
        keys = {p: [v.key for v in releases] for p, releases in self.versions.items()}
        self.bit = {}
        self.available = {}
        self.safe = {}
        self.affected = {}
        self.links = {}
        # Reverse edges: start by excluding every client release requiring this dependency,
        # then switch the bit off/on at the boundaries where its requirement starts/ends.
        events = defaultdict(list)
        for p, pkg in packages.items():
            available = safe = 0
            for i, release in enumerate(pkg.in_order):
                bit = self.bit[release] = 1 << i
                if not release.yanked:
                    available |= bit
                    if not release.affecting:
                        safe |= bit
                links = self.links[release] = {}
                for edge in release.requires:
                    q = edge.package
                    first, stop = _span(keys.get(q, ()), edge.lower, edge.upper)
                    links[q] = _mask(first, stop)
                    if q in packages:
                        changes = events[q, p]
                        changes.extend(((0, bit), (first, bit), (stop, bit)))
            self.available[p], self.safe[p] = available, safe
            for advisory in pkg.advisories:
                affected = 0
                for lower, upper in advisory._bounds:
                    affected |= _mask(*_span(keys[p], lower, upper))
                self.affected[advisory] = affected
        for (q, p), changes in events.items():
            forbidden = start = 0
            for stop, toggle in sorted(changes) + [(len(self.versions[q]), 0)]:
                if forbidden and start < stop:
                    for release in self.versions[q][start:stop]:
                        links = self.links[release]
                        # Negative masks are incoming-only: a missing client is not required.
                        links[p] = links.get(p, -1) & ~forbidden
                forbidden ^= toggle
                start = stop
        self.links = {r: tuple(edges.items()) for r, edges in self.links.items()}

    def ordered(self, p, choices, paid):
        """Prefer an already shared slot and releases free of all known advisories."""
        shared = choices & paid.get(p, 0)
        safe = self.safe[p]
        for group in (shared & safe, shared & ~safe, choices & ~shared & safe,
                      choices & ~shared & ~safe):
            while group:
                bit = group & -group
                yield self.versions[p][bit.bit_length() - 1], int(not (shared & bit))
                group ^= bit


class Inventory:
    """Shared by deployments reporting the same set of semantic versions."""
    def __init__(self, catalog, deployment):
        self.catalog = catalog
        self.stay, self.domains, self.goals = {}, {}, {}
        for p, running in deployment.packages.items():
            here = self.stay[p] = catalog.bit[running.release]
            newer = catalog.available[p] & -(here << 1)
            self.domains[p] = newer | here
            if newer and running.release.affecting:
                # To close at least one, move outside the intersection of the open advisories.
                all_still_open = newer
                for advisory in running.release.affecting:
                    all_still_open &= catalog.affected[advisory]
                if newer != all_still_open:
                    self.goals[p] = newer ^ all_still_open
        self.proposals = {}

    def _fix(self, domains, pending, p, release):
        bit = self.catalog.bit[release]
        if not domains[p] & bit:
            return False
        domains[p] = bit
        pending.discard(p)
        for q, allowed in self.catalog.links[release]:
            old = domains.get(q)
            if old is None:
                if allowed >= 0:  # outgoing edge to an uninstalled package
                    return False
                continue
            new = old & allowed
            if not new:
                return False
            if old != new:
                domains[q] = new
                if (old ^ new) & self.stay[q]:
                    pending.add(q)
        return True

    def extend(self, domains, additions):
        """Return the new domains if the whole set is jointly legal, else None."""
        result, pending = domains.copy(), set()
        for p, release in additions:
            if not self._fix(result, pending, p, release):
                return None
        return None if pending else result

    def find(self, domains, p, room, paid):
        if not domains[p] & self.stay[p]:  # already committed to an upgrade
            return None
        choices = domains[p] & self.goals[p]
        if not choices:
            return None
        narrowed = domains.copy()
        narrowed[p] = choices
        return self._search(narrowed, {p}, room, paid)

    def _search(self, domains, pending, room, paid):
        if not pending:
            return ()
        # Each different package needs a different slot unless one already covers it.
        if len(pending) > room and sum(not (domains[p] & paid.get(p, 0)) for p in pending) > room:
            return None
        p = min(pending, key=lambda q: (domains[q].bit_count(), q))
        choices = domains[p] if room else domains[p] & paid.get(p, 0)
        seen = set()
        for release, cost in self.catalog.ordered(p, choices, paid):
            # Identical outgoing AND reverse masks leave exactly the same completions.
            signature = (cost, self.catalog.links[release])
            if signature in seen:
                continue
            seen.add(signature)
            reduced, forced = domains.copy(), pending.copy()
            if self._fix(reduced, forced, p, release):
                tail = self._search(reduced, forced, room - cost, paid)
                if tail is not None:
                    return ((p, release),) + tail
        return None

    def proposal(self, p):
        if p not in self.proposals:
            self.proposals[p] = self.find(self.domains, p, len(self.domains), {})
        return self.proposals[p]


def _gain(deployment, bundle, day):
    """Today's net reduction in risk, including newly opened exposures on supporting moves."""
    gain = 0
    for p, target in bundle:
        held = deployment.exposures.get(p, {})
        for exposure in held.values():
            gain += exposure.advisory.weight * (OVERDUE_FACTOR if day > exposure.fix_by else 1)
        for advisory in target.affecting:
            previous = held.get(advisory.id)
            gain -= advisory.weight * (OVERDUE_FACTOR if previous and day > previous.fix_by else 1)
    return gain * deployment.criticality


class Selection:
    """The upgrades already committed to and their marginal slot costs."""
    def __init__(self, slots):
        self.slots = slots
        self.groups = {}
        self.paid = {}  # package -> bitset of already shared releases; never plain
        self.domains = {}
        self.selected = {}

    @property
    def room(self):
        return self.slots - len(self.groups)

    def add(self, deployment, inventory, bundle):
        before = self.domains.get(deployment, inventory.domains)
        fixed = self.selected.get(deployment, {})
        additions = [(p, r) for p, r in bundle if fixed.get(p) is not r]
        if not additions:
            return
        keys = [(p, r, deployment.id if is_plain(p) else None) for p, r in additions]
        if sum(key not in self.groups for key in keys) > self.room:
            return
        after = inventory.extend(before, additions)
        if after is None:
            return  # an earlier bundle fixed a conflicting version
        self.domains[deployment] = after
        self.selected[deployment] = fixed
        for p, release, own in keys:
            self.groups.setdefault((p, release, own), []).append(deployment.id)
            fixed[p] = release
            if own is None:
                self.paid[p] = self.paid.get(p, 0) | inventory.catalog.bit[release]

    def finish(self, eligible):
        """With spare slots the ranked proposals are not a certificate of maximality.

        Search again under the actual commitments and shared slots. An infeasible goal never
        needs revisiting: any later legal completion plus the intervening moves of this one
        deployment would have been affordable and jointly legal now as well.
        """
        for deployment, inventory in eligible:
            for p in inventory.goals:
                if not self.room:
                    return
                if p in self.selected.get(deployment, {}) or inventory.proposal(p) is None:
                    continue
                before = self.domains.get(deployment, inventory.domains)
                bundle = inventory.find(before, p, self.room, self.paid)
                if bundle:
                    self.add(deployment, inventory, bundle)

    def result(self):
        return [[p, r.version, sorted(ids)] for (p, r, _), ids in self.groups.items()]


class Inputs:
    def __init__(self, fleet):
        self.catalog = Catalog(fleet.packages)
        self.inventories = {}
        self.deadlines = sorted({e.fix_by for d in fleet.deployments.values() for e in d.active()})
        self.cache = {}

    def inventory(self, deployment):
        key = tuple(item.release for item in deployment.packages.values())
        if key not in self.inventories:
            self.inventories[key] = Inventory(self.catalog, deployment)
        return self.inventories[key]

    def plan(self, fleet, day, slots):
        eligible = tuple((d, d.criticality) for d in fleet.deployments.values()
                         if d.exposures and d.upgradable_on(day))
        key = (slots, bisect_left(self.deadlines, day), eligible)
        if key not in self.cache:
            if len(self.cache) >= 14:
                self.cache.clear()
            self.cache[key] = self._choose([(d, self.inventory(d)) for d, _ in eligible], day, slots)
        return self.cache[key]

    @staticmethod
    def _choose(eligible, day, slots):
        # Coalesce equal all-shareable bundles across deployments before ranking by risk/slot.
        groups = {}
        for deployment, inventory in eligible:
            seen = set()
            for p in inventory.goals:
                proposal = inventory.proposal(p)
                if proposal is None:
                    continue
                bundle = tuple(sorted(proposal))
                if bundle in seen:
                    continue
                seen.add(bundle)
                own = deployment.id if any(is_plain(q) for q, _ in bundle) else None
                group = groups.setdefault((bundle, own), [0, []])
                group[0] += _gain(deployment, bundle, day)
                group[1].append((deployment, inventory))
        # All denominators are 1..30, so an integer scale keeps comparisons exact.
        def priority(item):
            (bundle, _), (gain, _) = item
            return -(gain * SCALE // len(bundle))

        ranked = sorted(groups.items(), key=priority)
        selection = Selection(slots)
        for (bundle, _), (_, members) in ranked:
            for deployment, inventory in members:
                selection.add(deployment, inventory, bundle)
            if not selection.room:
                break
        selection.finish(eligible)
        return selection.result()


def inputs(fleet):
    if fleet.plan_inputs is None:
        fleet.plan_inputs = Inputs(fleet)
    return fleet.plan_inputs


def legal(fleet, day, room, targets):
    """Validate a transferred plan independently of the ranking and proposal choices."""
    compiled = inputs(fleet)
    paid = {}
    for changes in targets.values():
        for p, release in changes:
            if not is_plain(p):
                paid[p] = paid.get(p, 0) | compiled.catalog.bit[release]
    for deployment in fleet.deployments.values():
        if not deployment.upgradable_on(day):
            continue
        inventory = compiled.inventory(deployment)
        domains = inventory.extend(inventory.domains, targets.get(deployment, ()))
        if domains is None:
            return False
        if room and any(inventory.find(domains, p, room, paid) for p in inventory.goals):
            return False
    return True
