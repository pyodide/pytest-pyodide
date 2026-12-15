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
    from selenium.common.exceptions import (
        InvalidSessionIdException,
        WebDriverException,
    )

    from pytest_pyodide.fixture import (
        selenium_context_manager,
        selenium_standalone_refresh,
        selenium_worker_context_manager,
    )
    from pytest_pyodide.runner import _BrowserWorkerRunnerMixin, _SeleniumBaseRunner
    from pytest_pyodide.utils import _DeadSessionError, set_webdriver_script_timeout

    class FakeDriver:
        def __init__(self, session_id: int, quit_error: Exception | None = None):
            self.session_id = session_id
            self.alive = True
            self.timeout = 20
            self.quit_error = quit_error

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
            if "__crash_webdriver__" in script:
                self.alive = False
                raise WebDriverException("Failed to decode response from marionette")
            return [0, []]

        def refresh(self) -> None:
            if not self.alive:
                raise InvalidSessionIdException("Session closed")

        def quit(self) -> None:
            if self.quit_error is not None:
                raise self.quit_error
            if not self.alive:
                raise InvalidSessionIdException("Session already closed")
            self.alive = False

    events: list[tuple[str, int]] = []

    class FakeSeleniumRunner(_SeleniumBaseRunner):
        browser = "firefox"

        def __init__(self, load_pyodide: bool = True):
            self.sessions_created = 0
            super().__init__(server_port=8000, load_pyodide=load_pyodide)

        def get_driver(self, jspi=False):
            self.sessions_created += 1
            quit_err = OSError("broken pipe") if self.sessions_created == 1 else None
            return FakeDriver(self.sessions_created, quit_error=quit_err)

        def load_pyodide(self):
            events.append(("load_pyodide", self.driver.session_id))

        def initialize_pyodide(self):
            events.append(("initialize_pyodide", self.driver.session_id))

        def save_state(self):
            events.append(("save_state", self.driver.session_id))

        def restore_state(self):
            events.append(("restore_state", self.driver.session_id))

    runner = FakeSeleniumRunner(load_pyodide=True)
    assert runner.sessions_created == 1
    assert runner.script_timeout == 20
    assert events == [
        ("load_pyodide", 1),
        ("initialize_pyodide", 1),
        ("save_state", 1),
        ("restore_state", 1),
    ]

    # Normal test exception on a healthy session should revert timeout and not restart.
    with pytest.raises(AssertionError, match="normal failure"):
        with (
            selenium_context_manager(runner) as sel,
            set_webdriver_script_timeout(sel, script_timeout=120),
        ):
            assert sel.driver.timeout == 120
            raise AssertionError("normal failure")

    assert runner.sessions_created == 1
    assert runner.driver.timeout == 20
    assert runner.script_timeout == 20

    # Driver dies mid-script returning None; raises _DeadSessionError (a RuntimeError)
    # without secondary teardown InvalidSessionIdException, and restores script_timeout.
    with pytest.raises(_DeadSessionError, match="execute_async_script returned None"):
        with (
            selenium_context_manager(runner) as sel,
            set_webdriver_script_timeout(sel, script_timeout=120),
        ):
            sel.run_js("__crash_returning_none__")

    assert not runner.driver.alive
    assert runner.script_timeout == 20

    # Next test detects dead session in clean_logs(), restarts even if quit() raises
    # OSError, re-runs full load_pyodide init, and succeeds.
    with (
        selenium_context_manager(runner) as sel,
        set_webdriver_script_timeout(sel, script_timeout=120),
    ):
        assert sel.run_js("return 1") == []

    assert runner.sessions_created == 2
    assert runner.driver.alive
    assert runner.driver.timeout == 20
    assert events[-4:] == [
        ("load_pyodide", 2),
        ("initialize_pyodide", 2),
        ("save_state", 2),
        ("restore_state", 2),
    ]

    # selenium_standalone_refresh teardown tolerates a dead session (including
    # WebDriverException / _DeadSessionError and quit() raising OSError) and
    # leaves recovery to the next test.
    runner.driver.quit_error = OSError("broken pipe")
    gen = selenium_standalone_refresh.__wrapped__(runner)
    sel = next(gen)
    with pytest.raises(WebDriverException):
        sel.run_js("__crash_webdriver__")
    with pytest.raises(StopIteration):
        next(gen)

    with selenium_context_manager(runner) as sel:
        assert sel.driver.session_id == 3
        assert sel.run_js("return 2") == []

    # If _init_driver() fails partway through restart(), the half-initialized
    # driver is closed so the following test still recovers cleanly.
    runner.driver.alive = False
    orig_load = runner.load_pyodide

    def fail_once():
        runner.load_pyodide = orig_load
        raise RuntimeError("transient load failure")

    runner.load_pyodide = fail_once
    with pytest.raises(RuntimeError, match="transient load failure"):
        with selenium_context_manager(runner):
            pass
    assert runner.driver.session_id == 4
    assert not runner.driver.alive

    with selenium_context_manager(runner) as sel:
        assert sel.driver.session_id == 5
        assert sel.driver.alive
        assert sel.run_js("return 3") == []

    # quit() on an already-dead driver should be a no-op.
    runner.driver.alive = False
    runner.quit()

    # Worker runner context manager also recovers and re-runs prepare_driver().
    class FakeWorkerRunner(_BrowserWorkerRunnerMixin, _SeleniumBaseRunner):
        browser = "firefox"

        def __init__(self):
            self.sessions_created = 0
            self.prepare_calls = 0
            super().__init__(server_port=8000, load_pyodide=False)

        def get_driver(self, jspi=False):
            self.sessions_created += 1
            return FakeDriver(self.sessions_created)

        def prepare_driver(self):
            self.prepare_calls += 1
            super().prepare_driver()

    worker_runner = FakeWorkerRunner()
    assert worker_runner.sessions_created == 1
    assert worker_runner.prepare_calls == 1
    worker_runner.driver.alive = False

    with selenium_worker_context_manager(worker_runner) as wsel:
        assert wsel.driver.session_id == 2
        assert wsel.driver.alive

    assert worker_runner.sessions_created == 2
    assert worker_runner.prepare_calls == 2
