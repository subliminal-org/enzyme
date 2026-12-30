"""Replace the bundled specifications with the ones the IETF publishes.

Print a pull request title, then its description, when an element changed.
"""

import sys
import urllib.request
from pathlib import Path

from enzyme.parsers.ebml.core import SPEC_TYPES, read_schema

SPECS = Path(__file__).parent.parent / "enzyme" / "parsers" / "ebml" / "specs"
REPOSITORIES = "https://raw.githubusercontent.com/ietf-wg-cellar"
SOURCES = {
    "ebml.xml": f"{REPOSITORIES}/ebml-specification/master/ebml.xml",
    "matroska.xml": f"{REPOSITORIES}/matroska-specification/master/ebml_matroska.xml",
}
TYPES = {number: name for name, number in SPEC_TYPES.items()}


def download(url):
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310
        return response.read()


def describe(spec):
    default = "" if spec.default is None else f", default {spec.default}"
    return f"`{spec.name}` ({TYPES[spec.type]}, level {spec.level}{default})"


def main():
    old, new = {}, {}
    documents = {filename: download(url) for filename, url in SOURCES.items()}
    for filename, document in documents.items():
        old |= read_schema((SPECS / filename).read_bytes())
        new |= read_schema(document)
    if len(new) < 0.95 * len(old):
        sys.exit(f"Only {len(new)} elements, down from {len(old)}")

    added = [f"- {describe(new[i])}" for i in sorted(new.keys() - old.keys())]
    removed = [f"- {describe(old[i])}" for i in sorted(old.keys() - new.keys())]
    changed = [
        f"- {describe(old[i])} → {describe(new[i])}"
        for i in sorted(old.keys() & new.keys())
        if describe(old[i]) != describe(new[i])
    ]
    if not (added or removed or changed):
        return
    for filename, document in documents.items():
        (SPECS / filename).write_bytes(document)

    print(f"feat{'!' if removed or changed else ''}: update the Matroska specification")
    print("Update the files from", " and ".join(SOURCES.values()))
    for heading, lines in {"Added": added, "Removed": removed, "Changed": changed}.items():
        if lines:
            print("", f"### {heading}", "", *lines, sep="\n")


if __name__ == "__main__":
    main()
