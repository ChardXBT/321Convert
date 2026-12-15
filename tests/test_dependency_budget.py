"""Unit checks for the dependency-closure measurement helper."""

from packaging.requirements import Requirement

from scripts.check_dependency_budget import closure


def _dist(requires):
    return {"version": "1", "bytes": 0, "requires": requires}


def test_closure_follows_extras_requested_by_a_dependency():
    dists = {
        "root": _dist(["child[feature]"]),
        "child": _dist(['leaf; extra == "feature"']),
        "leaf": _dist([]),
    }

    assert closure(Requirement("root"), dists) == {"root", "child", "leaf"}
