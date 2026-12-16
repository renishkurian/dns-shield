"""
Thread-safe in-memory cache and matcher for Query Log Exclusions.
Allows high-frequency, noisy domains (e.g. IDE telemetry, local service broadcasts)
to be excluded from being written to QueryLog and WebSocket broadcast without impacting DNS performance.
"""
import re
import threading
import logging

logger = logging.getLogger('dns_proxy')


class LogExclusionManager:
    _instance = None
    _lock = threading.RLock()

    def __init__(self):
        self.exact_exclusions = {}      # clean_domain -> rule_id
        self.wildcard_exclusions = []   # [(clean_suffix, rule_id), ...]
        self.wildcard_index = {}        # clean_suffix -> rule_id (fast lookup)
        self.regex_exclusions = []      # [(compiled_regex, rule_id), ...]
        self.loaded = False
        self.reload()

    def reload(self):
        """Atomically reload all enabled log exclusion rules from database."""
        try:
            from dns.models import LogExcludedDomain
            exact = {}
            wildcard = []
            regex = []

            for item in LogExcludedDomain.objects.filter(enabled=True):
                dom = (item.domain or '').strip().lower()
                if not dom:
                    continue
                if item.rule_type == 'exact':
                    exact[dom.rstrip('.')] = item.id
                elif item.rule_type == 'wildcard':
                    clean = dom.lstrip('*').lstrip('.').rstrip('.')
                    if clean:
                        wildcard.append((clean, item.id))
                elif item.rule_type == 'regex':
                    try:
                        regex.append((re.compile(item.domain, re.IGNORECASE), item.id))
                    except re.error as e:
                        logger.warning(f"Invalid regex log exclusion: {item.domain} - {e}")

            with self._lock:
                self.exact_exclusions = exact
                self.wildcard_exclusions = wildcard
                index = {}
                for suffix, rid in wildcard:
                    index.setdefault(suffix, rid)
                self.wildcard_index = index
                self.regex_exclusions = regex
                self.loaded = True

            logger.info(
                f"Log exclusions reloaded: {len(exact)} exact, "
                f"{len(wildcard)} wildcard, {len(regex)} regex"
            )
        except Exception as e:
            logger.error(f"Error loading log exclusions: {e}")

    def is_excluded(self, domain: str) -> bool:
        """Check if a domain matches any active exclusion rule.

        Runs on every DNS query, so it reads the rule tables without taking the
        lock (reload() swaps whole objects atomically) and walks the domain's
        parent labels against a dict instead of scanning every wildcard rule.
        """
        if not domain:
            return False
        exact = self.exact_exclusions
        wildcards = self.wildcard_index
        regexes = self.regex_exclusions
        if not exact and not wildcards and not regexes:
            return False
        clean = domain.strip().lower().rstrip('.')

        matched_id = exact.get(clean)
        if matched_id is None and wildcards:
            # e.g. cursor.sh matches cursor.sh and api2.cursor.sh
            label = clean
            while True:
                matched_id = wildcards.get(label)
                if matched_id is not None:
                    break
                dot = label.find('.')
                if dot < 0:
                    break
                label = label[dot + 1:]
        if matched_id is None:
            for r, rid in regexes:
                if r.search(clean):
                    matched_id = rid
                    break

        if matched_id is not None:
            from dns_proxy import hit_counters
            hit_counters.bump_exclusion(matched_id)
            return True
        return False


_manager = None


def get_log_exclusion_manager() -> LogExclusionManager:
    global _manager
    if _manager is None:
        _manager = LogExclusionManager()
    return _manager


def is_domain_log_excluded(domain: str) -> bool:
    try:
        return get_log_exclusion_manager().is_excluded(domain)
    except Exception:
        return False
