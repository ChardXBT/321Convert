# Finite model of runner progress and slot cleanup

Scope checked against current default-branch commit `9c5435055aa92877531bcbf3d48d44ddc23b0d77`.
The model was first written against `431ec61b0e43d6fe06f2e65cff994ea0734608f9`; `core/runner.py`
is identical in those two commits. This is a first-pass, offline model of `core/runner.py` in production `process` mode:
conversion-slot acquisition, collection of one worker terminal result, and slot release
after worker termination or timeout. It does not model temporary-output file cleanup,
restart recovery, upload validation, or converter correctness. That filesystem lifecycle
is the separate worker-interruption/file-cleanup boundary, not duplicated here.

The executable model is `scripts/check_runner_finite_model.py`; regression tests are in
`tests/test_runner_finite_model.py`. No runner execution behavior is changed.

## Implementation boundary

The model abstracts these implementation points:

| Implementation point | Model meaning |
| --- | --- |
| `_SEMAPHORE.acquire(timeout=config.BUSY_WAIT_SECONDS)` and `ConverterBusy` (`core/runner.py:347-348`) | `waiting -> running` acquires a slot; `waiting -> done(busy)` is wait expiration |
| child message decode into `SUCCESS`, `USER_ERROR`, or `CRASH` (`core/runner.py:53-82`) | the three `worker_result` terminal outcomes |
| result-pipe poll and receive (`core/runner.py:296-300`) | atomic collection of the worker terminal outcome |
| poll expiry (`core/runner.py:301-302`) | the `timeout` terminal disposition |
| close pipes, kill if needed, and join (`core/runner.py:322-326`) | the held-slot `cleanup` phase |
| `finally: _SEMAPHORE.release()` (`core/runner.py:353-354`) | `cleanup(outcome) -> done(outcome)`, removing exactly one held slot |

Malformed worker messages, EOF, and child exceptions that do not produce a user-facing
error are represented by `crash`; when the child reports a truthy `user_message`, the
terminal disposition is `user_error` instead. The model is concerned with terminal
disposition and slot ownership, not diagnostic text. The post-receive `proc.join(10)`
is folded into the held-slot interval because it cannot change slot ownership. The
send-failure retry and spawn-platform idle-worker cache are outside this first-pass
boundary. `inline` isolation is a test mode and is also outside the model.

Parent-side collection failures that are not decoded child outcomes — for example an
`OSError` raised by `poll` or an unexpected exception while constructing the result — are
also outside the outcome taxonomy. That includes invalid optional success-result fields
whose shapes are not rejected by `_decode_message` before result construction. These are
exceptional runner failures, not worker terminal results. The implementation structure
still reaches the slot-release `finally`; an existing edge test verifies worker cleanup
for a `poll` `OSError`, but this model does not classify every parent-side exception type.

## State space and transition table

A global state is one local state for each of a fixed number of independent requesters,
plus a fixed slot capacity. A requester that reaches `done` may `reset` and arrive again.
Resetting represents a later independent request under continued load; it is not an
automatic retry inside the application.

| Local phase | Slot held? | Meaning | Enabled actions |
| --- | --- | --- | --- |
| `idle` | no | no active request | `arrive` |
| `waiting` | no | inside bounded semaphore acquisition | `acquire` when occupancy is below capacity; `wait_expired` |
| `running` | yes | slot held; worker result not yet terminally disposed | `worker_result(success|user_error|crash)` or `timeout` |
| `cleanup(outcome)` | yes | terminal disposition fixed; pipe/process cleanup and release still pending | `release` |
| `done(outcome)` | no | request complete with `busy`, a worker outcome, or `timeout` | `reset` |

The state table is deliberately small:

| Action | Precondition | Postcondition |
| --- | --- | --- |
| `arrive(i)` | `i` is `idle` | `i` is `waiting` |
| `acquire(i)` | `i` is `waiting` and held slots `< capacity` | `i` is `running`; occupancy increases by one |
| `wait_expired(i)` | `i` is `waiting` | `i` is `done(busy)`; occupancy is unchanged |
| `worker_result(i, outcome)` | `i` is `running` | `i` is `cleanup(outcome)`; occupancy is unchanged |
| `timeout(i)` | `i` is `running` | `i` is `cleanup(timeout)`; occupancy is unchanged |
| `release(i)` | `i` is `cleanup(outcome)` | `i` is `done(outcome)`; occupancy decreases by one |
| `reset(i)` | `i` is `done(outcome)` | `i` is `idle` |

## Bounds and exhaustive counts

The checker enumerates every reachable state and edge for four small configurations.
Requester and capacity bounds must be non-negative integers; zero is an explicit
degenerate bound, while negative, non-integer, boolean, and missing values are rejected
rather than silently coerced. The counts are exact for this state table:

| Requesters | Capacity | States | Edges | Acquire edges | Worker-result edges | Timeout edges | Release edges | Violations |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 1 | 119 | 294 | 14 | 42 | 14 | 56 | 0 |
| 2 | 2 | 144 | 384 | 24 | 72 | 24 | 96 | 0 |
| 3 | 1 | 1078 | 3822 | 147 | 441 | 147 | 588 | 0 |
| 3 | 2 | 1603 | 6237 | 357 | 1071 | 357 | 1428 | 0 |

## Assumptions and excluded OS behavior

Assumptions inside the model:

1. Capacity is fixed for one run. In production it is positive and chosen when the module
   is imported, after the cgroup-aware clamp in `core/resources.py`; the model checker also
   accepts a zero-capacity degenerate bound only so that edge behavior is explicit.
2. `wait_expired` and `timeout` are events, not durations. The model checks ordering and
   ownership, not the values of `BUSY_WAIT_SECONDS` or `CONVERSION_TIMEOUT`.
3. A running request has exactly one terminal disposition: one decoded worker outcome or
   the conversion timeout. A busy wait is terminal without ever holding a slot.
4. Actions are atomic. In particular, `worker_result` includes pipe receive/decode, and
   `release` abstracts pipe close, process kill/join, and semaphore release as one step.
5. Repeated clients represent continued independent load. They do not imply server-side
   retries.

Excluded OS and deployment behaviors include process-start failure details, the job-send
retry, idle-worker respawning, exact pipe EOF semantics, converter code, output bytes and
filesystem cleanup, memory and CPU rlimits, signals, clock behavior, `kill`/`join` latency
or failure, thread scheduling inside the operating system, multiprocessing start-method
quirks, HTTP/Gunicorn restarts, and CPython implementation defects. If the operating system
never schedules a parent thread again, no finite state machine in user space can make that
thread run cleanup; that behavior is outside the model rather than proven impossible.

## Checked safety properties

Across every reachable state and edge in all four bounded configurations, the checker
verifies:

1. **Bounded occupancy:** the number of clients in `running` or `cleanup` stays within
   `0..capacity`.
2. **Outcome discipline:** `idle`, `waiting`, and `running` carry no outcome; `cleanup`
   carries only a worker terminal outcome or `timeout`; `done` carries a declared outcome.
3. **Terminal-before-release order:** a terminal worker result or timeout enters `cleanup`
   without changing occupancy, and only `release` may enter a non-busy `done` state.
4. **Exactly-one release:** `release` removes exactly one held slot and preserves the
   cleanup outcome; a busy expiration never changes occupancy.
5. **Terminal exclusivity:** worker-result and timeout actions are enabled only in
   `running`, so no state in the table can collect a second terminal disposition for the
   same request iteration.
6. **Action locality:** each edge changes only the requester named by the action.

All four configurations report `violations=0`. These are ordinary safety properties of
the finite state table. The checker validates internal consistency of that hand-written
abstraction; it is not extracted mechanically from CPython or `core/runner.py`, so it is
not independent proof of the Python implementation.

## Conditional progress

The enumeration also has no progress bypass: in every reachable state, a `running` client
has only the terminal worker-result/timeout actions, and a `cleanup` client has only
`release`. Therefore, if each request thread is eventually scheduled while it has an
enabled transition, and the modeled result-or-timeout event occurs, an acquired request
must reach cleanup and then release. An unrestricted scheduler can defer those transitions
forever, which is why scheduling and OS behavior are explicit assumptions rather than
implementation guarantees. This conditional progress result is only about releasing an
already-acquired slot; it does not imply that a waiting requester will ever win acquisition.

## Scheduling fairness

The model's scheduler is nondeterministic: when several actions are enabled, any one may
happen next. This is deliberately a coarse abstraction of semaphore waiting, not an exact
model of every CPython waiter state: it does not distinguish a newly arriving caller, a
blocked caller that has not been notified, and a notified caller racing to re-enter the
condition lock. Safety conclusions are therefore model-local rather than direct semaphore
implementation proofs, while any liveness counterexample must still correspond to a
realizable race.

The displayed race is realizable. CPython 3.12's `threading.Semaphore.acquire`
documentation says that, when several threads are blocked, release wakes one but the
implementation may pick one at random and the wake order must not be relied on. A woken
thread also has to re-enter the condition lock before it can decrement the semaphore, so
another thread can barge in first. Even FIFO notification would not be anti-barging: the
later competitor in the counterexample can win the condition lock before the already
notified victim. There is no FIFO or anti-starvation promise.

Ignoring the excluded OS scheduling latency, `BUSY_WAIT_SECONDS` still bounds each
individual acquisition attempt: a caller that loses the race eventually receives
`ConverterBusy` and the HTTP layer can return 503. Thus the fairness question is not
whether one acquire call waits forever under normal time and thread scheduling. It is
whether a repeated caller must eventually win a conversion slot. The implementation gives
no such guarantee.

Weak thread fairness is not enough to rule that out: every thread can run regularly while
the victim's `acquire` action loses each race. Strong action fairness would rule it out
when the victim's acquire is enabled infinitely often, but neither `threading.Semaphore`
nor the runner promises strong fairness or FIFO wake order.

### Minimal fairness counterexample

Use the smallest contended configuration: two requesters and one slot. Notation such as
`0:waiting 1:running` means requester 0 is waiting and requester 1 holds the slot.

Reach the cycle start:

```text
arrive[0]   -> 0:waiting 1:idle
arrive[1]   -> 0:waiting 1:waiting
acquire[1]  -> 0:waiting 1:running
```

Then repeat this eight-action cycle forever:

```text
start             -> 0:waiting 1:running
wait_expired[0]   -> 0:done(busy) 1:running
reset[0]          -> 0:idle 1:running
arrive[0]         -> 0:waiting 1:running
timeout[1]        -> 0:waiting 1:cleanup(timeout)
release[1]        -> 0:waiting 1:done(timeout)
reset[1]          -> 0:waiting 1:idle
arrive[1]         -> 0:waiting 1:waiting
acquire[1]        -> 0:waiting 1:running
```

Every individual request terminates, and requester 1 does release after every timeout.
Nevertheless requester 0 never acquires a slot: after each release, requester 1 can reset,
arrive, and acquire before requester 0's notified acquisition wins the semaphore condition
lock. The victim's outcome is repeated `busy`, not a stuck acquire call.

The raw untimed graph also has the shorter five-action cycle `timeout[1]`, `release[1]`,
`reset[1]`, `arrive[1]`, `acquire[1]`, with requester 0 simply remaining `waiting`. That is
a valid unrestricted-scheduler artifact, but it shows indefinite deferral of the victim's
bounded-wait expiration/thread progress; it is not the stronger repeated-`busy` shape
above, in which every victim attempt terminates and re-enters.

For that repeated-`busy` shape, the eight-action cycle is minimal. The shape requires that
requester 0 never acquires, requester 0 wait-expires at least once, and requester 1 times
out, releases, and acquires again. The regression test exhaustively searches the two-client
one-slot graph with those necessary conditions and finds no closed walk of length seven or
less; length eight is witnessed by the cycle above. Structurally, returning to the same
boundary requires three victim actions (`wait_expired`, `reset`, `arrive`) and five
competitor actions (`timeout`, `release`, `reset`, `arrive`, `acquire`).

This is a **fairness/liveness counterexample**, not an ordinary correctness violation:
the documented contract already allows a busy caller to receive 503. It shows that correct
cleanup after timeout does not imply fair access to future slots.

## Ordinary correctness result

No ordinary correctness counterexample exists in the enumerated model: all bounded states
and edges satisfy the safety properties above. That result means the abstract state table
is internally consistent for the checked configurations. It does not infer a whole-system
or unbounded implementation guarantee from a finite test. In particular, it does not prove
that pipe operations never block, that a process always dies after `kill`, that the kernel
delivers timeout events, that every Python thread is scheduled fairly, or that output files
are removed. Those are either excluded OS behaviors or the separate file-cleanup boundary.

## Reproduce offline

```bash
.venv/bin/python scripts/check_runner_finite_model.py
.venv/bin/python -m pytest -q tests/test_runner_finite_model.py
```

The checker prints the exact state/edge/action counts, zero violations, and the fairness
counterexample; if validation fails it prints the violations and does not print a false
success conclusion. The regression tests cover the exact enumerated state, edge, and
per-action counts, each worker terminal outcome, timeout release, busy-without-slot
behavior, validity of both the repeated-`busy` and deferred-wait cycles, exhaustive
absence of a shorter repeated-`busy` cycle, explicit zero-client/zero-capacity degenerate
bounds, rejection of invalid negative, non-integer, boolean, and missing bounds or search
depths, empty-trace behavior, rejection of duplicate or out-of-order terminal actions,
and negative validation that corrupt states and edges are detected rather than silently
accepted.
