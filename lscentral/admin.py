from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.urls import path
from django.views.decorators.http import require_POST

from . import sync
from .models import SyncState


@admin.register(SyncState)
class SyncStateAdmin(admin.ModelAdmin):
    """Where the LS Central sync has got to, with a button to pull the next
    batch straight away instead of waiting for the nightly window."""

    change_list_template = 'admin/lscentral/syncstate/change_list.html'
    list_display = ('__str__', 'first_import_completed_at', 'pass_offset', 'last_pass_day',
                    'products_created', 'products_updated', 'last_run_at', 'last_result', 'last_error')
    readonly_fields = [f.name for f in SyncState._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        state = SyncState.load()  # so the status row shows before the first run
        extra_context = {**(extra_context or {}),
                         'batch_size': sync.settings.LS_CENTRAL_BATCH_SIZE,
                         'sync_status': sync.status(state)}
        return super().changelist_view(request, extra_context)

    def get_urls(self):
        return [
            path('sync-now/', self.admin_site.admin_view(self.sync_now_view), name='lscentral_syncstate_sync_now'),
        ] + super().get_urls()

    @staticmethod
    @require_POST
    def sync_now_view(request):
        """Pull one batch (200 products) now, ignoring the window."""
        if not request.user.has_perm('lscentral.change_syncstate'):
            raise PermissionDenied
        result = sync.run_tick(force=True)
        level = messages.ERROR if result.startswith(('Failed', 'LS Central is not set up')) else (
            messages.WARNING if result.startswith('Another sync') else messages.SUCCESS)
        messages.add_message(request, level, result)
        return redirect('admin:lscentral_syncstate_changelist')
