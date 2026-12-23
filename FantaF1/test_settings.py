"""Settings used by `manage.py test` (see manage.py).

Only what makes the tests fast and independent from .env: never the remote
database in DATABASE_URL, no slow password hashing, no collectstatic manifest.
"""
from FantaF1.settings import *  # noqa: F401,F403

# Without .env (e.g. unreadable in the Claude Code sandbox) settings.py has no
# SECRET_KEY and turns on the production HTTPS block: tests stay on plain HTTP.
SECRET_KEY = "test-only-not-a-secret"
SECURE_SSL_REDIRECT = False
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

# PBKDF2 is slow on purpose: it took 90% of the suite.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# Tests run with DEBUG=False, where the WhiteNoise storage needs the manifest
# made by collectstatic: use the plain storage, without hashes in file names.
STORAGES = {
    **STORAGES,  # noqa: F405
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
