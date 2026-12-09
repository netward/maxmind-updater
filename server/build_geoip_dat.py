#!/usr/bin/env python3
"""Build, validate and publish GeoIP. Paths are preserved for legacy installs."""
import json
import subprocess
from pathlib import Path

import yaml

from geobase_release import publish, ReleaseError
from build_inputs import build_inputs

BASE = Path("/opt/maxmind-updater")
BUILDER = Path("/usr/local/bin/geoip")


def build_geoip(base=BASE, config=None, generated=None, builder=BUILDER,
                *, strict_reuse=False, checkpoint=lambda _: None):
    if config is None:
        config = yaml.safe_load((base / "config.yaml").read_text(encoding="utf-8"))
    generated = generated if generated is not None else base / "generated"
    dat_dir = generated / "dat"
    build_config = generated / "v2fly-geoip-config.json"
    output = Path(config["paths"]["output_geoip_path"])
    dat_dir.mkdir(parents=True, exist_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    inputs = build_inputs(config, base, text_dir=generated / "text")
    build_config.write_text(json.dumps({
        "input": inputs,
        "output": [{
            "type": "v2rayGeoIPDat",
            "action": "output",
            "args": {"outputDir": str(dat_dir), "outputName": "geoip.dat"},
        }],
    }, indent=2), encoding="utf-8")
    new_geoip = dat_dir / "geoip.dat"
    new_geoip.unlink(missing_ok=True)
    subprocess.run([str(builder), "-c", str(build_config)], check=True)
    if not new_geoip.is_file():
        raise ValueError("Builder did not produce generated/dat/geoip.dat")
    checkpoint("converter-finished")
    return publish(new_geoip, output, config, generated / "report.json",
                   strict_reuse=strict_reuse, checkpoint=checkpoint)


if __name__ == "__main__":
    try:
        build_geoip()
    except (ValueError, ReleaseError) as exc:
        raise SystemExit(f"GeoIP build/publication rejected: {exc}") from exc
