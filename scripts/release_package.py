#!/usr/bin/env python3
"""Build a deterministic installation kit or compare one byte-for-byte to Git."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LIST = 'deploy/release-files.txt'
FILES = tuple((ROOT/LIST).read_text(encoding='ascii').splitlines())
LIMIT = 16 * 1024**2


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sources(repo, revision):
    if not re.fullmatch('[a-f0-9]{40}', revision):
        raise ValueError('Expected full lowercase Git commit ID')
    if (not FILES or tuple(sorted(set(FILES))) != FILES or LIST not in FILES
            or any(not re.fullmatch(r'(?:client|deploy|server|scripts)/(?:[\w-]+/)*'
                                    r'(?:[\w-]+(?:\.[\w-]+)*|\.env\.example)', p)
                   or not p.endswith(('.py', '.sh', '.service', '.timer', '.example',
                                      '.json', '.yaml', '.txt')) for p in FILES)):
        raise ValueError('Invalid distribution file list')

    def git(*args, data=None):
        return subprocess.run(['git', '--no-replace-objects', *args], input=data, cwd=repo,
                              env={'PATH': '/usr/bin:/bin', 'GIT_CONFIG_NOSYSTEM': '1',
                                   'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_NO_LAZY_FETCH': '1',
                                   'GIT_TERMINAL_PROMPT': '0'}, stdout=subprocess.PIPE,
                              timeout=60, check=True).stdout

    if git('cat-file', '-t', revision) != b'commit\n':
        raise ValueError('Expected a commit')
    entries = {}
    total = 0
    for line in git('ls-tree', '-rlz', revision, '--', *FILES).rstrip(b'\0').split(b'\0'):
        metadata, _, path = line.partition(b'\t')
        if not path:
            raise ValueError('Missing package inputs')
        mode, kind, oid, size = metadata.split()
        name = path.decode('ascii')
        if mode not in (b'100644', b'100755') or kind != b'blob' or name in entries:
            raise ValueError('Expected unique regular Git files')
        entries[name] = oid, int(size)
        total += int(size)
    if set(entries) != set(FILES) or total > LIMIT:
        raise ValueError('Missing, extra or oversized package input')
    batch = b''.join(entries[name][0] + b'\n' for name in FILES)
    stream = io.BytesIO(git('cat-file', '--batch', data=batch))
    blobs = {}
    for name in FILES:
        oid, size = entries[name]
        if stream.readline().split() != [oid, b'blob', str(size).encode()]:
            raise ValueError('Wrong Git object')
        blobs[name] = stream.read(size)
        if len(blobs[name]) != size or stream.read(1) != b'\n':
            raise ValueError('Incomplete Git object')
    if stream.read(1) or blobs[LIST] != ('\n'.join(FILES)+'\n').encode('ascii'):
        raise ValueError('The reviewed file list differs from this commit')
    return blobs


def render(repo, revision):
    blobs = sources(repo, revision)
    manifest = dict(schema_version=1, revision=revision, files={
        path: dict(sha256=digest(raw), size=len(raw)) for path, raw in blobs.items()})
    meta = (json.dumps(manifest, indent=2, sort_keys=True)+'\n').encode('ascii')
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w:', format=tarfile.USTAR_FORMAT) as tar:
        for path, data in {'MANIFEST.json': meta, **blobs}.items():
            info = tarfile.TarInfo(path)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    raw = output.getvalue()
    return raw, dict(revision=revision, file_count=len(blobs), sha256=digest(raw),
                     manifest_sha256=digest(meta), size=len(raw))


def verify(repo, revision, archive, expected):
    if not re.fullmatch('[a-f0-9]{64}', expected):
        raise ValueError('Expected an independent lowercase package SHA256')
    raw, report = render(repo, revision)
    if report['sha256'] != expected:
        raise ValueError('Package pin does not match the reviewed Git inputs')
    before = archive.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_size != len(raw):
        raise ValueError('Expected a regular package of the exact size')
    fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if (not os.path.samestat(before, os.fstat(fd)) or stream.read(len(raw)+1) != raw
                or not os.path.samestat(before, archive.lstat())):
            raise ValueError('Package differs from canonical bytes')
    return report


def build(repo, revision, archive):
    raw, report = render(repo, revision)
    with tempfile.NamedTemporaryFile(dir=archive.parent) as stage:
        stage.write(raw)
        stage.flush()
        os.fsync(stage.fileno())
        os.link(stage.name, archive)
    return verify(repo, revision, archive, report['sha256'])


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('action', choices=('build', 'verify'))
    parser.add_argument('--revision', required=True)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--sha256')
    args = parser.parse_args()
    if (args.action == 'verify') != (args.sha256 is not None):
        parser.error('Supply --sha256 for verify only')
    if args.action == 'build':
        result = build(ROOT, args.revision, args.archive)
    else:
        result = verify(ROOT, args.revision, args.archive, args.sha256)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
