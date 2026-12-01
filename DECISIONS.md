# Decisions log

What we decided, why, and where the AI (Claude Code) got something wrong and how we caught it.
Newest entries at the bottom.

## 2026-12-01 — Project setup

- **Separate repository**, not inside an existing project: clean history for reviewers.
- **uv** for Python and dependencies (one tool, lockfile `uv.lock` for reproducible installs on
  the demo laptop). **ruff** (lint + format), **mypy --strict**, **pytest**: standard, fast and
  catches errors before the demo does.
- **src layout** (`src/resonance_case/`): tests run against the installed package, not
  whatever happens to sit in the working directory.
- **Case materials and data are not committed** (`case/`, `data/` in `.gitignore`) until we
  have read the brief's guidance on sharing; client-style data should not land in a public repo
  by default.
- **API key only from the environment**; `.env` is git-ignored; tests that call the real API
  are marked `live` and opt-in, so the normal test run and CI cost nothing.
- **CI on GitHub Actions** (format, lint, types, tests) as cheap, visible evidence that it works.
- **Deliberately minimal skeleton**: modules are added once the problem is framed, not guessed
  before reading the case. The package name `resonance_case` is a placeholder we may rename.
