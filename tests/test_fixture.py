import pytest

from pytest_pyodide.decorator import run_in_pyodide
from pytest_pyodide.fixture import rename_fixture
from pytest_pyodide.hook import _has_standalone_fixture


@pytest.mark.parametrize("dummy", [1, 2, 3])
@run_in_pyodide
def test_selenium_standalone_refresh(selenium_standalone_refresh, dummy):
    import pathlib

    p = pathlib.Path("/hello")

    assert not p.exists()

    p.write_text("hello world")

    assert p.is_file()


def test_playwright_browsers(playwright_browsers, request):
    if request.config.option.runner.lower() != "playwright":
        pytest.skip("this test should only run when playwright is specified")

    runtimes = pytest.pyodide_runtimes

    assert set(playwright_browsers.keys()) == set(runtimes)


# https://github.com/GoogleChromeLabs/wasm-feature-detect/blob/8bfe6691b0749b53d605f3220f15e68751c4b5b6/src/detectors/jspi/index.js
@run_in_pyodide
def test_jspi(selenium_jspi):
    from js import WebAssembly

    assert hasattr(WebAssembly, "Suspending")


@run_in_pyodide
def test_also_jspi(selenium_also_with_jspi):
    pass


@rename_fixture("myfixture", "myfixture_variant")
def myfunc(a, myfixture):
    return [a, myfixture]


def test_rename_fixture1():
    assert myfunc(2, 3) == [2, 3]
    assert myfunc(2, myfixture_variant=3) == [2, 3]
    assert myfunc(a=2, myfixture_variant=3) == [2, 3]


@pytest.fixture
def myfixture():
    yield 27


@pytest.fixture
def myfixture_variant():
    yield 99


@rename_fixture("myfixture", "myfixture_variant")
def test_rename_fixture2(myfixture):
    assert myfixture == 99


def test_has_standalone_fixture(pytester):
    from textwrap import dedent

    pytester.makepyfile(dedent("""
            from pytest_pyodide.fixture import rename_fixture

            @rename_fixture("selenium", "selenium_standalone")
            def test_example1(selenium):
                pass

            @rename_fixture("selenium_standalone", "selenium_standalone1")
            def test_example2(selenium_standalone):
                pass
            """))
    node = pytester.getpathnode("test_has_standalone_fixture.py")
    r = node.collect()
    t1, t2 = r
    assert "test_example1" in t1.name
    assert "test_example2" in t2.name
    assert _has_standalone_fixture(t1)
    assert not _has_standalone_fixture(t2)


def test_dead_selenium_session_recovery():
    from selenium.common.exceptions import InvalidSessionIdException

    from pytest_pyodide.fixture import selenium_context_manager
    from pytest_pyodide.runner import _SeleniumBaseRunner
    from pytest_pyodide.utils import set_webdriver_script_timeout

    class FakeDriver:
        def __init__(self, session_id: int):
            self.session_id = session_id
            self.alive = True
            self.timeout = 20

        def get(self, url: str) -> None:
            pass

        def set_script_timeout(self, timeout: float) -> None:
            if not self.alive:
                raise InvalidSessionIdException(
                    "WebDriver session does not exist, or is not active"
                )
            self.timeout = timeout

        def execute_async_script(self, script: str):
            if not self.alive:
                raise InvalidSessionIdException(
                    "Tried to run command without establishing a connection"
                )
            if "__crash_returning_none__" in script:
                self.alive = False
                return None
            return [0, []]

        def quit(self) -> None:
            if not self.alive:
                raise InvalidSessionIdException("Session already closed")
            self.alive = False

    class FakeSeleniumRunner(_SeleniumBaseRunner):
        browser = "firefox"

        def __init__(self):
            self.sessions_created = 0
            super().__init__(server_port=8000, load_pyodide=False)

        def get_driver(self, jspi=False):
            self.sessions_created += 1
            return FakeDriver(self.sessions_created)

    runner = FakeSeleniumRunner()
    assert runner.sessions_created == 1
    assert runner.script_timeout == 20

    # Test 1: driver dies mid-script returning None; teardown should not mask
    # the RuntimeError with a secondary InvalidSessionIdException.
    with pytest.raises(RuntimeError, match="execute_async_script returned None"):
        with (
            selenium_context_manager(runner) as sel,
            set_webdriver_script_timeout(sel, script_timeout=120),
        ):
            sel.run_js("__crash_returning_none__")

    assert not runner.driver.alive
    # Original script timeout should be restored for the next session.
    assert runner.script_timeout == 20

    # Test 2: next test detects InvalidSessionIdException in clean_logs(),
    # restarts the driver, and succeeds.
    with (
        selenium_context_manager(runner) as sel,
        set_webdriver_script_timeout(sel, script_timeout=120),
    ):
        assert sel.run_js("return 1") == []

    assert runner.sessions_created == 2
    assert runner.driver.alive
    assert runner.driver.timeout == 20

    # quit() on an already-dead driver should be a no-op.
    runner.driver.alive = False
    runner.quit()
