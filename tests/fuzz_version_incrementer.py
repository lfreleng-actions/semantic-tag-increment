# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""
Fuzz harness for the version incrementer.

Contract checked, from ``VersionIncrementer`` and the README:

- ``determine_increment_type`` maps a case-insensitive, whitespace
  padded increment name or alias to its ``IncrementType`` and
  otherwise raises ``ValueError``, "If increment type is not
  recognized".
- ``increment`` returns a valid semantic version that keeps the input
  prefix and, "Default behavior: Build metadata gets stripped during
  increments", keeps the input metadata only with
  ``preserve_metadata``.
- With conflict checking, the result does not collide with an
  existing tag, compared as the incrementer documents: one leading
  v/V and any build metadata dropped, case folded with ``lower()``.
- MAJOR, MINOR and PATCH give the next release ("1.2.3 -> 2.0.0",
  "-> 1.3.0", "-> 1.2.4") when it is free, and otherwise a free
  release of the same major (and minor) above the input.
- PRERELEASE and DEV on a release give ``<core with patch + 1>-<type>.1``
  ("1.2.3 -> 1.2.4-dev.1"), counting up past tagged counters. Switching
  pre-release type (alpha -> beta -> rc) gives ``<same core>-<type>.N``,
  the first free counter. The type is current, so no switch, when all
  of its identifiers lead the pre-release (rc-x.2 in 1.2.4-rc-x.2.1).
  Otherwise the result has higher precedence, and a current type still
  leads it. The rightmost identifier after the type that ends in
  digits goes up by one, or ``.1`` is appended when there is none
  (rc-x.2.beta -> rc-x.2.beta.1); a free result is exactly that. With
  a type, a taken result restarts on the next patch with the whole
  type (rc-x.2.5 -> 1.2.5-rc-x.2.1).

The CLI only passes a pre-release type of dot-separated identifiers of
[0-9A-Za-z-], so the harness passes no other type.

Not checked:

- An alphanumeric identifier whose trailing number gains a digit
  (``1.2.3-alpha9`` -> ``1.2.3-alpha10``) sorts lower under semver.org
  section 11. Which identifier to emit is a product decision, so the
  harness accepts exactly that change, and only to the rightmost
  identifier ending in digits, in place of higher precedence.
- The counter searches give up after ``MAX_PATCH_ATTEMPTS`` and
  ``MAX_PRERELEASE_ATTEMPTS``; reaching them takes hundreds of tags and
  cannot finish within the time limit. The harness passes at most
  ``MAX_TAGS`` existing tags, fewer than either bound, so a result is
  always found.
- ``increment`` can lengthen a version past ``MAX_VERSION_LENGTH``
  (``1.2.3-`` + 993 ``a`` + ``9`` gives a 1001-character result), which
  ``parse`` then refuses. Whether to refuse or allow that is a product
  decision, so a result over the limit must only be a semantic version
  by the grammar, read independently.

Input layout: the bytes decode as UTF-8 with ``surrogateescape`` and
split on NUL into the version, the increment name, the pre-release
type (empty for none), a flag field whose odd length turns on
``preserve_metadata``, and the existing tags.

Run from the repository root:
``python tests/fuzz_version_incrementer.py [libFuzzer options] [paths]``.
"""

import sys
from dataclasses import dataclass
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _path in (_HERE.parent / "src", _HERE):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from fuzz_version_parser import (  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]
    fields,
    fuzz,
    precedence_key,
    read_version,
)

from semantic_tag_increment.incrementer import (  # noqa: E402
    IncrementType,
    VersionIncrementer,
)
from semantic_tag_increment.parser import (  # noqa: E402
    MAX_VERSION_LENGTH,
    SemanticVersion,
)

MAX_TAGS = 64

_DIGITS = "0123456789"
_IDENTIFIER_CHARS = frozenset(
    _DIGITS + "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-"
)
_INCREMENT_NAMES = {
    "major": IncrementType.MAJOR,
    "minor": IncrementType.MINOR,
    "patch": IncrementType.PATCH,
    "prerelease": IncrementType.PRERELEASE,
    "dev": IncrementType.DEV,
    "pre": IncrementType.PRERELEASE,
    "prerel": IncrementType.PRERELEASE,
}
_TYPES = list(IncrementType)

SEEDS: list[bytes] = [
    b"1.2.3\x00patch\x00\x00\x00",
    b"v1.2.3+b\x00prerelease\x00\x00\x00",
    b"v1.2.3+b\x00prerelease\x00alpha\x00k\x00v1.2.4-ALPHA.1+x",
    b"1.2.3-rc.1+b\x00prerelease\x00\x00\x001.2.3-rc.2",
    b"v1.2.3-alpha.4\x00prerelease\x00beta\x00\x00v1.2.3-beta.1\x001.2.3-BETA.2",
    b"1.2.3\x00prerelease\x00a..b\x00\x00",
    b"1.2.3-alpha9\x00prerelease\x00\x00\x00",
    b"1.2.3-alpha9.x\x00prerelease\x00\x00\x00",
    b"1.2.3-alpha9.x1\x00prerelease\x00\x00\x00",
    b"1.2.3-alpha.beta\x00dev\x00ALPHA\x00\x00",
    b"1.2.3-9.x\x00pre\x00\x00\x001.2.3-10.x",
    b"1.2.3+m\x00major\x00\x00k\x002.0.0\x00v2.0.1",
    b"1.2.3\x00 MINOR \x00\x00\x001.3.0\x00V1.3.1+z",
    b"1.2.3\x00PATCH\x00rc\x00\x001.2.4\x001.2.5-x\x00\xff",
    b"1.2.3\x00bogus\x00\x00\x00",
    b"1.0.0-rc.1\x00prerel\x00RC\x00\x00",
    b"1.2.4-rc-x.2.1\x00prerelease\x00rc-x.2\x00\x00",
    b"1.2.4-rc-x.2.5\x00prerelease\x00RC-X.2\x00\x001.2.4-rc-x.2.6",
    b"1.2.4-rc-x.1.5\x00prerelease\x00rc-x.2\x00\x00",
    b"1.2.4-rc-x.2\x00prerelease\x00rc-x.2\x00\x00",
    b"1.2.4-rc-x.2.beta\x00prerelease\x00rc-x.2\x00\x00",
    b"1.0.0-" + b"a" * 990 + b".9\x00dev\x00\x00\x00",
    b"1.2.3-" + b"a" * 993 + b"9\x00prerelease\x00\x00\x00",
]


@dataclass(frozen=True)
class IncrementCase:
    """One call of ``increment``, as the fuzz input describes it."""

    version: SemanticVersion
    increment_type: IncrementType
    prerelease_type: str | None
    preserve_metadata: bool
    existing_tags: tuple[str, ...]


def _require(condition: bool, message: str) -> None:
    """Raise when an oracle's condition does not hold."""
    if not condition:
        raise AssertionError(message)


def _normalize(tag: str) -> str:
    """Tag as conflict checking compares it."""
    if tag[:1] in ("v", "V"):
        tag = tag[1:]
    return tag.partition("+")[0].lower()


def _render(prefix: str, core: str, metadata: str | None) -> str:
    return prefix + core + (f"+{metadata}" if metadata else "")


def prerelease_type_allowed(text: str) -> bool:
    """The CLI's precondition: dot-separated identifiers of [0-9A-Za-z-]."""
    return all(
        part and set(part) <= _IDENTIFIER_CHARS for part in text.split(".")
    )


def check_increment_type(text: str, outcome: IncrementType | Exception) -> None:
    """Check what ``determine_increment_type(text)`` returned or raised."""
    expected = _INCREMENT_NAMES.get(text.lower().strip())
    if expected is None:
        _require(
            isinstance(outcome, ValueError),
            f"determine_increment_type({text!r}) gave {outcome!r}",
        )
        return
    _require(
        outcome is expected,
        f"determine_increment_type({text!r}) gave {outcome!r}",
    )


def _counter(prerelease: str | None, kind: str) -> int | None:
    """N when ``prerelease`` is ``<kind>.N`` with N a canonical number."""
    if prerelease is None or not prerelease.startswith(kind + "."):
        return None
    number = prerelease[len(kind) + 1 :]
    if not number or not set(number) <= set(_DIGITS) or number[0] == "0":
        return None
    return int(number)


def _split_number(identifier: str) -> tuple[str, str]:
    stem = identifier.rstrip(_DIGITS)
    return stem, identifier[len(stem) :]


def widened_counter(old: str, new: str) -> bool:
    """
    True when ``new`` differs from ``old`` only in the counter the
    incrementer advances, the rightmost identifier ending in digits,
    and that identifier is alphanumeric and its trailing number went up
    by one and gained a digit, spelled in canonical decimal as the
    incrementer writes it.
    """
    old_ids, new_ids = old.split("."), new.split(".")
    if len(old_ids) != len(new_ids):
        return False
    pairs = zip(old_ids, new_ids, strict=True)
    changed = [i for i, (a, b) in enumerate(pairs) if a != b]
    counters = [i for i, part in enumerate(old_ids) if part[-1:] in _DIGITS]
    if not counters or changed != counters[-1:]:
        return False
    (old_stem, old_number), (new_stem, new_number) = (
        _split_number(old_ids[changed[0]]),
        _split_number(new_ids[changed[0]]),
    )
    return (
        old_stem == new_stem != ""
        and old_number != ""
        and new_number == str(int(old_number) + 1)
        and len(new_number) > len(old_number)
    )


def bumped_suffix(prerelease: str, type_length: int) -> str:
    """
    ``prerelease`` with its counter advanced: the rightmost identifier
    after the first ``type_length`` that ends in digits goes up by one,
    and ``.1`` is appended when no such identifier exists.
    """
    identifiers = prerelease.split(".")
    for index in reversed(range(type_length, len(identifiers))):
        stem, number = _split_number(identifiers[index])
        if number:
            identifiers[index] = stem + str(int(number) + 1)
            return ".".join(identifiers)
    return prerelease + ".1"


def has_type(prerelease: str, kind: str) -> bool:
    """True when every identifier of ``kind`` leads ``prerelease``."""
    wanted = kind.lower().split(".")
    return prerelease.lower().split(".")[: len(wanted)] == wanted


def _kept_metadata(case: IncrementCase) -> str | None:
    """Metadata the result carries: the input's, if preserved."""
    return case.version.metadata if case.preserve_metadata else None


def _check_release(
    case: IncrementCase, result: SemanticVersion, core: tuple[int, int, int]
) -> None:
    """MAJOR, MINOR, PATCH: the next release, else a free one above it."""
    taken = {_normalize(tag) for tag in case.existing_tags}
    wanted = ".".join(str(n) for n in core)
    if wanted not in taken:
        expected = _render(case.version.prefix, wanted, _kept_metadata(case))
        _require(str(result) == expected, f"{result!s} is not {expected}")
        return
    _require(
        result.core_version()[:2] == core[:2]
        and result.prerelease is None
        and result.core_version() > core,
        f"{result!s} does not move past the tagged {wanted}",
    )


def _check_counted(
    case: IncrementCase,
    result: SemanticVersion,
    core: tuple[int, int, int],
    kind: str,
) -> None:
    """``<core>-<kind>.N`` with N the first counter no tag claims."""
    taken = {_normalize(tag) for tag in case.existing_tags}
    stem = ".".join(str(n) for n in core) + f"-{kind}."
    counter = _counter(result.prerelease, kind)
    _require(
        result.core_version() == core
        and counter is not None
        and all(f"{stem}{n}".lower() in taken for n in range(1, counter or 1)),
        f"{result!s} is not the first free {stem}N",
    )


def _check_prerelease(case: IncrementCase, result: SemanticVersion) -> None:
    """PRERELEASE and DEV: first pre-release, type switch, or a bump."""
    version, kind = case.version, case.prerelease_type
    major, minor, patch = version.core_version()
    if version.prerelease is None:
        core = (major, minor, patch + 1)
        _check_counted(case, result, core, kind or "dev")
        return
    if kind and not has_type(version.prerelease, kind):
        _check_counted(case, result, (major, minor, patch), kind)
        return
    _require(
        not kind
        or (
            result.prerelease is not None and has_type(result.prerelease, kind)
        ),
        f"{result!s} drops the pre-release type {kind}",
    )
    _require(
        precedence_key(result) > precedence_key(version)
        or (
            result.core_version() == version.core_version()
            and result.prerelease is not None
            and widened_counter(version.prerelease, result.prerelease)
        ),
        f"{result!s} does not follow {version!s}",
    )
    type_length = len(kind.split(".")) if kind else 0
    _check_bump(case, result, version.prerelease, type_length)


def _check_bump(
    case: IncrementCase,
    result: SemanticVersion,
    prerelease: str,
    type_length: int,
) -> None:
    """
    An existing pre-release whose type stays: the counter after the
    type advances, else ``.1`` is appended. When that tag is taken and
    a type was requested, numbering restarts on the next patch with the
    whole type.
    """
    version = case.version
    major, minor, patch = version.core_version()
    core = f"{major}.{minor}.{patch}"
    bumped = f"{core}-{bumped_suffix(prerelease, type_length)}"
    taken = {_normalize(tag) for tag in case.existing_tags}
    if bumped.lower() not in taken:
        expected = _render(version.prefix, bumped, _kept_metadata(case))
        _require(str(result) == expected, f"{result!s} is not {expected}")
        return
    if type_length:
        kind = ".".join(prerelease.split(".")[:type_length])
        _check_counted(case, result, (major, minor, patch + 1), kind)


def check_shape(case: IncrementCase, result: SemanticVersion) -> None:
    """The version each increment type documents."""
    major, minor, patch = case.version.core_version()
    if case.increment_type is IncrementType.MAJOR:
        _check_release(case, result, (major + 1, 0, 0))
    elif case.increment_type is IncrementType.MINOR:
        _check_release(case, result, (major, minor + 1, 0))
    elif case.increment_type is IncrementType.PATCH:
        _check_release(case, result, (major, minor, patch + 1))
    else:
        _check_prerelease(case, result)


def check_result(case: IncrementCase, result: SemanticVersion) -> None:
    """Every documented property of one ``increment`` result."""
    rendered = str(result)
    _require(
        read_version(rendered) == fields(result),
        f"{rendered!r} is not a valid semantic version",
    )
    if len(rendered) <= MAX_VERSION_LENGTH:
        _require(
            SemanticVersion.is_valid(rendered)
            and str(SemanticVersion.parse(rendered)) == rendered,
            f"{rendered!r} does not parse back",
        )
    _require(
        result.prefix == case.version.prefix,
        f"{rendered!r} lost the prefix {case.version.prefix!r}",
    )
    metadata = _kept_metadata(case)
    _require(
        result.metadata == metadata,
        f"{rendered!r} has metadata {result.metadata!r}, not {metadata!r}",
    )
    taken = {_normalize(tag) for tag in case.existing_tags}
    _require(
        _normalize(rendered) not in taken,
        f"{rendered!r} collides with an existing tag",
    )
    check_shape(case, result)


def _resolve_type(text: str) -> IncrementType:
    """Check ``determine_increment_type``; pick a type when it refuses."""
    try:
        increment_type = VersionIncrementer.determine_increment_type(text)
    except ValueError as error:
        check_increment_type(text, error)
        return _TYPES[len(text) % len(_TYPES)]
    check_increment_type(text, increment_type)
    return increment_type


def parse_case(data: bytes) -> IncrementCase | None:
    """Read the fuzz input; None when it holds no valid version."""
    fields = data.decode("utf-8", "surrogateescape").split("\x00")
    fields += [""] * (4 - len(fields))
    version_text, increment_text, kind, flags = fields[:4]
    increment_type = _resolve_type(increment_text)
    if not SemanticVersion.is_valid(version_text):
        return None
    return IncrementCase(
        version=SemanticVersion.parse(version_text),
        increment_type=increment_type,
        prerelease_type=kind if prerelease_type_allowed(kind) else None,
        preserve_metadata=len(flags) % 2 == 1,
        existing_tags=tuple(fields[4 : 4 + MAX_TAGS]),
    )


def check_input(data: bytes) -> None:
    """Fuzz entry point: one increment, checked against the contract."""
    case = parse_case(data)
    if case is None:
        return
    incrementer = VersionIncrementer(
        set(case.existing_tags), preserve_metadata=case.preserve_metadata
    )
    result = incrementer.increment(
        case.version, case.increment_type, case.prerelease_type
    )
    check_result(case, result)


def main() -> None:
    """Fuzz ``check_input`` under Atheris, seeded from ``SEEDS``."""
    import atheris  # type: ignore[import-not-found,import-untyped,unused-ignore]  # pyright: ignore[reportMissingModuleSource]

    fuzz(atheris, check_input, SEEDS)


if __name__ == "__main__":
    main()
