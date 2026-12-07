"""URL routes for Event Chat, Shift Chat, and incremental polling/messaging APIs."""
from django.urls import path

from . import views

app_name = 'chat'

urlpatterns = [
    path('events/<int:event_id>/chat/', views.event_chat_view, name='event_chat'),
    path('shifts/<int:shift_id>/chat/', views.shift_chat_view, name='shift_chat'),
    path('chat/rooms/<int:room_id>/messages/', views.chat_messages_api, name='room_messages'),
    path('chat/rooms/<int:room_id>/send/', views.chat_send_message_view, name='room_send'),
    path('chat/rooms/<int:room_id>/read-cursor/', views.chat_update_read_cursor_view, name='room_read_cursor'),
]
