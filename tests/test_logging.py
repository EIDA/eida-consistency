"""The package must leave logging configuration to whoever calls it (#72)."""

import logging
import subprocess
import sys

from eida_consistency.services import availability


def test_import_does_not_configure_root_logger():
    code = (
        "import logging, pkgutil, importlib, eida_consistency as p\n"
        "for m in pkgutil.walk_packages(p.__path__, 'eida_consistency.'):\n"
        "    importlib.import_module(m.name)\n"
        "root = logging.getLogger()\n"
        "assert not root.handlers, root.handlers\n"
        "assert root.level == logging.WARNING, root.level\n"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def test_caller_controls_level_through_package_logger(caplog):
    pkg = logging.getLogger("eida_consistency")
    caplog.set_level(logging.DEBUG)
    line = "NL G613 -- HHZ D 100.0 2025-01-01T00:00:00Z 2025-01-02T00:00:00Z"
    old = pkg.level
    try:
        pkg.setLevel(logging.WARNING)
        availability._parse_text_availability(line)
        assert not caplog.records
        pkg.setLevel(logging.DEBUG)
        availability._parse_text_availability(line)
        assert {r.name for r in caplog.records} == {"eida_consistency.services.availability"}
    finally:
        pkg.setLevel(old)
