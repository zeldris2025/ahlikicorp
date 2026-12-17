"""Quote requests from the floating "Request a quote" widget.

Open to any visitor, unlike the basket checkout. As the visitor types an
item, product_suggest offers matching products from the catalogue (kept in
step with LS Central). A picked product becomes a QuoteItem, so its code and
name reach the team, priced from LS Central. Anything typed freely that
matches no product goes into the quote's notes instead, since a QuoteItem
must point at a Product; the team prices those by hand when they reply.
"""

import json
import re

from django import forms
from django.core.cache import cache
from django.db.models import Case, IntegerField, Value, When
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST

from core.captcha import verify_recaptcha
from core.notifications import customer_prices_visible

from .email import notify_finance_team, send_quote_confirmation_email
from products.models import Product

from .models import Quote, QuoteItem

MAX_ITEMS = 30
# Requests allowed from one address per hour, to keep scripted spam out of
# the Finance inbox.
HOURLY_LIMIT = 5
SUGGESTIONS = 20


class QuickQuoteForm(forms.Form):
    name = forms.CharField(max_length=120)
    phone = forms.CharField(max_length=40)
    email = forms.EmailField()
    company = forms.CharField(max_length=160, required=False)
    # Hidden from people; anything typed here came from a bot.
    website = forms.CharField(required=False)


def _clean_items(raw):
    """Return [(description, quantity, product id or None)], skipping blank rows."""
    items = []
    for row in raw if isinstance(raw, list) else []:
        if not isinstance(row, dict):
            continue
        description = str(row.get('item', '')).strip()[:200]
        if not description:
            continue
        try:
            quantity = int(row.get('qty') or 1)
        except (TypeError, ValueError):
            quantity = 1
        try:
            product_id = int(row.get('product') or 0) or None
        except (TypeError, ValueError):
            product_id = None
        items.append((description, min(max(quantity, 1), 100000), product_id))
    return items[:MAX_ITEMS]


@require_GET
def product_suggest(request):
    """Products matching what the visitor has typed, for the widget's autofill.

    Every typed word must appear somewhere in the name, so "chicken" finds
    "Chicken Breasts" and "*New Chicken Leg" alike. Names where the text
    starts a word rank above names that only contain it mid-word, then
    alphabetical. The id and name are sent, plus the selling price (null when
    we have none) unless an admin has hidden prices from customers. Only
    products ticked "In quote search" in the admin are offered. Product
    codes and cost prices always stay internal. The id ties the picked
    product to the quote, which is how the team gets the code.
    """
    q = (request.GET.get('q') or '').strip()[:100]
    if len(q) < 2:
        return JsonResponse({'items': []})
    qs = Product.objects.filter(is_active=True, in_quote_search=True)
    for word in q.split()[:5]:
        qs = qs.filter(name__icontains=word)
    total = qs.count()
    word_start = r'(^|[^a-z0-9])' + re.escape(q.split()[0].lower())
    qs = qs.annotate(rank=Case(
        When(name__iregex=word_start, then=Value(0)),
        default=Value(1),
        output_field=IntegerField(),
    )).order_by('rank', 'name').values('id', 'name', 'price')[:SUGGESTIONS]
    show_prices = customer_prices_visible()
    items = []
    for p in qs:
        item = {'id': p['id'], 'name': p['name']}
        if show_prices:
            item['price'] = f"{p['price']:.2f}" if p['price'] else None
        items.append(item)
    return JsonResponse({'items': items, 'total': total})


def _client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    return forwarded.split(',')[0].strip() or request.META.get('REMOTE_ADDR', '')


@require_POST
def quick_request(request):
    try:
        payload = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'errors': {'form': 'Something went wrong. Please try again.'}}, status=400)

    form = QuickQuoteForm(payload)
    items = _clean_items(payload.get('items'))
    errors = {}
    if not form.is_valid():
        errors.update({field: messages[0] for field, messages in form.errors.items()})
    if not items:
        errors['items'] = 'Add at least one item you would like a price for.'
    if errors:
        return JsonResponse({'errors': errors}, status=400)

    data = form.cleaned_data
    if data['website']:
        # Look successful so the bot moves on, but save nothing.
        return JsonResponse({'reference': 'AL-RECEIVED'})

    if not verify_recaptcha(payload.get('captcha'), _client_ip(request)):
        return JsonResponse(
            {'errors': {'captcha': 'Please tick "I\'m not a robot" before sending.'}},
            status=400,
        )

    throttle_key = f'quick_quote_{_client_ip(request)}'
    count = cache.get(throttle_key, 0)
    if count >= HOURLY_LIMIT:
        return JsonResponse(
            {'errors': {'form': 'You have sent several requests already. Please try again later or call us.'}},
            status=429,
        )
    cache.set(throttle_key, count + 1, 3600)

    # Picked products become priced-ready lines; the same product picked
    # twice is one line with the quantities added together.
    products = Product.objects.in_bulk([pid for _, _, pid in items if pid])
    picked, typed = {}, []
    for description, qty, pid in items:
        product = products.get(pid)
        if product and product.is_active and product.in_quote_search:
            picked[product] = picked.get(product, 0) + qty
        else:
            typed.append((description, qty))

    notes = ''
    if typed:
        lines = '\n'.join(f'- {qty} x {description}' for description, qty in typed)
        heading = 'Other items requested' if picked else 'Items requested'
        notes = f'{heading}:\n{lines}'

    quote = Quote.objects.create(
        customer=request.user if request.user.is_authenticated else None,
        customer_name=data['name'],
        company=data['company'],
        email=data['email'],
        phone=data['phone'],
        notes=notes,
    )
    QuoteItem.objects.bulk_create(
        QuoteItem(quote=quote, product=product, quantity=qty, unit_price=product.price)
        for product, qty in picked.items()
    )
    send_quote_confirmation_email(quote)
    notify_finance_team(quote)
    return JsonResponse({'reference': quote.reference})
