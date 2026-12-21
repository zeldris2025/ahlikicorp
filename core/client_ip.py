"""The visitor's IP address, for rate limits and reCAPTCHA.

Azure's front end adds the address it saw to the END of X-Forwarded-For,
after anything the visitor sent themselves. Taking the first entry would let
anyone dodge the rate limits by sending a made-up header, so the last entry
is used. Azure also adds the port ("203.0.113.5:51234"), which is removed.
Without the header (local development) REMOTE_ADDR is used.
"""


def client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    ip = forwarded.split(',')[-1].strip() if forwarded else ''
    if not ip:
        return request.META.get('REMOTE_ADDR', '')
    if ip.startswith('['):  # [IPv6]:port
        return ip[1:].split(']')[0]
    if ip.count(':') == 1:  # IPv4:port
        return ip.split(':')[0]
    return ip
