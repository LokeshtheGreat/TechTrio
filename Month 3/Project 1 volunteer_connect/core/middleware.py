"""Middleware for targeted cache-control protection on authenticated responses."""
from django.conf import settings


class AuthenticatedNoCacheMiddleware:
    """Prevent browser caching / bfcache retention on authenticated application pages.

    Must be placed after ``AuthenticationMiddleware`` so ``request.user`` is available.
    Static assets and unauthenticated public pages are excluded so normal caching
    continues to work where appropriate.
    """

    CACHE_CONTROL_VALUE = 'no-store, no-cache, must-revalidate, private'

    def __init__(self, get_response):
        self.get_response = get_response
        self.static_prefix = self._normalize_prefix(getattr(settings, 'STATIC_URL', '/static/'))
        self.media_prefix = self._normalize_prefix(getattr(settings, 'MEDIA_URL', ''))

    @staticmethod
    def _normalize_prefix(raw_url: str | None) -> str:
        value = (raw_url or '').strip()
        if not value or value == '/':
            return ''
        if not value.startswith('/'):
            value = '/' + value
        return value

    def _is_static_or_media_request(self, path: str) -> bool:
        if self.static_prefix and path.startswith(self.static_prefix):
            return True
        if self.media_prefix and path.startswith(self.media_prefix):
            return True
        return False

    def __call__(self, request):
        response = self.get_response(request)

        user = getattr(request, 'user', None)
        if (
            user is not None
            and user.is_authenticated
            and not self._is_static_or_media_request(request.path)
        ):
            response['Cache-Control'] = self.CACHE_CONTROL_VALUE
            response['Pragma'] = 'no-cache'
            response['Expires'] = '0'

        return response
