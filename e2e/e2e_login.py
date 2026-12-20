from playwright.sync_api import Page, expect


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
        expect(page.locator("[href^='/user/logout']")).to_have_text(f"Logout ({name})")
        expect(page.locator("#injected")).to_have_count(0)
