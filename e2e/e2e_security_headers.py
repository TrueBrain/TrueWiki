import pytest

from playwright.sync_api import Page, expect

BASE_URL = "http://localhost:8080"
CSP = "default-src 'self'; style-src 'self' 'unsafe-inline'; base-uri 'none'; frame-ancestors 'self'"
CSP_WITH_FORM_ACTION = f"{CSP}; form-action 'self' https://duckduckgo.com"


def check_headers(response, status, csp):
    assert response.status == status
    assert response.headers["content-security-policy"] == csp
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize(
    "path, status",
    [
        ("/License", 200),
        ("/static/truewiki/truewiki.css", 200),
        ("/", 302),
        ("/en//Test", 302),
        ("/search?query=test", 302),
        ("/favicon.ico", 404),
        ("/en/Does Not Exist", 404),
        ("/uploads/does-not-exist.png", 404),
    ],
)
def test_security_headers(page: Page, path, status):
    """Check that every kind of response has the security headers."""
    check_headers(page.request.get(f"{BASE_URL}{path}", max_redirects=0), status, CSP_WITH_FORM_ACTION)


def test_security_headers_logout(page: Page):
    """Check that logging out has the security headers."""
    check_headers(page.request.post(f"{BASE_URL}/user/logout", max_redirects=0), 302, CSP_WITH_FORM_ACTION)


def test_security_headers_login(page: Page):
    """Check that the login page doesn't restrict where its form can redirect to."""
    check_headers(page.request.get(f"{BASE_URL}/user/login"), 200, CSP)
    check_headers(page.request.post(f"{BASE_URL}/user/login", form={"developer": ""}), 200, CSP)


def test_security_headers_upload(page: Page, login):
    """Check that uploaded files have the security headers."""
    page.goto(f"{BASE_URL}/edit/File/en/Headers.png")
    page.locator("[name=file]").set_input_files("e2e/test.png")
    page.locator("[name=content]").fill("Security headers\n[[Category:en/MyPictures]]")
    with page.expect_navigation():
        page.locator("[name=save]").click()
    expect(page).to_have_url(f"{BASE_URL}/File/en/Headers.png")

    check_headers(page.request.get(f"{BASE_URL}/uploads/en/Headers.png"), 200, CSP_WITH_FORM_ACTION)
