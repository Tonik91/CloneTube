"""Parse and resolve one HTTP byte range without unbounded integer conversion."""

import re
from dataclasses import dataclass


_SINGLE_RANGE = re.compile(r"([0-9]*)-([0-9]*)")


class RangeNotSatisfiable(Exception):
    pass


@dataclass(frozen=True)
class ByteRange:
    start: int
    end: int

    @property
    def length(self) -> int:
        return self.end - self.start + 1


@dataclass(frozen=True)
class ByteRangeSpec:
    first: str
    last: str

    def resolve(self, size: int) -> ByteRange:
        if size == 0:
            raise RangeNotSatisfiable
        if not self.first:
            suffix = _bounded_decimal(self.last, size)
            if suffix == 0:
                raise RangeNotSatisfiable
            return ByteRange(size - suffix, size - 1)

        start = _bounded_decimal(self.first, size)
        if start == size:
            raise RangeNotSatisfiable
        end = _bounded_decimal(self.last, size - 1) if self.last else size - 1
        return ByteRange(start, end)


def _decimal_key(digits: str) -> tuple[int, str]:
    return len(digits), digits


def _bounded_decimal(digits: str, limit: int) -> int:
    # The normalized input may exceed the interpreter's integer conversion limit.
    if _decimal_key(digits) > _decimal_key(str(limit)):
        return limit
    return int(digits)


def parse_byte_range(value: str) -> ByteRangeSpec | None:
    unit, separator, ranges = value.strip(" \t").partition("=")
    if not separator or unit.lower() != "bytes":
        return None

    items = (item.strip(" \t") for item in ranges.split(","))
    nonempty = filter(None, items)
    match = _SINGLE_RANGE.fullmatch(next(nonempty, ""))
    if not match or next(nonempty, None) is not None:
        return None
    first, last = ((digits.lstrip("0") or "0") if digits else "" for digits in match.groups())
    if not (first or last) or (first and last and _decimal_key(last) < _decimal_key(first)):
        return None
    return ByteRangeSpec(first, last)
