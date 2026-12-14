from unittest.mock import patch

from django.contrib.auth.models import User
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse

from products.models import Brand, Category, Product

from .models import Quote, QuoteItem


class QuoteRequestTests(TestCase):
	@patch('quotes.views.notify_finance_team')
	@patch('quotes.views.send_quote_confirmation_email')
	def test_authenticated_request_keeps_customer(self, confirmation_email, finance_email):
		user = User.objects.create_user('customer@example.com', 'customer@example.com', 'password')
		self.client.force_login(user)

		response = self.client.post(reverse('quotes:create'), {
			'customer_name': 'Test Customer',
			'email': 'customer@example.com',
			'phone': '123456',
		})

		quote = Quote.objects.get()
		self.assertRedirects(response, reverse('quotes:confirmation', args=[quote.pk]))
		self.assertEqual(quote.customer, user)
		confirmation_email.assert_called_once_with(quote)
		finance_email.assert_called_once_with(quote)


@override_settings(RECAPTCHA_ENABLED=False)
class QuickRequestProductTests(TestCase):
	def setUp(self):
		brand = Brand.objects.create(name='Wholesale', slug='wholesale', tagline='t', description='d')
		category = Category.objects.create(name='Dry', slug='dry')
		self.rice = Product.objects.create(name='Rice 25kg', sku='RICE25', brand=brand, category=category, description='x')
		Product.objects.create(name='Rice Bran Oil', sku='OIL1', brand=brand, category=category, description='x')
		Product.objects.create(name='Rice hidden', sku='HID', brand=brand, category=category, description='x', is_active=False)

	def test_suggest_sends_names_only(self):
		url = reverse('quotes:product_suggest')
		items = self.client.get(url, {'q': 'rice'}).json()['items']
		self.assertEqual([i['name'] for i in items], ['Rice 25kg', 'Rice Bran Oil'])
		self.assertEqual(set(items[0]), {'id', 'name'})
		# A word anywhere in the name matches, not just at the start.
		found = self.client.get(url, {'q': 'bran'}).json()
		self.assertEqual(([i['name'] for i in found['items']], found['total']), (['Rice Bran Oil'], 1))
		# Codes are not searchable from the website either.
		self.assertEqual(self.client.get(url, {'q': 'RICE25'}).json()['items'], [])
		self.assertEqual(self.client.get(url, {'q': 'r'}).json()['items'], [])

	def test_codes_only_in_the_finance_email(self):
		quote = Quote.objects.create(customer_name='Sina', email='s@example.com', phone='1')
		QuoteItem.objects.create(quote=quote, product=self.rice, quantity=2)
		customer = render_to_string('quotes/email_confirmation.html', {'quote': quote})
		finance = render_to_string('quotes/email_finance_notification.html', {'quote': quote})
		self.assertIn('Rice 25kg', customer)
		self.assertNotIn('RICE25', customer)
		self.assertIn('RICE25', finance)

	@patch('quotes.quick_request.notify_finance_team')
	@patch('quotes.quick_request.send_quote_confirmation_email')
	def test_picked_products_become_quote_items(self, confirmation_email, finance_email):
		response = self.client.post(reverse('quotes:quick_request'), {
			'name': 'Sina', 'phone': '123', 'email': 'sina@example.com',
			'items': [
				{'item': 'Rice 25kg', 'qty': 2, 'product': self.rice.pk},
				{'item': 'Rice 25kg', 'qty': 3, 'product': self.rice.pk},
				{'item': 'Taro chips', 'qty': 4},
			],
		}, content_type='application/json')
		self.assertEqual(response.status_code, 200)
		quote = Quote.objects.get()
		line = quote.items.get()
		self.assertEqual((line.product.sku, line.product.name, line.quantity), ('RICE25', 'Rice 25kg', 5))
		self.assertEqual(quote.notes, 'Other items requested:\n- 4 x Taro chips')
		finance_email.assert_called_once_with(quote)
