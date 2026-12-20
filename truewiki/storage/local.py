import asyncio
import click
import glob
import os
import uuid

from openttd_helpers import click_helper
from typing import List

from .. import metadata

STORAGE_FOLDER = None


class Storage:
    ready = asyncio.Event()

    def __init__(self) -> None:
        self._folder = STORAGE_FOLDER

    async def wait_for_ready(self):
        await self.ready.wait()

    def prepare(self):
        pass

    def reload(self):
        self.ready.set()
        metadata.load_metadata()

    def commit(self, user, commit_message):
        pass

    def get_history_url(self, page):
        return ""

    def get_repository_url(self):
        return ""

    def _is_inside(self, filename: str) -> bool:
        """Check if a name, after following symlinks, is in the storage folder (and not in its .git folder)."""
        # Resolving the full path is slow, and only needed if there is anything to follow.
        parts = [part for part in filename.replace(os.sep, "/").split("/") if part not in ("", ".")]
        if ".." not in parts and (not parts or parts[0].lower() != ".git"):
            path = self._folder
            for part in parts:
                path = f"{path}/{part}"
                if os.path.islink(path):
                    break
            else:
                return True

        try:
            root = os.path.realpath(f"{self._folder}/")
            relative = os.path.relpath(os.path.realpath(f"{self._folder}/{filename}"), root)
        except ValueError:
            # The name contains something that can never be in a filename.
            return False
        # Not all filesystems are case-sensitive.
        return relative.split(os.sep)[0].lower() not in ("..", ".git")

    def get_path(self, filename: str, follow_symlink: bool = True) -> str:
        """
        Get the path on disk; raises PermissionError if that is outside the storage folder.

        Use follow_symlink=False for actions on the name itself, like removing
        it. In that case it doesn't matter where a symlink with that name
        points to, only in which folder it is.
        """
        if not self._is_inside(filename if follow_symlink else os.path.dirname(filename)):
            raise PermissionError(f"'{filename}' is outside the storage folder")
        return f"{self._folder}/{filename}"

    def get_file_nonce(self, filename: str) -> str:
        if self.file_exists(filename):
            return str(os.path.getmtime(self.get_path(filename)))
        else:
            return "0"

    def file_exists(self, filename: str) -> bool:
        return self._is_inside(filename) and os.path.exists(f"{self._folder}/{filename}")

    def file_is_same(self, filename: str, other_filename: str) -> bool:
        """Check if two names are the same file, which depends on whether the filesystem is case-sensitive."""
        return os.path.samefile(self.get_path(filename), self.get_path(other_filename))

    def file_getsize(self, filename: str) -> int:
        return os.path.getsize(self.get_path(filename))

    def file_read(self, filename: str, mode="r"):
        with open(self.get_path(filename), mode) as fp:
            return fp.read()

    def file_write(self, filename: str, content, mode="w") -> None:
        # Write to a temporary file first, so a write that fails halfway doesn't
        # damage the existing file.
        # This also replaces a symlink, instead of writing to what it points to.
        target = self.get_path(filename, follow_symlink=False)
        temporary = f"{os.path.dirname(target)}/.{uuid.uuid4().hex}.tmp"
        try:
            with open(temporary, mode) as fp:
                fp.write(content)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def file_remove(self, filename: str) -> None:
        os.unlink(self.get_path(filename, follow_symlink=False))

    def file_rename(self, old_filename: str, new_filename: str) -> None:
        os.rename(
            self.get_path(old_filename, follow_symlink=False),
            self.get_path(new_filename, follow_symlink=False),
        )

    def dir_exists(self, dirname: str) -> bool:
        return self._is_inside(dirname) and os.path.isdir(f"{self._folder}/{dirname}")

    def dir_make(self, dirname: str) -> None:
        os.makedirs(self.get_path(dirname), exist_ok=True)

    def dir_listing(self, dirname: str) -> List[str]:
        items = [
            item.replace(os.sep, "/")[len(f"{self._folder}/") :] for item in glob.glob(f"{self._folder}/{dirname}/*")
        ]
        return [item for item in items if self._is_inside(item)]

    @property
    def folder(self):
        return self._folder


@click_helper.extend
@click.option(
    "--storage-folder",
    help="Folder to use for storage.",
    type=click.Path(dir_okay=True, file_okay=False),
    default="./data",
    show_default=True,
)
def click_storage_local(storage_folder):
    global STORAGE_FOLDER

    STORAGE_FOLDER = storage_folder.rstrip("/")
