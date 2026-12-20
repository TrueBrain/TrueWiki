import os
import pytest
import subprocess

from playwright.sync_api import Page, expect

BASE_URL = "http://localhost:8080"

FETCH_SCRIPT = """
import sys
from truewiki.storage.github import OutOfProcessStorage

OutOfProcessStorage(("test", "test@localhost"), sys.argv[1], None, None).fetch_latest("main")
"""


@pytest.fixture
def outside(data_folder, tmp_path):
    """Put symlinks in the data folder that point to files and folders that should not be accessible."""
    (tmp_path / "folder").mkdir()
    (tmp_path / "file.txt").write_text("Outside content")
    (tmp_path / "folder" / "Test.mediawiki").write_text("Outside content")

    links = {
        f"{data_folder}/Page/en/Symlink File.mediawiki": tmp_path / "file.txt",
        f"{data_folder}/Page/en/Symlink Folder": tmp_path / "folder",
        f"{data_folder}/Page/en/Symlink Git.mediawiki": "../../.git/config",
        f"{data_folder}/Page/en/Symlink Inside.mediawiki": "Symlink Target.mediawiki",
    }
    if not os.path.exists(f"{data_folder}/.git"):
        # With local storage there is no repository, so make sure there is something to find.
        os.makedirs(f"{data_folder}/.git")
        with open(f"{data_folder}/.git/config", "w") as fp:
            fp.write("[core]")
    target = f"{data_folder}/Page/en/Symlink Target.mediawiki"
    with open(target, "w") as fp:
        fp.write("Inside content")
    for name, destination in links.items():
        os.symlink(destination, name)

    yield tmp_path

    for name in (*links, target):
        if os.path.islink(name) or name == target:
            os.unlink(name)


@pytest.mark.parametrize("extension", ["", ".mediawiki"], ids=["page", "source"])
def test_symlink_read(page: Page, outside, extension):
    """Symlinks to something outside the data folder, or to its .git folder, are not followed."""
    for name in ("File", "Folder/Test", "Git"):
        response = page.request.get(f"{BASE_URL}/en/Symlink {name}{extension}")
        assert response.status == 404
        assert "Outside content" not in response.text()
        assert "[core]" not in response.text()

    response = page.request.get(f"{BASE_URL}/en/Symlink Inside{extension}")
    assert response.status == 200
    assert "Inside content" in response.text()


def test_symlink_listing(page: Page, outside):
    """Symlinks that are not followed are not listed either."""
    page.goto(f"{BASE_URL}/Folder/Page/en/Main Page")
    expect(page.locator("text=Symlink Inside").first).to_be_visible()
    for name in ("File", "Folder", "Git"):
        expect(page.locator(f"text=Symlink {name}")).to_have_count(0)


def test_symlink_write(page: Page, login, outside, data_folder):
    """Saving a page never writes to something outside the data folder."""
    page.goto(f"{BASE_URL}/edit/en/Symlink File")
    page.locator("[name=content]").fill("New content")
    with page.expect_navigation():
        page.locator("[name=save]").click()
    assert (outside / "file.txt").read_text() == "Outside content"
    assert not os.path.islink(f"{data_folder}/Page/en/Symlink File.mediawiki")

    response = page.request.post(
        f"{BASE_URL}/edit/en/Symlink Folder/New",
        form={"content": "New", "summary": "", "save": "1", "page": "en/Symlink Folder/New", "edit-nonce": "0"},
    )
    assert response.status == 500
    assert os.listdir(outside / "folder") == ["Test.mediawiki"]


def test_symlink_favicon(page: Page):
    """The configuration cannot point to a favicon outside the data folder."""
    assert page.request.get(f"{BASE_URL}/favicon.ico").status == 404


def test_symlink_fetch(tmp_path):
    """Symlinks in a remote repository become normal files, also if an older version already created them."""

    def git(folder, *args):
        command = ["git", "-C", str(folder), "-c", "user.name=test", "-c", "user.email=test@localhost", *args]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout

    def fetch():
        subprocess.run(["coverage", "run", str(script), str(data)], check=True)

    script = tmp_path / "fetch.py"
    script.write_text(FETCH_SCRIPT)
    (tmp_path / "secret").write_text("Outside content")
    remote = tmp_path / "remote"
    remote.mkdir()
    git(remote, "init", "-b", "main")
    (remote / "old").symlink_to(tmp_path / "secret")
    git(remote, "add", "-A")
    git(remote, "commit", "-m", "old")

    data = tmp_path / "data"
    git(tmp_path, "-c", "core.symlinks=true", "clone", str(remote), str(data))
    assert (data / "old").is_symlink()

    fetch()
    assert not (data / "old").is_symlink()
    assert (data / "old").read_text() == str(tmp_path / "secret")

    (remote / "new").symlink_to(tmp_path / "secret")
    git(remote, "add", "-A")
    git(remote, "commit", "-m", "new")
    fetch()
    assert not (data / "new").is_symlink()
    assert (data / "new").read_text() == str(tmp_path / "secret")
    assert git(data, "status", "--porcelain") == ""
    assert (tmp_path / "secret").read_text() == "Outside content"
