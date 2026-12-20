import asyncio
import click
import git
import logging
import multiprocessing
import os
import stat
import sys
import unicodedata

from concurrent import futures
from gitdb import IStream
from io import BytesIO
from openttd_helpers import click_helper
from typing import Dict, NamedTuple, Optional, Tuple

from . import local

log = logging.getLogger(__name__)

GIT_USERNAME = None
GIT_EMAIL = None

GIT_BUSY = asyncio.Lock()


def clean_author(value):
    """Remove what git cannot store in the name or email of an author."""
    value = "".join(
        " " if letter in "<>" or unicodedata.category(letter) in ("Cc", "Cs") else letter for letter in value or ""
    )
    return " ".join(value.split()) or "unknown"


class FileVersion(NamedTuple):
    mode: int
    content: bytes


class Commit(NamedTuple):
    sequence: int
    git_author: Tuple[str, str]
    message: str
    # The files as they were when the user saved them; None if it was removed.
    files: Dict[str, Optional[FileVersion]]


class OutOfProcessStorage:
    def __init__(self, git_commiter, folder, ssh_command, ask_pass):
        self._git_commiter = git_commiter
        self._folder = folder
        self._ssh_command = ssh_command
        self._ask_pass = ask_pass
        self._git = git.Repo(self._folder)

    def commit(self, commits):
        exception = None
        for commit in commits:
            try:
                self._commit(*commit)
            except Exception as e:
                # Don't leave any files in the index, as the next commit,
                # possibly of another user, would include them. This doesn't
                # touch the files on disk.
                self._git.git.reset()
                exception = e

        # If one fails, they are all tried again. That is fine for those that
        # worked, as there is nothing left to commit for them.
        if exception:
            raise exception
        return True

    def _commit(self, sequence, git_author, commit_message, files):
        # We run this in a separate process, because GitPython is blocking.
        # And something like "git push" can take 4+ seconds. This would be
        # annoying for the end-user. But by delegating it to its own process,
        # the files on disk can already be changed by a newer edit, possibly of
        # another user. So never look at the files on disk here; only use the
        # version that is part of this commit.

        blobs = []
        for filename, version in files.items():
            if version is not None:
                stream = IStream("blob", len(version.content), BytesIO(version.content))
                binsha = self._git.odb.store(stream).binsha
                blobs.append(git.Blob(self._git, binsha, version.mode, filename))
        if blobs:
            self._git.index.add(blobs)

        for filename, version in files.items():
            if version is None:
                try:
                    self._git.index.remove(filename)
                except git.exc.GitCommandError:
                    # The file was already removed or never existed.
                    pass

        # The user didn't change anything, or an earlier commit already contains
        # these changes. Don't make an empty commit.
        if not self._git.index.diff("HEAD"):
            return

        git_author = git.Actor(*git_author)

        self._git.index.commit(
            commit_message,
            author=git_author,
            committer=git.Actor(*self._git_commiter),
        )


def check_for_exception(task):
    exception = task.exception()
    if exception and not isinstance(exception, asyncio.exceptions.CancelledError):
        log.exception("Exception in git command", exc_info=exception)

        # We terminate the application, as this is a real problem from which we
        # cannot recover cleanly. This is needed, as we run in a co-routine, and
        # there is no other way to notify the main thread we are terminating.
        sys.exit(1)


class Storage(local.Storage):
    out_of_process_class = OutOfProcessStorage

    def __init__(self, ssh_command=None, ask_pass=None):
        super().__init__()

        self._ssh_command = ssh_command
        self._ask_pass = ask_pass

        # Files touched since the last commit, and whether they should exist.
        self._files = {}
        self._commit_sequence = 0
        # The last commit that changed a file. Only the latest version of a file
        # is on disk, so no other commit should include it when it is retried.
        self._file_owner = {}
        # Commits that are waiting for their turn, or are being made.
        self._commits_waiting = []
        # Commits that failed; these are retried on the next commit.
        self._commits_failed = []

    def prepare(self):
        super().prepare()

        try:
            self._git = git.Repo(self.folder)
        except git.exc.NoSuchPathError:
            self._git = self._init_repository()
        except git.exc.InvalidGitRepositoryError:
            self._git = self._init_repository()
        return self._git

    def _init_repository(self):
        _git = git.Repo.init(self.folder)
        # Always make sure there is a commit in the working tree, otherwise
        # HEAD is invalid, which results in other nasty problems.
        _git.index.commit(
            "initialize: empty commit",
            author=git.Actor(GIT_USERNAME, GIT_EMAIL),
            committer=git.Actor(GIT_USERNAME, GIT_EMAIL),
        )

        # Import any file in the data directory.
        if _git.untracked_files:
            for filename in _git.untracked_files:
                _git.index.add(filename)
            _git.index.commit(
                "initialize: import existing files",
                author=git.Actor(GIT_USERNAME, GIT_EMAIL),
                committer=git.Actor(GIT_USERNAME, GIT_EMAIL),
            )

        return _git

    async def _run_out_of_process_async(self, folder, ssh_command, ask_pass, callback, error_callback, func, *args):
        await GIT_BUSY.acquire()

        try:
            out_of_process = self.out_of_process_class((GIT_USERNAME, GIT_EMAIL), folder, ssh_command, ask_pass)

            # Run the reload in a new process, so we don't block the rest of the
            # server while doing this job.
            loop = asyncio.get_event_loop()
            # Use "spawn" over "fork", as we don't need any variable from our
            # current process. This heavily cuts back on memory usage, but it
            # takes a bit longer to start up.
            mp_context = multiprocessing.get_context("spawn")
            with futures.ProcessPoolExecutor(max_workers=1, mp_context=mp_context) as executor:
                task = loop.run_in_executor(executor, getattr(out_of_process, func), *args)
                result = await task
        except Exception:
            if error_callback is None:
                raise

            log.exception("Exception in git command")
            error_callback()
            return
        finally:
            GIT_BUSY.release()

        # Task indicated something went wrong; initiate a full reload.
        if result is False:
            self.reload()
            return

        if callback:
            callback()

    def _run_out_of_process(self, callback, func, *args, error_callback=None):
        loop = asyncio.get_event_loop()
        task = loop.create_task(
            self._run_out_of_process_async(
                self._folder, self._ssh_command, self._ask_pass, callback, error_callback, func, *args
            )
        )
        task.add_done_callback(check_for_exception)

    def commit(self, user, commit_message):
        # There is no await between writing the files and this, so nobody else
        # can have changed them yet.
        files = {}
        for filename, exists in self._files.items():
            version = self._read_version(filename) if exists else None
            # If it is already gone, a reload that is in progress removed it.
            if version is not None or not exists:
                files[filename] = version
        self._files.clear()

        self._commit_sequence += 1
        for filename in files:
            self._file_owner[filename] = self._commit_sequence

        self._retry_failed_commits()
        self._commit(
            [
                Commit(
                    self._commit_sequence,
                    tuple(clean_author(value) for value in user.get_git_author()),
                    # Git cannot store lone surrogates.
                    commit_message.encode(errors="replace").decode(),
                    files,
                )
            ]
        )

    def _read_version(self, filename):
        """Read the current version of a file, or None if it doesn't exist."""
        path = self.get_path(filename, follow_symlink=False)
        if os.path.islink(path):
            return FileVersion(stat.S_IFLNK, os.fsencode(os.readlink(path)))
        if not os.path.isfile(path):
            return None

        # Git only knows about these two modes for normal files.
        mode = 0o755 if os.stat(path).st_mode & stat.S_IXUSR else 0o644
        with open(path, "rb") as fp:
            return FileVersion(stat.S_IFREG | mode, fp.read())

    def _retry_failed_commits(self):
        retries = []
        for commit in sorted(self._commits_failed):
            filenames = sorted(name for name in commit.files if self._file_owner[name] == commit.sequence)
            if filenames:
                retries.append(commit._replace(files={name: self._read_version(name) for name in filenames}))
        self._commits_failed.clear()

        if retries:
            self._commit(retries)

    def _commit(self, commits):
        self._commits_waiting.append(commits)

        def done():
            self._commits_waiting.remove(commits)
            self.commit_done()

        def failed():
            self._commits_waiting.remove(commits)
            self.commit_failed(commits)

        self._run_out_of_process(done, "commit", commits, error_callback=failed)

    def _forget_lost_changes(self):
        """
        Call this after the files on disk are replaced with what is on the remote.

        Edits saved while that was happening can be lost. Don't commit those
        either, as otherwise git has another version than is on disk.
        """
        # We are back to what is on the remote; there is nothing left to retry.
        self._commits_failed.clear()

        # Only the latest version of a file can be compared with what is on disk.
        waiting = [commit for commits in self._commits_waiting for commit in commits]
        lost = {
            filename
            for commit in waiting
            for filename, version in commit.files.items()
            if self._file_owner[filename] == commit.sequence and version != self._read_version(filename)
        }
        for commit in waiting:
            for filename in lost:
                commit.files.pop(filename, None)

    def commit_done(self):
        pass

    def commit_failed(self, commits):
        # The changes are still on disk, so try again with the next commit.
        self._commits_failed.extend(commits)

    def file_write(self, filename: str, content, mode="w") -> None:
        # Only commit what actually happened on disk; so if this raises, there
        # is nothing to commit. The same is true for the functions below.
        super().file_write(filename, content, mode)
        self._files[filename] = True

    def file_remove(self, filename: str) -> None:
        super().file_remove(filename)
        self._files[filename] = False

    def file_rename(self, old_filename: str, new_filename: str) -> None:
        super().file_rename(old_filename, new_filename)
        self._files[old_filename] = False
        self._files[new_filename] = True


@click_helper.extend
@click.option(
    "--storage-git-username", help="Username to use when creating commits.", default="Librarian", show_default=True
)
@click.option(
    "--storage-git-email",
    help="Email to use when creating commits.",
    default="wiki@localhost",
    show_default=True,
)
def click_storage_git(storage_git_username, storage_git_email):
    global GIT_USERNAME, GIT_EMAIL

    GIT_USERNAME = storage_git_username
    GIT_EMAIL = storage_git_email
