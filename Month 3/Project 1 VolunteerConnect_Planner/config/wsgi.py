"""WSGI config for VolunteerConnect."""
import os

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

# Fail fast: the deployed process must never boot without an environment-provided
# secret key. This runs only when the WSGI application is loaded (Render/Gunicorn),
# so management commands such as collectstatic are unaffected.
if not settings.SECRET_KEY:
    raise ImproperlyConfigured(
        'SECRET_KEY is not set. Supply it through the hosting platform environment.'
    )

application = get_wsgi_application()
