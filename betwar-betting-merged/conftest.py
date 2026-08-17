# conftest.py
# ─────────────────────────────────────────────────────────────
# Stubs the browser stack so the pure logic can be tested without Chrome.
#
# browser.py imports undetected_chromedriver at module scope, which drags in
# a real Chrome/driver dependency (and does not import at all on Python 3.12+,
# where distutils is gone). Nothing under test drives a browser — the tests
# inject their own fetch — so the import chain is satisfied with stand-ins.
# ─────────────────────────────────────────────────────────────

import sys
import types


def _stub(name, **attrs):
    """Register a stand-in module under `name` if it isn't importable."""
    if name in sys.modules:
        return sys.modules[name]
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


class _Anything:
    """Permissive placeholder for selenium symbols referenced at import time."""

    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, _name):
        return _Anything()

    def __call__(self, *args, **kwargs):
        return _Anything()


try:  # pragma: no cover - real driver present
    import undetected_chromedriver  # noqa: F401
except Exception:  # pragma: no cover - the usual case off-VM
    _stub("undetected_chromedriver", Chrome=_Anything, ChromeOptions=_Anything)

    _stub("selenium")
    _stub("selenium.webdriver")
    _stub("selenium.webdriver.common")
    _stub("selenium.webdriver.common.by", By=_Anything())
    _stub("selenium.webdriver.support")
    _stub("selenium.webdriver.support.ui", WebDriverWait=_Anything)
    _stub("selenium.webdriver.support.expected_conditions", presence_of_element_located=_Anything())
    _stub(
        "selenium.common.exceptions",
        TimeoutException=type("TimeoutException", (Exception,), {}),
        WebDriverException=type("WebDriverException", (Exception,), {}),
        NoSuchElementException=type("NoSuchElementException", (Exception,), {}),
    )
    _stub("selenium.common")
