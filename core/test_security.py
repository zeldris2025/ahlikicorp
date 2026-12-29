"""Attacks the site must turn away."""

import shutil
import tempfile
from pathlib import Path

from django.contrib.auth.models import Group, User
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from accounts.models import CustomerApplication
from accounts.tests import login_verified
from core.client_ip import client_ip
from products.models import Brand, Category, Product
from quotes.models import Quote, QuoteItem

PLAIN_STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


@override_settings(STORAGES=PLAIN_STATIC, RECAPTCHA_ENABLED=False)
class SecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        brand = Brand.objects.create(name='Wholesale', slug='wholesale', tagline='t', description='d')
        category = Category.objects.create(name='Dry', slug='dry')
        self.rice = Product.objects.create(name='Rice', sku='R1', brand=brand, category=category,
                                           description='x', cost_price=60, price=85)
        customers = Group.objects.get_or_create(name='Customers')[0]
        self.alice = User.objects.create_user('alice', 'alice@example.com', 'correct-horse-9')
        self.bob = User.objects.create_user('bob', 'bob@example.com', 'correct-horse-9')
        for user in (self.alice, self.bob):
            user.groups.add(customers)
        self.bobs_quote = Quote.objects.create(customer=self.bob, customer_name='Bob',
                                               email='bob@example.com', phone='1')
        QuoteItem.objects.create(quote=self.bobs_quote, product=self.rice, quantity=1, unit_price=85)

    def test_public_product_api_hides_cost_prices(self):
        data = self.client.get('/api/products/products/').json()
        self.assertNotIn('cost_price', data['results'][0])

    def test_customer_cannot_read_someone_elses_quote(self):
        self.client.force_login(self.alice)
        url = reverse('quotes:confirmation', args=[self.bobs_quote.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(f'/api/quotes/quotes/{self.bobs_quote.pk}/').status_code, 404)

    def test_customer_cannot_change_quotes_or_see_margins(self):
        self.client.force_login(self.bob)
        base = f'/api/quotes/quotes/{self.bobs_quote.pk}/'
        data = self.client.get(base).json()
        self.assertNotIn('margin', data['items'][0])
        self.assertNotIn('cost_price', data['items'][0]['product'])
        self.assertEqual(self.client.post(base + 'mark_accepted/').status_code, 403)
        response = self.client.patch(base, {'status': 'accepted'}, content_type='application/json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.delete(base).status_code, 403)
        self.bobs_quote.refresh_from_db()
        self.assertEqual(self.bobs_quote.status, Quote.Status.PENDING)

    def test_password_guessing_is_locked_out(self):
        url = reverse('accounts:login')
        for _ in range(10):
            self.client.post(url, {'email': 'alice', 'password': 'wrong'})
        # Even the right password is refused for now.
        response = self.client.post(url, {'email': 'alice', 'password': 'correct-horse-9'})
        self.assertContains(response, 'Too many failed attempts')
        self.assertNotIn('_auth_user_id', self.client.session)
        # The admin login goes through the same limit.
        response = self.client.post('/admin/login/', {'username': 'alice', 'password': 'correct-horse-9'})
        self.assertNotIn('_auth_user_id', self.client.session)
        # Someone else can still sign in.
        response = self.client.post(url, {'email': 'bob', 'password': 'correct-horse-9'})
        self.assertIn('_auth_user_id', self.client.session)

    def test_fake_forwarded_header_does_not_change_the_address(self):
        request = RequestFactory().get('/', HTTP_X_FORWARDED_FOR='1.1.1.1, 203.0.113.5:51234')
        self.assertEqual(client_ip(request), '203.0.113.5')
        self.assertEqual(client_ip(RequestFactory().get('/')), '127.0.0.1')

    def test_application_documents_are_not_public(self):
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        folder = Path(media, 'applications', '2026', '12')
        folder.mkdir(parents=True)
        (folder / 'licence.pdf').write_bytes(b'%PDF-1.4 secret')
        (Path(media) / 'logo.png').write_bytes(b'png')
        application = CustomerApplication.objects.create(
            full_name='Sina', organisation='Org', email='s@example.com', phone='1',
            document='applications/2026/12/licence.pdf')

        with self.settings(MEDIA_ROOT=media, SERVE_MEDIA=True):
            from django.urls import clear_url_caches
            import importlib, ahlikicorp.urls
            importlib.reload(ahlikicorp.urls)
            clear_url_caches()
            self.addCleanup(lambda: (importlib.reload(ahlikicorp.urls), clear_url_caches()))

            self.assertEqual(self.client.get('/media/logo.png').status_code, 200)
            for path in ('/media/applications/2026/12/licence.pdf',
                         '/media/Applications/2026/12/licence.pdf',
                         '/media/x/../applications/2026/12/licence.pdf'):
                self.assertEqual(self.client.get(path).status_code, 404, path)

            url = application.document.url
            self.assertTrue(url.startswith('/manage/application-documents/'))
            self.assertEqual(self.client.get(url).status_code, 302)  # to the login page
            self.client.force_login(self.alice)
            self.assertEqual(self.client.get(url).status_code, 403)
            admin = User.objects.create_superuser('root', 'r@example.com', 'pw-long-enough-1')
            login_verified(self.client, admin)
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(b''.join(response.streaming_content), b'%PDF-1.4 secret')
