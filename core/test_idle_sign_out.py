"""Signing out after inactivity and when the browser closes."""

import time
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.oath import totp

from core.test_security import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC, SESSION_IDLE_SECONDS=180)
class IdleSignOutTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('sela', 'sela@example.com', 'correct-horse-9')
        self.user.groups.add(Group.objects.get_or_create(name='Sales Girls')[0])
        self.start = int(time.time())
        self.profile = reverse('accounts:profile')

    def get_at(self, seconds, url, **kwargs):
        with mock.patch('core.middleware.time.time', return_value=self.start + seconds):
            return self.client.get(url, **kwargs)

    def sign_in(self):
        self.client.force_login(self.user)
        self.assertEqual(self.get_at(0, self.profile).status_code, 200)

    def signed_in(self):
        return '_auth_user_id' in self.client.session

    def test_signed_out_after_three_minutes(self):
        self.sign_in()
        response = self.get_at(180, self.profile, follow=True)
        self.assertRedirects(response, f'{reverse("accounts:login")}?next={self.profile}')
        self.assertContains(response, 'because you were inactive')
        self.assertFalse(self.signed_in())

    def test_activity_keeps_the_user_signed_in(self):
        self.sign_in()
        for seconds in (170, 340, 510):
            response = self.get_at(seconds, reverse('accounts:keepalive'))
            self.assertEqual(response.json(), {'signed_in': True})
        self.assertEqual(self.get_at(680, self.profile).status_code, 200)

    def test_chat_polling_is_not_activity(self):
        self.sign_in()
        for seconds in range(5, 180, 5):
            self.assertEqual(self.get_at(seconds, reverse('chat:api_list')).status_code, 200)
        self.assertEqual(self.get_at(180, reverse('chat:api_list')).status_code, 403)
        self.assertFalse(self.signed_in())

    def test_cookie_ends_with_the_browser(self):
        self.client.post(reverse('accounts:login'), {'email': 'sela', 'password': 'correct-horse-9'}, follow=True)
        self.assertTrue(self.signed_in())
        cookie = self.client.cookies[settings.SESSION_COOKIE_NAME]
        self.assertEqual((cookie['max-age'], cookie['expires']), ('', ''))

    def test_idle_logout_returns_to_the_same_page(self):
        self.sign_in()
        response = self.client.get(reverse('accounts:logout'), {'idle': '1', 'next': self.profile})
        self.assertRedirects(response, reverse('accounts:login') + '?next=%2Faccounts%2Fprofile%2F')
        self.assertFalse(self.signed_in())
        self.assertEqual(self.client.get(reverse('accounts:keepalive')).json(), {'signed_in': False})

    def test_two_step_setup_allows_fifteen_minutes(self):
        setup = reverse('accounts:mfa_setup')
        self.client.force_login(User.objects.create_superuser('boss', password='correct-horse-9'))
        self.assertContains(self.get_at(0, setup), 'const LIMIT = 900 * 1000')
        key = self.client.session['mfa_setup_key']
        # Still signed in, with the same QR code, after a while on the phone.
        self.assertEqual(self.get_at(890, setup).status_code, 200)
        self.assertEqual(self.client.session['mfa_setup_key'], key)
        self.get_at(1700, reverse('accounts:keepalive'))
        self.assertTrue(self.signed_in())
        # The phone's clock has moved on as well.
        phone_code = f'{totp(bytes.fromhex(key), t0=-1750):06d}'
        with mock.patch('core.middleware.time.time', return_value=self.start + 1750):
            response = self.client.post(setup, {'code': phone_code})
        self.assertContains(response, 'Save your recovery codes')
        self.assertContains(response, 'const LIMIT = 900 * 1000')
        # Back to three minutes as soon as they move on.
        response = self.get_at(2600, self.profile)
        self.assertContains(response, 'const LIMIT = 180 * 1000')
        self.get_at(2780, self.profile)
        self.assertFalse(self.signed_in())

    def test_two_step_setup_still_ends(self):
        self.client.force_login(User.objects.create_superuser('boss', password='correct-horse-9'))
        self.get_at(0, reverse('accounts:mfa_setup'))
        self.get_at(900, reverse('accounts:mfa_setup'))
        self.assertFalse(self.signed_in())

    def test_visitors_are_left_alone(self):
        response = self.client.get(reverse('core:home'))
        self.assertNotContains(response, 'ahliki-last-activity')
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)

    def test_script_is_on_every_kind_of_page(self):
        self.sign_in()
        self.assertContains(self.client.get(self.profile), 'ahliki-last-activity')
        self.assertContains(self.client.get(reverse('chat:inbox')), 'ahliki-last-activity')
