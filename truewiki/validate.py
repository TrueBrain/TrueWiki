import unicodedata

from . import singleton
from .wiki_page import WikiPage


def _escape(text: str) -> str:
    """
    Escape everything that can change how a terminal shows the output.

    Page names and errors contain text written by users. Without this, that text
    can contain terminal sequences, or newlines to make it look like other output.
    """
    return "".join(
        (
            letter.encode("unicode_escape").decode()
            if unicodedata.category(letter)[0] == "C" or unicodedata.category(letter) in ("Zl", "Zp")
            else letter
        )
        for letter in text
    )


def validate_folder(folder, errors):
    for item in sorted(singleton.STORAGE.dir_listing(folder)):
        if singleton.STORAGE.dir_exists(item):
            validate_folder(item, errors)
            continue

        if not item.endswith(".mediawiki"):
            continue

        item = item[: -len(".mediawiki")]
        if item.startswith("Page/"):
            item = item[len("Page/") :]

        try:
            wiki_page = WikiPage(item).render()
        except Exception as e:
            if errors is None:
                print(f"{_escape(item)}:")
                print(" - EXCEPTION: ", _escape(str(e)))
            else:
                errors[item] = {"exception": str(e)}
            continue

        if wiki_page.errors:
            if errors is None:
                print(f"{_escape(item)}:")
                for error in wiki_page.errors:
                    print(f" - {_escape(error)}")
            else:
                errors[item] = {"errors": wiki_page.errors}


def all(errors):
    validate_folder("", errors)
