"""The fleet: what is released, what is vulnerable, what runs, and what is exposed.

`Fleet` holds the whole domain state in memory. Its mutating methods are the only way that
state changes, they never refuse (callers check first), and they depend on nothing but their
arguments, so replaying the same calls rebuilds the same fleet.
"""
from bisect import bisect_left, bisect_right, insort
from collections import OrderedDict
from itertools import chain
from operator import attrgetter, itemgetter

from .timeline import Timeline
from .versions import order_key

EXPLOITED_FACTOR = 10
OVERDUE_FACTOR = 5
INDEXED_VIEWS = 600  # two full-fleet reads, not one sorted page and root graph per scan


def days_to_fix(severity):
    if severity >= 90:
        return 7
    if severity >= 70:
        return 30
    if severity >= 40:
        return 90
    return 180


def package_id(ecosystem, name):
    """What the fleet files a package under. These ids sort by ecosystem, then by name."""
    return f"{ecosystem}/{name}"


def is_plain(package_id):
    return package_id.startswith("plain/")


class Advisory:
    __slots__ = ("id", "ecosystem", "package", "package_id", "ranges", "severity", "likelihood",
                 "published_day", "exploited_day", "flagged_day", "amended_day", "withdrawn_day",
                 "days_to_fix", "_bounds")

    def __init__(self, id, ecosystem, package, ranges, severity, likelihood, published_day):
        self.id = id
        self.ecosystem = ecosystem
        self.package = package
        self.package_id = package_id(ecosystem, package)
        # Versions as they were published, or None. The journal does not keep the order of fields.
        self.ranges = [{"introduced": r["introduced"], "fixed": r["fixed"]} for r in ranges]
        self.severity = severity
        self.likelihood = likelihood
        self.published_day = published_day
        self.exploited_day = self.flagged_day = None
        self.amended_day = self.withdrawn_day = None
        self.days_to_fix = days_to_fix(severity)
        self._bounds = [tuple(r[end] and order_key(ecosystem, r[end])
                              for end in ("introduced", "fixed")) for r in ranges]

    def revise(self, day, ranges=None, severity=None):
        """Do not rewrite older exposures: each retains its original revision."""
        current = Advisory(self.id, self.ecosystem, self.package,
                           self.ranges if ranges is None else ranges,
                           self.severity if severity is None else severity,
                           self.likelihood, self.published_day)
        current.exploited_day = self.exploited_day
        current.flagged_day = self.flagged_day
        if ranges is None and severity is None:
            current.amended_day = self.amended_day
            current.withdrawn_day = day
        else:
            current.amended_day = day
        return current

    @property
    def weight(self):
        """What an exposure to it weighs per unit of criticality, before it is overdue."""
        return self.severity * (1 if self.exploited_day is None else EXPLOITED_FACTOR)

    def exploited_at(self, day, known):
        return (self.flagged_day is not None and self.flagged_day <= known
                and self.exploited_day <= day)

    def contains(self, release):
        if self.withdrawn_day is not None:
            return False
        key = release.key
        return any((introduced is None or key >= introduced) and (fixed is None or key < fixed)
                   for introduced, fixed in self._bounds)


class Requirement:
    """An edge in a release's dependency graph, in the ecosystem's own order."""
    __slots__ = ("package", "lower", "upper")

    def __init__(self, ecosystem, package, range):
        self.package = package_id(ecosystem, package)
        self.lower = range["introduced"] and order_key(ecosystem, range["introduced"])
        self.upper = range["fixed"] and order_key(ecosystem, range["fixed"])

    def allows(self, release):
        return (self.lower is None or self.lower <= release.key) and (
            self.upper is None or release.key < self.upper)


class Release:
    __slots__ = ("version", "key", "affecting", "yanked", "requires")

    def __init__(self, version, key, requires):
        self.version = version  # as it was released
        self.key = key  # its place in the ecosystem's order
        self.requires = requires
        self.affecting = []  # the advisories containing it, in publication order
        self.yanked = False


class Package:
    """A package's releases in version order, and its advisories."""
    __slots__ = ("ecosystem", "name", "releases", "in_order", "advisories", "targets", "choices")

    def __init__(self, ecosystem, name):
        self.ecosystem = ecosystem
        self.name = name
        self.releases = {}  # order key -> Release
        self.in_order = []
        self.advisories = []
        self.targets = self.choices = None  # the planner's notes; None once anything here changes

    def find(self, version):
        """The release that is this version, however it is written, or None."""
        return self.releases.get(order_key(self.ecosystem, version))

    def add_release(self, version, requires):
        self.targets = None
        edges = tuple(Requirement(self.ecosystem, **item) for item in requires)
        release = Release(version, order_key(self.ecosystem, version), edges)
        release.affecting += (a for a in self.advisories if a.contains(release))
        self.releases[release.key] = release
        insort(self.in_order, release, key=attrgetter("key"))

    def yank(self, release):
        self.targets = None
        release.yanked = True

    def add_advisory(self, advisory):
        self.targets = None
        self.advisories.append(advisory)
        for release in self.in_order:
            if advisory.contains(release):
                release.affecting.append(advisory)

    def revise(self, previous, advisory):
        self.targets = self.choices = None
        self.advisories.remove(previous)
        for release in self.in_order:
            if previous in release.affecting:
                release.affecting.remove(previous)
        if advisory.withdrawn_day is None:
            self.add_advisory(advisory)

    def upgrades_from(self, release):
        """The releases a plan may move a deployment that runs `release` to, oldest first."""
        newer = bisect_right(self.in_order, release.key, key=attrgetter("key"))
        return [candidate for candidate in self.in_order[newer:] if not candidate.yanked]


class Running:
    """A package on a deployment."""
    __slots__ = ("package", "version", "release", "text")

    def __init__(self, package, version):
        self.package = package
        self.version = version  # as its latest scan wrote it
        self.release = package.find(version)
        self.text = None  # what the API shows of it, once it did


class Exposure:
    __slots__ = ("advisory", "opened_day", "fix_by")

    def __init__(self, advisory, opened_day):
        self.advisory = advisory
        self.opened_day = opened_day
        self.fix_by = opened_day + advisory.days_to_fix


class Snapshot:
    """Read-only deployment fields for an interval of days. Package names and the exposure
    list are frozen here, but immutable Running and Exposure objects can be shared across days.
    Exploitation is derived from the advisory timestamp at read time, never its current weight.
    """
    __slots__ = ("id", "team_id", "criticality", "windows", "packages", "last_scan_day",
                 "_active", "_tally", "_via", "_page", "acceptances")

    def __init__(self, id, team_id, criticality, windows):
        self.id = id
        self.team_id = team_id
        self.criticality = criticality
        self.windows = windows
        self.packages = {}
        self.last_scan_day = None
        self.acceptances = {}
        self._active = ()
        self._tally = self._via = self._page = None

    def via(self, package):
        """Sorted distinct roots reaching this package, even through unmet requirements.

        Run a graph walk from each root, never from a cycle without one. A scan, not a
        release or a yank, is what can change the graph of installed release versions.
        """
        if self._via is None:
            paths = {id: [] for id in self.packages}
            children = {id: [r.package for r in item.release.requires if r.package in paths]
                        for id, item in self.packages.items()}
            required = {child for group in children.values() for child in group}
            for root, item in self.packages.items():  # already sorted by ecosystem/name
                if root in required:
                    continue
                stack = [root]
                seen = set()
                while stack:
                    id = stack.pop()
                    if id not in seen:
                        seen.add(id)
                        paths[id].append(item.package.name)
                        stack.extend(children[id])
            self._via = paths
        return self._via[package]

    def active(self):
        return self._active

    def open_exposures(self, ecosystem):
        """Apply the filter before sorting. Keep just the last index per historical view."""
        if self._page is None or self._page[0] != ecosystem:
            active = self.active()
            if ecosystem is not None:
                if not any(item.package.ecosystem == ecosystem for item in self.packages.values()):
                    return ()
                active = (e for e in active if e.advisory.ecosystem == ecosystem)
            self._page = (ecosystem, sorted(active, key=attrgetter("advisory.id")))
        return self._page[1]

    def accepted_until(self, advisory_id, day):
        intervals = self.acceptances.get(advisory_id)
        if intervals:
            i = bisect_right(intervals, day, key=itemgetter(0))
            if i and intervals[i - 1][1] >= day:
                return intervals[i - 1][1]
        return None

    def tally(self, day, common, indexes, epoch, known):
        """Risk per unit of criticality only changes at exploitation or overdue boundaries
        within one snapshot. Also share a tally across identical exposure sets in this read.
        """
        if (self._tally is None or not self._tally[0] <= day < self._tally[1]
                or self._tally[-1] != epoch):
            active = self.active()
            tally = common.get(active)
            if tally is None:
                first, stop = 0, float("inf")
                overdue = exploited = risk = 0
                for exposure in active:
                    advisory = exposure.advisory
                    weight = advisory.severity
                    when = advisory.exploited_day
                    if when is not None and advisory.flagged_day <= known:
                        if when <= day:
                            exploited += 1
                            weight *= EXPLOITED_FACTOR
                            first = max(first, when)
                        else:
                            stop = min(stop, when)
                    if day > exposure.fix_by:
                        overdue += 1
                        weight *= OVERDUE_FACTOR
                        first = max(first, exposure.fix_by + 1)
                    else:
                        stop = min(stop, exposure.fix_by + 1)
                    risk += weight
                tally = common[active] = first, stop, len(active), overdue, exploited, risk, epoch
            self._tally = tally
        _, _, count, overdue, exploited, risk, _ = self._tally
        if self.acceptances and count:
            # Keep shared tallies acceptance-free. Subtract only the risk and overdue
            # contributions of this deployment's covered pairs. Sharing this index for
            # one request avoids storing a second copy of every historical exposure.
            active = self.active()
            held = indexes.get(active)
            if held is None:
                held = indexes[active] = {e.advisory.id: e for e in active}
            for advisory_id in self.acceptances:
                e = held.get(advisory_id)
                if e is None or self.accepted_until(advisory_id, day) is None:
                    continue
                weight = e.advisory.severity
                if e.advisory.exploited_at(day, known):
                    weight *= EXPLOITED_FACTOR
                if day > e.fix_by:
                    weight *= OVERDUE_FACTOR
                    overdue -= 1
                risk -= weight
        return count, overdue, exploited, risk * self.criticality


class Deployment(Snapshot):
    __slots__ = ("freezes", "exposures", "timeline")

    def __init__(self, id, team_id, criticality, windows):
        super().__init__(id, team_id, criticality, windows)
        self.freezes = []  # [(first day, last day)]
        self.exposures = {}  # package id -> {advisory id: Exposure}, if it has any
        self.timeline = Timeline()

    def upgradable_on(self, day):
        """Whether the plan for `day` may upgrade it."""
        return day % 7 in self.windows and not any(
            first <= day <= last for first, last in self.freezes)

    def active(self):
        if self._active is None:
            self._active = tuple(chain.from_iterable(group.values() for group in self.exposures.values()))
        return self._active

    def touch(self):
        self._tally = self._active = self._page = None

    def snapshot(self):
        # Packages are replaced, not mutated, by scans. Acceptances are monotonic by
        # request day, so an older view can safely look up the intervals for its date.
        before = Snapshot(self.id, self.team_id, self.criticality, self.windows)
        before.last_scan_day = self.last_scan_day
        before.packages = self.packages
        before.acceptances = self.acceptances
        before._active = self.active()
        return before

    def restore(self, snapshot):
        self.criticality, self.windows = snapshot.criticality, snapshot.windows
        self.packages, self.last_scan_day = snapshot.packages, snapshot.last_scan_day
        self.exposures = {}
        for exposure in snapshot.active():
            a = exposure.advisory
            self.exposures.setdefault(a.package_id, {})[a.id] = exposure
        self._via = None
        self.touch()

    def changing(self, day):
        self.timeline.changing(self, day)

    def at(self, day, known=None):
        return self.timeline.at(self, day, known)


class Fleet:
    def __init__(self):
        self.day = 0  # the highest accepted day
        self.teams = set()
        self.deployments = {}
        self.deployment_order = []
        self.packages = {}  # package id -> Package
        self.advisories = {}
        self.plan_inputs = None  # planner snapshot; invalidated by inventory or feed changes
        self.planned_days = set()
        self.has_requirements = False
        self._coverage = OrderedDict()  # recent (release, revision prefix) -> covering revisions
        self.has_acceptances = False
        self._latest_open = {}  # coalesce simultaneous openings across deployments
        self._recent_views = OrderedDict()
        self.revisions = []  # (day, acceptance order, coverage revision)
        self._serial = 0
        self._flags = []  # discovery days, including flags with retroactive effect

    @property
    def needs_bundle_planner(self):
        # Acceptance is a per-deployment exception even for an otherwise isolated package.
        return self.has_requirements or self.has_acceptances

    # Changes ------------------------------------------------------------------------------

    def found(self, teams, deployments):
        """Set up the teams and deployments of a reset."""
        self.teams = set(teams)
        for item in deployments:
            self.deployments[item["deployment_id"]] = Deployment(
                item["deployment_id"], item["team_id"], item["criticality"], item["windows"])
        self.deployment_order = sorted(self.deployments)

    def advance(self, day):
        self.day = max(self.day, day)

    def _package(self, ecosystem, name):
        id = package_id(ecosystem, name)
        if id not in self.packages:
            self.packages[id] = Package(ecosystem, name)
        return self.packages[id]

    def release(self, day, ecosystem, package, version, requires=()):
        self.advance(day)
        self.plan_inputs = None
        self.has_requirements |= bool(requires)
        self._package(ecosystem, package).add_release(version, requires)

    def yank(self, day, ecosystem, package, version):
        self.advance(day)
        self.plan_inputs = None
        self._package(ecosystem, package).yank(self.find_release(ecosystem, package, version))

    def _opening(self, advisory, day):
        exposure = self._latest_open.get(advisory)
        if exposure is None or exposure.opened_day != day:
            exposure = self._latest_open[advisory] = Exposure(advisory, day)
        return exposure

    def publish(self, day, advisory_id, ecosystem, package, ranges, severity, likelihood):
        self.advance(day)
        self.plan_inputs = None
        advisory = Advisory(advisory_id, ecosystem, package, ranges, severity, likelihood, day)
        self._package(ecosystem, package).add_advisory(advisory)
        self._install(day, advisory)

    def amend(self, day, advisory_id, ranges=None, severity=None):
        self.advance(day)
        previous = self.advisories[advisory_id]
        advisory = previous.revise(day, ranges, severity)
        self.packages[advisory.package_id].revise(previous, advisory)
        self._install(day, advisory)

    def withdraw(self, day, advisory_id):
        self.amend(day, advisory_id)

    def _install(self, day, advisory):
        self.plan_inputs = None
        self.advisories[advisory.id] = advisory
        self._serial += 1
        self.revisions.append((day, self._serial, advisory))
        for deployment in self.deployments.values():
            self._apply_revision(deployment, advisory, day)

    def _apply_revision(self, deployment, advisory, day):
        p = advisory.package_id
        running = deployment.packages.get(p)
        if running is None:
            return
        held = deployment.exposures.get(p, {})
        previous = held.get(advisory.id)
        covered = advisory.contains(running.release)
        if not (covered or previous):
            return
        deployment.changing(day)
        held.pop(advisory.id, None)
        if covered:
            opened = previous.opened_day if previous else day
            held[advisory.id] = self._opening(advisory, opened)
            deployment.exposures[p] = held
        elif not held:
            deployment.exposures.pop(p, None)
        deployment.touch()

    def flag_exploited(self, day, advisory_id, since=None):
        self.advance(day)
        self.plan_inputs = None
        self._flags.append(day)
        # Discovery applies across coverage revisions, even to snapshots already cached.
        for _, _, advisory in self.revisions:
            if advisory.id == advisory_id:
                advisory.exploited_day = day if since is None else since
                advisory.flagged_day = day
        self.packages[self.advisories[advisory_id].package_id].targets = None

    def _affecting(self, running, prefix):
        """Coverage at one scan moment, not necessarily today's coverage. Revisions
        are in acceptance order within each day, including same-day close/reopen pairs.
        """
        release = running.release
        if prefix == len(self.revisions):
            return release.affecting
        key = release, prefix
        if key not in self._coverage:
            package = running.package
            versions = {}
            for _, _, a in self.revisions[:prefix]:
                if a.package == package.name and a.ecosystem == package.ecosystem:
                    versions.pop(a.id, None)
                    versions[a.id] = a
            self._coverage[key] = tuple(a for a in versions.values() if a.contains(release))
            if len(self._coverage) > 4096:
                self._coverage.popitem(last=False)
        return self._coverage[key]

    def scan(self, day, deployment_id, changed, gone=()):
        """Journal deltas refer to the live inventory at *arrival*. Materialize a full,
        immutable report before inserting it into the deployment's event-time sequence.
        Even an unchanged report can be the boundary of a future late correction.
        """
        self.advance(day)
        deployment = self.deployments[deployment_id]
        reported = deployment.packages
        if changed or gone:
            reported = reported.copy()
            for p in gone:
                del reported[p]
            old_count = len(reported)
            for p, version in changed.items():
                reported[p] = Running(self.packages[p], version)
            if len(reported) > old_count:
                reported = dict(sorted(reported.items()))
        self._serial += 1
        timeline = deployment.timeline
        timeline.remember(day, self._serial, reported, self.day)
        if day == self.day:
            if changed or gone:
                self.plan_inputs = None
            self._apply_scan(deployment, day, reported, len(self.revisions))
            return

        self.plan_inputs = None
        timeline.rewind(deployment, day, self.day)
        prefix = bisect_right(self.revisions, day, key=itemgetter(0))
        self._apply_scan(deployment, day, reported, prefix)
        # A later report may restore a version yet continue an exposure now opened on
        # a different day. Replay this one deployment all the way back to the present.
        for effective, _, event in timeline.later(day, self.revisions):
            if isinstance(event, Advisory):
                self._apply_revision(deployment, event, effective)
                prefix += 1
            elif isinstance(event, dict):
                self._apply_scan(deployment, effective, event, prefix)
            else:
                self._apply_change(deployment, effective, *event)

    def _apply_scan(self, deployment, day, reported, prefix):
        deployment.changing(day)
        deployment.last_scan_day = day
        previous = deployment.packages
        if reported is previous:
            return
        for p in previous:
            if p not in reported:
                deployment.exposures.pop(p, None)
        for p, item in reported.items():
            if previous.get(p) is item:
                continue
            before = deployment.exposures.pop(p, {})
            covering = self._affecting(item, prefix)
            if covering:
                deployment.exposures[p] = {
                    a.id: before.get(a.id) or self._opening(a, day) for a in covering}
        deployment.packages = reported
        deployment._via = None
        deployment.touch()

    def change(self, day, deployment_id, criticality=None, windows=None):
        self.advance(day)
        deployment = self.deployments[deployment_id]
        self._serial += 1
        deployment.timeline.remember(day, self._serial, (criticality, windows), self.day)
        self._apply_change(deployment, day, criticality, windows)

    @staticmethod
    def _apply_change(deployment, day, criticality, windows):
        deployment.changing(day)
        if criticality is not None:
            deployment.criticality = criticality
        if windows is not None:
            deployment.windows = windows
        deployment.touch()

    def accept(self, day, deployment_id, advisory_id, until):
        self.advance(day)
        self.has_acceptances = True
        self.plan_inputs = None
        deployment = self.deployments[deployment_id]
        intervals = deployment.acceptances.setdefault(advisory_id, [])
        # Starts are nondecreasing. Only a new maximum can extend the covered interval.
        if not intervals or until > intervals[-1][1]:
            intervals.append((day, until))
        deployment.touch()

    def freeze(self, day, deployment_id, until, **first):
        self.advance(day)
        # `from` cannot be the name of a parameter in Python.
        self.deployments[deployment_id].freezes.append((first["from"], until))

    def record_plan(self, day, slots, upgrades):
        self.advance(day)
        self.planned_days.add(day)

    # Views --------------------------------------------------------------------------------

    def find_release(self, ecosystem, package, version):
        """The release that is this version, however it is written, or None."""
        found = self.packages.get(package_id(ecosystem, package))
        return found and found.find(version)

    def summary(self, day, known=None):
        if known is None:
            known = self.day
        epoch = bisect_right(self._flags, known)
        totals = [0, 0, 0, 0]
        common, indexes = {}, {}
        for deployment in self.deployments.values():
            view = deployment.at(day, known)
            for i, value in enumerate(view.tally(day, common, indexes, epoch, known)):
                totals[i] += value
        open_exposures, overdue, exploited, risk = totals
        return {"day": day, "open_exposures": open_exposures, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}

    def exposures_page(self, visible, ecosystem, after, limit, day, known=None):
        """Up to `limit` open exposures of the deployments `visible` accepts, in one ecosystem
        or (None) in all, in (deployment, advisory) order from just past `after`, and whether
        more follow."""
        after_deployment, after_advisory = after or ("", "")
        page = []
        start = bisect_left(self.deployment_order, after_deployment)
        for deployment_id in self.deployment_order[start:]:
            deployment = self.deployments[deployment_id]
            if not visible(deployment):
                continue
            deployment = deployment.at(day, known)
            # Only derived indexes expire. The historical inventory and exposure lifetimes
            # remain available even if operators page through every day in the quarter.
            if deployment in self._recent_views:
                self._recent_views.move_to_end(deployment)
            else:
                self._recent_views[deployment] = None
                if len(self._recent_views) > INDEXED_VIEWS:
                    old, _ = self._recent_views.popitem(last=False)
                    old._page = old._via = None
            for exposure in deployment.open_exposures(ecosystem):
                if deployment_id == after_deployment and exposure.advisory.id <= after_advisory:
                    continue
                if len(page) == limit:
                    return page, True
                page.append((deployment, exposure))
        return page, False
