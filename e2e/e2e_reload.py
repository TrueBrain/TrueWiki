import pytest

from playwright.sync_api import Page

URL = "http://localhost:8080/reload"


def test_reload(page: Page, request):
    """Check that the correct secret allows a reload."""
    if request.config.getoption("--storage") in ("github", "gitlab"):
        pytest.skip("a reload drops commits of other tests that are not pushed yet")

    response = page.request.post(URL, data='{"secret": "e2e"}')
    assert response.status == 204


@pytest.mark.parametrize(
    "data",
    [
        '{"secret": "wrong"}',
        '{"secret": "e2"}',
        '{"secret": ""}',
        '{"secret": "é"}',
        '{"secret": "\\ud800"}',
        '{"secret": null}',
        '{"secret": ["e2e"]}',
        '{"password": "e2e"}',
        '["secret"]',
        "5",
        "not json",
        "",
    ],
)
def test_reload_refused(page: Page, data):
    """Check that anything but the correct secret gives the same answer."""
    response = page.request.post(URL, data=data.encode())
    assert response.status == 404
