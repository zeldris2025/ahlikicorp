"""Progress of the product sync from LS Central, kept in one row.

The sync runs as a series of small ticks (one batch each), so everything it
needs to carry on where it stopped lives here rather than in memory: a
restart, a deploy or a night outside the window loses nothing.
"""

from django.db import models


class SyncState(models.Model):
    # A pass reads every product, a batch at a time, in item-number order.
    # The first pass is the first import; after that there is one a night.
    pass_offset = models.PositiveIntegerField(default=0, help_text='Products read so far in the current pass.')
    pass_started_at = models.DateTimeField(null=True, blank=True, help_text='Set while a pass is under way.')
    last_pass_day = models.DateField(null=True, blank=True, help_text='The night the last full pass finished.')
    first_import_completed_at = models.DateTimeField(null=True, blank=True)
    # Prices are refreshed from the whole price list every
    # LS_CENTRAL_PRICE_INTERVAL_MINUTES, all day, apart from the passes.
    prices_refreshed_at = models.DateTimeField(null=True, blank=True)
    prices_updated = models.PositiveIntegerField(default=0, help_text='Price changes picked up by the price refresh.')

    last_run_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_result = models.CharField(max_length=255, blank=True)
    last_error = models.TextField(blank=True)
    products_created = models.PositiveIntegerField(default=0)
    products_updated = models.PositiveIntegerField(default=0)

    # Stops two processes (or two app instances) running a batch at once.
    locked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'LS Central sync status'
        verbose_name_plural = 'LS Central sync status'

    def __str__(self):
        return 'LS Central sync status'

    @classmethod
    def load(cls):
        state, _ = cls.objects.get_or_create(pk=1)
        return state
