"""A short run of the machine that compares the engine with a model of docs/lifecycle.md."""
import random
from collections import Counter
from pathlib import Path

import pytest

import random_lives as machine


@pytest.fixture
def odr(monkeypatch):
    import dam_verify.engine as engine
    monkeypatch.setattr(engine, "now_iso", engine.now_iso)  # put the real clock back afterwards
    return machine.load(Path(__file__).parent.parent)


def test_engine_and_model_agree_on_random_lives(odr):
    seen = Counter()
    for number in range(400):
        setup, series = machine.new_life(random.Random(f"repository:{number}"))
        machine.life(odr, setup, series, seen)
    # Agreement means little if the hard questions never came up.
    for event in ("question after_condition_failure", "question late_adoption_record", "paid after a named question",
                  "approval names ghost", "approval names older", "event revoke", "way out found"):
        assert seen[event], event


def test_the_machine_notices_a_broken_engine(odr, monkeypatch):
    monkeypatch.setattr(odr, "covers", lambda answered, hold: True)
    with pytest.raises(machine.Differs):
        for number in range(400):
            machine.life(odr, *machine.new_life(random.Random(f"repository:{number}")))
