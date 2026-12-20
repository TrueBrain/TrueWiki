import pytest
import re

from playwright.sync_api import Page, expect
from urllib.parse import parse_qs, urlsplit

URL = "http://localhost:8080"


def _start_login(page: Page, method, location):
    response = page.request.post(f"{URL}/user/login", form={method: "1", "location": location}, max_redirects=0)
    if method == "developer":
        return re.search("name='code' value='([0-9a-f]+)'", response.text()).group(1)
    return parse_qs(urlsplit(response.headers["location"]).query)["state"][0]


def _finish_login(page: Page, code):
    return page.request.post(f"{URL}/user/developer", form={"code": code, "username": "test"}, max_redirects=0)


def _cookies(page: Page):
    return {cookie["name"] for cookie in page.context.cookies()}


def test_login_page(page: Page):
    """Check that the login page is actually loading."""
    page.goto("http://localhost:8080/")

    # Check the login button is on the page.
    login = page.locator("text=Login")
    expect(login).to_be_visible()
    expect(login).to_have_attribute("href", "/user/login?location=en/Main%20Page")
    with page.expect_navigation():
        login.click()
    page.wait_for_url("http://localhost:8080/user/login?location=en/Main%20Page")

    # Make sure we end up on the login page.
    expect(page).to_have_title("Unnamed | Login")


def test_login_flow(page: Page):
    """Check that the login flow works."""
    page.goto("http://localhost:8080/user/login")

    # We run the test in developer-mode, as we lack credentials for SSOs.
    login = page.locator("text=Login as developer")
    expect(login).to_be_visible()
    with page.expect_navigation():
        login.click()
    page.wait_for_url("http://localhost:8080/user/login")

    # Fill in the developer-login form.
    page.locator("[name=username]").fill("test")
    with page.expect_navigation():
        page.locator("[type=submit]").click()

    # Make sure we end up on the main page while being logged in.
    expect(page).to_have_title("Unnamed | Unnamed's Wiki")
    logout = page.locator("text=Logout (test)")
    expect(logout).to_be_visible()

    # Now logout.
    with page.expect_navigation():
        logout.click()
    page.wait_for_url("http://localhost:8080/en/Main%20Page")
    expect(page.locator("text=Login")).to_be_visible()


@pytest.mark.parametrize("url", ["en/Main%20Page", "en/Main%20Page.mediawiki", "edit/en/Main%20Page"])
def test_logout(page: Page, login, url):
    """Check that logout works from every kind of page, and returns to the page itself."""
    page.goto(f"{URL}/{url}")
    with page.expect_navigation():
        page.locator("text=Logout (test)").click()
    page.wait_for_url(f"{URL}/en/Main%20Page")
    expect(page.locator("text=Login")).to_be_visible()
    assert "wiki_sid" not in _cookies(page)


def test_logout_image(page: Page, login):
    """Check that an image in a page can't log out who views it."""
    page.goto(f"{URL}/edit/en/LogoutImage")
    page.locator("[name=content]").fill('<img src="/user/logout" />')
    with page.expect_navigation():
        page.locator("[name=save]").click()

    with page.expect_response(f"{URL}/user/logout") as response:
        page.goto(f"{URL}/en/LogoutImage")
    assert response.value.status == 404

    page.reload()
    expect(page.locator("text=Logout (test)")).to_be_visible()


def test_login_after_login(page: Page, login):
    """Go to the login URL after being logged in."""
    page.goto("http://localhost:8080/user/login")
    page.wait_for_url("http://localhost:8080/en/")


def test_login_after_login_with_location(page: Page, login):
    """Go to the login URL after being logged in with a location query string."""
    page.goto("http://localhost:8080/user/login?location=en/Main%20Page")
    page.wait_for_url("http://localhost:8080/en/Main%20Page")


def test_login_special_characters_in_name(page: Page):
    """HTML and wikitext in the name of the user should be shown as text."""
    page.goto("http://localhost:8080/user/login")
    with page.expect_navigation():
        page.locator("text=Login as developer").click()

    # The developer-login doesn't decode the form, so send the name as-is.
    name = "<b id=injected>|}}{{content}}{{#if:1|yes|no}}"
    code = page.locator("[name=code]").get_attribute("value")
    page.request.post("http://localhost:8080/user/developer", data=f"username={name}&code={code}")

    for url in ("en/Main%20Page", "en/Main%20Page.mediawiki", "edit/en/Main%20Page", "License"):
        page.goto(f"http://localhost:8080/{url}")
        expect(page.locator("[action^='/user/logout']")).to_have_text(f"Logout ({name})")
        expect(page.locator("#injected")).to_have_count(0)


@pytest.mark.parametrize(
    "location, expected",
    [
        ("en/Main%20Page", "/en/Main%20Page"),
        ("en/Caf%C3%A9", "/en/Caf%C3%A9"),
        ("en/a;b, c", "/en/a;b,%20c"),
        ("en/" + "a" * 2000, "/en/" + "a" * 2000),
        # Too long to remember.
        ("en/" + "a" * 100000, "/"),
    ],
)
def test_login_location(page: Page, location, expected):
    """Check that the location is remembered during the login, unless it is too long."""
    response = _finish_login(page, _start_login(page, "developer", location))
    assert response.status == 302
    assert response.headers["location"] == expected


def test_login_location_is_file(page: Page):
    """Check that a file as location is ignored."""
    file = {"name": "a.txt", "mimeType": "text/plain", "buffer": b"a"}
    response = page.request.post(f"{URL}/user/login", multipart={"developer": "1", "location": file})
    assert response.status == 200


def test_login_location_invalid_unicode(page: Page):
    """Check that a location that can't be encoded doesn't give an error."""
    response = page.request.post(
        f"{URL}/user/login",
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=raw_unicode_escape"},
        data=b"developer=&location=\\udc80",
    )
    assert response.status == 200


def test_login_forgotten_after_use(page: Page):
    """Check that the browser forgets about a login once it is finished."""
    code = _start_login(page, "developer", "")
    assert "wiki_login" in _cookies(page)

    assert _finish_login(page, code).status == 302
    assert _cookies(page) == {"wiki_sid"}
    assert _finish_login(page, code).status == 400


def test_login_invalid_code(page: Page):
    """Check that a login with another code is refused, and doesn't cancel the real one."""
    code = _start_login(page, "developer", "")
    for invalid in ("", code[:-1], "0" * 32):
        assert _finish_login(page, invalid).status == 400
    assert _finish_login(page, code).status == 302


def test_login_cancel(page: Page):
    """Check that cancelling a login forgets about it."""
    callback = f"{URL}/user/github-callback?state={_start_login(page, 'github', 'License')}"

    response = page.request.get(callback, max_redirects=0)
    assert response.status == 302
    assert response.headers["location"] == "/License"
    assert _cookies(page) == set()
    assert page.request.get(callback, max_redirects=0).status == 400


def test_login_other_method(page: Page):
    """Check that a login can't be finished with another method than it was started with."""
    state = _start_login(page, "github", "")
    assert _finish_login(page, state).status == 400
    state = _start_login(page, "developer", "")
    assert page.request.get(f"{URL}/user/github-callback?state={state}", max_redirects=0).status == 400
