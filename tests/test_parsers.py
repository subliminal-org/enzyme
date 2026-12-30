from pathlib import Path

import pytest
import yaml

from enzyme.parsers import ebml

VALIDATION_FILE = Path(__file__).parent / "parsers" / "ebml" / "test1.mkv.yml"


@pytest.fixture
def stream(samples):
    with (samples / "test1.mkv").open("rb") as f:
        yield f


@pytest.fixture(scope="module")
def validation():
    return yaml.safe_load(VALIDATION_FILE.read_text())


def check_elements(elements, expected, ignore_types=(), ignore_names=(), max_level=None):
    expected = [e for e in expected if e[1] not in ignore_types and e[2] not in ignore_names]
    assert len(elements) == len(expected)
    for element, (*attributes, data) in zip(elements, expected, strict=True):
        assert [
            element.id,
            element.type,
            element.name,
            element.level,
            element.position,
            element.size,
        ] == attributes
        if not isinstance(data, list):
            assert type(element) is ebml.Element
            if element.type != ebml.BINARY:
                assert element.data == data
        elif element.level == max_level:
            assert element.data is None
        else:
            check_elements(element.data, data, ignore_types, ignore_names, max_level)


def test_parse_full(stream, validation):
    check_elements(ebml.parse(stream, ebml.get_matroska_specs()), validation)


def test_parse_ignore_element_types(stream, validation):
    ignored = [ebml.INTEGER, ebml.BINARY]
    elements = ebml.parse(stream, ebml.get_matroska_specs(), ignore_element_types=ignored)
    check_elements(elements, validation, ignore_types=ignored)


def test_parse_ignore_element_names(stream, validation):
    ignored = ["EBML", "SimpleBlock"]
    elements = ebml.parse(stream, ebml.get_matroska_specs(), ignore_element_names=ignored)
    check_elements(elements, validation, ignore_names=ignored)


def test_parse_max_level(stream, validation):
    elements = ebml.parse(stream, ebml.get_matroska_specs(), max_level=3)
    check_elements(elements, validation, max_level=3)
