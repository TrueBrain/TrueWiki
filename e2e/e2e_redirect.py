import pytest
import re

from playwright.sync_api import Page

BASE = "http://localhost:8080"

# Query-string value of "location", and the only redirect that is fine for it.
LOCATIONS = [
    ("/evil.example", "/evil.example"),
    ("//evil.example", "/evil.example"),
    ("%09/evil.example", "/%09/evil.example"),
    ("%0A/evil.example", "/%0A/evil.example"),
    ("%5Cevil.example", "/%5Cevil.example"),
    ("https://evil.example", "/https://evil.example"),
    ("en/Main%20Page", "/en/Main%20Page"),
    ("en/What%3F", "/en/What%3F"),
    ("", "/"),
]


def _redirect(response):
    assert response.status == 302
    return response.headers["location"]


@pytest.mark.parametrize("location,expected", LOCATIONS)
def test_redirect_logout(page: Page, location, expected):
    """Check that logout never redirects to another site."""
    response = page.request.post(f"{BASE}/user/logout?location={location}", max_redirects=0)
    assert _redirect(response) == expected


@pytest.mark.parametrize("location,expected", LOCATIONS)
def test_redirect_login(page: Page, location, expected):
    """Check that logging in never redirects to another site."""
    # Post the location directly, as an attacker isn't bound to our form.
    response = page.request.post(
        f"{BASE}/user/login",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=f"developer=&location={location}",
    )
    code = re.search("name='code' value='([0-9a-f]+)'", response.text()).group(1)

    response = page.request.post(
        f"{BASE}/user/developer",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=f"code={code}&username=test",
        max_redirects=0,
    )
    assert _redirect(response) == expected


@pytest.mark.parametrize("location,expected", LOCATIONS)
def test_redirect_already_logged_in(page: Page, login, location, expected):
    """Check that the login page never redirects a logged in user to another site."""
    response = page.request.get(f"{BASE}/user/login?location={location}", max_redirects=0)
    assert _redirect(response) == expected


@pytest.mark.parametrize(
    "path,expected",
    [
        ("%09/evil.example//x", "/%09/evil.example/x"),
        ("en//Main%20Page", "/en/Main%20Page"),
        ("en//What%3F", "/en/What%3F"),
    ],
)
def test_redirect_normalized_page(page: Page, path, expected):
    """Check that normalizing a page name never redirects to another site."""
    response = page.request.get(f"{BASE}/{path}", max_redirects=0)
    assert _redirect(response) == expected
