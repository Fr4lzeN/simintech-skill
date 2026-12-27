"""Exercise the standalone layout checker with synthetic XPRT fragments."""

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = (Path(__file__).resolve().parents[2] / "skills-catalog"
          / "simintech-cli" / "scripts" / "check_layout.py")


def block(x=0, y=0, content=""):
    kind = 102 if content else 100
    return (
        f"<object><obj_type>`{kind}`</obj_type>"
        f"<points><value>`[({x} , {y})]`</value></points>"
        f"<width>`4`</width><height>`4`</height>{content}</object>"
    )


def wire(route, parent=-1, node=-1):
    return (
        "<object><obj_type>`101`</obj_type>"
        f"<base_points><value>`[{route}]`</value></base_points>"
        f"<parent_wire_index>`{parent}`</parent_wire_index>"
        f"<parentwirenode>`{node}`</parentwirenode></object>"
    )


def model(content):
    return f"<Header><project><page>{content}</page></project></Header>"


def check(tmp_path, xml):
    path = tmp_path / "example.xprt"
    original = xml.encode("utf-8-sig")
    path.write_bytes(original)
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(path)],
        capture_output=True, text=True, timeout=10,
    )
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]
    return result


def test_taps_labels_icons_and_touching_edges(tmp_path):
    icon = f"<blockimage><page>{block()}{block()}</page></blockimage>"
    result = check(tmp_path, model(
        block(content=icon) + block(10) + block(14)
        + f"<object><obj_type>`108`</obj_type><page>{block()}{block()}</page></object>"
        + "<object><class_name>`RotatedText`</class_name></object>"
        + wire("(2,0),(4,0),(6,0),(8,0)")
        + wire("(6,0),(6,2),(18,2)", parent=5, node=1)
        + wire("(7,-1),(7,1)")
    ))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "pages=1 blocks=3 wires=3 issues=0"


def test_nested_problems_are_scoped_to_their_page(tmp_path):
    contents = (
        block() + block(3) + wire("(-3,0),(2,0),(3,1)") + wire("(0,0),(-1,0)")
    )
    child = block(content=f"<page>{contents}</page>")
    result = check(tmp_path, model(block(content=f"<page>{child}</page>")))
    assert result.returncode == 1
    assert "page=0/0.0/0.0 object=0 block-overlap other=1" in result.stdout
    assert "object=2 segment=0 through-block block=0" in result.stdout
    assert "object=2 segment=1 diagonal" in result.stdout
    assert "object=3 segment=0 wire-overlap other=2" in result.stdout
    assert "pages=3 blocks=4 wires=2" in result.stdout


@pytest.mark.parametrize("parent,node", [(1, 0), (1, 2), (0, 0), (2, 0), (3, 0)])
def test_disconnected_tap(tmp_path, parent, node):
    result = check(tmp_path, model(
        block() + wire("(2,0),(4,0),(6,0),(8,0)") + wire("(6,0),(6,2)", parent, node)
    ))
    assert result.returncode == 1
    assert "page=0 object=2 disconnected-tap" in result.stdout
    assert "issues=1" in result.stdout


@pytest.mark.parametrize("xml", [
    "", "<broken>", "<other/>", model(""),
    model("<object><obj_type>108</obj_type></object>"),
    model(block() + "<object><obj_type>999</obj_type></object>"),
    model(block(content="<angle>90</angle>")),
    model(wire("(0,0),(nan,0)")),
    model(wire("(0,0),bad,(2,0)")),
    model(wire("(0,0)")),
])
def test_invalid_or_unsupported_is_not_a_pass(tmp_path, xml):
    result = check(tmp_path, xml)
    assert result.returncode == 2
    assert result.stderr.startswith("error:")
    assert "issues=0" not in result.stdout
