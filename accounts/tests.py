"""Two-step sign-in: required of administrators, never asked of anyone else."""

import base64
import json
from io import StringIO

from django.contrib.auth.models import Group, User
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django_otp import DEVICE_ID_SESSION_KEY
from django_otp.oath import totp
from django_otp.plugins.otp_static.models import StaticDevice, StaticToken
from django_otp.plugins.otp_totp.models import TOTPDevice

from .mfa_views import SETUP_KEY

PLAIN_STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
PASSWORD = 'correct-horse-9'
VERIFY = '/accounts/two-step/'
SETUP = '/accounts/two-step/setup/'


def login_verified(client, user):
    """force_login for an admin who has also passed the second step."""
    client.force_login(user)
    device = TOTPDevice.objects.create(user=user, name='test')
    session = client.session
    session[DEVICE_ID_SESSION_KEY] = device.persistent_id
    session.save()
    return device


def code_for(key):
    return f'{totp(bytes.fromhex(key)):06d}'


def wrong_code(key):
    valid = {f'{totp(bytes.fromhex(key), drift=d):06d}' for d in range(-3, 4)}
    return next(c for c in ('000000', '111111', '222222', '333333', '444444', '555555', '666666', '777777')
                if c not in valid)


@override_settings(STORAGES=PLAIN_STATIC, RECAPTCHA_ENABLED=False)
class AdminMFATests(TestCase):
    def setUp(self):
        cache.clear()
        self.boss = User.objects.create_superuser('boss', 'boss@example.com', PASSWORD)

    def sign_in(self, username='boss', client=None):
        return (client or self.client).post(reverse('accounts:login'), {'email': username, 'password': PASSWORD})

    def add_device(self, *recovery_codes):
        device = TOTPDevice.objects.create(user=self.boss, name='phone')
        recovery = StaticDevice.objects.create(user=self.boss, name='codes')
        for code in recovery_codes:
            StaticToken.objects.create(device=recovery, token=code)
        return device

    def assertHeld(self, url='/admin/'):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302, url)
        self.assertTrue(response.url.startswith(VERIFY), response.url)

    def test_first_sign_in_sets_up_the_app(self):
        self.sign_in()
        self.assertHeld()
        response = self.client.get('/manage/', follow=True)
        self.assertEqual(response.redirect_chain[-1][0], f'{SETUP}?next=%2Fmanage%2F')
        self.assertContains(response, '<svg')
        self.assertIn('no-store', response['Cache-Control'])

        key = self.client.session[SETUP_KEY]
        self.client.post(SETUP, {'code': wrong_code(key)})
        self.assertFalse(TOTPDevice.objects.exists())
        self.assertHeld()

        # Kept, as working it out again later could give the next, unused code.
        setup_code = code_for(key)
        response = self.client.post(SETUP, {'code': setup_code, 'next': '/manage/'})
        self.assertContains(response, 'href="/manage/"')
        codes = response.context['codes']
        self.assertEqual(len(set(codes)), 10)
        self.assertEqual(self.client.get('/admin/').status_code, 200)

        # The set-up code is spent; a recovery code signs in on another browser.
        self.client = Client()
        self.sign_in()
        self.client.post(VERIFY, {'code': setup_code})
        self.assertHeld()
        self.assertRedirects(self.client.post(VERIFY, {'code': codes[0].upper()}), '/',
                             fetch_redirect_response=False)
        self.assertEqual(self.client.get('/admin/').status_code, 200)

    def test_later_sign_in_asks_for_a_code_and_returns_to_the_page(self):
        device = self.add_device()
        self.sign_in()
        self.assertHeld()
        self.assertContains(self.client.get(VERIFY), 'Enter your code')
        response = self.client.post(VERIFY, {'code': wrong_code(device.key)})
        self.assertContains(response, 'not right')
        self.assertHeld()
        TOTPDevice.objects.update(throttling_failure_count=0, throttling_failure_timestamp=None)
        response = self.client.post(VERIFY, {'code': code_for(device.key), 'next': '/admin/auth/user/'})
        self.assertRedirects(response, '/admin/auth/user/')
        # Never sent on to another site.
        response = self.client.get(VERIFY, {'next': 'https://evil.example/'})
        self.assertRedirects(response, '/', fetch_redirect_response=False)

    def test_django_admin_login_is_held_too(self):
        self.add_device()
        self.client.post('/admin/login/?next=/admin/', {'username': 'boss', 'password': PASSWORD})
        self.assertIn('_auth_user_id', self.client.session)
        for url in ('/admin/', '/admin/data-transfer/', '/manage/', '/accounts/profile/', '/accounts/password/'):
            self.assertHeld(url)

    def test_guessing_is_slowed_down(self):
        device = self.add_device()
        self.sign_in()
        for _ in range(2):
            response = self.client.post(VERIFY, {'code': wrong_code(device.key)})
        self.assertContains(response, 'Too many wrong codes')
        # Even the right code has to wait.
        self.client.post(VERIFY, {'code': code_for(device.key)})
        self.assertHeld()

    def test_codes_work_once(self):
        device = self.add_device('abcd2345')
        for code in (code_for(device.key), 'ABCD-2345'):
            self.client = Client()
            self.sign_in()
            self.client.post(VERIFY, {'code': code})
            self.assertEqual(self.client.get('/admin/').status_code, 200)
            self.client = Client()
            self.sign_in()
            self.client.post(VERIFY, {'code': code})
            self.assertHeld()

    def test_password_alone_cannot_replace_the_authenticator(self):
        # Someone with the password opened set-up before the real admin did.
        attacker = Client()
        self.sign_in(client=attacker)
        attacker.get(SETUP)
        key = attacker.session[SETUP_KEY]
        device = self.add_device()

        response = attacker.post(SETUP, {'code': code_for(key)})
        self.assertRedirects(response, VERIFY, fetch_redirect_response=False)
        self.assertRedirects(attacker.get(SETUP), VERIFY)
        self.assertEqual(TOTPDevice.objects.get(), device)

    def test_verified_admin_can_move_to_a_new_phone(self):
        old = login_verified(self.client, self.boss)
        other = Client()
        other.force_login(self.boss)
        session = other.session
        session[DEVICE_ID_SESSION_KEY] = old.persistent_id
        session.save()

        self.assertContains(self.client.get(SETUP), 'Move to a new phone')
        self.client.post(SETUP, {'code': code_for(self.client.session[SETUP_KEY])})
        self.assertNotEqual(TOTPDevice.objects.get().pk, old.pk)
        self.assertEqual(self.client.get('/admin/').status_code, 200)
        # A browser verified with the old phone has to verify again.
        self.assertEqual(other.get('/admin/').status_code, 302)

    def test_admin_password_alone_does_not_open_the_api(self):
        url = '/api/quotes/quotes/'

        def basic(name):
            token = base64.b64encode(f'{name}:{PASSWORD}'.encode()).decode()
            return Client().get(url, HTTP_AUTHORIZATION=f'Basic {token}').status_code

        User.objects.create_user('fin', password=PASSWORD).groups.add(Group.objects.get(name='Finance'))
        self.assertIn(basic('boss'), (401, 403))
        self.assertEqual(basic('fin'), 200)
        self.sign_in()
        self.assertEqual(self.client.get(url).status_code, 403)
        login_verified(self.client, self.boss)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_only_admins_are_asked(self):
        for name, group in (('fin', 'Finance'), ('mele', 'Sales Girls'), ('cust', 'Customers')):
            user = User.objects.create_user(name, password=PASSWORD)
            user.groups.add(Group.objects.get_or_create(name=group)[0])
            self.client = Client()
            self.sign_in(name)
            self.assertEqual(self.client.get('/accounts/profile/').status_code, 200, name)
            self.assertNotContains(self.client.get('/accounts/profile/'), 'Two-step verification')
            self.assertRedirects(self.client.get(SETUP), '/', fetch_redirect_response=False)
        # The Admin group counts, not only superusers.
        user = User.objects.create_user('manager', password=PASSWORD)
        user.groups.add(Group.objects.get(name='Admin'))
        self.client = Client()
        self.sign_in('manager')
        self.assertHeld('/manage/')

    def test_held_admin_can_sign_out(self):
        self.sign_in()
        self.client.get(reverse('accounts:logout'))
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_reset_command(self):
        self.add_device('abcd2345')
        call_command('reset_mfa', 'boss', stdout=StringIO())
        self.assertFalse(TOTPDevice.objects.exists() or StaticToken.objects.exists())
        self.sign_in()
        self.assertRedirects(self.client.get(VERIFY), SETUP)

    def test_secrets_stay_out_of_exports_and_django_admin(self):
        import io
        import zipfile

        from core.data_transfer import build_export

        login_verified(self.client, self.boss)
        device = self.add_device('abcd2345')
        with zipfile.ZipFile(io.BytesIO(build_export(include_products=False))) as bundle:
            data = bundle.read('data.json').decode()
        self.assertFalse([o for o in json.loads(data) if o['model'].startswith('otp_')])
        self.assertNotIn(device.key, data)
        page = self.client.get(reverse('admin:otp_totp_totpdevice_change', args=[device.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, device.key)
