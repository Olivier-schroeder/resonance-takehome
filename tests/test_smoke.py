"""Smoke test: the package imports. Replaced by real tests once we build."""

import claimcheck


def test_package_imports() -> None:
    assert claimcheck.__version__ == "0.1.0"
