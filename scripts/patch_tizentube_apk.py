#!/usr/bin/env python3
"""
In-place URL patcher for official TizenTubeCobalt APKs (arm & arm64).
Replaces the hardcoded jsDelivr userScript.js URL inside native .so libraries
with our Render-hosted Smart Intro Skipper wrapper (/tt.js), preserving exact
byte lengths so ELF layout and JS string literals remain 100% intact.
"""
from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

ORIG_WITH_QUERY = b"https://cdn.jsdelivr.net/npm/@foxreis/tizentube/dist/userScript.js?v="
ORIG_PLAIN = b"https://cdn.jsdelivr.net/npm/@foxreis/tizentube/dist/userScript.js"
ORIG_CSP_HOST = b"dearrow-thumb.ajay.app"


def make_same_length_url(base_url: str, target_len: int, suffix: bytes = b"") -> bytes:
    raw = base_url.encode("ascii")
    if len(raw) + len(suffix) == target_len:
        return raw + suffix
    prefix = raw + b"?"
    pad_len = target_len - len(prefix) - len(suffix)
    if pad_len < 0:
        raise ValueError(
            f"Replacement URL '{base_url}' is too long ({len(prefix) + len(suffix)} > {target_len})"
        )
    result = prefix + (b"1" * pad_len) + suffix
    assert len(result) == target_len
    return result


def patch_apk(input_apk: Path, output_apk: Path, new_script_url: str, csp_host: str) -> None:
    repl_with_query = make_same_length_url(new_script_url, len(ORIG_WITH_QUERY), suffix=b"&v=")
    repl_plain = make_same_length_url(new_script_url, len(ORIG_PLAIN), suffix=b"")

    csp_bytes = csp_host.encode("ascii")
    if len(csp_bytes) > len(ORIG_CSP_HOST):
        raise ValueError(f"CSP host '{csp_host}' ({len(csp_bytes)}B) exceeds {len(ORIG_CSP_HOST)}B slot")
    repl_csp_host = csp_bytes + (b"\x00" * (len(ORIG_CSP_HOST) - len(csp_bytes)))
    assert len(repl_csp_host) == len(ORIG_CSP_HOST)

    patched_files = 0
    total_replacements = 0

    with zipfile.ZipFile(input_apk, "r") as zin, zipfile.ZipFile(output_apk, "w") as zout:
        for item in zin.infolist():
            # Strip old APK signature files so apksigner can re-sign cleanly
            if item.filename.startswith("META-INF/") and (
                item.filename.endswith((".SF", ".RSA", ".DSA", ".EC"))
                or item.filename == "META-INF/MANIFEST.MF"
            ):
                continue

            data = zin.read(item.filename)

            if item.filename.endswith(".so") and (ORIG_PLAIN in data or ORIG_CSP_HOST in data):
                c1 = data.count(ORIG_WITH_QUERY)
                if c1:
                    data = data.replace(ORIG_WITH_QUERY, repl_with_query)
                c2 = data.count(ORIG_PLAIN)
                if c2:
                    data = data.replace(ORIG_PLAIN, repl_plain)
                c3 = data.count(ORIG_CSP_HOST)
                if c3:
                    data = data.replace(ORIG_CSP_HOST, repl_csp_host)
                if c1 or c2 or c3:
                    patched_files += 1
                    total_replacements += c1 + c2 + c3
                    print(f"Patched {item.filename}: {c1} query URL(s), {c2} plain URL(s), {c3} CSP host(s)")

            # Preserve exact compression method (STORE for .so and resources.arsc!)
            out_info = zipfile.ZipInfo(item.filename, date_time=item.date_time)
            out_info.compress_type = item.compress_type
            out_info.external_attr = item.external_attr
            zout.writestr(out_info, data)

    if total_replacements == 0:
        print("ERROR: Did not find TizenTube userScript.js URL in any .so file!", file=sys.stderr)
        sys.exit(1)

    print(f"Success: patched {total_replacements} occurrence(s) across {patched_files} library file(s).")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--url",
        default="https://cdn.jsdelivr.net/gh/d3vdays/morphe-smart-intro-skip/t.js",
        help="Replacement userScript URL (must be <= 65 chars)",
    )
    parser.add_argument(
        "--csp-host",
        default="ttskip.onrender.com",
        help="Backend hostname to inject into Cobalt CSP allow-list (must be <= 22 chars)",
    )
    args = parser.parse_args()
    patch_apk(args.input, args.output, args.url, args.csp_host)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
