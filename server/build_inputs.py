"""Prepare v2fly/geoip inputs using MaxMind Country CSV plus custom ASN lists."""
from pathlib import Path
import re

from maxmind_data import country_source


def build_inputs(config: dict, base: Path, *, text_dir: Path | None = None) -> list[dict]:
    text_dir = text_dir if text_dir is not None else base / "generated/text"
    build = config.get("build", {})
    mode = country_source(config)
    inputs = []
    if mode == "maxmind":
        directory = base / "current/country"
        paths = {
            "country": directory / "GeoLite2-Country-Locations-en.csv",
            "ipv4": directory / "GeoLite2-Country-Blocks-IPv4.csv",
            "ipv6": directory / "GeoLite2-Country-Blocks-IPv6.csv",
        }
        for name, path in paths.items():
            if not path.is_file() or path.stat().st_size == 0:
                raise ValueError(f"Country CSV required but missing: {path}")
        inputs.append({
            "type": "maxmindGeoLite2CountryCSV",
            "action": "add",
            "args": {name: str(path) for name, path in paths.items()},
        })
    elif mode == "builtin":
        path = Path(build.get("builtin_geoip_path", str(base / "base/geoip-base.dat")))
        if not path.is_file() or path.stat().st_size == 0:
            raise ValueError(f"Builtin GeoIP required but missing: {path}")
        inputs.append({
            "type": "v2rayGeoIPDat",
            "action": "add",
            "args": {"uri": str(path)},
        })

    groups = config.get("groups", {})
    if not isinstance(groups, dict) or not groups:
        raise ValueError("No ASN groups configured")
    for tag in groups:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", tag):
            raise ValueError(f"Invalid ASN tag: {tag}")
        if mode != "none" and re.fullmatch(r"[a-z]{2}", tag):
            raise ValueError(f"ASN tag conflicts with country code: {tag}")
        if tag == "private" and build.get("include_private", True):
            raise ValueError("ASN tag conflicts with generated PRIVATE category")
        text = text_dir / f"{tag}.txt"
        if not text.is_file() or text.stat().st_size == 0:
            raise ValueError(f"Missing generated ASN CIDR file: {text}")

    if build.get("include_private", True):
        inputs.append({"type": "private", "action": "add"})
    inputs.append({
        "type": "text",
        "action": "add",
        "args": {"inputDir": str(text_dir)},
    })
    return inputs
