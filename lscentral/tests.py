from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings

from accounts.tests import login_verified
from products.models import Brand, Product

from . import client, scheduler, sync
from .models import SyncState

APIA = ZoneInfo('Pacific/Apia')
CONFIGURED = dict(
    LS_CENTRAL_ENABLED=True, LS_CENTRAL_AUTH='oauth',
    LS_CENTRAL_TENANT_ID='t', LS_CENTRAL_CLIENT_ID='c', LS_CENTRAL_CLIENT_SECRET='s',
    LS_CENTRAL_COMPANY_ID='co', LS_CENTRAL_PRICE_LIST='SET', LS_CENTRAL_BRAND_SLUG='',
    LS_CENTRAL_BATCH_SIZE=2, LS_CENTRAL_WINDOW_START='19:00', LS_CENTRAL_WINDOW_END='00:00',
)


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=APIA)


def item(number, name, unit='CASE', cost='6.00'):
    return {'No': number, 'Description': name, 'Sales_Unit_of_Measure': unit, 'Unit_Cost': cost}


def price(number, value, unit='CASE', start='2025-09-30', end='0001-01-01', line=1, status='Active'):
    return {'ProductNo': number, 'UnitPrice': value, 'UnitOfMeasureCode': unit, 'StartingDate': start,
            'EndingDate': end, 'LineNo': line, 'Status': status}


@override_settings(**CONFIGURED)
class WindowTests(TestCase):
    def test_evening_window_to_midnight(self):
        self.assertFalse(sync.in_window(at(14, 18, 59)))
        self.assertTrue(sync.in_window(at(14, 19, 0)))
        self.assertTrue(sync.in_window(at(14, 23, 59)))
        self.assertFalse(sync.in_window(at(15, 0, 0)))
        self.assertFalse(sync.in_window(at(15, 10, 0)))

    @override_settings(LS_CENTRAL_WINDOW_START='22:00', LS_CENTRAL_WINDOW_END='05:00')
    def test_window_past_midnight_is_one_night(self):
        self.assertTrue(sync.in_window(at(15, 2, 0)))
        self.assertEqual(sync.window_day(at(15, 2, 0)), sync.window_day(at(14, 23, 0)))


class PriceTests(TestCase):
    today = date(2026, 12, 14)

    def test_latest_started_line_for_the_sales_unit(self):
        lines = [
            price('A', 10, start='2025-09-30'),
            price('A', 12, start='2026-12-01'),
            price('A', 99, start='2027-01-01'),          # not started yet
            price('A', 5, unit='EACH', start='2026-12-10'),  # another unit
            price('A', 50, start='2026-12-05', status='Inactive'),
            price('A', 40, start='2026-12-02', end='2026-12-10'),  # ended
        ]
        self.assertEqual(client.current_price(lines, 'CASE', self.today), 12)

    def test_same_start_date_takes_the_line_added_last(self):
        lines = [price('A', 42.783, line=5), price('A', 42.779, line=9)]
        self.assertEqual(client.current_price(lines, 'CASE', self.today), 42.779)

    def test_no_usable_line(self):
        self.assertIsNone(client.current_price([price('A', 5, unit='EACH')], 'CASE', self.today))


@override_settings(**CONFIGURED)
@patch('lscentral.client.fetch_items_after', return_value=[])
@patch('lscentral.client.fetch_prices')
@patch('lscentral.client.fetch_items')
class SyncTests(TestCase):
    def setUp(self):
        Brand.objects.create(name='Ah Liki Wholesale', slug='wholesale', tagline='t', description='d')

    def test_outside_window_only_new_products_are_fetched(self, fetch, prices, after):
        SyncState.objects.create(pk=1, first_import_completed_at=at(13, 20), last_result='Nightly update finished.')
        # A named item sorts after the numbers but must not hide new ones.
        sync.apply_items([item('AL10004831', 'Rice'), item('TRUCK SUNDRY', 'Truck sundry')], [], at(13, 20))
        self.assertEqual(sync.run_tick(at(14, 10)), sync.NO_NEW)
        fetch.assert_not_called()
        after.assert_called_with('AL10004831', 2)
        # A quiet check leaves the last real result on the status page.
        self.assertEqual(SyncState.load().last_result, 'Nightly update finished.')

        # A product added in LS Central arrives on the next tick, priced.
        after.return_value = [item('AL10004832', 'Big Black Sacks Drum Liners 120Lx50packs')]
        prices.return_value = [price('AL10004832', '45.00')]
        self.assertEqual(sync.run_tick(at(14, 10, 5)), sync.NOT_DUE)
        self.assertEqual(sync.run_tick(at(14, 10, 10)), '1 new product added.')
        prices.assert_called_with('AL10004832', 'AL10004832')
        liners = Product.objects.get(sku='AL10004832')
        self.assertEqual(liners.price, Decimal('45.00'))
        after.assert_called_with('AL10004831', 2)
        sync.run_tick(at(14, 10, 20))
        after.assert_called_with('AL10004832', 2)
        fetch.assert_not_called()

    def test_returns_items_are_never_imported(self, fetch, prices, after):
        prices.return_value = []
        # One already imported before it was skipped is hidden, not deleted.
        Product.objects.create(name='Itemdefault', sku='ITEMDEFAULT', brand=Brand.objects.get(),
                               category=sync.Category.objects.create(name='U', slug='u'), description='x')
        sync.apply_items([item('A1', 'Rice'), item('TRUCK SUNDRY', 'Truck sundry'),
                          item('ITEMDEFAULT', 'Itemdefault')], [], at(14, 19))
        self.assertFalse(Product.objects.filter(sku='TRUCK SUNDRY').exists())
        self.assertFalse(Product.objects.get(sku='ITEMDEFAULT').is_active)
        self.assertTrue(Product.objects.get(sku='A1').is_active)

    def test_prices_refresh_every_30_minutes_all_day(self, fetch, prices, after):
        SyncState.objects.create(pk=1, first_import_completed_at=at(13, 20))
        sync.apply_items([item('A1', 'Rice'), item('A2', 'Sugar', unit='BAG')],
                         [price('A1', '10.00'), price('A2', '3.50', unit='BAG')], at(13, 20))
        # 11am, outside the nightly window: a price changed in LS Central.
        prices.return_value = [price('A1', '12.00', start='2026-12-14'), price('A1', '10.00'),
                               price('A2', '3.50', unit='BAG')]
        self.assertEqual(sync.run_tick(at(14, 11)), '1 price updated.')
        prices.assert_called_with()  # the whole price list
        self.assertEqual(Product.objects.get(sku='A1').price, Decimal('12.00'))
        self.assertEqual(Product.objects.get(sku='A2').price, Decimal('3.50'))
        state = SyncState.load()
        self.assertEqual((state.prices_refreshed_at, state.prices_updated), (at(14, 11), 1))

        # Ten and twenty minutes later only new products are checked.
        prices.reset_mock()
        sync.run_tick(at(14, 11, 10))
        sync.run_tick(at(14, 11, 20))
        prices.assert_not_called()
        # Thirty minutes on, the prices are read again; nothing changed.
        self.assertEqual(sync.run_tick(at(14, 11, 30)), sync.NO_NEW)
        prices.assert_called_once_with()

    def test_no_new_product_check_before_the_first_import(self, fetch, prices, after):
        prices.return_value = []
        fetch.return_value = [item('A1', 'Rice'), item('A2', 'Sugar')]
        sync.run_tick(at(14, 10))
        after.assert_not_called()

    def test_first_import_runs_all_day(self, fetch, prices, after):
        prices.return_value = []
        fetch.return_value = [item('A1', 'Rice'), item('A2', 'Sugar')]
        sync.run_tick(at(14, 10))
        sync.run_tick(at(14, 10, 10))
        self.assertEqual(fetch.call_count, 2)

    def test_first_import_one_batch_per_tick_then_one_pass_a_night(self, fetch, prices, after):
        fetch.side_effect = [
            [item('A1', 'Rice 25kg'), item('A2', 'Sugar 1kg', unit='BAG')],
            [item('A3', 'Flour 10kg')],
        ]
        prices.return_value = [price('A1', '10.00'), price('A2', '3.50', unit='BAG')]
        sync.run_tick(at(14, 19))
        self.assertEqual(Product.objects.count(), 2)
        fetch.assert_called_with(skip=0, top=2)
        prices.assert_called_with('A1', 'A2')

        result = sync.run_tick(at(14, 19, 10))
        self.assertIn('First import finished', result)
        fetch.assert_called_with(skip=2, top=2)
        self.assertIsNotNone(SyncState.load().first_import_completed_at)

        rice = Product.objects.get(sku='A1')
        self.assertEqual((rice.price, rice.cost_price), (Decimal('10.00'), Decimal('6.00')))
        self.assertEqual(rice.specifications, {'Sales unit': 'CASE'})
        self.assertEqual(Product.objects.get(sku='A2').price, Decimal('3.50'))
        self.assertIsNone(Product.objects.get(sku='A3').price)

        # Same night: nothing more to do.
        self.assertEqual(sync.run_tick(at(14, 19, 20)), 'Up to date for tonight.')

        # Next night: a full pass refreshes names and prices.
        fetch.side_effect = [[item('A1', 'Rice 25kg bag'), item('A2', 'Sugar 1kg', unit='BAG')], []]
        prices.return_value = [price('A1', '11.50', start='2026-12-15'), price('A1', '10.00')]
        sync.run_tick(at(15, 19))
        result = sync.run_tick(at(15, 19, 10))
        self.assertIn('Nightly update finished', result)
        rice.refresh_from_db()
        self.assertEqual((rice.name, rice.price), ('Rice 25kg bag', Decimal('11.50')))
        # Dropped from the price list: keeps its last price.
        self.assertEqual(Product.objects.get(sku='A2').price, Decimal('3.50'))
        self.assertEqual(Product.objects.count(), 3)

    def test_failure_is_recorded_and_retried(self, fetch, prices, after):
        prices.return_value = []
        fetch.side_effect = [RuntimeError('timeout'), [item('A1', 'Rice')]]
        self.assertIn('Failed', sync.run_tick(at(14, 19)))
        state = SyncState.load()
        self.assertEqual((state.pass_offset, state.last_error), (0, 'timeout'))
        self.assertIsNone(state.locked_until)
        sync.run_tick(at(14, 19, 10))
        self.assertEqual(Product.objects.count(), 1)

    def test_locked_sync_is_skipped(self, fetch, prices, after):
        SyncState.objects.create(pk=1, locked_until=at(14, 19, 5))
        self.assertEqual(sync.run_tick(at(14, 19)), 'Another sync is already running.')
        fetch.assert_not_called()

    @override_settings(LS_CENTRAL_CLIENT_SECRET='')
    def test_not_configured(self, fetch, prices, after):
        self.assertIn('LS_CENTRAL_CLIENT_SECRET', sync.run_tick(at(14, 19)))
        fetch.assert_not_called()

    def test_one_batch_per_interval(self, fetch, prices, after):
        prices.return_value = []
        fetch.return_value = [item('A1', 'Rice'), item('A2', 'Sugar')]
        sync.run_tick(at(14, 19))
        # Another server process checking a few minutes later does nothing.
        self.assertEqual(sync.run_tick(at(14, 19, 5)), sync.NOT_DUE)
        self.assertEqual(fetch.call_count, 1)
        sync.run_tick(at(14, 19, 10))
        self.assertEqual(fetch.call_count, 2)
        # The admin button does not wait.
        sync.run_tick(at(14, 19, 11), force=True)
        self.assertEqual(fetch.call_count, 3)

    @override_settings(STORAGES={
        'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
        'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
    })
    def test_runs_record_what_changed(self, fetch, prices, after):
        from django.contrib.auth.models import User
        from django.urls import reverse
        from .models import SyncChange, SyncRun

        SyncState.objects.create(pk=1, first_import_completed_at=at(13, 20))
        sync.apply_items([item('A1', 'Rice'), item('A2', 'Sugar', unit='BAG')],
                         [price('A1', '10.00'), price('A2', '3.50', unit='BAG')], at(13, 20))
        # A quiet automatic check that finds nothing is not kept.
        prices.return_value = [price('A1', '10.00'), price('A2', '3.50', unit='BAG')]
        self.assertEqual(sync.run_tick(at(14, 11)), sync.NO_NEW)
        self.assertFalse(SyncRun.objects.exists())

        # The admin's button: a renamed product, a new price and a new product.
        fetch.return_value = [item('A1', 'Rice 25kg'), item('A2', 'Sugar', unit='BAG')]
        after.return_value = [item('A3', 'Flour')]
        prices.side_effect = lambda *a: ([price('A3', '20.00')] if a else
                                         [price('A1', '12.00'), price('A2', '3.50', unit='BAG')])
        admin = User.objects.create_superuser('admin', 'a@example.com', 'pw')
        login_verified(self.client, admin)
        response = self.client.post(reverse('admin:lscentral_syncstate_sync_now'))
        run = SyncRun.objects.get()
        self.assertRedirects(response, reverse('admin:lscentral_syncrun_change', args=[run.pk]))
        self.assertEqual((run.trigger, run.items_read, run.added, run.repriced, run.updated),
                         (SyncRun.MANUAL, 3, 1, 1, 1))
        rice = run.changes.get(sku='A1')
        self.assertEqual(rice.kind, SyncChange.UPDATED)
        self.assertEqual(rice.details, {'name': ['Rice', 'Rice 25kg'], 'price': ['10.00', '12.00']})
        self.assertEqual(run.changes.get(sku='A3').kind, SyncChange.ADDED)

        page = self.client.get(response.url).content.decode()
        for text in ('Rice 25kg', 'Flour', '$10.00', '$12.00', 'Added (1)'):
            self.assertIn(text, page)
        self.assertIn('See results', self.client.get(reverse('admin:lscentral_syncstate_changelist')).content.decode())


@override_settings(**CONFIGURED)
class StatusTests(TestCase):
    def test_first_import_does_not_wait_for_the_window(self):
        state = SyncState.load()
        state.last_run_at = at(15, 8)
        info = sync.status(state, at(15, 8, 3))
        self.assertTrue(info['on'])
        self.assertEqual(info['next'], 'Next batch: today at 8:10 AM.')
        self.assertIn('First import', info['stage'])

    def test_updates_wait_for_the_window(self):
        state = SyncState.load()
        state.first_import_completed_at = state.last_run_at = at(14, 21)
        state.last_pass_day = date(2026, 12, 14)
        self.assertEqual(sync.status(state, at(15, 8))['next'], 'Next batch: today at 7:00 PM.')

    def test_due_now_inside_the_window(self):
        state = SyncState.load()
        state.last_run_at = at(15, 19, 0)
        self.assertEqual(sync.status(state, at(15, 19, 4))['next'], 'Next batch: today at 7:10 PM.')
        self.assertEqual(sync.status(state, at(15, 19, 10))['next'], 'Next batch: any moment now.')

    def test_updates_once_a_night_after_the_first_import(self):
        state = SyncState.load()
        state.first_import_completed_at = state.last_run_at = at(15, 21)
        state.last_pass_day = date(2026, 12, 15)
        info = sync.status(state, at(15, 21, 30))
        self.assertEqual(info['next'], 'Next batch: tomorrow at 7:00 PM.')
        self.assertIn('once a night', info['stage'])

    @override_settings(LS_CENTRAL_ENABLED=False)
    def test_off(self):
        self.assertFalse(sync.status(SyncState.load(), at(15, 19))['on'])
        self.assertFalse(scheduler.start())
