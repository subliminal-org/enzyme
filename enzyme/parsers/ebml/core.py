import errno
import io
import logging
import operator
import re
from collections import defaultdict
from collections.abc import Callable
from functools import cache
from importlib.resources import files
from typing import Any, BinaryIO, NamedTuple
from xml.dom import minidom

from ...exceptions import LimitError, ParserError, ReadError
from .readers import (
    read_element_binary,
    read_element_date,
    read_element_float,
    read_element_id,
    read_element_integer,
    read_element_size,
    read_element_string,
    read_element_uinteger,
    read_element_unicode,
)

__all__ = [
    "BINARY",
    "DATE",
    "FLOAT",
    "INTEGER",
    "MASTER",
    "READERS",
    "SPEC_TYPES",
    "STRING",
    "UINTEGER",
    "UNICODE",
    "Element",
    "Limits",
    "MasterElement",
    "Spec",
    "get_matroska_specs",
    "parse",
    "parse_element",
    "parse_element_header",
    "seek",
]
logger = logging.getLogger(__name__)


INTEGER, UINTEGER, FLOAT, STRING, UNICODE, DATE, MASTER, BINARY = range(8)

SPEC_TYPES = {
    "integer": INTEGER,
    "uinteger": UINTEGER,
    "float": FLOAT,
    "string": STRING,
    "utf-8": UNICODE,
    "date": DATE,
    "master": MASTER,
    "binary": BINARY,
}

READERS = {
    INTEGER: read_element_integer,
    UINTEGER: read_element_uinteger,
    FLOAT: read_element_float,
    STRING: read_element_string,
    UNICODE: read_element_unicode,
    DATE: read_element_date,
    BINARY: read_element_binary,
}

DEFAULT_READERS = {
    INTEGER: int,
    UINTEGER: int,
    FLOAT: float.fromhex,
    STRING: str,
    UNICODE: str,
}


OPERATORS = {
    None: operator.eq,
    "not": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}


class Spec(NamedTuple):
    type: int
    name: str
    level: int
    default: Any
    # Of the mandatory children, by name
    child_defaults: dict[str, Any]
    # Comparisons that a value must pass, with their operand
    conditions: tuple = ()


class Limits:
    """How many elements and bytes of data can still be read, by all the calls that share it"""

    def __init__(self, elements: int, data_size: int):
        self.elements = elements
        self.data_size = data_size

    def count_element(self) -> None:
        self.elements -= 1
        if self.elements < 0:
            raise LimitError("Too many elements")

    def count_data(self, size: int) -> None:
        # Not counted then: a damaged size would leave nothing for the other elements
        if size > self.data_size:
            raise LimitError("Too much data")
        self.data_size -= size


class Element:
    """`position` and `size` are those of the data, and `data` is what the reader of the `type` returns."""

    def __init__(self, id=None, type=None, name=None, level=None, position=None, size=None, data=None):
        self.id = id
        self.type = type
        self.name = name
        self.level = level
        self.position = position
        self.size = size
        self.data: Any = data

    def __repr__(self):
        return f"<{self.__class__.__name__} [{self.name}, {self.data!r}]>"


class MasterElement(Element):
    def __init__(self, id=None, name=None, level=None, position=None, size=None, data=None, defaults=None):
        super().__init__(id, MASTER, name, level, position, size, data)
        self.defaults = defaults if defaults is not None else {}

    def load(
        self,
        stream: BinaryIO,
        specs: dict[int, Spec],
        ignore_element_types: list[int] | None = None,
        ignore_element_names: list[str] | None = None,
        max_level: int | None = None,
        limits: Limits | None = None,
    ):
        self.data = parse(stream, specs, self.size, ignore_element_types, ignore_element_names, max_level, limits)

    def get(self, name: str, default: Any = None) -> Any:
        if name not in self:
            return default if default is not None else self.defaults.get(name)
        element = self[name]
        if element.type == MASTER:
            raise ValueError(f"{name} is a MasterElement")
        return element.data

    def __getitem__(self, key):
        if isinstance(key, int):
            return self.data[key]
        children = [e for e in self.data if e.name == key]
        if not children:
            raise KeyError(key)
        if len(children) > 1:
            raise KeyError(f"More than 1 child with key {key} ({len(children)})")
        return children[0]

    def __contains__(self, item):
        return len([e for e in self.data if e.name == item]) > 0

    def __iter__(self):
        return iter(self.data)


def seek(stream: BinaryIO, offset: int, whence: int = io.SEEK_SET) -> None:
    try:
        stream.seek(offset, whence)
    # The error for a position that is too large depends on the kind of stream and on the file system
    except (OverflowError, ValueError, OSError) as e:
        if isinstance(e, OSError) and e.errno != errno.EINVAL:
            raise
        raise ReadError(f"Cannot seek to {offset}") from e


def parse(
    stream: BinaryIO,
    specs: dict[int, Spec],
    size: int | None = None,
    ignore_element_types: list[int] | None = None,
    ignore_element_names: list[str] | None = None,
    max_level: int | None = None,
    limits: Limits | None = None,
) -> list:
    """Read the elements in `size` bytes, or up to the end of the stream."""
    ignore_element_types = ignore_element_types if ignore_element_types is not None else []
    ignore_element_names = ignore_element_names if ignore_element_names is not None else []
    start = stream.tell()
    elements = []
    while size is None or stream.tell() - start < size:
        try:
            element = parse_element_header(stream, specs, limits)
            end = stream.tell() if element is None else element.position + element.size
            if size is not None and end > start + size:
                raise ParserError("An element goes past the end of its parent")
            if element is None:
                continue
            logger.debug("%s %s parsed", element.__class__.__name__, element.name)
            if element.type in ignore_element_types or element.name in ignore_element_names:
                logger.info("%s %s ignored", element.__class__.__name__, element.name)
                seek(stream, element.size, io.SEEK_CUR)
                continue
            if element.type == MASTER:
                if max_level is not None and element.level >= max_level:
                    logger.info(
                        "Maximum level %d reached for children of %s %s",
                        max_level,
                        element.__class__.__name__,
                        element.name,
                    )
                    seek(stream, element.size, io.SEEK_CUR)
                else:
                    logger.debug(
                        "Loading child elements for %s %s with size %d",
                        element.__class__.__name__,
                        element.name,
                        element.size,
                    )
                    element.data = parse(
                        stream, specs, element.size, ignore_element_types, ignore_element_names, max_level, limits
                    )
            else:
                if limits is not None:
                    limits.count_data(element.size)
                _read_data(element, stream, specs)
            elements.append(element)
        except ReadError:
            if size is not None:
                raise
            break
    return elements


def parse_element_header(stream: BinaryIO, specs: dict[int, Spec], limits: Limits | None = None):
    """Leave the stream at the data of the element, or after an element that is not in the specs."""
    if limits is not None:
        limits.count_element()
    element_id = read_element_id(stream)
    if element_id is None:
        raise ReadError("Cannot read element id")
    element_size = read_element_size(stream)
    if element_size is None:
        raise ReadError("Cannot read element size")
    if element_id not in specs:
        logger.debug("Element with id 0x%x is not in the specs", element_id)
        seek(stream, element_size, io.SEEK_CUR)
        return None
    spec = specs[element_id]
    if spec.type == MASTER:
        return MasterElement(
            element_id, spec.name, spec.level, stream.tell(), element_size, defaults=spec.child_defaults
        )
    return Element(element_id, spec.type, spec.name, spec.level, stream.tell(), element_size)


def _read_data(element, stream, specs):
    spec = specs[element.id]
    if element.size == 0 and spec.default is not None:
        element.data = spec.default
        return
    element.data = READERS[element.type](stream, element.size)
    if not all(compare(element.data, operand) for compare, operand in spec.conditions):
        raise ParserError(f"Invalid value for {element.name}: {element.data!r}")


def parse_element(
    stream: BinaryIO,
    specs: dict[int, Spec],
    load_children: bool = False,
    ignore_element_types: list[int] | None = None,
    ignore_element_names: list[str] | None = None,
    max_level: int | None = None,
):
    ignore_element_types = ignore_element_types if ignore_element_types is not None else []
    ignore_element_names = ignore_element_names if ignore_element_names is not None else []
    element = parse_element_header(stream, specs)
    if element is None:
        return None
    if element.type != MASTER:
        _read_data(element, stream, specs)
    elif load_children:
        element.data = parse(stream, specs, element.size, ignore_element_types, ignore_element_names, max_level)
    return element


def _read_range(text: str, read: Callable) -> tuple:
    """Read a range of the schema, such as `not 0`, `0-1` or `>= -0x5Ap+0, <= 0x5Ap+0`"""
    number = r"(-?(?:0x[0-9A-F]+p\+\d+|\d+))"
    conditions = []
    for part in text.split(","):
        match = re.fullmatch(rf"(not|[<>]=?)? *{number}(?:-{number})?", part.strip(), re.IGNORECASE)
        if match is None:
            raise ValueError(f"Unknown range: {text}")
        name, first, last = match.groups()
        if last is None:
            conditions.append((OPERATORS[name], read(first)))
        else:
            conditions += [(operator.ge, read(first)), (operator.le, read(last))]
    return tuple(conditions)


def read_schema(schema: bytes, webm_only: bool = False) -> dict[int, Spec]:
    specs = {}
    child_defaults = defaultdict(dict)
    for element in minidom.parseString(schema).getElementsByTagName("element"):  # noqa: S318
        if webm_only and not any(e.getAttribute("webm") == "1" for e in element.getElementsByTagName("extension")):
            continue
        path = element.getAttribute("path")
        name = element.getAttribute("name")
        element_type = SPEC_TYPES[element.getAttribute("type")]
        default = None
        if element.hasAttribute("default"):
            default = DEFAULT_READERS[element_type](element.getAttribute("default"))
            # A missing optional element has no value, even with a default: that one is for an empty element
            if int(element.getAttribute("minOccurs") or 0) > 0:
                child_defaults[path.rpartition("\\")[0]][name] = default
        conditions = ()
        if element.hasAttribute("range"):
            conditions = _read_range(element.getAttribute("range"), DEFAULT_READERS[element_type])
        # Void and CRC-32 go at any level: their path is like \(1-\)CRC-32
        level = -1 if "(" in path else path.count("\\") - 1
        # Children can come later in the schema: they fill the same dict
        # mkvmerge writes a duration of 0 until it finishes: such a file is incomplete, not wrong
        if name == "Duration":
            conditions = ((operator.ge, 0.0),)
        specs[int(element.getAttribute("id"), 16)] = Spec(
            element_type, name, level, default, child_defaults[path], conditions
        )
    return specs


@cache
def _load_matroska_specs(webm_only):
    folder = files(__package__).joinpath("specs")  # ty: ignore[invalid-argument-type]
    return read_schema(folder.joinpath("ebml.xml").read_bytes()) | read_schema(
        folder.joinpath("matroska.xml").read_bytes(), webm_only
    )


def get_matroska_specs(webm_only: bool = False) -> dict[int, Spec]:
    return _load_matroska_specs(webm_only).copy()
