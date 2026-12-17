"""One tick of the LS Central product sync.

Each tick moves at most one batch (LS_CENTRAL_BATCH_SIZE products, with
their prices), so a run never puts more than a light load on LS Central or
on this site. The first import runs at any hour until every product is in;
after that the sync keeps to the nightly window.

The products web service has no "last changed" date, so the sync works in
passes: a pass reads every product, a batch per tick, in item-number order,
until a short page says there are no more. The first pass is the first
import. After that one pass runs each night, which refreshes every name and
price (about 4 hours for 4,500 products at 200 every 10 minutes).

Prices do not wait for the night either: every
LS_CENTRAL_PRICE_INTERVAL_MINUTES (30 by default), all day, the whole price
list is read (about 6 requests, a few seconds) and any product whose price
changed is updated. The price API has no "last changed" date, so reading
the whole list is the only way to spot changes.

New products do not wait for the night: once the first import is done,
every tick also asks for items numbered after the highest one already here
(LS Central numbers new items in sequence), at any hour. That is one small
request, so a product added in LS Central shows up within one interval.
"""

import logging
import time
from datetime import datetime, time as dt_time, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from products.models import Brand, Category, Product

from . import client
from .models import SyncChange, SyncRun, SyncState

logger = logging.getLogger(__name__)

LOCK_MINUTES = 15
# Sync results older than this are deleted.
KEEP_RUNS_DAYS = 90
# The products web service carries no category, so imported products share one.
CATEGORY_NAME, CATEGORY_SLUG = 'Uncategorised', 'uncategorised'
UNIT_KEY = 'Sales unit'
# LS Central items used for returns and other back-office entries, not for
# sale. They are never imported, and hidden if they already were.
SKIPPED_ITEMS = {'TRUCK SUNDRY', 'ITEMDEFAULT'}


# ---------------------------------------------------------------------------
# The nightly window

def _parse_time(value):
    hours, _, minutes = value.strip().partition(':')
    return dt_time(int(hours) % 24, int(minutes or 0))


def in_window(now=None):
    """Whether `now` (site time) is inside the sync window. The window may
    run past midnight: 19:00-00:00 and 22:00-05:00 both work."""
    local = timezone.localtime(now or timezone.now()).time()
    start = _parse_time(settings.LS_CENTRAL_WINDOW_START)
    end = _parse_time(settings.LS_CENTRAL_WINDOW_END)
    if start == end:
        return True
    if start < end:
        return start <= local < end
    return local >= start or local < end


def window_day(now=None):
    """The date the current night's window opened on, so a window that runs
    past midnight still counts as one night."""
    local = timezone.localtime(now or timezone.now())
    start = _parse_time(settings.LS_CENTRAL_WINDOW_START)
    if local.time() < start:
        return local.date() - timedelta(days=1)
    return local.date()


# ---------------------------------------------------------------------------
# Writing products

def _decimal(value):
    try:
        return Decimal(str(value)).quantize(Decimal('0.01'))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _brand():
    qs = Brand.objects.all()
    if settings.LS_CENTRAL_BRAND_SLUG:
        brand = qs.filter(slug=settings.LS_CENTRAL_BRAND_SLUG).first()
        if brand:
            return brand
        raise client.LsCentralError(f'No group company has the slug "{settings.LS_CENTRAL_BRAND_SLUG}".')
    brand = qs.first()
    if not brand:
        raise client.LsCentralError('Add a group company first: imported products are filed under one.')
    return brand


def _text(value):
    return None if value is None else str(value)


class RunLog:
    """What one sync run read and changed, for the admin's results page."""

    def __init__(self):
        self.changes = []
        self.items_read = 0
        self._by_sku = {}

    def add(self, kind, product, details):
        """One row per product per run: a product renamed in the batch and
        then repriced by the price refresh shows both on one row."""
        earlier = self._by_sku.get(product.sku)
        if earlier is None:
            change = SyncChange(kind=kind, product=product, sku=product.sku,
                                name=product.name, details=details)
            self.changes.append(change)
            self._by_sku[product.sku] = change
            return
        for field, (old, new) in details.items():
            if field in earlier.details:
                earlier.details[field][1] = new  # keep the first old value
            else:
                earlier.details[field] = [old, new]
        if earlier.kind not in (SyncChange.ADDED, SyncChange.HIDDEN):
            earlier.kind = (SyncChange.PRICE if set(earlier.details) == {'price'}
                            else SyncChange.UPDATED)


def apply_items(items, price_lines, now, log=None):
    """Create or update a product for each LS Central item. Returns (created, updated).

    Each product is saved on its own rather than the batch in one
    transaction: on SQLite (Azure's shared /home storage) a long transaction
    would lock the website out of the database until the whole batch was
    written. A batch cut short is simply read again later, and re-applying
    it updates the same products, never duplicates them.
    """
    today = timezone.localdate(now)
    lines_by_item = {}
    for line in price_lines:
        lines_by_item.setdefault(line.get('ProductNo'), []).append(line)

    numbers = [str(item.get('No') or '').strip() for item in items]
    existing = {p.sku: p for p in Product.objects.filter(sku__in=[n for n in numbers if n])}
    brand = category = None
    created = updated = 0
    if log is not None:
        log.items_read += len(items)

    for item, number in zip(items, numbers):
        if number.upper() in SKIPPED_ITEMS:
            hidden = existing.get(number)
            if hidden is not None and hidden.is_active:
                hidden.is_active = False
                hidden.save(update_fields=['is_active', 'updated_at'])
                if log is not None:
                    log.add(SyncChange.HIDDEN, hidden, {'is_active': ['Yes', 'No']})
            continue
        name = ' '.join(str(item.get('Description') or '').split())[:160]
        if not number or not name:
            continue
        unit = (item.get('Sales_Unit_of_Measure') or '').strip()
        price = _decimal(client.current_price(lines_by_item.get(number, []), unit, today))
        cost = _decimal(item.get('Unit_Cost'))

        product = existing.get(number)
        if product is None:
            brand = brand or _brand()
            category = category or Category.objects.get_or_create(
                slug=CATEGORY_SLUG, defaults={'name': CATEGORY_NAME})[0]
            product = Product(
                sku=number[:60],
                name=name,
                description=name,
                brand=brand,
                category=category,
                price=price,
                cost_price=cost or 0,
                specifications={UNIT_KEY: unit} if unit else {},
                ls_synced_at=now,
            )
            product.save()
            created += 1
            if log is not None:
                details = {'price': [None, _text(price)], 'cost_price': [None, _text(cost or 0)],
                           'unit': [None, unit or None]}
                log.add(SyncChange.ADDED, product, {k: v for k, v in details.items() if v[1] is not None})
            continue

        changed, details = [], {}
        if product.name != name:
            details['name'] = [product.name, name]
            product.name = name
            changed.append('name')
        # A product dropped from the price list keeps its last known price.
        if price is not None and product.price != price:
            details['price'] = [_text(product.price), _text(price)]
            product.price = price
            changed.append('price')
        if cost is not None and product.cost_price != cost:
            details['cost_price'] = [_text(product.cost_price), _text(cost)]
            product.cost_price = cost
            changed.append('cost_price')
        specs = product.specifications if isinstance(product.specifications, dict) else {}
        if unit and specs.get(UNIT_KEY) != unit:
            details['unit'] = [specs.get(UNIT_KEY), unit]
            product.specifications = {**specs, UNIT_KEY: unit}
            changed.append('specifications')
        product.ls_synced_at = now
        product.save(update_fields=changed + ['ls_synced_at', 'updated_at'])
        if changed:
            updated += 1
            if log is not None:
                kind = SyncChange.PRICE if changed == ['price'] else SyncChange.UPDATED
                log.add(kind, product, details)
    return created, updated


# ---------------------------------------------------------------------------
# The schedule

NOT_DUE = 'Not due yet.'
NO_NEW = 'No new products.'


def _price_interval():
    return timedelta(minutes=max(10, int(getattr(settings, 'LS_CENTRAL_PRICE_INTERVAL_MINUTES', 30))))


def prices_due(state, now):
    return state.prices_refreshed_at is None or now - state.prices_refreshed_at >= _price_interval() - DUE_SLACK


def refresh_prices(now, log=None):
    """Update every synced product whose price on the price list changed.
    Returns how many changed. Products dropped from the list keep their
    last price, as in the nightly pass."""
    lines_by_item = {}
    for line in client.fetch_prices():
        lines_by_item.setdefault(line.get('ProductNo'), []).append(line)
    today = timezone.localdate(now)
    changed = []
    products = (Product.objects.filter(ls_synced_at__isnull=False)
                .exclude(sku__in=SKIPPED_ITEMS).only('id', 'sku', 'name', 'price', 'specifications'))
    for product in products.iterator():
        lines = lines_by_item.get(product.sku)
        if not lines:
            continue
        specs = product.specifications if isinstance(product.specifications, dict) else {}
        price = _decimal(client.current_price(lines, specs.get(UNIT_KEY, ''), today))
        if price is not None and product.price != price:
            if log is not None:
                log.add(SyncChange.PRICE, product, {'price': [_text(product.price), _text(price)]})
            product.price = price
            product.updated_at = now
            changed.append(product)
    # Only the changed rows are written, in small groups so the site's
    # database is never held for long.
    Product.objects.bulk_update(changed, ['price', 'updated_at'], batch_size=100)
    return len(changed)
# The scheduler checks every minute; allow for that much drift.
DUE_SLACK = timedelta(seconds=30)


def _interval():
    return timedelta(minutes=max(1, settings.LS_CENTRAL_INTERVAL_MINUTES))


def is_due(state, now):
    """One batch per interval, however many server processes are checking:
    the last run is shared through the database."""
    return state.last_run_at is None or now - state.last_run_at >= _interval() - DUE_SLACK


def _next_window_start(after):
    local = timezone.localtime(after)
    start = timezone.make_aware(
        datetime.combine(local.date(), _parse_time(settings.LS_CENTRAL_WINDOW_START)), local.tzinfo)
    return start if start > local else start + timedelta(days=1)


def _when(dt, now):
    local, today = timezone.localtime(dt), timezone.localdate(now)
    clock = local.strftime('%I:%M %p').lstrip('0')
    if local.date() == today:
        return f'today at {clock}'
    if local.date() == today + timedelta(days=1):
        return f'tomorrow at {clock}'
    return f'{local:%d %b} at {clock}'


def status(state, now=None):
    """Plain-language lines for the admin status page."""
    now = now or timezone.now()
    window = f'{settings.LS_CENTRAL_WINDOW_START}–{settings.LS_CENTRAL_WINDOW_END}'
    schedule = (f'{settings.LS_CENTRAL_BATCH_SIZE} products every '
                f'{settings.LS_CENTRAL_INTERVAL_MINUTES} minutes; all day for the first import, '
                f'then between {window} (Samoa time) for nightly updates. '
                f'New products are checked for every {settings.LS_CENTRAL_INTERVAL_MINUTES} minutes '
                f'and prices refreshed every {int(_price_interval().total_seconds() // 60)} minutes, all day')
    if state.first_import_completed_at is None:
        stage = (f'First import: {state.pass_offset} products read so far. '
                 'Runs around the clock until every product is in.')
    elif state.pass_started_at is not None:
        stage = (f'First import finished {_when(state.first_import_completed_at, now)}. '
                 f'Tonight\'s update: {state.pass_offset} products checked so far.')
    else:
        stage = (f'First import finished {_when(state.first_import_completed_at, now)}. '
                 'Now updating names once a night.')
    if state.prices_refreshed_at is not None:
        stage += f' Prices last refreshed {_when(state.prices_refreshed_at, now)}.'

    if not settings.LS_CENTRAL_ENABLED:
        return {'on': False, 'schedule': schedule, 'stage': stage,
                'next': 'Automatic sync is off. Set LS_CENTRAL_ENABLED=true to switch it on.'}
    missing = client.missing_settings()
    if missing:
        return {'on': False, 'schedule': schedule, 'stage': stage,
                'next': f'Not set up yet; missing {", ".join(missing)}.'}

    due = max(now, state.last_run_at + _interval()) if state.last_run_at else now
    done_tonight = (state.first_import_completed_at is not None and state.pass_started_at is None
                    and state.last_pass_day == window_day(now) and in_window(now))
    if done_tonight:
        due = _next_window_start(now)
    elif state.first_import_completed_at is not None and not in_window(due):
        due = _next_window_start(due)
    nxt = 'Next batch: any moment now.' if due <= now + DUE_SLACK else f'Next batch: {_when(due, now)}.'
    return {'on': True, 'schedule': schedule, 'stage': stage, 'next': nxt}


# ---------------------------------------------------------------------------
# The tick

def _acquire(now):
    SyncState.load()
    free = Q(locked_until__isnull=True) | Q(locked_until__lt=now)
    return SyncState.objects.filter(pk=1).filter(free).update(
        locked_until=now + timedelta(minutes=LOCK_MINUTES)) == 1


def _new_items(now, batch_size, log=None):
    """Bring in products numbered after the highest synced one. Returns how
    many were added.

    Only ordinary item numbers (letters then digits, like AL10004831) count
    towards the highest: LS Central also has a few named items such as
    "TRUCK SUNDRY" that sort after them and would hide every new number.
    They come back in each answer; the skipped ones are ignored and any
    other named item is updated.
    """
    last = (Product.objects.filter(ls_synced_at__isnull=False, sku__regex=r'^[A-Za-z]*[0-9]+$')
            .order_by('-sku').values_list('sku', flat=True).first())
    if not last:
        return 0
    items = client.fetch_items_after(last, batch_size)
    numbers = sorted(str(i.get('No') or '').strip() for i in items if i.get('No'))
    if not numbers:
        return 0
    created, _ = apply_items(items, client.fetch_prices(numbers[0], numbers[-1]), now, log)
    return created


def _batch(state, now, batch_size, force=False, log=None):
    """Fetch and apply one batch; returns a one-line summary. `force` (a
    manual run) starts a new pass even when tonight's is already done."""
    first_import = state.first_import_completed_at is None
    if state.pass_started_at is None:
        if not force and not first_import and state.last_pass_day == window_day(now):
            return 'Up to date for tonight.'
        state.pass_started_at = now
        state.pass_offset = 0

    items = client.fetch_items(skip=state.pass_offset, top=batch_size)
    numbers = sorted(str(i.get('No') or '').strip() for i in items if i.get('No'))
    price_lines = client.fetch_prices(numbers[0], numbers[-1]) if numbers else []
    created, updated = apply_items(items, price_lines, now, log)

    state.pass_offset += len(items)
    state.products_created += created
    state.products_updated += updated
    label = 'First import' if first_import else 'Nightly update'
    if len(items) < batch_size:
        read = state.pass_offset
        state.pass_started_at = None
        state.pass_offset = 0
        state.last_pass_day = window_day(now)
        if first_import:
            state.first_import_completed_at = now
        return f'{label} finished: {read} products read.'
    return f'{label}: {state.pass_offset} products read so far ({created} new, {updated} changed).'


def run_tick(now=None, force=False):
    """Run one batch if it is time to. Returns a one-line summary.

    force=True (the admin's "Sync 200 now" button, or --force) runs one
    batch straight away, outside the window and even with the scheduled
    sync switched off.
    """
    return run(now, force)[0]


def _record(log, now, force, result, error, elapsed, requests):
    """Keep this run's results if anyone would want to see them: every
    manual run, and automatic runs that changed something or failed."""
    if not (force or log.changes or error):
        return None
    kinds = [c.kind for c in log.changes]
    sync_run = SyncRun.objects.create(
        started_at=now, finished_at=now + timedelta(seconds=elapsed),
        trigger=SyncRun.MANUAL if force else SyncRun.AUTOMATIC,
        result=result[:255], error=error, items_read=log.items_read, requests=requests,
        added=kinds.count(SyncChange.ADDED), hidden=kinds.count(SyncChange.HIDDEN),
        repriced=sum('price' in c.details for c in log.changes if c.kind != SyncChange.ADDED),
        updated=sum(c.kind == SyncChange.UPDATED and set(c.details) != {'price'} for c in log.changes),
    )
    for change in log.changes:
        change.run = sync_run
    SyncChange.objects.bulk_create(log.changes, batch_size=500)
    SyncRun.objects.filter(started_at__lt=now - timedelta(days=KEEP_RUNS_DAYS)).delete()
    return sync_run


def run(now=None, force=False):
    """run_tick, also returning the SyncRun recorded for it (or None)."""
    now = now or timezone.now()
    if not settings.LS_CENTRAL_ENABLED and not force:
        return 'LS Central sync is switched off (LS_CENTRAL_ENABLED).', None
    missing = client.missing_settings()
    if missing:
        return f'LS Central is not set up yet; missing {", ".join(missing)}.', None
    state = SyncState.load()
    new_only = False
    if not force:
        if not is_due(state, now):
            return NOT_DUE, None
        # Outside the window only new products are fetched.
        new_only = state.first_import_completed_at is not None and not in_window(now)
    if not _acquire(now):
        return 'Another sync is already running.', None

    log, error = RunLog(), ''
    started, requests_before = time.monotonic(), client.requests_made

    state = SyncState.load()
    check_new = state.first_import_completed_at is not None
    state.last_run_at = now
    previous_result = state.last_result
    try:
        size = settings.LS_CENTRAL_BATCH_SIZE
        result = '' if new_only else _batch(state, now, size, force=force, log=log)
        notes = []
        added = _new_items(now, size, log) if check_new else 0
        if added:
            state.products_created += added
            notes.append(f'{added} new product{"s" if added != 1 else ""} added.')
        if check_new and (force or prices_due(state, now)):
            repriced = refresh_prices(now, log)
            state.prices_refreshed_at = now
            state.prices_updated += repriced
            if repriced:
                notes.append(f'{repriced} price{"s" if repriced != 1 else ""} updated.')
        if notes:
            result = ' '.join([result] + notes).strip()
        elif new_only:
            result = NO_NEW
        state.last_success_at = now
        state.last_error = ''
    except Exception as exc:  # recorded and retried on the next tick
        logger.exception('LS Central sync failed')
        result = f'Failed: {exc}'
        error = state.last_error = str(exc)[:2000]
    finally:
        state.locked_until = None
    # A quiet check keeps the last real result on the status page.
    state.last_result = previous_result if result == NO_NEW else result[:255]
    state.save()
    sync_run = _record(log, now, force, result, error, time.monotonic() - started,
                       client.requests_made - requests_before)
    return result, sync_run


def reset_import():
    """Start over with a first import (existing products are updated, not duplicated)."""
    SyncState.objects.filter(pk=1).delete()
    SyncState.load()
