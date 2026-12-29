from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse

from core.test_security import PLAIN_STATIC
from products.models import Brand, Category, Product

from .models import Quote, QuoteItem


@override_settings(STORAGES=PLAIN_STATIC)
class QuoteRequestTests(TestCase):
	@patch('quotes.views.notify_finance_team')
	@patch('quotes.views.send_quote_confirmation_email')
	def test_authenticated_request_keeps_customer(self, confirmation_email, finance_email):
		user = User.objects.create_user('customer@example.com', 'customer@example.com', 'password')
		# Only approved trade accounts may request a quote.
		user.groups.add(Group.objects.get_or_create(name='Customers')[0])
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
		# Website settings are cached; start each test from the defaults.
		from django.core.cache import cache
		cache.clear()
		brand = Brand.objects.create(name='Wholesale', slug='wholesale', tagline='t', description='d')
		category = Category.objects.create(name='Dry', slug='dry')
		self.rice = Product.objects.create(name='Rice 25kg', sku='RICE25', brand=brand, category=category, description='x')
		Product.objects.create(name='Rice Bran Oil', sku='OIL1', brand=brand, category=category, description='x')
		Product.objects.create(name='Rice hidden', sku='HID', brand=brand, category=category, description='x', is_active=False)

	def test_suggest_sends_names_and_prices_only(self):
		self.rice.price = 85
		self.rice.cost_price = 60
		self.rice.save()
		url = reverse('quotes:product_suggest')
		items = self.client.get(url, {'q': 'rice'}).json()['items']
		self.assertEqual([i['name'] for i in items], ['Rice 25kg', 'Rice Bran Oil'])
		self.assertEqual(set(items[0]), {'id', 'name', 'price'})
		# Selling price only, never the cost; no price is sent as null.
		self.assertEqual([i['price'] for i in items], ['85.00', None])
		# A word anywhere in the name matches, not just at the start.
		found = self.client.get(url, {'q': 'bran'}).json()
		self.assertEqual(([i['name'] for i in found['items']], found['total']), (['Rice Bran Oil'], 1))
		# Codes are not searchable from the website either.
		self.assertEqual(self.client.get(url, {'q': 'RICE25'}).json()['items'], [])
		self.assertEqual(self.client.get(url, {'q': 'r'}).json()['items'], [])

	def test_unticked_products_left_out_of_quote_search(self):
		self.rice.in_quote_search = False
		self.rice.save()
		found = self.client.get(reverse('quotes:product_suggest'), {'q': 'rice'}).json()
		self.assertEqual(([i['name'] for i in found['items']], found['total']), (['Rice Bran Oil'], 1))

	def test_codes_only_in_the_finance_email(self):
		quote = Quote.objects.create(customer_name='Sina', email='s@example.com', phone='1')
		QuoteItem.objects.create(quote=quote, product=self.rice, quantity=2)
		customer = render_to_string('quotes/email_confirmation.html', {'quote': quote})
		finance = render_to_string('quotes/email_finance_notification.html', {'quote': quote})
		self.assertIn('Rice 25kg', customer)
		self.assertNotIn('RICE25', customer)
		self.assertIn('RICE25', finance)

	def test_admin_can_hide_prices_from_customers(self):
		from core.models import NotificationSettings
		from quotes.email import send_quote_confirmation_email
		from django.core import mail

		self.rice.price = 85
		self.rice.save()
		settings_row = NotificationSettings.load()
		settings_row.customer_prices = NotificationSettings.PRICES_HIDDEN
		settings_row.save()

		items = self.client.get(reverse('quotes:product_suggest'), {'q': 'rice'}).json()['items']
		self.assertNotIn('price', items[0])

		quote = Quote.objects.create(customer_name='Sina', email='s@example.com', phone='1')
		QuoteItem.objects.create(quote=quote, product=self.rice, quantity=2, unit_price=85)
		send_quote_confirmation_email(quote)
		self.assertNotIn('$85.00', mail.outbox[-1].alternatives[0][0])
		# The team's own email still shows the price.
		finance = render_to_string('quotes/email_finance_notification.html', {'quote': quote})
		self.assertIn('$85.00', finance)
		# GST is always added for the team, even with customer prices hidden.
		self.assertIn('GST (15%)', finance)
		self.assertIn('$195.50', finance)

		settings_row.customer_prices = NotificationSettings.PRICES_SHOWN
		settings_row.save()
		send_quote_confirmation_email(quote)
		self.assertIn('$85.00', mail.outbox[-1].alternatives[0][0])

	def test_gst_added_to_both_emails_when_prices_shown(self):
		from django.core import mail
		from quotes.email import notify_finance_team, send_quote_confirmation_email

		quote = Quote.objects.create(customer_name='Sina', email='s@example.com', phone='1')
		QuoteItem.objects.create(quote=quote, product=self.rice, quantity=2, unit_price=85)
		with self.settings(QUOTE_NOTIFICATION_EMAIL='team@example.com'):
			send_quote_confirmation_email(quote)
			notify_finance_team(quote)
		self.assertEqual(len(mail.outbox), 2)
		for message in mail.outbox:
			body = message.alternatives[0][0]
			# 2 x $85 = $170, GST 15% = $25.50, total $195.50.
			self.assertIn('GST (15%)', body)
			self.assertIn('$25.50', body)
			self.assertIn('$195.50', body)

	def test_emails_show_prices_without_dashboard_link(self):
		quote = Quote.objects.create(customer_name='Sina', email='s@example.com', phone='1')
		QuoteItem.objects.create(quote=quote, product=self.rice, quantity=2, unit_price=85)
		customer = render_to_string('quotes/email_confirmation.html', {'quote': quote, 'show_prices': True})
		finance = render_to_string('quotes/email_finance_notification.html', {'quote': quote})
		for body in (customer, finance):
			self.assertIn('$85.00', body)
			self.assertIn('$170.00', body)
		self.assertNotIn('dashboard', finance.lower())

	@patch('quotes.quick_request.notify_finance_team')
	@patch('quotes.quick_request.send_quote_confirmation_email')
	def test_picked_products_become_quote_items(self, confirmation_email, finance_email):
		self.rice.price = 85
		self.rice.save()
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
		# Priced straight from the LS Central selling price.
		self.assertEqual(line.unit_price, 85)
		self.assertEqual(quote.notes, 'Other items requested:\n- 4 x Taro chips')
		finance_email.assert_called_once_with(quote)
