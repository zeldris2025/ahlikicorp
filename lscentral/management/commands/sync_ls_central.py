"""Run the LS Central product sync.

    python manage.py sync_ls_central            one batch, if inside the window
    python manage.py sync_ls_central --loop     keep running on schedule (the website
                                                already does this itself; see
                                                lscentral/scheduler.py)
    python manage.py sync_ls_central --check    test the connection: read one item
    python manage.py sync_ls_central --force    one batch now, ignoring the window
    python manage.py sync_ls_central --reset    start the first import again
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from lscentral import client, scheduler, sync


class Command(BaseCommand):
    help = 'Pull products from LS Central, one batch at a time.'

    def add_arguments(self, parser):
        parser.add_argument('--loop', action='store_true', help='Keep running, one tick per interval.')
        parser.add_argument('--force', action='store_true', help='Run a batch now, ignoring the window.')
        parser.add_argument('--check', action='store_true', help='Read one item to test the connection.')
        parser.add_argument('--reset', action='store_true', help='Start the first import again.')

    def handle(self, *args, **options):
        if options['check']:
            return self.check_connection()
        if options['reset']:
            sync.reset_import()
            self.stdout.write('First import will start again on the next run.')
            if not options['force'] and not options['loop']:
                return
        if options['loop']:
            return self.loop()
        self.stdout.write(sync.run_tick(force=options['force']))

    def check_connection(self):
        """Read the first few products and their prices; imports nothing."""
        missing = client.missing_settings()
        if missing:
            raise CommandError(f'Missing settings: {", ".join(missing)}')
        try:
            company_id, name = client.company()
            self.stdout.write(f'Company: {name}')
            items = client.fetch_items(skip=0, top=5)
            if not items:
                self.stdout.write(self.style.WARNING('Connected, but LS Central returned no products.'))
                return
            numbers = sorted(i['No'] for i in items)
            lines = client.fetch_prices(numbers[0], numbers[-1])
        except client.LsCentralError as exc:
            raise CommandError(str(exc))
        today = timezone.localdate()
        self.stdout.write(f'Prices from price list {settings.LS_CENTRAL_PRICE_LIST} (excluding VAT):')
        for item in items:
            unit = item.get('Sales_Unit_of_Measure') or ''
            price = client.current_price([l for l in lines if l.get('ProductNo') == item['No']], unit, today)
            shown = f'{price:,.2f}' if price is not None else 'no price'
            self.stdout.write(f'  {item["No"]:<12} {item.get("Description", "")[:45]:<45} {unit:<7} {shown:>10}')
        self.stdout.write(self.style.SUCCESS('Products and prices can be read.'))

    def loop(self):
        """The same schedule the website runs (see lscentral/scheduler.py);
        only needed where the site itself is not running."""
        if not settings.LS_CENTRAL_ENABLED:
            self.stdout.write('LS Central sync is switched off (LS_CENTRAL_ENABLED); not starting.')
            return
        scheduler.run_forever(write=lambda line: (self.stdout.write(line), self.stdout.flush()))
