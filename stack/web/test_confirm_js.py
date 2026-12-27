"""confirm.js in node: a form whose button sits outside it (Mint a token) gets one confirm row, and its button uses what was typed there."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = (Path(__file__).parent / "static" / "confirm.js").read_text()

# just enough of a browser: a form with no fields inside it, the row's template, and a server that wants a confirmation
HARNESS = """
globalThis.window = {};
const rows = [], posts = [];
let sent = 0, confirmed = false, native = 0;
const el = () => ({ value: "", on: {}, textContent: "", addEventListener(n, f) { this.on[n] = f; }, click() { this.on.click(); }, focus() {} });
const makeRow = () => { const kids = { "[data-cf-secret]": el(), "[data-cf-go]": el(), "[data-cf-said]": el() }; return { isConnected: false, hidden: true, kids, querySelector: (s) => kids[s] || null, scrollIntoView() {} }; };
const acts = { before(row) { row.isConnected = true; rows.push(row); } };
const form = { dataset: { power: "always" }, on: {}, classList: { add() {} }, querySelector: () => null, addEventListener(n, f) { this.on[n] = f; } };
globalThis.HTMLFormElement = function () {};
HTMLFormElement.prototype.submit = function () { sent += 1; };
globalThis.document = {
  querySelector: (s) => (s === "template[data-cf-blank]" ? { content: { firstElementChild: { cloneNode: makeRow } } } : { content: "" }),
  querySelectorAll: (s) => (s === "form[data-power]" ? [form] : []),
};
globalThis.fetch = (url, o) => {
  posts.push(url);
  if (url === "/commands/step-up") confirmed = o.body === "password=right";
  return Promise.resolve({ json: () => Promise.resolve(url === "/commands/step-up" ? { ok: confirmed, said: "" } : { ok: confirmed, owner: true, ways: {}, said: "" }) });
};
// a press whose submit the script does not hold back is the browser posting the form itself
const tap = () => { let held = false; form.on.submit({ preventDefault() { held = true; }, submitter: { closest: () => acts } }); if (!held) native += 1; };
const press = async () => { tap(); await new Promise((r) => setTimeout(r, 5)); };
"""


def test_pressing_the_button_again_uses_the_one_box():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    js = HARNESS + JS + """
(async () => {
  await press();
  await press();
  const boxes = rows.length;
  rows[0].kids["[data-cf-secret]"].value = "wrong";
  await press();
  const afterWrong = sent;
  rows[0].kids["[data-cf-secret]"].value = "right";
  await press();
  console.log(JSON.stringify({ boxes, afterWrong, sent, native, rows: rows.length, steps: posts.filter((p) => p === "/commands/step-up").length }));
})();
"""
    got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert got == {"boxes": 1, "afterWrong": 0, "sent": 1, "native": 0, "rows": 1, "steps": 2}


def test_pressing_twice_while_the_password_is_checked_makes_one_token():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    js = HARNESS + JS + """
(async () => {
  await press();
  rows[0].kids["[data-cf-secret]"].value = "right";
  tap(); tap();
  await new Promise((r) => setTimeout(r, 5));
  console.log(JSON.stringify({ sent, native, steps: posts.filter((p) => p === "/commands/step-up").length }));
})();
"""
    got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert got == {"sent": 1, "native": 0, "steps": 1}
