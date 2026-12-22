"""What the API shows of the fleet, and the answer to each kind of accepted change."""
import json
from functools import lru_cache


def to_json(value):
    return json.dumps(value, separators=(",", ":"))


@lru_cache(maxsize=65536)
def _package_text(package, version):
    ecosystem, _, name = package.partition("/")
    return to_json({"ecosystem": ecosystem, "package": name, "version": version})


def _running_text(id, running):
    running.text = _package_text(id, running.version)
    return running.text


def advisory_view(advisory, stage=4):
    record = {"advisory_id": advisory.id, "ecosystem": advisory.ecosystem,
              "package": advisory.package, "ranges": advisory.ranges,
              "severity": advisory.severity, "likelihood": advisory.likelihood,
              "published_day": advisory.published_day, "exploited_day": advisory.exploited_day}
    if stage >= 4:
        record.update(amended_day=advisory.amended_day, withdrawn_day=advisory.withdrawn_day)
    return record


def deployment_text(deployment):
    """The record of a deployment. The packages are put in as text: a restart and an import
    repeat the answer to every scan there was, and most packages are the same each time."""
    packages = ",".join([running.text or _running_text(id, running)
                         for id, running in deployment.packages.items()])
    record = to_json({"deployment_id": deployment.id, "team_id": deployment.team_id,
                      "criticality": deployment.criticality, "windows": deployment.windows,
                      "packages": [], "last_scan_day": deployment.last_scan_day})
    return '{"deployment":' + record.replace("[]", f"[{packages}]", 1) + "}"


def exposure_view(deployment, exposure, day, known):
    advisory = exposure.advisory
    accepted = deployment.accepted_until(advisory.id, day)
    return {"deployment_id": deployment.id, "advisory_id": advisory.id,
            "ecosystem": advisory.ecosystem, "package": advisory.package,
            "version": deployment.packages[advisory.package_id].version,
            "via": deployment.via(advisory.package_id),
            "opened_day": exposure.opened_day, "fix_by": exposure.fix_by,
            "exploited": advisory.exploited_at(day, known), "accepted_until": accepted,
            "overdue": accepted is None and day > exposure.fix_by}


def _changed_token(fleet, change):
    return to_json({"token": {**change["holder"], "day": change["day"]}})


def _changed_release(fleet, change):
    return to_json({"release": {field: change[field]
                                for field in ("ecosystem", "package", "version", "day")}})


def _changed_yank(fleet, change):
    release = fleet.find_release(change["ecosystem"], change["package"], change["version"])
    return to_json({"yank": {"ecosystem": change["ecosystem"], "package": change["package"],
                             "version": release.version, "day": change["day"]}})


def _changed_acceptance(fleet, change):
    return to_json({"acceptance": {"deployment_id": change["deployment_id"],
                                   "advisory_id": change["advisory_id"],
                                   "from": change["day"], "until": change["until"]}})


def _changed_freeze(fleet, change):
    return to_json({"freeze": {field: change[field]
                               for field in ("deployment_id", "from", "until", "day")}})


def _changed_advisory(fleet, change, stage):
    return to_json({"advisory": advisory_view(fleet.advisories[change["advisory_id"]], stage)})


def _changed_deployment(fleet, change):
    return deployment_text(fleet.deployments[change["deployment_id"]])


def _changed_plan(fleet, change):
    # There may be thousands of upgrades, and those of one slot differ only in their deployment,
    # so they are put in as text. No character of an id needs an escape.
    upgrades = []
    for package, version, deployments in change["upgrades"]:
        rest = _package_text(package, version)[1:]
        upgrades += [f'{{"deployment_id":"{id}",{rest}' for id in deployments]
    plan = to_json({"plan": {"day": change["day"], "slots": change["slots"], "upgrades": []}})
    return plan.replace("[]", f"[{','.join(upgrades)}]")


ANSWERS = {
    "give_token": (200, _changed_token),
    "release": (201, _changed_release),
    "yank": (200, _changed_yank),
    "publish": (201, _changed_advisory),
    "amend": (200, _changed_advisory),
    "withdraw": (200, _changed_advisory),
    "flag_exploited": (200, _changed_advisory),
    "scan": (200, _changed_deployment),
    "change": (200, _changed_deployment),
    "freeze": (201, _changed_freeze),
    "accept": (201, _changed_acceptance),
    "record_plan": (201, _changed_plan),
}


def answer(fleet, stage, name, change):
    """The (status, JSON text) with which the service of `stage` answers a change just made."""
    status, write = ANSWERS[name]
    if stage >= 3 and name == "release":
        # Canonical field order survives journal replay, including nested range fields.
        requirements = [{"package": item["package"], "range": {
            "introduced": item["range"]["introduced"], "fixed": item["range"]["fixed"]}}
            for item in change.get("requires", ())]
        return status, to_json({"release": {"ecosystem": change["ecosystem"],
                                            "package": change["package"], "version": change["version"],
                                            "day": change["day"], "requires": requirements}})
    text = write(fleet, change, stage) if write is _changed_advisory else write(fleet, change)
    if stage == 1:
        # That service had plain packages only and did not say so. Quotes inside a JSON string
        # are escaped, so this text is always the field and never a part of a value.
        text = text.replace('"ecosystem":"plain",', "")
    return status, text
