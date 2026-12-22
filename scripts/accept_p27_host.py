#!/usr/bin/env python3
"""Run the post-PR72 P2.7 matrix on orchestrator in one offline transient unit."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
HOME = Path('/root')
BASE = Path('/opt/maxmind-updater')
OUT = HOME / 'mmu-routinator-test.DZQMZ4Ss'
RETENTION = HOME / 'pr72-retention-III-064aswty'
RESULT = 'c04f187fe811d88c0547be7e0393bde9c3053396ef06c19852ed75253e811eea'
JOURNAL = 'db292d950b18e41296f8b73f378d8973abaca4015a79369dece8b3c5f4207347'
PR70 = '36f6a295cd8168706626cc6aeb970eb72ca89f19'
PR70_ARCHIVE = OUT / 'pr70-acceptance-outer-nested-disposition-xtinPs-20261216-151437.tar.gz'
PR70_SHA = '0060394b4990391f5885774804c146693f84e5ffaf4f9e60eb8810ecbd85f6dd'
PR72 = 'cf92e2373146bd6222620727ffff4f6d7503656d'
CASES70 = {'geo-rollback': ('old-old', 6), 'module-rollback': ('new-old', 7),
           'module-forward': ('new-new', 7)}
CASES72 = {'missing-receipt': ('new-old', 5), 'emergency': ('new-old', 6),
           'admission-scratch': ('old-old', 4), 'torn-receipt': ('new-old', 5)}
PR72_FILES = (
    {'revision.txt', 'old-old.pr66', 'old-old.disposed', 'pr72-tests.log', 'tests.unit',
     'admission-scratch.scratch', 'torn-receipt.scratch'}
    | {f'{case}.{ext}' for case in CASES72 for ext in ('json', 'disposed', 'unit', 'log')}
    | {f'{case}.receipt' for case in CASES72 if case != 'admission-scratch'})
OPS = {'old-old': ['geoip', 'module'], 'new-old': ['module'], 'new-new': []}
MIB = 1024**2
FLOOR = 10240 * MIB


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path, limit=8 * MIB):
    st = path.lstat()
    require(path.resolve() == path and stat.S_ISREG(st.st_mode) and not st.st_mode & 0o022
            and st.st_uid == os.geteuid() and st.st_nlink == 1 and 0 < st.st_size <= limit,
            f'Unsafe evidence {path}')
    return path.read_bytes()


def archived(path, expected):
    raw = read(path, 32 * MIB)
    require(sha(raw) == expected, f'Archive pin mismatch {path}')
    files = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r|gz') as archive:
        for member in archive:
            if member.isdir() and member.name == '.':
                continue
            name = member.name.removeprefix('./')
            total += member.size
            require(member.isfile() and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name)
                    and name not in files and len(files) < 64 and 0 < member.size <= 16 * MIB
                    and total <= 32 * MIB, f'Unsafe archive entry {name}')
            files[name] = archive.extractfile(member).read()
    return files


def pr72_input(out, path, digest):
    match = re.fullmatch(r'pr72-acceptance-(outer-boundary-disposition-[A-Za-z0-9]{6})-'
                         r'[0-9]{8}-[0-9]{6}\.tar\.gz', path.name)
    require(match and path.parent == out, 'Expected original PR72 archive path')
    run = out / match[1]
    files = archived(path, digest)
    require(files.keys() == PR72_FILES and files['revision.txt'] == (PR72 + '\n').encode()
            and re.search(rb'^Ran 598 tests in [0-9.]+s$', files['pr72-tests.log'], re.M)
            and re.search(rb'^OK$', files['pr72-tests.log'], re.M), 'Unexpected PR72 acceptance')
    for name, data in files.items():
        require(read(run / name, 16 * MIB) == data, f'PR72 evidence changed {name}')
    return run, files


def guard(path, extra=0):
    available = shutil.disk_usage(path).free
    require(available >= FLOOR + extra, f'10 GiB floor + {extra / MIB:.1f} MiB required')
    return available


def guarded(config):
    local = deepcopy(config)
    settings = local.setdefault('disk_guard', {})
    settings.update(enabled=True, min_free_mb=max(10240, settings.get('min_free_mb', 1024)))
    return local


def save(folder, name, data):
    with (folder / name).open('x', encoding='utf-8') as stream:
        json.dump(data, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())


def bundle(folder, names):
    files = {name: read(folder / name) for name in names}
    files['SHA256SUMS'] = ''.join(f'{sha(data)}  {name}\n' for name, data in files.items()).encode()
    dst = folder / 'evidence.tar.gz'
    with dst.open('xb') as stream:
        with tarfile.open(mode='w:gz', fileobj=stream) as archive:
            for name, data in files.items():
                member = tarfile.TarInfo(name)
                member.size, member.mode = len(data), 0o600
                archive.addfile(member, io.BytesIO(data))
        stream.flush()
        os.fsync(stream.fileno())
    require(archived(dst, sha(read(dst))) == files, 'Output bundle mismatch')
    return dst


def verify_writes(first, repeat, geo):
    require(first['geoip_sha256'] == repeat['geoip_sha256'] == geo
            and first['module_sha256'] == repeat['module_sha256']
            and first['generation'] == repeat['generation']
            and first['promotion_authorized'] is repeat['promotion_authorized'] is False
            and first['rebuilt'] is True and repeat['rebuilt'] is False
            and first['export']['changed'] is True and repeat['export']['changed'] is False
            and repeat['changed'] is False, 'Writer or no-op acceptance failed')


def checkout(revision):
    def git(*args):
        return subprocess.check_output(['git', '--no-optional-locks', '-C', str(REPO), *args],
                                       text=True, env={'PATH': '/usr/bin:/bin'}).strip()

    require(re.fullmatch(r'[0-9a-f]{40}', revision) and git('rev-parse', 'HEAD') == revision
            and not git('status', '--porcelain', '--untracked-files=all'), 'Expected clean pinned checkout')


def sandbox(work, args, *, entrypoint=__file__):
    return ['systemd-run', '--wait', '--collect', '--pipe', '--service-type=oneshot',
            '--unit=' + work.name + '.service', '--property=PrivateNetwork=yes',
            '--property=PrivateTmp=yes', '--property=PrivateDevices=yes',
            '--property=ProtectSystem=strict', '--property=NoNewPrivileges=yes',
            '--property=ReadOnlyPaths=/opt/maxmind-updater /root ' + str(REPO),
            '--property=InaccessiblePaths=-/opt/maxmind-updater/.env',
            '--property=ReadWritePaths=' + str(work), '--property=TimeoutStartSec=90min',
            '--property=WorkingDirectory=' + str(work), '--property=UMask=0077',
            '--setenv=TMPDIR=' + str(work / 'tmp'), '--setenv=LC_ALL=C.UTF-8',
            '--setenv=MMU_FORCE_REBUILD=0', '/usr/bin/python3', '-I', '-B', '-u',
            '-X', 'pycache_prefix=' + str(work / 'tmp'), str(Path(entrypoint).resolve()),
            *args, '--worker', str(work)]


def planning(config, args, work, progress):
    import rehearse_post_disposition as fresh

    older = archived(PR70_ARCHIVE, PR70_SHA)
    require(older['revision.txt'].decode().strip() == PR70, 'Unexpected PR70 revision')
    run70 = OUT / 'outer-nested-disposition-xtinPs'
    run72, newer = pr72_input(OUT, args.pr72_archive, args.pr72_sha256)
    require(all(newer[f] == older[f] for f in ('old-old.pr66', 'old-old.disposed')),
            'Different PR66 historical source')
    trusted_inputs = json.loads(older['geo-rollback.json'])['proposal']['inputs']
    paths = set()
    for case, (endpoint, generation) in {**CASES70, **CASES72}.items():
        name = case + '.json'
        path = (run70 if case in CASES70 else run72) / name
        raw = (older if case in CASES70 else newer)[name]
        require(read(path) == raw, 'Retained report changed ' + case)
        old = json.loads(raw)
        expected = 'isolated-outer-' + ('nested' if case in CASES70 else 'boundary') + '-disposition'
        require(old['scope'] == expected and old['proposal']['inputs'] == trusted_inputs
                and old['source_report_sha256'] == sha(older['old-old.pr66'])
                and old['workspace'] not in paths, 'Unexpected selection ' + case)
        paths.add(old['workspace'])
        progress('Planning ' + case)
        result = fresh.rehearsal(config, path, sha(raw), HOME)
        proposal = result['proposal']
        require(result['case'] == case and result['source_report_sha256'] == sha(raw)
                and result['workspace'] == old['workspace'] and result['repeat_identical'] is True
                and result['workspace_unchanged'] is result['source_unchanged'] is True
                and result['publication_invoked'] is result['promotion_authorized'] is False
                and proposal['endpoint'] == endpoint and proposal['token']['generation'] == generation
                and proposal['operations'] == OPS[endpoint]
                and proposal['expected_generation'] == generation + len(OPS[endpoint])
                and proposal['publication_authorized'] is False, 'Planning failed ' + case)
        save(work, name, result)
    return trusted_inputs


def matrix(config, work, args, progress):
    import accept_publication_e2e as client
    import publication_migration as migration
    import publication_writer as writer
    import rehearse_integrated_preparation as prep
    from build_cache import csv_inputs, enabled, output_snapshot

    require(Path(config['paths']['output_geoip_path']) == BASE / 'geobase/geoip.dat'
            and Path(config['paths']['base_dir']) == BASE and enabled(config)
            and config.get('module', {}).get('enabled') is True,
            'Expected cache-enabled MaxMind source and enabled module')
    selected = csv_inputs(BASE, config)
    historical = config
    config = guarded(historical)
    destination, export = work / 'enrollment', work / 'export'
    progress('Migration plan')
    draft = migration.plan(config, destination)
    pin = migration.plan_sha256(draft)
    # Reserve legacy release history and cold pin, then room for two independent
    # snapshots, staging, converter outputs, export and client transactions.
    budget = max(2048 * MIB, 8 * sum(p.stat().st_size for p in selected.values())
                 + 12 * (BASE / 'geobase/geoip.dat').stat().st_size)
    guard(work, draft['copy_bytes'] + budget)
    # Fail on legacy layout or capacity before the long read-only rehearsals.
    # Those fingerprints bind the original config, including its disk policy.
    inputs = planning(historical, args, work, progress)
    sources = Path(inputs['module_sources'])
    require(prep.check_sources(sources) == inputs['module_source_hashes'], 'Frozen input mismatch')
    # Keep the original plan pin. apply revalidates it before creating staging.
    guard(work, draft['copy_bytes'] + budget)
    progress('Enroll private output')
    receipt = migration.apply(config, destination, pin)
    require(migration.verify(config, destination, expected_sha256=pin) == receipt, 'Receipt mismatch')
    save(work, 'migration.json', receipt)

    def publish():
        guard(work, budget // 2)
        return writer.run(config, destination, pin, sources=sources, export=export)

    progress('Initial MaxMind publication')
    first = publish()
    progress('Repeat from identical current inputs')
    repeat = publish()
    geo, mod = first['geoip_sha256'], first['module_sha256']
    verify_writes(first, repeat, draft['files']['geoip.dat'])
    changed = mod != draft['files']['module.txt']
    require(first['changed'] is changed and first['generation'] == 1 + int(changed),
            'Unexpected number of publication fences')
    require(prep.check_sources(sources) == inputs['module_source_hashes'], 'Frozen input drift')
    # Preserve only publication identities and booleans. Never export config, CSV
    # contents, .env, private TLS material or arbitrary subprocess diagnostics.
    for name, report in [('first', first), ('repeat', repeat)]:
        summary = {k: report[k] for k in ('geoip_sha256', 'module_sha256', 'generation',
                                          'changed', 'rebuilt', 'promotion_authorized')}
        summary['export_changed'] = report['export']['changed']
        save(work, name + '.json', summary)
    progress('HTTPS client acceptance')
    guard(work, 4 * (BASE / 'geobase/geoip.dat').stat().st_size + 64 * MIB)
    result = client.run(export, geo, mod)
    require(result['status'] == 'PASS' and result['geoip_sha256'] == geo
            and result['module_sha256'] == mod and result['loopback_https'] is True
            and result['rollback_verified'] is result['noop_verified'] is True
            and result['live_client_updated'] is result['origin_verified'] is False,
            'Invalid client verification')
    save(work, 'client.json', result)
    progress('Retire isolated enrollment')
    retired = migration.rollback(config, destination, pin)
    require(retired['geoip'] == geo and retired['module'] == mod
            and retired['generation'] == repeat['generation'] and retired['promotion_authorized'] is False,
            'Retired endpoint mismatch')
    save(work, 'retirement.json', retired)
    # Verify both channels again after retirement, without mutating either one.
    for conf in (config, migration.runtime_config(config, destination)):
        require(output_snapshot(conf, 'geoip')['geoip.dat'] == geo, 'GeoIP changed')
    require(output_snapshot(config, 'module')['module.txt'] == draft['files']['module.txt']
            and output_snapshot(migration.runtime_config(config, destination), 'module')['module.txt'] == mod,
            'Module changed')
    return {'migration_sha256': pin, 'geoip_sha256': geo, 'module_sha256': mod,
            'source_config_sha256': sha(read(BASE / 'config.yaml')),
            'module_source_hashes': inputs['module_source_hashes']}


def worker(args):
    work = args.worker
    require(work.parent == HOME and work.resolve() == work
            and re.fullmatch(r'mmu-p27-acceptance-[a-z0-9_]{8}', work.name)
            and work == Path.cwd() and stat.S_IMODE(work.stat().st_mode) == 0o700
            and re.fullmatch('[a-f0-9]{32}', os.environ.get('INVOCATION_ID', ''))
            and all(os.statvfs(p).f_flag & os.ST_RDONLY for p in (BASE, HOME, REPO, OUT))
            and set(os.listdir('/sys/class/net')) == {'lo'}, 'Required sandbox unavailable')
    checkout(args.revision)
    sys.path[:0] = [str(REPO / 'scripts'), str(REPO / 'server')]
    import yaml
    import rehearse_post_disposition as fresh

    start = time.monotonic()
    with (work / 'progress.jsonl').open('x') as log:
        def progress(stage):
            row = {'stage': stage, 'free_bytes': guard(work), 'elapsed_s': round(time.monotonic() - start, 3)}
            print(json.dumps(row), file=log, flush=True)
            print(stage, file=sys.stderr, flush=True)

        with fresh._locked(fresh.rb.LOCK, private=False), redirect_stdout(sys.stderr):
            require(sha(read(RETENTION / 'result.json')) == RESULT and
                    sha(read(RETENTION / 'deletion.jsonl')) == JOURNAL, 'Retention III mismatch')
            config = yaml.safe_load(read(BASE / 'config.yaml'))
            details = matrix(config, work, args, progress)
        progress('Complete')
    save(work, 'result.json', {**details, 'scope': 'isolated-p27-acceptance', 'status': 'PASS',
                              'revision': args.revision, 'invocation_id': os.environ['INVOCATION_ID'],
                              'pr70_sha256': PR70_SHA, 'pr72_sha256': args.pr72_sha256,
                              'retention_result_sha256': RESULT, 'retention_journal_sha256': JOURNAL,
                              'plans': 7, 'legacy_unchanged': True, 'production_activated': False,
                              'current_upstream_verified': False, 'promotion_authorized': False})


def run_unit(work, args, *, entrypoint=__file__):
    with (work / 'service.log').open('xb') as log:
        unit = subprocess.run(sandbox(work, args, entrypoint=entrypoint), stdout=log, stderr=subprocess.STDOUT)
    if unit.returncode:
        print(f'Isolated acceptance failed (exit {unit.returncode}). '
              f'Inspect {work / "service.log"} and {work / "progress.jsonl"} if present.',
              file=sys.stderr)
        raise SystemExit(unit.returncode if unit.returncode > 0 else 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--pr72-archive', type=Path, required=True)
    parser.add_argument('--pr72-sha256', required=True)
    parser.add_argument('--worker', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    require(os.geteuid() == 0 and os.uname().nodename.split('.')[0] == 'orchestrator'
            and sys.flags.isolated and sys.flags.dont_write_bytecode,
            'Use /usr/bin/python3 -I -B on orchestrator as root')
    os.umask(0o077)
    if args.worker:
        worker(args)
        return
    checkout(args.revision)
    pr72_input(OUT, args.pr72_archive, args.pr72_sha256)
    guard(HOME, 64 * MIB)
    work = Path(tempfile.mkdtemp(prefix='mmu-p27-acceptance-', dir=HOME))
    (work / 'tmp').mkdir()
    print('Private run:', work, flush=True)
    run_unit(work, sys.argv[1:])
    checkout(args.revision)
    result = json.loads(read(work / 'result.json'))
    require(result['status'] == 'PASS' and result['revision'] == args.revision
            and result['pr72_sha256'] == args.pr72_sha256, 'Missing worker verdict')
    names = [name + '.json' for name in (*CASES70, *CASES72, 'migration', 'first', 'repeat',
                                         'client', 'retirement', 'result')]
    archive = bundle(work, [*names, 'progress.jsonl'])
    guard(work)
    print('P2.7 isolated host matrix PASS | 7 plans, migration, writer, no-op, HTTPS client, retirement')
    print(sha(read(archive)), archive)


if __name__ == '__main__':
    main()
