"""The Save bar's idea of an unsaved change (shell.js, run in node): what is typed to confirm a change is not one."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = (Path(__file__).parent / "static" / "shell.js").read_text()

# just enough of a browser for the Save bar's block: one form, and fields that say which form and row they sit in
HARNESS = """
var on = {}, classes = {};
var form = { classList: { add: function (c) { classes[c] = true; }, remove: function (c) { delete classes[c]; } }, addEventListener: function (n, f) { on[n] = f; } };
var document = { querySelectorAll: function () { return [form]; } };
function field(owner, confirming) { return { form: owner, hasAttribute: function () { return false; }, closest: function (s) { return confirming && s === "[data-cf-row]" ? {} : null; } }; }
function typed(f) { classes = {}; on.input({ target: f }); return !!classes["sb-dirty"]; }
"""


def test_the_pin_typed_to_confirm_a_change_is_not_an_unsaved_change():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    a = JS.index('  document.querySelectorAll("form[data-savebar]")')
    block = JS[a : JS.index("  // Leaving a Settings page", a)]
    js = HARNESS + block + "console.log(JSON.stringify([typed(field(form, false)), typed(field(form, true)), typed(field({}, false))]));"
    got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert got == [True, False, False], "a field of the form counts; the confirm row's and another form's do not"


def test_the_confirm_row_is_marked_the_way_the_save_bar_looks_for_it():
    assert "data-cf-row" in (Path(__file__).parent / "templates" / "_confirm.html").read_text()
