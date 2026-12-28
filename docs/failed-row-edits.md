# Failed row edits: which fields survive a rejected transition

This note traces `transitionRow` in `static/file-states.js` so UI maintainers
can see which file-row fields survive a rejected transition. Fixtures are
invented. Results below were observed by calling the real module on Node
against default-branch commit `816341f14e56a8f860a58f56733074c5efd390e8`.

## Sources

| Path | Symbols |
| --- | --- |
| `static/file-states.js` | `transitionRow`, `newFileRow`, `ROW_STATUS`, `ROW_TRANSITIONS`, `ROW_STATE_SPEC`, `_checkSpec` |
| `tests/js/file-states.test.mjs` | `makeRow`, `uploadingRow`, and the test names cited below |

No existing file on `master` traces these calls field by field.
`IMPLICIT-STATE-MACHINES.md` is an audit of undeclared state.
`docs/ARCHITECTURE.md` describes the service, not this copy-then-commit path.

## Fixture

```javascript
const FAMILY = {id: "image", outputs: [{ext: "jpg", label: "JPG"}]};
const row = newFileRow({id: 1, family: FAMILY, target: "jpg"});
```

Observed row after construction:

| Field | Value |
| --- | --- |
| `id` | `1` |
| `status` | `"ready"` |
| `family` | `{id: "image", outputs: [{ext: "jpg", label: "JPG"}]}` |
| `target` | `"jpg"` |
| `progress` | `0` |
| `resultUrl` | `null` |
| `resultName` | `""` |
| `notes` | `[]` |
| `error` | `""` |

`makeRow` in `tests/js/file-states.test.mjs` builds the same shape. The test
`"construction cannot create invalid combos"` asserts that a ready row with
`error: "x"` or `resultUrl: "blob:y"` cannot be constructed.

## Validation order in `transitionRow`

`transitionRow(row, to, fields = {})` in `static/file-states.js`:

1. Look up `ROW_STATE_SPEC[to]`. Unknown destinations throw
   `unknown file status "..."`.
2. Read `row.status` and `ROW_TRANSITIONS[from]`. An unknown current status
   throws `row has unknown status "..."`.
3. If `from !== to` and `to` is not in the edge list, throw
   `invalid file status transition "from" -> "to"`.
4. Build a shallow copy:
   `next = Object.assign({}, row, spec.reset, fields, {status: to})`.
5. Run `_checkSpec(next, spec, to)`. A failed check throws
   `fields violate the "<to>" file-state contract`.
6. Only then `Object.assign(row, next)`.

Steps 1–3 throw before the copy exists. Step 5 throws after the copy exists
and before the original row is written. In every rejection observed here,
the original row was unchanged.

## Traces

Traces 1–4 and 7 share one row. Traces 5 and 6 each start from a fresh ready
row.

### 1. Ready row, no transition

Original object: the fixture table above.

Proposed fields: none.

Observed after construction: status `"ready"`; companion fields
`progress: 0`, `resultUrl: null`, `resultName: ""`, `error: ""`, `notes: []`.

### 2. Valid upload path: `ready` → `uploading`

Call: `transitionRow(row, ROW_STATUS.UPLOADING)`.

Derived expectation: the edge is allowed; `uploading.reset` writes
`progress: 0`, `error: ""`, `notes: []`; `uploading.check` requires
`family !== null`.

Observed row after the call:

| Field | Value |
| --- | --- |
| `status` | `"uploading"` |
| `progress` | `0` |
| `resultUrl` | `null` |
| `resultName` | `""` |
| `notes` | `[]` |
| `error` | `""` |
| `family` | same invented family |
| `target` | `"jpg"` |
| `id` | `1` |

`uploadingRow()` in the test file performs this transition. The test
`"entry resets companion fields for the target state"` asserts
`row.progress === 0` after entering `uploading`.

### 3. Missing `resultName`: `uploading` → `done` (rejected)

Call: `transitionRow(row, ROW_STATUS.DONE, {resultUrl: "blob:x"})`.

Derived expectation: the edge is allowed; the copy receives
`resultUrl: "blob:x"` and inherits `resultName: ""`; `done.check` fails
because `resultName !== ""` is required.

Observed:

- threw `fields violate the "done" file-state contract`
- row unchanged: status still `"uploading"`, `resultUrl` still `null`,
  `resultName` still `""`, other companion fields unchanged

The proposed `resultUrl: "blob:x"` never landed on the original row.

The test `"done requires a resultUrl and resultName"` asserts that this call
throws `/done/`. It also asserts that
`{resultUrl: "blob:x", resultName: ""}` throws. It does not currently assert
the surviving field values after the throw.

### 4. Empty `error`: `uploading` → `error` (rejected)

The same row is still `"uploading"` after trace 3.

Call: `transitionRow(row, ROW_STATUS.ERROR, {error: ""})`.

Derived expectation: the edge is allowed; `error.check` requires
`error !== ""`.

Observed:

- threw `fields violate the "error" file-state contract`
- row unchanged: status still `"uploading"`, `error` still `""`

The test `"error requires a non-empty message"` asserts that
`transitionRow(row, ROW_STATUS.ERROR)` and
`transitionRow(row, ROW_STATUS.ERROR, {error: ""})` both throw `/error/`.

### 5. Unknown destination: `ready` → `"bogus"` (rejected)

Fresh ready row. Call: `transitionRow(row, "bogus")`.

Derived expectation: `ROW_STATE_SPEC["bogus"]` is missing, so the function
throws before building a copy.

Observed:

- threw `unknown file status "bogus"`
- row unchanged, still the ready fixture

The test `"unknown status values fail loudly"` asserts
`transitionRow(row, "bogus")` throws `/unknown/`.

### 6. Same-state update: `ready` → `ready`

Fresh ready row. Call: `transitionRow(row, ROW_STATUS.READY, {target: "png"})`.

Derived expectation: `from === to` skips the edge check; `ready.reset`
rewrites companion fields; caller `fields` then set `target` to `"png"`;
`ready.check` still holds.

Observed row after the call: status `"ready"`, `target` `"png"`,
`progress: 0`, `resultUrl: null`, `resultName: ""`, `notes: []`, `error: ""`.

The test `"the declared transition table is exhaustive over all 36 status pairs"`
treats every self-pair as allowed (`from === to || edges.includes(to)`) and
asserts `row.status === to`. It does not assert the `target` rewrite used
here.

### 7. Successful retry after rejection

Continue from the row left by trace 3, still `"uploading"` with
`resultUrl: null`.

Call:
`transitionRow(row, ROW_STATUS.DONE, {resultUrl: "blob:x", resultName: "a.jpg"})`.

Observed row after the call: status `"done"`, `resultUrl: "blob:x"`,
`resultName: "a.jpg"`, `error: ""`, `notes: []`.

The retry works because the rejected call left the row in `"uploading"`,
from which `"done"` is a declared edge, and did not leak the rejected
`resultUrl`.

The test `"done requires a resultUrl and resultName"` performs this
reject-then-retry sequence and asserts `row.status === "done"`. The test
`"error rows are re-tryable and target changes reset to ready"` shows the
same survival pattern on the error path.

## Where the copy protects the original

```javascript
const next = Object.assign({}, row, spec.reset, fields, {status: to});
_checkSpec(next, spec, to);
Object.assign(row, next);
```

| Rejection | Throws at | Copy built? | Original mutated? |
| --- | --- | --- | --- |
| Unknown destination | spec lookup | no | no |
| Unknown current status | edge-table lookup | no | no |
| Invalid edge | edge check | no | no |
| Field invariant | `_checkSpec` | yes | no |

Proposed fields and `spec.reset` values are written onto `next`. If the check
fails, `next` is discarded. That is why trace 3 leaves `resultUrl` as `null`.

The copy also keeps a failed transition from applying some fields and then
throwing. Either every proposed field is committed, or none are.

### Shallow-copy caveat

`Object.assign` copies own enumerable fields by value or by reference.
`notes` is an array. If `spec.reset` does not replace `notes`, `next.notes`
aliases `row.notes`. Current checks do not mutate `next.notes`, and the
observed rejections left `row.notes` unchanged. The shallow copy does not
itself freeze nested values.

`ready.reset.notes` and `uploading.reset.notes` are module-level arrays.
Observed: two rows that both enter `uploading`, or both later return to
`ready`, share one `notes` array. Pushing onto one row's `notes` changed the
other row. `static/app.js` currently replaces `notes` wholesale on success
(`transitionRow(..., {notes})`) and reads with `join`, so the UI does not
mutate the array in place today. The sharing is still real.

## What the transition table alone cannot prove

`ROW_TRANSITIONS` lists ten non-self edges. These properties live elsewhere:

1. Field invariants. `uploading` → `done` is a legal edge, but `done` still
   requires `resultUrl !== null`, `resultName !== ""`, and `error === ""`.
   Trace 3 is edge-valid and field-invalid.
2. Survival on rejection. The table does not say whether a throw leaves the
   row unchanged. The copy-then-check-then-commit body does.
3. Reset-on-entry. Entering `ready` clears `progress`, `resultUrl`,
   `resultName`, `error`, and `notes`. The table does not encode that.
4. Same-state updates. Self-transitions are allowed by `from !== to` in
   `transitionRow`, not by the table.
5. Construction checks. `newFileRow` runs `_checkSpec` with no transition.
6. Rejection order. Unknown destinations throw before a copy exists; field
   failures throw after the copy exists and before mutation.

## Gaps

1. `tests/js/file-states.test.mjs` asserts that invalid transitions throw.
   It does not assert `row.status` or companion fields after the throw. The
   later successful retry shows the row was still usable, but it does not
   prove the rejected fields never landed.
2. No test asserts that a rejected transition leaves `row.notes` unchanged
   when `next.notes` aliases `row.notes`.
3. No test asserts that two rows do not share `notes` after entering the
   same reset state. Observed sharing is described above.

These traces were produced offline with invented fixtures. No live requests
were made.
