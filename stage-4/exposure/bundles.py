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
        # Treat a contiguous run with identical incident constraints and advisories as one
        # *starting* point. Moving within it closes nothing. Such a move can be omitted
        # from any closing witness: staying allows every neighbour the move allowed, and
        # uses no slot. Actual upgrade targets (and their distinct shared slots) are kept.
        self.start = {}
        self.equivalent = {}
        for releases in self.versions.values():
            # Once a goal has restricted the candidates to actual fixes, options with
            # identical incident masks and slot cost have the same feasible completions.
            # Skip the entire mask at once rather than iterating every equivalent version.
            classes = defaultdict(int)
            for release in releases:
                classes[self.links[release]] |= self.bit[release]
            for release in releases:
                self.equivalent[release] = classes[self.links[release]]
            representative = None
            for release in reversed(releases):
                if (representative is None or release.affecting != representative.affecting or
                        self.links[release] != self.links[representative]):
                    representative = release
                self.start[release] = representative

    def ordered(self, p, choices, paid):
        """Prefer an already shared slot and releases free of all known advisories."""
        shared = choices & paid.get(p, 0)
        safe = self.safe[p]
        for group in (shared & safe, shared & ~safe, choices & ~shared & safe,
                      choices & ~shared & ~safe):
            while group:
                bit = group & -group
                release = self.versions[p][bit.bit_length() - 1]
                yield release, int(not (shared & bit))
                group &= ~self.equivalent[release]


class Inventory:
    """Shared by deployments with the same choices, regardless of advisory deadlines."""
    def __init__(self, catalog, packages, starts, overrides=None):
        self.catalog = catalog
        self.stay, self.domains, self.goals = {}, {}, {}
        for p, release in zip(packages, starts):
            here = self.stay[p] = catalog.bit[release]
            newer = catalog.available[p] & -(here << 1)
            self.domains[p] = newer | here
            if newer and release.affecting:
                if overrides and p in overrides:
                    goals = overrides[p]
                else:
                    goals = self.closing(p, release)
                if goals:
                    self.goals[p] = goals
        self.proposals = {}
        self._complete = None
        self._bundles = None

    def closing(self, p, release, accepted=()):
        # To close at least one, leave the intersection of all unaccepted ranges.
        newer = self.domains[p] ^ self.stay[p]
        all_still_open = newer
        for advisory in release.affecting:
            if advisory.id not in accepted:
                all_still_open &= self.catalog.affected[advisory]
        return newer ^ all_still_open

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
        return self._search(narrowed, {p}, room, paid, set())

    def _search(self, domains, pending, room, paid, failed):
        if not pending:
            return ()
        # Each different package needs a different slot unless one already covers it.
        if len(pending) > room and sum(not (domains[p] & paid.get(p, 0)) for p in pending) > room:
            return None
        # The exact values of already fixed packages do not enter future decisions:
        # every effect of each choice, including its reverse constraints, is in the
        # residual masks. A variable still present but unable to stay is pending.
        # Keep this cache local: another goal or paid-slot set changes the problem.
        residual = (room, tuple((q, mask) for q, mask in domains.items()
                                if q in pending or mask & self.stay[q]))
        if residual in failed:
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
                tail = self._search(reduced, forced, room - cost, paid, failed)
                if tail is not None:
                    return ((p, release),) + tail
        if len(failed) < 4096:  # bound memory, not feasibility search
            failed.add(residual)
        return None

    def complete(self):
        """Cheap certificate that all potentially closable goals can be met together
        without opening anything. Share it across days, scores and deployment rosters.
        An empty tuple is a valid solution; False means we need the ranked search.
        """
        if self._complete is None:
            selected = {}
            for p in self.goals:
                if p in selected:
                    continue
                bundle = self.proposal(p)
                if not bundle:
                    continue
                for q, release in bundle:
                    if release.affecting or selected.setdefault(q, release) is not release:
                        self._complete = False
                        return False
            if self.extend(self.domains, selected.items()) is None:
                self._complete = False
            else:
                self._complete = tuple((q, r, is_plain(q)) for q, r in selected.items())
        return self._complete

    def proposals_by_bundle(self):
        if self._bundles is None:
            distinct = {}
            for p in self.goals:
                proposal = self.proposal(p)
                if proposal:
                    bundle = tuple(sorted(proposal))
                    distinct[bundle] = any(is_plain(q) for q, _ in bundle)
            self._bundles = tuple(distinct.items())
        return self._bundles

    def proposal(self, p):
        if p not in self.proposals:
            self.proposals[p] = self.find(self.domains, p, len(self.domains), {})
        return self.proposals[p]


def _gain(deployment, bundle, day, accepted):
    """Today's net reduction in risk, including newly opened exposures on supporting moves."""
    gain = 0
    for p, target in bundle:
        held = deployment.exposures.get(p, {})
        for exposure in held.values():
            if exposure.advisory.id in accepted:
                continue
            gain += exposure.advisory.weight * (OVERDUE_FACTOR if day > exposure.fix_by else 1)
        for advisory in target.affecting:
            if advisory.id in accepted:
                continue
            previous = held.get(advisory.id)
            gain -= advisory.weight * (OVERDUE_FACTOR if previous and day > previous.fix_by else 1)
    return gain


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

    def fill_without_harm(self, deployments, catalog):
        """Avoid a net increase in risk only if harmless upgrades can fill *all* spare
        slots. No outgoing or restricting incoming edges at a target means it is safe
        alongside every existing or proposed upgrade, even on an already broken graph.
        """
        extras = {}
        for deployment, _ in deployments:
            fixed = self.selected.get(deployment, {})
            for p, running in deployment.packages.items():
                if p in fixed or running.release.affecting:
                    continue
                safe = catalog.safe[p] & -(catalog.bit[running.release] << 1)
                while safe:
                    i = safe.bit_length() - 1
                    safe ^= 1 << i
                    release = catalog.versions[p][i]
                    if catalog.links[release]:
                        continue
                    key = (p, release, deployment.id if is_plain(p) else None)
                    if key not in self.groups and key not in extras:
                        extras[key] = [deployment.id]
                        if len(extras) == self.room:
                            self.groups.update(extras)
                            return True
                        break
        return False

    def finish(self, eligible):
        """With spare slots the ranked proposals are not a certificate of maximality.

        Search again under the actual commitments and shared slots. An infeasible goal never
        needs revisiting: any later legal completion plus the intervening moves of this one
        deployment would have been affordable and jointly legal now as well.
        """
        exhausted = set()
        for deployment, inventory in eligible:
            start = self.domains.get(deployment, inventory.domains)
            signature = inventory, tuple(start.values())
            if signature in exhausted:
                continue
            for p in inventory.goals:
                if not self.room:
                    return
                if p in self.selected.get(deployment, {}) or inventory.proposal(p) is None:
                    continue
                before = self.domains.get(deployment, inventory.domains)
                bundle = inventory.find(before, p, self.room, self.paid)
                if bundle:
                    self.add(deployment, inventory, bundle)
            if self.domains.get(deployment, inventory.domains) is start:
                exhausted.add(signature)

    def result(self):
        return [[p, r.version, sorted(ids)] for (p, r, _), ids in self.groups.items()]


class Inputs:
    def __init__(self, fleet):
        self.catalog = Catalog(fleet.packages)
        self.inventories = {}
        self.package_for = {a.id: a.package_id for a in fleet.advisories.values()}
        # Only the last (greatest) until for a pair can matter to a future plan. A new
        # acceptance invalidates Inputs; advancing beyond an until changes the roster key.
        self.changes = {}
        deadlines = set()
        for deployment in fleet.deployments.values():
            days = {e.fix_by for e in deployment.active()}
            days.update(spans[-1][1] for spans in deployment.acceptances.values())
            self.changes[deployment] = sorted(days)
            deadlines.update(days)
        self.deadlines = sorted(deadlines)
        self.cache = {}
        self.gains = {}
        self.prepared = {}

    def inventory(self, deployment, day, fixed=()):
        starts = self.catalog.start
        current = tuple(starts[item.release] for item in deployment.packages.values())
        if fixed and any(r.key <= starts[deployment.packages[p].release].key for p, r in fixed):
            # A transferred plan may itself contain unnecessary moves inside a run. It must
            # still be checked, using the true installed releases as its starting points.
            current = tuple(item.release for item in deployment.packages.values())
        key = current, ()
        if key not in self.inventories:
            self.inventories[key] = Inventory(self.catalog, deployment.packages, current)
        base = self.inventories[key]
        if not deployment.acceptances:
            return base
        # Different accepted IDs often leave the exact same legal closing targets. Only
        # differences in those masks can change the search; risk is scored separately.
        accepted = self.accepted(deployment, day)
        overrides = {}
        for p in {self.package_for[a] for a in accepted}:
            if p in base.goals:
                choices = base.closing(p, deployment.packages[p].release, accepted)
                if choices != base.goals[p]:
                    overrides[p] = choices
        if not overrides:
            return base
        key = current, tuple(sorted(overrides.items()))
        if key not in self.inventories:
            self.inventories[key] = Inventory(self.catalog, deployment.packages, current, overrides)
        return self.inventories[key]

    @staticmethod
    def accepted(deployment, day):
        return {a for a, spans in deployment.acceptances.items() if spans[-1][1] >= day}

    def plan(self, fleet, day, slots):
        roster = tuple((d, d.criticality) for d in fleet.deployments.values() if d.upgradable_on(day))
        interval = bisect_left(self.deadlines, day)
        key = (slots, interval, roster)
        if key not in self.cache:
            if len(self.cache) >= 14:
                self.cache.clear()
            eligible = []
            for deployment, _ in roster:
                if not deployment.exposures:
                    continue
                local = bisect_left(self.changes[deployment], day)
                prepared = self.prepared.get(deployment)
                if prepared is None or prepared[0] != local:
                    inventory = self.inventory(deployment, day)
                    prepared = self.prepared[deployment] = (local, inventory)
                    self.gains.pop(deployment, None)
                eligible.append((deployment, prepared[1]))
            self.cache[key] = self._choose(eligible, roster, day, slots)
        return self.cache[key]

    @staticmethod
    def _all_fit(eligible, slots):
        groups = {}
        for deployment, inventory in eligible:
            complete = inventory.complete()
            if complete is False:
                return None
            for p, release, own in complete:
                key = p, release, deployment.id if own else None
                groups.setdefault(key, []).append(deployment.id)
            if len(groups) > slots:
                return None
        return [[p, r.version, sorted(ids)] for (p, r, _), ids in groups.items()]

    def _choose(self, eligible, roster, day, slots):
        perfect = Inputs._all_fit(eligible, slots)
        if perfect is not None:
            return perfect
        # Coalesce equal all-shareable bundles across deployments before ranking by risk/slot.
        groups = {}
        for deployment, inventory in eligible:
            # A deadline or acceptance expiring on a different deployment may change the
            # winning bundle, but cannot change this deployment's own unit savings.
            if deployment not in self.gains:
                self.gains[deployment] = self.accepted(deployment, day), {}
            accepted, gains = self.gains[deployment]
            for bundle, plain in inventory.proposals_by_bundle():
                if bundle not in gains:
                    gains[bundle] = _gain(deployment, bundle, day, accepted)
                own = deployment.id if plain else None
                group = groups.setdefault((bundle, own), [0, []])
                group[0] += gains[bundle] * deployment.criticality
                group[1].append((deployment, inventory))
        # All denominators are 1..30, so an integer scale keeps comparisons exact.
        def priority(item):
            (bundle, _), (gain, _) = item
            return -(gain * SCALE // len(bundle))

        ranked = sorted(groups.items(), key=priority)
        # Identical non-plain domains and closing masks admit the same moves. Once all
        # deployments have contributed their individual scores, search one representative
        # per inventory. Its entire plan can be shared with the others for no extra slots.
        # Keep individual decisions when a plain slot or a harmless filler may be needed.
        expansion = {}
        if all(own is None and gain >= 0 for (_, own), (gain, _) in ranked):
            representatives = {}
            for deployment, inventory in eligible:
                first = representatives.setdefault(inventory, deployment)
                expansion.setdefault(first.id, []).append(deployment.id)
            eligible = [(d, inv) for inv, d in representatives.items()]
        selection = Selection(slots)
        tried_fill = False
        for (bundle, _), (gain, members) in ranked:
            if gain < 0 and not tried_fill:
                if selection.fill_without_harm(roster, self.catalog):
                    return selection.result()
                tried_fill = True
            for deployment, inventory in members:
                if not expansion or deployment.id in expansion:
                    selection.add(deployment, inventory, bundle)
            if not selection.room:
                break
        selection.finish(eligible)
        result = selection.result()
        if expansion:
            for _, _, ids in result:
                ids[:] = sorted(d for first in ids for d in expansion[first])
        return result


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
    checked = set()
    for deployment in fleet.deployments.values():
        if not deployment.upgradable_on(day):
            continue
        fixed = tuple(targets.get(deployment, ()))
        inventory = compiled.inventory(deployment, day, fixed)
        signature = inventory, fixed
        if signature in checked:
            continue
        checked.add(signature)
        domains = inventory.extend(inventory.domains, fixed)
        if domains is None:
            return False
        if room and any(inventory.find(domains, p, room, paid) for p in inventory.goals):
            return False
    return True
