import pytest


@pytest.fixture
def node_selenium(selenium):
    if selenium.browser != "node":
        pytest.skip("Only the node runner can interrupt a running script")
    return selenium


@pytest.mark.driver_timeout(2)
def test_node_script_timeout(node_selenium):
    with pytest.raises(TimeoutError):
        node_selenium.run_js("await sleep(10000);")

    # The runner recovers after the timeout
    assert node_selenium.run_js("return 1 + 1;") == 2


@pytest.mark.driver_timeout(2)
def test_node_script_timeout_blocking(node_selenium):
    with pytest.raises(TimeoutError):
        node_selenium.run("while True: pass")

    assert node_selenium.run("1 + 1") == 2


@pytest.mark.driver_timeout(10)
def test_node_script_timeout_longer_than_default(node_selenium):
    # The script timeout should be used instead of the pexpect default timeout
    node_selenium.p.timeout = 1
    node_selenium.run_js("await sleep(2000);")
