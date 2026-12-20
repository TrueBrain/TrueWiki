from aiohttp import web

from .. import singleton
from ..content import breadcrumb
from ..wiki_page import WikiPage
from ..wrapper import wrap_page


def view(user) -> web.Response:
    body = singleton.STORAGE.file_read("LICENSE.mediawiki")

    wiki_page = WikiPage("License")
    wtp = wiki_page.prepare(body)

    templates = {
        "content": wiki_page.render_page(wtp),
        "breadcrumbs": breadcrumb.create(""),
        "language": "",
        "footer": "",
    }

    body = wrap_page("License", "Page", {}, templates, user=user)
    return web.Response(body=body, content_type="text/html")
