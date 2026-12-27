"""The Map says when a month or a layer has nothing in it, rather than showing a bare map."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = (Path(__file__).parent / "templates" / "map.html").read_text()

HARNESS = """
const node = (t) => ({ textContent: t || "", href: "", hidden: true, kids: [], appendChild(k) { this.kids.push(k.textContent); } });
const p = node();
globalThis.document = { getElementById: () => p, createElement: () => node(), createTextNode: (t) => node(t) };
const order = ["A", "B"], on = { charges: true, cells: false, heat: false, cars: {} };
let routes = {}, charges = {}, cells = null, heatPts = null;
const carOn = (v) => on.cars[v] !== false;
const said = () => { p.kids = []; empties(); return p.hidden ? "" : p.textContent + p.kids.join(""); };
"""


def run(steps: str, before: bool = False) -> list[str]:
    if not shutil.which("node"):
        pytest.skip("node not installed")
    js = PAGE[PAGE.index("var monthIn = false") : PAGE.index("  function show(layer, yes)")]
    js = js.replace("{{ (since is not none and since and window.end <= since)|tojson }}", json.dumps(before)).replace("{{ window.label }}", "June 2026")
    js = js.replace("{{ since|local('%B %Y') if since else '' }}", "August 2026").replace("{{ root }}", "")
    assert "{{" not in js
    return json.loads(subprocess.run(["node", "-e", HARNESS + js + "const out = [];" + steps + "console.log(JSON.stringify(out));"], capture_output=True, text=True, check=True).stdout)


def test_a_month_with_nothing_says_so_once_it_has_loaded():
    got = run("out.push(said()); monthIn = true; out.push(said()); routes.A = 1; out.push(said()); on.cars.A = false; out.push(said()); on.charges = false; out.push(said());")
    assert got == ["", "No drives or charges in June 2026.", "", "No drives or charges in June 2026.", ""], "not while loading, nor with the layer off; a car switched off does not count"


def test_a_month_before_the_first_reading_says_where_older_history_comes_from():
    got = run("monthIn = true; out.push(said());", before=True)
    assert got == ["No drives or charges in June 2026. Readings here start in August 2026; older history comes in on Settings › Cars and sources."]


def test_the_all_time_layers_say_when_they_hold_nothing_and_that_the_month_is_off():
    got = run(
        "monthIn = true; routes.A = 1; on.heat = true; out.push(said()); heatPts = []; out.push(said()); heatPts = [[1, 2, 3, 1]]; out.push(said()); on.heat = false; on.cells = true; cells = {}; out.push(said()); cells = { B: 1 }; on.cars.B = false; out.push(said());"
    )
    assert got == ["", "No charges recorded yet.", "Where it charges covers all time, so the month picker is off.", "No positions recorded yet.", "No positions for the cars shown."]


def test_the_charge_scale_is_only_drawn_when_there_are_charges():
    assert "heatPts && heatPts.length" in PAGE, "it read: 1 to 0 charges at one spot"
