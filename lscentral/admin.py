from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils.html import format_html
from django.views.decorators.http import require_POST

from . import sync
from .models import SyncChange, SyncRun, SyncState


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
                         'sync_status': sync.status(state),
                         'recent_runs': SyncRun.objects.all()[:10]}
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
        result, sync_run = sync.run(force=True)
        level = messages.ERROR if result.startswith(('Failed', 'LS Central is not set up')) else (
            messages.WARNING if result.startswith('Another sync') else messages.SUCCESS)
        messages.add_message(request, level, result)
        if sync_run is not None:
            # Straight to what this run added and changed.
            return redirect('admin:lscentral_syncrun_change', sync_run.pk)
        return redirect('admin:lscentral_syncstate_changelist')


@admin.register(SyncRun)
class SyncRunAdmin(admin.ModelAdmin):
    """What each sync did: every manual "Sync now", and automatic runs that
    changed something or failed. Click one to see product by product."""

    list_display = ('started_at', 'trigger', 'result', 'items_read', 'added', 'repriced',
                    'updated', 'hidden', 'requests', 'seconds_taken')
    list_filter = ('trigger', 'started_at')
    list_display_links = ('started_at', 'result')
    date_hierarchy = 'started_at'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description='Seconds')
    def seconds_taken(self, obj):
        return obj.seconds

    def change_view(self, request, object_id, form_url='', extra_context=None):
        """A read-only results page rather than an edit form."""
        if not self.has_view_permission(request):
            raise PermissionDenied
        sync_run = get_object_or_404(SyncRun, pk=object_id)
        kind = request.GET.get('kind', '')
        query = request.GET.get('q', '').strip()
        changes = sync_run.changes.select_related('product')
        counts = {k: 0 for k, _ in SyncChange.KINDS}
        for k in changes.values_list('kind', flat=True):
            counts[k] += 1
        if kind in counts:
            changes = changes.filter(kind=kind)
        if query:
            from django.db.models import Q
            changes = changes.filter(Q(name__icontains=query) | Q(sku__icontains=query))
        context = {
            **self.admin_site.each_context(request),
            'opts': self.model._meta,
            'title': str(sync_run),
            'run': sync_run,
            'kinds': [(k, label, counts[k]) for k, label in SyncChange.KINDS],
            'kind': kind,
            'query': query,
            'changes': changes[:2000],
            'shown_all': changes.count() <= 2000,
            'status_url': reverse('admin:lscentral_syncstate_changelist'),
        }
        return render(request, 'admin/lscentral/syncrun/results.html', context)
