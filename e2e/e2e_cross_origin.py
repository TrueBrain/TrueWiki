import pytest

from playwright.sync_api import Page, expect
from urllib.parse import parse_qs, urlsplit

URL = "http://localhost:8080"


def _save(page: Page, name, headers):
    return page.request.post(
        f"{URL}/edit/en/{name}",
        headers=headers,
        multipart={"content": "Hello", "summary": "", "edit-nonce": "0", "page": f"en/{name}", "save": "1"},
        max_redirects=0,
    )


def _start_github_login(page: Page):
    response = page.request.post(f"{URL}/user/login", form={"github": "1", "location": "License"}, max_redirects=0)
    assert response.status == 302
    return parse_qs(urlsplit(response.headers["location"]).query)["state"][0]


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://localhost:8081"},
        {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        {"Origin": "https://sub.example", "Sec-Fetch-Site": "same-site"},
    ],
)
def test_save_from_other_site(page: Page, login, headers):
    """Check that another site can't save a page."""
    assert _save(page, "CrossOrigin", headers).status == 403
    assert page.request.get(f"{URL}/en/CrossOrigin").status == 404


@pytest.mark.parametrize(
    "name, headers",
    [
        ("OwnFrontend", {"Origin": URL, "Host": "internal"}),
        ("OwnHost", {"Origin": "https://wiki.example", "Host": "wiki.example"}),
        ("OwnFetchSite", {"Origin": "https://wiki.example", "Sec-Fetch-Site": "same-origin"}),
        ("NoHeaders", {}),
    ],
)
def test_save_from_own_site(page: Page, login, name, headers):
    """Check that the wiki itself, also behind a proxy, and scripts can save a page."""
    assert _save(page, name, headers).status == 302
    assert page.request.get(f"{URL}/en/{name}").status == 200


def test_form_on_other_site(page: Page, login):
    """Check that a browser submitting a form on another site is refused."""
    page.route(
        "http://evil.example/",
        lambda route: route.fulfill(
            content_type="text/html",
            body=f"<form method=post action='{URL}/user/login'><input type=submit name=developer></form>",
        ),
    )
    page.goto("http://evil.example/")
    with page.expect_response(f"{URL}/user/login") as response:
        page.locator("[type=submit]").click()
    assert response.value.status == 403


def test_logout_from_other_site(page: Page, login):
    """Check that another site can't log out a user."""
    response = page.request.post(f"{URL}/user/logout", headers={"Origin": "https://evil.example"}, max_redirects=0)
    assert response.status == 403

    page.goto(f"{URL}/License")
    expect(page.locator("text=Logout (test)")).to_be_visible()


def test_session_cookie(page: Page):
    """Check the attributes of the session cookie."""
    page.goto(f"{URL}/user/login")
    page.locator("text=Login as developer").click()
    page.locator("[name=username]").fill("test")
    with page.expect_response(f"{URL}/user/developer") as response:
        page.locator("[type=submit]").click()

    # Look at the header itself; browsers report a missing SameSite as "Lax" too.
    cookies = response.value.header_values("set-cookie")
    cookie = next(cookie for cookie in cookies if cookie.startswith("wiki_sid="))
    assert "SameSite=Lax" in cookie
    assert "HttpOnly" in cookie
    # The frontend-url is not HTTPS.
    assert "Secure" not in cookie


def test_oauth_callback_other_browser(page: Page, browser):
    """Check that an OAuth login can only be finished by the browser that started it."""
    state = _start_github_login(page)
    callback = f"{URL}/user/github-callback?state={state}"

    other = browser.new_context()
    assert other.request.get(f"{callback}&code={'c' * 20}", max_redirects=0).status == 400
    other.close()

    # Without a code, the login is cancelled; this still works, as the attempt
    # of the other browser didn't use up the state.
    response = page.request.get(callback, max_redirects=0)
    assert response.status == 302
    assert response.headers["location"] == "/License"
