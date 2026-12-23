"""The demo says what the documentation says it says."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "missing-decision-demo.py"


def test_the_story():
    spec = importlib.util.spec_from_file_location("missing_decision_demo", SCRIPT)
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    result = demo.run()
    assert [step["answer"] for step in result["timeline"] if step["answer"]] == [
        "approved", "hold", "hold", "hold", "usable", "sealed", "hold"]
    row, = result["open_decisions"]
    assert (row["cases_held"], row["settled_by_role"], row["still_open"], row["rule_owner"]) == (1, {"ap_controller": 1}, 0, None)


def test_the_documents_show_the_real_output():
    shown = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, check=True, cwd="/").stdout.rstrip()
    assert shown in (ROOT / "docs" / "case-study-missing-decision.md").read_text()
    readme = (ROOT / "README.md").read_text()
    assert all(line in readme for line in shown.splitlines() if "->" in line)
    assert json.loads(subprocess.run([sys.executable, str(SCRIPT), "--json"], capture_output=True, text=True, check=True).stdout)["timeline"]
