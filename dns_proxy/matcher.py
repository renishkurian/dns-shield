"""
Thread-safe DNS domain matcher that loads rules from DB into memory.
Reload is non-disruptive — uses a lock so the proxy is never blocked.
Supports per-group blocking rules.

Gravity domains use a compact hash index (~20MB for millions of domains)
instead of a Python set of strings (~1GB).
"""
import re
import threading
import logging
import math
import ipaddress
from collections import defaultdict

from dns_proxy.gravity_index import GravityIndex

try:
    import tldextract
    _tld_extractor = tldextract.TLDExtract(cache_dir='/tmp/tldextract_cache', suffix_list_urls=())
except Exception:
    _tld_extractor = None

try:
    import adblock
except ImportError:
    adblock = None

logger = logging.getLogger('dns_proxy')


_COMMON_TWO_PART_TLDS = {
    'co.uk', 'org.uk', 'gov.uk', 'ac.uk', 'me.uk', 'ltd.uk', 'plc.uk', 'net.uk',
    'co.in', 'net.in', 'org.in', 'gen.in', 'firm.in', 'ind.in',
    'com.au', 'net.au', 'org.au', 'edu.au', 'gov.au',
    'co.nz', 'net.nz', 'org.nz', 'govt.nz', 'ac.nz',
    'com.br', 'net.br', 'org.br', 'gov.br', 'edu.br',
    'co.jp', 'ne.jp', 'or.jp', 'go.jp', 'ac.jp', 'ed.jp',
    'com.sg', 'edu.sg', 'gov.sg', 'net.sg', 'org.sg',
    'com.tr', 'edu.tr', 'gov.tr', 'k12.tr', 'net.tr', 'org.tr',
    'com.mx', 'edu.mx', 'gob.mx', 'net.mx', 'org.mx',
    'co.za', 'net.za', 'org.za', 'web.za', 'edu.za',
}


def extract_domain_parts(domain: str) -> tuple[str, str, str]:
    """
    Return (subdomain, domain, suffix) using PSL (Public Suffix List).
    Falls back to intelligent ccTLD split if tldextract is unavailable.
    """
    clean_domain = (domain or '').strip().lower()
    if not clean_domain:
        return '', '', ''
    if _tld_extractor:
        try:
            ext = _tld_extractor(clean_domain)
            return ext.subdomain, ext.domain, ext.suffix
        except Exception:
            pass
    parts = clean_domain.split('.')
    if len(parts) >= 3:
        two_part = f"{parts[-2]}.{parts[-1]}"
        if two_part in _COMMON_TWO_PART_TLDS:
            return '.'.join(parts[:-3]), parts[-3], two_part
    if len(parts) >= 2:
        return '.'.join(parts[:-2]), parts[-2], parts[-1]
    return '', clean_domain, ''



def detect_block_page_ip(configured: str = '') -> str:
    """IPv4 address blocked names resolve to in block_page mode: the configured
    `block_page_ip`, else this host's primary LAN address. '' if unknown."""
    import ipaddress
    import socket
    configured = (configured or '').strip()
    if configured:
        try:
            return str(ipaddress.IPv4Address(configured))
        except ValueError:
            logger.warning(f"block_page_ip {configured!r} is not an IPv4 address; auto-detecting")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(('192.0.2.1', 9))   # TEST-NET; no packet is sent
            ip = s.getsockname()[0]
        return '' if ip.startswith('127.') else ip
    except OSError:
        return ''

class Matcher:
    def __init__(self):
        self._lock = threading.RLock()
        # All rules are dicts mapping group_id (int or None) to rule data
        self.exact_blocks = defaultdict(set)
        self.wildcard_blocks = defaultdict(list)
        self.regex_blocks = defaultdict(list)
        self.exact_allows = defaultdict(set)
        self.wildcard_allows = defaultdict(list)
        self.regex_allows = defaultdict(list)
        self.patterns = defaultdict(list)
        self.app_blocks = defaultdict(set) # group_id -> set of domains
        self.adblock_engine = None
        self.adblock_rules_count = 0
        self.gravity = GravityIndex()  # compact global gravity index
        self.ai_threshold = 4.0 # Default Shannon entropy threshold (bits per char)
        self.cname_uncloaking_enabled = True
        self.canary_blocking_enabled = True
        self.dga_protection_enabled = True
        self.adblock_engine_enabled = True
        self.rebinding_protection_enabled = True
        self.https_ech_protection_enabled = True
        self.rate_limiting_enabled = True
        self.block_mode = 'nxdomain'
        self.block_page_ip = ''
        self.block_ip_v4 = '0.0.0.0'
        self.block_ip_v6 = '::'
        self.disable_ipv6_enabled = False
        self.anonymize_client_ip_enabled = False
        self.bogus_nxdomain_ips = set()
        self.access_allowed_clients = []
        self.access_disallowed_clients = []
        self.cache_min_ttl = 0
        self.cache_max_ttl = 0
        self.cache_negative_ttl = 60
        self.cache_stale_grace_seconds = 3600
        self.upstream_mode = 'fallback'
        self.upstream_extra_servers = []
        self.module_hit_counts = defaultdict(int)
        self.wildcard_block_sets = {}
        self.wildcard_allow_sets = {}
        self.cache_prefetch_enabled = True
        self._adblock_cache = {}
        self.reload()

    def reload(self):
        """Atomically reload all rules from the database."""
        import django
        django.setup()
        from blocks.models import BlockedDomain, AllowedDomain, Pattern, GravityDomain, AppCategory, AppControl, Adlist
        from dns.models import SystemSetting

        try:
            # Read module toggles from SystemSetting
            settings_dict = {s.key: s.value.strip().lower() for s in SystemSetting.objects.all()}
            cname_enabled = settings_dict.get('module_cname_uncloaking', 'true') != 'false'
            canary_enabled = settings_dict.get('module_canary_blocking', 'true') != 'false'
            dga_enabled = settings_dict.get('module_dga_protection', 'true') != 'false'
            adblock_enabled = settings_dict.get('module_adblock_engine', 'true') != 'false'
            rebinding_enabled = settings_dict.get('module_rebinding_protection', 'true') != 'false'
            https_ech_enabled = settings_dict.get('module_https_ech_protection', 'true') != 'false'
            rate_limit_enabled = settings_dict.get('module_rate_limiting', 'true') != 'false'
            block_mode = settings_dict.get('block_mode', 'nxdomain')
            if block_mode not in ('nxdomain', 'refused', 'null_ip', 'custom_ip', 'block_page'):
                block_mode = 'nxdomain'
            block_page_ip = ''
            if block_mode == 'block_page':
                block_page_ip = detect_block_page_ip(settings_dict.get('block_page_ip', ''))
            block_ip_v4 = settings_dict.get('block_ip_v4', '0.0.0.0').strip() or '0.0.0.0'
            block_ip_v6 = settings_dict.get('block_ip_v6', '::').strip() or '::'

            disable_ipv6_enabled = settings_dict.get('disable_ipv6', 'false') == 'true'
            anonymize_client_ip_enabled = settings_dict.get('anonymize_client_ip', 'false') == 'true'

            bogus_nxdomain_ips = {
                ip.strip() for ip in settings_dict.get('bogus_nxdomain_ips', '').split(',') if ip.strip()
            }

            def _parse_cidrs(raw: str):
                nets = []
                for part in (raw or '').split(','):
                    part = part.strip()
                    if not part:
                        continue
                    try:
                        nets.append(ipaddress.ip_network(part, strict=False))
                    except ValueError:
                        logger.warning(f"Invalid client CIDR/IP in access control: {part}")
                return nets

            access_allowed_clients = _parse_cidrs(settings_dict.get('access_allowed_clients', ''))
            access_disallowed_clients = _parse_cidrs(settings_dict.get('access_disallowed_clients', ''))

            def _to_int(key, default):
                try:
                    return int(settings_dict.get(key, str(default)))
                except (TypeError, ValueError):
                    return default

            cache_min_ttl = _to_int('cache_min_ttl', 0)
            cache_max_ttl = _to_int('cache_max_ttl', 0)  # 0 = no cap
            cache_negative_ttl = _to_int('cache_negative_ttl', 60)
            cache_stale_grace_seconds = _to_int('cache_stale_grace_seconds', 3600)

            upstream_mode = settings_dict.get('upstream_mode', 'fallback')
            if upstream_mode not in ('fallback', 'fastest'):
                upstream_mode = 'fallback'

            def _parse_servers(raw: str):
                servers = []
                for part in (raw or '').split(','):
                    part = part.strip()
                    if not part:
                        continue
                    if ':' in part and not part.startswith('['):
                        host, _, port_s = part.rpartition(':')
                        try:
                            servers.append((host, int(port_s)))
                        except ValueError:
                            logger.warning(f"Invalid upstream server entry: {part}")
                    else:
                        servers.append((part, 53))
                return servers

            upstream_extra_servers = _parse_servers(settings_dict.get('upstream_extra_servers', ''))

            # Clear current state (will be replaced within lock)
            new_exact_blocks = defaultdict(set)
            new_wildcard_blocks = defaultdict(list)
            new_regex_blocks = defaultdict(list)
            new_exact_allows = defaultdict(set)
            new_wildcard_allows = defaultdict(list)
            new_regex_allows = defaultdict(list)
            new_patterns = defaultdict(list)

            # Load Blocked Domains (rows reused below for the adblock engine)
            blocked_rows = list(BlockedDomain.objects.filter(enabled=True)
                                .only('domain', 'block_type', 'group_id'))
            allowed_rows = list(AllowedDomain.objects.filter(enabled=True)
                                .only('domain', 'allow_type', 'group_id'))
            for d in blocked_rows:
                gid = d.group_id # Django ForeignKey _id field
                domain = (d.domain or '').strip().lower()
                if not domain:
                    continue
                if d.block_type == 'exact':
                    new_exact_blocks[gid].add(domain)
                elif d.block_type == 'wildcard':
                    new_wildcard_blocks[gid].append(domain)
                elif d.block_type == 'regex':
                    try:
                        new_regex_blocks[gid].append((re.compile(d.domain, re.IGNORECASE), d.domain))
                    except re.error:
                        logger.warning(f"Invalid regex block: {d.domain}")

            # Load Allowed Domains
            for d in allowed_rows:
                gid = d.group_id
                domain = (d.domain or '').strip().lower()
                if not domain:
                    continue
                if d.allow_type == 'exact':
                    new_exact_allows[gid].add(domain)
                elif d.allow_type == 'wildcard':
                    new_wildcard_allows[gid].append(domain)
                elif d.allow_type == 'regex':
                    try:
                        new_regex_allows[gid].append((re.compile(d.domain, re.IGNORECASE), d.domain))
                    except re.error:
                        logger.warning(f"Invalid regex allow: {d.domain}")

            # Load Patterns
            for p in Pattern.objects.filter(enabled=True):
                gid = p.group_id
                compiled = None
                if p.pattern_type == 'regex':
                    try:
                        compiled = re.compile(p.pattern, re.IGNORECASE)
                    except re.error:
                        logger.warning(f"Invalid regex pattern: {p.pattern}")
                        continue
                new_patterns[gid].append({
                    'id': p.id,
                    'pattern': p.pattern,
                    'pattern_lower': (p.pattern or '').lower(),
                    'compiled': compiled,
                    'pattern_type': p.pattern_type,
                    'name': p.name
                })

            # Load App Firewall Controls
            new_app_blocks = defaultdict(set)
            active_controls = AppControl.objects.filter(enabled=True).select_related('category')
            for ctrl in active_controls:
                gid = ctrl.group_id
                domains = ctrl.category.get_domains()
                for d in domains:
                    new_app_blocks[gid].add(d.lower())

            # Gravity: stream domains and pack into a compact hash index.
            # Avoids holding ~2.5M Python strings in a set (~1GB RSS).
            new_gravity = GravityIndex.from_domains(
                GravityDomain.objects.values_list('domain', flat=True).iterator(chunk_size=20000)
            )

            # Optional: initialize native adblock engine if adblock is available.
            #
            # Two sources feed the same engine:
            #  1. Manual wildcard rules from BlockedDomain/AllowedDomain (as before).
            #  2. Raw text of every enabled Adlist, written to gravity_filters/ by
            #     gravity/updater.py on each gravity run. Unlike the flat GravityDomain
            #     domain-set (which only understands plain hosts-file lines and
            #     unmodified `||domain^` rules), the adblock engine natively supports
            #     full ABP/uBO syntax: $important, $third-party, $badfilter and,
            #     critically, @@ exceptions — so an ad list's own allowlist rules are
            #     now actually honored instead of silently discarded.
            new_adblock_engine = None
            adblock_rules_count = 0
            if adblock is not None:
                try:
                    filter_lines = []
                    for b in blocked_rows:
                        d = (b.domain or '').strip()
                        if not d:
                            continue
                        if b.block_type == 'wildcard':
                            filter_lines.append(f"||{d}^")
                    for a in allowed_rows:
                        d = (a.domain or '').strip()
                        if not d:
                            continue
                        if a.allow_type == 'wildcard':
                            filter_lines.append(f"@@||{d}^")

                    fset = adblock.FilterSet()
                    if filter_lines:
                        # add_filter_list() takes a single string, not a list —
                        # passing a list here used to raise a TypeError that was
                        # silently swallowed below, so this engine never actually
                        # built. Joining into one string fixes that.
                        fset.add_filter_list("\n".join(filter_lines))
                        adblock_rules_count = len(filter_lines)

                    adlist_rule_source_count = 0
                    try:
                        from django.conf import settings as dj_settings
                        from pathlib import Path
                        filters_dir = Path(dj_settings.BASE_DIR) / 'gravity_filters'
                        enabled_adlist_ids = set(
                            Adlist.objects.filter(enabled=True).values_list('id', flat=True)
                        )
                        if filters_dir.is_dir():
                            for fpath in sorted(filters_dir.glob('adlist_*.txt')):
                                try:
                                    adlist_id = int(fpath.stem.split('_', 1)[1])
                                except (IndexError, ValueError):
                                    continue
                                if adlist_id not in enabled_adlist_ids:
                                    continue
                                try:
                                    raw_text = fpath.read_text(errors='ignore')
                                except Exception as read_err:
                                    logger.warning(f"Could not read adlist filter {fpath}: {read_err}")
                                    continue
                                if not raw_text.strip():
                                    continue
                                # Try both syntaxes: most ad lists are pure ABP/uBO
                                # ("standard"), a few are pure hosts-file; running
                                # both passes over the same text is harmless since
                                # each pass ignores lines it can't parse.
                                fset.add_filter_list(raw_text, format='standard')
                                fset.add_filter_list(raw_text, format='hosts')
                                adlist_rule_source_count += 1
                    except Exception as adlist_err:
                        logger.warning(f"Adlist filter loading skipped: {adlist_err}")

                    if filter_lines or adlist_rule_source_count:
                        new_adblock_engine = adblock.Engine(fset)
                except Exception as ab_err:
                    logger.warning(f"Adblock engine build skipped: {ab_err}")

            # Wildcards as suffix sets: lookups walk the query's parent labels
            # (a handful of dict probes) instead of scanning every rule.
            # suffix -> original rule text (returned as the matched rule, which
            # is also what the hit counter looks up).
            def _suffix_index(rules):
                index = {}
                for raw in rules:
                    suffix = raw.lstrip('*').lstrip('.').rstrip('.')
                    if suffix:
                        index.setdefault(suffix, raw)
                return index
            new_wildcard_block_sets = {gid: _suffix_index(ws) for gid, ws in new_wildcard_blocks.items() if ws}
            new_wildcard_allow_sets = {gid: _suffix_index(ws) for gid, ws in new_wildcard_allows.items() if ws}
            cache_prefetch_enabled = settings_dict.get('cache_prefetch', 'true') != 'false'

            with self._lock:
                self.wildcard_block_sets = new_wildcard_block_sets
                self.wildcard_allow_sets = new_wildcard_allow_sets
                self.cache_prefetch_enabled = cache_prefetch_enabled
                self._adblock_cache = {}
                self.exact_blocks = new_exact_blocks
                self.wildcard_blocks = new_wildcard_blocks
                self.regex_blocks = new_regex_blocks
                self.exact_allows = new_exact_allows
                self.wildcard_allows = new_wildcard_allows
                self.regex_allows = new_regex_allows
                self.patterns = new_patterns
                self.app_blocks = new_app_blocks
                self.adblock_engine = new_adblock_engine
                self.adblock_rules_count = adblock_rules_count
                self.gravity = new_gravity
                self.cname_uncloaking_enabled = cname_enabled
                self.canary_blocking_enabled = canary_enabled
                self.dga_protection_enabled = dga_enabled
                self.adblock_engine_enabled = adblock_enabled
                self.rebinding_protection_enabled = rebinding_enabled
                self.https_ech_protection_enabled = https_ech_enabled
                self.rate_limiting_enabled = rate_limit_enabled
                self.block_mode = block_mode
                self.block_page_ip = block_page_ip
                self.block_ip_v4 = block_ip_v4
                self.block_ip_v6 = block_ip_v6
                self.disable_ipv6_enabled = disable_ipv6_enabled
                self.anonymize_client_ip_enabled = anonymize_client_ip_enabled
                self.bogus_nxdomain_ips = bogus_nxdomain_ips
                self.access_allowed_clients = access_allowed_clients
                self.access_disallowed_clients = access_disallowed_clients
                self.cache_min_ttl = cache_min_ttl
                self.cache_max_ttl = cache_max_ttl
                self.cache_negative_ttl = cache_negative_ttl
                self.cache_stale_grace_seconds = cache_stale_grace_seconds
                self.upstream_mode = upstream_mode
                self.upstream_extra_servers = upstream_extra_servers

            from dns_proxy.cache import get_cache
            get_cache().configure(
                min_ttl=cache_min_ttl,
                max_ttl=cache_max_ttl,
                negative_ttl=cache_negative_ttl,
                stale_grace_seconds=cache_stale_grace_seconds,
            )
            get_cache().clear()

            from dns_proxy.log_exclusions import get_log_exclusion_manager
            get_log_exclusion_manager().reload()

            logger.info(
                f"Matcher reloaded: {len(new_exact_blocks)} groups with rules, "
                f"{len(new_gravity)} gravity domains (compact index)"
            )
        except Exception as exc:
            logger.error(f"Matcher reload failed: {exc}")

    def is_client_allowed(self, client_ip: str) -> bool:
        """Access control: check client IP against allow/deny CIDR lists.
        Deny list wins. An empty allow list means "allow everyone not denied".
        """
        denied = self.access_disallowed_clients
        allowed = self.access_allowed_clients
        if not denied and not allowed:
            return True
        try:
            ip_obj = ipaddress.ip_address(client_ip)
        except ValueError:
            return True
        for net in denied:
            if ip_obj in net:
                return False
        if allowed and not any(ip_obj in net for net in allowed):
            return False
        return True

    # Read paths below run on every DNS query. reload() replaces each rule
    # table with a brand-new object, so readers just take a reference to the
    # current table and never need the lock (which used to serialise every
    # resolver thread on one RLock).

    @staticmethod
    def _suffix_match(domain_lower: str, suffixes) -> str | None:
        """Return the wildcard suffix matching domain or one of its parents."""
        label = domain_lower
        while True:
            if label in suffixes:
                return label
            dot = label.find('.')
            if dot < 0:
                return None
            label = label[dot + 1:]

    def is_allowed(self, domain: str, group_id: int = None) -> bool:
        """Check if domain is explicitly allowed for this group or globally."""
        domain_lower = domain.lower()
        exact = self.exact_allows
        wild = self.wildcard_allow_sets
        regex = self.regex_allows
        for gid in (None, group_id) if group_id is not None else (None,):
            if gid in exact and domain_lower in exact[gid]:
                return True
            if gid in wild and self._suffix_match(domain_lower, wild[gid]):
                return True
            if gid in regex:
                for pattern, _ in regex[gid]:
                    if pattern.search(domain):
                        return True
        return False

    def match_domain(self, domain: str, group_id: int = None):
        """Return the matched rule string or None."""
        domain_lower = domain.lower()
        exact = self.exact_blocks
        wild = self.wildcard_block_sets
        regex = self.regex_blocks
        # 1. Check direct domain blocks
        for gid in (None, group_id) if group_id is not None else (None,):
            if gid in exact and domain_lower in exact[gid]:
                return domain
            if gid in wild:
                w = self._suffix_match(domain_lower, wild[gid])
                if w:
                    return wild[gid][w]
            if gid in regex:
                for pattern, raw in regex[gid]:
                    if pattern.search(domain):
                        return raw

        # 2. Check App Firewall blocks
        app_blocks = self.app_blocks
        if group_id in app_blocks:
            hit = self._suffix_match(domain_lower, app_blocks[group_id])
            if hit:
                return f"App Firewall: {domain if hit == domain_lower else hit}"
        return None

    def match_pattern(self, domain: str, group_id: int = None):
        """Return (pattern_id, name) tuple or None."""
        domain_lower = domain.lower()
        patterns = self.patterns
        for gid in (None, group_id) if group_id is not None else (None,):
            if gid not in patterns:
                continue
            for p in patterns[gid]:
                pt = p['pattern_type']
                if pt == 'extension':
                    if domain_lower.endswith(p['pattern_lower']):
                        return p['id'], p['name']
                elif pt == 'keyword':
                    if p['pattern_lower'] in domain_lower:
                        return p['id'], p['name']
                elif pt == 'regex':
                    if p['compiled'] is not None and p['compiled'].search(domain_lower):
                        return p['id'], p['name']
        return None

    def in_gravity(self, domain: str) -> bool:
        """Gravity check is currently global (domain or any parent label)."""
        return self.gravity.contains_domain_or_parent(domain)

    ADBLOCK_CACHE_MAX = 20000

    def adblock_verdict(self, domain: str):
        """
        One adblock-engine evaluation per domain, memoised until the next reload.

        Returns ('block', filter), ('exception', filter) or None. The resolver
        used to call the engine twice for every allowed query (once for @@
        exceptions, once for blocks), plus again for every CNAME target.
        """
        engine = self.adblock_engine
        if not engine:
            return None
        domain_clean = (domain or '').strip().lower()
        cache = self._adblock_cache
        try:
            return cache[domain_clean]
        except KeyError:
            pass
        verdict = None
        try:
            res = engine.check_network_urls(
                url=f"http://{domain_clean}/",
                source_url="",
                request_type="other"
            )
            if res.matched:
                verdict = ('block', res.filter or "Adblock Filter")
            elif getattr(res, 'exception', None) is not None:
                verdict = ('exception', res.filter or getattr(res, 'exception', None) or "Adlist Exception")
        except Exception:
            verdict = None
        if len(cache) >= self.ADBLOCK_CACHE_MAX:
            cache.clear()
        cache[domain_clean] = verdict
        return verdict

    def match_adblock(self, domain: str) -> str | None:
        """Check domain against native Adblock engine if initialized."""
        verdict = self.adblock_verdict(domain)
        return verdict[1] if verdict and verdict[0] == 'block' else None

    def is_adlist_exception(self, domain: str) -> str | None:
        """
        Filter text if an adlist's own @@ exception rule explicitly allows this
        domain (and nothing with higher precedence, e.g. $important, overrides
        that). A $important block rule still wins over a plain exception — that
        case surfaces as a 'block' verdict and is handled by match_adblock().
        """
        verdict = self.adblock_verdict(domain)
        return verdict[1] if verdict and verdict[0] == 'exception' else None

    def explain(self, domain: str) -> tuple[str, str | None]:
        """
        (result, rule) for the Test Domain box, checked in the same order as
        DNSShieldResolver. Rules for one device group are not included.
        """
        from dns_proxy.proxy import CANARY_DOMAINS
        if self.canary_blocking_enabled and domain.lower() in CANARY_DOMAINS:
            return 'blocked_domain', 'Canary (DoH/iCloud Bypass)'
        if self.is_allowed(domain):
            return 'allowed', 'allowlist'
        verdict = self.adblock_verdict(domain) if self.adblock_engine_enabled else None
        if verdict and verdict[0] == 'exception':
            return 'allowed', f'Adlist exception: {verdict[1]}'
        pattern = self.match_pattern(domain)
        if pattern:
            return 'blocked_pattern', pattern[1]
        rule = self.match_domain(domain)
        if rule:
            return 'blocked_domain', rule
        if self.in_gravity(domain):
            return 'blocked_list', 'gravity'
        if self.dga_protection_enabled and self.is_dga(domain):
            return 'blocked_ai', 'AI: High Entropy (DGA)'
        if verdict:
            return 'blocked_list', f'Adblock: {verdict[1]}'
        return 'allowed', None

    def is_dga(self, domain: str) -> bool:
        """
        Check if domain is likely Algorithmically Generated (DGA) 
        using Shannon entropy analysis of the base domain name (PSL-aware).
        """
        subdomain, base, _ = extract_domain_parts(domain)
        if not base or len(base) < 8: # Short domains often have high entropy naturally
            return False

        ent = self._calculate_entropy(base)
        if ent > self.ai_threshold:
            return True
        # Check randomized tracking subdomains (e.g. dynamic beacons)
        if subdomain:
            first_sub = subdomain.split('.')[0]
            if len(first_sub) >= 12 and self._calculate_entropy(first_sub) > (self.ai_threshold + 0.3):
                return True
        return False

    def _calculate_entropy(self, text: str) -> float:
        """Standard Shannon entropy calculation."""
        if not text:
            return 0.0
        counts = defaultdict(int)
        for char in text:
            counts[char] += 1
        
        entropy = 0.0
        length = len(text)
        for count in counts.values():
            p = count / length
            entropy -= p * math.log2(p)
        return entropy

    def increment_module_hit(self, module_key: str):
        """Thread-safe increment for live session module block counters."""
        with self._lock:
            self.module_hit_counts[module_key] += 1

    def get_modules_info(self, db_counts: dict | None = None) -> dict:
        """Return operational status, metadata, and blocked counters for all advanced inspection modules."""
        db_counts = db_counts or {}
        with self._lock:
            cname_total = max(db_counts.get('cname_total', 0), self.module_hit_counts['cname'])
            canary_total = max(db_counts.get('canary_total', 0), self.module_hit_counts['canary'])
            dga_total = max(db_counts.get('dga_total', 0), self.module_hit_counts['dga'])
            adblock_total = max(db_counts.get('adblock_total', 0), self.module_hit_counts['adblock'])
            rebinding_total = max(db_counts.get('rebinding_total', 0), self.module_hit_counts['rebinding'])
            https_ech_total = max(db_counts.get('https_ech_total', 0), self.module_hit_counts['https_ech'])
            rate_limit_total = max(db_counts.get('rate_limit_total', 0), self.module_hit_counts['rate_limit'])

            return {
                'adblock_installed': adblock is not None,
                'adblock_active': bool(self.adblock_engine and self.adblock_engine_enabled),
                'adblock_rules_count': getattr(self, 'adblock_rules_count', 0),
                'tldextract_installed': _tld_extractor is not None,
                'dnspython_installed': True,
                'cname_uncloaking_enabled': self.cname_uncloaking_enabled,
                'canary_blocking_enabled': self.canary_blocking_enabled,
                'dga_protection_enabled': self.dga_protection_enabled,
                'adblock_engine_enabled': self.adblock_engine_enabled,
                'rebinding_protection_enabled': self.rebinding_protection_enabled,
                'https_ech_protection_enabled': self.https_ech_protection_enabled,
                'rate_limiting_enabled': self.rate_limiting_enabled,
                'disable_ipv6_enabled': self.disable_ipv6_enabled,
                'anonymize_client_ip_enabled': self.anonymize_client_ip_enabled,
                'block_mode': self.block_mode,
                'upstream_mode': self.upstream_mode,
                'upstream_extra_servers_count': len(self.upstream_extra_servers),
                'counts': {
                    'cname': {
                        'total': cname_total,
                        '24h': db_counts.get('cname_24h', 0),
                    },
                    'canary': {
                        'total': canary_total,
                        '24h': db_counts.get('canary_24h', 0),
                    },
                    'dga': {
                        'total': dga_total,
                        '24h': db_counts.get('dga_24h', 0),
                    },
                    'adblock': {
                        'total': adblock_total,
                        '24h': db_counts.get('adblock_24h', 0),
                    },
                    'rebinding': {
                        'total': rebinding_total,
                        '24h': db_counts.get('rebinding_24h', 0),
                    },
                    'https_ech': {
                        'total': https_ech_total,
                        '24h': db_counts.get('https_ech_24h', 0),
                    },
                    'rate_limit': {
                        'total': rate_limit_total,
                        '24h': db_counts.get('rate_limit_24h', 0),
                    },
                }
            }


_matcher = None
_matcher_lock = threading.Lock()


def get_matcher() -> Matcher:
    global _matcher
    if _matcher is None:
        with _matcher_lock:
            if _matcher is None:
                _matcher = Matcher()
    return _matcher


def loaded_matcher() -> Matcher | None:
    """The process-local matcher if it has been built, without building it."""
    return _matcher


_bg_reload_lock = threading.Lock()
_bg_reload_pending = threading.Event()


def _bg_reload_loop():
    # Coalesce bursts (e.g. a bulk import firing many saves) into one rebuild.
    while _bg_reload_pending.is_set():
        _bg_reload_pending.clear()
        try:
            from django.db import close_old_connections
            close_old_connections()
            _matcher.reload()
        except Exception as exc:
            logger.error(f"Background matcher reload failed: {exc}")


def request_reload():
    """
    Signal a rules change.

    Bumps the shared `matcher_reload_token` that the DNS proxy process polls,
    and — only if this process has its own matcher (the web process uses one
    for the test/DoH APIs) — rebuilds it in a background thread instead of
    blocking the HTTP request for the several seconds a full gravity +
    adblock-engine rebuild takes on a Pi.
    """
    import time
    try:
        from dns.models import SystemSetting
        SystemSetting.objects.update_or_create(
            key='matcher_reload_token',
            defaults={
                'value': str(time.time()),
                'description': 'Bump to signal DNS proxy to reload rules',
            },
        )
    except Exception as exc:
        logger.error(f"Could not bump matcher reload token: {exc}")

    if _matcher is None:
        return
    _bg_reload_pending.set()
    if _bg_reload_lock.acquire(blocking=False):
        def _run():
            try:
                _bg_reload_loop()
            finally:
                _bg_reload_lock.release()
        threading.Thread(target=_run, name='matcher-reload', daemon=True).start()
