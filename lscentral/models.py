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


class SyncRun(models.Model):
    """One sync that did some work: every manual "Sync now", plus each
    automatic run that changed something or failed. Quiet automatic checks
    (nothing new, every 10 minutes) are not kept."""

    MANUAL, AUTOMATIC = 'manual', 'automatic'
    TRIGGERS = ((MANUAL, 'Manual (Sync now)'), (AUTOMATIC, 'Automatic'))

    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    trigger = models.CharField(max_length=10, choices=TRIGGERS)
    result = models.CharField(max_length=255, blank=True)
    error = models.TextField(blank=True)
    items_read = models.PositiveIntegerField(default=0, help_text='Products read from LS Central.')
    requests = models.PositiveIntegerField(default=0, help_text='Requests sent to LS Central.')
    added = models.PositiveIntegerField(default=0)
    updated = models.PositiveIntegerField(default=0, help_text='Products whose name, cost or unit changed.')
    repriced = models.PositiveIntegerField(default=0, help_text='Products whose selling price changed.')
    hidden = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ('-started_at', '-pk')
        verbose_name = 'LS Central sync result'
        verbose_name_plural = 'LS Central sync results'

    def __str__(self):
        return f'{self.get_trigger_display()} sync, {self.started_at:%d %b %Y %H:%M}'

    @property
    def seconds(self):
        if self.finished_at:
            return round((self.finished_at - self.started_at).total_seconds(), 1)
        return None


class SyncChange(models.Model):
    """What one sync run did to one product."""

    ADDED, UPDATED, PRICE, HIDDEN = 'added', 'updated', 'price', 'hidden'
    KINDS = ((ADDED, 'Added'), (PRICE, 'Price changed'), (UPDATED, 'Details changed'), (HIDDEN, 'Hidden'))
    LABELS = {'name': 'Name', 'price': 'Selling price', 'cost_price': 'Cost',
              'unit': 'Sales unit', 'is_active': 'Live'}
    MONEY = {'price', 'cost_price'}

    run = models.ForeignKey(SyncRun, on_delete=models.CASCADE, related_name='changes')
    product = models.ForeignKey('products.Product', on_delete=models.SET_NULL, null=True, blank=True)
    sku = models.CharField(max_length=60)
    name = models.CharField(max_length=160)
    kind = models.CharField(max_length=10, choices=KINDS)
    # {field: [old, new]}, values as text; old is null for an added product.
    details = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ('kind', 'name')

    def __str__(self):
        return f'{self.get_kind_display()}: {self.name} ({self.sku})'

    def lines(self):
        """[(label, old, new)] for display, money shown as $0.00."""
        out = []
        for field, (old, new) in self.details.items():
            fmt = (lambda v: f'${v}' if v not in (None, '') else '—') if field in self.MONEY else (
                lambda v: '—' if v in (None, '') else str(v))
            out.append((self.LABELS.get(field, field), fmt(old), fmt(new)))
        return out
