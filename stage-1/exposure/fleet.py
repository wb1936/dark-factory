"""The fleet: what is released, what is vulnerable, what runs, and what is exposed.

`Fleet` holds the whole domain state in memory. Its mutating methods are the only way that
state changes, they never refuse (callers check first), and they depend on nothing but their
arguments, so replaying the same calls rebuilds the same fleet.
"""
from bisect import bisect_left, bisect_right, insort
from operator import itemgetter

from .versions import parse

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


class Advisory:
    __slots__ = ("id", "package", "ranges", "severity", "likelihood",
                 "published_day", "exploited_day", "days_to_fix", "_bounds")

    def __init__(self, id, package, ranges, severity, likelihood, published_day):
        self.id = id
        self.package = package
        self.ranges = ranges  # [{"introduced": version or None, "fixed": version or None}]
        self.severity = severity
        self.likelihood = likelihood
        self.published_day = published_day
        self.exploited_day = None
        self.days_to_fix = days_to_fix(severity)
        self._bounds = [tuple(r[end] and parse(r[end]) for end in ("introduced", "fixed"))
                        for r in ranges]

    @property
    def weight(self):
        """What an exposure to it weighs per unit of criticality, before it is overdue."""
        return self.severity * (1 if self.exploited_day is None else EXPLOITED_FACTOR)

    def contains(self, version):
        version = parse(version)
        return any((introduced is None or version >= introduced)
                   and (fixed is None or version < fixed)
                   for introduced, fixed in self._bounds)


class Package:
    """A package's releases in version order, and the advisories containing each of them."""
    __slots__ = ("versions", "affecting", "advisories", "best_releases")

    def __init__(self):
        self.versions = []
        self.affecting = {}  # released version -> [Advisory], in publication order
        self.advisories = []
        self.best_releases = {}  # the planner's answers, good until something here changes

    def add_release(self, version):
        self.best_releases.clear()
        insort(self.versions, version, key=parse)
        self.affecting[version] = [a for a in self.advisories if a.contains(version)]

    def add_advisory(self, advisory):
        self.best_releases.clear()
        self.advisories.append(advisory)
        for version, affecting in self.affecting.items():
            if advisory.contains(version):
                affecting.append(advisory)

    def flag_exploited(self, advisory, day):
        self.best_releases.clear()
        advisory.exploited_day = day

    def newer_than(self, version):
        return self.versions[bisect_right(self.versions, parse(version), key=parse):]


class Exposure:
    __slots__ = ("advisory", "opened_day", "fix_by")

    def __init__(self, advisory, opened_day):
        self.advisory = advisory
        self.opened_day = opened_day
        self.fix_by = opened_day + advisory.days_to_fix


class Deployment:
    __slots__ = ("id", "team_id", "criticality", "windows", "packages", "last_scan_day",
                 "exposures", "_tally", "_tally_day")

    def __init__(self, id, team_id, criticality, windows):
        self.id = id
        self.team_id = team_id
        self.criticality = criticality
        self.windows = windows
        self.packages = {}  # package name -> version
        self.last_scan_day = None
        self.exposures = {}  # package name -> {advisory id: Exposure}, if it has any
        self._tally = None
        self._tally_day = None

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
        self.packages = {}
        self.advisories = {}
        self.plan_inputs = None  # planner snapshot; invalidated by inventory or feed changes
        self.plans = {}  # day -> the plan, as the API shows it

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

    def _package(self, name):
        if name not in self.packages:
            self.packages[name] = Package()
        return self.packages[name]

    def release(self, day, package, version):
        self.advance(day)
        self.plan_inputs = None
        self._package(package).add_release(version)

    def publish(self, day, advisory_id, package, ranges, severity, likelihood):
        self.advance(day)
        self.plan_inputs = None
        advisory = Advisory(advisory_id, package, ranges, severity, likelihood, day)
        self.advisories[advisory_id] = advisory
        self._package(package).add_advisory(advisory)
        for deployment in self.deployments.values():
            version = deployment.packages.get(package)
            if version is not None and advisory.contains(version):
                held = deployment.exposures.setdefault(package, {})
                held[advisory_id] = Exposure(advisory, day)
                deployment.touch()

    def flag_exploited(self, day, advisory_id):
        self.advance(day)
        self.plan_inputs = None
        advisory = self.advisories[advisory_id]
        self.packages[advisory.package].flag_exploited(advisory, day)
        for deployment in self.deployments.values():
            if advisory_id in deployment.exposures.get(advisory.package, ()):
                deployment.touch()

    def scan(self, day, deployment_id, changed, gone=()):
        """Take over what a scan reports, given as its difference from the one before: the
        packages now at another version and those no longer there. An exposure that holds
        before and after stays open."""
        self.advance(day)
        deployment = self.deployments[deployment_id]
        if changed or gone:
            self.plan_inputs = None
        for name in gone:
            del deployment.packages[name]
            deployment.exposures.pop(name, None)
        for name, version in changed.items():
            deployment.packages[name] = version
            before = deployment.exposures.pop(name, {})
            affecting = self.packages[name].affecting[version]
            if affecting:
                deployment.exposures[name] = {
                    advisory.id: before.get(advisory.id) or Exposure(advisory, day)
                    for advisory in affecting}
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

    def record_plan(self, day, slots, upgrades):
        self.advance(day)
        self.plans[day] = {"day": day, "slots": slots, "upgrades": upgrades}

    # Views --------------------------------------------------------------------------------

    def is_released(self, package, version):
        found = self.packages.get(package)
        return found is not None and version in found.affecting

    def summary(self):
        totals = [0, 0, 0, 0]
        for deployment in self.deployments.values():
            for i, value in enumerate(deployment.tally(self.day)):
                totals[i] += value
        open_exposures, overdue, exploited, risk = totals
        return {"day": self.day, "open_exposures": open_exposures, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}

    def exposures_page(self, visible, after, limit):
        """Up to `limit` open exposures of the deployments `visible` accepts, in
        (deployment, advisory) order from just past `after`, and whether more follow."""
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
                if len(page) == limit:
                    return page, True
                page.append((deployment, exposure))
        return page, False
