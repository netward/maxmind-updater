#!/usr/bin/env python3
"""Exercise two distinct real releases on a fresh unrouted installation."""
import argparse
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import accept_p27_host as host
from accept_p27_host import require

PR73 = '483dd20b73b6332daa74b26ee8e55d0e76a5dc1a'
REVIEWED = 'eb5a9c150afc92e3354d3f76d1c5bcab5ee3c7bbb38fd976d1bcab9f1019e19d'
REPORTS = ('switch', 'noop', 'maintenance', 'client', 'retirement', 'result')


def previous(path):
    require(path.parent.parent == host.HOME and path.name == 'evidence.tar.gz'
            and re.fullmatch('mmu-p27-acceptance-[a-z0-9_]{8}', path.parent.name),
            'Expected the reviewed PR73 archive')
    files = host.archived(path, REVIEWED)
    prior = json.loads(files['result.json'])
    require(prior['revision'] == PR73 and prior['status'] == 'PASS'
            and prior['scope'] == 'isolated-p27-acceptance'
            and prior['production_activated'] is False, 'Invalid PR73 baseline')


def stage_previous(locks, export, previous_geo, current_geo, module):
    """Build the lagging HTTP state only in this newly enrolled sandbox.

    Switch the private copy back to the hot pin before starting a measurement.
    No CLI argument chooses an enrollment, old digest, or HTTP destination.
    """
    import publication_writer as writer

    root = locks.base / 'geobase'
    with locks.lock('prepare'):
        token = writer._state(locks)
        require(token['generation'] == 1 and token['pin']['sha256'] == current_geo
                and token['module']['module.txt'] == module, 'Unexpected bootstrap pair')

        def seed():
            writer.life.journal.switch(locks.config, previous_geo)
            return writer.delivery.publish(root, export, previous_geo, module, config=locks.config)

        edge = locks.commit(token, seed)['result']
        require(edge['geoip_sha256'] == previous_geo and edge['module_sha256'] == module,
                'Historical export failed')
        token = locks.capture()
        locks.commit(token, lambda: writer.life.journal.switch(locks.config, current_geo))
        require(writer._state(locks)['generation'] == 3, 'Private pin restoration failed')


def matrix(config, work, progress):
    import accept_publication_e2e as client
    import publication_writer as writer
    import publication_emergency as emergency
    import publication_maintenance as maintenance

    migration = writer.migration
    dest, edge = work/'enrollment', work/'export'
    progress('Check both legacy releases')
    plan = migration.plan(config, dest)
    files = plan['files']
    old, geo, mod = files.get('geoip.dat.bak'), files['geoip.dat'], files['module.txt']
    require(old and old != geo and files.get(f'releases/{old}/geoip.dat') == old,
            'Expected a distinct backup with a complete historical release')
    host.guard(work, plan['copy_bytes'] + 1024 * host.MIB)
    pin = migration.plan_sha256(plan)
    params = (config, dest, pin)
    progress('Enroll private output')
    migration.apply(*params)
    progress('Stage previous HTTP release and restore private hot pin')
    stage_previous(writer.Coordinator(*params), edge, old, geo, mod)
    historical = edge/'releases'/old/'geoip.dat'

    for name, changed, generation in [('switch', True, 3), ('noop', False, 4)]:
        progress('Review and apply ' + name)
        begin = time.monotonic_ns()
        selected = emergency.plan(*params, export=edge)
        require(selected['changed'] is changed and selected['generation'] == generation
                and selected['from_geoip_sha256'] == (old if changed else geo)
                and selected['target_geoip_sha256'] == geo and selected['module_sha256'] == mod,
                'Wrong emergency selection')
        result = emergency.apply(*params, export=edge, selection_sha256=selected['selection_sha256'])
        result['plan_and_apply_ns'] = time.monotonic_ns() - begin
        require(all(result[k] == v for k, v in selected.items())
                and result['generation_after'] == generation + 1 and result['module_unchanged']
                and result['promotion_authorized'] is result['build_invoked'] is result['prune_invoked'] is False
                and writer.sha256(historical) == old, 'Emergency verification failed')
        require(0 < result['elapsed_ns'] <= result['plan_and_apply_ns']
                and result['budget_ns'] == 30_000_000_000
                and result['within_budget'] is (result['elapsed_ns'] <= 30_000_000_000),
                'Inconsistent timing evidence')
        if changed:
            require(result['switch_within_budget'] is result['within_budget'], 'Invalid switch timing')
            switch = result
        else:
            require(result['switch_within_budget'] is None and
                    result['from_snapshot'] == result['target_snapshot'] == switch['target_snapshot'],
                    'Unexpected no-op result')
        host.save(work, name + '.json', result)

    progress('Review maintenance with zero deletion limit')
    dry = maintenance.run(*params, export=edge, max_remove=0)
    require(not dry['applied'] and not dry['plan']['deletions'] and dry['generation'] == 5,
            'Unexpected dry run')
    progress('Record observations on private copy')
    observed = maintenance.run(*params, export=edge, max_remove=0, apply=dry['maintenance_sha256'])
    require(observed['plan'] == dry['plan'] and observed['applied'] and observed['removed'] == 0
            and observed['generation'] == 6 and writer.sha256(historical) == old,
            'Unexpected maintenance change')
    host.save(work, 'maintenance.json', observed)
    progress('Verify switched export through loopback HTTPS')
    check = client.run(edge, geo, mod)
    require(check['status'] == 'PASS' and check['rollback_verified'] and check['noop_verified']
            and check['origin_verified'] is check['live_client_updated'] is False, 'Client failed')
    host.save(work, 'client.json', check)
    progress('Retire isolated enrollment and compare legacy inventory')
    retired = migration.rollback(*params)
    require(retired['generation'] == 6 and retired['geoip'] == geo and retired['module'] == mod
            and migration._snapshot(config) == (files, plan.get('source_only', {})), 'Source drift')
    host.save(work, 'retirement.json', retired)
    return dict(plan_sha256=pin, from_geoip_sha256=old, target_geoip_sha256=geo, module_sha256=mod,
                elapsed_ns=switch['elapsed_ns'], plan_and_apply_ns=switch['plan_and_apply_ns'],
                isolated_switch_within_budget=switch['switch_within_budget'], removed=observed['removed'],
                production_sla_verified=False, legacy_unchanged=True, production_activated=False,
                promotion_authorized=False)


def worker(args):
    work = args.worker
    require(work.parent == host.HOME and work.resolve() == work == Path.cwd()
            and re.fullmatch('mmu-operations-[a-z0-9_]{8}', work.name)
            and work.stat().st_mode & 0o7777 == 0o700 and set(os.listdir(work)) == {'tmp', 'service.log'}
            and re.fullmatch('[a-f0-9]{32}', os.environ.get('INVOCATION_ID', ''))
            and all(os.statvfs(p).f_flag & os.ST_RDONLY for p in (host.BASE, host.HOME, host.REPO))
            and set(os.listdir('/sys/class/net')) == {'lo'}, 'Required sandbox unavailable')
    host.checkout(args.revision)
    previous(args.pr73_archive)
    sys.path.insert(0, str(host.REPO / 'server'))
    import publication_writer as writer
    import yaml
    from rehearse_post_disposition import _locked

    start = time.monotonic()
    with (work/'progress.jsonl').open('x') as log, redirect_stdout(sys.stderr):
        def progress(stage):
            print(json.dumps(dict(stage=stage, free_bytes=host.guard(work),
                                  elapsed_s=round(time.monotonic()-start, 3))), file=log, flush=True)
            print(stage, flush=True)
        with _locked(writer.LEGACY_LOCK, private=False):
            config = host.guarded(yaml.safe_load(host.read(host.BASE/'config.yaml')))
            require(Path(config['paths']['base_dir']) == host.BASE, 'Unexpected MaxMind source')
            writer._source(config)
            config.setdefault('retention', {})['enabled'] = True
            details = matrix(config, work, progress)
        progress('Complete')
    host.save(work, 'result.json', dict(details, scope='isolated-publication-operations',
              functional_status='PASS', revision=args.revision, pr73_sha256=REVIEWED,
              invocation_id=os.environ['INVOCATION_ID']))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--pr73-archive', type=Path, required=True)
    parser.add_argument('--worker', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    require(os.geteuid() == 0 and os.uname().nodename.split('.')[0] == 'orchestrator'
            and sys.flags.isolated and sys.flags.dont_write_bytecode,
            'Use /usr/bin/python3 -I -B on orchestrator as root')
    os.umask(0o077)
    if args.worker:
        worker(args)
        return
    host.checkout(args.revision)
    previous(args.pr73_archive)
    host.guard(host.HOME, 1024 * host.MIB)
    work = Path(tempfile.mkdtemp(prefix='mmu-operations-', dir=host.HOME))
    (work/'tmp').mkdir()
    print('Private run:', work, flush=True)
    host.run_unit(work, sys.argv[1:], entrypoint=__file__)
    host.checkout(args.revision)
    previous(args.pr73_archive)
    result = json.loads(host.read(work/'result.json'))
    require(result['functional_status'] == 'PASS' and result['revision'] == args.revision
            and result['pr73_sha256'] == REVIEWED, 'Unexpected matrix result')
    archive = host.bundle(work, [*(name+'.json' for name in REPORTS), 'progress.jsonl'])
    print(host.sha(host.read(archive)), archive, flush=True)
    print('Isolated switch ns', result['elapsed_ns'], 'plan + apply ns', result['plan_and_apply_ns'])
    require(result['isolated_switch_within_budget'] is True, 'Functional pass, isolated switch >30s')
    print('Isolated operations PASS | switch, no-op, maintenance (0 removed), HTTPS, retirement')


if __name__ == '__main__':
    main()
