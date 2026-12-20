import os
import pytest
import subprocess
import time

from playwright.sync_api import Page, expect

BASE_URL = "http://localhost:8080"


def _save(page: Page, old_page: str, new_page: str = None, content: str = None):
    """Save a page via the edit form, optionally under another name."""
    page.goto(f"{BASE_URL}/edit/{old_page}")

    if new_page is not None:
        page.locator("[name=page]").fill(new_page)
    if content is not None:
        page.locator("[name=content]").fill(content)

    with page.expect_navigation():
        page.locator("[name=save]").click()


def _git(data_folder: str, *args) -> str:
    return subprocess.run(
        ["git", "--no-optional-locks", "-C", data_folder, *args], capture_output=True, check=True, text=True
    ).stdout


def _wait_for(condition):
    """Commits are done in the background; so wait for it to happen."""
    # Remote storages push after every commit, so there can be a long queue.
    for _ in range(1200):
        if condition():
            return
        time.sleep(0.1)
    raise AssertionError("Timeout while waiting for a commit")


def test_storage_create(page: Page, login):
    """Create the page the next tests try to rename."""
    _save(page, "en/Storage", content="Precious content")
    page.wait_for_url(f"{BASE_URL}/en/Storage")


@pytest.mark.parametrize(
    "name, error",
    [
        ("en/" + "a" * 246, "that is too long; it can be at most 245 bytes."),
        # Not too long in characters, but it is in bytes.
        ("en/" + "é" * 123, "that is too long; it can be at most 245 bytes."),
        ("en/" + "/".join(["a" * 200] * 6), "Page name is too long; it can be at most 1024 bytes."),
        ("en/Storage.mediawiki/Test", "contains a folder that ends with a file extension"),
        ("en/Storage.html/Test", "contains a folder that ends with a file extension"),
        ("File/en/Storage.png/Test.png", "contains a folder that ends with a file extension"),
    ],
    ids=["part", "bytes", "total", "mediawiki", "html", "image"],
)
def test_storage_rename_invalid_name(page: Page, login, data_folder, name, error):
    """Renaming to a name that cannot be stored keeps the page as it was."""
    _save(page, "en/Storage", name)
    expect(page.locator(f"text={error}")).to_be_visible()

    with open(f"{data_folder}/Page/en/Storage.mediawiki") as fp:
        assert fp.read() == "Precious content"


def test_storage_create_name_too_long(page: Page, login):
    """Creating a page with a name that is too long doesn't work either."""
    _save(page, f"en/{'a' * 246}", content="Too long")
    expect(page.locator("text=that is too long; it can be at most 245 bytes.")).to_be_visible()


def test_storage_create_longest_name(page: Page, login):
    """The longest name that is allowed can be stored, and viewed without login."""
    _save(page, f"en/{'a' * 245}", content="Longest name")
    page.wait_for_url(f"{BASE_URL}/en/{'a' * 245}")

    page.context.clear_cookies()
    page.goto(f"{BASE_URL}/en/{'a' * 245}")
    expect(page.locator("text=Longest name")).to_be_visible()


def test_storage_existing_folder_with_extension(page: Page, login, data_folder):
    """Pages in a folder with an extension can still be edited and renamed if they already exist."""
    os.makedirs(f"{data_folder}/Page/en/Old.html")
    with open(f"{data_folder}/Page/en/Old.html/Test.mediawiki", "w") as fp:
        fp.write("Old content")

    _save(page, "en/Old.html/Test", content="New content")
    page.wait_for_url(f"{BASE_URL}/en/Old.html/Test")
    _save(page, "en/Old.html/Test", "en/Old/Test")
    page.wait_for_url(f"{BASE_URL}/en/Old/Test")
    expect(page.locator("text=New content")).to_be_visible()


def test_storage_rename_casing(page: Page, login):
    """Renaming a page to another casing keeps the page."""
    _save(page, "en/Storage", "en/storage")
    page.wait_for_url(f"{BASE_URL}/en/storage")
    expect(page.locator("text=Precious content")).to_be_visible()


def test_storage_rename_casing_existing(page: Page, login, data_folder):
    """Renaming a page to another casing doesn't overwrite a page that already has that name."""
    with open(f"{data_folder}/Page/en/STORAGE.mediawiki", "w") as fp:
        fp.write("Other content")

    _save(page, "en/storage", "en/STORAGE")
    expect(page.locator('text=Page name "en/STORAGE" already exists.')).to_be_visible()

    with open(f"{data_folder}/Page/en/STORAGE.mediawiki") as fp:
        assert fp.read() == "Other content"
    os.unlink(f"{data_folder}/Page/en/STORAGE.mediawiki")


def test_storage_rename_file_to_new_folder(page: Page, login, data_folder):
    """An uploaded file can be moved to a folder that doesn't exist yet."""
    page.goto(f"{BASE_URL}/edit/File/en/Storage.png")
    page.locator("[name=file]").set_input_files("e2e/test.png")
    with page.expect_navigation():
        page.locator("[name=save]").click()
    page.wait_for_url(f"{BASE_URL}/File/en/Storage.png")

    _save(page, "File/en/Storage.png", "File/en/Storage/New.png")
    page.wait_for_url(f"{BASE_URL}/File/en/Storage/New.png")

    assert not os.path.exists(f"{data_folder}/File/en/Storage.png")
    with open(f"{data_folder}/File/en/Storage/New.png", "rb") as new, open("e2e/test.png", "rb") as original:
        assert new.read() == original.read()


def test_storage_rename_category_without_text(page: Page, login, data_folder):
    """A category without any text has no file, but can be renamed."""
    category = "[[Category:en/Storage Old]]"
    _save(page, "en/Storage Category", content=category)
    page.wait_for_url(f"{BASE_URL}/en/Storage%20Category")

    # Categories in use cannot be renamed via the form.
    response = page.request.post(
        f"{BASE_URL}/edit/Category/en/Storage Old",
        form={"page": "Category/en/Storage New", "content": "New text", "summary": "", "edit-nonce": "0", "save": "1"},
    )
    assert response.ok
    with open(f"{data_folder}/Category/en/Storage New.mediawiki") as fp:
        assert fp.read() == "New text"


@pytest.mark.parametrize("new_page", ["en/storage", "en/Storage Renamed"])
def test_storage_failed_write(page: Page, login, data_folder, new_page):
    """If writing fails, the existing page is not touched."""
    filename = f"{data_folder}/Page/en/storage.mediawiki"

    # With this charset, the content is a character that cannot be written.
    content = chr(92) + "ud800"
    response = page.request.post(
        f"{BASE_URL}/edit/en/storage",
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=unicode_escape"},
        data=f"content={content}&summary=&save=1&page={new_page}&edit-nonce={os.path.getmtime(filename)}",
    )
    assert response.status == 500

    with open(filename) as fp:
        assert fp.read() == "Precious content"
    assert not os.path.exists(f"{data_folder}/Page/en/Storage Renamed.mediawiki")
    assert not [name for name in os.listdir(os.path.dirname(filename)) if name.endswith(".tmp")]


def test_storage_failed_commit(page: Page, login, data_folder, server_log, request):
    """A commit that fails is tried again, and doesn't stop the server."""
    if request.config.getoption("--storage") == "local":
        pytest.skip("The local storage has no commits")

    def log_contains_failure():
        with open(server_log) as fp:
            return "Exception in git command" in fp.read()

    # Let earlier commits finish first.
    _wait_for(lambda: not _git(data_folder, "status", "--porcelain"))
    assert not log_contains_failure()

    # Git refuses to commit while this file exists.
    lock = f"{data_folder}/.git/index.lock"
    with open(lock, "x"):
        pass
    try:
        _save(page, "en/Storage Failed", content="This commit fails")
        page.wait_for_url(f"{BASE_URL}/en/Storage%20Failed")
        _wait_for(log_contains_failure)
    finally:
        os.unlink(lock)

    _save(page, "en/Storage Next", content="This commit works")
    page.wait_for_url(f"{BASE_URL}/en/Storage%20Next")
    _wait_for(lambda: not _git(data_folder, "status", "--porcelain"))

    log = _git(data_folder, "log", "-2", "--format=%an: %s", "--name-only").splitlines()
    assert [line for line in log if line] == [
        "test: new page: en/Storage Next",
        "Page/en/Storage Next.mediawiki",
        "Librarian: retry: changes of earlier commits that failed",
        "Page/en/Storage Failed.mediawiki",
    ]
