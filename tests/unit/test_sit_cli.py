"""Check the SimInTech CLI using synthetic artifacts and a stand-in for mmain."""

import json
import runpy
import subprocess
import sys
import zlib
from pathlib import Path
from struct import pack

import pytest

SCRIPT = (Path(__file__).resolve().parents[2] / "skills-catalog"
          / "simintech-cli" / "scripts" / "sit.py")
BUILD = b"started\r\nOK blocks=3 wires=2\r\n"
RESULT = b"t=2\r\nlines=1\r\nU=3.99999999999978\r\n"


def _project(centers=(0, 10, 20)):
    blocks = "".join(
        f"<object><obj_type>100</obj_type><points><value>[({x},0)]</value></points>"
        "<width>4</width><height>4</height></object>"
        for x in centers
    )
    wires = "".join(
        f"<object><obj_type>101</obj_type><base_points><value>[({x},0),({x+6},0)]"
        "</value></base_points></object>"
        for x in (2, 12)
    )
    return f"<Header><project><page>{blocks}{wires}</page></project></Header>".encode()


def _chunk(tag, data):
    return pack(">I", len(data)) + tag + data + pack(">I", zlib.crc32(tag + data))


PNG = (
    b"\x89PNG\r\n\x1a\n"
    + _chunk(b"IHDR", pack(">IIBBBBB", 12, 8, 8, 0, 0, 0, 0))
    + _chunk(b"IDAT", zlib.compress(b"\0" * (13 * 8)))
    + _chunk(b"IEND", b"")
)


@pytest.fixture
def artifacts(tmp_path):
    (tmp_path / "build.txt").write_bytes(BUILD)
    (tmp_path / "model.xprt").write_bytes(_project())
    (tmp_path / "result.txt").write_bytes(RESULT)
    (tmp_path / "scope.png").write_bytes(PNG)
    return tmp_path


def _cli(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        capture_output=True, timeout=10,
    )


def test_check_reads_artifacts_without_modifying_them(artifacts):
    original = {p.name: p.read_bytes() for p in artifacts.iterdir()}
    checked = _cli("check", artifacts)
    assert checked.returncode == 0, checked.stderr
    info = json.loads(checked.stdout)
    assert info["ok"] and info["time"] == 2 and info["lines"] == 1
    assert info["U"] == pytest.approx(4, abs=1e-8)
    assert (info["width"], info["height"]) == (12, 8)
    assert (info["blocks"], info["wires"]) == (3, 2)
    assert original == {p.name: p.read_bytes() for p in artifacts.iterdir()}


def test_check_custom_run_and_decimal_comma(artifacts):
    (artifacts / "result.txt").write_bytes(b"t=3\nlines=1\nU=[7,0001]\n")
    args = ("check", artifacts, "--time", "3", "--expected", "7")
    assert _cli(*args).returncode == 1
    checked = _cli(*args, "--tolerance", "0.001")
    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout)["U"] == pytest.approx(7.0001)


@pytest.mark.parametrize("filename,content", [
    ("build.txt", b"started\n"),
    ("build.txt", b"NOT OK blocks=3 wires=2\n"),
    ("model.xprt", b"<broken>"),
    ("model.xprt", _project((0, 10))),
    ("model.xprt", _project((0, 10, 11))),
    ("result.txt", b"t=1.99\nlines=1\nU=4"),
    ("result.txt", b"t=nan\nlines=1\nU=4"),
    ("result.txt", b"t=2\nlines=2\nU=4"),
    ("result.txt", b"t=2\nlines=1"),
    ("result.txt", b"t=2\nlines=1\nU=[4, 5]"),
    ("result.txt", b"t=2\nlines=1\nU=1e400"),
    ("result.txt", b"t=2\nlines=1\nU=nan"),
    ("result.txt", b"t=2\nlines=1\nU=4.01"),
    ("result.txt", RESULT + b"U=4\n"),
    ("scope.png", b"not a PNG"),
    ("scope.png", PNG[:-12]),
    ("scope.png", PNG[:-1] + b"\0"),
    ("scope.png", None),
])
def test_check_rejects_bad_evidence(artifacts, filename, content):
    path = artifacts / filename
    if content is None:
        path.unlink()
    else:
        path.write_bytes(content)
    result = _cli("check", artifacts)
    assert result.returncode == 1 and result.stderr
    assert b"Traceback" not in result.stderr


@pytest.mark.parametrize("flag,value", [
    ("--time", "0"), ("--expected", "inf"), ("--tolerance", "-1"),
])
def test_check_invalid_arguments(artifacts, flag, value):
    assert _cli("check", artifacts, flag, value).returncode == 2


@pytest.mark.parametrize("mode", [
    "success", "no marker", "stale", "timeout", "existing",
])
def test_run_uses_copy_and_checks_build_before_calculation(tmp_path, monkeypatch, mode):
    seed = tmp_path / "blank.xprt"
    seed.write_bytes(b"<Header><project><page/></project></Header>")
    original = seed.read_bytes()
    exe = tmp_path / "mmain.exe"
    exe.write_bytes(b"stand-in")
    out = tmp_path / "new run"
    if mode == "existing":
        out.mkdir()
        (out / "result.txt").write_bytes(b"keep")
    calls = []

    def simulate(command, **kwargs):
        args = list(map(str, command))
        calls.append(args)
        assert kwargs["timeout"] == 6
        assert kwargs["check"] and not kwargs.get("shell")
        assert args[0] == str(exe.resolve())
        macro = Path(args[args.index("/projmacros") + 1])
        assert macro.is_file() and macro.is_absolute()
        model = out / "model.xprt"
        if len(calls) == 1:
            assert "/run" not in args and macro.name == "build.mac"
            assert args[args.index("/saveas") + 1] == str(model)
            source = next(Path(a) for a in args if a.endswith(".xprt"))
            assert source != seed and source.read_bytes() == original
            if mode == "timeout":
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
            model.write_bytes(_project())
            if mode == "stale":
                (out / "result.txt").write_bytes(RESULT)
            if mode != "no marker":
                (out / "build.txt").write_bytes(BUILD)
        else:
            assert "/run" in args and macro.name == "measure.mac"
            assert str(model) in args and args[args.index("/sleep") + 1] == "123"
            (out / "result.txt").write_bytes(RESULT)
            (out / "scope.png").write_bytes(PNG)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    main = runpy.run_path(str(SCRIPT))["main"]
    monkeypatch.setattr(subprocess, "run", simulate)
    code = main(["run", "--exe", str(exe), "--out", str(out), "--seed", str(seed),
                 "--wait-ms", "123", "--timeout", "6"])
    assert seed.read_bytes() == original
    assert code == (0 if mode == "success" else 1)
    assert len(calls) == {"success": 2, "existing": 0}.get(mode, 1)
    if mode == "existing":
        assert (out / "result.txt").read_bytes() == b"keep"


def test_layout_checks_all_nested_pages(artifacts):
    path = artifacts / "model.xprt"
    child = _project().split(b"<page>")[1].split(b"</page>")[0]
    nested = path.read_bytes().replace(b"</object>", b"<page>" + child
                                       + b"</page></object>", 1)
    path.write_bytes(nested)
    result = _cli("layout", path)
    assert result.returncode == 0
    assert json.loads(result.stdout) == dict(ok=True, pages=2, blocks=6, wires=4)
    assert _cli("check", artifacts).returncode == 1
    (artifacts / "build.txt").write_text("OK blocks=6 wires=4")
    assert _cli("check", artifacts, "--blocks", 6, "--wires", 4).returncode == 0


def test_build_only(tmp_path, monkeypatch):
    seed = tmp_path / "seed.xprt"
    seed.write_bytes(b"<Header><project><page/></project></Header>")
    out = tmp_path / "out"

    def simulate(command, **kwargs):
        assert "/saveas" in command and "/run" not in command
        (out / "model.xprt").write_bytes(_project())
        (out / "build.txt").write_bytes(BUILD)

    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    main = runpy.run_path(str(SCRIPT))["main"]
    monkeypatch.setattr(subprocess, "run", simulate)
    assert main(["build", "--exe", sys.executable, "--seed", str(seed),
                 "--out", str(out)]) == 0
