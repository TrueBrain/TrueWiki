from playwright.sync_api import Page, expect


def test_source_page(page: Page):
    """Check if we can view the source page of the main page."""
    page.goto("http://localhost:8080/")

    source = page.locator("text=View Source")
    expect(source).to_be_visible()
    with page.expect_navigation():
        source.click()
    page.wait_for_url("http://localhost:8080/en/Main%20Page.mediawiki")

    expect(
        page.locator("text=You do not have permission to edit this page, because you are not logged in.")
    ).to_be_visible()
    expect(page.locator("textarea")).to_have_text(
        "[[Translation:en/Main Page]]\nMy Third Edit\n\n[[Category:en/MyPages]]\n{{en/Summary}}"
        "\n{{Page:en/Empty}}\n[[File:en/Test.png]]\n[[Media:en/Test.png]]"
    )
    expect(page.locator("text=My Third Edit")).to_be_visible()

    expect(page.locator("text=No templates used")).not_to_be_visible()
    expect(page.locator("text=Not used on any page")).to_be_visible()

    # Entries of the templates.
    expect(page.locator('a:has-text("Summary")')).to_be_visible()


def test_source_template(page: Page):
    """Check if we can view the source page of a template."""
    page.goto("http://localhost:8080/Template/en/Summary")

    source = page.locator("text=View Source")
    expect(source).to_be_visible()
    with page.expect_navigation():
        source.click()
    page.wait_for_url("http://localhost:8080/Template/en/Summary.mediawiki")

    expect(
        page.locator("text=You do not have permission to edit this page, because you are not logged in.")
    ).to_be_visible()
    expect(page.locator("textarea")).to_have_text("My First Template\n[[Category:en/MyTemplates]]")
    expect(page.locator("text=No templates used")).to_be_visible()
    expect(page.locator("text=Not used on any page")).not_to_be_visible()

    # Entries of the "used on pages".
    expect(page.locator("main >> text=Unnamed's Wiki")).to_be_visible()
    expect(page.locator("main >> text=Main Page2")).to_be_visible()


def test_source_page_non_existing(page: Page):
    """Validate we can view non-existing pages."""
    page.goto("http://localhost:8080/en/NonExistingPage.mediawiki")

    expect(
        page.locator("text=You do not have permission to edit this page, because you are not logged in.")
    ).to_be_visible()
    expect(page.locator("textarea")).to_be_empty()


def test_source_page_wrong_casing(page: Page):
    """Page with different casing should suggest to redirect."""
    page.goto("http://localhost:8080/en/main%20page2.mediawiki")

    expect(page.locator('text="en/main page2" does not exist; did you mean Main Page2?')).to_be_visible()


def test_source_page_invalid(page: Page):
    """Requesting source of an invalid page."""
    page.goto("http://localhost:8080/Main%20Page.mediawiki")

    expect(page.locator('text=Page name "Main Page" is missing either a language or a namespace.')).to_be_visible()


def test_source_page_html_in_name(page: Page):
    """HTML in the name of a page should be shown as text."""
    page.goto("http://localhost:8080/en/<form id=injected>.mediawiki")

    expect(page.locator('text=Page name "en/<form id=injected>" contains "<", which is not allowed.')).to_be_visible()
    expect(page.locator("#injected")).to_have_count(0)


def test_page_html_in_language(page: Page):
    """HTML in the language of a page should not end up in the search form."""
    page.goto('http://localhost:8080/"><form id=injected>/Page')

    expect(
        page.locator('text=Page name ""><form id=injected>/Page" contains "<", which is not allowed.')
    ).to_be_visible()
    expect(page.locator("#injected")).to_have_count(0)
    expect(page.locator("[name=language]")).to_have_count(0)


def test_page_html_in_namespace_language(page: Page):
    """HTML in the language of a namespaced page should not end up in the breadcrumbs."""
    for namespace in ("Category", "File", "Folder/Page", "Template"):
        page.goto(f'http://localhost:8080/{namespace}/"><form id=injected>/Page')

        expect(page.locator('text=contains "<", which is not allowed.')).to_be_visible()
        expect(page.locator("#injected")).to_have_count(0)


def test_source_html_in_template_namespace(page: Page, login):
    """HTML in the namespace of a template should not end up in the list of templates."""
    page.goto("http://localhost:8080/edit/en/TemplateNamespace")

    page.locator("[name=content]").fill("{{a{{#if:1|<form id=injected>}}:en/Summary}}")
    with page.expect_navigation():
        page.locator("[name=preview]").click()
    page.wait_for_url("http://localhost:8080/edit/en/TemplateNamespace")

    error = page.locator("li:has-text('Namespace \"a<form id=injected>\" is an unknown namespace (template')")
    expect(error).to_be_visible()
    expect(page.locator("text=No templates used")).to_be_visible()
    expect(page.locator("#injected")).to_have_count(0)

    with page.expect_navigation():
        page.locator("[name=save]").click()
    page.wait_for_url("http://localhost:8080/en/TemplateNamespace")

    page.goto("http://localhost:8080/en/TemplateNamespace.mediawiki")
    expect(error).to_be_visible()
    expect(page.locator("text=No templates used")).to_be_visible()
    expect(page.locator("#injected")).to_have_count(0)


def test_source_template_special_characters(page: Page, login):
    """Links to templates with special characters in their name should work."""
    page.goto("http://localhost:8080/edit/en/TemplateNamespace")

    page.locator("[name=content]").fill("{{en/A&B's}}")
    with page.expect_navigation():
        page.locator("[name=save]").click()
    page.wait_for_url("http://localhost:8080/en/TemplateNamespace")

    page.goto("http://localhost:8080/en/TemplateNamespace.mediawiki")
    link = page.locator('main li a:has-text("A&B\'s")')
    expect(link).to_have_attribute("href", "/Template/en/A%26B%27s")


def test_page_wikilink_in_name(page: Page):
    """A wikilink in the name of a page should be shown as text."""
    page.goto("http://localhost:8080/en/[[en/Main Page2]]")

    expect(page.locator('text=Page name "en/[[en/Main Page2]]" contains "[", which is not allowed.')).to_be_visible()


def test_page_wrong_casing_link(page: Page):
    """The suggestion for a page with different casing should be a link."""
    page.goto("http://localhost:8080/en/main%20page2")

    with page.expect_navigation():
        page.locator("main >> a:has-text('Main Page2')").click()
    page.wait_for_url("http://localhost:8080/en/Main%20Page2")
