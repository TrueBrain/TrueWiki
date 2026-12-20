import json
import os
import pytest
import shutil
import subprocess
import time

from playwright.sync_api import Page, expect
from xml.etree import ElementTree

URL = "http://localhost:8080"

# More than the recursion limit of Python, which is 1000 by default.
CHAIN_LENGTH = 1100


@pytest.fixture
def index(page: Page, request, data_folder, server_log):
    """Give functions to write pages directly to disk, and to index them."""
    if request.config.getoption("--storage") in ("github", "gitlab"):
        pytest.skip("a reload drops commits of other tests that are not pushed yet")

    filenames = set()
    folders = []

    def write(name, content):
        filename = f"{data_folder}/{name}.mediawiki"
        # Remember the first folder that doesn't exist yet, to remove it again.
        folder = os.path.dirname(filename)
        if not os.path.exists(folder):
            while not os.path.exists(os.path.dirname(folder)):
                folder = os.path.dirname(folder)
            folders.append(folder)
        os.makedirs(os.path.dirname(filename), exist_ok=True)
        with open(filename, "wb") as fp:
            fp.write(content)
        filenames.add(filename)

    def count_loads():
        with open(server_log) as fp:
            return fp.read().count("Loading metadata done")

    def reload(count=2):
        # Other tests can also have started a reload; wait for one that
        # started after ours was requested.
        loads = count_loads()
        for _ in range(count):
            assert page.request.post(f"{URL}/reload", data='{"secret": "e2e"}').status == 204

        deadline = time.time() + 60
        while count_loads() < loads + count:
            assert time.time() < deadline, "Server didn't finish indexing"
            # This fails if the server is no longer running.
            assert page.request.get(f"{URL}/healthz").status == 200
            time.sleep(0.05)

    yield write, reload

    for filename in filenames:
        os.remove(filename)
    for folder in reversed(folders):
        shutil.rmtree(folder)
    reload()


def test_index_long_template_chain(page: Page, index):
    """Check that changing a template with a very long chain of dependencies works."""
    write, reload = index

    write("Template/en/Chain0", b"first")
    for i in range(1, CHAIN_LENGTH):
        # With <noinclude>, every template only has to load one other template.
        write(f"Template/en/Chain{i}", b"<noinclude>{{en/Chain%d}}</noinclude>" % (i - 1))
    reload()

    write("Template/en/Chain0", b"[[Category:en/Chain]]second")
    reload()

    page.goto(f"{URL}/Category/en/Chain")
    assert page.locator('a[href="/Template/en/Chain0"]').count() > 0
    assert page.locator('a[href="/Template/en/Chain1"]').count() > 0


def test_index_bad_page(page: Page, index, server_log):
    """Check that a page that can't be indexed is skipped, and indexed once it is fixed."""
    write, reload = index

    write("Page/en/IndexGood", b"[[Category:en/Index]]")
    write("Page/en/IndexBad", b"[[Category:en/Index]]\xff")
    reload()

    page.goto(f"{URL}/Category/en/Index")
    assert page.locator('a[href="/en/IndexGood"]').count() == 1
    assert page.locator('a[href="/en/IndexBad"]').count() == 0
    with open(server_log) as fp:
        assert "Failed to index page 'Page/en/IndexBad'" in fp.read()

    # An unchanged page that failed should be tried again on every reload.
    with open(server_log) as fp:
        failures = fp.read().count("Failed to index page 'Page/en/IndexBad'")
    reload()
    with open(server_log) as fp:
        assert fp.read().count("Failed to index page 'Page/en/IndexBad'") > failures

    write("Page/en/IndexBad", b"[[Category:en/Index]]")
    reload()

    page.goto(f"{URL}/Category/en/Index")
    assert page.locator('a[href="/en/IndexGood"]').count() == 1
    assert page.locator('a[href="/en/IndexBad"]').count() == 1


def test_index_bad_template_fixed_by_edit(page: Page, login, index, data_folder, request):
    """Check that fixing a template with an edit also indexes the pages that use it again."""
    write, reload = index

    # Nothing is known yet about IndexNew when it fails.
    write("Template/en/IndexBroken", b"[[Category:en/Broken]]")
    write("Page/en/IndexOld", b"{{en/IndexBroken}}")
    reload()
    write("Template/en/IndexBroken", b"\xff")
    write("Page/en/IndexNew", b"{{en/IndexBroken}}")
    reload()

    def edit(new_page, content, nonce):
        return page.request.post(
            f"{URL}/edit/Template/en/IndexBroken",
            form={"page": new_page, "content": content, "summary": "", "edit-nonce": nonce, "save": "1"},
        )

    # The form can't show the broken template. But an edit with a wrong nonce
    # isn't saved, and gives the form with the correct nonce.
    page.set_content(edit("Template/en/IndexBroken", "", "wrong").text())
    nonce = page.locator("[name=edit-nonce]").get_attribute("value")

    # A failed page still counts as using the template.
    response = edit("Template/en/IndexRenamed", "renamed", nonce)
    assert "Cannot rename page as other pages depend on it." in response.text()

    assert edit("Template/en/IndexBroken", "[[Category:en/Fixed]]", nonce).status == 200

    # Indexing happens after the edit is answered.
    deadline = time.time() + 10
    while True:
        page.goto(f"{URL}/Category/en/Fixed")
        if page.locator('a[href="/en/IndexNew"]').count() and page.locator('a[href="/en/IndexOld"]').count():
            break
        assert time.time() < deadline, "Pages that use the template are not indexed again"
        time.sleep(0.05)

    # The template is removed from disk after this test, so also remove it from
    # git. Otherwise git never matches what is on disk for the next tests.
    if request.config.getoption("--storage") == "git":

        def git(*args):
            command = ["git", "-C", data_folder, "-c", "user.name=e2e", "-c", "user.email=e2e@localhost", *args]
            return subprocess.run(command, capture_output=True, check=True, text=True).stdout

        filename = "Template/en/IndexBroken.mediawiki"
        deadline = time.time() + 60
        while not git("log", "--format=%H", "--", filename):
            assert time.time() < deadline, "The edit is not committed"
            time.sleep(0.05)
        git("rm", "--cached", "--quiet", "--", filename)
        git("commit", "--quiet", "-m", "Remove template of test")


def test_index_one_at_a_time(page: Page, index, server_log):
    """Check that reloads that are requested during another reload wait for each other."""
    write, reload = index

    # Keep the first reload busy, so the others have to wait for it.
    for i in range(500):
        write(f"Page/en/IndexBusy{i}", b"busy")
    # A reload without changes doesn't give other tasks a chance to run. But a
    # page that can't be indexed is tried on every reload, which does.
    write("Page/en/IndexBad", b"\xff")

    with open(server_log) as fp:
        skip = len(fp.read())
    reload(count=4)

    with open(server_log) as fp:
        lines = [line for line in fp.read()[skip:].splitlines() if "Loading metadata" in line]
    assert ["done" in line for line in lines] == [False, True] * 4


def test_index_html_in_name(page: Page, index, data_folder):
    """Check that HTML in the name of files and folders on disk is shown as text."""
    write, reload = index

    name = '"><form id=injected>'
    content = (
        b"[[Category:en/Html]][[Translation:en/Html]][[File:en/Html.png]]"
        b"[[:File:en/Html.png]][[:Category:en/Html]]{{en/Html}}"
    )
    write("Page/en/Html", content)
    write("Page/en/Html/A&B's", content)
    write(f"Page/en/Html/{name}", content)
    write(f"Page/en/Html/{name} folder/Page", content)
    write("Template/en/Html", b"template")
    # These folders are also seen as languages.
    for namespace in ("Page", "Template", "Category", "File"):
        write(f"{namespace}/{name}/Html", content)
        write(f"{namespace}/en/Html/{name}/Page", content)
        write(f"{namespace}/en/{name}", content)
    write("File/en/Html.png", b"file")
    shutil.copy(f"{os.path.dirname(__file__)}/test.png", f"{data_folder}/File/en/Html.png")
    reload()

    try:
        for url in (
            "Folder/Page/",
            "Folder/Page/en/Html/",
            "Category/",
            "Category/en/",
            "Category/en/Html",
            "Category/en/Html.mediawiki",
            "File/",
            "File/en/",
            "File/en/Html.png",
            "Template/",
            "Template/en/",
            "Template/en/Html.mediawiki",
            "en/Html",
        ):
            response = page.goto(f"{URL}/{url}")
            assert response.status == 200, url
            assert page.locator("#injected").count() == 0, url
            assert name in page.locator("body").text_content(), url

        # Special characters that are allowed should still give a working link.
        for url in ("Folder/Page/en/Html/", "Category/en/Html", "File/en/Html.png", "Template/en/Html.mediawiki"):
            page.goto(f"{URL}/{url}")
            expect(page.locator("main li a[href='/en/Html/A%26B%27s']").first).to_be_visible()

        sitemap = page.request.get(f"{URL}/sitemap.xml").text()
        languages = {link.get("hreflang") for link in ElementTree.fromstring(sitemap).iter() if link.get("hreflang")}
        assert name in languages
    finally:
        os.remove(f"{data_folder}/File/en/Html.png")


def test_index_forget_unused(page: Page, index, data_folder):
    """Check that the index forgets about everything that is no longer used by any page."""
    write, reload = index

    def get_index():
        with open(f"{data_folder}/../.cache_metadata.json") as fp:
            return json.load(fp)

    # What to put on a page, and what that adds to the index.
    targets = {
        "categories": (b"[[Category:en/Unused]]", "en/Unused"),
        "files": (b"[[File:en/Unused.png]]", "en/Unused.png"),
        "links": (b"[[en/Unused]]", ":Page:en/Unused"),
        "templates": (b"{{en/Unused}}", "Template/en/Unused"),
        "translations": (b"[[Translation:en/Unused]]", "en/Unused"),
    }

    write("Page/en/IndexUnused", b"\n".join(content for content, _ in targets.values()))
    reload()
    for name, (_, target) in targets.items():
        assert get_index()[name][target] == ["Page/en/IndexUnused"]
    assert page.request.get(f"{URL}/Category/en/Unused").status == 200

    write("Page/en/IndexUnused", b"nothing")
    reload()
    for name in targets:
        assert [target for target, pages in get_index()[name].items() if not pages] == []
    assert page.request.get(f"{URL}/Category/en/Unused").status == 404
