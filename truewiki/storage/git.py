import asyncio
import click
import git
import logging
import multiprocessing
import sys
import unicodedata

from concurrent import futures
from openttd_helpers import click_helper
from typing import List, NamedTuple, Tuple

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


class Commit(NamedTuple):
    sequence: int
    git_author: Tuple[str, str]
    message: str
    files_added: List[str]
    files_changed: List[str]
    files_removed: List[str]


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

    def _commit(self, sequence, git_author, commit_message, files_added, files_changed, files_removed):
        # We run this in a separate process, because GitPython is blocking.
        # And something like "git push" can take 4+ seconds. This would be
        # annoying for the end-user. But by delegating it to its own process,
        # we have to take care of some race-conditions. For example, it can
        # happen that a user makes an unrelated change, then makes a page and
        # removes it directly after. As the unrelated change is taking 4+
        # seconds, the next commit tries to add a page that is already removed.
        # In that case, we simply ignore the change, as there is nothing else
        # we can do.
        # It has to be noted, it is rather unlike that a human makes this
        # happen, but it is happening a lot with our end-to-end tests.

        if not files_added and not files_removed:
            # If there is no diff for any of these items, the user reverted back
            # to the original state. In this case, do not make a commit, as it
            # would be an empty commit.
            # Files git doesn't know about yet never show up in the diff.
            tracked = {path for path, _ in self._git.index.entries}
            if tracked.issuperset(files_changed) and not self._git.index.diff(other=None, paths=files_changed):
                return

        # Update the index with the added/removed files.
        for filename in files_added + files_changed:
            try:
                self._git.index.add(filename)
            except FileNotFoundError:
                # Sadly, a newer change has removed the file. So this
                # change will be lost in history.
                pass
        for filename in files_removed:
            try:
                self._git.index.remove(filename)
            except git.exc.GitCommandError:
                # The file was already removed or never existed.
                pass

        # An earlier commit can already contain these changes, if it happened
        # after the files were written.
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

        self._files_added = []
        self._files_changed = []
        self._files_removed = []
        self._commit_sequence = 0
        # The last commit that changed a file. Only the latest version of a file
        # is on disk, so no other commit should include it when it is retried.
        self._file_owner = {}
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
        files_added = self._files_added[:]
        files_changed = self._files_changed[:]
        files_removed = self._files_removed[:]
        self._files_added.clear()
        self._files_changed.clear()
        self._files_removed.clear()

        self._commit_sequence += 1
        for filename in files_added + files_changed + files_removed:
            self._file_owner[filename] = self._commit_sequence

        self._retry_failed_commits()
        self._commit(
            [
                Commit(
                    self._commit_sequence,
                    tuple(clean_author(value) for value in user.get_git_author()),
                    # Git cannot store lone surrogates.
                    commit_message.encode(errors="replace").decode(),
                    files_added,
                    files_changed,
                    files_removed,
                )
            ]
        )

    def _retry_failed_commits(self):
        retries = []
        for commit in sorted(self._commits_failed):
            filenames = {*commit.files_added, *commit.files_changed, *commit.files_removed}
            filenames = sorted(name for name in filenames if self._file_owner[name] == commit.sequence)
            if filenames:
                retries.append(
                    commit._replace(
                        files_added=[name for name in filenames if self.file_exists(name)],
                        files_changed=[],
                        files_removed=[name for name in filenames if not self.file_exists(name)],
                    )
                )
        self._commits_failed.clear()

        if retries:
            self._commit(retries)

    def _commit(self, commits):
        self._run_out_of_process(
            self.commit_done,
            "commit",
            commits,
            error_callback=lambda: self.commit_failed(commits),
        )

    def commit_done(self):
        pass

    def commit_failed(self, commits):
        # The changes are still on disk, so try again with the next commit.
        self._commits_failed.extend(commits)

    def file_write(self, filename: str, content, mode="w") -> None:
        # Only commit what actually happened on disk; so if this raises, there
        # is nothing to commit. The same is true for the functions below.
        files = self._files_changed if self.file_exists(filename) else self._files_added
        super().file_write(filename, content, mode)
        files.append(filename)

    def file_remove(self, filename: str) -> None:
        super().file_remove(filename)
        self._files_removed.append(filename)

    def file_rename(self, old_filename: str, new_filename: str) -> None:
        super().file_rename(old_filename, new_filename)
        self._files_removed.append(old_filename)
        self._files_added.append(new_filename)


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
