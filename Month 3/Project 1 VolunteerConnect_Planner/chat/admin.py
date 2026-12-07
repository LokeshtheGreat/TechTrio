from django.contrib import admin

from .models import ChatMessage, ChatReadCursor, ChatRoom


@admin.register(ChatRoom)
class ChatRoomAdmin(admin.ModelAdmin):
    list_display = ('id', 'room_type', 'event', 'shift', 'created_at')
    list_filter = ('room_type',)
    readonly_fields = ('room_type', 'event', 'shift', 'created_at')

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ('id', 'room', 'safe_sender', 'sender_role_snapshot', 'created_at')
    list_filter = ('sender_role_snapshot', 'room__room_type')
    readonly_fields = ('room', 'sender', 'sender_role_snapshot', 'body', 'created_at')

    @admin.display(description='Sender', ordering='sender__username')
    def safe_sender(self, obj: ChatMessage) -> str:
        return obj.sender.display_username

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ChatReadCursor)
class ChatReadCursorAdmin(admin.ModelAdmin):
    list_display = ('id', 'room', 'safe_user', 'last_read_message_id', 'updated_at')
    readonly_fields = ('updated_at',)

    @admin.display(description='User', ordering='user__username')
    def safe_user(self, obj: ChatReadCursor) -> str:
        return obj.user.display_username
