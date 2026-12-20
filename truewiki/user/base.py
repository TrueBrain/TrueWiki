import datetime

from aiohttp import web
from typing import Tuple

from ..user_session import (
    SESSION_COOKIE_NAME,
    add_user,
    create_bearer_token,
    delete_user,
    get_session_expire,
    remove_login_cookie,
    set_cookie,
)


class User:
    method = None  # type: str

    def __init__(self):
        self.bearer_token = None
        self.session_expire = None
        self.display_name = None
        self.id = None

    @property
    def full_id(self):
        if self.id is None:
            return None

        return f"{self.method}:{self.id}"

    def is_logged_in(self):
        return self.id is not None

    def logout(self):
        delete_user(self)

    def check_expire(self):
        if self.session_expire and datetime.datetime.now() > self.session_expire:
            self.logout()
            return None

        return self

    def validate(self, redirect_uri):
        self.bearer_token = create_bearer_token()
        self.session_expire = datetime.datetime.now() + datetime.timedelta(seconds=get_session_expire())

        add_user(self)

        response = web.HTTPFound(location=redirect_uri)
        remove_login_cookie(response)
        set_cookie(response, SESSION_COOKIE_NAME, self.bearer_token, get_session_expire())
        return response

    def get_git_author(self) -> Tuple[str, str]:
        raise NotImplementedError()

    def get_authorize_page(self, state):
        raise NotImplementedError()

    @staticmethod
    def get_description():
        raise NotImplementedError()

    @staticmethod
    def get_settings_url():
        raise NotImplementedError()
