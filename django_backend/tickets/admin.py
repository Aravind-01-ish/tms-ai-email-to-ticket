
from django.contrib import admin
from .models import Ticket, TicketComment


class TicketCommentInline(admin.TabularInline):
    model = TicketComment
    fk_name = 'ticket'
    extra = 0
    can_delete = False

    fields = (
        'comment',
        'message_id',
        'thread_id',
        'created_at',
    )

    readonly_fields = (
        'comment',
        'message_id',
        'thread_id',
        'created_at',
    )


@admin.register(Ticket)
class TicketAdmin(admin.ModelAdmin):

    list_display = (
        'ticket_id',
        'customer_id',
        'product_id',
        'category',
        'priority',
        'status',
        'site',
    )

    search_fields = (
        'ticket_id',
        'customer_id',
        'product_id',
        'subject',
        'description',
    )

    list_filter = (
        'category',
        'priority',
        'status',
        'site',
    )

    ordering = ('-created_at',)
    inlines = [TicketCommentInline]
