from playwright.sync_api import Page, expect


def test_preview_page(page: Page, login):
    """Edit a page, and check preview. Make sure original content is unchanged."""
    create = page.locator("text=Edit Page")
    expect(create).to_be_visible()
    with page.expect_navigation():
        create.click()
    page.wait_for_url("http://localhost:8080/edit/en/Main%20Page")

    expect(page.locator("text=My Third Edit")).to_be_visible()

    page.locator("[name=content]").fill("My Preview Edit")
    with page.expect_navigation():
        page.locator("[name=preview]").click()
    page.wait_for_url("http://localhost:8080/edit/en/Main%20Page")

    expect(page.locator("text=This is a preview. Changes have not yet been saved.")).to_be_visible()
    expect(page.locator('p:has-text("My Preview Edit")')).to_be_visible()
    expect(page.locator('textarea:has-text("My Preview Edit")')).to_be_visible()

    # Make sure the actual page isn't changed.
    page.goto("http://localhost:8080/en/Main%20Page")
    expect(page.locator("text=My Third Edit")).to_be_visible()


def test_preview_summary_single_line(page: Page, login):
    """A summary is always a single line, also if the request didn't come from our form."""
    response = page.request.post(
        "http://localhost:8080/edit/en/Main%20Page",
        form={
            "content": "My Preview Edit",
            "summary": "  First\r\n\r\nCo-authored-by: Second\tThird\x00Fourth\n",
            "edit-nonce": "0",
            "preview": "Preview",
        },
    )
    assert response.status == 200

    page.set_content(response.text())
    expect(page.locator("[name=summary]")).to_have_value("First Co-authored-by: Second Third Fourth")


def test_preview_invalid_slash(page: Page, login):
    """You cannot name a page ending with a slash."""
    edit = page.locator("text=Edit Page")
    expect(edit).to_be_visible()
    with page.expect_navigation():
        edit.click()
    page.wait_for_url("http://localhost:8080/edit/en/Main%20Page")

    page.locator("[name=page]").fill("en/Main Page/")
    with page.expect_navigation():
        page.locator("[name=preview]").click()
    page.wait_for_url("http://localhost:8080/edit/en/Main%20Page")

    expect(page.locator('text=Page name "en/Main Page/" cannot end with a "/".')).to_be_visible()


def test_preview_html_in_fields(page: Page, login):
    """HTML and wikitext in the page name and summary should be shown as text."""
    page.goto("http://localhost:8080/edit/en/Main%20Page")

    name = 'en/"><form id=injected>|}}{{page}}'
    summary = '"><form id=injected>{{page}}'
    page.locator("[name=page]").fill(name)
    page.locator("[name=summary]").fill(summary)
    with page.expect_navigation():
        page.locator("[name=preview]").click()
    page.wait_for_url("http://localhost:8080/edit/en/Main%20Page")

    expect(page.locator(f"main li:has-text('Page name \"{name}\" contains')")).to_be_visible()
    expect(page.locator("[name=page]")).to_have_value(name)
    expect(page.locator("[name=summary]")).to_have_value(summary)
    expect(page.locator("#injected")).to_have_count(0)


def test_preview_cannot_cover_site(page: Page, login):
    """Content with an absolute position should not cover anything outside the content."""
    page.goto("http://localhost:8080/edit/en/Cover")

    page.locator("[name=content]").fill(
        '<div style="position: absolute; top: 0; left: 0; width: 5000px; height: 5000px; background: red">Cover</div>'
    )
    with page.expect_navigation():
        page.locator("[name=preview]").click()
    page.wait_for_url("http://localhost:8080/edit/en/Cover")

    # A trial click fails if something else would receive the click.
    page.locator("#preview").click(trial=True)
    page.locator("text=Logout").click(trial=True)
    with page.expect_navigation():
        page.locator("[name=save]").click()
    page.wait_for_url("http://localhost:8080/en/Cover")

    page.locator("#pagename").click(trial=True)
    page.locator("text=Logout").click(trial=True)
    page.locator("#content-footer").click(trial=True)


def test_preview_ifexist_outside_storage(page: Page, login, data_folder):
    """#ifexist should never tell if something outside the storage exists."""
    with open(f"{data_folder}/../outside.mediawiki", "w"):
        pass

    expected = {
        "en/Main Page": "yes",
        "Folder/Page/en/Main Page": "yes",
        "en/Does Not Exist": "no",
        # These all exist on disk, but outside the storage.
        "../../outside": "no",
        "en/../../../outside": "no",
        "Template/../../outside": "no",
        "Category/../../outside": "no",
        "File/../../outside": "no",
        "Folder/../static/Main Page": "no",
        "Category/../../static/Main Page": "no",
        "File/../../static/Main Page": "no",
    }
    response = page.request.post(
        "http://localhost:8080/edit/en/Main%20Page",
        form={
            "content": "\n\n".join(f"Result: {{{{#ifexist:{title}|yes|no}}}}" for title in expected),
            "summary": "",
            "edit-nonce": "0",
            "preview": "Preview",
        },
    )
    assert response.status == 200

    page.set_content(response.text())
    results = page.locator("p:has-text('Result: ')").all_inner_texts()
    assert dict(zip(expected, results, strict=True)) == {
        title: f"Result: {result}" for title, result in expected.items()
    }
