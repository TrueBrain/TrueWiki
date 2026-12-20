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
        "test: new page: en/Storage Failed",
        "Page/en/Storage Failed.mediawiki",
    ]


def test_storage_failed_commit_with_next_waiting(page: Page, login, data_folder, request):
    """If a commit fails, its changes don't end up in a commit that was already waiting."""
    if request.config.getoption("--storage") == "local":
        pytest.skip("The local storage has no commits")

    _wait_for(lambda: not _git(data_folder, "status", "--porcelain"))

    # A hook that runs after the files are added to the index, and fails the
    # commit once we tell it to.
    hook = f"{data_folder}/.git/hooks/pre-commit"
    started = f"{data_folder}/.git/e2e-started"
    release = f"{data_folder}/.git/e2e-release"
    os.makedirs(os.path.dirname(hook), exist_ok=True)
    with open(hook, "x") as fp:
        fp.write("#!/bin/sh\ntouch .git/e2e-started\nwhile [ ! -e .git/e2e-release ]; do sleep 0.1; done\nexit 1\n")
    os.chmod(hook, 0o700)
    try:
        _save(page, "en/Storage First", content="This commit fails")
        _wait_for(lambda: os.path.exists(started))
        _save(page, "en/Storage Second", content="This commit is waiting")
    finally:
        os.unlink(hook)
        with open(release, "x"):
            pass

    _wait_for(lambda: "en/Storage Second" in _git(data_folder, "log", "-1", "--format=%s"))
    _save(page, "en/Storage Third", content="This commit triggers the retry")
    _wait_for(lambda: not _git(data_folder, "status", "--porcelain"))

    log = _git(data_folder, "log", "-3", "--format=%an: %s", "--name-only").splitlines()
    assert [line for line in log if line] == [
        "test: new page: en/Storage Third",
        "Page/en/Storage Third.mediawiki",
        "test: new page: en/Storage First",
        "Page/en/Storage First.mediawiki",
        "test: new page: en/Storage Second",
        "Page/en/Storage Second.mediawiki",
    ]


def test_storage_edit_with_commit_waiting(page: Page, login, data_folder, request):
    """If a page is edited again before the first edit is committed, both edits are in the history."""
    if request.config.getoption("--storage") == "local":
        pytest.skip("The local storage has no commits")

    _save(page, "en/Storage Twice", content="Original")
    _wait_for(lambda: not _git(data_folder, "status", "--porcelain"))

    # Keep a commit busy, so the next commits have to wait.
    hook = f"{data_folder}/.git/hooks/pre-commit"
    started = f"{data_folder}/.git/e2e-twice-started"
    release = f"{data_folder}/.git/e2e-twice-release"
    os.makedirs(os.path.dirname(hook), exist_ok=True)
    with open(hook, "x") as fp:
        fp.write("#!/bin/sh\ntouch .git/e2e-twice-started\n")
        fp.write("while [ ! -e .git/e2e-twice-release ]; do sleep 0.1; done\n")
    os.chmod(hook, 0o700)
    try:
        _save(page, "en/Storage Busy", content="Busy")
        _wait_for(lambda: os.path.exists(started))

        _save(page, "en/Storage Twice", content="First edit")
        page.context.clear_cookies()
        page.goto(f"{BASE_URL}/user/login")
        with page.expect_navigation():
            page.locator("text=Login as developer").click()
        code = page.locator("[name=code]").get_attribute("value")
        page.request.post(f"{BASE_URL}/user/developer", data=f"username=other&code={code}")
        _save(page, "en/Storage Twice", content="Second edit")
        _save(page, "en/Storage Twice", "en/Storage Twice Renamed", content="Third edit")
    finally:
        with open(release, "x"):
            pass
        _wait_for(lambda: not _git(data_folder, "status", "--porcelain"))
        os.unlink(hook)

    log = _git(data_folder, "log", "-3", "--format=%an: %s", "--name-only", "--no-renames").splitlines()
    assert [line for line in log if line] == [
        "other: renamed: en/Storage Twice -> en/Storage Twice Renamed",
        "Page/en/Storage Twice Renamed.mediawiki",
        "Page/en/Storage Twice.mediawiki",
        "other: modified: en/Storage Twice",
        "Page/en/Storage Twice.mediawiki",
        "test: modified: en/Storage Twice",
        "Page/en/Storage Twice.mediawiki",
    ]
    assert _git(data_folder, "show", "HEAD:Page/en/Storage Twice Renamed.mediawiki") == "Third edit"
    assert _git(data_folder, "show", "HEAD~1:Page/en/Storage Twice.mediawiki") == "Second edit"
    assert _git(data_folder, "show", "HEAD~2:Page/en/Storage Twice.mediawiki") == "First edit"


@pytest.mark.parametrize(
    "name, author",
    [("Ann <ann> \n\0 Smith", "Ann ann Smith"), ("<>", "unknown")],
    ids=["some", "only"],
)
def test_storage_author_special_characters(page: Page, data_folder, request, name, author):
    """Characters that git doesn't allow in the name of an author are removed."""
    if request.config.getoption("--storage") == "local":
        pytest.skip("The local storage has no commits")

    page.goto(f"{BASE_URL}/user/login")
    with page.expect_navigation():
        page.locator("text=Login as developer").click()
    # The developer-login doesn't decode the form, so send the name as-is.
    code = page.locator("[name=code]").get_attribute("value")
    page.request.post(f"{BASE_URL}/user/developer", data=f"username={name}&code={code}")

    new_page = f"en/Storage Author {author}"
    _save(page, new_page, content="Content")
    _wait_for(lambda: not _git(data_folder, "status", "--porcelain"))
    assert _git(data_folder, "log", "-1", "--format=%an: %s").strip() == f"{author}: new page: {new_page}"


def test_storage_summary_invalid_unicode(page: Page, login, data_folder, request):
    """A summary with a character that git cannot store doesn't make the commit fail."""
    if request.config.getoption("--storage") == "local":
        pytest.skip("The local storage has no commits")

    # With this charset, the summary is a character that cannot be encoded.
    summary = chr(92) + "ud800"
    response = page.request.post(
        f"{BASE_URL}/edit/en/Storage Summary",
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=unicode_escape"},
        data=f"content=Content&summary={summary}&save=1&page=en/Storage Summary&edit-nonce=0",
    )
    assert response.ok
    _wait_for(lambda: not _git(data_folder, "status", "--porcelain"))

    log = _git(data_folder, "log", "-1", "--format=%an: %B").split()
    assert " ".join(log) == "test: new page: en/Storage Summary User Summary: ?"
