"""Seeded offline property check for the pure format registry.

The generated domain is limited to supported families, extensions, outputs and
option declarations exposed by ``core.registry.describe()``. It never reads an
upload or invokes a converter/parser.
"""

import argparse
import hashlib
import json
import math
import platform
import random
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from core import registry
from core.errors import RequestValidationError

DEFAULT_SEED = 20261202
DEFAULT_ITERATIONS = 1_000_000
DEFAULT_MAX_SECONDS = 120.0
GENERATOR_VERSION = 1

_CONTROL_CHARS = dict.fromkeys(range(0x20), None) | {0x7F: None}
_TEXT_CORPUS = (
    "alpha sheet 17 beta document title north region 2026 "
    "ordinary user input gamma-42 delta_7 quarterly summary "
    "plain words with spaces hyphenated-value underscored_value "
    "and digits 0123456789 for length boundary checks "
) * 6
_UNICODE_TEXT_CORPUS = (
    "café naïve façade 数据表 标题 中文 日本語 한국어 ordinary unicode input grüße ελληνικά 2026 "
) * 6
_NONNUMERIC = ("abc", "1.5", "12x", "1e3", "one")
_BLANK_STRINGS = ("", " ", "   ", "\t", " \t")


@dataclass(frozen=True)
class ExpectedError:
    message: str


class SeededBag:
    def __init__(self, rng, values):
        self.rng = rng
        self.values = list(values)
        self.bag = []

    def next(self):
        if not self.bag:
            self.bag = list(self.values)
            self.rng.shuffle(self.bag)
        return self.bag.pop()


class DescriptorModel:
    def __init__(self, described):
        self.described = described
        self.families = tuple(described["families"])
        self.options = described["options"]
        self.option_ids = tuple(self.options)
        self.family_ids = tuple(family["id"] for family in self.families)
        if len(set(self.family_ids)) != len(self.family_ids):
            raise ValueError("descriptor has duplicate family ids")
        if len(set(self.option_ids)) != len(self.option_ids):
            raise ValueError("descriptor has duplicate option ids")

        self.families_by_id = {family["id"]: family for family in self.families}
        self.input_extensions = tuple(
            (extension, family["id"]) for family in self.families for extension in family["extensions"]
        )
        self.family_by_extension = {extension: family_id for extension, family_id in self.input_extensions}
        if len(self.family_by_extension) != len(self.input_extensions):
            raise ValueError("descriptor maps one input extension to multiple families")
        expected_accept = ",".join(f".{extension}" for extension in sorted(self.family_by_extension))
        if described["accept"] != expected_accept:
            raise ValueError("descriptor accept list does not match its input extensions")

        self.pairs = tuple(
            (family["id"], output["ext"]) for family in self.families for output in family["outputs"]
        )
        if len(set(self.pairs)) != len(self.pairs):
            raise ValueError("descriptor has duplicate family/output pairs")
        self.output_exts = tuple(dict.fromkeys(output_ext for _family, output_ext in self.pairs))
        self.output_labels = {}
        for family in self.families:
            for output in family["outputs"]:
                label = self.output_labels.setdefault(output["ext"], output["label"])
                if label != output["label"]:
                    raise ValueError("descriptor gives one output conflicting labels")

        for option_id, meta in self.options.items():
            if meta["type"] not in {"int", "str"}:
                raise ValueError(f"unsupported option type for {option_id}: {meta['type']}")
            if meta["type"] == "int" and (
                not isinstance(meta["minimum"], int) or not isinstance(meta["maximum"], int)
            ):
                raise ValueError(f"integer option lacks finite bounds: {option_id}")
            if meta["type"] == "str" and meta["max_length"] is not None and meta["max_length"] < 1:
                raise ValueError(f"string option has a non-positive max_length: {option_id}")

        self.pair_options = {
            pair: tuple(
                option_id
                for option_id in self.option_ids
                if self._applies_to_pair(self.options[option_id], *pair)
            )
            for pair in self.pairs
        }
        self._validate_family_option_lists()

    @staticmethod
    def _applies_to_pair(meta, family_id, output_ext):
        if meta["outputs"] is not None and output_ext not in meta["outputs"]:
            return False
        return meta["families"] is None or family_id in meta["families"]

    def _validate_family_option_lists(self):
        for family in self.families:
            expected = []
            for option_id in self.option_ids:
                meta = self.options[option_id]
                if meta["families"] is not None:
                    applies = family["id"] in meta["families"]
                else:
                    applies = meta["outputs"] is None or any(
                        output["ext"] in meta["outputs"] for output in family["outputs"]
                    )
                if applies:
                    expected.append(option_id)
            if tuple(family["options"]) != tuple(expected):
                raise ValueError(f"descriptor family option list is inconsistent for {family['id']}")

    def expected_validation(self, family_id, output_ext, form):
        values = {}
        for option_id in self.pair_options[(family_id, output_ext)]:
            meta = self.options[option_id]
            raw = form.get(option_id)
            if meta["type"] == "int":
                if raw is None or raw.strip() == "":
                    if meta["default"] is not None:
                        values[option_id] = meta["default"]
                    continue
                message = (
                    f"{meta['label']} must be a whole number between {meta['minimum']} and {meta['maximum']}."
                )
                try:
                    number = int(raw.strip())
                except ValueError:
                    return ExpectedError(message)
                if not (meta["minimum"] <= number <= meta["maximum"]):
                    return ExpectedError(message)
                values[option_id] = number
            else:
                if raw is None:
                    if meta["default"] is not None:
                        values[option_id] = meta["default"]
                    continue
                text = raw.translate(_CONTROL_CHARS).strip()
                if meta["max_length"] is not None:
                    text = text[: meta["max_length"]]
                if not text:
                    if meta["default"] is not None:
                        values[option_id] = meta["default"]
                    continue
                values[option_id] = text
        return values

    def domain(self):
        return {
            "families": {
                family["id"]: {
                    "label": family["label"],
                    "extensions": list(family["extensions"]),
                    "outputs": [output["ext"] for output in family["outputs"]],
                    "options": list(family["options"]),
                }
                for family in self.families
            },
            "input_extensions": sorted(self.family_by_extension),
            "advertised_pairs": [list(pair) for pair in self.pairs],
            "advertised_outputs": list(self.output_exts),
            "options": self.options,
        }


def normalize_extension(value):
    return value.lower().lstrip(".")


def weighted_mode(rng, weighted_modes):
    total = sum(weight for _mode, weight in weighted_modes)
    position = rng.random() * total
    for mode, weight in weighted_modes:
        position -= weight
        if position < 0:
            return mode
    return weighted_modes[-1][0]


def format_integer(rng, number):
    style = rng.randrange(6)
    if style == 0:
        return str(number)
    if style == 1:
        return f" {number} "
    if style == 2:
        return f"{number}\t"
    if style == 3:
        return f"+{number}" if number >= 0 else str(number)
    if style == 4:
        return f"{number:05d}"
    return f"  +{number} " if number >= 0 else f"  {number} "


def integer_value(rng, meta):
    mode = weighted_mode(
        rng,
        (
            ("absent", 18),
            ("blank", 10),
            ("minimum", 8),
            ("maximum", 8),
            ("valid", 34),
            ("below", 7),
            ("above", 7),
            ("huge", 3),
            ("nonnumeric", 8),
        ),
    )
    if mode == "absent":
        return None, mode
    if mode == "blank":
        return _BLANK_STRINGS[rng.randrange(len(_BLANK_STRINGS))], mode
    if mode == "nonnumeric":
        return _NONNUMERIC[rng.randrange(len(_NONNUMERIC))], mode

    minimum = meta["minimum"]
    maximum = meta["maximum"]
    if mode == "minimum":
        number = minimum
    elif mode == "maximum":
        number = maximum
    elif mode == "valid":
        number = rng.randint(minimum, maximum)
    elif mode == "below":
        number = minimum - rng.randint(1, 25)
    elif mode == "huge":
        magnitude = rng.randint(10**49, 10**99)
        number = magnitude if rng.randrange(2) else -magnitude
    else:
        number = maximum + rng.randint(1, 25)
    return format_integer(rng, number), mode


def ordinary_text(rng, length, corpus=_TEXT_CORPUS):
    if length >= len(corpus):
        repeats = length // len(corpus) + 1
        return (corpus * repeats)[:length]
    start = rng.randrange(len(corpus) - length + 1)
    return corpus[start : start + length]


def with_text_edges(text):
    chars = list(text)
    if chars[0].isspace():
        chars[0] = "A"
    if chars[-1].isspace():
        chars[-1] = "Z"
    return "".join(chars)


def string_value(rng, meta):
    mode = weighted_mode(
        rng,
        (
            ("absent", 18),
            ("blank", 10),
            ("ordinary", 38),
            ("max_length", 10),
            ("overlong", 10),
            ("unicode", 10),
            ("whitespace_wrapped", 14),
        ),
    )
    if mode == "absent":
        return None, mode
    if mode == "blank":
        return _BLANK_STRINGS[rng.randrange(len(_BLANK_STRINGS))], mode

    max_length = meta["max_length"] or 80
    if mode == "unicode":
        boundary = rng.randrange(3)
        if boundary == 0:
            length = rng.randint(1, min(40, max_length))
        elif boundary == 1:
            length = max_length
        else:
            length = max_length + rng.randint(1, 20)
        text = ordinary_text(rng, length, _UNICODE_TEXT_CORPUS)
        if boundary != 0:
            text = with_text_edges(text)
        if rng.randrange(3) == 0:
            text = f"  {text}  "
        return text, mode

    if mode == "max_length":
        length = max_length
    elif mode == "overlong":
        length = max_length + rng.randint(1, 20)
    else:
        length = rng.randint(1, min(40, max_length))
    text = ordinary_text(rng, length)
    if mode in {"max_length", "overlong"}:
        text = with_text_edges(text)
    if mode == "whitespace_wrapped":
        text = f"  {text}  "
    return text, mode


def option_value(rng, meta):
    if meta["type"] == "int":
        return integer_value(rng, meta)
    return string_value(rng, meta)


def decorate_probe(rng, value):
    style = rng.randrange(4)
    if style == 1:
        value = value.upper()
    elif style == 2:
        value = "".join(char.upper() if rng.randrange(2) else char.lower() for char in value)
    elif style == 3:
        value = value.capitalize()
    if rng.randrange(2):
        value = "." + value
    return value


def generate_case(rng, model, pair_bag, extension_bag, output_bag):
    family_id, output_ext = pair_bag.next()
    extension, _extension_family = extension_bag.next()
    extension_probe = decorate_probe(rng, extension)
    output_probe = decorate_probe(rng, output_bag.next())
    form = {}
    modes = {}
    for option_id in model.option_ids:
        raw, mode = option_value(rng, model.options[option_id])
        modes[option_id] = mode
        if raw is not None:
            form[option_id] = raw
    return extension_probe, output_probe, family_id, output_ext, form, modes


def canonical_case_bytes(case):
    extension_probe, output_probe, family_id, output_ext, form, _modes = case
    fields = [extension_probe, output_probe, family_id, output_ext]
    for option_id, raw in sorted(form.items()):
        fields.extend((option_id, raw))
    if any("\x00" in field for field in fields):
        raise ValueError("generated ordinary values must not contain NUL")
    return "\x00".join(fields).encode("utf-8")


def family_data(family):
    return {
        "id": family["id"],
        "label": family["label"],
        "extensions": sorted(family["extensions"]),
        "outputs": [output["ext"] for output in family["outputs"]],
    }


def object_family_data(family):
    return {
        "id": family.id,
        "label": family.label,
        "extensions": sorted(family.extensions),
        "outputs": list(family.outputs),
    }


def object_option_data(option):
    return {
        "id": option.id,
        "label": option.label,
        "type": option.type,
        "default": option.default,
        "minimum": option.minimum,
        "maximum": option.maximum,
        "max_length": option.max_length,
        "help": option.help,
        "outputs": sorted(option.outputs) if option.outputs else None,
        "families": sorted(option.families) if option.families else None,
    }


def expected_option_data(option_id, meta):
    return {"id": option_id, **meta}


def short(value, limit=240):
    rendered = repr(value)
    if len(rendered) > limit:
        return rendered[: limit - 3] + "..."
    return rendered


def check_case(model, case):
    extension_probe, output_probe, family_id, output_ext, form, _modes = case
    mismatches = []

    expected_family_id = model.family_by_extension[normalize_extension(extension_probe)]
    try:
        actual_family = registry.family_for_extension(extension_probe)
        actual_family_data = object_family_data(actual_family) if actual_family else None
    except Exception as exc:
        actual_family_data = f"{type(exc).__name__}: {exc}"
    expected_family_data = family_data(model.families_by_id[expected_family_id])
    if actual_family_data != expected_family_data:
        mismatches.append(
            "family_lookup "
            f"input={short(extension_probe)} expected={short(expected_family_data)} "
            f"actual={short(actual_family_data)}"
        )

    expected_output_ext = normalize_extension(output_probe)
    try:
        actual_output = registry.output_format(output_probe)
        actual_output_data = {
            "ext": actual_output.ext,
            "label": actual_output.label,
            "mimetype_present": bool(actual_output.mimetype),
        }
    except Exception as exc:
        actual_output_data = f"{type(exc).__name__}: {exc}"
    expected_output_data = {
        "ext": expected_output_ext,
        "label": model.output_labels[expected_output_ext],
        "mimetype_present": True,
    }
    if actual_output_data != expected_output_data:
        mismatches.append(
            "output_lookup "
            f"input={short(output_probe)} expected={short(expected_output_data)} "
            f"actual={short(actual_output_data)}"
        )

    expected_ids = model.pair_options[(family_id, output_ext)]
    expected_options = [
        expected_option_data(option_id, model.options[option_id]) for option_id in expected_ids
    ]
    try:
        actual_options = [
            object_option_data(option) for option in registry.options_for(family_id, output_ext)
        ]
    except Exception as exc:
        actual_options = f"{type(exc).__name__}: {exc}"
    if actual_options != expected_options:
        mismatches.append(
            "options_lookup "
            f"pair={short((family_id, output_ext))} expected={short(expected_options)} "
            f"actual={short(actual_options)}"
        )

    expected = model.expected_validation(family_id, output_ext, form)
    expected_outcome = (
        {"error": expected.message} if isinstance(expected, ExpectedError) else {"values": expected}
    )
    try:
        actual_outcome = {"values": registry.validate_options(family_id, output_ext, form)}
    except RequestValidationError as exc:
        actual_outcome = {"error": str(exc)}
    except Exception as exc:
        actual_outcome = {"exception": f"{type(exc).__name__}: {exc}"}
    if actual_outcome != expected_outcome:
        mismatches.append(
            "validation "
            f"pair={short((family_id, output_ext))} form={short(form)} "
            f"expected={short(expected_outcome)} actual={short(actual_outcome)}"
        )

    return mismatches, expected


def run_property_check(seed=DEFAULT_SEED, iterations=DEFAULT_ITERATIONS, max_seconds=DEFAULT_MAX_SECONDS):
    if iterations < 0:
        raise ValueError("iterations must be non-negative")
    if not math.isfinite(max_seconds) or max_seconds < 0:
        raise ValueError("time box seconds must be finite and non-negative")

    rng = random.Random(seed)  # noqa: S311 -- deterministic checker input, not a security use
    model = DescriptorModel(registry.describe())
    pair_bag = SeededBag(rng, model.pairs)
    extension_bag = SeededBag(rng, model.input_extensions)
    output_bag = SeededBag(rng, model.output_exts)

    started = time.monotonic()
    deadline = started + max_seconds
    completed = 0
    mismatch_cases = 0
    mismatch_events = 0
    first_mismatches = []
    distinct_inputs = set()
    digest = hashlib.sha256()
    families_seen = set()
    extensions_seen = set()
    outputs_seen = set()
    pairs_seen = set()
    generation_modes = Counter()
    validation_successes = 0
    validation_errors = 0
    applicable_option_instances = 0
    applicable_values_supplied = 0
    non_applicable_values_supplied = 0
    defaulted_option_instances = 0

    while completed < iterations:
        if completed % 128 == 0 and time.monotonic() >= deadline:
            break
        case = generate_case(rng, model, pair_bag, extension_bag, output_bag)
        key = canonical_case_bytes(case)
        digest.update(len(key).to_bytes(4, "big"))
        digest.update(key)
        distinct_inputs.add(key)

        extension_probe, output_probe, family_id, output_ext, form, modes = case
        families_seen.add(family_id)
        extensions_seen.add(normalize_extension(extension_probe))
        outputs_seen.add(normalize_extension(output_probe))
        pairs_seen.add((family_id, output_ext))
        for option_id, mode in modes.items():
            generation_modes[f"{model.options[option_id]['type']}:{mode}"] += 1

        mismatches, expected = check_case(model, case)
        if mismatches:
            mismatch_cases += 1
            mismatch_events += len(mismatches)
            if len(first_mismatches) < 10:
                first_mismatches.extend(mismatches[: 10 - len(first_mismatches)])

        expected_ids = model.pair_options[(family_id, output_ext)]
        applicable_option_instances += len(expected_ids)
        for option_id in expected_ids:
            if option_id in form:
                applicable_values_supplied += 1
            else:
                meta = model.options[option_id]
                if meta["default"] is not None:
                    defaulted_option_instances += 1
            if (
                option_id in form
                and not form[option_id].strip()
                and model.options[option_id]["default"] is not None
            ):
                defaulted_option_instances += 1
        non_applicable_values_supplied += sum(1 for option_id in form if option_id not in expected_ids)
        if isinstance(expected, ExpectedError):
            validation_errors += 1
        else:
            validation_successes += 1
        completed += 1

    elapsed = time.monotonic() - started
    reason = "completed" if completed == iterations else "time_box_exceeded"
    descriptor_json = json.dumps(model.described, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "generator_version": GENERATOR_VERSION,
        "seed": seed,
        "requested_iterations": iterations,
        "completed_iterations": completed,
        "actual_iterations": completed,
        "case_count": completed,
        "stopped_reason": reason,
        "time_box_seconds": max_seconds,
        "elapsed_seconds": round(elapsed, 6),
        "throughput_cases_per_second": round(completed / elapsed, 2) if elapsed else 0.0,
        "comparisons": completed * 4,
        "distinct_inputs": len(distinct_inputs),
        "distinct_case_count": len(distinct_inputs),
        "case_digest": digest.hexdigest(),
        "mismatch_cases": mismatch_cases,
        "mismatch_events": mismatch_events,
        "first_mismatches": first_mismatches,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "registry_file_sha256": hashlib.sha256(Path(registry.__file__).read_bytes()).hexdigest(),
        "descriptor_sha256": hashlib.sha256(descriptor_json).hexdigest(),
        "domain": model.domain(),
        "coverage": {
            "families_exercised": len(families_seen),
            "families_total": len(model.family_ids),
            "input_extensions_exercised": len(extensions_seen),
            "input_extensions_total": len(model.family_by_extension),
            "outputs_exercised": len(outputs_seen),
            "outputs_total": len(model.output_exts),
            "pairs_exercised": len(pairs_seen),
            "pairs_total": len(model.pairs),
            "validation_successes": validation_successes,
            "validation_errors": validation_errors,
            "applicable_option_instances": applicable_option_instances,
            "applicable_values_supplied": applicable_values_supplied,
            "non_applicable_values_supplied": non_applicable_values_supplied,
            "defaulted_option_instances": defaulted_option_instances,
        },
        "generation_modes": dict(sorted(generation_modes.items())),
    }


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--iterations", type=int, default=DEFAULT_ITERATIONS)
    parser.add_argument("--max-seconds", type=float, default=DEFAULT_MAX_SECONDS)
    parser.add_argument("--output", type=Path)
    return parser.parse_args()


def main():
    args = parse_args()
    result = run_property_check(args.seed, args.iterations, args.max_seconds)
    rendered = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if result["stopped_reason"] == "completed" and result["mismatch_cases"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
