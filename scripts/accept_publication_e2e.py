#!/usr/bin/env python3
"""Exercise the actual mmu-client against a pinned publication over loopback TLS."""
import argparse
import base64
from contextlib import contextmanager
import hashlib
import hmac
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import ssl
import stat
import subprocess
import tempfile
import threading
from urllib.parse import urlsplit


CLIENT = Path(__file__).resolve().parents[1] / 'client' / 'pull-geobase.sh'
HEX = re.compile(r'[0-9a-f]{64}')
LATEST = '/latest.json'
MODULE = '/module-latest.json'
MIB = 1024**2


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path, limit):
    st = path.lstat()
    check(path.resolve(strict=True) == path and stat.S_ISREG(st.st_mode)
          and st.st_nlink == 1 and 0 < st.st_size <= limit, f'Unsafe publication file {path}')
    with path.open('rb') as handle:
        raw = handle.read(st.st_size + 1)
    check(len(raw) == st.st_size, f'Unstable publication file {path}')
    return raw


def routes(root, geo, mod):
    """Snapshot only the explicit public API. Never serve a directory or resolve a request path."""
    check(HEX.fullmatch(geo) and HEX.fullmatch(mod), 'Expected two lowercase SHA256 pins')
    check(root.is_absolute() and root.resolve(strict=True) == root, 'Expected canonical root')
    current = root / 'current'
    flat = root
    if os.path.lexists(current):
        check(current.is_symlink(), 'Invalid export pointer')
        target = os.readlink(current)
        check(re.fullmatch(r'snapshots/[a-f0-9]{64}', target), 'Invalid export pointer')
        flat = root / target
    files = {}
    for manifest, store, name, pin, limit in (
            (LATEST, 'releases', 'geoip.dat', geo, 512 * MIB),
            (MODULE, 'module-releases', 'module.txt', mod, 16 * MIB)):
        payload = f'/{store}/{pin}/{name}'
        data = read(root / payload[1:], limit)
        check(digest(data) == pin and digest(read(flat / name, limit)) == pin,
              f'Wrong payload {name}')
        files[payload] = files['/' + name] = data
        for key, path in ((payload, root / payload[1:]), ('/' + name, flat / name)):
            checksum = read(path.with_name(name + '.sha256'), 256)
            check(checksum == (pin + '\n').encode(), f'Wrong checksum {name}')
            files[key + '.sha256'] = checksum
        files[manifest] = read(flat / manifest[1:], 65536)
        value = json.loads(files[manifest])
        check(isinstance(value, dict) and value.get('sha256') == pin
              and value.get('size_bytes') == len(data),
              f'Wrong manifest {manifest}')
    files['/version.json'] = read(flat / 'version.json', 65536)
    version = json.loads(files['/version.json'])
    check(isinstance(version, dict) and version.get('sha256') == geo
          and version.get('file') == 'geoip.dat'
          and version.get('updated_at') == json.loads(files[LATEST]).get('published_at'),
          'Legacy version does not match pin')
    if flat != root:
        check(flat.name == digest(files[LATEST] + files[MODULE]), 'Wrong export snapshot')
        check(os.readlink(current) == target, 'Export pointer changed')
    return files


def basic(user, password):
    check(user and password and ':' not in user, 'Invalid Basic Auth settings')
    return 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()


@contextmanager
def loopback(tmp, files, password):
    auth = basic('probe', password)
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if not hmac.compare_digest(self.headers.get('Authorization', ''), auth):
                self.send_response(401)
                self.send_header('WWW-Authenticate', 'Basic realm="mmu-probe"')
                self.end_headers()
                return
            if self.path not in files:
                self.send_error(404)
                return
            data = files[self.path]
            seen.append(self.path)
            self.send_response(200)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    class Server(HTTPServer):
        def get_request(self):
            conn, peer = super().get_request()
            conn.settimeout(10)
            return tls.wrap_socket(conn, server_side=True), peer

    cert, key = tmp / 'cert.pem', tmp / 'key.pem'
    subprocess.run(['/usr/bin/openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt',
                    'ec_paramgen_curve:prime256v1', '-nodes', '-days', '1',
                    '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1',
                    '-keyout', str(key), '-out', str(cert)], check=True,
                   env={'PATH': '/usr/bin:/bin'}, capture_output=True, timeout=20)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    with Server(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield f'https://127.0.0.1:{server.server_port}', cert, seen
        finally:
            server.shutdown()
            thread.join()


def verify_origin(url, files, authorization, *, context=None):
    """Check exact responses without proxy settings, redirects or credential-bearing URLs."""
    target = urlsplit(url)
    check(target.scheme == 'https' and target.hostname and target.username is None
          and not target.query and not target.fragment
          and re.fullmatch(r'(?:/[a-zA-Z0-9_-]+)*/?', target.path), 'Expected HTTPS origin')
    tls = context or ssl.create_default_context()
    check(tls.check_hostname and tls.verify_mode == ssl.CERT_REQUIRED, 'TLS verification required')
    with_auth = authorization is not None
    paths = [LATEST, MODULE, *(p for p in files if p not in (LATEST, MODULE)), LATEST, MODULE]
    for path in paths if with_auth else [LATEST]:
        conn = HTTPSConnection(target.hostname, target.port or 443, timeout=30, context=tls)
        try:
            headers = {'Authorization': authorization} if with_auth else {}
            conn.request('GET', target.path.rstrip('/') + path, headers=headers)
            response = conn.getresponse()
            if not with_auth:
                check(response.status == 401 and response.getheader(
                    'WWW-Authenticate', '').lower().startswith('basic '), 'Expected Basic Auth challenge')
                return
            expected = files[path]
            check(response.status == 200 and response.read(len(expected) + 1) == expected,
                  f'Origin mismatch {path}')
        finally:
            conn.close()


def exercise(tmp, files, geo, mod):
    password = secrets.token_hex(24)
    targets = [tmp / 'xray.dat', tmp / 'hysteria.dat', tmp / 'module.txt']
    previous = [b'old Xray', b'old Hysteria', b'old module']
    for path, data in zip(targets, previous):
        path.write_bytes(data)
    dat = f'/releases/{geo}/geoip.dat'
    module = f'/module-releases/{mod}/module.txt'
    full = [LATEST, dat, dat + '.sha256', MODULE, module, module + '.sha256']
    cfg = tmp / 'probe.env'
    with loopback(tmp, files, password) as (url, cert, seen):
        verify_origin(url, files, None, context=ssl.create_default_context(cafile=str(cert)))
        options = dict(GEODATA_URL=url, GEODATA_USER='probe', GEODATA_PASS=password,
                       INSTALL_XRAY='true', INSTALL_HYSTERIA='true', INSTALL_MODULE='true',
                       RESTART_XRAY='false', RESTART_HYSTERIA='false', XRAY_GEOIP_PATH=targets[0],
                       HYSTERIA_GEOIP_PATH=targets[1], MODULE_PATH=targets[2])
        env = dict(PATH='/usr/bin:/bin', LC_ALL='C', HOME=str(tmp), TMPDIR=str(tmp),
                   MMU_LOCK_FILE=str(tmp / 'lock'), MMU_CONFIG_FILE=str(cfg),
                   CURL_CA_BUNDLE=str(cert))

        def pull(expected, *, error=None, fail_commit=False, mode='manifest'):
            seen.clear()
            settings = dict(options, GEODATA_MODE=mode)
            script = ''.join(f'{key}={shlex.quote(str(value))}\n' for key, value in settings.items())
            # Test-only failure on the third commit, never on a restore.
            script += 'systemctl() { touch "$HOME/unexpected-service"; return 91; }\n'
            if fail_commit:
                script += '''mv() {
    if [[ "${!#}" == "$MODULE_PATH" && "$3" == *.mmu-new.* ]]; then return 42; fi
    command mv "$@"
}
'''
            cfg.write_text(script)
            result = subprocess.run(['/bin/bash', str(CLIENT)], env=env, cwd=tmp,
                                    capture_output=True, text=True, timeout=180)
            check(not (tmp / 'unexpected-service').exists(), 'Unexpected systemd call')
            check(seen == expected, f'Unexpected client requests {seen}')
            if error is None:
                check(result.returncode == 0, 'Client install failed')
            else:
                check(result.returncode != 0 and error in result.stderr, f'Expected {error}')
                if fail_commit:
                    installed = [line for line in result.stdout.splitlines() if line.startswith('Installed ')]
                    check(result.returncode == 42 and installed == [f'Installed {p}' for p in targets[:2]],
                          'Failed outside the selected third rename')
                check([p.read_bytes() for p in targets] == previous, 'Failed to preserve destinations')
                check(not list(tmp.glob('*.bak')), 'Backup changed on failure')
            check(not list(tmp.glob('*.mmu-*')), 'Client transaction scratch remains')

        for path, bad, expected, message in (
                (LATEST, b'{}', full[:1], 'manifest rejected'),
                (dat + '.sha256', b'wrong\n', full[:3], 'SHA256 validation failed'),
                (module, b'', full, 'module checksum or size mismatch')):
            saved = files[path]
            try:
                files[path] = bad
                pull(expected, error=message)
            finally:
                files[path] = saved
        pull(full, fail_commit=True, error='GeoIP rollback completed')
        pull(full)
        pins = [geo, geo, mod]
        check([digest(p.read_bytes()) for p in targets] == pins, 'Installed hashes differ')
        check([p.with_name(p.name + '.bak').read_bytes() for p in targets] == previous,
              'Backup bytes differ')
        before = [p.stat() for p in targets]
        pull([LATEST, MODULE])
        check(all((s.st_ino, s.st_mtime_ns) == (p.stat().st_ino, p.stat().st_mtime_ns)
                  for p, s in zip(targets, before)), 'No-op modified a destination')
        targets[0].write_bytes(previous[0])
        pull(['/geoip.dat', '/geoip.dat.sha256', MODULE], mode='legacy')
        check([digest(p.read_bytes()) for p in targets] == pins, 'Legacy repair failed')


def run(root, geoip_sha256, module_sha256, *, origin=None):
    root = Path(root)
    files = routes(root, geoip_sha256, module_sha256)
    with tempfile.TemporaryDirectory(prefix='mmu-publication-client-') as name:
        exercise(Path(name), files, geoip_sha256, module_sha256)
    if origin is not None:
        auth = basic(os.environ.get('MMU_ACCEPT_USER'), os.environ.get('MMU_ACCEPT_PASSWORD'))
        verify_origin(origin, files, None)
        verify_origin(origin, files, auth)
    before = {name: digest(raw) for name, raw in files.items()}
    del files
    after = routes(root, geoip_sha256, module_sha256)
    check(before == {name: digest(raw) for name, raw in after.items()}, 'Source changed during acceptance')
    return {'schema_version': 1, 'scope': 'publication-client-e2e', 'status': 'PASS',
            'geoip_sha256': geoip_sha256, 'module_sha256': module_sha256,
            'loopback_https': True, 'basic_auth_required': True, 'destinations_verified': 3,
            'corrupt_inputs_rejected': 3, 'rollback_verified': True, 'noop_verified': True,
            'legacy_repair_verified': True, 'origin_verified': origin is not None,
            'live_client_updated': False, 'promotion_authorized': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--geoip-sha256', required=True)
    parser.add_argument('--module-sha256', required=True)
    parser.add_argument('--origin', help='Optional HTTPS origin. Requires MMU_ACCEPT_USER and MMU_ACCEPT_PASSWORD')
    print(json.dumps(run(**vars(parser.parse_args())), indent=2, sort_keys=True))
