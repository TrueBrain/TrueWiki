import json
import pytest
import subprocess

# The server of the other tests can't be used here: a reload drops commits that
# are not pushed yet. So use the storage directly, with a local repository as remote.
SCRIPT = """
import asyncio
import importlib
import json
import os
import sys
from truewiki import metadata
from truewiki.storage import git, local

name, scenario, folder, remote = sys.argv[1:]
module = importlib.import_module(f"truewiki.storage.{name}")


class User:
    def __init__(self, name):
        self.name = name

    def get_git_author(self):
        return self.name, f"{self.name}@localhost"


class Storage(module.Storage):
    after_checkout = None

    def _reload_done(self):
        # The files on disk are replaced, but the server doesn't know that yet.
        if self.after_checkout:
            self.after_checkout()
        super()._reload_done()


def save(storage, user, **files):
    for filename, content in files.items():
        if content is None:
            storage.file_remove(filename)
        else:
            storage.file_write(filename, content)
    storage.commit(User(user), f"edit {' '.join(files)}")


async def finish():
    while len(asyncio.all_tasks()) > 1:
        await asyncio.sleep(0.01)


async def main():
    storage = Storage()
    storage.prepare()
    storage.reload()
    await finish()
    save(storage, "setup", first="original", second="original")
    await finish()

    result = None
    if scenario == "overwritten":
        # The edits are on disk before the reload starts, and their commits wait for it.
        storage.reload()
        save(storage, "alice", first="alice")
        save(storage, "bob", first="bob", new="bob")
        save(storage, "bob", second=None)
        await finish()
    elif scenario == "kept":

        def edit():
            save(storage, "alice", first="alice")
            save(storage, "bob", first="bob")

        storage.after_checkout = edit
        storage.reload()
        await finish()
    elif scenario == "unchanged":
        before = os.stat(f"{folder}/first")
        storage.reload()
        await finish()
        after = os.stat(f"{folder}/first")
        result = (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)

    if scenario != "unchanged":
        # The storage still works after this.
        storage.after_checkout = None
        save(storage, "carol", last="carol")
        await finish()
    print(json.dumps(result))


metadata.load_metadata = lambda: None
git.GIT_USERNAME, git.GIT_EMAIL = "test", "test@localhost"
local.STORAGE_FOLDER = folder
setattr(module, f"_{name}_url", remote)
setattr(module, f"_{name}_branch", "main")

# Every git command runs in a new process, which imports this script again.
if __name__ == "__main__":
    asyncio.run(main())
"""


def _git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture(params=["github", "gitlab"])
def run(request, tmp_path):
    """Give a function to run a scenario; it returns the result, the data folder and the history on the remote."""

    def run(scenario):
        script = tmp_path / "reload.py"
        script.write_text(SCRIPT)
        data = tmp_path / "data"
        remote = tmp_path / "remote"
        _git(tmp_path, "init", "--bare", "-b", "main", str(remote))

        command = ["coverage", "run", str(script), request.param, scenario, str(data), str(remote)]
        output = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True, timeout=60).stdout

        assert _git(data, "status", "--porcelain") == ""
        assert _git(data, "rev-parse", "HEAD") == _git(remote, "rev-parse", "main")
        # The first commit is the empty one that creates the repository.
        history = _git(remote, "log", "--reverse", "--format=%an: %s", "main").splitlines()[1:]
        return json.loads(output), data, history

    return run


def test_storage_reload_overwrites_edit(run):
    """Edits that are overwritten by a reload are not committed, as they are not on disk either."""
    _, data, history = run("overwritten")

    assert history == ["setup: edit first second", "carol: edit last"]
    assert (data / "first").read_text() == "original"
    assert (data / "second").read_text() == "original"
    assert not (data / "new").exists()


def test_storage_reload_keeps_edit(run):
    """Edits that are not overwritten by a reload are all committed, each with their own content."""
    _, data, history = run("kept")

    assert history == ["setup: edit first second", "alice: edit first", "bob: edit first", "carol: edit last"]
    assert _git(data, "show", "HEAD~2:first") == "alice"
    assert _git(data, "show", "HEAD~1:first") == "bob"
    assert (data / "first").read_text() == "bob"


def test_storage_reload_unchanged_file(run):
    """A reload doesn't write files that didn't change, as that gives an edit conflict to users who are editing."""
    unchanged, _, _ = run("unchanged")

    assert unchanged
