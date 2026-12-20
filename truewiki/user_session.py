import asyncio
import click
import secrets
import urllib

from aiohttp import web
from openttd_helpers import click_helper

from . import singleton

_sessions_by_bearer = {}

_methods = {}

TIME_BETWEEN_CHECKS = None
SESSION_EXPIRE = None
LOGIN_EXPIRE = None
SESSION_COOKIE_NAME = "wiki_sid"
LOGIN_COOKIE_NAME = "wiki_login"
# Browsers refuse cookies over 4 KiB, and proxies often limit the size of headers.
LOGIN_LOCATION_MAX_LENGTH = 2048

routes = web.RouteTableDef()


def create_bearer_token():
    # Chance on collision is really low, but would be really annoying. So
    # simply protect against it by looking for an unused UUID.
    bearer_token = secrets.token_hex(32)
    while bearer_token in _sessions_by_bearer:
        bearer_token = secrets.token_hex(32)

    return bearer_token


def get_user_by_bearer(bearer_token):
    if bearer_token is None:
        return None

    user = _sessions_by_bearer.get(bearer_token)
    if not user:
        return None

    return user.check_expire()


def add_user(user):
    _sessions_by_bearer[user.bearer_token] = user


def delete_user(user):
    del _sessions_by_bearer[user.bearer_token]


def _is_https():
    return (singleton.FRONTEND_URL or "").startswith("https://")


def _cookie_name(name):
    # With this prefix, browsers only accept the cookie from this exact host
    # over HTTPS. Otherwise another subdomain could set it, and by that log you
    # in to somebody else's account.
    return f"__Host-{name}" if _is_https() else name


def get_cookie(request, name):
    return request.cookies.get(_cookie_name(name))


def set_cookie(response, name, value, max_age):
    response.set_cookie(
        _cookie_name(name),
        value,
        max_age=max_age,
        httponly=True,
        samesite="Lax",
        # The prefix also requires a path of "/" and no domain; that is the default.
        secure=_is_https(),
    )


def set_login_cookie(response, method, state, location):
    """
    Remember a login that is started in a cookie, not on the server.

    Anyone can start as many logins as they like, so this shouldn't cost us any
    memory. It also means only the browser that started a login can finish it.
    """
    location = urllib.parse.quote(location, safe="", errors="replace")
    if len(location) > LOGIN_LOCATION_MAX_LENGTH:
        location = ""

    set_cookie(response, LOGIN_COOKIE_NAME, f"{method}:{state}:{location}", LOGIN_EXPIRE)


def get_login_redirect_uri(request, method, state):
    """Validate this browser started this login, and return where to go to after it."""
    prefix = f"{method}:{state}:"
    cookie = get_cookie(request, LOGIN_COOKIE_NAME) or ""
    if not cookie.startswith(prefix):
        raise web.HTTPBadRequest(text="This login was not started in this browser, or it expired. Please try again.")

    # Anything can be in a cookie, so make sure this is a local page only now.
    return local_redirect(urllib.parse.unquote(cookie[len(prefix) :]))


def remove_login_cookie(response):
    set_cookie(response, LOGIN_COOKIE_NAME, "", 0)


def get_user_methods():
    return _methods.keys()


def get_user_method(method):
    return _methods.get(method)


def register_webroutes(webapp):
    webapp.add_routes(routes)

    for method in _methods.values():
        if hasattr(method, "routes"):
            webapp.add_routes(method.routes)


async def check_expire():
    while True:
        await asyncio.sleep(TIME_BETWEEN_CHECKS)

        # Cast it into a list, as on expire we are going to modify _session.
        # This would cause "dictionary changed size during iteration"
        # otherwise.
        for user in list(_sessions_by_bearer.values()):
            user.check_expire()


def get_session_expire():
    return SESSION_EXPIRE


def local_redirect(page):
    # Browsers read "//" as the start of another domain, so never start with
    # more than one slash. Quoting is needed for the same reason: aiohttp
    # removes tabs and newlines, so "/\t/" would otherwise become "//" again.
    return "/" + urllib.parse.quote(page.lstrip("/"))


@routes.post("/user/login")
async def user_login(request):
    post_data = await request.post()

    for method in get_user_methods():
        if method in post_data:
            break
    else:
        return web.HTTPNotFound()

    location = post_data.get("location", "")
    # This is a file if somebody has been messing with the form.
    if not isinstance(location, str):
        location = ""
    # The login form already URL-encodes the location.
    location = urllib.parse.unquote(location)

    state = secrets.token_hex(16)
    response = get_user_method(method)().get_authorize_page(state)
    set_login_cookie(response, method, state, location)
    return response


def remove_session_cookie(response):
    set_cookie(response, SESSION_COOKIE_NAME, "", 0)


# Never allow GET here: an image in a page would log out everyone who views it.
@routes.post("/user/logout")
async def user_logout(request):
    user = get_user_by_bearer(get_cookie(request, SESSION_COOKIE_NAME))
    if user:
        user.logout()

    response = web.HTTPFound(location=local_redirect(request.query.get("location", "")))
    remove_session_cookie(response)
    return response


@click_helper.extend
@click.option(
    "--user",
    help="User backend to use (can have multiple).",
    type=click.Choice(["developer", "github", "gitlab", "microsoft"], case_sensitive=False),
    required=True,
    multiple=True,
    callback=click_helper.import_module("truewiki.user", "User"),
)
@click.option(
    "--user-session-expire",
    help="Time for a session to expire (measured from the moment of login).",
    default=60 * 60 * 14,
    show_default=True,
    metavar="SECONDS",
)
@click.option(
    "--user-login-expire",
    help="Time for a login attempt to expire.",
    default=60 * 10,
    show_default=True,
    metavar="SECONDS",
)
@click.option(
    "--user-session-expire-schedule",
    help="The interval between check if a user session is expired.",
    default=60 * 15,
    show_default=True,
    metavar="SECONDS",
)
def click_user_session(user, user_session_expire, user_login_expire, user_session_expire_schedule):
    global SESSION_EXPIRE, LOGIN_EXPIRE, TIME_BETWEEN_CHECKS

    SESSION_EXPIRE = user_session_expire
    LOGIN_EXPIRE = user_login_expire
    TIME_BETWEEN_CHECKS = user_session_expire_schedule

    for user_class in user:
        _methods[user_class.method] = user_class

    # Start the expire check via an async task
    loop = asyncio.get_event_loop()
    loop.create_task(check_expire())
