"""ccCopy (shell.js, run in node): the clipboard API where there is one, a selected field on a plain http address."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).parent
JS = (HERE / "static" / "shell.js").read_text()

HARNESS = """
var window = {}, log = [], allowed = true;
var body = { appendChild: function () {} };
var document = { activeElement: { focus: function () { log.push("focus back"); } }, body: body, execCommand: function () { log.push("field:" + field.value); return allowed; },
  createElement: function () { field = { style: {}, setAttribute: function () {}, select: function () {}, remove: function () { log.push("removed"); } }; return field; } };
var field = null;
function run(nav, may) { Object.defineProperty(globalThis, "navigator", { value: nav, configurable: true }); allowed = may; log = []; var l = log; return window.ccCopy("tok").then(function () { return ["copied"].concat(l); }, function () { return ["refused"].concat(l); }); }
"""


def test_copy_falls_back_where_there_is_no_clipboard_and_says_when_it_could_not():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    a = JS.index("window.ccCopy = function")
    block = JS[a : JS.index("\n};\n", a) + 4]
    js = HARNESS + block + """
var good = { clipboard: { writeText: function (t) { log.push("api:" + t); return Promise.resolve(); } } };
var bad = { clipboard: { writeText: function () { return Promise.reject(new Error("no")); } } };
(async function () { console.log(JSON.stringify([await run(good, true), await run({}, true), await run(bad, true), await run({}, false)])); })();
"""
    got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    older = ["field:tok", "removed", "focus back"]
    assert got == [["copied", "api:tok"], ["copied", *older], ["copied", *older], ["refused", *older]]


def test_every_copy_button_goes_through_it():
    for t in sorted((HERE / "templates").glob("*.html")):
        assert "navigator.clipboard" not in t.read_text(), t.name
