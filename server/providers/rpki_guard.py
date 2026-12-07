"""Origin validation against a trusted local Routinator JSON VRP export.

The input must be produced by an independently configured validating RP.
This module is not a cryptographic RPKI relying party.
"""
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import stat
from collections import defaultdict


class VRPs:
    def __init__(self, rows, generated, digest):
        self.row_counts = {4: 0, 6: 0}
        self.generated = generated
        self.digest = digest
        self.tables = {4: defaultdict(dict), 6: defaultdict(dict)}
        for row in rows:
            net = ipaddress.ip_network(row["prefix"], strict=True)
            self.row_counts[net.version] += 1
            raw = row["asn"]
            if isinstance(raw, str) and re.fullmatch(r"AS[0-9]+", raw):
                raw = int(raw[2:])
            length = row["maxLength"]
            if (type(raw) is not int or not 0 <= raw <= 4294967295
                    or type(length) is not int or not net.prefixlen <= length <= net.max_prefixlen):
                raise ValueError("Malformed VRP")
            bucket = self.tables[net.version][net.prefixlen]
            entries = bucket.setdefault(int(net.network_address), {})
            entries[raw] = max(entries.get(raw, -1), length)

    def validate(self, family, start, length, asn):
        bits = {4: 32, 6: 128}[family]
        if (type(length) is not int or not 0 <= length <= bits
                or type(start) is not int or not 0 <= start < (1 << bits)
                or start % (1 << (bits - length))
                or type(asn) is not int or not 1 <= asn <= 4294967295):
            raise ValueError("Malformed route for origin validation")
        covered = False
        for size, table in self.tables[family].items():
            if size > length:
                continue
            network = (start >> (bits - size)) << (bits - size)
            entries = table.get(network)
            if entries is not None:
                covered = True
                if entries.get(asn, -1) >= length:
                    return "valid"
        return "invalid" if covered else "notfound"


def load_vrps(path, max_age_hours=24, now=None):
    path = Path(path)
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= 256 * 1024**2:
        raise ValueError("Missing or unsafe VRP export")
    data = path.read_bytes()
    if len(data) > 256 * 1024**2:
        raise ValueError("Oversized VRP export")
    obj = json.loads(data)
    generated = obj["metadata"]["generated"]
    now = (now or datetime.now(timezone.utc)).timestamp()
    if type(generated) is not int or not 0 <= now - generated <= max_age_hours * 3600:
        raise ValueError("Stale or future VRP export")
    rows = obj["roas"]
    # Reject obviously partial/empty global exports. Counts are heuristic.
    if not isinstance(rows, list) or not 10000 <= len(rows) <= 3000000:
        raise ValueError("Unexpected global VRP count")
    result = VRPs(rows, generated, hashlib.sha256(data).hexdigest())
    if not all(result.tables.values()):
        raise ValueError("VRP export must contain IPv4 and IPv6")
    return result



def refresh_local(root, max_age_hours=24, health=None):
    """Fetch a trusted already-running loopback RP, without proxies or redirects."""
    import os
    import subprocess
    import tempfile
    from fetch_providers import private_dir
    root = private_dir(root)
    target = root / "vrps.json"
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise ValueError("Unsafe VRP destination")
    with tempfile.TemporaryDirectory(prefix=".vrps-", dir=root) as tmp:
        stage = Path(tmp) / "vrps.json"
        if health is not None:
            from routinator_health import fetch_status, check_status, previous_counts, check_export, save_accepted
            before = check_status(fetch_status(Path(tmp)), health, max_age_hours, previous_counts(root))
        subprocess.run(["curl", "--disable", "--noproxy", "*", "--proto", "=http",
                        "--fail", "--silent", "--show-error", "--connect-timeout", "5",
                        "--max-time", "120", "--max-filesize", str(256 * 1024**2),
                        "--output", str(stage), "http://127.0.0.1:8323/json"],
                       check=True, timeout=130, env={"PATH": os.defpath})
        result = load_vrps(stage, max_age_hours)
        if health is not None:
            after = check_status(fetch_status(Path(tmp)), health, max_age_hours, previous_counts(root))
            check_export(before, after, result)
        stage.chmod(0o600)
        with stage.open("rb") as handle:
            os.fsync(handle.fileno())
        os.replace(stage, target)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    if health is not None:
        save_accepted(root, after, result.digest)
    print("Routinator VRP export refreshed", flush=True)
    return result
