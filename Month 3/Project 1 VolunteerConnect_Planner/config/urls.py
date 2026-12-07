"""Root URL configuration for VolunteerConnect."""
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('accounts.urls')),
    path('', include('core.urls')),
    path('', include('events.urls')),
    path('', include('shifts.urls')),
    path('', include('audit.urls')),
    path('', include('chat.urls')),
]

handler403 = 'core.views.access_denied_view'
