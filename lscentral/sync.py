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
"""

import logging
from datetime import datetime, time as dt_time, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from products.models import Brand, Category, Product

from . import client
from .models import SyncState

logger = logging.getLogger(__name__)

LOCK_MINUTES = 15
# The products web service carries no category, so imported products share one.
CATEGORY_NAME, CATEGORY_SLUG = 'Uncategorised', 'uncategorised'
UNIT_KEY = 'Sales unit'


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


def apply_items(items, price_lines, now):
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

    for item, number in zip(items, numbers):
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
            Product(
                sku=number[:60],
                name=name,
                description=name,
                brand=brand,
                category=category,
                price=price,
                cost_price=cost or 0,
                specifications={UNIT_KEY: unit} if unit else {},
                ls_synced_at=now,
            ).save()
            created += 1
            continue

        changed = []
        if product.name != name:
            product.name = name
            changed.append('name')
        # A product dropped from the price list keeps its last known price.
        if price is not None and product.price != price:
            product.price = price
            changed.append('price')
        if cost is not None and product.cost_price != cost:
            product.cost_price = cost
            changed.append('cost_price')
        specs = product.specifications if isinstance(product.specifications, dict) else {}
        if unit and specs.get(UNIT_KEY) != unit:
            product.specifications = {**specs, UNIT_KEY: unit}
            changed.append('specifications')
        product.ls_synced_at = now
        product.save(update_fields=changed + ['ls_synced_at', 'updated_at'])
        if changed:
            updated += 1
    return created, updated


# ---------------------------------------------------------------------------
# The schedule

NOT_DUE = 'Not due yet.'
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
                f'then between {window} (Samoa time) for nightly updates')
    if state.first_import_completed_at is None:
        stage = (f'First import: {state.pass_offset} products read so far. '
                 'Runs around the clock until every product is in.')
    elif state.pass_started_at is not None:
        stage = (f'First import finished {_when(state.first_import_completed_at, now)}. '
                 f'Tonight\'s update: {state.pass_offset} products checked so far.')
    else:
        stage = (f'First import finished {_when(state.first_import_completed_at, now)}. '
                 'Now updating names and prices once a night.')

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


def _batch(state, now, batch_size, force=False):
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
    created, updated = apply_items(items, price_lines, now)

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
    now = now or timezone.now()
    if not settings.LS_CENTRAL_ENABLED and not force:
        return 'LS Central sync is switched off (LS_CENTRAL_ENABLED).'
    missing = client.missing_settings()
    if missing:
        return f'LS Central is not set up yet; missing {", ".join(missing)}.'
    if not force:
        state = SyncState.load()
        if state.first_import_completed_at is not None and not in_window(now):
            return 'Outside the sync window.'
        if not is_due(state, now):
            return NOT_DUE
    if not _acquire(now):
        return 'Another sync is already running.'

    state = SyncState.load()
    state.last_run_at = now
    try:
        result = _batch(state, now, settings.LS_CENTRAL_BATCH_SIZE, force=force)
        state.last_success_at = now
        state.last_error = ''
    except Exception as exc:  # recorded and retried on the next tick
        logger.exception('LS Central sync failed')
        result = f'Failed: {exc}'
        state.last_error = str(exc)[:2000]
    finally:
        state.locked_until = None
    state.last_result = result[:255]
    state.save()
    return result


def reset_import():
    """Start over with a first import (existing products are updated, not duplicated)."""
    SyncState.objects.filter(pk=1).delete()
    SyncState.load()
