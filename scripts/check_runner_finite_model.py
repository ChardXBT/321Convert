"""Offline finite model of conversion-slot ownership and runner termination."""

import sys
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from enum import Enum


class Phase(Enum):
    IDLE = "idle"
    WAITING = "waiting"
    RUNNING = "running"
    CLEANUP = "cleanup"
    DONE = "done"


class Outcome(Enum):
    BUSY = "busy"
    SUCCESS = "success"
    USER_ERROR = "user_error"
    CRASH = "crash"
    TIMEOUT = "timeout"


class ActionKind(Enum):
    ARRIVE = "arrive"
    ACQUIRE = "acquire"
    WAIT_EXPIRED = "wait_expired"
    WORKER_RESULT = "worker_result"
    TIMEOUT = "timeout"
    RELEASE = "release"
    RESET = "reset"


@dataclass(frozen=True)
class LocalState:
    phase: Phase
    outcome: Outcome | None = None


@dataclass(frozen=True)
class Action:
    kind: ActionKind
    client: int
    outcome: Outcome | None = None

    def label(self) -> str:
        outcome = f"/{self.outcome.value}" if self.outcome is not None else ""
        return f"{self.kind.value}[{self.client}]{outcome}"


State = tuple[LocalState, ...]
Edge = tuple[State, Action, State]

IDLE = LocalState(Phase.IDLE)
WAITING = LocalState(Phase.WAITING)
RUNNING = LocalState(Phase.RUNNING)
TERMINAL_WORKER_OUTCOMES = (Outcome.SUCCESS, Outcome.USER_ERROR, Outcome.CRASH)
CLEANUP_OUTCOMES = TERMINAL_WORKER_OUTCOMES + (Outcome.TIMEOUT,)
DONE_OUTCOMES = (Outcome.BUSY,) + CLEANUP_OUTCOMES
DEFAULT_BOUNDS = ((2, 1), (2, 2), (3, 1), (3, 2))

STARVATION_CYCLE_START = (WAITING, RUNNING)
STARVATION_PREFIX = (
    Action(ActionKind.ARRIVE, 0),
    Action(ActionKind.ARRIVE, 1),
    Action(ActionKind.ACQUIRE, 1),
)
STARVATION_CYCLE = (
    Action(ActionKind.WAIT_EXPIRED, 0),
    Action(ActionKind.RESET, 0),
    Action(ActionKind.ARRIVE, 0),
    Action(ActionKind.TIMEOUT, 1),
    Action(ActionKind.RELEASE, 1),
    Action(ActionKind.RESET, 1),
    Action(ActionKind.ARRIVE, 1),
    Action(ActionKind.ACQUIRE, 1),
)
STARVATION_DEFERRED_CYCLE = (
    Action(ActionKind.TIMEOUT, 1),
    Action(ActionKind.RELEASE, 1),
    Action(ActionKind.RESET, 1),
    Action(ActionKind.ARRIVE, 1),
    Action(ActionKind.ACQUIRE, 1),
)


def _validate_non_negative_integer(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


def cleanup_state(outcome: Outcome) -> LocalState:
    return LocalState(Phase.CLEANUP, outcome)


def done_state(outcome: Outcome) -> LocalState:
    return LocalState(Phase.DONE, outcome)


def initial_state(clients: int) -> State:
    _validate_non_negative_integer("clients", clients)
    return (IDLE,) * clients


def slots_held(state: State) -> int:
    return sum(local.phase in {Phase.RUNNING, Phase.CLEANUP} for local in state)


def enabled_actions(state: State, capacity: int) -> tuple[Action, ...]:
    _validate_non_negative_integer("capacity", capacity)
    actions = []
    held = slots_held(state)
    for client, local in enumerate(state):
        if local.phase is Phase.IDLE:
            actions.append(Action(ActionKind.ARRIVE, client))
        elif local.phase is Phase.WAITING:
            actions.append(Action(ActionKind.WAIT_EXPIRED, client))
            if held < capacity:
                actions.append(Action(ActionKind.ACQUIRE, client))
        elif local.phase is Phase.RUNNING:
            for outcome in TERMINAL_WORKER_OUTCOMES:
                actions.append(Action(ActionKind.WORKER_RESULT, client, outcome))
            actions.append(Action(ActionKind.TIMEOUT, client))
        elif local.phase is Phase.CLEANUP:
            actions.append(Action(ActionKind.RELEASE, client))
        elif local.phase is Phase.DONE:
            actions.append(Action(ActionKind.RESET, client))
    return tuple(actions)


def step(state: State, action: Action, capacity: int) -> State:
    if action not in enabled_actions(state, capacity):
        raise ValueError(f"disabled action {action.label()} in {format_state(state)}")
    local = state[action.client]
    changed = list(state)
    if action.kind is ActionKind.ARRIVE:
        changed[action.client] = WAITING
    elif action.kind is ActionKind.ACQUIRE:
        changed[action.client] = RUNNING
    elif action.kind is ActionKind.WAIT_EXPIRED:
        changed[action.client] = done_state(Outcome.BUSY)
    elif action.kind is ActionKind.WORKER_RESULT:
        changed[action.client] = cleanup_state(action.outcome)
    elif action.kind is ActionKind.TIMEOUT:
        changed[action.client] = cleanup_state(Outcome.TIMEOUT)
    elif action.kind is ActionKind.RELEASE:
        changed[action.client] = done_state(local.outcome)
    elif action.kind is ActionKind.RESET:
        changed[action.client] = IDLE
    return tuple(changed)


def run_trace(initial: State, actions: tuple[Action, ...], capacity: int) -> tuple[State, ...]:
    states = [initial]
    state = initial
    for action in actions:
        state = step(state, action, capacity)
        states.append(state)
    return tuple(states)


def enumerate_model(clients: int, capacity: int) -> tuple[frozenset[State], tuple[Edge, ...]]:
    start = initial_state(clients)
    states = {start}
    edges = []
    pending = deque([start])
    while pending:
        state = pending.popleft()
        for action in enabled_actions(state, capacity):
            following = step(state, action, capacity)
            edges.append((state, action, following))
            if following not in states:
                states.add(following)
                pending.append(following)
    return frozenset(states), tuple(edges)


def state_errors(state: State, capacity: int) -> list[str]:
    _validate_non_negative_integer("capacity", capacity)
    errors = []
    held = slots_held(state)
    if not 0 <= held <= capacity:
        errors.append(f"slot occupancy {held} outside 0..{capacity}")
    for client, local in enumerate(state):
        if not isinstance(local.phase, Phase):
            errors.append(f"client {client} has unknown phase {local.phase!r}")
            continue
        if local.phase in {Phase.IDLE, Phase.WAITING, Phase.RUNNING} and local.outcome is not None:
            errors.append(f"client {client} carries outcome {local.outcome} in {local.phase.value}")
        if local.phase is Phase.CLEANUP and local.outcome not in CLEANUP_OUTCOMES:
            errors.append(f"client {client} cleanup has non-terminal outcome {local.outcome}")
        if local.phase is Phase.DONE and local.outcome not in DONE_OUTCOMES:
            errors.append(f"client {client} done has unknown outcome {local.outcome}")
    return errors


def edge_errors(edge: Edge, capacity: int) -> list[str]:
    _validate_non_negative_integer("capacity", capacity)
    before, action, after = edge
    errors = []
    if len(before) != len(after):
        errors.append(f"edge changes requester count from {len(before)} to {len(after)}")
        return errors
    if (
        isinstance(action.client, bool)
        or not isinstance(action.client, int)
        or not 0 <= action.client < len(before)
    ):
        errors.append(f"action client {action.client!r} is outside the state")
        return errors

    held_before = slots_held(before)
    held_after = slots_held(after)
    local_before = before[action.client]
    local_after = after[action.client]

    changed = [client for client in range(len(before)) if before[client] != after[client]]
    if changed != [action.client]:
        errors.append(f"{action.label()} changes clients {changed}")
    if action.kind is not ActionKind.WORKER_RESULT and action.outcome is not None:
        errors.append(f"{action.kind} carries an outcome")

    if action.kind is ActionKind.ARRIVE:
        if local_before.phase is not Phase.IDLE or local_after != WAITING:
            errors.append("arrive does not move exactly idle -> waiting")
        if held_after != held_before:
            errors.append("arrive changes slot occupancy")
    elif action.kind is ActionKind.ACQUIRE:
        if local_before.phase is not Phase.WAITING or local_after != RUNNING:
            errors.append("acquire does not move exactly waiting -> running")
        if held_before >= capacity:
            errors.append("acquire at full capacity")
        if held_after != held_before + 1:
            errors.append("acquire does not add exactly one held slot")
    elif action.kind is ActionKind.WAIT_EXPIRED:
        if local_before.phase is not Phase.WAITING or local_after != done_state(Outcome.BUSY):
            errors.append("busy wait expiry does not move exactly waiting -> done(busy)")
        if held_after != held_before:
            errors.append("busy wait expiry changes slot occupancy")
    elif action.kind is ActionKind.WORKER_RESULT:
        if action.outcome not in TERMINAL_WORKER_OUTCOMES:
            errors.append("worker result has an undeclared outcome")
        if local_before.phase is not Phase.RUNNING or local_after != cleanup_state(action.outcome):
            errors.append("worker result is not preserved into cleanup")
        if held_after != held_before:
            errors.append("worker result releases the slot before cleanup")
    elif action.kind is ActionKind.TIMEOUT:
        if local_before.phase is not Phase.RUNNING or local_after != cleanup_state(Outcome.TIMEOUT):
            errors.append("timeout does not move exactly running -> cleanup(timeout)")
        if held_after != held_before:
            errors.append("timeout releases the slot before cleanup")
    elif action.kind is ActionKind.RELEASE:
        if local_before.phase is not Phase.CLEANUP:
            errors.append("release before terminal cleanup")
        if local_after != done_state(local_before.outcome):
            errors.append("release does not preserve the terminal outcome into done")
        if held_after != held_before - 1:
            errors.append("release does not remove exactly one held slot")
    elif action.kind is ActionKind.RESET:
        if local_before.phase is not Phase.DONE or local_after != IDLE:
            errors.append("reset does not move exactly done -> idle")
        if held_after != held_before:
            errors.append("reset changes slot occupancy")
    else:
        errors.append(f"unknown action kind {action.kind}")

    for client in range(len(before)):
        enters_done = before[client].phase is not Phase.DONE and after[client].phase is Phase.DONE
        non_busy = after[client].outcome is not Outcome.BUSY
        if enters_done and non_busy and action.kind is not ActionKind.RELEASE:
            errors.append(f"client {client} reaches a non-busy done state without release")
    return errors


def model_errors(states: frozenset[State], edges: tuple[Edge, ...], capacity: int) -> list[str]:
    _validate_non_negative_integer("capacity", capacity)
    errors = []
    for state in states:
        errors.extend(state_errors(state, capacity))
    for edge in edges:
        errors.extend(edge_errors(edge, capacity))
    return errors


def format_local(client: int, local: LocalState) -> str:
    outcome = f"({local.outcome.value})" if local.outcome is not None else ""
    return f"{client}:{local.phase.value}{outcome}"


def format_state(state: State) -> str:
    return " ".join(format_local(client, local) for client, local in enumerate(state))


def starvation_event_mask(action: Action) -> int:
    mask = 0
    if action.kind is ActionKind.WAIT_EXPIRED and action.client == 0:
        mask |= 1
    if action.kind is ActionKind.TIMEOUT and action.client == 1:
        mask |= 2
    if action.kind is ActionKind.RELEASE and action.client == 1:
        mask |= 4
    if action.kind is ActionKind.ACQUIRE and action.client == 1:
        mask |= 8
    return mask


def repeated_busy_starvation_cycle_exists_within(edges: tuple[Edge, ...], max_depth: int) -> bool:
    _validate_non_negative_integer("max_depth", max_depth)
    states = {before for before, _, _ in edges}
    outgoing = defaultdict(list)
    for before, action, after in edges:
        outgoing[before].append((action, after))
    required_mask = 0b1111
    for start in states:
        frontier = {(start, 0)}
        for _ in range(max_depth):
            next_frontier = set()
            for current, mask in frontier:
                for action, after in outgoing[current]:
                    if action.kind is ActionKind.ACQUIRE and action.client == 0:
                        continue
                    next_mask = mask | starvation_event_mask(action)
                    if after == start and next_mask == required_mask:
                        return True
                    next_frontier.add((after, next_mask))
            frontier = next_frontier
    return False


def action_counts(edges: tuple[Edge, ...]) -> Counter:
    return Counter(action.kind.value for _, action, _ in edges)


def print_counterexample(capacity: int) -> None:
    prefix_states = run_trace(initial_state(2), STARVATION_PREFIX, capacity)
    cycle_states = run_trace(STARVATION_CYCLE_START, STARVATION_CYCLE, capacity)
    print("fairness counterexample prefix:")
    for action, state in zip(STARVATION_PREFIX, prefix_states[1:], strict=True):
        print(f"  {action.label():28} -> {format_state(state)}")
    print("fairness counterexample cycle, repeatable forever:")
    print(f"  start{'':23} -> {format_state(STARVATION_CYCLE_START)}")
    for action, state in zip(STARVATION_CYCLE, cycle_states[1:], strict=True):
        print(f"  {action.label():28} -> {format_state(state)}")


def main() -> int:
    failures = 0
    for clients, capacity in DEFAULT_BOUNDS:
        states, edges = enumerate_model(clients, capacity)
        errors = model_errors(states, edges, capacity)
        counts = action_counts(edges)
        failures += len(errors)
        print(
            f"clients={clients} capacity={capacity}: states={len(states)} edges={len(edges)} "
            f"acquire={counts['acquire']} worker_result={counts['worker_result']} "
            f"timeout={counts['timeout']} release={counts['release']} violations={len(errors)}"
        )
        for error in errors:
            print(f"  violation: {error}")
    print_counterexample(capacity=1)
    if failures:
        print("ordinary correctness counterexample: model violations found within these finite bounds")
    else:
        print("ordinary correctness counterexample: none within these finite bounds and assumptions")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
