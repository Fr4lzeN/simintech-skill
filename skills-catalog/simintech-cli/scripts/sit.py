#!/usr/bin/env python3
"""Build SimInTech XPRT models and verify layout and scope measurements."""

import argparse
import json
import math
import re
import shutil
import struct
import subprocess
import sys
import zlib
from contextlib import redirect_stdout
from pathlib import Path
from xml.etree import ElementTree as ET

from check_layout import check_model

ASSETS = Path(__file__).resolve().parents[1] / "assets"
DEFAULT_EXE = Path(r"C:\SimInTech64\bin\mmain.exe")


def number(text):
    text = text.strip().replace(",", ".")
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", text):
        raise ValueError(f"expected a single number, got {text!r}")
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"non-finite number {text!r}")
    return value


def geometry(model):
    with redirect_stdout(sys.stderr):
        pages, blocks, wires, issues = check_model(model)
    if issues:
        raise ValueError(f"{model}: {issues} layout issues")
    return dict(pages=pages, blocks=blocks, wires=wires)


def check_build(out, args):
    log = (out / "build.txt").read_text(encoding="utf-8-sig").splitlines()
    marker = f"OK blocks={args.blocks} wires={args.wires}"
    if not log or log[-1].strip() != marker:
        raise ValueError(f"expected {marker!r} in build.txt")
    stats = geometry(out / "model.xprt")
    if (stats["blocks"], stats["wires"]) != (args.blocks, args.wires):
        raise ValueError(f"unexpected counts in model.xprt: {stats}")
    return stats


def png_size(path):
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        raise ValueError("missing PNG header in scope.png")
    pos = 8
    has_pixels = False
    while pos + 12 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + size
        if end + 4 > len(data):
            break
        if zlib.crc32(data[pos + 4:end]) != struct.unpack_from(">I", data, end)[0]:
            raise ValueError("bad PNG checksum in scope.png")
        if kind == b"IDAT" and size:
            has_pixels = True
        if kind == b"IEND" and not size and has_pixels:
            width, height = struct.unpack_from(">II", data, 16)
            if width and height:
                return width, height
            break
        pos = end + 4
    raise ValueError("incomplete or empty scope.png")


def check_results(out, args):
    rows = (out / "result.txt").read_text(encoding="utf-8-sig").splitlines()
    values = {}
    for row in rows:
        key, _, value = row.partition("=")
        key = key.strip()
        if key in values:
            raise ValueError(f"duplicate {key!r} in result.txt")
        values[key] = value.strip()
    if set(values) != {"t", "lines", "U"} or values["lines"] != "1":
        raise ValueError("expected t, lines=1 and U in result.txt")
    t = number(values["t"])
    raw = values["U"]
    actual = number(raw[1:-1] if raw.startswith("[") and raw.endswith("]") else raw)
    if not math.isclose(t, args.time, rel_tol=1e-10):
        raise ValueError(f"result.txt: t={t}, expected {args.time} s")
    if abs(actual - args.expected) > args.tolerance:
        raise ValueError(f"result.txt: U={actual}, expected {args.expected}"
                         f" +/- {args.tolerance}")
    width, height = png_size(out / "scope.png")
    return dict(time=t, lines=1, U=actual, expected=args.expected,
                tolerance=args.tolerance, width=width, height=height)


def run_stage(args, *options):
    subprocess.run(
        [str(args.exe), "/min", "/nodialogs", *map(str, options), "/close", "/exit"],
        cwd=args.out, timeout=args.timeout, check=True, stdout=subprocess.DEVNULL,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    layout = commands.add_parser("layout", help="check the geometry of a saved XPRT")
    layout.add_argument("model", type=Path)
    build = commands.add_parser("build", help="build and verify XPRT without measuring")
    run = commands.add_parser("run", help="build and measure in a fresh directory")
    for cmd in (build, run):
        cmd.add_argument("--seed", type=Path, required=True, help="empty timed XPRT")
        cmd.add_argument("--out", type=Path, required=True, help="new directory")
        cmd.add_argument("--exe", type=Path, default=DEFAULT_EXE)
        cmd.add_argument("--build", type=Path, default=ASSETS / "build.mac")
        cmd.add_argument("--timeout", type=number, default=90, help="seconds per call")
    run.add_argument("--measure", type=Path, default=ASSETS / "measure.mac")
    run.add_argument("--wait-ms", type=int, default=2000)
    check = commands.add_parser("check", help="verify files without SimInTech")
    check.add_argument("out", type=Path)
    for command in (build, run, check):
        command.add_argument("--blocks", type=int, default=3, help="total on all pages")
        command.add_argument("--wires", type=int, default=2, help="including branches")
    for command in (run, check):
        command.add_argument("--time", type=number, default=2, help="expected time, s")
        command.add_argument("--expected", type=number, default=4, help="expected U")
        command.add_argument("--tolerance", type=number, default=1e-8, help="U error")
    args = parser.parse_args(argv)
    execute = args.command in {"run", "build"}
    try:
        if args.command == "layout":
            print(json.dumps(dict(ok=True, **geometry(args.model))))
            return 0
        if args.blocks < 1 or args.wires < 0:
            parser.error("--blocks must be positive and --wires non-negative")
        if args.command != "build" and (args.time <= 0 or args.tolerance < 0):
            parser.error("--time must be positive and --tolerance non-negative")
        out = args.out = args.out.absolute()
        if execute:
            if not 0 <= getattr(args, "wait_ms", 0) < 1000 * args.timeout <= 2**31 - 1:
                parser.error("require 0 <= --wait-ms < 1000 * --timeout <= 2147483647")
            if args.seed.suffix.lower() != ".xprt":
                parser.error("--seed must be an .xprt file")
            keys = ["seed", "exe", "build"]
            if args.command == "run":
                keys.append("measure")
            for key in keys:
                src = getattr(args, key).resolve()
                if not src.is_file() or not src.stat().st_size:
                    parser.error(f"--{key} needs a nonempty file: {src}")
                setattr(args, key, src)
            out.mkdir(parents=True, exist_ok=False)
            seed = out / "seed.xprt"
            shutil.copyfile(args.seed, seed)
            run_stage(args, seed, "/projmacros", args.build,
                      "/saveas", out / "model.xprt")
        stats = check_build(out, args)
        if args.command == "build":
            print(json.dumps(dict(ok=True, out=str(out), **stats)))
            return 0
        if execute:
            if any((out / f).exists() for f in ("result.txt", "scope.png")):
                raise ValueError("measurement files already present before /run")
            run_stage(args, out / "model.xprt", "/run", "/sleep", args.wait_ms,
                      "/projmacros", args.measure)
        result = check_results(out, args)
        result.update(ok=True, out=str(out), **stats)
        print(json.dumps(result))
        return 0
    except (OSError, ET.ParseError, LookupError, ValueError, OverflowError,
            subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
