# AGENTS.md

Read the [contributing guidelines](https://github.com/subliminal-org/.github/blob/main/CONTRIBUTING.md)
first: they set which models may write code and what a pull request must disclose.

- Run `uv run ruff format --check`, `uv run ruff check`, `uv run ty check` and `uv run pytest --cov`
  before you finish. The first test run downloads 185 MB of sample files.
- Don't add a runtime dependency other than babelfish.
- Keep imports relative inside the package: other projects bundle it.
- Don't edit `enzyme/parsers/ebml/specs/` by hand: `scripts/update_specs.py` replaces the files there.
- Don't edit the version or `CHANGELOG.md`: release-please does.
- An attribute that is renamed or removed, or whose values change, is a breaking change: put `!`
  in the pull request title. knowit and Bazarr read them.
