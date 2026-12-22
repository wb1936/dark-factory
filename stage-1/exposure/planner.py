"""Which upgrades go on a day's plan."""
from .fleet import EXPLOITED_FACTOR, OVERDUE_FACTOR


def _weight(exposure, day):
    advisory = exposure.advisory
    weight = advisory.severity * (EXPLOITED_FACTOR if advisory.exploited_day is not None else 1)
    return weight * (OVERDUE_FACTOR if day > exposure.fix_by else 1)


def _fresh_weight(advisory):
    return advisory.severity * (EXPLOITED_FACTOR if advisory.exploited_day is not None else 1)


def _best_upgrade(fleet, name, version, exposures, day):
    """(weight saved, version) of the best upgrade that closes one of `exposures`, or None."""
    package = fleet.packages[name]
    now = sum(_weight(exposure, day) for exposure in exposures)
    held = {exposure.advisory.id: exposure for exposure in exposures}
    best = None
    for candidate in package.newer_than(version):
        kept = left = 0
        for advisory in package.affecting[candidate]:
            exposure = held.get(advisory.id)
            if exposure:
                kept += 1
                left += _weight(exposure, day)
            else:
                left += _fresh_weight(advisory)
        if kept < len(exposures) and (best is None or now - left >= best[0]):
            best = (now - left, candidate)
    return best


def plan(fleet, day, slots):
    """Up to `slots` upgrades, the ones that save the most weight first."""
    choices = []
    for deployment in fleet.deployments.values():
        if day % 7 not in deployment.windows or not deployment.exposures:
            continue
        by_package = {}
        for exposure in deployment.exposures.values():
            by_package.setdefault(exposure.advisory.package, []).append(exposure)
        for name, exposures in by_package.items():
            best = _best_upgrade(fleet, name, deployment.packages[name], exposures, day)
            if best:
                saved, version = best
                choices.append((-saved * deployment.criticality, deployment.id, name, version))
    choices.sort()
    return [{"deployment_id": deployment_id, "package": name, "version": version}
            for _, deployment_id, name, version in choices[:slots]]
