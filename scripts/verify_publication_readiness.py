#!/usr/bin/env python3
"""Bind a live HTTPS probe and read-only installed-client observations to one reviewed pair."""
import argparse
from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import accept_publication_e2e as e2e

WINDOW_NS = 900 * 10**9
ENV = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}
ROLES = ('xray', 'hysteria')


def require(value, message):
    if not value:
        raise ValueError(message)


def encode(value):
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + '\n').encode()


def checkout(revision):
    """Only collect observations from the named, byte-checked checkout."""
    def git(*args):
        return subprocess.run(['/usr/bin/git', *args], cwd=ROOT, env=ENV, check=True,
                              capture_output=True, timeout=10).stdout

    require(git('rev-parse', '--verify', 'HEAD') == (revision + '\n').encode(), 'Wrong revision')
    for path in ('scripts/verify_publication_readiness.py', 'scripts/accept_publication_e2e.py',
                 'client/pull-geobase.sh', 'client/resolve_manifest.py'):
        file = ROOT / path
        require(file.resolve(strict=True) == file and file.read_bytes() == git('cat-file', 'blob',
                revision + ':' + path), 'Probe differs from checkout')


def check_path(path, suffix):
    require(path.is_absolute() and path.anchor == '/' and '..' not in path.parts
            and path.suffix == suffix and str(path).isprintable(), 'Invalid file path')
    return str(path)


def profile(args):
    targets = {}
    for role in ROLES:
        path, unit = getattr(args, role + '_path'), getattr(args, role + '_service')
        require(bool(path) == bool(unit), 'Each DAT path needs a service')
        if path:
            require(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*\.service', unit),
                    'Expected a canonical service name')
            targets[role] = {'path': check_path(path, '.dat'), 'unit': unit}
    require(targets and len({t['unit'] for t in targets.values()}) == len(targets),
            'Select at least one DAT role with distinct services')
    if args.module_path:
        require(args.module_path.name == 'module.txt', 'Expected module.txt')
        targets['module'] = {'path': check_path(args.module_path, '.txt')}
    require(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', args.client_host), 'Invalid host')
    return {'host': args.client_host, 'lock': check_path(args.lock, '.lock'), 'targets': targets}


def identity(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns, st.st_mtime_ns)


@contextmanager
def regular(path, limit, *, destination=False):
    """Pin each component, refuse aliases and detect path replacement while sampling."""
    require(path.resolve(strict=True) == path, 'Noncanonical path')
    with ExitStack() as stack:
        parent = None
        for directory in path.parts[:-1]:
            parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
        before = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
                and before.st_uid in (0, os.geteuid()) and not before.st_mode & 0o022
                and ((limit == 0 and before.st_size == 0) or 0 < before.st_size <= limit),
                'Unexpected file type, owner, permissions, links or size')
        fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
        handle = stack.enter_context(os.fdopen(fd, 'rb'))

        def stable():
            require(identity(before) == identity(os.fstat(fd)) == identity(path.lstat())
                    and path.resolve(strict=True) == path, 'File changed during verification')
            if destination:
                with os.scandir(parent) as entries:
                    require(not any(e.name.startswith(path.name + '.mmu-') for e in entries),
                            'Unresolved client transaction scratch')

        stable()
        yield handle, before.st_size
        stable()


def service(unit):
    fields = {'Id', 'LoadState', 'ActiveState', 'SubState', 'MainPID', 'InvocationID'}
    result = subprocess.run(['/usr/bin/systemctl', '--no-pager', 'show',
                             '--property=' + ','.join(sorted(fields)), '--', unit],
                            env=ENV, timeout=10, check=True, text=True, capture_output=True)
    lines = result.stdout.splitlines()
    report = dict(line.split('=', 1) for line in lines)
    require(len(lines) == len(fields) and report.keys() == fields and report['Id'] == unit
            and report['LoadState'] == 'loaded' and report['ActiveState'] == 'active'
            and report['SubState'] == 'running', 'Service not loaded and running')
    return {'pid': int(report['MainPID']), 'invocation_id': report['InvocationID']}


def client_observation(selection, services):
    units = {t['unit'] for t in selection['targets'].values() if 'unit' in t}
    require(services.keys() == units, 'Different service selection')
    for item in services.values():
        require(item.keys() == {'pid', 'invocation_id'} and type(item['pid']) is int
                and item['pid'] > 0 and re.fullmatch('[a-f0-9]{32}', item['invocation_id'])
                and item['invocation_id'] != '0' * 32, 'No running service identity')
    return {'selection': selection, 'running_services': services,
            'installed_module_verified': 'module' in selection['targets'],
            'daemon_payload_verified': False, 'live_client_updated': False}


def observe_client(selection, geo, mod):
    require(socket.gethostname() == selection['host'], 'Wrong client host')
    files = {Path(t['path']): (mod, 16) if role == 'module' else (geo, 512)
             for role, t in selection['targets'].items()}

    def sample():
        return {t['unit']: service(t['unit']) for t in selection['targets'].values() if 'unit' in t}

    with regular(Path(selection['lock']), 0) as (lock, _):
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        with ExitStack() as stack:
            handles = [(stack.enter_context(regular(p, n * e2e.MIB, destination=True)), pin)
                       for p, (pin, n) in files.items()]
            before = sample()
            for (file, size), pin in handles:
                sha = hashlib.sha256()
                remaining = size
                while remaining:
                    block = file.read(min(remaining, e2e.MIB))
                    require(block, 'Short destination read')
                    sha.update(block)
                    remaining -= len(block)
                require(not file.read(1) and sha.hexdigest() == pin, 'Wrong installed digest')
            require(before == sample(), 'Service changed during observation')
            return client_observation(selection, before)


def origin_observation(args):
    url = urlsplit(args.origin)
    require(url.scheme == 'https' and url.hostname and url.username is None
            and url.port != 0 and not url.query and not url.fragment
            and re.fullmatch(r'(?:/[a-zA-Z0-9_-]+)*/?', url.path)
            and url.geturl() == args.origin, 'Expected a credential-free HTTPS origin')
    return {'origin': args.origin, 'probe': {
        'scope': 'publication-client-e2e', 'schema_version': 1, 'status': 'PASS',
        'geoip_sha256': args.geoip_sha256, 'module_sha256': args.module_sha256,
        'basic_auth_required': True, 'loopback_https': True, 'origin_verified': True,
        'corrupt_inputs_rejected': 3, 'destinations_verified': 3, 'rollback_verified': True,
        'noop_verified': True, 'legacy_repair_verified': True, 'live_client_updated': False,
        'promotion_authorized': False}}


def envelope(args, role, start, end, observation):
    return {'schema_version': 1, 'scope': 'publication-readiness-' + role, 'status': 'PASS',
            'revision': args.revision, 'session': args.session, 'geoip_sha256': args.geoip_sha256,
            'module_sha256': args.module_sha256, 'started_ns': start, 'finished_ns': end,
            'observation': observation, 'promotion_authorized': False, 'activation_authorized': False}


def verify(args):
    reports = {}
    for role in ('origin', 'client'):
        path = getattr(args, role + '_report')
        pin = getattr(args, role + '_sha256')
        check_path(path, '.json')
        with regular(path, 64 * 1024) as (handle, size):
            raw = handle.read(size + 1)
        require(len(raw) == size and e2e.digest(raw) == pin, 'Evidence pin mismatch')
        value = json.loads(raw)
        expected = (origin_observation(args) if role == 'origin' else
                    client_observation(profile(args), value['observation']['running_services']))
        first, last = value['started_ns'], value['finished_ns']
        require(type(first) is type(last) is int and first <= last and raw == encode(
                envelope(args, role, first, last, expected)), 'Unexpected evidence')
        reports[role] = value
    now = time.time_ns()
    require(all(now - WINDOW_NS <= r['started_ns'] <= r['finished_ns'] <= now
                for r in reports.values()), 'Evidence expired or clock skew')
    return envelope(args, 'review', min(r['started_ns'] for r in reports.values()), now,
                    {'origin_sha256': args.origin_sha256, 'client_sha256': args.client_sha256,
                     'origin': args.origin, **reports['client']['observation']})


def run(args):
    require(re.fullmatch('[a-f0-9]{40}', args.revision)
            and all(e2e.HEX.fullmatch(v) for v in (args.session, args.geoip_sha256, args.module_sha256)),
            'Invalid revision, session or pin')
    if args.action == 'verify':
        return verify(args)
    start = time.time_ns()
    checkout(args.revision)
    if args.action == 'origin':
        observation = origin_observation(args)
        result = e2e.run(args.root, args.geoip_sha256, args.module_sha256, origin=args.origin)
        require(encode(result) == encode(observation['probe']), 'Incomplete origin check')
    else:
        observation = observe_client(profile(args), args.geoip_sha256, args.module_sha256)
    checkout(args.revision)
    end = time.time_ns()
    require(0 <= end - start <= WINDOW_NS, 'Clock skew or observation too long')
    return envelope(args, args.action, start, end, observation)


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest='action', required=True)
    for name in ('client', 'origin', 'verify'):
        p = commands.add_parser(name, allow_abbrev=False)
        for option in ('revision', 'session', 'geoip-sha256', 'module-sha256'):
            p.add_argument('--' + option, required=True)
        if name != 'client':
            p.add_argument('--origin', required=True)
        if name != 'origin':
            p.add_argument('--client-host', required=True)
            p.add_argument('--lock', type=Path, default=Path('/run/lock/mmu-client.lock'))
            p.add_argument('--module-path', type=Path)
            for role in ROLES:
                p.add_argument('--' + role + '-path', type=Path)
                p.add_argument('--' + role + '-service')
        if name == 'origin':
            p.add_argument('--root', type=Path, required=True)
        if name == 'verify':
            for role in ('client', 'origin'):
                p.add_argument('--' + role + '-report', type=Path, required=True)
                p.add_argument('--' + role + '-sha256', required=True)
    return parser.parse_args(argv)


if __name__ == '__main__':
    try:
        sys.stdout.buffer.write(encode(run(arguments())))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError,
            RecursionError) as error:
        sys.exit(f'Readiness check failed ({type(error).__name__})')
