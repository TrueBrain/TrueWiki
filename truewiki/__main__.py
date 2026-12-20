import asyncio
import click
import json
import logging
import os
import re

from aiohttp import web
from aiohttp.web_log import AccessLogger
from http import cookies
from openttd_helpers import click_helper
from openttd_helpers.logging_helper import click_logging
from openttd_helpers.sentry_helper import click_sentry

from . import (
    config,
    singleton,
    validate,
)
from .metadata import click_metadata
from .storage.git import click_storage_git
from .storage.github import click_storage_github
from .storage.gitlab import click_storage_gitlab
from .storage.local import click_storage_local
from .user.github import click_user_github
from .user.gitlab import click_user_gitlab
from .user.microsoft import click_user_microsoft
from .user_session import (
    click_user_session,
    get_cookie,
    get_user_by_bearer,
    register_webroutes,
    remove_session_cookie,
    SESSION_COOKIE_NAME,
)
from .views.page import click_page
from .web_routes import (
    click_web_routes,
    routes,
)

from .namespaces import (  # noqa
    category,
    file,
    folder,
    page,
    template,
    translation,
)

log = logging.getLogger(__name__)

# Cache static files for 24 hours.
CACHE_TIME_STATIC = 3600 * 24
# Cache uploads for 5 minutes by default. These files can be overwritten by
# users, so high cache times can be frustrating to the user.
CACHE_TIME_UPLOADS = 300
# The Content-Security-Policy for every response.
CSP = "default-src 'self'; style-src 'self' 'unsafe-inline'; base-uri 'none'; frame-ancestors 'self'"
# Browsers can also apply "form-action" to redirects after submitting a form,
# and /search redirects to DuckDuckGo.
CSP_FORM_ACTION = "form-action 'self' https://duckduckgo.com"
# The name of the header to use for remote IP addresses.
REMOTE_IP_HEADER = None


# Monkey-patch the http.cookies library, as it is considering certain
# cookie-names invalid, which happen in the real world. It throws an exception
# in those cases, causing a 500. But the user can do absolutely nothing about
# having a cookie the browser considers valid. aiohttp should honestly handle
# that more gracefully, but it doesn't.
# There is a bit of discussion what cookie-names are actually allowed, but
# more recent RFCs allow for more characters. So we monkey-patch that in.
#
# See https://github.com/aio-libs/aiohttp/issues/2683 for more details.
#
cookies._is_legal_key = re.compile("[%s]+" % re.escape(cookies._UnescapedChars)).fullmatch


class ErrorOnlyAccessLogger(AccessLogger):
    def log(self, request, response, time):
        # Only log if the status was not successful
        if not (200 <= response.status < 400):
            if REMOTE_IP_HEADER and REMOTE_IP_HEADER in request.headers:
                request = request.clone(remote=request.headers[REMOTE_IP_HEADER])
            super().log(request, response, time)


@web.middleware
async def remove_cookie_middleware(request, handler):
    response = await handler(request)

    # Does the user have a cookie?
    if get_cookie(request, SESSION_COOKIE_NAME) is None:
        return response

    # But doesn't it result in a user?
    if get_user_by_bearer(get_cookie(request, SESSION_COOKIE_NAME)):
        return response

    # Remove the cookie.
    remove_session_cookie(response)
    return response


def is_cross_origin(request):
    """Whether a request that can change something was sent by another site."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return False

    origin = request.headers.get("Origin")
    if origin and origin == singleton.FRONTEND_URL:
        return False

    fetch_site = request.headers.get("Sec-Fetch-Site")
    if fetch_site:
        return fetch_site not in ("same-origin", "none")

    # Neither header: not a browser (for example, a webhook calling /reload).
    if not origin:
        return False

    # Behind a proxy we don't know the scheme the browser used, so accept both.
    return origin not in (f"http://{request.host}", f"https://{request.host}")


@web.middleware
async def cross_origin_middleware(request, handler):
    if is_cross_origin(request):
        raise web.HTTPForbidden(text="Cross-origin request refused.")
    return await handler(request)


@web.middleware
async def remote_ip_header_middleware(request, handler):
    if REMOTE_IP_HEADER in request.headers:
        request = request.clone(remote=request.headers[REMOTE_IP_HEADER])
    return await handler(request)


async def cache_on_prepare(request, response):
    if request.path.startswith("/static") or request.path == "/favicon.ico":
        # Cache everything in the /static folder and favicon.ico for a day.
        response.headers["Cache-Control"] = f"public, max-age={CACHE_TIME_STATIC}"

    if request.path.startswith("/uploads") and "Last-Modified" in response.headers:
        # Cache uploaded files if they have a last-modified.
        response.headers["Cache-Control"] = "private, must-revalidate, max-age=3600"


async def security_headers_on_prepare(request, response):
    csp = CSP
    # The login form redirects to an external provider, which can redirect to
    # hosts we don't know about. So don't restrict forms on that page.
    if request.path != "/user/login":
        csp = f"{csp}; {CSP_FORM_ACTION}"

    response.headers["Content-Security-Policy"] = csp
    response.headers["X-Content-Type-Options"] = "nosniff"


async def wait_for_storage():
    await singleton.STORAGE.wait_for_ready()


@click_helper.command()
@click_logging  # Should always be on top, as it initializes the logging
@click_sentry
@click.option(
    "--bind", help="The IP to bind the server to", multiple=True, default=["::1", "127.0.0.1"], show_default=True
)
@click.option("--port", help="Port of the web server", default=80, show_default=True)
@click.option(
    "--storage",
    type=click.Choice(["github", "gitlab", "git", "local"], case_sensitive=False),
    required=True,
    callback=click_helper.import_module("truewiki.storage", "Storage"),
)
@click.option(
    "--frontend-url",
    help="URL of the frontend, used for absolute links in the sitemap.xml, to recognize requests from the wiki itself, "
    "and to only send cookies over HTTPS if it starts with https://",
)
@click.option(
    "--remote-ip-header",
    help="Header which contains the remote IP address. Make sure you trust this header!",
)
@click.option(
    "--cache-time",
    help="DEPRECATED: cache time of uploaded images (in seconds)",
    default=CACHE_TIME_UPLOADS,
    show_default=True,
)
@click_web_routes
@click_metadata
@click_storage_local
@click_storage_git
@click_storage_github
@click_storage_gitlab
@click_user_session
@click_user_github
@click_user_gitlab
@click_user_microsoft
@click_page
@click.option("--validate-all", help="Validate all mediawiki files and report all errors", is_flag=True)
@click.option("--validate-output-json", help="Report validation result as JSON", is_flag=True)
def main(bind, port, storage, frontend_url, cache_time, remote_ip_header, validate_all, validate_output_json):
    if frontend_url and frontend_url.endswith("/"):
        frontend_url = frontend_url[:-1]
    singleton.FRONTEND_URL = frontend_url

    log.info("Reload storage ..")
    instance = storage()
    singleton.STORAGE = instance

    instance.prepare()
    instance.reload()

    # At startup, ensure storage is loaded in.
    loop = asyncio.get_event_loop()
    loop.run_until_complete(wait_for_storage())

    config.load()

    if validate_all:
        log.info("Validating all mediawiki files ..")

        errors = {} if validate_output_json else None
        validate.all(errors)

        if errors is not None:
            print(json.dumps(errors, indent=4))
        return

    webapp = web.Application(
        client_max_size=config.MAX_UPLOAD_SIZE, middlewares=[cross_origin_middleware, remove_cookie_middleware]
    )
    webapp.on_response_prepare.append(cache_on_prepare)
    webapp.on_response_prepare.append(security_headers_on_prepare)
    if remote_ip_header:
        global REMOTE_IP_HEADER
        REMOTE_IP_HEADER = remote_ip_header.upper()
        webapp.middlewares.insert(0, remote_ip_header_middleware)

    # Ensure these folders exists, otherwise add_static() will complain.
    os.makedirs(f"{instance.folder}/File", exist_ok=True)
    os.makedirs(f"{instance.folder}/static", exist_ok=True)

    webapp.router.add_static("/uploads", f"{instance.folder}/File/")
    webapp.router.add_static("/static/truewiki", "static/truewiki/")
    webapp.router.add_static("/static", f"{instance.folder}/static/")

    register_webroutes(webapp)
    webapp.add_routes(routes)

    web.run_app(webapp, host=bind, port=port, access_log_class=ErrorOnlyAccessLogger, loop=loop)


if __name__ == "__main__":
    main(auto_envvar_prefix="TRUEWIKI")
