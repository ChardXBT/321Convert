import pytest

import scripts.check_runner_finite_model as runner_model
from scripts.check_runner_finite_model import (
    DEFAULT_BOUNDS,
    IDLE,
    RUNNING,
    STARVATION_CYCLE,
    STARVATION_CYCLE_START,
    STARVATION_DEFERRED_CYCLE,
    STARVATION_PREFIX,
    WAITING,
    Action,
    ActionKind,
    LocalState,
    Outcome,
    Phase,
    action_counts,
    cleanup_state,
    done_state,
    edge_errors,
    enabled_actions,
    enumerate_model,
    initial_state,
    model_errors,
    repeated_busy_starvation_cycle_exists_within,
    run_trace,
    slots_held,
    state_errors,
    step,
)

EXPECTED_SPACES = {
    (2, 1): (119, 294),
    (2, 2): (144, 384),
    (3, 1): (1078, 3822),
    (3, 2): (1603, 6237),
}

EXPECTED_ACTION_COUNTS = {
    (2, 1): {"acquire": 14, "worker_result": 42, "timeout": 14, "release": 56},
    (2, 2): {"acquire": 24, "worker_result": 72, "timeout": 24, "release": 96},
    (3, 1): {"acquire": 147, "worker_result": 441, "timeout": 147, "release": 588},
    (3, 2): {"acquire": 357, "worker_result": 1071, "timeout": 357, "release": 1428},
}


@pytest.mark.parametrize(("clients", "capacity"), DEFAULT_BOUNDS)
def test_finite_model_state_space_and_safety(clients, capacity):
    states, edges = enumerate_model(clients, capacity)
    assert (len(states), len(edges)) == EXPECTED_SPACES[(clients, capacity)]
    counts = action_counts(edges)
    for kind, expected in EXPECTED_ACTION_COUNTS[(clients, capacity)].items():
        assert counts[kind] == expected
    assert max(slots_held(state) for state in states) == capacity
    assert model_errors(states, edges, capacity) == []


def test_main_reports_model_violations_without_false_success(monkeypatch, capsys):
    monkeypatch.setattr(runner_model, "DEFAULT_BOUNDS", ((1, 1),))
    monkeypatch.setattr(
        runner_model,
        "enumerate_model",
        lambda clients, capacity: (frozenset({(RUNNING, RUNNING)}), ()),
    )

    assert runner_model.main() == 1
    output = capsys.readouterr().out
    assert "violations=1" in output
    assert "slot occupancy 2 outside 0..1" in output
    assert "ordinary correctness counterexample: none" not in output


@pytest.mark.parametrize(
    ("clients", "capacity"),
    [
        (-1, 1),
        (2, -1),
        (None, 1),
        (2, None),
        (1.5, 1),
        (2, 1.5),
        (True, 1),
        (2, True),
    ],
)
def test_model_bounds_must_be_nonnegative_integers(clients, capacity):
    with pytest.raises(ValueError, match="non-negative integer"):
        enumerate_model(clients, capacity)


@pytest.mark.parametrize("capacity", [-1, None, 1.5, True])
def test_model_error_capacity_must_be_nonnegative_integer(capacity):
    with pytest.raises(ValueError, match="capacity must be a non-negative integer"):
        model_errors(frozenset(), (), capacity)


@pytest.mark.parametrize(
    ("clients", "capacity", "expected"),
    [
        (0, 1, (1, 0)),
        (2, 0, (9, 18)),
    ],
)
def test_zero_bounds_are_explicit_degenerate_spaces(clients, capacity, expected):
    states, edges = enumerate_model(clients, capacity)
    assert (len(states), len(edges)) == expected
    assert model_errors(states, edges, capacity) == []


@pytest.mark.parametrize(
    ("state", "capacity", "expected_error"),
    [
        ((RUNNING, RUNNING), 1, "slot occupancy 2 outside 0..1"),
        ((LocalState(Phase.RUNNING, Outcome.SUCCESS),), 1, "carries outcome"),
        ((cleanup_state(Outcome.BUSY),), 1, "cleanup has non-terminal outcome"),
    ],
)
def test_state_validator_rejects_corrupt_states(state, capacity, expected_error):
    assert any(expected_error in error for error in state_errors(state, capacity))


def test_state_validator_rejects_unknown_phase():
    state = (LocalState("bogus"),)
    assert any("unknown phase" in error for error in state_errors(state, capacity=1))


@pytest.mark.parametrize(
    ("before", "action", "after", "capacity", "expected_error"),
    [
        (
            (RUNNING,),
            Action(ActionKind.WORKER_RESULT, 0, Outcome.SUCCESS),
            (done_state(Outcome.SUCCESS),),
            1,
            "worker result releases the slot before cleanup",
        ),
        (
            (RUNNING, WAITING),
            Action(ActionKind.ACQUIRE, 1),
            (RUNNING, RUNNING),
            1,
            "acquire at full capacity",
        ),
        (
            (cleanup_state(Outcome.SUCCESS),),
            Action(ActionKind.RELEASE, 0),
            (done_state(Outcome.CRASH),),
            1,
            "release does not preserve the terminal outcome",
        ),
        (
            (IDLE, IDLE),
            Action(ActionKind.ARRIVE, 0),
            (WAITING, WAITING),
            2,
            "changes clients [0, 1]",
        ),
        (
            (IDLE,),
            Action(ActionKind.ARRIVE, 0),
            (WAITING, IDLE),
            1,
            "changes requester count",
        ),
        (
            (IDLE,),
            Action(ActionKind.ARRIVE, 0, Outcome.BUSY),
            (WAITING,),
            1,
            "carries an outcome",
        ),
        (
            (IDLE,),
            Action(ActionKind.ARRIVE, 1),
            (WAITING,),
            1,
            "outside the state",
        ),
    ],
)
def test_edge_validator_rejects_corrupt_edges(before, action, after, capacity, expected_error):
    assert any(expected_error in error for error in edge_errors((before, action, after), capacity))


@pytest.mark.parametrize(
    "action",
    [
        Action(ActionKind.RELEASE, 0),
        Action(ActionKind.TIMEOUT, 0),
        Action(ActionKind.WORKER_RESULT, 0, Outcome.SUCCESS),
    ],
)
def test_out_of_order_terminal_actions_are_rejected(action):
    with pytest.raises(ValueError, match="disabled action"):
        step((WAITING,), action, capacity=1)


@pytest.mark.parametrize("max_depth", [-1, None, 1.5, True])
def test_starvation_search_depth_must_be_nonnegative_integer(max_depth):
    _, edges = enumerate_model(clients=2, capacity=1)
    with pytest.raises(ValueError, match="max_depth must be a non-negative integer"):
        repeated_busy_starvation_cycle_exists_within(edges, max_depth=max_depth)


def test_starvation_search_zero_depth_is_empty():
    _, edges = enumerate_model(clients=2, capacity=1)
    assert not repeated_busy_starvation_cycle_exists_within(edges, max_depth=0)


def test_empty_trace_is_a_valid_noop():
    start = initial_state(1)
    assert run_trace(start, (), capacity=1) == (start,)


def test_duplicate_arrive_for_one_request_is_rejected():
    arrive = Action(ActionKind.ARRIVE, 0)
    with pytest.raises(ValueError, match="disabled action"):
        run_trace(initial_state(1), (arrive, arrive), capacity=1)


def test_duplicate_terminal_result_for_one_request_is_rejected():
    state = step((RUNNING,), Action(ActionKind.WORKER_RESULT, 0, Outcome.SUCCESS), capacity=1)
    with pytest.raises(ValueError, match="disabled action"):
        step(state, Action(ActionKind.WORKER_RESULT, 0, Outcome.CRASH), capacity=1)


@pytest.mark.parametrize("outcome", [Outcome.SUCCESS, Outcome.USER_ERROR, Outcome.CRASH])
def test_collected_terminal_worker_result_releases_same_outcome(outcome):
    state = step((RUNNING,), Action(ActionKind.WORKER_RESULT, 0, outcome), capacity=1)
    assert state[0].phase is Phase.CLEANUP
    assert state[0].outcome is outcome
    assert slots_held(state) == 1

    state = step(state, Action(ActionKind.RELEASE, 0), capacity=1)
    assert state[0] == done_state(outcome)
    assert slots_held(state) == 0


def test_timeout_enters_cleanup_then_releases_slot():
    state = step((RUNNING,), Action(ActionKind.TIMEOUT, 0), capacity=1)
    assert state[0].phase is Phase.CLEANUP
    assert state[0].outcome is Outcome.TIMEOUT
    assert slots_held(state) == 1

    state = step(state, Action(ActionKind.RELEASE, 0), capacity=1)
    assert state[0] == done_state(Outcome.TIMEOUT)
    assert slots_held(state) == 0


def test_busy_wait_expiry_never_occupies_a_slot():
    state = step((WAITING,), Action(ActionKind.WAIT_EXPIRED, 0), capacity=1)
    assert state[0] == done_state(Outcome.BUSY)
    assert slots_held(state) == 0


def test_running_and_cleanup_have_no_progress_bypass():
    states, _ = enumerate_model(clients=3, capacity=2)
    terminal_kinds = {ActionKind.WORKER_RESULT, ActionKind.TIMEOUT}
    for state in states:
        for client, local in enumerate(state):
            kinds = {action.kind for action in enabled_actions(state, 2) if action.client == client}
            if local.phase is Phase.RUNNING:
                assert kinds == terminal_kinds
            elif local.phase is Phase.CLEANUP:
                assert kinds == {ActionKind.RELEASE}


def test_deferred_wait_cycle_is_valid_but_not_repeated_busy():
    cycle_states = run_trace(STARVATION_CYCLE_START, STARVATION_DEFERRED_CYCLE, capacity=1)
    assert cycle_states[-1] == STARVATION_CYCLE_START
    assert len(STARVATION_DEFERRED_CYCLE) == 5
    assert all(action.client == 1 for action in STARVATION_DEFERRED_CYCLE)
    assert cycle_states[-1][0] == STARVATION_CYCLE_START[0]


def test_repeated_busy_starvation_cycle_is_minimal_by_exhaustion():
    _, edges = enumerate_model(clients=2, capacity=1)
    assert not repeated_busy_starvation_cycle_exists_within(edges, max_depth=7)
    assert repeated_busy_starvation_cycle_exists_within(edges, max_depth=8)


def test_starvation_counterexample_prefix_and_cycle_are_valid():
    prefix_states = run_trace(initial_state(2), STARVATION_PREFIX, capacity=1)
    assert prefix_states[-1] == STARVATION_CYCLE_START

    cycle_states = run_trace(STARVATION_CYCLE_START, STARVATION_CYCLE, capacity=1)
    assert cycle_states[-1] == STARVATION_CYCLE_START
    assert len(STARVATION_CYCLE) == 8
    assert not any(action.kind is ActionKind.ACQUIRE and action.client == 0 for action in STARVATION_CYCLE)

    def count_actions(kind, client):
        return sum(action.kind is kind and action.client == client for action in STARVATION_CYCLE)

    assert count_actions(ActionKind.WAIT_EXPIRED, 0) == 1
    assert count_actions(ActionKind.TIMEOUT, 1) == 1
    assert count_actions(ActionKind.RELEASE, 1) == 1
    assert count_actions(ActionKind.ACQUIRE, 1) == 1
