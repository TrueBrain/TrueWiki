import html
import wikitextparser

from aiohttp import web
from wikitexthtml.render import wikilink

from . import error
from .. import (
    page_picker,
    singleton,
)
from ..content import breadcrumb
from ..wiki_page import (
    NAMESPACE_MAPPING,
    WikiPage,
)
from ..wrapper import wrap_page


def create_body(
    wiki_page: WikiPage,
    user,
    wrapper,
    preview=None,
    summary=None,
    new_page=None,
    page_error=None,
    has_edit_conflict=False,
) -> str:
    ondisk_name = wiki_page.page_ondisk_name(wiki_page.page)

    if preview is not None:
        body = preview
        wtp = wiki_page.prepare(preview)
        content = wiki_page.render_page(wtp)
    else:
        if singleton.STORAGE.file_exists(ondisk_name):
            body = singleton.STORAGE.file_read(ondisk_name)
        else:
            body = ""

        content = wiki_page.render().html

    templates_used = []
    for template in wiki_page.templates:
        if ":" in template:
            prefix = ":"
        else:
            prefix = ":Template:"

        if template.startswith("Page:"):
            template = template[len("Page:") :]

        # Valid names never contain these, so this is only an extra safeguard.
        # Don't use html.escape(), as that breaks links to names with an & or '.
        template = template.replace("<", "&lt;").replace(">", "&gt;")
        templates_used.append(f"<li>[[{prefix}{template}]]</li>")
    errors = [f"<li>{html.escape(error)}</li>" for error in wiki_page.errors]

    used_on_pages = []
    for dependency in wiki_page.get_used_on_pages():
        namespace = NAMESPACE_MAPPING[dependency.split("/")[0] + "/"]
        dependency = "/".join(dependency.split("/")[1:])
        used_on_pages.append(f"<li>[[{namespace}{dependency}]]</li>")

    wtp = wikitextparser.parse("\n".join(sorted(templates_used)))
    wikilink.replace(wiki_page, wtp)
    templates_used = wtp.string

    wtp = wikitextparser.parse("\n".join(used_on_pages))
    wikilink.replace(wiki_page, wtp)
    used_on_pages = wtp.string

    templates = {
        "content": content,
        "page": html.escape(body),
        "templates_used": templates_used,
        "used_on_pages": used_on_pages,
        "language": "",
        "footer": "",
        "errors": "\n".join(errors),
        "breadcrumbs": breadcrumb.create(wiki_page.page),
        "namespace_edit": wiki_page.add_edit_content() if new_page else "",
        "page_picker": page_picker.render(new_page, wiki_page.page.startswith("File/")) if new_page else "",
        "summary_text": html.escape(summary) if summary else "",
        "new_page": html.escape(new_page) if new_page else "",
        "page_error": html.escape(page_error) if page_error else "",
        "edit_nonce": singleton.STORAGE.get_file_nonce(ondisk_name),
    }
    variables = {
        "has_templates_used": "1" if templates_used else "",
        "has_used_on_pages": "1" if used_on_pages else "",
        "has_errors": "1" if errors else "",
        "has_edit_conflict": has_edit_conflict if has_edit_conflict else "",
        "is_preview": "1" if preview is not None else "",
        "has_page_error": "1" if page_error else "",
    }

    templates["language"] = wiki_page.add_language(wiki_page.page)
    templates["footer"] = wiki_page.add_footer(wiki_page.page)
    templates["content"] += wiki_page.add_content(wiki_page.page)

    return wrap_page(wiki_page.page, wrapper, variables, templates, user=user)


def view(user, page: str) -> web.Response:
    wiki_page = WikiPage(page)
    page_error = wiki_page.page_is_valid(page)
    if page_error:
        return error.view(user, page, page_error)

    # If there is a difference in case, nicely point this out to users.
    correct_page = wiki_page.page_get_correct_case(page)
    if correct_page != page:
        return error.view(
            user,
            page,
            f'"{page}" does not exist; did you mean',
            suggestion=correct_page,
        )

    body = create_body(wiki_page, user, "Source")

    status_code = 200 if wiki_page.page_exists(page) else 404
    return web.Response(body=body, content_type="text/html", status=status_code)
