# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""
Replay the fuzz harness seeds and show each oracle can fail.

The harnesses under ``tests/fuzz_*.py`` run under Atheris in the
organisation's fuzzing job. Here every seed goes through the same
check without Atheris, and each oracle meets a deliberately wrong
result that it has to reject.
"""

import logging
import subprocess
from collections.abc import Iterator
from pathlib import Path

import fuzz_version_incrementer as incrementer_harness  # pyright: ignore[reportImplicitRelativeImport]
import fuzz_version_parser as parser_harness  # pyright: ignore[reportImplicitRelativeImport]
import pytest
from fuzz_version_incrementer import (  # pyright: ignore[reportImplicitRelativeImport]
    IncrementCase,
)
from typing_extensions import override

from semantic_tag_increment.exceptions import ParseError, SecurityError
from semantic_tag_increment.incrementer import IncrementType
from semantic_tag_increment.parser import SemanticVersion

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _quiet_logging() -> Iterator[None]:
    """Silence the parser's error logging, as the harnesses do."""
    logging.disable(logging.CRITICAL)
    yield
    logging.disable(logging.NOTSET)


def _v(text: str) -> SemanticVersion:
    return SemanticVersion.parse(text)


@pytest.mark.parametrize("seed", parser_harness.SEEDS)
def test_parser_seed(seed: bytes) -> None:
    """Every parser seed holds the parser's contract."""
    parser_harness.check_input(seed)


@pytest.mark.parametrize("seed", incrementer_harness.SEEDS)
def test_incrementer_seed(seed: bytes) -> None:
    """Every incrementer seed holds the incrementer's contract."""
    incrementer_harness.check_input(seed)


def test_seed_reaches_length_limit() -> None:
    """The longest parser seed is past MAX_VERSION_LENGTH."""
    assert max(len(seed) for seed in parser_harness.SEEDS) > 1000


@pytest.mark.parametrize(
    ("text", "outcome"),
    [
        ("1.0.1", _v("1.0.0")),
        ("v1.0.0", _v("1.0.0")),
        ("1.0.0+a", _v("1.0.0")),
        ("1.0.0-a.b", _v("1.0.0-a")),
        ("1.0.0", ParseError("wrong")),
        ("1.0.0-01x.", _v("1.0.0")),
        ("1" * 1001, ParseError("wrong")),
        ("1.0", SecurityError("wrong")),
        ("", SecurityError("wrong")),
    ],
)
def test_check_outcome_rejects(
    text: str, outcome: SemanticVersion | Exception
) -> None:
    """A wrong parse result or a wrong exception fails the oracle."""
    with pytest.raises(AssertionError):
        parser_harness.check_outcome(text, outcome)


@pytest.mark.parametrize(
    ("text", "valid"), [("1.0.0", False), ("1.0", True), ("1" * 1001, True)]
)
def test_check_validity_rejects(text: str, valid: bool) -> None:
    """A wrong ``is_valid`` verdict fails the oracle."""
    with pytest.raises(AssertionError):
        parser_harness.check_validity(text, valid)


class _Reversed(SemanticVersion):
    """Precedence turned upside down."""

    @override
    def compare_precedence(self, other: SemanticVersion) -> int:
        return -super().compare_precedence(other)


class _Lexical(SemanticVersion):
    """Pre-release identifiers compared as text only."""

    @override
    def compare_precedence(self, other: SemanticVersion) -> int:
        left, right = self.prerelease or "~", other.prerelease or "~"
        return (left > right) - (left < right)


class _FieldHash(SemanticVersion):
    """The dataclass hash over every field, prefix and metadata included."""

    @override
    def __hash__(self) -> int:
        return hash((self.prefix, self.major, self.metadata, self.prerelease))


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (_Reversed(1, 0, 0), _Reversed(1, 0, 1)),
        (_Lexical(1, 0, 0, "2"), _Lexical(1, 0, 0, "10")),
        (_Lexical(1, 0, 0, "9"), _Lexical(1, 0, 0, "8a")),
        (_FieldHash(1, 0, 0, prefix="v"), _FieldHash(1, 0, 0, metadata="x")),
    ],
)
def test_check_order_rejects(
    left: SemanticVersion, right: SemanticVersion
) -> None:
    """Wrong precedence or an inconsistent hash fails the oracle."""
    with pytest.raises(AssertionError):
        parser_harness.check_order(left, right)


@pytest.mark.parametrize(
    ("text", "outcome"),
    [
        ("major", IncrementType.MINOR),
        (" Pre ", IncrementType.DEV),
        ("bogus", IncrementType.MAJOR),
        ("major", ValueError("wrong")),
    ],
)
def test_check_increment_type_rejects(
    text: str, outcome: IncrementType | Exception
) -> None:
    """A wrong increment type or a wrong refusal fails the oracle."""
    with pytest.raises(AssertionError):
        incrementer_harness.check_increment_type(text, outcome)


def _case(
    version: str,
    increment_type: IncrementType,
    prerelease_type: str | None = None,
    preserve_metadata: bool = False,
    tags: tuple[str, ...] = (),
) -> IncrementCase:
    return IncrementCase(
        version=_v(version),
        increment_type=increment_type,
        prerelease_type=prerelease_type,
        preserve_metadata=preserve_metadata,
        existing_tags=tags,
    )


MAJOR, MINOR, PATCH = (
    IncrementType.MAJOR,
    IncrementType.MINOR,
    IncrementType.PATCH,
)
PRE = IncrementType.PRERELEASE


@pytest.mark.parametrize(
    ("case", "result"),
    [
        # Not a valid semantic version
        (_case("1.2.3", PRE, "a..b"), SemanticVersion(1, 2, 4, "a..b.1")),
        (
            _case("1.2.3-" + "a" * 993 + "9", PRE),
            SemanticVersion(1, 2, 3, "a" * 993 + "9..1"),
        ),
        # Prefix lost
        (_case("v1.2.3", PATCH), _v("1.2.4")),
        # Metadata kept although not preserved, and dropped although kept
        (_case("1.2.3+b", PRE), _v("1.2.4-dev.1+b")),
        (_case("1.2.3+b", MAJOR, preserve_metadata=True), _v("2.0.0")),
        # Collides with an existing tag
        (
            _case("1.2.3-alpha.1", PRE, "beta", tags=("v1.2.3-beta.1",)),
            _v("1.2.3-beta.1"),
        ),
        # Not the documented next release
        (_case("1.2.3", MAJOR), _v("2.0.1")),
        (_case("1.2.3", MINOR), _v("1.3.1")),
        (_case("1.2.3", PATCH), _v("1.2.5")),
        (_case("1.2.3", MAJOR, tags=("2.0.0",)), _v("2.1.1")),
        (_case("1.2.3", PATCH, tags=("1.2.4",)), _v("1.2.4-dev.1")),
        # Not the first free pre-release counter
        (_case("1.2.3", PRE), _v("1.2.4-dev.2")),
        (_case("1.2.3", PRE, "rc"), _v("1.2.4-dev.1")),
        (_case("1.2.3", PRE), _v("1.2.3-dev.1")),
        (_case("1.2.3-alpha.1", PRE, "beta"), _v("1.2.4-beta.1")),
        (
            _case("1.2.3-alpha.1", PRE, "beta", tags=("1.2.3-beta.1",)),
            _v("1.2.3-beta.3"),
        ),
        # A bump that does not raise precedence
        (_case("1.2.3-rc.2", PRE), _v("1.2.3-rc.1")),
        (_case("1.2.3-alpha9", PRE), _v("1.2.3-alpha8")),
        (_case("1.2.3-alpha9", PRE), _v("1.2.3-alpha11")),
        (_case("1.2.3-alpha9.x9", PRE), _v("1.2.3-alpha10.x10")),
        (_case("1.2.3-alpha9", PRE), _v("1.2.3-alpha0010")),
        (_case("1.2.3-alpha09", PRE), _v("1.2.3-alpha010")),
        (_case("1.2.3-alpha9.x1", PRE), _v("1.2.3-alpha10.x1")),
        (_case("1.2.3-alpha9.9", PRE), _v("1.2.3-alpha10.9")),
        # A dotted type already current, taken for a switch
        (_case("1.2.4-rc-x.2.1", PRE, "rc-x.2"), _v("1.2.4-rc-x.2.1")),
        (_case("1.2.4-rc-x.2.5", PRE, "rc-x.2"), _v("1.2.4-rc-x.2.1")),
        # A current dotted type dropped from the result
        (
            _case("1.2.4-rc-x.2.5", PRE, "rc-x.2", tags=("1.2.4-rc-x.2.6",)),
            _v("1.2.5-rc-x.1"),
        ),
        (_case("1.2.4-rc-x.2", PRE, "rc-x.2"), _v("1.2.4-rc-x.3")),
        # A higher result that is not the documented counter bump
        (_case("1.2.4-rc-x.2.beta", PRE, "rc-x.2"), _v("1.2.4-rc-x.2.gamma")),
        (_case("1.2.4-rc-x.2.5", PRE, "rc-x.2"), _v("1.2.4-rc-x.2.7")),
        (_case("1.2.3-rc.2", PRE), _v("1.2.3-rc.4")),
        (_case("1.2.3-alpha.1.beta", PRE), _v("1.2.3-alpha.1.beta.1")),
        (
            _case("1.2.4-rc-x.2.5", PRE, "rc-x.2", tags=("1.2.4-rc-x.2.6",)),
            _v("1.2.4-rc-x.2.7"),
        ),
    ],
)
def test_check_result_rejects(
    case: IncrementCase, result: SemanticVersion
) -> None:
    """Each wrong increment result fails the oracle."""
    with pytest.raises(AssertionError):
        incrementer_harness.check_result(case, result)


def test_widened_counter_is_narrow() -> None:
    """The alpha9 -> alpha10 exemption covers that change and no other."""
    assert incrementer_harness.widened_counter("alpha9", "alpha10")
    assert incrementer_harness.widened_counter("rc.b99", "rc.b100")
    assert not incrementer_harness.widened_counter("9", "10")
    assert not incrementer_harness.widened_counter("alpha9", "beta10")
    assert not incrementer_harness.widened_counter("alpha9", "alpha11")
    assert not incrementer_harness.widened_counter("alpha09", "alpha10")
    assert not incrementer_harness.widened_counter("alpha9", "alpha0010")
    assert not incrementer_harness.widened_counter("alpha09", "alpha010")
    assert not incrementer_harness.widened_counter("a9.b9", "a10.b10")
    assert incrementer_harness.widened_counter("alpha9.x", "alpha10.x")
    assert incrementer_harness.widened_counter("alpha9.x9", "alpha9.x10")
    assert not incrementer_harness.widened_counter("alpha9.x1", "alpha10.x1")
    assert not incrementer_harness.widened_counter("alpha9.9", "alpha10.9")


def test_harness_marker_only_in_harnesses() -> None:
    """Only the harness files carry the fuzzing discovery marker."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.py"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode()
    marker = "import " + "atheris"
    found = {
        name
        for name in listed.split("\0")
        if name and marker in (REPO_ROOT / name).read_text(encoding="utf-8")
    }
    assert found == {
        "tests/fuzz_version_incrementer.py",
        "tests/fuzz_version_parser.py",
    }
