"""Validate an untrusted journal against the state *before* each entry.

A checksum catches accidental changes, not impossible histories. Reuse the request
validators where the journal contains the original body. Scans are deltas, tokens
are digests and refused requests retain only a fingerprint and their reply.

An export may span multiple upgrades. Stage markers select the format of the following
entries, and the document format must match the final stage.
"""
import hashlib
import json
import re

from . import bundles, validation
from .fleet import is_plain
from .journal import FORMAT
from .refusals import Invalid
from .state import STAGE, State, holder_name

FORMATS = {'exposure-journal-1': 1, 'exposure-journal-2': 2,
           'exposure-journal-3': 3, FORMAT: STAGE}
STAGE_1_FIELDS = {
    'release': {'day', 'package', 'version'},
    'publish': {'day', 'advisory_id', 'package', 'ranges', 'severity', 'likelihood'},
}
STAGE_2_CHANGES = {'yank', 'freeze'}
STAGE_4_CHANGES = {'amend', 'withdraw', 'accept'}

DIGEST = re.compile('[0-9a-f]{64}')
# Each change: who makes it (None: a team or ops), its path, and the 409s of its own.
ROUTES = {
    'release': ('feed', '/releases', ('already_released',)),
    'yank': ('feed', '/yanks', ('unknown_release', 'already_yanked')),
    'publish': ('feed', '/advisories', ('already_exists',)),
    'amend': ('feed', '/advisories/{advisory_id}/amendments', ('withdrawn',)),
    'withdraw': ('feed', '/advisories/{advisory_id}/withdrawal', ('withdrawn',)),
    'flag_exploited': ('feed', '/advisories/{advisory_id}/exploited',
                       ('already_exploited', 'before_publication', 'withdrawn')),
    'scan': ('scanner', '/deployments/{deployment_id}/scans', ('unknown_release',)),
    'change': ('ops', '/deployments/{deployment_id}/changes', ()),
    'freeze': (None, '/freezes', ()),
    'accept': (None, '/acceptances', ('not_exposed',)),
    'give_token': ('ops', '/tokens', ('token_taken',)),
    'record_plan': ('ops', '/plans', ('already_planned',)),
}


def _require(condition):
    if not condition:
        raise Invalid('this is not a document the service exported')


def _may_call(caller, expected):
    return caller == expected or (
        expected is None and (caller == 'ops' or caller.startswith('team:')))


def _reset(args):
    _require(args.keys() == {'teams', 'deployments', 'tokens'})
    tokens = args['tokens']
    _require(all(DIGEST.fullmatch(digest) for digest in tokens.values()))
    body = {role + '_token': tokens[role] for role in ('feed', 'scanner', 'ops')}
    body['teams'] = [{'team_id': team, 'token': tokens['team:' + team]} for team in args['teams']]
    body['deployments'] = args['deployments']
    _require(validation.reset(body) == args)


def _scan(fleet, args):
    _require(args.keys() == {'day', 'deployment_id', 'changed', 'gone'})
    running = fleet.deployments[args['deployment_id']].packages
    changed, gone = args['changed'], args['gone']
    _require(type(gone) is list and len(gone) == len(set(gone)))
    for id in gone:
        _require(id in running and id not in changed)
    for id, version in changed.items():
        _require(fleet.packages[id].find(version))
        _require(id not in running or running[id].version != version)


def _plan(fleet, args):
    """Check rules 3 and 4, without running the planning policy during replay."""
    day, slots, upgrades = args['day'], args['slots'], args['upgrades']
    _require(day not in fleet.planned_days and type(upgrades) is list)
    upgraded, shared, targets = set(), set(), {}
    for id, version, deployments in upgrades:  # one item for each slot
        target = fleet.packages[id].find(version)
        _require(target.version == version and not target.yanked)
        _require(type(deployments) is list and deployments)
        if is_plain(id):
            _require(len(deployments) == 1)
        else:
            _require((id, version) not in shared)
            shared.add((id, version))
        for deployment_id in deployments:
            deployment = fleet.deployments[deployment_id]
            _require(deployment.upgradable_on(day) and (deployment_id, id) not in upgraded)
            _require(target.key > deployment.packages[id].release.key)
            upgraded.add((deployment_id, id))
            if fleet.needs_bundle_planner:
                targets.setdefault(deployment, []).append((id, target))
    _require(len(upgrades) <= slots)
    if fleet.needs_bundle_planner:
        _require(bundles.legal(fleet, day, slots - len(upgrades), targets))
    elif len(upgrades) < slots:
        checked = set()
        for deployment in fleet.deployments.values():
            if not deployment.upgradable_on(day):
                continue
            for id in deployment.exposures:
                running = deployment.packages[id]
                if (deployment.id, id) in upgraded or running.release in checked:
                    continue
                checked.add(running.release)
                held = set(running.release.affecting)
                for newer in running.package.upgrades_from(running.release):
                    _require(held.issubset(newer.affecting))


def _change(state, entry):
    """What an entry changes, in the terms of this service."""
    name, args = entry['change']
    _require(state.stage >= 4 or name not in STAGE_4_CHANGES)
    if state.stage == 1:
        _require(name not in STAGE_2_CHANGES)
        _require(args.keys() == STAGE_1_FIELDS.get(name, args.keys()))
        if name == 'scan':
            _require(type(args['gone']) is list)
        if name == 'record_plan':
            _require(type(args['upgrades']) is list)
            _require(all(upgrade.keys() == {'deployment_id', 'package', 'version'}
                         for upgrade in args['upgrades']))
    return state.change_in(entry)


def _fingerprint(body):
    encoded = json.dumps(body, sort_keys=True, separators=(',', ':')).encode('ascii')
    return hashlib.sha256(encoded).hexdigest()


def _accepted(state, change, reply):
    name, args = change
    fleet = state.fleet
    caller, path, _ = ROUTES[name]
    _require(_may_call(reply['caller'], caller) and reply['path'] == path.format(**args))
    minimum = state.earliest_scan() if name == 'scan' else fleet.day
    _require(validation._day(args['day']) >= minimum)
    if name == 'scan':
        _scan(fleet, args)
        return
    if name == 'give_token':
        _require(args.keys() == {'day', 'holder', 'digest'})
        holder, digest = args['holder'], args['digest']
        validation.token(dict(holder, token=digest, day=args['day']))
        _require(holder.keys() in ({'team_id'}, {'role'}) and holder_name(holder) in state.current)
        _require(DIGEST.fullmatch(digest) and digest not in state.tokens)
        return
    body = args.copy()
    if name in ('release', 'yank'):
        if state.stage >= 3 and name == 'release':
            validation.release(body)
        else:
            validation.named_release(body)
        found = fleet.find_release(body['ecosystem'], body['package'], body['version'])
        _require(not found if name == 'release' else found and not found.yanked)
    elif name == 'publish':
        validation.advisory(body)
        _require(body['advisory_id'] not in fleet.advisories)
    elif name in ('amend', 'withdraw', 'flag_exploited'):
        advisory = fleet.advisories[body.pop('advisory_id')]
        _require(advisory.withdrawn_day is None)
        if name == 'amend':
            validation.amendment(body, advisory.ecosystem)
        elif name == 'withdraw':
            validation.withdrawal(body)
        else:
            validation.exploited(body)
            _require(state.stage >= 4 or 'since' not in body)
            _require(advisory.exploited_day is None)
            _require(body.get('since', body['day']) >= advisory.published_day)
    elif name == 'change':
        _require(body.pop('deployment_id') in fleet.deployments)
        validation.change(body)
    elif name == 'accept':
        validation.acceptance(body)
        deployment = fleet.deployments[body['deployment_id']]
        _require(reply['caller'] in ('ops', f'team:{deployment.team_id}'))
        advisory = fleet.advisories[body['advisory_id']]
        _require(advisory.id in deployment.exposures[advisory.package_id])
    elif name == 'freeze':
        validation.freeze(body)
        team_id = fleet.deployments[body['deployment_id']].team_id
        _require(reply['caller'] in ('ops', f'team:{team_id}'))
    elif name == 'record_plan':
        body.pop('upgrades')
        validation.plan(body)
        _plan(fleet, args)
    # A request may leave out that its package is plain. One to the stage-1 service had to.
    bodies = [body] if state.stage > 1 or 'ecosystem' not in body else []
    if body.get('ecosystem') == 'plain':
        bodies.append({field: body[field] for field in body if field != 'ecosystem'})
    _require(reply['fingerprint'] in map(_fingerprint, bodies))


def _refused(state, reply):
    fleet = state.fleet
    error = json.loads(reply['body'])
    _require(error.keys() == {'error'})
    error = error['error']
    _require(error.keys() == {'code', 'message'} and type(error['message']) is str and error['message'])
    status, code = reply['status'], error['code']
    _require(type(status) is int and type(code) is str and type(reply['body']) is str)
    for name, (caller, route, conflicts) in ROUTES.items():
        if not _may_call(reply['caller'], caller):
            continue
        if state.stage < 4 and name in STAGE_4_CHANGES:
            continue
        if state.stage == 1 and name in STAGE_2_CHANGES:
            continue
        prefix, _, rest = route.partition('{')
        if rest:
            # The stored path is already percent-decoded, even for an unknown id.
            suffix = rest.split('}')[1]
            path = reply['path']
            if not path.startswith(prefix) or not path.endswith(suffix):
                continue
            key = path[len(prefix):-len(suffix)]
            table = fleet.advisories if route.startswith('/advisories/') else fleet.deployments
            if key not in table:
                _require((status, code) == (404, 'not_found'))
                return
        elif reply['path'] != route:
            continue
        if status == 404:
            _require(name in ('give_token', 'freeze', 'accept') and code == 'not_found')
        elif status == 422:
            _require(code == 'validation_failed')
        elif code == 'stale_time':
            minimum = state.earliest_scan() if name == 'scan' else fleet.day
            _require(status == 409 and minimum > 0)
        else:
            _require(status == 409 and code in conflicts)
            if name == 'record_plan':
                _require(fleet.day in fleet.planned_days)
            elif name == 'publish':
                _require(fleet.advisories)
            elif name == 'release':
                _require(any(p.releases for p in fleet.packages.values()))
            elif code == 'already_yanked':
                _require(any(r.yanked for p in fleet.packages.values() for r in p.in_order))
            elif code == 'withdrawn':
                _require(state.stage >= 4 and table[key].withdrawn_day is not None)
            elif code == 'before_publication':
                _require(state.stage >= 4 and table[key].published_day > 0)
                _require(table[key].withdrawn_day is None)
            elif name == 'flag_exploited':
                _require(table[key].exploited_day is not None and table[key].withdrawn_day is None)
        return
    raise Invalid('unknown reply path')


def restore(entries, format, max_key_length):
    """Only a fully replayed, consistent state can replace the live one."""
    state = State()
    is_reset = False
    fields = {'caller', 'key', 'path', 'fingerprint'}
    try:
        for entry in entries:
            _require(entry.keys() == {'change', 'reply'})
            change, reply = entry['change'], entry['reply']
            _require(change is None or (type(change) is list and len(change) == 2))
            if change and change[0] == 'stage':
                number = change[1]['number']
                _require(reply is None and change[1].keys() == {'number'})
                _require(type(number) is int and state.stage < number <= STAGE)
            elif not is_reset:
                _require(reply is None and change and change[0] == 'reset')
                _reset(change[1])
                is_reset = True
            else:
                _require(reply['caller'] in state.current and type(reply['path']) is str)
                _require(type(reply['key']) is str and 1 <= len(reply['key']) <= max_key_length)
                _require((reply['caller'], reply['key']) not in state.replies)
                _require(DIGEST.fullmatch(reply['fingerprint']))
                if change is None:
                    _require(reply.keys() == fields | {'status', 'body'})
                    _refused(state, reply)
                else:
                    _require(reply.keys() == fields)
                    _accepted(state, _change(state, entry), reply)
            state.apply(entry)
        _require(state.stage == FORMATS[format])
    except (AttributeError, KeyError, TypeError, ValueError, IndexError, RecursionError):
        raise Invalid('this is not a document the service exported') from None
    return state
