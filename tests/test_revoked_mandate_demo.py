"""The demo says what the README says it says."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run(*args):
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "revoked-mandate-demo.py"), *args],
                          capture_output=True, text=True, check=True, cwd="/").stdout


def test_one_line_in_the_policy_makes_the_difference():
    told = json.loads(_run("--json"))
    answers = {name: [step["answer"] for step in steps] for name, steps in told.items()}
    assert answers == {"policy_silent": ["usable", "hold", "hold", "usable", "usable"],
                       "revoked_is_final": ["usable", "hold", "hold", "hold", "hold"]}
    assert all("final" in step["reasons"][0] for step in told["revoked_is_final"][3:])


def test_the_readme_shows_the_real_output():
    assert _run().split("\n\nWhy")[0] in (ROOT / "README.md").read_text()
