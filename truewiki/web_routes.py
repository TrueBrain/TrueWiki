import click
import hmac
import logging
import posixpath
import unicodedata
import urllib

from aiohttp import web
from openttd_helpers import click_helper

from . import (
    config,
    page_picker,
    singleton,
)
from .views import (
    edit,
    error,
    license,
    login,
    source,
    page as view_page,
    preview,
    sitemap,
)
from .user_session import (
    SESSION_COOKIE_NAME,
    get_cookie,
    get_user_by_bearer,
    local_redirect,
)
from .wiki_page import WikiPage

log = logging.getLogger(__name__)
routes = web.RouteTableDef()

RELOAD_SECRET = None


def _validate_page(page: str) -> None:
    # If there is no "/" in the page name, it is a page in the root-folder,
    # and that means we don't have to check for directory traversal.
    if "/" not in page:
        return

    filename = posixpath.basename(page)
    path = posixpath.normpath(posixpath.dirname(page))
    fullpath = f"{path}/{filename}"

    # Don't allow directory traversal
    if fullpath.startswith((".", "/")):
        raise web.HTTPNotFound()

    # If normalization resulted in a different path, redirect to the new path.
    # For example:
    #   /en/./ -> /en/
    #   /en/test/../ -> /en/
    if fullpath != page:
        raise web.HTTPFound(local_redirect(fullpath))


def _get_text_field(payload, name: str, default: str = None) -> str:
    value = payload.get(name, default)
    if not isinstance(value, str):
        raise web.HTTPBadRequest(reason=f'Field "{name}" is missing or is not text.')
    return value


def _to_single_line(text: str) -> str:
    """Replace control characters (like newlines) with a space, and collapse all whitespace."""
    text = "".join(" " if unicodedata.category(letter) == "Cc" else letter for letter in text)
    return " ".join(text.split())


@routes.get("/")
async def root(request):
    return web.HTTPFound(f"/{config.PRIMARY_LANGUAGE}/")


@routes.get("/favicon.ico")
async def index(request):
    # The configuration is part of the storage, so don't trust the path in it.
    if not config.FAVICON or not singleton.STORAGE.file_exists(config.FAVICON):
        raise web.HTTPNotFound()

    return web.FileResponse(singleton.STORAGE.get_path(config.FAVICON))


@routes.get("/user/login")
async def user_login(request):
    location = request.query.get("location")

    user = get_user_by_bearer(get_cookie(request, SESSION_COOKIE_NAME))
    if user:
        return web.HTTPFound(location=local_redirect(location or ""))

    body = login.view(user, location=location)
    return web.Response(body=body, content_type="text/html")


@routes.post("/reload")
async def reload(request):
    if RELOAD_SECRET is None:
        return web.HTTPNotFound()

    try:
        data = await request.json()
    except ValueError:
        return web.HTTPNotFound()

    secret = data.get("secret") if isinstance(data, dict) else None
    if not isinstance(secret, str):
        return web.HTTPNotFound()

    # Compare as bytes, as compare_digest() refuses non-ASCII strings. JSON can
    # contain lone surrogates, which only encode with "surrogatepass".
    if not hmac.compare_digest(
        secret.encode(errors="surrogatepass"),
        RELOAD_SECRET.encode(errors="surrogatepass"),
    ):
        return web.HTTPNotFound()

    singleton.STORAGE.reload()

    return web.HTTPNoContent()


@routes.get("/healthz")
async def healthz_handler(request):
    return web.HTTPOk()


@routes.get("/License")
async def license_page(request):
    user = get_user_by_bearer(get_cookie(request, SESSION_COOKIE_NAME))
    return license.view(user)


@routes.get("/sitemap.xml")
async def sitemap_page(request):
    return sitemap.view()


@routes.get("/robots.txt")
async def robots(request):
    if singleton.FRONTEND_URL:
        return web.Response(
            body=f"User-agent: *\nSitemap: {singleton.FRONTEND_URL}/sitemap.xml",
            content_type="text/plain",
        )
    else:
        return web.Response(body="User-agent: *", content_type="text/plain")


@routes.get("/search")
async def search(request):
    site = singleton.FRONTEND_URL
    if not site:
        return web.HTTPNotFound()

    if site.startswith("http://"):
        site = site[len("http://") :]
    elif site.startswith("https://"):
        site = site[len("https://") :]

    query = request.query.get("query", "")
    if query:
        query += " "

    language = request.query.get("language", "")
    if language:
        language = f"%2F{language}%2F"

    return web.HTTPFound(f"https://duckduckgo.com/?q={query}site%3A{site}{language}")


@routes.get("/edit/{page:.*}")
async def edit_page(request):
    page = request.match_info["page"]
    _validate_page(page)

    user = get_user_by_bearer(get_cookie(request, SESSION_COOKIE_NAME))
    if not user:
        location = urllib.parse.quote(page)
        return web.HTTPFound(f"/user/login?location=edit/{location}")

    return edit.view(user, page)


@routes.post("/edit/{page:.*}")
async def edit_page_post(request):
    page = request.match_info["page"]
    _validate_page(page)

    user = get_user_by_bearer(get_cookie(request, SESSION_COOKIE_NAME))
    if not user:
        location = urllib.parse.quote(page)
        return web.HTTPFound(f"/user/login?location=edit/{location}")

    try:
        payload = await request.post()
    except web.HTTPRequestEntityTooLarge:
        max_size = config.MAX_UPLOAD_SIZE // 1024**2
        return error.view(
            user,
            page,
            f"The file you tried to upload is bigger than {max_size} MiB. "
            "Your changes were not saved. Please make the file smaller and try again.",
            status=413,
        )
    content = _get_text_field(payload, "content").replace("\r", "")
    # The HTML form only allows a single line, so enforce the same here. Otherwise
    # the summary can add trailers (like "Co-authored-by") to the commit message.
    summary = _to_single_line(_get_text_field(payload, "summary"))
    user_edit_nonce = _get_text_field(payload, "edit-nonce")
    # Without a file selected, browsers send this field empty.
    if payload.get("file") and not isinstance(payload["file"], web.FileField):
        raise web.HTTPBadRequest(reason='Field "file" is not a file.')

    # Make sure summary is not more than 500 chars. This is normally limited
    # by the HTML form itself, so if this is somehow longer, people have
    # been messing with the HTML. We should probably just reject the request
    # at this point.
    if len(summary) > 500:
        raise web.HTTPBadRequest(reason="Summary exceeds maximum length of 500 characters.")

    # Make sure that page names don't contain /../ or anything silly.
    if "page-language" in payload:
        new_page = page_picker.join(
            _get_text_field(payload, "page-namespace", ""),
            _get_text_field(payload, "page-language"),
            _get_text_field(payload, "page-name", ""),
        )
    else:
        new_page = _get_text_field(payload, "page", page)
    filename = posixpath.basename(new_page)
    path = posixpath.normpath(posixpath.dirname(new_page))
    new_page = f"{path}/{filename}"
    source_edit_nonce = singleton.STORAGE.get_file_nonce(WikiPage.page_ondisk_name(page))

    if "save" in payload:
        if user_edit_nonce != source_edit_nonce:
            return preview.view(user, page, new_page, content, summary, has_edit_conflict=True)

        return edit.save(user, page, new_page, content, payload, summary)

    if "preview" in payload:
        return preview.view(user, page, new_page, content, summary)

    raise web.HTTPNotFound()


@routes.get("/{page:.*}.mediawiki")
async def source_page(request):
    user = get_user_by_bearer(get_cookie(request, SESSION_COOKIE_NAME))

    page = request.match_info["page"]
    _validate_page(page)

    return source.view(user, page)


@routes.get("/{page:.*}")
async def html_page(request):
    user = get_user_by_bearer(get_cookie(request, SESSION_COOKIE_NAME))

    page = request.match_info["page"]
    _validate_page(page)

    if_modified_since = request.if_modified_since
    if_none_match = request.if_none_match[0].value if request.if_none_match else None
    return view_page.view(user, page, if_modified_since, if_none_match)


@routes.route("*", "/{tail:.*}")
async def fallback(request):
    log.warning("Unexpected URL: %s", request.url)
    return web.HTTPNotFound()


@click_helper.extend
@click.option(
    "--reload-secret",
    help="Secret to allow an index reload. Always use this via an environment variable!",
)
def click_web_routes(reload_secret):
    global RELOAD_SECRET

    RELOAD_SECRET = reload_secret
