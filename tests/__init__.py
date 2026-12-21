"""Tests for the Teams HA Link integration.

The tests import Home Assistant's test helpers from `pytest_homeassistant`, the package
Home Assistant publishes since 2026.11. CI also runs them against the oldest supported
Home Assistant (2026.10), whose helpers only exist as
`pytest-homeassistant-custom-component`: the same modules under another name. Without
`pytest_homeassistant` installed, those modules are registered under its name here,
before `conftest.py` and the tests import them.
"""

import importlib
import importlib.util
import sys

if importlib.util.find_spec("pytest_homeassistant") is None:
    for _module in (
        "",
        ".common",
        ".components",
        ".components.recorder",
        ".components.recorder.common",
        ".test_util",
        ".test_util.aiohttp",
        ".typing",
    ):
        sys.modules[f"pytest_homeassistant{_module}"] = importlib.import_module(
            f"pytest_homeassistant_custom_component{_module}"
        )
