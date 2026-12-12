import pytest
from control.scheduler import place

RANK = {"public": 0, "confidential": 1, "private": 2}
DEFAULT = {"high": "private", "medium": "confidential", "low": "public"}

def st(**over):
    s = {p: {"queue": 0, "workers": 1, "idle": 1} for p in RANK}
    for p, v in over.items(): s[p].update(v)
    return s

@pytest.mark.parametrize("sens, state, expected", [
    ("high", st(), "private"),
    ("high", st(private={"queue": 99, "idle": 0}), "private"),            # overloaded, still private
    ("medium", st(), "confidential"),
    ("medium", st(confidential={"queue": 10}), "private"),                 # upgrade
    ("medium", st(confidential={"queue": 10}, private={"idle": 0}), "confidential"),
    ("medium", st(confidential={"queue": 10}, private={"idle": 0}, public={"idle": 9}), "confidential"),
    ("low", st(), "public"),
    ("low", st(public={"queue": 50}), "confidential"),
    ("low", st(public={"queue": 50}, confidential={"idle": 0}), "private"),
    ("low", st(public={"queue": 50}, confidential={"idle": 0}, private={"idle": 0}), "public"),
])
def test_hybrid_table(sens, state, expected):
    assert place(sens, state, "hybrid")[0] == expected

def test_never_downgrades():
    for sens in DEFAULT:
        for q in (0, 5, 50):
            for idle in (0, 1):
                s = st(**{p: {"queue": q, "idle": idle} for p in RANK})
                assert RANK[place(sens, s, "hybrid")[0]] >= RANK[DEFAULT[sens]]

def test_experiment_modes():
    assert place("high", st(), "all_public")[0] == "public"
    assert place("low", st(), "all_private")[0] == "private"
