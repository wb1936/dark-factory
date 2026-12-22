"""The fleet: what is released, what is vulnerable, what runs, and what is exposed.

`Fleet` holds the whole domain state in memory. Its mutating methods are the only way that
state changes, they never refuse (callers check first), and they depend on nothing but their
arguments, so replaying the same calls rebuilds the same fleet.
"""
from bisect import bisect_left, bisect_right, insort
from operator import attrgetter, itemgetter

from .versions import order_key

EXPLOITED_FACTOR = 10
OVERDUE_FACTOR = 5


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
                 "published_day", "exploited_day", "days_to_fix", "_bounds")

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
        self.exploited_day = None
        self.days_to_fix = days_to_fix(severity)
        self._bounds = [tuple(r[end] and order_key(ecosystem, r[end])
                              for end in ("introduced", "fixed")) for r in ranges]

    @property
    def weight(self):
        """What an exposure to it weighs per unit of criticality, before it is overdue."""
        return self.severity * (1 if self.exploited_day is None else EXPLOITED_FACTOR)

    def contains(self, release):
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

    def flag_exploited(self, advisory, day):
        self.targets = None
        advisory.exploited_day = day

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


class Deployment:
    __slots__ = ("id", "team_id", "criticality", "windows", "freezes", "packages",
                 "last_scan_day", "exposures", "_tally", "_tally_day", "_via")

    def __init__(self, id, team_id, criticality, windows):
        self.id = id
        self.team_id = team_id
        self.criticality = criticality
        self.windows = windows
        self.freezes = []  # [(first day, last day)]
        self.packages = {}  # package id -> Running, in the order of the ids
        self.last_scan_day = None
        self.exposures = {}  # package id -> {advisory id: Exposure}, if it has any
        self._tally = None
        self._tally_day = None
        self._via = None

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

    def upgradable_on(self, day):
        """Whether the plan for `day` may upgrade it."""
        return day % 7 in self.windows and not any(
            first <= day <= last for first, last in self.freezes)

    def open_exposures(self):
        """[(advisory id, Exposure)] in advisory order."""
        return sorted((item for held in self.exposures.values() for item in held.items()),
                      key=itemgetter(0))

    def touch(self):
        """Forget the cached tally after a change to anything it counts."""
        self._tally = None

    def tally(self, day):
        """(open, overdue, exploited, risk) of the open exposures on `day`."""
        if self._tally is None or self._tally_day != day:
            count = overdue = exploited = risk = 0
            for held in self.exposures.values():
                count += len(held)
                for exposure in held.values():
                    weight = exposure.advisory.weight
                    if exposure.advisory.exploited_day is not None:
                        exploited += 1
                    if day > exposure.fix_by:
                        overdue += 1
                        weight *= OVERDUE_FACTOR
                    risk += weight
            self._tally = (count, overdue, exploited, risk * self.criticality)
            self._tally_day = day
        return self._tally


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

    def publish(self, day, advisory_id, ecosystem, package, ranges, severity, likelihood):
        self.advance(day)
        self.plan_inputs = None
        advisory = Advisory(advisory_id, ecosystem, package, ranges, severity, likelihood, day)
        self.advisories[advisory_id] = advisory
        self._package(ecosystem, package).add_advisory(advisory)
        for deployment in self.deployments.values():
            running = deployment.packages.get(advisory.package_id)
            if running is not None and advisory.contains(running.release):
                held = deployment.exposures.setdefault(advisory.package_id, {})
                held[advisory_id] = Exposure(advisory, day)
                deployment.touch()

    def flag_exploited(self, day, advisory_id):
        self.advance(day)
        self.plan_inputs = None
        advisory = self.advisories[advisory_id]
        self.packages[advisory.package_id].flag_exploited(advisory, day)
        for deployment in self.deployments.values():
            if advisory_id in deployment.exposures.get(advisory.package_id, ()):
                deployment.touch()

    def scan(self, day, deployment_id, changed, gone=()):
        """Take over what a scan reports, given as its difference from the one before: the
        packages whose version now reads differently and those no longer there. An exposure
        that holds before and after stays open."""
        self.advance(day)
        deployment = self.deployments[deployment_id]
        if changed or gone:
            self.plan_inputs = None
            deployment._via = None
        for id in gone:
            del deployment.packages[id]
            deployment.exposures.pop(id, None)
        known = len(deployment.packages)
        for id, version in changed.items():
            running = deployment.packages[id] = Running(self.packages[id], version)
            before = deployment.exposures.pop(id, {})
            if running.release.affecting:
                deployment.exposures[id] = {
                    advisory.id: before.get(advisory.id) or Exposure(advisory, day)
                    for advisory in running.release.affecting}
        if len(deployment.packages) > known:
            deployment.packages = dict(sorted(deployment.packages.items()))
        deployment.last_scan_day = day
        deployment.touch()

    def change(self, day, deployment_id, criticality=None, windows=None):
        self.advance(day)
        deployment = self.deployments[deployment_id]
        if criticality is not None:
            deployment.criticality = criticality
        if windows is not None:
            deployment.windows = windows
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

    def summary(self):
        totals = [0, 0, 0, 0]
        for deployment in self.deployments.values():
            for i, value in enumerate(deployment.tally(self.day)):
                totals[i] += value
        open_exposures, overdue, exploited, risk = totals
        return {"day": self.day, "open_exposures": open_exposures, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}

    def exposures_page(self, visible, ecosystem, after, limit):
        """Up to `limit` open exposures of the deployments `visible` accepts, in one ecosystem
        or (None) in all, in (deployment, advisory) order from just past `after`, and whether
        more follow."""
        after_deployment, after_advisory = after or ("", "")
        page = []
        start = bisect_left(self.deployment_order, after_deployment)
        for deployment_id in self.deployment_order[start:]:
            deployment = self.deployments[deployment_id]
            if not deployment.exposures or not visible(deployment):
                continue
            for advisory_id, exposure in deployment.open_exposures():
                if deployment_id == after_deployment and advisory_id <= after_advisory:
                    continue
                if ecosystem and exposure.advisory.ecosystem != ecosystem:
                    continue
                if len(page) == limit:
                    return page, True
                page.append((deployment, exposure))
        return page, False
