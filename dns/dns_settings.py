"""Checks for the values typed on the DNS Settings page. The proxy silently ignores bad ones."""
import ipaddress

CHOICES = {
    'block_mode': ('nxdomain', 'refused', 'null_ip', 'custom_ip', 'block_page'),
    'upstream_mode': ('fallback', 'fastest'),
}
NUMBERS = {
    'log_retention_days': (1, 3650), 'block_page_proceed_minutes': (1, 1440),
    'cache_min_ttl': (0, 604800), 'cache_max_ttl': (0, 604800),
    'cache_negative_ttl': (0, 604800), 'cache_stale_grace_seconds': (0, 604800),
}


def _server(value):
    host, sep, port = value.rpartition(':')
    ipaddress.IPv4Address(host if sep else value)
    if sep and not 1 <= int(port) <= 65535:
        raise ValueError


ADDRESSES = {   # key: (check for one entry, may it be a list, what to type)
    'block_page_ip': (ipaddress.IPv4Address, False, 'an IPv4 address'),
    'block_ip_v4': (ipaddress.IPv4Address, False, 'an IPv4 address'),
    'block_ip_v6': (ipaddress.IPv6Address, False, 'an IPv6 address'),
    'bogus_nxdomain_ips': (ipaddress.ip_address, True, 'IP addresses separated by commas'),
    'access_allowed_clients': (lambda v: ipaddress.ip_network(v, strict=False), True,
                               'IPs or ranges like 192.168.1.0/24, separated by commas'),
    'access_disallowed_clients': (lambda v: ipaddress.ip_network(v, strict=False), True,
                                  'IPs or ranges like 192.168.1.0/24, separated by commas'),
    'upstream_extra_servers': (_server, True, 'servers like 1.1.1.1:53, separated by commas'),
}


def problem(key: str, value: str) -> str | None:
    """Why this value cannot be used, or None. Empty means "use the default"."""
    value = value.strip()
    if not value:
        return None
    if key in CHOICES and value not in CHOICES[key]:
        return f'Choose one of: {", ".join(CHOICES[key])}.'
    if key in NUMBERS:
        low, high = NUMBERS[key]
        if not (value.isascii() and value.isdigit() and low <= int(value) <= high):
            return f'Enter a whole number from {low} to {high}.'
    if key in ADDRESSES:
        check, many, hint = ADDRESSES[key]
        try:
            for part in value.split(',') if many else [value]:
                if part.strip():
                    check(part.strip())
        except ValueError:
            return f'Enter {hint}.'
    return None
