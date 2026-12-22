"""Validate an untrusted journal against the state *before* each entry.

A checksum catches accidental changes, not impossible histories. Reuse the request
validators where the journal contains the original body. Scans are deltas, tokens
are digests and refused requests retain only a fingerprint and their reply.
"""
import hashlib
import json
import re

from . import validation
from .refusals import Invalid
from .state import State, holder_name
from .versions import parse

DIGEST = re.compile('[0-9a-f]{64}')
ROUTES = {
    'release': ('feed', '/releases', 'already_released'),
    'publish': ('feed', '/advisories', 'already_exists'),
    'flag_exploited': ('feed', '/advisories/{advisory_id}/exploited', 'already_exploited'),
    'scan': ('scanner', '/deployments/{deployment_id}/scans', 'unknown_release'),
    'change': ('ops', '/deployments/{deployment_id}/changes', None),
    'give_token': ('ops', '/tokens', 'token_taken'),
    'record_plan': ('ops', '/plans', 'already_planned'),
}


def _require(condition):
    if not condition:
        raise Invalid('this is not a document the service exported')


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
    for name in gone:
        _require(name in running and name not in changed)
    for name, version in changed.items():
        _require(fleet.is_released(name, version) and running.get(name) != version)


def _plan(fleet, args):
    """Check rules 3 and 4, without running the planning policy during replay."""
    day, slots, upgrades = args['day'], args['slots'], args['upgrades']
    _require(day not in fleet.plans and type(upgrades) is list and len(upgrades) <= slots)
    seen = set()
    for item in upgrades:
        _require(item.keys() == {'deployment_id', 'package', 'version'})
        dep = fleet.deployments[item['deployment_id']]
        name, target = item['package'], item['version']
        _require(day % 7 in dep.windows and (dep.id, name) not in seen)
        _require(fleet.is_released(name, target) and parse(target) > parse(dep.packages[name]))
        seen.add((dep.id, name))
    if len(upgrades) < slots:
        checked = set()
        for dep in fleet.deployments.values():
            if day % 7 not in dep.windows:
                continue
            for name in dep.exposures:
                version = dep.packages[name]
                if (dep.id, name) in seen or (name, version) in checked:
                    continue
                checked.add((name, version))
                package = fleet.packages[name]
                held = set(package.affecting[version])
                for newer in package.newer_than(version):
                    _require(held.issubset(package.affecting[newer]))


def _accepted(state, change, reply):
    name, args = change
    fleet = state.fleet
    caller, path, _ = ROUTES[name]
    _require(reply['caller'] == caller and reply['path'] == path.format(**args))
    _require(validation._day(args['day']) >= fleet.day)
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
    if name == 'release':
        validation.release(body)
        _require(not fleet.is_released(body['package'], body['version']))
    elif name == 'publish':
        validation.advisory(body)
        _require(body['advisory_id'] not in fleet.advisories)
    elif name == 'flag_exploited':
        _require(fleet.advisories[body.pop('advisory_id')].exploited_day is None)
        validation.exploited(body)
    elif name == 'change':
        _require(body.pop('deployment_id') in fleet.deployments)
        validation.change(body)
    elif name == 'record_plan':
        body.pop('upgrades')
        validation.plan(body)
        _plan(fleet, args)
    encoded = json.dumps(body, sort_keys=True, separators=(',', ':')).encode('ascii')
    _require(hashlib.sha256(encoded).hexdigest() == reply['fingerprint'])


def _refused(fleet, reply):
    error = json.loads(reply['body'])
    _require(error.keys() == {'error'})
    error = error['error']
    _require(error.keys() == {'code', 'message'} and type(error['message']) is str and error['message'])
    status, code = reply['status'], error['code']
    _require(type(status) is int and type(code) is str and type(reply['body']) is str)
    for name, (caller, route, conflict) in ROUTES.items():
        if caller != reply['caller']:
            continue
        prefix, _, rest = route.partition('{')
        if rest:
            # The stored path is already percent-decoded, even for an unknown id.
            suffix = rest.split('}')[1]
            path = reply['path']
            if not path.startswith(prefix) or not path.endswith(suffix):
                continue
            key = path[len(prefix):-len(suffix)]
            table = fleet.advisories if name == 'flag_exploited' else fleet.deployments
            if key not in table:
                _require((status, code) == (404, 'not_found'))
                return
        elif reply['path'] != route:
            continue
        if status == 404:
            _require(name == 'give_token' and code == 'not_found')
        elif status == 422:
            _require(code == 'validation_failed')
        elif code == 'stale_time':
            _require(status == 409 and fleet.day > 0)
        else:
            _require(status == 409 and code == conflict)
            if name == 'record_plan':
                _require(fleet.day in fleet.plans)
            elif name == 'publish':
                _require(fleet.advisories)
            elif name == 'release':
                _require(any(p.versions for p in fleet.packages.values()))
            elif name == 'flag_exploited':
                _require(table[key].exploited_day is not None)
        return
    raise Invalid('unknown reply path')


def restore(entries, max_key_length):
    """Only a fully replayed, consistent state can replace the live one."""
    state = State()
    fields = {'caller', 'key', 'path', 'fingerprint'}
    try:
        for index, entry in enumerate(entries):
            _require(entry.keys() == {'change', 'reply'})
            change, reply = entry['change'], entry['reply']
            _require(change is None or (type(change) is list and len(change) == 2))
            if index == 0:
                _require(reply is None and change and change[0] == 'reset')
                _reset(change[1])
            else:
                _require(reply['caller'] in state.current and type(reply['path']) is str)
                _require(type(reply['key']) is str and 1 <= len(reply['key']) <= max_key_length)
                _require((reply['caller'], reply['key']) not in state.replies)
                _require(DIGEST.fullmatch(reply['fingerprint']))
                if change is None:
                    _require(reply.keys() == fields | {'status', 'body'})
                    _refused(state.fleet, reply)
                else:
                    _require(reply.keys() == fields)
                    _accepted(state, change, reply)
            state.apply(entry)
    except (AttributeError, KeyError, TypeError, ValueError, IndexError, RecursionError):
        raise Invalid('this is not a document the service exported') from None
    return state
