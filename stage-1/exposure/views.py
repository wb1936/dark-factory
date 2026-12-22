"""What the API shows of the fleet, and the answer to each kind of accepted change."""
import json


def to_json(value):
    return json.dumps(value, separators=(",", ":"))


def advisory_view(advisory):
    return {"advisory_id": advisory.id, "package": advisory.package, "ranges": advisory.ranges,
            "severity": advisory.severity, "likelihood": advisory.likelihood,
            "published_day": advisory.published_day, "exploited_day": advisory.exploited_day}


def deployment_view(deployment):
    return {"deployment_id": deployment.id, "team_id": deployment.team_id,
            "criticality": deployment.criticality, "windows": deployment.windows,
            "packages": [{"package": name, "version": deployment.packages[name]}
                         for name in sorted(deployment.packages)],
            "last_scan_day": deployment.last_scan_day}


def exposure_view(deployment, exposure, day):
    advisory = exposure.advisory
    return {"deployment_id": deployment.id, "advisory_id": advisory.id,
            "package": advisory.package, "version": deployment.packages[advisory.package],
            "opened_day": exposure.opened_day, "fix_by": exposure.fix_by,
            "exploited": advisory.exploited_day is not None, "overdue": day > exposure.fix_by}


def _changed_token(fleet, change):
    return {"token": {**change["holder"], "day": change["day"]}}


def _changed_release(fleet, change):
    return {"release": {field: change[field] for field in ("package", "version", "day")}}


def _changed_advisory(fleet, change):
    return {"advisory": advisory_view(fleet.advisories[change["advisory_id"]])}


def _changed_deployment(fleet, change):
    return {"deployment": deployment_view(fleet.deployments[change["deployment_id"]])}


def _changed_plan(fleet, change):
    return {"plan": fleet.plans[change["day"]]}


ANSWERS = {
    "give_token": (200, _changed_token),
    "release": (201, _changed_release),
    "publish": (201, _changed_advisory),
    "flag_exploited": (200, _changed_advisory),
    "scan": (200, _changed_deployment),
    "change": (200, _changed_deployment),
    "record_plan": (201, _changed_plan),
}


def answer(fleet, name, change):
    """The (status, JSON text) that answers a change just made to the fleet."""
    status, view = ANSWERS[name]
    return status, to_json(view(fleet, change))
