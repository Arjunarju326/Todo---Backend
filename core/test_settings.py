"""Offline regression settings: python manage.py test api --settings=core.test_settings."""

import os

# Tests must never use the real service keys or the application database.
os.environ["GEMINI_API_KEY"] = ""
os.environ["TAVILY_API_KEY"] = ""
os.environ["NIVA_DISABLE_BACKGROUND"] = "1"

from .settings import *  # noqa: F403,E402

from api.niva.flags import ALL_FLAGS  # noqa: E402

for _flag_name in ALL_FLAGS:
    os.environ[_flag_name] = "0"

DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
