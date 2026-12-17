"""Read products and prices from LS Central (Business Central SaaS).

The app registration may not read the standard `items` API (LS Central adds
a check on its own tables there), so this uses the two sources it can read:

* Products: the published OData web service ItemSalesAndProfit, a readable
  view of the Item table (No, Description, Sales_Unit_of_Measure, Unit_Cost).
  Its Unit_Price is not used: prices are kept on price lists.
      {base}/ODataV4/Company('<name>')/ItemSalesAndProfit
* Prices: the LS Analytics API's priceListLines, filtered to one price list
  (LS_CENTRAL_PRICE_LIST, e.g. SET "All Stores Pricing"). Prices exclude VAT.
      {base}/api/canaryTechnology/lsanalytics/v2.0/companies(<id>)/priceListLines

Signs in with an Entra ID app (client credentials), or with a user and web
service key on an on-premises server (LS_CENTRAL_AUTH=basic).
"""

import base64
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

logger = logging.getLogger(__name__)

TOKEN_URL = 'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token'
SAAS_BASE = 'https://api.businesscentral.dynamics.com/v2.0/{tenant}/{environment}'
TIMEOUT = 60
NO_DATE = '0001-01-01'  # Business Central's blank date

_token_lock = threading.Lock()
_token = {'value': None, 'expires': 0}
_company = {}


class LsCentralError(RuntimeError):
    pass


def missing_settings():
    """Names of the settings that still need a value, empty when ready."""
    s = settings
    if s.LS_CENTRAL_AUTH == 'basic':
        required = [('LS_CENTRAL_BASE_URL', s.LS_CENTRAL_BASE_URL),
                    ('LS_CENTRAL_USERNAME', s.LS_CENTRAL_USERNAME),
                    ('LS_CENTRAL_PASSWORD', s.LS_CENTRAL_PASSWORD)]
    else:
        required = [('LS_CENTRAL_TENANT_ID', s.LS_CENTRAL_TENANT_ID),
                    ('LS_CENTRAL_CLIENT_ID', s.LS_CENTRAL_CLIENT_ID),
                    ('LS_CENTRAL_CLIENT_SECRET', s.LS_CENTRAL_CLIENT_SECRET)]
    required += [('LS_CENTRAL_COMPANY_ID', s.LS_CENTRAL_COMPANY_ID),
                 ('LS_CENTRAL_PRICE_LIST', s.LS_CENTRAL_PRICE_LIST)]
    return [name for name, value in required if not value]


def base_url():
    if settings.LS_CENTRAL_BASE_URL:
        return settings.LS_CENTRAL_BASE_URL
    return SAAS_BASE.format(
        tenant=settings.LS_CENTRAL_TENANT_ID,
        environment=urllib.parse.quote(settings.LS_CENTRAL_ENVIRONMENT),
    )


def _quote(value):
    """An OData string literal."""
    return "'" + str(value).replace("'", "''") + "'"


def _open(request):
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.loads(response.read() or b'{}')
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')[:500]
        raise LsCentralError(f'LS Central returned {exc.code}: {detail}') from exc
    except urllib.error.URLError as exc:
        raise LsCentralError(f'Could not reach LS Central: {exc.reason}') from exc


def _access_token():
    with _token_lock:
        if _token['value'] and _token['expires'] > time.time() + 60:
            return _token['value']
        body = urllib.parse.urlencode({
            'grant_type': 'client_credentials',
            'client_id': settings.LS_CENTRAL_CLIENT_ID,
            'client_secret': settings.LS_CENTRAL_CLIENT_SECRET,
            'scope': settings.LS_CENTRAL_SCOPE,
        }).encode()
        request = urllib.request.Request(
            TOKEN_URL.format(tenant=settings.LS_CENTRAL_TENANT_ID), data=body, method='POST',
            headers={'Content-Type': 'application/x-www-form-urlencoded'},
        )
        data = _open(request)
        _token['value'] = data['access_token']
        _token['expires'] = time.time() + int(data.get('expires_in', 3600))
        return _token['value']


def _auth_header():
    if settings.LS_CENTRAL_AUTH == 'basic':
        pair = f'{settings.LS_CENTRAL_USERNAME}:{settings.LS_CENTRAL_PASSWORD}'.encode()
        return 'Basic ' + base64.b64encode(pair).decode()
    return 'Bearer ' + _access_token()


# Requests sent to LS Central since the process started; a sync run
# records the difference, so the admin can see how much each run asked for.
requests_made = 0


def _get(url, params=None):
    global requests_made
    missing = missing_settings()
    if missing:
        raise ImproperlyConfigured(f'LS Central is missing: {", ".join(missing)}')
    if params:
        url += '?' + urllib.parse.urlencode(params, quote_via=urllib.parse.quote, safe="$,()'")
    request = urllib.request.Request(url, headers={
        'Authorization': _auth_header(),
        'Accept': 'application/json',
    })
    requests_made += 1
    return _open(request).get('value', [])


def company():
    """(id, name) of the company. LS_CENTRAL_COMPANY_ID may be either one:
    the OData web service needs the name, the APIs need the id."""
    wanted = settings.LS_CENTRAL_COMPANY_ID.strip().strip("'\"")
    if wanted in _company:
        return _company[wanted]
    rows = _get(f'{base_url()}/api/v2.0/companies', {'$select': 'id,name,displayName'})
    for row in rows:
        names = {(row.get('name') or '').casefold(), (row.get('displayName') or '').casefold()}
        if row['id'].casefold() == wanted.casefold() or wanted.casefold() in names:
            _company[wanted] = (row['id'], row['name'])
            return _company[wanted]
    found = ', '.join(r.get('name') or '?' for r in rows) or 'none'
    raise LsCentralError(f'No company "{wanted}" in LS Central. Companies found: {found}.')


def fetch_items(skip, top):
    """One page of products, in item-number order so paging is stable."""
    _, name = company()
    service = settings.LS_CENTRAL_ITEMS_SERVICE
    url = f'{base_url()}/ODataV4/Company({urllib.parse.quote(_quote(name))})/{service}'
    return _get(url, {
        '$select': 'No,Description,Sales_Unit_of_Measure,Unit_Cost',
        '$orderby': 'No',
        '$top': top,
        '$skip': skip,
    })


def fetch_items_after(last_no, top):
    """Products numbered after last_no, in item-number order: new items,
    since LS Central numbers them in sequence."""
    _, name = company()
    service = settings.LS_CENTRAL_ITEMS_SERVICE
    url = f'{base_url()}/ODataV4/Company({urllib.parse.quote(_quote(name))})/{service}'
    return _get(url, {
        '$filter': f'No gt {_quote(last_no)}',
        '$select': 'No,Description,Sales_Unit_of_Measure,Unit_Cost',
        '$orderby': 'No',
        '$top': top,
    })


def fetch_prices(first_no=None, last_no=None):
    """Price list lines for the items numbered first_no..last_no, from the
    configured price list; with no range, the whole list (about 5,400 lines,
    6 requests of 1,000, a few seconds). The API has no "last changed" date,
    so a refresh has to read the whole list."""
    company_id, _ = company()
    url = f'{base_url()}/api/{settings.LS_CENTRAL_PRICES_API}/companies({company_id})/priceListLines'
    flt = f'PriceListCode eq {_quote(settings.LS_CENTRAL_PRICE_LIST)}'
    if first_no is not None:
        flt += f' and ProductNo ge {_quote(first_no)} and ProductNo le {_quote(last_no)}'
    lines, skip, page = [], 0, 1000
    while True:
        rows = _get(url, {
            '$filter': flt,
            '$select': 'LineNo,ProductNo,UnitOfMeasureCode,UnitPrice,StartingDate,EndingDate,Status',
            '$top': page,
            '$skip': skip,
        })
        lines += rows
        if len(rows) < page:
            return lines
        skip += page


def current_price(lines, unit, today=None):
    """The price in force today for one product's sales unit.

    Of the active lines for that unit (or for no particular unit) that have
    started and not ended, a line for the exact unit beats one with no unit,
    then the latest start date wins, then the line added last. None when the
    product has no such line.
    """
    today = (today or date.today()).isoformat()

    def usable(line):
        ending = line.get('EndingDate') or NO_DATE
        return (
            (line.get('Status') or 'Active') == 'Active'
            and (line.get('UnitOfMeasureCode') or '') in ((unit or ''), '')
            and (line.get('StartingDate') or NO_DATE) <= today
            and (ending == NO_DATE or ending >= today)
        )

    candidates = [line for line in lines if usable(line)]
    if not candidates:
        return None
    best = max(candidates, key=lambda line: (
        bool(line.get('UnitOfMeasureCode')),
        line.get('StartingDate') or NO_DATE,
        line.get('LineNo') or 0,
    ))
    return best.get('UnitPrice')
