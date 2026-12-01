"""Smoke test: the package imports. Replaced by real tests once we build."""

import resonance_case


def test_package_imports() -> None:
    assert resonance_case.__version__ == "0.1.0"
