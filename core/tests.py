from django.test import TestCase, override_settings
from django.urls import reverse

from core.test_security import PLAIN_STATIC


@override_settings(STORAGES=PLAIN_STATIC)
class PublicPageTests(TestCase):
	def test_public_pages_render_with_shared_stylesheet(self):
		pages = (
			'core:home',
			'core:about',
			'core:companies',
			'core:locations',
			'core:contact',
			'products:list',
			'accounts:login',
			'accounts:register',
		)

		for page in pages:
			with self.subTest(page=page):
				response = self.client.get(reverse(page))
				self.assertEqual(response.status_code, 200)
				self.assertContains(response, '/static/css/style.css')

	def test_old_brands_address_still_works(self):
		self.assertRedirects(self.client.get('/brands/'), reverse('core:companies'), status_code=301)

	def test_quote_form_asks_visitors_to_sign_in(self):
		url = reverse('quotes:create')
		self.assertRedirects(self.client.get(url), f'{reverse("accounts:login")}?next={url}')

# Create your tests here.
