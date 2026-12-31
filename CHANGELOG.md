# Changelog

## [0.7.0](https://github.com/subliminal-org/enzyme/compare/0.6.0...0.7.0) (2026-12-31)


### Features

* read the UID, the optional flags and the frame duration of tracks ([#104](https://github.com/subliminal-org/enzyme/issues/104)) ([a2539b0](https://github.com/subliminal-org/enzyme/commit/a2539b0ae591f76e6ca57bf4921504f686f140bb)), refs [#102](https://github.com/subliminal-org/enzyme/issues/102)

## [0.6.0](https://github.com/subliminal-org/enzyme/compare/0.5.2...0.6.0) (2026-12-31)


### ⚠ BREAKING CHANGES

* some values of chapters and tags, and an argument of MKV, are different.
    - The end of a chapter is a timedelta, as its start.
    - The targets of a tag are a Targets object instead of a list or an EBML element.
    - The language of a tag is None when it only has an IETF language tag, as for tracks and chapters.
    - The binary value of a tag is bytes instead of a BytesIO.
    - to_dict returns copies, without any enzyme object.
    - MKV has no recurse_seek_head argument anymore, as it always reads the second SeekHead.
* crop always has the four sides, 0 when the file has none, and its values are numbers instead of EBML elements.
* interlaced is False for a video track marked as progressive.
* a track or chapter without a language is in English (eng), stereo_mode and display_unit are 0 instead of None when missing, and the flags of chapters and tags are always booleans.
* elements have their current names, such as Timestamp instead of Timecode, and Info takes timestamp_scale instead of timecode_scale.
* Python 3.8, 3.9 and 3.10 are no longer supported, and the docs, test and dev extras are gone.

### Features

* apply the default values of the Matroska specification ([ffc1180](https://github.com/subliminal-org/enzyme/commit/ffc11807d220511616496fefd941c4b60279a5a6)), refs [#29](https://github.com/subliminal-org/enzyme/issues/29)
* log a warning when the CRC-32 of an element is wrong ([#101](https://github.com/subliminal-org/enzyme/issues/101)) ([3e5fdce](https://github.com/subliminal-org/enzyme/commit/3e5fdce8ae0c840dc2f5f1bd2acd217660a281ac))
* read the IETF language tags ([aa54eee](https://github.com/subliminal-org/enzyme/commit/aa54eeec87edbcd8d101a9ee61f6e75119bbaacc)), refs [#91](https://github.com/subliminal-org/enzyme/issues/91)
* require Python 3.11 and build with uv ([#87](https://github.com/subliminal-org/enzyme/issues/87)) ([3a1f65c](https://github.com/subliminal-org/enzyme/commit/3a1f65c8b742e9cda8fec217e09757339555c473))
* use the official Matroska specification ([3611e6d](https://github.com/subliminal-org/enzyme/commit/3611e6d18441a82ceb47cb792c45130cb59bd534))


### Bug Fixes

* don't report progressive videos as interlaced ([a324e3c](https://github.com/subliminal-org/enzyme/commit/a324e3c53325e4b1af576a5c4dac47f7c333f18c))
* give the cropping of a video as numbers ([79ea6cd](https://github.com/subliminal-org/enzyme/commit/79ea6cda7d525e8c0136a05781502d72f08118e6))
* limit the memory and time that a crafted file can take ([#103](https://github.com/subliminal-org/enzyme/issues/103)) ([5cfb77b](https://github.com/subliminal-org/enzyme/commit/5cfb77bb6f7aace9fb1089d86435ea343e17dda7))
* raise only MalformedMKVError for damaged files ([#94](https://github.com/subliminal-org/enzyme/issues/94)) ([98348a1](https://github.com/subliminal-org/enzyme/commit/98348a1986f2083ce5a09b75f6c588d8d6dfd8d8))
* read empty numbers and dates ([6e21724](https://github.com/subliminal-org/enzyme/commit/6e21724ca0acd0de6593ec6cdbc86d97199a138c))
* read files without a SeekHead and give plain chapter and tag values ([8dbbe7c](https://github.com/subliminal-org/enzyme/commit/8dbbe7cda5313536525d6dda84042192feb4f791))
* read repeated elements once ([#100](https://github.com/subliminal-org/enzyme/issues/100)) ([0a9ff8e](https://github.com/subliminal-org/enzyme/commit/0a9ff8e98e231832eafcd3ed2bef6f59dcb87b9a))


### Documentation

* remove the docstrings that repeat the code ([#96](https://github.com/subliminal-org/enzyme/issues/96)) ([bba24f4](https://github.com/subliminal-org/enzyme/commit/bba24f414ecdbfbe37a6dc84a88ed2624f1156c4))
* rework the README and add AGENTS.md ([#90](https://github.com/subliminal-org/enzyme/issues/90)) ([638ff77](https://github.com/subliminal-org/enzyme/commit/638ff779c9d77d911349a04a359ec0b64b37d337)), refs [#7](https://github.com/subliminal-org/enzyme/issues/7)
