import os
import pytest

from playwright.sync_api import Page, expect

BASE_URL = "http://localhost:8080"

USED_PAGES = ["File/en/Rename.png", "Template/en/Rename", "Category/en/Rename", "en/Rename"]


def _save(page: Page, name: str, content: str, file: str = None):
    """Save a page via the edit form."""
    page.goto(f"{BASE_URL}/edit/{name}")
    page.locator("[name=content]").fill(content)
    if file:
        page.locator("[name=file]").set_input_files(file)
    with page.expect_navigation():
        page.locator("[name=save]").click()
    page.wait_for_url(f"{BASE_URL}/{name.replace(' ', '%20')}")


def _post_rename(page: Page, old_page: str, new_page: str):
    """Rename a page without using the form, as the form doesn't allow it for pages that are used."""
    page.goto(f"{BASE_URL}/edit/{old_page}")
    nonce = page.locator("[name=edit-nonce]").get_attribute("value")

    return page.request.post(
        f"{BASE_URL}/edit/{old_page}",
        form={"page": new_page, "content": "Renamed", "summary": "", "edit-nonce": nonce, "save": "1"},
    )


def _filename(data_folder: str, name: str) -> str:
    if name.startswith("en/"):
        name = f"Page/{name}"
    return f"{data_folder}/{name}.mediawiki"


def test_rename_create(page: Page, login):
    """Create the pages the next tests try to rename, and a page that uses them."""
    for name in USED_PAGES:
        _save(page, name, "Original", file="e2e/test.png" if name.startswith("File/") else None)

    _save(page, "en/Rename User", "[[File:en/Rename.png]] {{en/Rename}} [[:Category:en/Rename]] [[en/Rename]]")


@pytest.mark.parametrize("old_page", USED_PAGES)
@pytest.mark.parametrize("casing", [False, True], ids=["name", "casing"])
def test_rename_used_page(page: Page, login, data_folder, old_page, casing):
    """A page that is used by another page cannot be renamed, not even without using the form."""
    new_page = old_page.replace("Rename", "rename" if casing else "Other")

    response = _post_rename(page, old_page, new_page)
    expect(page.locator("text=Pages cannot be renamed if they are used by other pages.")).to_be_visible()
    assert "Cannot rename page as other pages depend on it." in response.text()

    with open(_filename(data_folder, old_page)) as fp:
        assert fp.read() == "Original"
    assert os.path.basename(_filename(data_folder, new_page)) not in os.listdir(
        os.path.dirname(_filename(data_folder, new_page))
    )


@pytest.mark.parametrize("name", USED_PAGES)
def test_rename_edit_used_page(page: Page, login, data_folder, name):
    """A page that is used by another page can still be edited."""
    _save(page, name, "Edited")

    with open(_filename(data_folder, name)) as fp:
        assert fp.read() == "Edited"


def test_rename_unused_page(page: Page, login, data_folder):
    """Once a page is no longer used, it can be renamed."""
    _save(page, "en/Rename User", "Nothing is used")

    response = _post_rename(page, "File/en/Rename.png", "File/en/Other.png")
    assert response.url == f"{BASE_URL}/File/en/Other.png"
    assert not os.path.exists(f"{data_folder}/File/en/Rename.png")
    assert os.path.exists(f"{data_folder}/File/en/Other.png")
