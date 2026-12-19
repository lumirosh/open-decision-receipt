import subprocess
import sys
from pathlib import Path


def test_post_seal_replay_reproduces_sample_review_counts():
    root = Path(__file__).resolve().parents[1]
    run = subprocess.run(
        [sys.executable, str(root / "scripts" / "ap-payment-post-seal-replay.py")],
        capture_output=True, text=True, check=True, timeout=60,
    )
    assert run.stdout.splitlines()[0] == "6/0/6/0"
