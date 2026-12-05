# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""
Fuzz harness for the semantic version parser.

Contract checked, from ``SemanticVersion.parse`` and the semver.org
2.0.0 specification the parser module cites:

- ``parse`` "Raises: ValueError: If the version string is not a valid
  semantic version": ``ParseError`` (a ``ValueError``) for a malformed
  string, plain ``ValueError`` for an empty one, and ``SecurityError``
  for one longer than ``MAX_VERSION_LENGTH`` characters.
- A string that is a semantic version once surrounding whitespace is
  stripped parses to exactly the fields an independent reader takes
  from it, ``str()`` gives back the stripped string, and parsing that
  string reproduces every field.
- ``is_valid`` is True exactly when ``parse`` returns.
- ``compare_precedence`` and the rich comparisons follow semver.org
  section 11, ignoring the prefix and build metadata, and versions
  that compare equal hash equally.

Not checked: semver.org forbids leading zeros in numeric pre-release
identifiers (``1.0.0-01``), which the parser accepts. The reader here
accepts them too, so the harness does not report that.

Input layout: the bytes decode as UTF-8 with ``surrogateescape``, so
invalid bytes reach the parser as lone surrogates, and split on NUL
into at most three version strings, the last taking the remainder.

Run from the repository root:
``python tests/fuzz_version_parser.py [libFuzzer options] [paths]``.
"""

import atexit
import logging
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from semantic_tag_increment.exceptions import (  # noqa: E402
    ParseError,
    SecurityError,
    SemanticVersionError,
)
from semantic_tag_increment.parser import (  # noqa: E402
    MAX_VERSION_LENGTH,
    SemanticVersion,
)

_DIGITS = frozenset("0123456789")
_IDENTIFIER_CHARS = _DIGITS | frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-"
)

# A pre-release identifier sorts as (kind, number, text): numeric
# identifiers are kind 0 and alphanumeric ones kind 1.
Identifier = tuple[int, int, str]
PrecedenceKey = tuple[int, int, int, tuple[int, tuple[Identifier, ...]]]

SEEDS: list[bytes] = [
    b"1.0.0",
    b"v1.2.3-alpha.1+build.5",
    b"  V0.0.0-0.a-b.--+x.y-z  ",
    b"1.0.0\n",
    b"1.0.0-01",
    b"01.0.0",
    b"1.0",
    b"1.0.0.0",
    b"1.0.0-",
    b"1.0.0+",
    b"1.0.0-a..b",
    b"1.0.0+a+b",
    b"vv1.0.0",
    b"",
    b"   ",
    b"\xff1.0.0",
    b"1.0.0-\xc3\xa9",
    b"\xd9\xa1.0.0",
    b"1.0.0\x00v1.0.0+x\x001.0.0-rc.1",
    b"1.0.0-rc.1+a\x00v1.0.0-rc.1\x001.0.0-01",
    b"1.0.0-alpha\x001.0.0-alpha.1\x001.0.0-alpha.beta",
    b"1.0.0-beta.2\x001.0.0-beta.11\x001.0.0-rc.1",
    b"1.0.0-1\x001.0.0-alpha\x001.0.0-1.a",
    b"1.0." + b"9" * 996,
    b"1" * 1001,
    b"1.0.0" + b" " * 996,
]


@dataclass(frozen=True)
class Reading:
    """Fields of a semantic version, read without the parser."""

    prefix: str
    major: int
    minor: int
    patch: int
    prerelease: str | None
    metadata: str | None


def _require(condition: bool, message: str) -> None:
    """Raise when an oracle's condition does not hold."""
    if not condition:
        raise AssertionError(message)


def _identifiers_ok(text: str) -> bool:
    """Dot-separated, non-empty identifiers of [0-9A-Za-z-]."""
    return all(
        part and set(part) <= _IDENTIFIER_CHARS for part in text.split(".")
    )


def _core_number(text: str) -> int | None:
    """A core number: ASCII digits, no leading zero but for 0 itself."""
    if not text or not set(text) <= _DIGITS:
        return None
    if len(text) > 1 and text[0] == "0":
        return None
    return int(text)


def read_version(text: str) -> Reading | None:
    """Read a semantic version per semver.org, or None if it is not one."""
    body = text.strip()
    prefix = body[:1] if body[:1] in ("v", "V") else ""
    body, plus, metadata = body[len(prefix) :].partition("+")
    core, dash, prerelease = body.partition("-")
    if plus and not _identifiers_ok(metadata):
        return None
    if dash and not _identifiers_ok(prerelease):
        return None
    numbers: list[int] = []
    for part in core.split("."):
        number = _core_number(part)
        if number is None:
            return None
        numbers.append(number)
    if len(numbers) != 3:
        return None
    return Reading(
        prefix=prefix,
        major=numbers[0],
        minor=numbers[1],
        patch=numbers[2],
        prerelease=prerelease if dash else None,
        metadata=metadata if plus else None,
    )


def expected_outcome(text: str) -> Reading | type[Exception]:
    """The documented outcome of ``parse(text)``."""
    if not text:
        return ValueError
    if len(text) > MAX_VERSION_LENGTH:
        return SecurityError
    reading = read_version(text)
    return ParseError if reading is None else reading


def fields(version: SemanticVersion) -> Reading:
    """Every field of a parsed version, compared as a whole."""
    return Reading(
        prefix=version.prefix,
        major=version.major,
        minor=version.minor,
        patch=version.patch,
        prerelease=version.prerelease,
        metadata=version.metadata,
    )


def check_outcome(text: str, outcome: SemanticVersion | Exception) -> None:
    """Check what ``parse(text)`` returned or raised."""
    expected = expected_outcome(text)
    if isinstance(outcome, Exception):
        _require(
            isinstance(expected, type) and isinstance(outcome, expected),
            f"parse({text!r}) raised {outcome!r}, expected {expected!r}",
        )
        return
    _require(
        fields(outcome) == expected,
        f"parse({text!r}) gave {fields(outcome)}, expected {expected!r}",
    )
    rendered = str(outcome)
    _require(
        rendered == text.strip(),
        f"str(parse({text!r})) is {rendered!r}",
    )
    again = SemanticVersion.parse(rendered)
    _require(
        fields(again) == fields(outcome) and str(again) == rendered,
        f"parse({rendered!r}) does not reproduce {fields(outcome)}",
    )


def check_validity(text: str, valid: bool) -> None:
    """``is_valid(text)`` is True exactly when ``parse(text)`` returns."""
    expected = isinstance(expected_outcome(text), Reading)
    _require(
        valid is expected,
        f"is_valid({text!r}) is {valid}, expected {expected}",
    )


def _identifier_key(identifier: str) -> Identifier:
    """Sort key of one pre-release identifier, semver.org 11.4."""
    if set(identifier) <= _DIGITS:
        return (0, int(identifier), "")
    return (1, 0, identifier)


def precedence_key(version: SemanticVersion) -> PrecedenceKey:
    """Total order of semver.org section 11, without prefix or metadata."""
    if version.prerelease is None:
        release: tuple[int, tuple[Identifier, ...]] = (1, ())
    else:
        release = (
            0,
            tuple(_identifier_key(i) for i in version.prerelease.split(".")),
        )
    return (version.major, version.minor, version.patch, release)


def _sign(left: PrecedenceKey, right: PrecedenceKey) -> int:
    return (left > right) - (left < right)


def check_order(left: SemanticVersion, right: SemanticVersion) -> None:
    """Check precedence, the rich comparisons and hashing of two versions."""
    expected = _sign(precedence_key(left), precedence_key(right))
    pair = f"{left!s} vs {right!s}"
    _require(
        left.compare_precedence(right) == expected,
        f"compare_precedence {pair} is not {expected}",
    )
    _require(
        right.compare_precedence(left) == -expected,
        f"compare_precedence is not antisymmetric for {pair}",
    )
    observed = (
        left == right,
        left < right,
        left <= right,
        left > right,
        left >= right,
    )
    wanted = (
        expected == 0,
        expected < 0,
        expected <= 0,
        expected > 0,
        expected >= 0,
    )
    _require(observed == wanted, f"comparisons {pair} are {observed}")
    if expected == 0:
        _require(hash(left) == hash(right), f"equal {pair} hash differently")


def check_text(text: str) -> SemanticVersion | None:
    """Run one string through ``parse`` and ``is_valid``."""
    check_validity(text, SemanticVersion.is_valid(text))
    try:
        version = SemanticVersion.parse(text)
    except (ValueError, SemanticVersionError) as error:
        check_outcome(text, error)
        return None
    check_outcome(text, version)
    return version


def check_input(data: bytes) -> None:
    """Fuzz entry point: parse up to three versions and order them."""
    text = data.decode("utf-8", "surrogateescape")
    versions: list[SemanticVersion] = []
    for part in text.split("\x00", 2):
        version = check_text(part)
        if version is not None:
            versions.append(version)
    for index, left in enumerate(versions):
        for right in versions[index:]:
            check_order(left, right)


class Fuzzer(Protocol):
    """The part of the Atheris API the harnesses call."""

    def instrument_all(self) -> None: ...

    def Setup(  # noqa: N802
        self, args: list[str], test_one_input: Callable[[bytes], None]
    ) -> list[str]: ...

    def Fuzz(self) -> None: ...  # noqa: N802


def write_seeds(seeds: list[bytes]) -> str:
    """Write seeds to a temporary directory, removed at exit."""
    directory = tempfile.mkdtemp(prefix="fuzz-seeds-")
    _ = atexit.register(shutil.rmtree, directory, True)
    for index, seed in enumerate(seeds):
        _ = (Path(directory) / f"seed-{index:03d}").write_bytes(seed)
    return directory


def fuzz(
    module: object, test_one_input: Callable[[bytes], None], seeds: list[bytes]
) -> None:
    """
    Fuzz ``test_one_input`` with the Atheris ``module``.

    Unless an argument names an existing file, the seeds go in a
    temporary directory appended after any directories given.
    """
    fuzzer = cast("Fuzzer", module)
    logging.disable(logging.CRITICAL)
    argv = list(sys.argv)
    if not any(Path(arg).is_file() for arg in argv[1:]):
        argv.append(write_seeds(seeds))
    fuzzer.instrument_all()
    _ = fuzzer.Setup(argv, test_one_input)
    fuzzer.Fuzz()


def main() -> None:
    """Fuzz ``check_input`` under Atheris, seeded from ``SEEDS``."""
    import atheris  # type: ignore[import-not-found,import-untyped,unused-ignore]  # pyright: ignore[reportMissingModuleSource]

    fuzz(atheris, check_input, SEEDS)


if __name__ == "__main__":
    main()
