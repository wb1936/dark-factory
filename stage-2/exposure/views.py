"""What the API shows of the fleet, and the answer to each kind of accepted change."""
import json


def to_json(value):
    return json.dumps(value, separators=(",", ":"))


def advisory_view(advisory):
    return {"advisory_id": advisory.id, "ecosystem": advisory.ecosystem,
            "package": advisory.package, "ranges": advisory.ranges,
            "severity": advisory.severity, "likelihood": advisory.likelihood,
            "published_day": advisory.published_day, "exploited_day": advisory.exploited_day}


def deployment_view(deployment):
    return {"deployment_id": deployment.id, "team_id": deployment.team_id,
            "criticality": deployment.criticality, "windows": deployment.windows,
            "packages": [{"ecosystem": running.package.ecosystem, "package": running.package.name,
                          "version": running.version}
                         for _, running in sorted(deployment.packages.items())],
            "last_scan_day": deployment.last_scan_day}


def exposure_view(deployment, exposure, day):
    advisory = exposure.advisory
    return {"deployment_id": deployment.id, "advisory_id": advisory.id,
            "ecosystem": advisory.ecosystem, "package": advisory.package,
            "version": deployment.packages[advisory.package_id].version,
            "opened_day": exposure.opened_day, "fix_by": exposure.fix_by,
            "exploited": advisory.exploited_day is not None, "overdue": day > exposure.fix_by}


def _changed_token(fleet, change):
    return {"token": {**change["holder"], "day": change["day"]}}


def _changed_release(fleet, change):
    return {"release": {field: change[field]
                        for field in ("ecosystem", "package", "version", "day")}}


def _changed_yank(fleet, change):
    release = fleet.find_release(change["ecosystem"], change["package"], change["version"])
    return {"yank": {"ecosystem": change["ecosystem"], "package": change["package"],
                     "version": release.version, "day": change["day"]}}


def _changed_freeze(fleet, change):
    return {"freeze": {field: change[field] for field in ("deployment_id", "from", "until", "day")}}


def _changed_advisory(fleet, change):
    return {"advisory": advisory_view(fleet.advisories[change["advisory_id"]])}


def _changed_deployment(fleet, change):
    return {"deployment": deployment_view(fleet.deployments[change["deployment_id"]])}


def _changed_plan(fleet, change):
    return {"plan": fleet.plans[change["day"]]}


ANSWERS = {
    "give_token": (200, _changed_token),
    "release": (201, _changed_release),
    "yank": (200, _changed_yank),
    "publish": (201, _changed_advisory),
    "flag_exploited": (200, _changed_advisory),
    "scan": (200, _changed_deployment),
    "change": (200, _changed_deployment),
    "freeze": (201, _changed_freeze),
    "record_plan": (201, _changed_plan),
}


def answer(fleet, stage, name, change):
    """The (status, JSON text) with which the service of `stage` answers a change just made."""
    status, view = ANSWERS[name]
    text = to_json(view(fleet, change))
    if stage == 1:
        # That service had plain packages only and did not say so. Quotes inside a JSON string
        # are escaped, so this text is always the field and never a part of a value.
        text = text.replace('"ecosystem":"plain",', "")
    return status, text
