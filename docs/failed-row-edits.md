# Failed row edits: which fields survive a rejected transition

> Documentation only — draft PR, not a merge or approval. No runtime changes;
> all fixtures are invented and run offline.

## Purpose

Give UI maintainers a reproducible trace of `transitionRow`'s
validation-before-mutation pattern: when a transition is rejected, which
`row` fields survive, and why.

## Sources

| Path | Symbols used |
| --- | --- |
| `static/file-states.js` | `transitionRow`, `newFileRow`, `ROW_STATUS`, `ROW_TRANSITIONS`, `ROW_STATE_SPEC`, `_checkSpec` |
| `tests/js/file-states.test.mjs` | `makeRow`, `uploadingRow`, test names cited inline |

Checked at default-branch commit `816341f14e56a8f860a58f56733074c5efd390e8`.

No existing artifact covers this material: `IMPLICIT-STATE-MACHINES.md`
describes the state machine at an audit level but does not trace individual
transitions or show field survival; `docs/ARCHITECTURE.md` mentions the
frontend lifecycle in one paragraph.

## Fixture

All traces use the same invented family and row shape as the test suite:

```javascript
const FAMILY = {id: "image", outputs: [{ext: "jpg", label: "JPG"}]};
const row = newFileRow({id: 1, family: FAMILY, target: "jpg"});
```

After construction, `row` contains:

| Field | Value | Source |
| --- | --- | --- |
| `id` | `1` | caller field |
| `status` | `"ready"` | default |
| `family` | `{id:"image", outputs:[…]}` | caller field |
| `target` | `"jpg"` | caller field |
| `progress` | `0` | default |
| `resultUrl` | `null` | default |
| `resultName` | `""` | default |
| `notes` | `[]` | default |
| `error` | `""` | default |

The `ready` check (`ROW_STATE_SPEC.ready.check`) passes: `family !== null`,
`resultUrl === null`, `error === ""`.

Test reference: `makeRow` in `tests/js/file-states.test.mjs` builds an
equivalent row. The test `"construction cannot create invalid combos"`
asserts that `newFileRow({error: "x"})` and `newFileRow({resultUrl:
"blob:y"})` both throw.

## How transitionRow validates before mutating

`static/file-states.js`, `transitionRow(row, to, fields = {})`:

```
1  spec = ROW_STATE_SPEC[to]
2  if spec is undefined      → throw "unknown file status"          ← unknown destination
3  from = row.status
4  edges = ROW_TRANSITIONS[from]
5  if edges is undefined     → throw "row has unknown status"
6  if from !== to && !edges.includes(to)
                              → throw "invalid file status transition" ← edge rejection
7  next = Object.assign({}, row, spec.reset, fields, {status: to})      ← shallow copy
8  _checkSpec(next, spec, to) → may throw "fields violate … contract"  ← field rejection
9  Object.assign(row, next)                                             ← mutation
```

Key invariant: **step 9 runs only if step 8 passes.** Proposed fields land
on `next` (the copy), never directly on `row`. If step 2, 6, or 8 throws,
`row` is untouched.

## Traces

Traces 1–4 share one row. Traces 5 and 6 each use a fresh ready row. Trace 7
continues from the row left by trace 3.

### 1. Ready row (baseline — no transition call)

Construction only. No `transitionRow` call.

| | |
| --- | --- |
| Original object | row as shown in the fixture table above |
| Proposed fields | n/a |
| Retained status | `"ready"` |
| Companion fields | `progress:0`, `resultUrl:null`, `resultName:""`, `error:""`, `notes:[]` |

---

### 2. Valid upload path: `ready → uploading`

```javascript
transitionRow(row, ROW_STATUS.UPLOADING);
```

| Step | Detail |
| --- | --- |
| Edge | `ROW_TRANSITIONS.ready` includes `"uploading"` ✓ |
| Reset | `ROW_STATE_SPEC.uploading.reset` = `{progress:0, error:"", notes:[]}` |
| Fields | `{}` (none) |
| `next` | copy of row with `status:"uploading"`, `progress:0`, `error:""`, `notes:[]` |
| Check | `uploading.check`: `family !== null` ✓ |

**Derived expectation — row after:**

| Field | Before | After | Changed by |
| --- | --- | --- | --- |
| `status` | `"ready"` | `"uploading"` | `{status: to}` |
| `progress` | `0` | `0` | `spec.reset` (same value) |
| `error` | `""` | `""` | `spec.reset` (same value) |
| `notes` | `[]` | `[]` (ref from `uploading.reset`) | `spec.reset` |
| `resultUrl` | `null` | `null` | — |
| `resultName` | `""` | `""` | — |
| `family` | FAMILY | FAMILY | — |
| `target` | `"jpg"` | `"jpg"` | — |
| `id` | `1` | `1` | — |

**Observed (test assertions):** `uploadingRow()` in
`tests/js/file-states.test.mjs` performs this exact transition. The test
`"entry resets companion fields for the target state"` asserts
`row.progress === 0` after entering `uploading`.

---

### 3. Missing `resultName`: `uploading → done` (rejected)

```javascript
transitionRow(row, ROW_STATUS.DONE, {resultUrl: "blob:x"});
// throws: fields violate the "done" file-state contract
```

| Step | Detail |
| --- | --- |
| Edge | `ROW_TRANSITIONS.uploading` includes `"done"` ✓ |
| Reset | `ROW_STATE_SPEC.done.reset` = `{}` (empty) |
| Fields | `{resultUrl: "blob:x"}` |
| `next` | copy with `status:"done"`, `resultUrl:"blob:x"`, `resultName:""` (inherited from row) |
| Check | `done.check`: `resultName !== ""` → **FAILS** |

**Derived expectation — row after (unchanged):**

| Field | Before | After | Source of survival |
| --- | --- | --- | --- |
| `status` | `"uploading"` | `"uploading"` | step 9 never ran |
| `resultUrl` | `null` | `null` | proposed `"blob:x"` was on `next` only |
| `resultName` | `""` | `""` | — |
| `progress` | `0` | `0` | — |
| `error` | `""` | `""` | — |
| `notes` | `[]` | `[]` | — |
| `family` | FAMILY | FAMILY | — |
| `target` | `"jpg"` | `"jpg"` | — |
| `id` | `1` | `1` | — |

The proposed `resultUrl: "blob:x"` existed only on `next` and was discarded
with it.

**Observed (test assertions):** The test `"done requires a resultUrl and
resultName"` in `tests/js/file-states.test.mjs` asserts:

```javascript
assert.throws(
    () => transitionRow(row, ROW_STATUS.DONE, {resultUrl: "blob:x"}),
    /done/,
);
```

The same test also asserts that `transitionRow(row, ROW_STATUS.DONE,
{resultUrl: "blob:x", resultName: ""})` throws — the empty string fails the
check just like the missing field.

---

### 4. Empty `error`: `uploading → error` (rejected)

Continuing with the same row (still `"uploading"` after trace 3 was
rejected):

```javascript
transitionRow(row, ROW_STATUS.ERROR, {error: ""});
// throws: fields violate the "error" file-state contract
```

| Step | Detail |
| --- | --- |
| Edge | `ROW_TRANSITIONS.uploading` includes `"error"` ✓ |
| Reset | `ROW_STATE_SPEC.error.reset` = `{}` (empty) |
| Fields | `{error: ""}` |
| `next` | copy with `status:"error"`, `error:""` |
| Check | `error.check`: `error !== ""` → **FAILS** |

**Derived expectation — row after (unchanged):**

| Field | Before | After | Source of survival |
| --- | --- | --- | --- |
| `status` | `"uploading"` | `"uploading"` | step 9 never ran |
| `error` | `""` | `""` | proposed `""` was on `next` only |
| `resultUrl` | `null` | `null` | — |
| `resultName` | `""` | `""` | — |
| `progress` | `0` | `0` | — |
| `notes` | `[]` | `[]` | — |
| `family` | FAMILY | FAMILY | — |
| `target` | `"jpg"` | `"jpg"` | — |
| `id` | `1` | `1` | — |

**Observed (test assertions):** The test `"error requires a non-empty
message"` asserts:

```javascript
assert.throws(
    () => transitionRow(row, ROW_STATUS.ERROR, {error: ""}),
    /error/,
);
```

The same test also asserts that `transitionRow(row, ROW_STATUS.ERROR)` with
no fields throws — `error` inherits `""` from `row` (set to `""` by the
`uploading` reset).

---

### 5. Unknown destination: `ready → "bogus"` (rejected)

Fresh ready row (matching `makeRow()` in the test):

```javascript
transitionRow(row, "bogus");
// throws: unknown file status "bogus"
```

| Step | Detail |
| --- | --- |
| Spec lookup | `ROW_STATE_SPEC["bogus"]` → `undefined` |
| Throw | step 2 — before any copy or edge check |

No `next` is built. No `spec.reset` or `fields` are applied. The row is
completely untouched.

**Derived expectation — row after (unchanged):** identical to the fixture.

| Field | After |
| --- | --- |
| `status` | `"ready"` |
| `family` | FAMILY |
| `target` | `"jpg"` |
| `progress` | `0` |
| `resultUrl` | `null` |
| `resultName` | `""` |
| `notes` | `[]` |
| `error` | `""` |
| `id` | `1` |

**Observed (test assertions):** The test `"unknown status values fail
loudly"` asserts:

```javascript
assert.throws(() => transitionRow(row, "bogus"), /unknown/);
```

---

### 6. Same-state update: `ready → ready`

Fresh ready row:

```javascript
transitionRow(row, ROW_STATUS.READY, {target: "png"});
// succeeds — same-state is always allowed
```

| Step | Detail |
| --- | --- |
| Edge | `from === to` (`"ready" === "ready"`) → edge check skipped |
| Reset | `ROW_STATE_SPEC.ready.reset` = `{progress:0, resultUrl:null, resultName:"", error:"", notes:[]}` |
| Fields | `{target: "png"}` |
| `next` | copy with `status:"ready"`, `target:"png"`, plus all ready resets |
| Check | `ready.check`: `family !== null`, `resultUrl === null`, `error === ""` ✓ |

**Derived expectation — row after:**

| Field | Before | After | Changed by |
| --- | --- | --- | --- |
| `status` | `"ready"` | `"ready"` | `{status: to}` (same) |
| `target` | `"jpg"` | `"png"` | caller `fields` |
| `progress` | `0` | `0` | `spec.reset` (same) |
| `resultUrl` | `null` | `null` | `spec.reset` (same) |
| `resultName` | `""` | `""` | `spec.reset` (same) |
| `notes` | `[]` | `[]` (ref from `ready.reset`) | `spec.reset` |
| `error` | `""` | `""` | `spec.reset` (same) |
| `family` | FAMILY | FAMILY | — |
| `id` | `1` | `1` | — |

Same-state transitions are allowed by the `from !== to` guard in
`transitionRow`. The state's `reset` and caller `fields` still apply.

**Observed (test assertions):** The test `"the declared transition table is
exhaustive over all 36 status pairs"` exercises `ready → ready` (and every
other self-pair) via `allowed = from === to ||
ROW_TRANSITIONS[from].includes(to)` with `validFields[READY] = {}`. The test
asserts `doesNotThrow` and `row.status === to`.

---

### 7. Successful retry after rejection

Continuing from trace 3 (the `done` transition with missing `resultName`
was rejected; `row` is still `"uploading"`):

```javascript
// Attempt 1 — rejected (trace 3)
// transitionRow(row, ROW_STATUS.DONE, {resultUrl: "blob:x"}) → threw

// Attempt 2 — provide both required fields
transitionRow(row, ROW_STATUS.DONE, {resultUrl: "blob:x", resultName: "a.jpg"});
// succeeds
```

| Step | Detail |
| --- | --- |
| Edge | `ROW_TRANSITIONS.uploading` includes `"done"` ✓ |
| Reset | `{}` |
| Fields | `{resultUrl: "blob:x", resultName: "a.jpg"}` |
| `next` | copy with `status:"done"`, `resultUrl:"blob:x"`, `resultName:"a.jpg"` |
| Check | `done.check`: all four conditions ✓ |

**Derived expectation — row after:**

| Field | After rejection (trace 3) | After retry |
| --- | --- | --- |
| `status` | `"uploading"` | `"done"` |
| `resultUrl` | `null` | `"blob:x"` |
| `resultName` | `""` | `"a.jpg"` |
| `error` | `""` | `""` |
| `notes` | `[]` | `[]` |
| `family` | FAMILY | FAMILY |
| `target` | `"jpg"` | `"jpg"` |
| `progress` | `0` | `0` |
| `id` | `1` | `1` |

The retry succeeds because the rejected transition left `row` in
`"uploading"` (from which `done` is a valid edge) and `row.resultUrl` was
still `null` (not the rejected `"blob:x"`).

**Observed (test assertions):** The test `"done requires a resultUrl and
resultName"` performs this exact reject-then-retry sequence:

```javascript
assert.throws(
    () => transitionRow(row, ROW_STATUS.DONE, {resultUrl: "blob:x"}),
    /done/,
);
transitionRow(row, ROW_STATUS.DONE, {resultUrl: "blob:x", resultName: "a.jpg"});
assert.equal(row.status, "done");
```

The test `"error rows are re-tryable and target changes reset to ready"`
demonstrates the same principle on the `error` → `ready` → `uploading`
path.

---

## Where the copy protects the original

`transitionRow` builds `next` as a shallow copy:

```javascript
const next = Object.assign({}, row, spec.reset, fields, {status: to});
_checkSpec(next, spec, to);
Object.assign(row, next);
```

| Rejection cause | Where it throws | Is `next` built? | Is `row` mutated? |
| --- | --- | --- | --- |
| Unknown destination | step 2 (`spec === undefined`) | No | No |
| Invalid edge | step 6 (`!edges.includes(to)`) | No | No |
| Field invariant | step 8 (`_checkSpec`) | Yes | No — step 9 skipped |

The copy protects the original in two ways:

1. **Proposed fields never touch `row`.** Caller-supplied `fields` and
   `spec.reset` values are merged into `next`, not `row`. If the check
   fails, they are discarded with `next`. This is why `resultUrl:
   "blob:x"` from trace 3 does not leak into `row`.

2. **No partial application.** If `transitionRow` assigned fields to `row`
   one at a time and checked at the end, a mid-sequence throw would leave
   `row` half-updated. The copy-then-check-then-commit pattern makes the
   transition atomic: either all proposed fields land on `row`, or none do.

### Shallow-copy caveat

`Object.assign({}, row, …)` produces a shallow copy. Mutable nested values
(notably the `notes` array) are shared by reference between `row` and
`next` unless `spec.reset` replaces them:

| State | `notes` in `spec.reset`? | `next.notes` after copy |
| --- | --- | --- |
| `ready` | `[]` (shared per-state ref) | `ready.reset.notes` (same ref each transition to `ready`) |
| `uploading` | `[]` (shared per-state ref) | `uploading.reset.notes` (same ref each transition to `uploading`) |
| `converting` | absent | same ref as `row.notes` |
| `done` | absent | same ref as `row.notes` |
| `error` | absent | same ref as `row.notes` |
| `unsupported` | absent | same ref as `row.notes` |

When `next.notes` aliases `row.notes` and the check fails, `row.notes` is
unaffected because no code mutates `next.notes` in place before the check.
But the shallow copy does not *prevent* a future change from doing so.

---

## What the transition table alone cannot prove

`ROW_TRANSITIONS` declares 10 non-self edges. The following properties are
enforced by `ROW_STATE_SPEC` and the `transitionRow` body, not by the table:

1. **Per-state field invariants.** The table says `uploading → done` is
   allowed, but does not encode that `done` requires `resultUrl !== null &&
   resultName !== "" && error === ""`. The `check` function in
   `ROW_STATE_SPEC.done` enforces this. A transition can be edge-valid but
   field-invalid (trace 3).

2. **Row immutability on rejection.** The table says which transitions are
   allowed, not what happens to the row when one is rejected. The
   copy-then-validate-then-commit pattern — not the table — guarantees the
   row is unchanged after a throw.

3. **Reset-on-entry semantics.** The table does not describe which fields
   are cleared when entering each state. `ROW_STATE_SPEC[to].reset` defines
   this (e.g., entering `ready` clears `progress`, `resultUrl`,
   `resultName`, `error`, `notes`).

4. **Same-state transitions.** The table lists only non-self edges.
   Self-transitions are allowed by the `from !== to` guard in
   `transitionRow`. The 36-pairs test covers this:
   `allowed = from === to || ROW_TRANSITIONS[from].includes(to)`.

5. **Construction validation.** The table says nothing about initial state
   validity. `newFileRow` calls `_checkSpec` on the constructed row, so
   `newFileRow({status: "ready", error: "x"})` throws even though no
   transition is involved. The test `"construction cannot create invalid
   combos"` asserts this.

6. **Rejection ordering.** Both edge rejection (step 6) and field rejection
   (step 8) throw `Error`, but at different points. The table cannot prove
   that edge rejection happens *before* the copy is built, while field
   rejection happens *after* the copy is built but *before* mutation.

---

## Gaps

### Gap 1: no direct assertion of row fields after a rejected transition

The tests in `tests/js/file-states.test.mjs` assert that invalid transitions
throw, but none assert `row.status` or companion field values *after* the
throw. For example, `"done requires a resultUrl and resultName"` does:

```javascript
assert.throws(
    () => transitionRow(row, ROW_STATUS.DONE, {resultUrl: "blob:x"}),
    /done/,
);
transitionRow(row, ROW_STATUS.DONE, {resultUrl: "blob:x", resultName: "a.jpg"});
assert.equal(row.status, "done");
```

The subsequent successful transition indirectly confirms the row was still
reachable from `"uploading"`, but it does not distinguish "row unchanged"
from "row partially mutated then overwritten." A direct assertion such as
`assert.equal(row.status, "uploading")` and `assert.equal(row.resultUrl,
null)` after the throw would close this gap.

### Gap 2: shallow-copy aliasing of `notes` is untested

As described in the shallow-copy caveat, `next.notes` may alias `row.notes`
for states without a `notes` reset (`converting`, `done`, `error`,
`unsupported`). No test confirms that a failed transition to such a state
leaves `row.notes` unmutated. The current code never mutates `next.notes` in
place, so the aliasing is harmless, but it is not guarded against.

### Gap 3: `notes` array sharing within a state (not a rejection issue)

`ROW_STATE_SPEC.ready.reset.notes` is a single `[]` created once at module
load. Every successful transition to `ready` assigns this same array to
`row.notes`. `ROW_STATE_SPEC.uploading.reset.notes` is a separate `[]`
(a distinct literal in the source); every transition to `uploading` assigns
that array instead. The two are not the same reference:
`ready.reset.notes !== uploading.reset.notes`. If any caller mutated
`row.notes` in place (e.g., `row.notes.push(…)`), it would affect all rows
that transitioned through the same state and still hold that reference.
The current code always replaces `notes` wholesale via `spec.reset`, so
this is latent. This is not a rejection-survival issue but is relevant to
"which fields survive" more broadly.

---

*Draft PR — documentation only. No merge, approval, or runtime change.*
*All fixtures are invented; no live requests, secrets, or external actions.*
