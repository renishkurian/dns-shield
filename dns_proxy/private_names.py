"""
Secret per-phone Private DNS names.

Android's Private DNS can't send a password, but it does send the server name
it was given. Each phone gets its own hard-to-guess name under one domain, and
connections from outside the home are only served when they use a listed name.
The name also tells phones apart: each one maps to its own client address.
"""
import logging
import time

logger = logging.getLogger('dns_proxy')

DEFAULT_DOMAIN = 'shield.rklab.online'
REFRESH_INTERVAL = 5.0

_domain = DEFAULT_DOMAIN
_names: dict[str, str] = {}   # full lower-case name -> client address
_loaded_at = 0.0


def base_domain() -> str:
    from dns.models import SystemSetting
    row = SystemSetting.objects.filter(key='private_dns_domain').first()
    return (row.value.strip().strip('.').lower() if row else '') or DEFAULT_DOMAIN


def refresh(force: bool = False):
    """Reload the list from the DB. Keeps the previous list if that fails."""
    global _domain, _names, _loaded_at
    now = time.monotonic()
    if not force and _loaded_at and now - _loaded_at < REFRESH_INTERVAL:
        return
    _loaded_at = now
    try:
        from dns.models import PrivateDnsName
        domain = base_domain()
        names = {f'{label.lower()}.{domain}': ip
                 for label, ip in PrivateDnsName.objects.values_list('label', 'client__ip')}
        _domain, _names = domain, names
    except Exception as exc:
        logger.warning(f"private DNS names not refreshed: {exc}")


def client_for(name: str | None) -> str | None:
    """Client address for a server name, or None when it isn't on the list."""
    return _names.get(name.rstrip('.').lower()) if name else None


def parent_of(name: str) -> str | None:
    """The shared domain when `name` is a listed phone name, else None."""
    return _domain if name in _names else None
