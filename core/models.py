from django.db import models


class Location(models.Model):
	name = models.CharField(max_length=120)
	company = models.ForeignKey(
		'products.Brand',
		null=True,
		blank=True,
		on_delete=models.SET_NULL,
		related_name='locations',
		help_text='Which group company operates from this site.',
	)
	address = models.CharField(max_length=255)
	island = models.CharField(max_length=40, default='Upolu')
	phone = models.CharField(max_length=40, blank=True)
	email = models.EmailField(blank=True)
	opening_hours = models.CharField(max_length=160, blank=True)
	latitude = models.DecimalField(
		max_digits=9, decimal_places=6, null=True, blank=True,
		help_text='Decimal degrees. Sites without coordinates are listed but not pinned on the map.',
	)
	longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
	is_headquarters = models.BooleanField(default=False)
	sort_order = models.PositiveSmallIntegerField(default=0)

	class Meta:
		ordering = ('sort_order', 'name')

	def __str__(self):
		return self.name


class NewsletterSubscriber(models.Model):
	email = models.EmailField(unique=True)
	is_active = models.BooleanField(default=True)
	created_at = models.DateTimeField(auto_now_add=True)

	def __str__(self):
		return self.email


class ContactMessage(models.Model):
	name = models.CharField(max_length=120)
	email = models.EmailField()
	phone = models.CharField(max_length=40, blank=True)
	subject = models.CharField(max_length=160)
	message = models.TextField()
	created_at = models.DateTimeField(auto_now_add=True)
	resolved_at = models.DateTimeField(null=True, blank=True)

	class Meta:
		ordering = ('-created_at',)


class NotificationSettings(models.Model):
	"""Website settings an admin can change: who receives the alert emails,
	and whether customers see prices. There is only ever one row."""

	PRICES_SHOWN = 'show'
	PRICES_HIDDEN = 'hide'
	PRICE_CHOICES = (
		(PRICES_SHOWN, 'Show prices to customers'),
		(PRICES_HIDDEN, 'Hide prices from customers'),
	)

	contact_recipients = models.TextField(
		'Get in Touch recipients',
		blank=True,
		help_text='One email address per line. Each new Get in Touch message is sent to all of them.',
	)
	quote_recipients = models.TextField(
		'Request a Quote recipients',
		blank=True,
		help_text='One email address per line. Each new quote request is sent to all of them.',
	)
	customer_prices = models.CharField(
		'Prices for customers',
		max_length=4,
		choices=PRICE_CHOICES,
		default=PRICES_SHOWN,
		help_text=(
			'Applies everywhere customers see a quote: the quote assistant, its price estimate and the '
			'confirmation email. Your team\'s own quote emails always show prices.'
		),
	)
	updated_at = models.DateTimeField(auto_now=True)

	CACHE_KEY = 'notification_settings'

	class Meta:
		verbose_name = 'website settings'
		verbose_name_plural = 'website settings'

	def __str__(self):
		return 'Website settings'

	@property
	def show_prices(self):
		return self.customer_prices != self.PRICES_HIDDEN

	@staticmethod
	def split(value):
		"""Addresses from a field, accepting lines, commas or semicolons."""
		parts = (value or '').replace(';', '\n').replace(',', '\n').splitlines()
		seen, result = set(), []
		for part in parts:
			address = part.strip()
			if address and address.lower() not in seen:
				seen.add(address.lower())
				result.append(address)
		return result

	def save(self, *args, **kwargs):
		self.pk = 1
		super().save(*args, **kwargs)
		from django.core.cache import cache
		cache.delete(self.CACHE_KEY)

	@classmethod
	def load(cls):
		from django.core.cache import cache
		obj = cache.get(cls.CACHE_KEY)
		if obj is None:
			obj = cls.objects.filter(pk=1).first() or cls(pk=1)
			cache.set(cls.CACHE_KEY, obj, 3600)
		return obj
