from aiohttp import web
from typing import Tuple

from .base import User as BaseUser
from ..user_session import get_login_redirect_uri

# !!!!!!!
# WARNING - Never use this in production. It allows anyone to login as anyone
# !!!!!!!


class User(BaseUser):
    method = "developer"
    routes = web.RouteTableDef()

    def get_authorize_page(self, state):
        return web.Response(
            body="<html><body>"
            "<h1>Developer login</h1>"
            "Username:"
            "<form method=POST action='/user/developer'>"
            f"<input type='hidden' name='code' value='{state}'>"
            "<input type='text' name='username'>"
            "<input type='submit' value='Login'>"
            "</form></body></html>",
            content_type="text/html",
        )

    def force_login(self, username):
        self.id = username
        self.display_name = username

    def get_git_author(self) -> Tuple[str, str]:
        return (self.display_name, "developer@localhost")

    @staticmethod
    @routes.post("/user/developer")
    async def login_github_callback(request):
        data = await request.text()

        payload = {}
        for key_value in data.split("&"):
            key, _, value = key_value.partition("=")
            payload[key] = value

        username = payload["username"]
        code = payload["code"]

        redirect_uri = get_login_redirect_uri(request, User.method, code)

        user = User()
        user.force_login(username)
        return user.validate(redirect_uri)

    @staticmethod
    def get_description():
        return "Login as developer"

    @staticmethod
    def get_settings_url():
        return ""
