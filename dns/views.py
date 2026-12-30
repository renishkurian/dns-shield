"""
All REST API views for DNS Shield.
Organized by feature area with role-based access control.
"""
import csv
import io
import json
import logging
import re
import subprocess
import asyncio
import time
from datetime import datetime, timedelta, timezone

from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.db.models import Count, Avg, Q, Max
from django.http import HttpResponse, StreamingHttpResponse
from django.utils import timezone as dj_timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from dns.models import (
    QueryLog, SafeSearch, SystemSetting, Client, VPNServer, VPNPeer,
    ScheduledRule, AlertConfig, SystemEvent, AIUsageLog, DomainTrust,
    AIReportCache, DomainCategory, LocalDnsRecord, LocalCnameRecord,
    LogExcludedDomain,
)
from dns.permissions import IsAdminRole
from dns.serializers import (
    LoginSerializer, QueryLogSerializer, BlockedDomainSerializer,
    PatternSerializer, AllowedDomainSerializer, AdlistSerializer,
    SafeSearchSerializer, SystemSettingSerializer, ClientSerializer, UserSerializer,
    BlockGroupSerializer, VPNServerSerializer, VPNPeerSerializer,
    AppCategorySerializer, AppControlSerializer,
    ScheduledRuleSerializer, AlertConfigSerializer, SystemEventSerializer,
    AIUsageLogSerializer, DomainTrustSerializer,
    AIReportCacheListSerializer, AIReportCacheDetailSerializer,
    DomainCategorySerializer,
    LocalDnsRecordSerializer, LocalCnameRecordSerializer,
    LogExcludedDomainSerializer,
)

class AIUsageLogListView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        qs = AIUsageLog.objects.all().order_by('-timestamp')
        feature = request.query_params.get('feature')
        provider = request.query_params.get('provider')
        status_f = request.query_params.get('status')
        q = request.query_params.get('q')
        if feature:
            qs = qs.filter(feature=feature)
        if provider:
            qs = qs.filter(provider=provider)
        if status_f:
            qs = qs.filter(status=status_f)
        if q:
            qs = qs.filter(
                Q(query__icontains=q)
                | Q(prompt__icontains=q)
                | Q(response__icontains=q)
                | Q(model__icontains=q)
                | Q(feature__icontains=q)
            )
        return Response(AIUsageLogSerializer(qs[:500], many=True).data)

    def delete(self, request):
        AIUsageLog.objects.all().delete()
        return Response(status=204)


class DomainTrustListView(APIView):
    """List / clear AI domain trust scores."""
    permission_classes = [IsAdminRole]

    def get(self, request):
        qs = DomainTrust.objects.all().order_by('-trust_score', 'domain')
        q = request.query_params.get('q')
        label = request.query_params.get('label')
        high_only = request.query_params.get('high_only') in ('1', 'true', 'yes')
        if q:
            qs = qs.filter(Q(domain__icontains=q) | Q(reason__icontains=q) | Q(source__icontains=q))
        if label:
            qs = qs.filter(label=label)
        if high_only:
            qs = qs.filter(trust_score__gte=70)
        return Response(DomainTrustSerializer(qs[:2000], many=True).data)

    def delete(self, request):
        DomainTrust.objects.all().delete()
        return Response(status=204)


class DomainTrustDetailView(APIView):
    permission_classes = [IsAdminRole]

    def delete(self, request, pk):
        deleted, _ = DomainTrust.objects.filter(pk=pk).delete()
        if not deleted:
            return Response({'error': 'Not found'}, status=404)
        return Response(status=204)


from blocks.models import BlockedDomain, Pattern, Adlist, GravityDomain, AllowedDomain, BlockGroup, AppCategory, AppControl
from users.models import UserProfile

logger = logging.getLogger(__name__)


# ─── AUTH ─────────────────────────────────────────────────────────────────────

class LoginView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=400)

        username = serializer.validated_data['username']
        password = serializer.validated_data['password']
        remember_me = serializer.validated_data.get('remember_me', False)

        user = authenticate(request, username=username, password=password)
        if user is None:
            return Response({'error': 'Invalid credentials'}, status=401)
        if not user.is_active:
            return Response({'error': 'Account disabled'}, status=403)

        login(request, user)
        if remember_me:
            request.session.set_expiry(30 * 24 * 60 * 60)  # 30 days
        else:
            request.session.set_expiry(0)

        return Response({
            'id': user.id,
            'username': user.username,
            'email': user.email,
            'role': _get_role(user),
        })


class LogoutView(APIView):
    def post(self, request):
        logout(request)
        return Response({'ok': True})


class MeView(APIView):
    def get(self, request):
        user = request.user
        return Response({
            'id': user.id,
            'username': user.username,
            'email': user.email,
            'first_name': user.first_name,
            'last_name': user.last_name,
            'role': _get_role(user),
        })


def _get_role(user):
    try:
        return user.profile.role
    except Exception:
        return 'admin' if user.is_superuser else 'viewer'


# ─── STATS ────────────────────────────────────────────────────────────────────

BLOCKED_STATUSES = ['blocked_pattern', 'blocked_domain', 'blocked_list', 'blocked_ai', 'blocked_client']
STATS_CACHE_TTL = 15  # seconds


def _cached_stats(ttl=STATS_CACHE_TTL):
    """Cache a stats GET response in Redis for a few seconds.

    The dashboard fires ~7 aggregate queries over the whole QueryLog window on
    every load/refresh (and every open tab does it again). Results that are a
    few seconds old are fine there, and SQLite stays free for the DNS logger.
    """
    def decorator(get):
        def wrapper(self, request, *args, **kwargs):
            from django.core.cache import cache
            key = f"stats:{type(self).__name__}:{request.get_full_path()}"
            try:
                data = cache.get(key)
            except Exception:
                data = None
            if data is not None:
                return Response(data)
            response = get(self, request, *args, **kwargs)
            if response.status_code == 200:
                try:
                    cache.set(key, response.data, ttl)
                except Exception:
                    pass
            return response
        return wrapper
    return decorator


def _get_since(request):
    """Helper to get 'since' timestamp from query params."""
    try:
        r = request.query_params.get('range', '24h')
        if r == '7d': return dj_timezone.now() - timedelta(days=7)
        if r == '30d': return dj_timezone.now() - timedelta(days=30)
        if r == 'all': return dj_timezone.now() - timedelta(days=365*10)
        return dj_timezone.now() - timedelta(hours=24)
    except Exception:
        return dj_timezone.now() - timedelta(hours=24)


class StatsSummaryView(APIView):
    @_cached_stats()
    def get(self, request):
        from dns.models import SystemSetting
        since = _get_since(request)
        agg = QueryLog.objects.filter(timestamp__gte=since).aggregate(
            total=Count('id'),
            blocked=Count('id', filter=Q(status__in=BLOCKED_STATUSES)),
            avg_latency=Avg('response_time_ms'),
        )
        total = agg['total'] or 0
        blocked = agg['blocked'] or 0
        avg_latency = agg['avg_latency'] or 0

        # Total domains on adlists (gravity)
        grav = SystemSetting.objects.filter(key='gravity_unique_count').first()
        total_gravity = int(grav.value) if grav else 0

        return Response({
            'queries': total,
            'blocked': blocked,
            'block_percent': round(blocked / total * 100, 1) if total else 0,
            'avg_latency_ms': round(avg_latency, 2),
            'total_gravity': total_gravity,
        })


class StatsHourlyView(APIView):
    @_cached_stats()
    def get(self, request):
        from django.db.models.functions import ExtractHour, TruncDate
        since = _get_since(request)
        qs = QueryLog.objects.filter(timestamp__gte=since)
        r = request.query_params.get('range', '24h')
        by_day = r in ['7d', '30d', 'all']
        data = {}
        if by_day:
            # Group by calendar date (was day-of-month plus one extra query per
            # bucket to find a label, and merged e.g. Nov 16 with Dec 16).
            rows = qs.annotate(bucket=TruncDate('timestamp')).values('bucket', 'status').annotate(count=Count('id'))
        else:
            rows = qs.annotate(bucket=ExtractHour('timestamp')).values('bucket', 'status').annotate(count=Count('id'))

        for entry in rows:
            val = entry['bucket']
            if val is None:
                continue
            if val not in data:
                label = val.strftime('%b %d') if by_day else f"{val:02d}:00"
                data[val] = {'label': label, 'allowed': 0, 'blocked': 0,
                             'hour': val.isoformat() if by_day else val}
            if entry['status'] in BLOCKED_STATUSES:
                data[val]['blocked'] += entry['count']
            else:
                data[val]['allowed'] += entry['count']

        return Response([data[k] for k in sorted(data)])


class StatsTopDomainsView(APIView):
    @_cached_stats()
    def get(self, request):
        since = _get_since(request)
        data = (
            QueryLog.objects.filter(
                timestamp__gte=since,
                status__in=['blocked_pattern', 'blocked_domain', 'blocked_list', 'blocked_ai', 'blocked_client']
            )
            .values('domain')
            .annotate(count=Count('id'))
            .order_by('-count')[:10]
        )
        return Response(list(data))


class StatsTopAllowedDomainsView(APIView):
    @_cached_stats()
    def get(self, request):
        since = _get_since(request)
        data = (
            QueryLog.objects.filter(
                timestamp__gte=since,
                status='allowed'
            )
            .values('domain')
            .annotate(count=Count('id'))
            .order_by('-count')[:10]
        )
        return Response(list(data))


class StatsTopClientsView(APIView):
    @_cached_stats()
    def get(self, request):
        since = _get_since(request)
        data = (
            QueryLog.objects.filter(timestamp__gte=since)
            .values('client_ip')
            .annotate(count=Count('id'))
            .order_by('-count')[:5]
        )
        data = list(data)
        names = dict(Client.objects.filter(ip__in=[d['client_ip'] for d in data]).values_list('ip', 'name'))
        return Response([{**item, 'name': names.get(item['client_ip']) or ''} for item in data])


class StatsQueryTypesView(APIView):
    @_cached_stats()
    def get(self, request):
        since = _get_since(request)
        data = (
            QueryLog.objects.filter(timestamp__gte=since)
            .values('query_type')
            .annotate(count=Count('id'))
            .order_by('-count')
        )
        return Response(list(data))


class StatsUpstreamServersView(APIView):
    @_cached_stats()
    def get(self, request):
        since = _get_since(request)
        data = (
            QueryLog.objects.filter(timestamp__gte=since)
            .values('resolved_by')
            .annotate(count=Count('id'))
            .order_by('-count')
        )
        formatted = []
        for d in data:
             label = d['resolved_by']
             if not label: label = 'Blocked'
             formatted.append({ 'label': label, 'count': d['count'] })
        return Response(formatted)


class StatsCategoriesView(APIView):
    """Lookups per website category for the dashboard."""
    @_cached_stats(ttl=60)
    def get(self, request):
        from dns.domain_category import count_by_category
        qs = QueryLog.objects.filter(timestamp__gte=_get_since(request))
        return Response(count_by_category(qs, BLOCKED_STATUSES))


class StatsDeskView(APIView):
    """State of each DNS Shield module for the dashboard's command desk."""
    permission_classes = [IsAuthenticated]

    @_cached_stats(ttl=5)
    def get(self, request):
        from dns.desk import last_ai_run, modules
        return Response({'modules': modules(), 'last_ai_run': last_ai_run()})


class StatsAIThreatInsightView(APIView):
    """Dashboard AI threat summary. Cached + single-flight to avoid duplicate Claude calls."""

    CACHE_TTL = 600  # 10 minutes
    LOCK_TTL = 180   # hold while a call is in progress
    ERROR_TEXT = 'The AI did not answer. See AI Usage Logs for the reason.'
    ERROR_TTL = 120  # don't call a failing AI again on every dashboard visit

    def get(self, request):
        import hashlib
        import time
        from django.core.cache import cache
        from dns.domain_trust import (
            dedupe_domains, trusted_domain_set, upsert_domain_trust, HIGH_TRUST_THRESHOLD,
        )
        from dns.ai_service import ask_ai

        force = str(request.query_params.get('refresh', '')).lower() in ('1', 'true', 'yes')

        qs = QueryLog.objects.filter(
            status__in=['blocked_pattern', 'blocked_domain', 'blocked_list', 'blocked_ai', 'blocked_client']
        ).order_by('-timestamp')[:200]

        if not qs.exists():
            return Response({'insight': 'No threats detected recently.', 'score': 0, 'domains_analyzed': 0})

        unique_all = dedupe_domains([q.domain for q in qs])
        trusted = trusted_domain_set(HIGH_TRUST_THRESHOLD)
        skipped_trusted = [d for d in unique_all if d in trusted]
        domains = [d for d in unique_all if d not in trusted][:50]

        if not domains:
            return Response({
                'insight': 'All recent blocked domains are already high-trust; nothing new to analyze.',
                'score': 0,
                'domains_analyzed': 0,
                'skipped_trusted': len(skipped_trusted),
            })

        domain_key = hashlib.sha256(','.join(sorted(domains)).encode()).hexdigest()[:24]
        cache_key = f'ai_threat_insight:{domain_key}'
        lock_key = f'ai_threat_insight_lock:{domain_key}'

        if not force:
            cached = cache.get(cache_key)
            if cached:
                cached = dict(cached)
                cached['cached'] = True
                return Response(cached)
            if cache.get(f'{cache_key}:error'):
                return Response({'error': self.ERROR_TEXT}, status=503)

        # Single-flight: if another request is already calling the AI for this set, wait for it
        if not force:
            got_lock = cache.add(lock_key, '1', timeout=self.LOCK_TTL)
            if not got_lock:
                for _ in range(90):  # up to ~90s
                    time.sleep(1)
                    cached = cache.get(cache_key)
                    if cached:
                        cached = dict(cached)
                        cached['cached'] = True
                        return Response(cached)
                    if cache.add(lock_key, '1', timeout=self.LOCK_TTL):
                        got_lock = True
                        break
                if not got_lock:
                    stale = cache.get(cache_key)
                    if stale:
                        stale = dict(stale)
                        stale['cached'] = True
                        return Response(stale)
                    return Response({
                        'insight': 'Threat analysis is already running. Try again shortly.',
                        'score': 0,
                        'domains_analyzed': 0,
                        'pending': True,
                    })
        else:
            cache.delete(lock_key)
            cache.add(lock_key, '1', timeout=self.LOCK_TTL)

        system_prompt = (
            "You are a network security analyst. Analyze a deduplicated list of blocked DNS domains "
            "and categorize the current threat level of the network. "
            "Return a JSON object with: 'insight' (short human sentence summary), "
            "'risk_score' (0-100), 'top_categories' (array of strings, e.g. ['Adware', 'Phishing']), "
            "and 'domain_scores' (array of up to 25 objects: "
            "{'domain': str, 'trust_score': 0-100 where 100=very safe/benign, "
            "'label': 'safe'|'tracking'|'malicious'|'unknown', 'reason': short string}). "
            "Do not return markdown, just raw JSON."
        )
        user_prompt = f"Unique domains blocked recently ({len(domains)}): {', '.join(domains)}"

        try:
            data = ask_ai(
                system_prompt, user_prompt,
                feature='threat_insight', query=f'{len(domains)} domains', json_kind=dict,
            )
            saved = 0
            for item in data.get('domain_scores') or []:
                if not isinstance(item, dict) or not item.get('domain'):
                    continue
                try:
                    upsert_domain_trust(
                        item['domain'],
                        item.get('trust_score', 50),
                        label=item.get('label') or 'unknown',
                        reason=item.get('reason') or '',
                        source='threat_insight',
                    )
                    saved += 1
                except Exception:
                    pass
            data['domains_analyzed'] = len(domains)
            data['skipped_trusted'] = len(skipped_trusted)
            data['trust_scores_saved'] = saved
            data['cached'] = False
            cache.set(cache_key, data, timeout=self.CACHE_TTL)
            cache.delete(f'{cache_key}:error')
            return Response(data)
        except Exception:
            cache.set(f'{cache_key}:error', True, timeout=self.ERROR_TTL)
            return Response({'error': self.ERROR_TEXT}, status=503)
        finally:
            cache.delete(lock_key)


# ─── QUERY LOG ────────────────────────────────────────────────────────────────

class QueryLogListView(APIView):
    def get(self, request):
        qs = QueryLog.objects.all()
        status_filter = request.query_params.get('status')
        module_filter = request.query_params.get('module')
        client = request.query_params.get('client')
        device = (request.query_params.get('device') or '').strip()
        domain = request.query_params.get('domain')
        from_dt = request.query_params.get('from')
        to_dt = request.query_params.get('to')

        if status_filter == 'blocked':
            qs = qs.filter(status__in=[
                'blocked_pattern', 'blocked_domain', 'blocked_list', 'blocked_ai', 'blocked_client',
            ])
        elif status_filter:
            qs = qs.filter(status=status_filter)

        if module_filter == 'cname':
            qs = qs.filter(Q(resolved_by__icontains='CNAME Uncloaking') | Q(matched_rule__startswith='CNAME'))
        elif module_filter == 'canary':
            qs = qs.filter(Q(resolved_by__icontains='Canary') | Q(matched_rule__startswith='Canary'))
        elif module_filter == 'dga':
            qs = qs.filter(Q(status='blocked_ai') | Q(resolved_by__icontains='Blocked (AI)'))
        elif module_filter == 'adblock':
            qs = qs.filter(Q(resolved_by__icontains='Adblock') | Q(matched_rule__startswith='Adblock:'))
        elif module_filter == 'rebinding':
            qs = qs.filter(Q(resolved_by__icontains='DNS Rebinding') | Q(matched_rule__icontains='DNS Rebinding'))
        elif module_filter in ('https_ech', 'ech'):
            qs = qs.filter(Q(resolved_by__icontains='ECH Guard') | Q(matched_rule__icontains='ECH Guard'))
        elif module_filter == 'rate_limit':
            qs = qs.filter(Q(resolved_by__icontains='Rate Limit') | Q(matched_rule__icontains='Rate Limit'))

        if client:
            qs = qs.filter(client_ip__icontains=client)
        if device:
            qs = qs.filter(client_ip=device)
        if domain:
            qs = qs.filter(domain__icontains=domain)
        if from_dt:
            qs = qs.filter(timestamp__gte=from_dt)
        if to_dt:
            qs = qs.filter(timestamp__lte=to_dt)
        category = (request.query_params.get('category') or '').strip().lower()
        if category:
            from dns.domain_category import filter_by_category
            qs = filter_by_category(qs, category)

        try:
            page = max(int(request.query_params.get('page', 1)), 1)
        except (TypeError, ValueError):
            page = 1
        try:
            page_size = min(max(int(request.query_params.get('page_size', 50)), 10), 200)
        except (TypeError, ValueError):
            page_size = 50

        total = qs.count()
        total_pages = max((total + page_size - 1) // page_size, 1)
        if page > total_pages:
            page = total_pages
        offset = (page - 1) * page_size
        rows = qs.order_by('-timestamp')[offset:offset + page_size]

        return Response({
            'results': QueryLogSerializer(rows, many=True).data,
            'count': total,
            'page': page,
            'page_size': page_size,
            'total_pages': total_pages,
        })


class QueryLogExportView(APIView):
    def get(self, request):
        qs = QueryLog.objects.all()[:10000]
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=[
            'timestamp', 'domain', 'client_ip', 'status',
            'matched_rule', 'response_time_ms', 'resolved_ip', 'query_type',
            'category', 'score',
        ])
        writer.writeheader()
        from dns.domain_category import lookup
        qs = list(qs)
        known = lookup({entry.domain for entry in qs})
        for entry in qs:
            info = known.get(entry.domain, {})
            writer.writerow({
                'timestamp': entry.timestamp.isoformat(),
                'domain': entry.domain,
                'client_ip': entry.client_ip,
                'status': entry.status,
                'matched_rule': entry.matched_rule,
                'response_time_ms': entry.response_time_ms,
                'resolved_ip': entry.resolved_ip or '',
                'query_type': entry.query_type,
                'category': info.get('category') or '',
                'score': '' if info.get('score') is None else info['score'],
            })
        response = HttpResponse(output.getvalue(), content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="dns_queries.csv"'
        return response


def _posted_domains(request) -> list[str]:
    domains = request.data.get('domains') if isinstance(request.data, dict) else None
    if not isinstance(domains, list):
        return []
    return [d for d in domains if isinstance(d, str) and 0 < len(d) <= 255][:200]


class QueryCategoryView(APIView):
    """Known website category + safety score for the names on screen. Never calls AI."""

    def post(self, request):
        from dns.domain_category import lookup
        return Response({'items': lookup(_posted_domains(request))})


class QueryCategoryIdentifyView(APIView):
    """Ask AI for the category + score of names that miss one. One batch per request."""
    permission_classes = [IsAdminRole]
    LOCK_KEY = 'query_category_identify'

    def post(self, request):
        from django.core.cache import cache
        from dns.ai_service import get_ai_config
        from dns.domain_category import BATCH_SIZE, classify, is_public_domain, lookup
        from dns.domain_trust import dedupe_domains

        domains = _posted_domains(request)
        known = lookup(dedupe_domains(domains))
        todo = [
            d for d in dedupe_domains(domains)
            if is_public_domain(d)
            and (not known.get(d, {}).get('category') or known[d]['score'] is None)
        ]
        identified = 0
        if todo:
            enabled, provider, _, _ = get_ai_config()
            if not enabled or not provider:
                return Response(
                    {'error': 'Turn on Smart AI in Settings and choose a provider first.'}, status=400)
            if not cache.add(self.LOCK_KEY, '1', timeout=300):
                return Response({'error': 'Already identifying websites. Try again shortly.'}, status=409)
            try:
                items, _ = classify(todo[:BATCH_SIZE], user=request.user, feature='query_category')
                identified = len(items)
            except Exception as exc:
                return Response({'error': f'AI could not identify these websites: {exc}'}, status=503)
            finally:
                cache.delete(self.LOCK_KEY)
        return Response({
            'items': lookup(domains),
            'identified': identified,
            'remaining': len(todo) - identified,
        })


class AIRunProfilerView(APIView):
    """Manually trigger the auto intelligence behavioral profiler."""
    permission_classes = [IsAdminRole]

    def post(self, request):
        from dns.ai_worker import run_profiler
        from dns.ai_service import get_ai_config

        enabled, provider, _, _ = get_ai_config()
        if not enabled or not provider:
            return Response(
                {'error': 'Enable Smart AI and choose a provider first.'},
                status=400,
            )
        try:
            message = run_profiler(force=True)
            last = SystemSetting.objects.filter(key='ai_auto_last_run').values_list('value', flat=True).first()
            return Response({
                'ok': True,
                'message': message,
                'last_run': last or '',
            })
        except Exception as e:
            return Response({'error': str(e)}, status=500)


class AIUsageLogExportView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        qs = AIUsageLog.objects.all().order_by('-timestamp')[:5000]
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=[
            'timestamp', 'user', 'user_id', 'feature', 'query', 'provider', 'model',
            'status', 'tokens_estimate', 'tokens_input', 'tokens_output',
            'prompt', 'response', 'error_message',
        ])
        writer.writeheader()
        for entry in qs:
            writer.writerow({
                'timestamp': entry.timestamp.isoformat(),
                'user': entry.user.username if entry.user else 'System',
                'user_id': entry.user.id if entry.user else '',
                'feature': entry.feature,
                'query': entry.query,
                'provider': entry.provider,
                'model': entry.model,
                'status': entry.status,
                'tokens_estimate': entry.tokens_estimate,
                'tokens_input': entry.tokens_input,
                'tokens_output': entry.tokens_output,
                'prompt': entry.prompt,
                'response': entry.response,
                'error_message': entry.error_message,
            })
        response = HttpResponse(output.getvalue(), content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="ai_usage_audit.csv"'
        return response


# ─── BLOCKED DOMAINS ──────────────────────────────────────────────────────────

class BlockedDomainListView(APIView):
    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminRole()]

    def get(self, request):
        qs = BlockedDomain.objects.all().order_by('-created_at')
        return Response(BlockedDomainSerializer(qs, many=True).data)

    def post(self, request):
        ser = BlockedDomainSerializer(data=request.data)
        if ser.is_valid():
            obj = ser.save(created_by=request.user)
            _reload_matcher()
            return Response(BlockedDomainSerializer(obj).data, status=201)
        return Response(ser.errors, status=400)


class BlockedDomainDetailView(APIView):
    permission_classes = [IsAdminRole]

    def get_object(self, pk):
        try:
            return BlockedDomain.objects.get(pk=pk)
        except BlockedDomain.DoesNotExist:
            return None

    def patch(self, request, pk):
        obj = self.get_object(pk)
        if not obj:
            return Response({'error': 'Not found'}, status=404)
        ser = BlockedDomainSerializer(obj, data=request.data, partial=True)
        if ser.is_valid():
            ser.save()
            _reload_matcher()
            return Response(ser.data)
        return Response(ser.errors, status=400)

    def delete(self, request, pk):
        obj = self.get_object(pk)
        if not obj:
            return Response({'error': 'Not found'}, status=404)
        obj.delete()
        _reload_matcher()
        return Response(status=204)


class BlockedDomainTestView(APIView):
    def post(self, request):
        from rest_framework.exceptions import ValidationError
        from dns.serializers import _normalize_block_domain
        from dns_proxy.matcher import get_matcher
        try:
            domain = _normalize_block_domain(str(request.data.get('domain') or ''))
        except (ValidationError, ValueError):
            return Response({'error': 'Enter a domain name, for example ads.example.com.'}, status=400)
        result, rule = get_matcher().explain(domain)
        return Response({'domain': domain, 'result': result, 'rule': rule})


# ─── PATTERNS ─────────────────────────────────────────────────────────────────

class PatternListView(APIView):
    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminRole()]

    def get(self, request):
        return Response(PatternSerializer(Pattern.objects.all(), many=True).data)

    def post(self, request):
        ser = PatternSerializer(data=request.data)
        if ser.is_valid():
            obj = ser.save(created_by=request.user)
            _reload_matcher()
            return Response(PatternSerializer(obj).data, status=201)
        return Response(ser.errors, status=400)


class PatternDetailView(APIView):
    permission_classes = [IsAdminRole]

    def get_object(self, pk):
        try:
            return Pattern.objects.get(pk=pk)
        except Pattern.DoesNotExist:
            return None

    def patch(self, request, pk):
        obj = self.get_object(pk)
        if not obj:
            return Response({'error': 'Not found'}, status=404)
        ser = PatternSerializer(obj, data=request.data, partial=True)
        if ser.is_valid():
            ser.save()
            _reload_matcher()
            return Response(ser.data)
        return Response(ser.errors, status=400)

    def delete(self, request, pk):
        obj = self.get_object(pk)
        if not obj:
            return Response({'error': 'Not found'}, status=404)
        obj.delete()
        _reload_matcher()
        return Response(status=204)


class PatternTestView(APIView):
    def post(self, request):
        domain = request.data.get('domain', '').strip()
        if not domain:
            return Response({'error': 'domain required'}, status=400)
        from dns_proxy.matcher import get_matcher
        matcher = get_matcher()
        result = matcher.match_pattern(domain)
        if result:
            return Response({'matched': True, 'pattern_id': result[0], 'name': result[1]})
        return Response({'matched': False})


# ─── ALLOWLIST ────────────────────────────────────────────────────────────────

class AllowlistView(APIView):
    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminRole()]

    def get(self, request):
        return Response(AllowedDomainSerializer(AllowedDomain.objects.all(), many=True).data)

    def post(self, request):
        ser = AllowedDomainSerializer(data=request.data)
        if ser.is_valid():
            obj = ser.save(created_by=request.user)
            _reload_matcher()
            return Response(AllowedDomainSerializer(obj).data, status=201)
        return Response(ser.errors, status=400)


class AllowlistDetailView(APIView):
    permission_classes = [IsAdminRole]

    def delete(self, request, pk):
        try:
            AllowedDomain.objects.get(pk=pk).delete()
            _reload_matcher()
            return Response(status=204)
        except AllowedDomain.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)


class TemporaryAllowView(APIView):
    """Active "Proceed anyway" exceptions created from the block page."""
    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminRole()]

    def get(self, request):
        from blocks.models import TemporaryAllow
        rows = TemporaryAllow.objects.filter(expires_at__gt=dj_timezone.now()).values(
            'id', 'client_ip', 'domain', 'created_at', 'expires_at', 'reason')
        return Response(list(rows))


class TemporaryAllowDetailView(APIView):
    permission_classes = [IsAdminRole]

    def delete(self, request, pk):
        from blocks.models import TemporaryAllow
        deleted, _ = TemporaryAllow.objects.filter(pk=pk).delete()
        if not deleted:
            return Response({'error': 'Not found'}, status=404)
        # The proxy re-reads temporary allows every few seconds (their answers
        # are never cached), so nothing else needs reloading.
        return Response(status=204)


# ─── ADLISTS ──────────────────────────────────────────────────────────────────

class AdlistView(APIView):
    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminRole()]

    def get(self, request):
        from dns.models import SystemSetting
        uc = SystemSetting.objects.filter(key='gravity_unique_count').first()
        return Response({
            'lists': AdlistSerializer(Adlist.objects.all(), many=True).data,
            'uniqueCount': int(uc.value) if uc else 0
        })

    def post(self, request):
        ser = AdlistSerializer(data=request.data)
        if ser.is_valid():
            obj = ser.save(created_by=request.user)
            return Response(AdlistSerializer(obj).data, status=201)
        return Response(ser.errors, status=400)


class AdlistDetailView(APIView):
    permission_classes = [IsAdminRole]

    def get_object(self, pk):
        try:
            return Adlist.objects.get(pk=pk)
        except Adlist.DoesNotExist:
            return None

    def patch(self, request, pk):
        obj = self.get_object(pk)
        if not obj:
            return Response({'error': 'Not found'}, status=404)
        ser = AdlistSerializer(obj, data=request.data, partial=True)
        if ser.is_valid():
            ser.save()
            return Response(ser.data)
        return Response(ser.errors, status=400)

    def delete(self, request, pk):
        obj = self.get_object(pk)
        if not obj:
            return Response({'error': 'Not found'}, status=404)
        obj.delete()
        return Response(status=204)


class GravityUpdateView(APIView):
    permission_classes = [IsAdminRole]

    def post(self, request):
        from gravity.updater import run_gravity_update
        from asgiref.sync import async_to_sync
        import threading

        def run():
            asyncio.run(run_gravity_update())

        threading.Thread(target=run, daemon=True).start()
        return Response({'ok': True, 'message': 'Gravity update started. Watch WebSocket /ws/gravity for progress.'})


# ─── SAFESEARCH ───────────────────────────────────────────────────────────────

class SafeSearchView(APIView):
    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminRole()]

    def get(self, request):
        return Response(SafeSearchSerializer(SafeSearch.objects.all(), many=True).data)

    def post(self, request):
        engine = request.data.get('engine')
        obj, _ = SafeSearch.objects.get_or_create(engine=engine)
        ser = SafeSearchSerializer(obj, data=request.data, partial=True)
        if ser.is_valid():
            ser.save()
            return Response(ser.data)
        return Response(ser.errors, status=400)


# ─── LOCAL DNS (A/AAAA + CNAME) ───────────────────────────────────────────────

class LocalDnsRecordListView(APIView):
    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminRole()]

    def get(self, request):
        return Response(LocalDnsRecordSerializer(LocalDnsRecord.objects.all(), many=True).data)

    def post(self, request):
        ser = LocalDnsRecordSerializer(data=request.data)
        if ser.is_valid():
            domain = ser.validated_data['domain']
            if LocalCnameRecord.objects.filter(domain=domain).exists():
                return Response(
                    {'domain': ['A CNAME already exists for this domain. Remove it first.']},
                    status=400,
                )
            obj, _ = LocalDnsRecord.objects.update_or_create(
                domain=domain,
                defaults={k: v for k, v in ser.validated_data.items() if k != 'domain'},
            )
            _reload_matcher()
            return Response(LocalDnsRecordSerializer(obj).data, status=201)
        return Response(ser.errors, status=400)


class LocalDnsRecordDetailView(APIView):
    permission_classes = [IsAdminRole]

    def patch(self, request, pk):
        try:
            obj = LocalDnsRecord.objects.get(pk=pk)
        except LocalDnsRecord.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)
        ser = LocalDnsRecordSerializer(obj, data=request.data, partial=True)
        if ser.is_valid():
            domain = ser.validated_data.get('domain', obj.domain)
            if LocalCnameRecord.objects.filter(domain=domain).exclude(pk=obj.pk).exists():
                return Response(
                    {'domain': ['A CNAME already exists for this domain.']},
                    status=400,
                )
            ser.save()
            _reload_matcher()
            return Response(ser.data)
        return Response(ser.errors, status=400)

    def delete(self, request, pk):
        try:
            obj = LocalDnsRecord.objects.get(pk=pk)
        except LocalDnsRecord.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)
        obj.delete()
        _reload_matcher()
        return Response(status=204)


class LocalCnameRecordListView(APIView):
    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminRole()]

    def get(self, request):
        return Response(LocalCnameRecordSerializer(LocalCnameRecord.objects.all(), many=True).data)

    def post(self, request):
        ser = LocalCnameRecordSerializer(data=request.data)
        if ser.is_valid():
            domain = ser.validated_data['domain']
            if LocalDnsRecord.objects.filter(domain=domain).exists():
                return Response(
                    {'domain': ['An A/AAAA record already exists for this domain. Remove it first.']},
                    status=400,
                )
            obj, _ = LocalCnameRecord.objects.update_or_create(
                domain=domain,
                defaults={k: v for k, v in ser.validated_data.items() if k != 'domain'},
            )
            _reload_matcher()
            return Response(LocalCnameRecordSerializer(obj).data, status=201)
        return Response(ser.errors, status=400)


class LocalCnameRecordDetailView(APIView):
    permission_classes = [IsAdminRole]

    def patch(self, request, pk):
        try:
            obj = LocalCnameRecord.objects.get(pk=pk)
        except LocalCnameRecord.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)
        ser = LocalCnameRecordSerializer(obj, data=request.data, partial=True)
        if ser.is_valid():
            domain = ser.validated_data.get('domain', obj.domain)
            if LocalDnsRecord.objects.filter(domain=domain).exclude(pk=obj.pk).exists():
                return Response(
                    {'domain': ['An A/AAAA record already exists for this domain.']},
                    status=400,
                )
            ser.save()
            _reload_matcher()
            return Response(ser.data)
        return Response(ser.errors, status=400)

    def delete(self, request, pk):
        try:
            obj = LocalCnameRecord.objects.get(pk=pk)
        except LocalCnameRecord.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)
        obj.delete()
        _reload_matcher()
        return Response(status=204)


# ─── CLIENTS ──────────────────────────────────────────────────────────────────

class ClientView(APIView):
    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminRole()]

    def get(self, request):
        return Response(ClientSerializer(Client.objects.all(), many=True).data)

    def post(self, request):
        ser = ClientSerializer(data=request.data)
        if ser.is_valid():
            obj, _ = Client.objects.update_or_create(
                ip=ser.validated_data['ip'],
                defaults={k: v for k, v in ser.validated_data.items() if k != 'ip'}
            )
            return Response(ClientSerializer(obj).data, status=201)
        return Response(ser.errors, status=400)


_QUARANTINE_NAME_RE = re.compile(
    r'^\s*\[(?:AI-)?QUARANTINED\]\s*',
    re.IGNORECASE,
)


def _strip_quarantine_name(name: str, ip: str = '') -> str:
    cleaned = _QUARANTINE_NAME_RE.sub('', name or '').strip()
    if cleaned == ip:
        return ''
    return cleaned


def _release_client_quarantine(client):
    """Clear AI quarantine label, full DNS block, and Quarantine group membership."""
    fields = []
    new_name = _strip_quarantine_name(client.name, client.ip)
    if new_name != (client.name or ''):
        client.name = new_name
        fields.append('name')
    if client.is_blocked:
        client.is_blocked = False
        fields.append('is_blocked')
    if client.group_id and client.group and (client.group.name or '').lower() == 'quarantine':
        client.group = None
        fields.append('group')
    if fields:
        client.save(update_fields=fields)
    return client


class ClientDetailView(APIView):
    permission_classes = [IsAdminRole]

    def patch(self, request, pk):
        try:
            obj = Client.objects.get(pk=pk)
        except Client.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)

        release = request.data.get('release_quarantine') in (True, 'true', '1', 1)
        if release:
            _release_client_quarantine(obj)
            obj.refresh_from_db()
            return Response(ClientSerializer(obj).data)

        ser = ClientSerializer(obj, data=request.data, partial=True)
        if not ser.is_valid():
            return Response(ser.errors, status=400)
        obj = ser.save()
        # Bypass and full-block are mutually exclusive
        if obj.shield_bypass and obj.is_blocked:
            if 'shield_bypass' in request.data and request.data.get('shield_bypass') in (True, 'true', '1', 1):
                obj.is_blocked = False
            else:
                obj.shield_bypass = False
            obj.save(update_fields=['is_blocked', 'shield_bypass'])
        # Unblocking also clears quarantine label so the UI updates
        if 'is_blocked' in request.data and not obj.is_blocked:
            _release_client_quarantine(obj)
            obj.refresh_from_db()
        return Response(ClientSerializer(obj).data)

# ─── SETTINGS ─────────────────────────────────────────────────────────────────

class SettingsView(APIView):
    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminRole()]

    def get(self, request):
        from dns.ai_service import public_settings
        return Response(public_settings())

    def patch(self, request):
        from dns.dns_settings import problem
        saved = dict(SystemSetting.objects.values_list('key', 'value'))
        # Only changed values: a page that sends everything must not fail on an old one.
        errors = {k: why for k, v in request.data.items()
                  if str(v) != saved.get(k) and (why := problem(k, str(v)))}
        if errors:
            return Response({'errors': errors}, status=400)
        for key, value in request.data.items():
            if key in ('ai_has_key', 'ai_fallback_has_key'):
                continue  # read-only flags, echoed back by pages that save every setting
            SystemSetting.objects.update_or_create(key=key, defaults={'value': str(value)})
        _reload_matcher()
        return Response({'ok': True})


# ─── BLOCK GROUPS ─────────────────────────────────────────────────────────────

class BlockGroupListView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        return Response(BlockGroupSerializer(BlockGroup.objects.all(), many=True).data)

    def post(self, request):
        ser = BlockGroupSerializer(data=request.data)
        if ser.is_valid():
            obj = ser.save()
            return Response(BlockGroupSerializer(obj).data, status=201)
        return Response(ser.errors, status=400)


class BlockGroupDetailView(APIView):
    permission_classes = [IsAdminRole]

    def delete(self, request, pk):
        try:
            BlockGroup.objects.get(pk=pk).delete()
            return Response(status=204)
        except BlockGroup.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)


# ─── APP FIREWALL ─────────────────────────────────────────────────────────────

class AppCategoryListView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        return Response(AppCategorySerializer(AppCategory.objects.all(), many=True).data)

    def post(self, request):
        ser = AppCategorySerializer(data=request.data)
        if ser.is_valid():
            obj = ser.save()
            return Response(AppCategorySerializer(obj).data, status=201)
        return Response(ser.errors, status=400)


class AppCategoryDetailView(APIView):
    permission_classes = [IsAdminRole]

    def delete(self, request, pk):
        try:
            category = AppCategory.objects.get(pk=pk)
            category.delete()
            return Response(status=204)
        except AppCategory.DoesNotExist:
            return Response(status=404)


class AppControlView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        group_id = request.query_params.get('group')
        qs = AppControl.objects.all()
        if group_id:
            qs = qs.filter(group_id=group_id)
        return Response(AppControlSerializer(qs, many=True).data)

    def post(self, request):
        ser = AppControlSerializer(data=request.data)
        if ser.is_valid():
            # Check for existing record to toggle
            obj, _ = AppControl.objects.update_or_create(
                category=ser.validated_data['category'],
                group=ser.validated_data['group'],
                defaults={'enabled': ser.validated_data['enabled']}
            )
            _reload_matcher()
            return Response(AppControlSerializer(obj).data)
        return Response(ser.errors, status=400)


# ─── SMART AI ─────────────────────────────────────────────────────────────────

class AIGenerateAppView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        app_name = request.query_params.get('name')
        if not app_name:
            return Response({'error': 'name parameter required'}, status=400)
            
        from dns.ai_service import generate_app_domains
        try:
            domains = generate_app_domains(app_name, user=request.user)
            return Response({'domains': domains})
        except Exception as e:
            return Response({'error': str(e)}, status=500)


class AIExplainView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        domain = request.query_params.get('domain')
        if not domain:
            return Response({'error': 'domain parameter required'}, status=400)

        from dns.domain_trust import (
            get_domain_trust, upsert_domain_trust, parse_label_from_text,
            normalize_domain,
        )
        from dns.ai_service import ask_ai, parse_json

        domain = normalize_domain(domain)
        existing = get_domain_trust(domain)
        # Skip re-asking AI for high-trust domains unless ?refresh=1
        refresh = request.query_params.get('refresh') in ('1', 'true', 'yes')
        if existing and existing.get('is_high_trust') and not refresh:
            return Response({
                'explanation': existing.get('reason') or f"Cached as {existing['label']} (trust {existing['trust_score']}).",
                'trust': existing,
                'cached': True,
            })

        system_prompt = (
            "You are a network security analyst. Explain what this domain is used for concisely. "
            "Return ONLY raw JSON (no markdown) with keys: "
            "explanation (string), trust_score (0-100, 100=very safe/benign), "
            "label (one of: safe, tracking, malicious, unknown)."
        )
        user_prompt = f'Domain: {domain}'

        try:
            raw = ask_ai(system_prompt, user_prompt, user=request.user, feature='domain_explain', query=domain)
            explanation = raw
            trust_score = None
            label = 'unknown'
            try:
                data = parse_json(raw)
                explanation = data.get('explanation') or raw
                trust_score = data.get('trust_score')
                label = data.get('label') or 'unknown'
            except Exception:
                label, trust_score = parse_label_from_text(raw)

            trust = upsert_domain_trust(
                domain,
                50 if trust_score is None else trust_score,
                label=label,
                reason=explanation,
                source='domain_explain',
            )
            return Response({
                'explanation': explanation,
                'trust': trust,
                'cached': False,
            })
        except Exception as e:
            return Response({'error': str(e)}, status=500)


class DomainCategoryListView(APIView):
    """List / clear the AI Report domain→category lookup table."""
    permission_classes = [IsAdminRole]

    def get(self, request):
        qs = DomainCategory.objects.all().order_by('domain')
        try:
            limit = min(max(int(request.query_params.get('limit', 500)), 1), 5000)
        except (TypeError, ValueError):
            limit = 500
        return Response({
            'count': DomainCategory.objects.count(),
            'items': DomainCategorySerializer(qs[:limit], many=True).data,
        })

    def delete(self, request):
        deleted, _ = DomainCategory.objects.all().delete()
        return Response({'ok': True, 'deleted': deleted})


class AIReportView(APIView):
    """
    Date-range browsing report:
    unique DNS domains → local category cache → AI for unknowns only.
    """
    permission_classes = [IsAdminRole]

    # Cap report size; only uncached domains are sent to Claude (BATCH_SIZE each call).
    MAX_DOMAINS = 120
    BATCH_SIZE = 40
    BATCH_PAUSE_SEC = 45

    def post(self, request):
        stream = bool(request.data.get('stream'))
        if not stream:
            status_code, payload = self._execute_report(request)
            return Response(payload, status=status_code)

        import queue
        import threading
        from dns.ai_progress import set_progress_callback, clear_progress_callback

        # Snapshot request data on this thread (request is not thread-safe).
        data = {
            'from': (request.data.get('from') or request.data.get('start') or ''),
            'to': (request.data.get('to') or request.data.get('end') or ''),
            'client_ip': (request.data.get('client_ip') or request.data.get('client') or ''),
        }
        user = request.user

        q = queue.Queue()

        def emit(msg):
            q.put({'type': 'status', 'message': str(msg)})

        def worker():
            from django.db import close_old_connections
            close_old_connections()
            try:
                set_progress_callback(emit)
                emit('Starting AI report…')
                # Fake request-like object for _execute_report
                class _Req:
                    pass
                req = _Req()
                req.data = data
                req.user = user
                status_code, payload = self._execute_report(req, on_status=emit)
                if status_code >= 400 and payload.get('error') and not payload.get('items'):
                    q.put({'type': 'error', 'error': payload.get('error'), 'data': payload})
                else:
                    q.put({'type': 'result', 'data': payload})
            except Exception as exc:
                q.put({'type': 'error', 'error': str(exc)})
            finally:
                clear_progress_callback()
                close_old_connections()
                q.put(None)

        threading.Thread(target=worker, daemon=True).start()

        def event_stream():
            while True:
                item = q.get()
                if item is None:
                    break
                yield json.dumps(item) + '\n'

        response = StreamingHttpResponse(event_stream(), content_type='application/x-ndjson')
        response['Cache-Control'] = 'no-cache'
        response['X-Accel-Buffering'] = 'no'
        return response

    def _execute_report(self, request, on_status=None):
        from dns.domain_trust import dedupe_domains, normalize_domain
        from dns.domain_category import CATEGORIES, classify
        from django.db.models import F

        def emit(msg):
            if on_status:
                try:
                    on_status(str(msg))
                except Exception:
                    pass

        emit('Fetching DNS query log…')
        start_raw = (request.data.get('from') or request.data.get('start') or '').strip()
        end_raw = (request.data.get('to') or request.data.get('end') or '').strip()
        client_ip = (request.data.get('client_ip') or request.data.get('client') or '').strip()

        if not start_raw or not end_raw:
            return 400, {'error': 'from and to date range are required (YYYY-MM-DD or ISO datetime).'}

        start_dt = self._parse_bound(start_raw, end_of_day=False)
        end_dt = self._parse_bound(end_raw, end_of_day=True)
        if not start_dt or not end_dt:
            return 400, {'error': 'Invalid date range. Use YYYY-MM-DD or ISO datetime.'}
        if start_dt > end_dt:
            return 400, {'error': 'from must be before to.'}
        now = dj_timezone.now()
        if end_dt > now:
            end_dt = now
        if start_dt > now:
            return 400, {'error': 'from cannot be in the future.'}

        qs = QueryLog.objects.filter(timestamp__gte=start_dt, timestamp__lte=end_dt)
        if client_ip:
            qs = qs.filter(client_ip=client_ip)

        # Per domain + client so we can list every visitor
        rows = (
            qs.values('domain', 'client_ip')
            .annotate(hits=Count('id'), last_seen=Max('timestamp'))
            .order_by('-hits')
        )
        hit_map = {}
        last_seen_map = {}
        clients_map = {}  # domain -> {ip: hits}
        for row in rows:
            d = normalize_domain(row['domain'])
            if not d:
                continue
            hits = int(row['hits'] or 0)
            hit_map[d] = hit_map.get(d, 0) + hits
            prev = last_seen_map.get(d)
            if not prev or (row['last_seen'] and row['last_seen'] > prev):
                last_seen_map[d] = row['last_seen']
            ip = (row.get('client_ip') or '').strip()
            if ip:
                bucket = clients_map.setdefault(d, {})
                bucket[ip] = bucket.get(ip, 0) + hits

        domains = dedupe_domains(sorted(hit_map.keys(), key=lambda d: (-hit_map[d], d)))
        total_unique = len(domains)
        if not domains:
            return 200, {
                'summary': 'No DNS queries found in this date range.',
                'from': start_dt.isoformat(),
                'to': end_dt.isoformat(),
                'domains_found': 0,
                'domains_analyzed': 0,
                'categories': [],
                'items': [],
            }

        domains = domains[: self.MAX_DOMAINS]
        emit(f'Found {total_unique} unique domains (analyzing top {len(domains)})…')

        # Resolve friendly client names for IPs that appear in this report
        all_visitor_ips = set()
        for d in domains:
            all_visitor_ips.update(clients_map.get(d, {}).keys())
        name_by_ip = {}
        if all_visitor_ips:
            for c in Client.objects.filter(ip__in=list(all_visitor_ips)):
                label = (c.nickname or c.name or c.hostname or '').strip()
                # Strip quarantine prefix for display cleanliness
                if label.upper().startswith('[QUARANTINED]') or label.upper().startswith('[AI-QUARANTINED]'):
                    label = label.split(']', 1)[-1].strip()
                name_by_ip[c.ip] = label or c.ip

        def _clients_for(domain_name):
            visitors = clients_map.get(domain_name) or {}
            out = []
            for ip, hits in sorted(visitors.items(), key=lambda kv: (-kv[1], kv[0])):
                out.append({
                    'ip': ip,
                    'name': name_by_ip.get(ip) or ip,
                    'hits': hits,
                })
            return out

        items = []
        summary_bits = []
        errors = []

        emit('Checking category cache…')
        # Reuse cached categories — only send unknowns to Claude (saves tokens).
        cached_rows = {
            row.domain: row
            for row in DomainCategory.objects.filter(domain__in=domains)
        }
        from_cache = []
        unknown = []
        for d in domains:
            row = cached_rows.get(d)
            if row and row.category:
                from_cache.append({
                    'domain': d,
                    'url': row.url or f'https://{d}',
                    'site_name': row.site_name or d,
                    'category': row.category,
                    'confidence': row.confidence or 'medium',
                    'source': 'cache',
                })
            else:
                unknown.append(d)

        emit(f'Cache hits: {len(from_cache)} · need AI: {len(unknown)}')
        if from_cache:
            DomainCategory.objects.filter(domain__in=[i['domain'] for i in from_cache]).update(
                hit_count=F('hit_count') + 1
            )
            items.extend(from_cache)

        ai_new = 0
        if unknown:
            batches = list(range(0, len(unknown), self.BATCH_SIZE))
            for bi, i in enumerate(batches):
                if bi > 0:
                    emit(f'Pausing {self.BATCH_PAUSE_SEC}s before next AI batch…')
                    time.sleep(self.BATCH_PAUSE_SEC)
                batch = unknown[i:i + self.BATCH_SIZE]
                try:
                    emit(f'Classifying with AI — batch {bi + 1}/{len(batches)} ({len(batch)} domains)…')
                    batch_items, batch_summary = classify(batch, user=request.user)
                    items.extend(batch_items)
                    ai_new += len(batch_items)
                    if batch_summary:
                        summary_bits.append(batch_summary)
                    emit(f'Batch {bi + 1}/{len(batches)} done — {ai_new} newly classified')
                except Exception as e:
                    err = str(e).strip()
                    if err and err not in errors:
                        errors.append(err)
                    emit(f'AI batch failed: {err[:120]}')
                    if 'rate limited' in err.lower() or 'All Claude browser accounts failed' in err:
                        break
        elif from_cache:
            emit('All domains served from category cache — skipping Claude')

        emit('Building report…')
        # Merge hit counts / last_seen / clients; fill gaps AI skipped
        by_domain = {}
        for item in items:
            d = normalize_domain(item.get('domain') or '')
            if not d:
                continue
            item['domain'] = d
            item['url'] = item.get('url') or f'https://{d}'
            item['site_name'] = item.get('site_name') or d
            cat = (item.get('category') or 'other').strip().lower()
            if cat not in CATEGORIES:
                cat = 'other'
            item['category'] = cat
            item['hits'] = hit_map.get(d, 0)
            ls = last_seen_map.get(d)
            item['last_seen'] = ls.isoformat() if ls else None
            item['clients'] = _clients_for(d)
            by_domain[d] = item

        for d in domains:
            if d not in by_domain:
                by_domain[d] = {
                    'domain': d,
                    'url': f'https://{d}',
                    'site_name': d,
                    'category': 'other',
                    'confidence': 'low',
                    'hits': hit_map.get(d, 0),
                    'last_seen': last_seen_map[d].isoformat() if last_seen_map.get(d) else None,
                    'clients': _clients_for(d),
                    'source': 'fallback',
                }

        items = sorted(by_domain.values(), key=lambda x: (-(x.get('hits') or 0), x.get('domain') or ''))
        cat_counts = {}
        for item in items:
            cat_counts[item['category']] = cat_counts.get(item['category'], 0) + 1
        categories = [
            {'name': name, 'count': cat_counts[name]}
            for name in sorted(cat_counts.keys(), key=lambda n: (-cat_counts[n], n))
        ]

        cache_hits = len(from_cache)
        summary = ' '.join(summary_bits).strip()
        if not summary:
            top = ', '.join(f"{c['name']} ({c['count']})" for c in categories[:5])
            summary = f'Categorized {len(items)} unique domains. Top categories: {top}.'
        summary = (
            f'{summary} '
            f'(cache hits: {cache_hits}, AI classified: {ai_new}, unknown sent: {len(unknown)}).'
        ).strip()

        payload = {
            'summary': summary,
            'from': start_dt.isoformat(),
            'to': end_dt.isoformat(),
            'client_ip': client_ip or None,
            'domains_found': total_unique,
            'domains_analyzed': len(items),
            'truncated': total_unique > len(items),
            'cache_hits': cache_hits,
            'ai_classified': ai_new,
            'unknown_sent': len(unknown),
            'category_cache_size': DomainCategory.objects.count(),
            'categories': categories,
            'items': items,
        }
        if errors and not items:
            return 500, {'error': errors[0], **payload}
        if errors:
            payload['warnings'] = errors

        # Persist for later reopen / clear from the AI Report page
        if items:
            emit('Saving report…')
            cached = AIReportCache.objects.create(
                range_from=start_dt,
                range_to=end_dt,
                client_ip=client_ip or None,
                summary=summary[:4000],
                domains_found=total_unique,
                domains_analyzed=len(items),
                payload=payload,
                created_by=request.user if getattr(request.user, 'is_authenticated', False) else None,
            )
            payload['id'] = cached.id
            payload['cached'] = True
            payload['created_at'] = cached.created_at.isoformat()
        emit('Done')
        return 200, payload


    @staticmethod
    def _parse_bound(value: str, *, end_of_day: bool):
        raw = (value or '').strip()
        if not raw:
            return None
        try:
            if len(raw) == 10 and raw[4] == '-' and raw[7] == '-':
                dt = datetime.strptime(raw, '%Y-%m-%d')
                if end_of_day:
                    dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
                return dj_timezone.make_aware(dt) if dj_timezone.is_naive(dt) else dt
            dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
            if dj_timezone.is_naive(dt):
                dt = dj_timezone.make_aware(dt)
            return dt
        except Exception:
            return None


class AIReportCacheListView(APIView):
    """List / clear saved AI reports."""
    permission_classes = [IsAdminRole]

    def get(self, request):
        qs = AIReportCache.objects.all()[:100]
        return Response(AIReportCacheListSerializer(qs, many=True).data)

    def delete(self, request):
        deleted, _ = AIReportCache.objects.all().delete()
        return Response({'ok': True, 'deleted': deleted})


class AIReportCacheDetailView(APIView):
    """Load or delete one saved AI report."""
    permission_classes = [IsAdminRole]

    def get_object(self, pk):
        try:
            return AIReportCache.objects.get(pk=pk)
        except AIReportCache.DoesNotExist:
            return None

    def get(self, request, pk):
        obj = self.get_object(pk)
        if not obj:
            return Response({'error': 'Not found'}, status=404)
        payload = dict(obj.payload or {})
        payload['id'] = obj.id
        payload['cached'] = True
        payload['created_at'] = obj.created_at.isoformat() if obj.created_at else None
        payload.setdefault('summary', obj.summary)
        payload.setdefault('from', obj.range_from.isoformat() if obj.range_from else None)
        payload.setdefault('to', obj.range_to.isoformat() if obj.range_to else None)
        payload.setdefault('client_ip', obj.client_ip)
        payload.setdefault('domains_found', obj.domains_found)
        payload.setdefault('domains_analyzed', obj.domains_analyzed)
        return Response(payload)

    def delete(self, request, pk):
        obj = self.get_object(pk)
        if not obj:
            return Response({'error': 'Not found'}, status=404)
        obj.delete()
        return Response(status=204)


class ClaudeBrowserAccountListView(APIView):
    """CRUD list for Claude.ai browser-wrapper accounts (sessionKey + org_id)."""
    permission_classes = [IsAdminRole]

    def get(self, request):
        from dns.ai_service import get_claude_browser_accounts, public_claude_account
        accounts = get_claude_browser_accounts()
        return Response([public_claude_account(a) for a in accounts])

    def post(self, request):
        from dns.ai_service import public_claude_account, upsert_claude_account
        try:
            account = upsert_claude_account(request.data)
            return Response(public_claude_account(account), status=201)
        except ValueError as e:
            return Response({'error': str(e)}, status=400)


class ClaudeBrowserAccountDetailView(APIView):
    permission_classes = [IsAdminRole]

    def patch(self, request, account_id):
        from dns.ai_service import get_claude_browser_accounts, public_claude_account, upsert_claude_account
        data = dict(request.data)
        # Keep existing session_key if client sent blank (masked edit)
        if not (data.get('session_key') or '').strip():
            existing = next((a for a in get_claude_browser_accounts() if a.get('id') == account_id), None)
            if existing:
                data['session_key'] = existing.get('session_key', '')
        try:
            account = upsert_claude_account(data, account_id=account_id)
            return Response(public_claude_account(account))
        except ValueError as e:
            return Response({'error': str(e)}, status=400)

    def delete(self, request, account_id):
        from dns.ai_service import delete_claude_account
        try:
            delete_claude_account(account_id)
            return Response(status=204)
        except ValueError as e:
            return Response({'error': str(e)}, status=404)


class ClaudeBrowserAccountTestView(APIView):
    """Validate sessionKey + org_id for one Claude browser account."""
    permission_classes = [IsAdminRole]

    def post(self, request, account_id):
        from dns.ai_service import test_claude_account
        try:
            result = test_claude_account(account_id)
            return Response(result)
        except ValueError as e:
            msg = str(e)
            status = 404 if msg == 'Account not found.' else 400
            return Response({'ok': False, 'error': msg}, status=status)


# ─── NETWORK / IPTABLES ───────────────────────────────────────────────────────

IPTABLES_RULES = {
    'redirect_dns': [
        'iptables', '-t', 'nat', '-A', 'PREROUTING',
        '-p', 'udp', '--dport', '53', '-j', 'REDIRECT', '--to-port', '53'
    ],
    'block_dot': [
        'iptables', '-A', 'FORWARD', '-p', 'tcp', '--dport', '853', '-j', 'DROP'
    ],
    'block_doh_google': [
        'iptables', '-A', 'OUTPUT', '-d', '8.8.8.8', '-p', 'tcp', '--dport', '443', '-j', 'DROP'
    ],
}


def _iptables_swap_flag(rule_argv, new_flag):
    """Convert an -A append rule into -C (check) or -D (delete)."""
    cmd = list(rule_argv)
    try:
        idx = cmd.index('-A')
        cmd[idx] = new_flag
    except ValueError:
        pass
    return cmd


def _iptables_check_cmd(rule_argv):
    return _iptables_swap_flag(rule_argv, '-C')


def _iptables_delete_cmd(rule_argv):
    return _iptables_swap_flag(rule_argv, '-D')


def _iptables_active_map():
    """Return {rule_id: bool} for each managed rule currently present in the kernel."""
    active = {}
    for key, rule in IPTABLES_RULES.items():
        try:
            res = subprocess.run(
                ['sudo'] + _iptables_check_cmd(rule),
                capture_output=True, text=True, timeout=5,
            )
            active[key] = res.returncode == 0
        except Exception:
            active[key] = False
    return active


class NetworkIPTablesView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        try:
            # Listing requires root on nf_tables backends
            filter_tbl = subprocess.run(
                ['sudo', 'iptables', '-L', '-n', '-v'],
                capture_output=True, text=True, timeout=5,
            )
            nat_tbl = subprocess.run(
                ['sudo', 'iptables', '-t', 'nat', '-L', '-n', '-v'],
                capture_output=True, text=True, timeout=5,
            )
            parts = []
            if filter_tbl.stdout:
                parts.append('=== filter ===\n' + filter_tbl.stdout.rstrip())
            if nat_tbl.stdout:
                parts.append('=== nat ===\n' + nat_tbl.stdout.rstrip())
            err = (filter_tbl.stderr or nat_tbl.stderr or '').strip()
            ok = filter_tbl.returncode == 0 and nat_tbl.returncode == 0
            return Response({
                'ok': ok,
                'rules': '\n\n'.join(parts) if parts else '',
                'error': err if not ok else '',
                'active': _iptables_active_map(),
            })
        except Exception as exc:
            return Response({'ok': False, 'error': str(exc), 'active': {}}, status=500)


class NetworkIPTablesApplyView(APIView):
    permission_classes = [IsAdminRole]

    def post(self, request):
        rule_key = request.data.get('rule')
        rule = IPTABLES_RULES.get(rule_key)
        if not rule:
            return Response({'error': 'Unknown rule'}, status=400)
        try:
            # Skip duplicate inserts when the rule is already present
            check = subprocess.run(
                ['sudo'] + _iptables_check_cmd(rule),
                capture_output=True, text=True, timeout=5,
            )
            if check.returncode == 0:
                return Response({
                    'ok': True,
                    'output': 'Rule already active.',
                    'error': '',
                    'active': _iptables_active_map(),
                })

            result = subprocess.run(
                ['sudo'] + rule,
                capture_output=True, text=True, timeout=10
            )
            ok = result.returncode == 0
            # iptables often returns empty stdout on success — give the UI a clear message
            output = (result.stdout or '').strip()
            error = (result.stderr or '').strip()
            if ok and not output:
                output = f'Applied: {" ".join(rule)}'
            return Response({
                'ok': ok,
                'output': output,
                'error': error,
                'active': _iptables_active_map(),
            })
        except Exception as exc:
            return Response({'ok': False, 'error': str(exc)}, status=500)


class NetworkIPTablesRemoveView(APIView):
    permission_classes = [IsAdminRole]

    def post(self, request):
        rule_key = request.data.get('rule')
        rule = IPTABLES_RULES.get(rule_key)
        if not rule:
            return Response({'error': 'Unknown rule'}, status=400)
        try:
            check = subprocess.run(
                ['sudo'] + _iptables_check_cmd(rule),
                capture_output=True, text=True, timeout=5,
            )
            if check.returncode != 0:
                return Response({
                    'ok': True,
                    'output': 'Rule already removed.',
                    'error': '',
                    'active': _iptables_active_map(),
                })

            # Delete all matching copies (Apply may have been clicked more than once)
            deleted = 0
            while True:
                result = subprocess.run(
                    ['sudo'] + _iptables_delete_cmd(rule),
                    capture_output=True, text=True, timeout=10,
                )
                if result.returncode != 0:
                    break
                deleted += 1
                if deleted > 50:
                    break

            active = _iptables_active_map()
            still_on = active.get(rule_key, False)
            ok = not still_on
            return Response({
                'ok': ok,
                'output': f'Removed ({deleted} match{"es" if deleted != 1 else ""}).' if ok else 'Failed to remove rule.',
                'error': '' if ok else (result.stderr or '').strip(),
                'active': active,
            })
        except Exception as exc:
            return Response({'ok': False, 'error': str(exc)}, status=500)


class NetworkIPTablesSaveView(APIView):
    permission_classes = [IsAdminRole]

    def post(self, request):
        try:
            result = subprocess.run(
                ['sudo', 'netfilter-persistent', 'save'],
                capture_output=True, text=True, timeout=15
            )
            return Response({'ok': result.returncode == 0, 'output': result.stdout})
        except Exception as exc:
            return Response({'error': str(exc)}, status=500)


class TorStatusView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        from dns import tor_manager
        status = tor_manager.get_status()
        if not status.get('installed'):
            status['install_command'] = tor_manager.get_install_command()
        return Response(status)


class TorToggleView(APIView):
    permission_classes = [IsAdminRole]

    def post(self, request):
        from dns import tor_manager
        enabled = request.data.get('enabled')
        if enabled not in (True, False, 'true', 'false', '1', '0', 1, 0):
            return Response({'error': 'enabled must be true or false'}, status=400)
        want_on = enabled in (True, 'true', '1', 1)
        ok, output = tor_manager.enable_tor() if want_on else tor_manager.disable_tor()
        return Response({
            'ok': ok,
            'output': output,
            'status': tor_manager.get_status(),
        })


# ─── USERS ────────────────────────────────────────────────────────────────────

class UserListView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        users = User.objects.select_related('profile').all()
        return Response(UserSerializer(users, many=True).data)

    def post(self, request):
        ser = UserSerializer(data=request.data)
        if ser.is_valid():
            user = ser.save()
            return Response(UserSerializer(user).data, status=201)
        return Response(ser.errors, status=400)


class UserDetailView(APIView):
    permission_classes = [IsAdminRole]

    def get_object(self, pk):
        try:
            return User.objects.get(pk=pk)
        except User.DoesNotExist:
            return None

    def patch(self, request, pk):
        obj = self.get_object(pk)
        if not obj:
            return Response({'error': 'Not found'}, status=404)
        ser = UserSerializer(obj, data=request.data, partial=True)
        if ser.is_valid():
            user = ser.save()
            return Response(UserSerializer(user).data)
        return Response(ser.errors, status=400)

    def delete(self, request, pk):
        obj = self.get_object(pk)
        if not obj:
            return Response({'error': 'Not found'}, status=404)
        if obj == request.user:
            return Response({'error': 'Cannot delete yourself'}, status=400)
        obj.delete()
        return Response(status=204)


class UserForceLogoutView(APIView):
    permission_classes = [IsAdminRole]

    def post(self, request, pk):
        from django.contrib.sessions.models import Session
        from django.utils import timezone
        try:
            user = User.objects.get(pk=pk)
        except User.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)
        # Delete all unexpired sessions for this user
        for session in Session.objects.filter(expire_date__gte=timezone.now()):
            data = session.get_decoded()
            if data.get('_auth_user_id') == str(user.id):
                session.delete()
        return Response({'ok': True})


# ─── NETWORK DISCOVERY ────────────────────────────────────────────────────────

class NetworkScanView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        from dns.network_scanner import get_scan_status
        return Response(get_scan_status())

    def post(self, request):
        from dns.network_scanner import run_network_scan, get_scan_status
        import threading

        status = get_scan_status()
        if status.get('running'):
            return Response({'ok': True, 'message': 'Scan already running.', **status})

        deep = str(request.data.get('deep', '1')).lower() not in ('0', 'false', 'no')

        def run():
            run_network_scan(deep=deep)

        threading.Thread(target=run, daemon=True).start()
        return Response({'ok': True, 'message': 'Scan started in background.', 'deep': deep})


# ─── SYSTEM STATUS ────────────────────────────────────────────────────────────

class SystemStatusView(APIView):
    """
    Returns rich system health, DNS proxy status, upstream resolver state,
    and client device connection diagnostics.
    """
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        import socket
        from dns.models import QueryLog, SystemSetting
        from django.utils import timezone
        from datetime import timedelta
        from dns.shield import is_shield_active

        # Extract client IP
        from dns.net_utils import get_client_ip
        client_ip = get_client_ip(request)

        # Detect server LAN IP
        server_ip = '127.0.0.1'
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(('8.8.8.8', 80))
            server_ip = s.getsockname()[0]
            s.close()
        except Exception:
            pass

        # Check client query history
        now = timezone.now()
        last_query = QueryLog.objects.filter(client_ip=client_ip).order_by('-timestamp').first()
        queries_1h = QueryLog.objects.filter(
            client_ip=client_ip,
            timestamp__gte=now - timedelta(hours=1)
        ).count()
        queries_24h = QueryLog.objects.filter(
            client_ip=client_ip,
            timestamp__gte=now - timedelta(hours=24)
        ).count()

        # Connected if active in last 2 hours or has recent query
        is_client_connected = queries_1h > 0 or (
            last_query is not None and (now - last_query.timestamp).total_seconds() < 7200
        )

        def check_service(name):
            try:
                r = subprocess.run(['systemctl', 'is-active', name],
                                   capture_output=True, text=True, timeout=2)
                return r.stdout.strip() == 'active'
            except Exception:
                return False

        def check_redis():
            try:
                import redis
                r = redis.Redis()
                r.ping()
                return True
            except Exception:
                return False

        def check_port_53():
            try:
                # Check if port 53 UDP socket is bound/open without sending synthetic DNS queries
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    sock.bind(('127.0.0.1', 53))
                    sock.close()
                    return False
                except OSError:
                    sock.close()
                    return True
            except Exception:
                return True

        proxy_listening = check_port_53()
        unbound_active = check_service('unbound')

        # Total 24h stats
        since_24h = now - timedelta(hours=24)
        total_24h = QueryLog.objects.filter(timestamp__gte=since_24h).count()
        blocked_24h = QueryLog.objects.filter(
            timestamp__gte=since_24h,
            status__in=['blocked_pattern', 'blocked_domain', 'blocked_list', 'blocked_ai', 'blocked_client']
        ).count()

        # Modules operational status & block counts
        from django.db.models import Count, Q
        from django.core.cache import cache as dj_cache
        try:
            # Full-table LIKE scans over QueryLog — cache for 2 minutes.
            db_counts = dj_cache.get('stats:module_db_counts')
            if db_counts is None:
                db_counts = QueryLog.objects.aggregate(
                    cname_total=Count('id', filter=Q(resolved_by__icontains='CNAME Uncloaking') | Q(matched_rule__startswith='CNAME')),
                    canary_total=Count('id', filter=Q(resolved_by__icontains='Canary') | Q(matched_rule__startswith='Canary')),
                    dga_total=Count('id', filter=Q(status='blocked_ai') | Q(resolved_by__icontains='Blocked (AI)')),
                    adblock_total=Count('id', filter=Q(resolved_by__icontains='Adblock') | Q(matched_rule__startswith='Adblock:')),
                    rebinding_total=Count('id', filter=Q(resolved_by__icontains='DNS Rebinding') | Q(matched_rule__icontains='DNS Rebinding')),
                    https_ech_total=Count('id', filter=Q(resolved_by__icontains='ECH Guard') | Q(matched_rule__icontains='ECH Guard')),
                    rate_limit_total=Count('id', filter=Q(resolved_by__icontains='Rate Limit') | Q(matched_rule__icontains='Rate Limit')),
                    disable_ipv6_total=Count('id', filter=Q(resolved_by='Blocked (IPv6 Disabled)')),
                    disable_ipv6_24h=Count('id', filter=Q(resolved_by='Blocked (IPv6 Disabled)', timestamp__gte=since_24h)),
                    cname_24h=Count('id', filter=(Q(resolved_by__icontains='CNAME Uncloaking') | Q(matched_rule__startswith='CNAME')) & Q(timestamp__gte=since_24h)),
                    canary_24h=Count('id', filter=(Q(resolved_by__icontains='Canary') | Q(matched_rule__startswith='Canary')) & Q(timestamp__gte=since_24h)),
                    dga_24h=Count('id', filter=(Q(status='blocked_ai') | Q(resolved_by__icontains='Blocked (AI)')) & Q(timestamp__gte=since_24h)),
                    adblock_24h=Count('id', filter=(Q(resolved_by__icontains='Adblock') | Q(matched_rule__startswith='Adblock:')) & Q(timestamp__gte=since_24h)),
                    rebinding_24h=Count('id', filter=(Q(resolved_by__icontains='DNS Rebinding') | Q(matched_rule__icontains='DNS Rebinding')) & Q(timestamp__gte=since_24h)),
                    https_ech_24h=Count('id', filter=(Q(resolved_by__icontains='ECH Guard') | Q(matched_rule__icontains='ECH Guard')) & Q(timestamp__gte=since_24h)),
                    rate_limit_24h=Count('id', filter=(Q(resolved_by__icontains='Rate Limit') | Q(matched_rule__icontains='Rate Limit')) & Q(timestamp__gte=since_24h)),
                )
                dj_cache.set('stats:module_db_counts', db_counts, 120)
            modules_info = _modules_info(db_counts)
            modules_info['counts']['disable_ipv6'] = {
                'total': db_counts.get('disable_ipv6_total', 0), '24h': db_counts.get('disable_ipv6_24h', 0)}
        except Exception:
            modules_info = {
                'adblock_installed': False,
                'adblock_active': False,
                'adblock_rules_count': 0,
                'tldextract_installed': False,
                'dnspython_installed': True,
                'cname_uncloaking_enabled': True,
                'canary_blocking_enabled': True,
                'dga_protection_enabled': True,
                'adblock_engine_enabled': True,
                'rebinding_protection_enabled': True,
                'https_ech_protection_enabled': True,
                'rate_limiting_enabled': True,
                'counts': {
                    'cname': {'total': 0, '24h': 0},
                    'canary': {'total': 0, '24h': 0},
                    'dga': {'total': 0, '24h': 0},
                    'adblock': {'total': 0, '24h': 0},
                    'rebinding': {'total': 0, '24h': 0},
                    'https_ech': {'total': 0, '24h': 0},
                    'rate_limit': {'total': 0, '24h': 0},
                }
            }

        return Response({
            'proxy_running': proxy_listening,
            'unbound': unbound_active,
            'redis': check_redis(),
            'shield_active': is_shield_active(),
            'server_ip': server_ip,
            'client_ip': client_ip,
            'is_client_connected': is_client_connected,
            'client_queries_1h': queries_1h,
            'client_queries_24h': queries_24h,
            'last_query_time': last_query.timestamp.isoformat() if last_query else None,
            'last_query_domain': last_query.domain if last_query else None,
            'last_query_status': last_query.status if last_query else None,
            'total_queries_24h': total_24h,
            'blocked_queries_24h': blocked_24h,
            'modules_info': modules_info,
        })


def _modules_info(db_counts: dict) -> dict:
    """Module status for the UI without building a matcher in the web process.

    Prefer the live snapshot the DNS proxy publishes (real adblock state and
    in-memory hit counters); fall back to a matcher this process already has,
    and only build one as a last resort.
    """
    from dns_proxy import runtime_stats
    from dns_proxy.matcher import loaded_matcher, get_matcher
    live = runtime_stats.read()
    if live and live.get('modules_info'):
        info = live['modules_info']
        for key, counts in info.get('counts', {}).items():
            counts['total'] = max(counts.get('total', 0), db_counts.get(f'{key}_total', 0))
            counts['24h'] = db_counts.get(f'{key}_24h', 0)
        return info
    return (loaded_matcher() or get_matcher()).get_modules_info(db_counts=db_counts)


class SystemDiagnosticsView(APIView):
    """
    Runs live DNS resolution tests across Proxy port 53, Upstream Unbound, and blocklist matching.
    """
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        import time, socket, dnslib
        from dns.models import SystemSetting

        results = {}

        # 1. Test Proxy port 53 directly
        t0 = time.monotonic()
        try:
            req = dnslib.DNSRecord.question('google.com', 'A')
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(2.0)
            sock.sendto(req.pack(), ('127.0.0.1', 53))
            data, _ = sock.recvfrom(4096)
            sock.close()
            resp = dnslib.DNSRecord.parse(data)
            elapsed = round((time.monotonic() - t0) * 1000, 1)
            answers = [str(rr.rdata) for rr in resp.rr if rr.rtype == dnslib.QTYPE.A]
            results['proxy_test'] = {
                'success': True,
                'latency_ms': elapsed,
                'rcode': dnslib.RCODE.get(resp.header.rcode, str(resp.header.rcode)),
                'answers': answers,
            }
        except Exception as e:
            results['proxy_test'] = {'success': False, 'error': str(e)}

        # 2. Test Blocklist Interception (doubleclick.net)
        t0 = time.monotonic()
        try:
            req = dnslib.DNSRecord.question('doubleclick.net', 'A')
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(2.0)
            sock.sendto(req.pack(), ('127.0.0.1', 53))
            data, _ = sock.recvfrom(4096)
            sock.close()
            resp = dnslib.DNSRecord.parse(data)
            elapsed = round((time.monotonic() - t0) * 1000, 1)
            # Depending on the block mode, a blocked name gets an error or one of our own addresses.
            from dns_proxy.matcher import detect_block_page_ip
            saved = dict(SystemSetting.objects.filter(
                key__in=['block_ip_v4', 'block_page_ip']).values_list('key', 'value'))
            ours = {'0.0.0.0', saved.get('block_ip_v4'), detect_block_page_ip(saved.get('block_page_ip', ''))}
            answers = [str(rr.rdata) for rr in resp.rr if rr.rtype == dnslib.QTYPE.A]
            is_blocked = (resp.header.rcode in (dnslib.RCODE.NXDOMAIN, dnslib.RCODE.REFUSED)
                          or not resp.rr or (bool(answers) and set(answers) <= ours))
            results['block_test'] = {
                'success': is_blocked,
                'domain': 'doubleclick.net',
                'latency_ms': elapsed,
                'status': 'blocked' if is_blocked else 'allowed',
                'rcode': dnslib.RCODE.get(resp.header.rcode, str(resp.header.rcode)),
            }
        except Exception as e:
            results['block_test'] = {'success': False, 'error': str(e)}

        # 3. Test the upstream the proxy was started with
        from django.conf import settings as dj_settings
        up_host, up_port = dj_settings.UPSTREAM_DNS, dj_settings.UPSTREAM_DNS_PORT

        t0 = time.monotonic()
        try:
            req = dnslib.DNSRecord.question('cloudflare.com', 'A')
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(2.5)
            sock.sendto(req.pack(), (up_host, up_port))
            data, _ = sock.recvfrom(4096)
            sock.close()
            resp = dnslib.DNSRecord.parse(data)
            elapsed = round((time.monotonic() - t0) * 1000, 1)
            results['upstream_test'] = {
                'success': True,
                'latency_ms': elapsed,
                'rcode': dnslib.RCODE.get(resp.header.rcode, str(resp.header.rcode)),
                'host': f"{up_host}:{up_port}",
            }
        except Exception as e:
            results['upstream_test'] = {'success': False, 'error': str(e), 'host': f"{up_host}:{up_port}"}

        return Response(results)


class SystemReloadProxyView(APIView):
    permission_classes = [IsAdminRole]

    def post(self, request):
        # Was get_matcher().reload(), which only rebuilt the web process's copy;
        # the real DNS proxy never saw it. Bump the shared token instead.
        _reload_matcher()
        return Response({'ok': True})


class BackupExportView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        from dns.backup_manager import export_config
        include_secrets = str(request.query_params.get('include_secrets', 'false')).lower() in (
            '1', 'true', 'yes',
        )
        payload = export_config(include_secrets=include_secrets)
        date_str = datetime.now(timezone.utc).strftime('%Y%m%d')
        body = json.dumps(payload, indent=2, default=str)
        response = HttpResponse(body, content_type='application/json')
        response['Content-Disposition'] = (
            f'attachment; filename="dns-shield-backup-{date_str}.json"'
        )
        return response


class BackupImportView(APIView):
    permission_classes = [IsAdminRole]

    def post(self, request):
        from dns.backup_manager import BackupError, import_config

        mode = (request.data.get('mode') or 'merge').strip().lower()
        if mode not in ('merge', 'replace'):
            return Response({'error': 'mode must be "merge" or "replace".'}, status=400)

        raw = None
        upload = request.FILES.get('file')
        if upload is not None:
            try:
                raw = upload.read().decode('utf-8')
            except Exception:
                return Response({'error': 'Could not read uploaded file as UTF-8 text.'}, status=400)
        elif request.body:
            # Allow raw JSON body for API clients
            try:
                raw = request.body.decode('utf-8') if isinstance(request.body, (bytes, bytearray)) else request.body
            except Exception:
                raw = None

        if not raw:
            return Response({'error': 'Upload a backup JSON file (field name: file).'}, status=400)

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            return Response({'error': f'Malformed JSON: {exc}'}, status=400)

        try:
            ok, summary = import_config(payload, mode=mode)
        except BackupError as exc:
            return Response({'error': str(exc)}, status=400)
        except Exception as exc:
            return Response({'error': f'Import failed: {exc}'}, status=400)

        # Signal proxy + local DNS to reload in-memory caches
        _reload_matcher()

        created_total = sum(summary.get('created', {}).values())
        updated_total = sum(summary.get('updated', {}).values())
        severity = 'warning' if mode == 'replace' else 'info'
        SystemEvent.objects.create(
            type='config_import',
            severity=severity,
            message=(
                f'Config import ({mode}): {created_total} created, {updated_total} updated'
                + (f', {len(summary.get("errors") or [])} errors' if summary.get('errors') else '')
            ),
            data=summary,
        )

        return Response({
            'ok': ok,
            'mode': mode,
            'summary': summary,
            'proxy_note': (
                'Matcher and local DNS reload has been signaled. '
                'The DNS proxy picks up BlockGroup/rule/local-DNS changes within about a second; '
                'per-client flags (block/bypass/Tor) refresh within ~5 seconds. '
                'No proxy restart is required.'
            ),
        })


class SystemBackupView(APIView):
    """Legacy backup endpoint — prefer /api/backup/export and /api/backup/import."""
    permission_classes = [IsAdminRole]

    def get(self, request):
        from dns.backup_manager import export_config
        include_secrets = str(request.query_params.get('include_secrets', 'false')).lower() in (
            '1', 'true', 'yes',
        )
        payload = export_config(include_secrets=include_secrets)
        date_str = datetime.now(timezone.utc).strftime('%Y%m%d')
        body = json.dumps(payload, indent=2, default=str)
        response = HttpResponse(body, content_type='application/json')
        response['Content-Disposition'] = (
            f'attachment; filename="dns-shield-backup-{date_str}.json"'
        )
        return response

    def post(self, request):
        """Restore via legacy JSON body — always merge mode."""
        from dns.backup_manager import BackupError, import_config
        try:
            data = json.loads(request.body)
            ok, summary = import_config(data, mode='merge')
            _reload_matcher()
            return Response({'ok': ok, 'summary': summary})
        except BackupError as exc:
            return Response({'error': str(exc)}, status=400)
        except Exception as exc:
            return Response({'error': str(exc)}, status=400)


# ─── VPN ──────────────────────────────────────────────────────────────────────

class VPNServerView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        server = VPNServer.objects.all().first()
        if not server:
            return Response({'error': 'No VPN server configured'}, status=404)
        return Response(VPNServerSerializer(server).data)

    def post(self, request):
        from dns.vpn_manager import gen_keypair
        priv, pub = gen_keypair()
        obj, _ = VPNServer.objects.update_or_create(
            name=request.data.get('name', 'wg0'),
            defaults={
                'private_key': priv,
                'public_key': pub,
                'listen_port': request.data.get('listen_port', 51820),
                'address': request.data.get('address', '10.0.0.1/24'),
            }
        )
        return Response(VPNServerSerializer(obj).data)


class VPNPeerView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        return Response(VPNPeerSerializer(VPNPeer.objects.all(), many=True).data)

    def post(self, request):
        from dns.vpn_manager import gen_keypair
        priv, pub = gen_keypair()
        ser = VPNPeerSerializer(data=request.data)
        if ser.is_valid():
            obj = ser.save(private_key=priv, public_key=pub)
            return Response(VPNPeerSerializer(obj).data, status=201)
        return Response(ser.errors, status=400)


class VPNPeerDetailView(APIView):
    permission_classes = [IsAdminRole]

    def delete(self, request, pk):
        try:
            VPNPeer.objects.get(pk=pk).delete()
            return Response(status=204)
        except VPNPeer.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)


class VPNConfigView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request, pk):
        from dns.vpn_manager import generate_peer_config
        try:
            peer = VPNPeer.objects.get(pk=pk)
            server = VPNServer.objects.all().first()
            config = generate_peer_config(server, peer)
            return Response({'config': config})
        except Exception as e:
            return Response({'error': str(e)}, status=400)


class VPNSyncView(APIView):
    permission_classes = [IsAdminRole]

    def post(self, request):
        from dns.vpn_manager import sync_config
        ok, msg = sync_config()
        return Response({'ok': ok, 'message': msg})


class VPNStatusView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        from dns.vpn_manager import get_status
        status_data = get_status()
        return Response(status_data)


class UnboundDetectView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        import subprocess
        try:
            # Check if binary exists
            which = subprocess.run(['which', 'unbound'], capture_output=True, text=True)
            installed = which.returncode == 0
            
            # Check if active
            status = "inactive"
            if installed:
                res = subprocess.run(['systemctl', 'is-active', 'unbound'], capture_output=True, text=True)
                status = res.stdout.strip()
            
            return Response({
                'installed': installed,
                'status': status,
                'recommendation': {
                    'host': '127.0.0.1',
                    'port': '5335'
                }
            })
        except Exception as e:
            return Response({'error': str(e)}, status=500)


class SeedDataView(APIView):
    permission_classes = [IsAdminRole]

    def post(self, request):
        from django.conf import settings
        if not settings.DEBUG:
            return Response({'error': 'Seed is disabled in production.'}, status=403)
        from django.core.management import call_command
        count = request.data.get('count', 50)
        try:
            call_command('seed_data', queries=count)
            return Response({'status': 'ok', 'message': f'Seeded {count} queries'})
        except Exception as e:
            return Response({'error': str(e)}, status=500)


class ClearQueryLogView(APIView):
    """Delete all query logs, or only one device's when `device` (its IP) is sent."""
    BATCH = 5000   # short deletes, so the DNS logger is not locked out of SQLite

    @staticmethod
    def cleared_key(ip='all'):
        return f'querylog:cleared:{ip}'

    def post(self, request):
        import ipaddress
        from django.core.cache import cache
        from dns_proxy.presence import NEW_DEVICE_WINDOW

        device = None
        # A blank or bad device must never fall through to "delete everything".
        if 'device' in request.data or 'device' in request.query_params:
            try:
                device = str(ipaddress.ip_address(
                    str(request.data.get('device', request.query_params.get('device'))).strip()))
            except ValueError:
                return Response({'error': 'That is not a valid device address.'}, status=400)
        try:
            if device:
                deleted = self._clear_device(device)
            else:
                deleted, _ = QueryLog.objects.all().delete()
        except Exception:
            logger.exception('Could not clear query logs')
            return Response({'error': 'Could not clear the logs. Please try again.'}, status=500)
        try:
            # With its history gone, a familiar device would otherwise be shown as new.
            cache.set(self.cleared_key(device or 'all'), True, NEW_DEVICE_WINDOW + 60)
        except Exception:
            pass
        return Response({'status': 'ok', 'deleted': deleted})

    def _clear_device(self, ip):
        rows = QueryLog.objects.filter(client_ip=ip).order_by()
        newest = rows.aggregate(m=Max('id'))['m']
        deleted = 0
        while newest is not None:
            ids = list(rows.filter(id__lte=newest).values_list('id', flat=True)[:self.BATCH])
            if not ids:
                break
            deleted += QueryLog.objects.filter(id__in=ids).delete()[0]
        return deleted
    
    def delete(self, request):
        return self.post(request)


class ShieldStatusView(APIView):
    def get(self, request):
        from .shield import is_shield_active, _shield_cache
        import time
        active = is_shield_active()
        remaining = 0
        if not active and _shield_cache['disabled_until'] > 0:
            remaining = int(_shield_cache['disabled_until'] - time.time())
            if remaining < 0: remaining = 0
        
        return Response({
            'active': active,
            'remaining_seconds': remaining,
            'disabled_until': _shield_cache['disabled_until']
        })


class ShieldToggleView(APIView):
    def post(self, request):
        from .shield import set_shield_status
        active = request.data.get('active', True)
        duration = request.data.get('duration', 0) # in minutes
        
        set_shield_status(active, duration_minutes=duration)
        
        return Response({
            'status': 'ok',
            'active': active,
            'duration': duration
        })



# ─── DOMAIN SEARCH TOOL ────────────────────────────────────────────────────────

class DomainSearchView(APIView):
    def get(self, request):
        import re as re_module
        domain = request.query_params.get('q', '').strip().lower()
        if not domain:
            return Response({'error': 'Missing query parameter q'}, status=400)

        results = []

        for bd in BlockedDomain.objects.filter(domain__icontains=domain, enabled=True)[:10]:
            results.append({'type': 'blocklist', 'source': 'Exact Block', 'domain': bd.domain,
                            'match': bd.block_type, 'action': 'blocked'})

        for al in AllowedDomain.objects.filter(domain__icontains=domain, enabled=True)[:5]:
            results.append({'type': 'allowlist', 'source': 'Allowlist', 'domain': al.domain,
                            'match': al.allow_type, 'action': 'allowed'})

        grav_matches = GravityDomain.objects.filter(domain__icontains=domain).select_related('adlist')[:10]
        for gd in grav_matches:
            results.append({'type': 'gravity', 'source': gd.adlist.name, 'domain': gd.domain,
                            'match': 'gravity', 'action': 'blocked'})

        for pat in Pattern.objects.filter(enabled=True):
            try:
                if re_module.search(pat.pattern, domain, re_module.IGNORECASE):
                    results.append({'type': 'pattern', 'source': pat.name, 'domain': domain,
                                    'match': pat.pattern_type, 'action': 'blocked'})
            except Exception:
                pass

        return Response({'query': domain, 'results': results, 'total': len(results)})


# ─── SYSTEM HEALTH ─────────────────────────────────────────────────────────────

class SystemHealthView(APIView):
    def get(self, request):
        import shutil, os
        health = {}

        try:
            usage = shutil.disk_usage('/')
            health['disk'] = {
                'total_gb': round(usage.total / 1e9, 1),
                'used_gb': round(usage.used / 1e9, 1),
                'free_gb': round(usage.free / 1e9, 1),
                'percent': round(usage.used / usage.total * 100, 1),
            }
        except Exception:
            health['disk'] = {}

        try:
            with open('/proc/meminfo') as f:
                lines = {}
                for l in f:
                    if ':' in l:
                        k, v = l.split(':', 1)
                        lines[k.strip()] = int(v.strip().split()[0])
            total = lines.get('MemTotal', 0)
            available = lines.get('MemAvailable', 0)
            used = total - available
            health['memory'] = {
                'total_mb': round(total / 1024),
                'used_mb': round(used / 1024),
                'free_mb': round(available / 1024),
                'percent': round(used / total * 100, 1) if total else 0,
            }
        except Exception:
            health['memory'] = {}

        try:
            with open('/sys/class/thermal/thermal_zone0/temp') as f:
                health['cpu_temp_c'] = round(int(f.read()) / 1000, 1)
        except Exception:
            health['cpu_temp_c'] = None

        try:
            with open('/proc/uptime') as f:
                uptime_sec = float(f.read().split()[0])
            health['uptime'] = {
                'seconds': int(uptime_sec),
                'days': int(uptime_sec // 86400),
                'hours': int((uptime_sec % 86400) // 3600),
                'minutes': int((uptime_sec % 3600) // 60),
            }
        except Exception:
            health['uptime'] = {}

        try:
            from django.conf import settings
            db_path = str(settings.DATABASES['default']['NAME'])
            health['db_size_mb'] = round(os.path.getsize(db_path) / 1e6, 2)
        except Exception:
            health['db_size_mb'] = 0

        health['total_queries'] = QueryLog.objects.count()

        # SQLite internals: how much of the file is free pages (reclaimable by
        # "Optimize database") and which journal mode is active.
        try:
            from django.db import connection
            with connection.cursor() as cur:
                page_size = cur.execute('PRAGMA page_size').fetchone()[0]
                free_pages = cur.execute('PRAGMA freelist_count').fetchone()[0]
                journal = cur.execute('PRAGMA journal_mode').fetchone()[0]
            health['db_reclaimable_mb'] = round(page_size * free_pages / 1e6, 1)
            health['db_journal_mode'] = journal
        except Exception:
            health['db_reclaimable_mb'] = None
            health['db_journal_mode'] = None
        health['db_maintenance'] = _db_maintenance_state()

        from dns_proxy import runtime_stats
        health['dns_engine'] = runtime_stats.read()
        return Response(health)


_db_maintenance = {'running': False, 'last_run': None, 'last_result': None}


def _db_maintenance_state():
    return dict(_db_maintenance)


class SystemDbMaintenanceView(APIView):
    """POST: checkpoint the WAL, VACUUM (returns free pages to the disk) and
    refresh the query planner statistics. Runs in the background; the DNS
    proxy keeps resolving and its log writer retries while the DB is busy."""
    permission_classes = [IsAdminRole]

    def get(self, request):
        return Response(_db_maintenance_state())

    def post(self, request):
        import threading as _threading
        from dns.db_maintenance import run_maintenance
        if _db_maintenance['running']:
            return Response({'ok': False, 'error': 'Maintenance already running'}, status=409)
        _db_maintenance['running'] = True

        def _run():
            try:
                _db_maintenance['last_result'] = run_maintenance()
            except Exception as exc:
                _db_maintenance['last_result'] = {'ok': False, 'error': str(exc)}
            finally:
                _db_maintenance['last_run'] = dj_timezone.now().isoformat()
                _db_maintenance['running'] = False

        _threading.Thread(target=_run, name='db-maintenance', daemon=True).start()
        return Response({'ok': True, 'message': 'Database optimisation started.'})


class ClientSessionsView(APIView):
    """{ip: connected since} for the Network Map."""
    @_cached_stats(ttl=20)
    def get(self, request):
        from dns.device_activity import sessions
        return Response(sessions())


class ClientActivityView(APIView):
    """What one device (by IP) looked up, summed up for the Network Map panel."""
    @_cached_stats(ttl=10)
    def get(self, request):
        import ipaddress
        from dns.device_activity import activity
        try:
            ip = str(ipaddress.ip_address(request.query_params.get('ip', '').strip()))
        except ValueError:
            return Response({'error': 'That is not a valid device address.'}, status=400)
        return Response(activity(ip, _get_since(request)))


class LiveClientsView(APIView):
    """Devices that used DNS Shield in the last few minutes, with their names."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from dns_proxy import presence, runtime_stats
        data = runtime_stats.read()
        if data is None or 'clients' not in data:
            return Response({'available': False, 'devices': []})
        live = data['clients']
        known = {c.ip: c for c in Client.objects.filter(ip__in=[d['ip'] for d in live])}
        cutoff = dj_timezone.now() - timedelta(seconds=presence.NEW_DEVICE_WINDOW)

        try:
            from django.core.cache import cache
            cleared = cache.get_many([ClearQueryLogView.cleared_key(ip)
                                      for ip in ['all', *(d['ip'] for d in live)]])
        except Exception:
            cleared = {}

        def is_new(ip, client):
            if any(ClearQueryLogView.cleared_key(k) in cleared for k in ('all', ip)):
                return False   # its history was just deleted, so nobody can tell
            if client and client.last_seen and client.last_seen < cutoff:
                return False
            return not QueryLog.objects.filter(client_ip=ip, timestamp__lt=cutoff).exists()

        devices = []
        for d in live:
            c = known.get(d['ip'])
            devices.append({
                **d,
                'client_id': c.id if c else None,
                'name': (c.nickname or c.name or c.hostname) if c else '',
                'device_type': c.device_type if c else '',
                'is_new': is_new(d['ip'], c),
            })
        return Response({
            'available': True,
            'window_seconds': presence.ACTIVE_WINDOW,
            'devices': devices,
        })


def _private_dns_row(row, domain):
    return {'id': row.id, 'client_id': row.client_id, 'device': str(row.client), 'ip': row.client.ip,
            'hostname': f'{row.label}.{domain}', 'last_seen': row.client.last_seen, 'created_at': row.created_at}


class PrivateDnsNamesView(APIView):
    """Secret Private DNS names, one per phone."""
    permission_classes = [IsAdminRole]
    NETWORK = '10.53.53.'   # addresses that only identify phones; nothing is routed there

    def get(self, request):
        from dns.models import PrivateDnsName
        from dns_proxy.private_names import base_domain
        domain = base_domain()
        rows = PrivateDnsName.objects.select_related('client').order_by('id')
        return Response({'domain': domain, 'names': [_private_dns_row(r, domain) for r in rows]})

    def post(self, request):
        import secrets
        from django.db import transaction
        from dns.models import PrivateDnsName
        from dns_proxy.private_names import base_domain
        device = str(request.data.get('device', '')).strip()[:100]
        if not device:
            return Response({'error': 'Enter a name for the phone.'}, status=400)
        prefix = re.sub(r'[^a-z0-9]+', '-', device.lower()).strip('-')[:20].strip('-') or 'phone'
        label = prefix + '-' + ''.join(secrets.choice('abcdefghjkmnpqrstuvwxyz23456789') for _ in range(12))
        with transaction.atomic():
            for n in range(1, 255):
                ip = f'{self.NETWORK}{n}'
                # Never reuse an address that still has another phone's history.
                if not Client.objects.filter(ip=ip).exists() and not QueryLog.objects.filter(client_ip=ip).exists():
                    break
            else:
                return Response({'error': 'No free phone addresses left.'}, status=400)
            client = Client.objects.create(ip=ip, name=device, device_type='phone')
            row = PrivateDnsName.objects.create(label=label, client=client)
        return Response(_private_dns_row(row, base_domain()), status=201)


class PrivateDnsNameDetailView(APIView):
    permission_classes = [IsAdminRole]

    def delete(self, request, pk):
        from dns.models import PrivateDnsName
        row = PrivateDnsName.objects.select_related('client').filter(pk=pk).first()
        if row is None:
            return Response({'error': 'Not found'}, status=404)
        row.client.delete()   # removes the name with it
        return Response(status=204)


class SystemProxyStatsView(APIView):
    """Live DNS engine metrics published by the proxy process."""
    def get(self, request):
        from dns_proxy import runtime_stats
        data = runtime_stats.read()
        if data is None:
            return Response({'available': False})
        return Response({'available': True, **data})


# ─── HISTORICAL STATS ──────────────────────────────────────────────────────────

class StatsHistoryView(APIView):
    def get(self, request):
        days = min(max(int(request.query_params.get('days', 7)), 1), 30)
        since = dj_timezone.now() - timedelta(days=days)
        data = (
            QueryLog.objects.filter(timestamp__gte=since)
            .extra(select={'day': "date(timestamp)"})
            .values('day')
            .annotate(
                total=Count('id'),
                blocked=Count('id', filter=Q(status__in=['blocked_pattern', 'blocked_domain', 'blocked_list', 'blocked_ai', 'blocked_client']))
            )
            .order_by('day')
        )
        return Response(list(data))


# ─── AUDIT LOG ─────────────────────────────────────────────────────────────────

class AuditLogView(APIView):
    def get(self, request):
        since = dj_timezone.now() - timedelta(hours=72)
        blocked_domains = (
            QueryLog.objects.filter(
                timestamp__gte=since,
                status__in=['blocked_list', 'blocked_domain', 'blocked_pattern', 'blocked_ai']
            )
            .values('domain')
            .annotate(count=Count('id'))
            .order_by('-count')[:50]
        )
        user_blocked = set(BlockedDomain.objects.values_list('domain', flat=True))
        user_allowed = set(AllowedDomain.objects.values_list('domain', flat=True))

        results = []
        for item in blocked_domains:
            d = item['domain']
            if d not in user_blocked and d not in user_allowed:
                source = 'Unknown'
                gd = GravityDomain.objects.filter(domain=d).select_related('adlist').first()
                if gd:
                    source = f"Gravity: {gd.adlist.name}"
                results.append({'domain': d, 'count': item['count'], 'source': source})
        return Response(results)


# ─── API TOKEN ─────────────────────────────────────────────────────────────────

class ApiTokenView(APIView):
    def get(self, request):
        token = SystemSetting.objects.filter(key=f'api_token_{request.user.id}').first()
        return Response({'token': token.value if token else None, 'user': request.user.username})

    def post(self, request):
        import secrets
        token = secrets.token_hex(32)
        SystemSetting.objects.update_or_create(
            key=f'api_token_{request.user.id}',
            defaults={'value': token, 'description': f'API token for {request.user.username}'}
        )
        return Response({'token': token})

    def delete(self, request):
        SystemSetting.objects.filter(key=f'api_token_{request.user.id}').delete()
        return Response({'status': 'revoked'})


# ─── PER-CLIENT HISTORY (Phase 22) ──────────────────────────────────────────

class ClientHistoryView(APIView):
    def get(self, request, pk):
        try:
            client = Client.objects.get(pk=pk)
        except Client.DoesNotExist:
            return Response({'error': 'Client not found'}, status=404)
        
        qs = QueryLog.objects.filter(client_ip=client.ip).order_by('-timestamp')[:500]
        return Response(QueryLogSerializer(qs, many=True).data)


class ClientStatsView(APIView):
    def get(self, request, pk):
        try:
            client = Client.objects.get(pk=pk)
        except Client.DoesNotExist:
            return Response({'error': 'Client not found'}, status=404)
        
        since = dj_timezone.now() - timedelta(hours=24)
        qs = QueryLog.objects.filter(client_ip=client.ip, timestamp__gte=since)
        
        total = qs.count()
        blocked = qs.filter(status__in=['blocked_pattern', 'blocked_domain', 'blocked_list', 'blocked_ai', 'blocked_client']).count()
        
        top_domains = (
            qs.values('domain')
            .annotate(count=Count('id'))
            .order_by('-count')[:10]
        )

        visited_domains = (
            qs.values('domain')
            .annotate(
                count=Count('id'),
                last_seen=Max('timestamp'),
                blocked=Count(
                    'id',
                    filter=Q(status__in=[
                        'blocked_pattern', 'blocked_domain', 'blocked_list', 'blocked_ai', 'blocked_client',
                    ]),
                ),
            )
            .order_by('-count')[:500]
        )
        
        hourly = {}
        for entry in qs.values('timestamp__hour', 'status').annotate(count=Count('id')):
            hour = entry['timestamp__hour']
            if hour not in hourly:
                hourly[hour] = {'hour': hour, 'allowed': 0, 'blocked': 0}
            if entry['status'] in ('blocked_pattern', 'blocked_domain', 'blocked_list', 'blocked_ai', 'blocked_client'):
                hourly[hour]['blocked'] += entry['count']
            else:
                hourly[hour]['allowed'] += entry['count']
        
        return Response({
            'total': total,
            'blocked': blocked,
            'top_domains': list(top_domains),
            'visited_domains': list(visited_domains),
            'hourly': sorted(hourly.values(), key=lambda x: x['hour']),
            'client': ClientSerializer(client).data
        })


# ─── SCHEDULED BLOCKING (Phase 23) ──────────────────────────────────────────

class ScheduledRuleListView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        return Response(ScheduledRuleSerializer(ScheduledRule.objects.all(), many=True).data)

    def post(self, request):
        ser = ScheduledRuleSerializer(data=request.data)
        if ser.is_valid():
            ser.save()
            return Response(ser.data, status=201)
        return Response(ser.errors, status=400)


class ScheduledRuleDetailView(APIView):
    permission_classes = [IsAdminRole]

    def patch(self, request, pk):
        try:
            obj = ScheduledRule.objects.get(pk=pk)
        except ScheduledRule.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)
        ser = ScheduledRuleSerializer(obj, data=request.data, partial=True)
        if ser.is_valid():
            ser.save()
            return Response(ser.data)
        return Response(ser.errors, status=400)

    def delete(self, request, pk):
        try:
            ScheduledRule.objects.get(pk=pk).delete()
            return Response(status=204)
        except ScheduledRule.DoesNotExist:
            return Response(status=404)


# ─── ALERTS (Phase 24) ──────────────────────────────────────────────────────

class AlertConfigListView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        return Response(AlertConfigSerializer(AlertConfig.objects.all(), many=True).data)

    def post(self, request):
        ser = AlertConfigSerializer(data=request.data)
        if ser.is_valid():
            ser.save()
            return Response(ser.data, status=201)
        return Response(ser.errors, status=400)


class AlertConfigDetailView(APIView):
    permission_classes = [IsAdminRole]

    def patch(self, request, pk):
        try:
            obj = AlertConfig.objects.get(pk=pk)
        except AlertConfig.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)
        ser = AlertConfigSerializer(obj, data=request.data, partial=True)
        if ser.is_valid():
            ser.save()
            return Response(ser.data)
        return Response(ser.errors, status=400)

    def delete(self, request, pk):
        try:
            AlertConfig.objects.get(pk=pk).delete()
            return Response(status=204)
        except AlertConfig.DoesNotExist:
            return Response(status=404)


# ─── GLOBAL SEARCH (Phase 25) ────────────────────────────────────────────────

class GlobalSearchView(APIView):
    def get(self, request):
        q = request.query_params.get('q', '').strip()
        if not q or len(q) < 2:
            return Response([])

        results = []
        try:
            # Search Clients
            clients = Client.objects.filter(
                Q(ip__icontains=q) | Q(name__icontains=q) | Q(hostname__icontains=q) | Q(nickname__icontains=q)
            )[:5]
            for c in clients:
                results.append({
                    'type': 'client',
                    'id': c.id,
                    'label': c.nickname or c.name or c.hostname or c.ip,
                    'sub': c.ip,
                    'href': f'/clients/{c.id}',
                })

            # Search Patterns
            patterns = Pattern.objects.filter(Q(name__icontains=q) | Q(pattern__icontains=q))[:5]
            for p in patterns:
                results.append({
                    'type': 'pattern',
                    'id': p.id,
                    'label': p.name,
                    'sub': p.pattern,
                    'href': '/blocks/patterns',
                })

            # Search Blocked Domains
            domains = BlockedDomain.objects.filter(domain__icontains=q)[:5]
            for d in domains:
                results.append({
                    'type': 'domain',
                    'id': d.id,
                    'label': d.domain,
                    'sub': 'Blocked Domain',
                    'href': '/blocks/domains',
                })

            # Search App categories
            apps = AppCategory.objects.filter(name__icontains=q)[:3]
            for a in apps:
                results.append({
                    'type': 'app',
                    'id': a.id,
                    'label': a.name,
                    'sub': 'App Category',
                    'href': '/blocks/apps',
                })
        except Exception as exc:
            return Response({'error': str(exc)}, status=500)

        return Response(results)


# ─── DOMAIN ANALYTICS (Phase 27) ─────────────────────────────────────────────

class DomainAnalyticsView(APIView):
    def get(self, request):
        domain = request.query_params.get('domain')
        if not domain:
            return Response({'error': 'Domain required'}, status=400)

        since = dj_timezone.now() - timedelta(days=30)
        qs = QueryLog.objects.filter(domain=domain, timestamp__gte=since)

        total = qs.count()
        status_split = qs.values('status').annotate(count=Count('id'))
        top_clients = qs.values('client_ip').annotate(count=Count('id')).order_by('-count')[:5]

        # Daily breakdown for 30d — fill every day so the chart always has a series
        from django.db.models.functions import TruncDate
        daily_rows = (
            qs.annotate(day=TruncDate('timestamp'))
            .values('day')
            .annotate(count=Count('id'))
            .order_by('day')
        )
        by_day = {}
        for row in daily_rows:
            if row['day'] is not None:
                by_day[row['day'].isoformat()] = row['count']

        today = dj_timezone.localdate()
        history = []
        for i in range(29, -1, -1):
            d = today - timedelta(days=i)
            history.append({'day': d.isoformat(), 'count': by_day.get(d.isoformat(), 0)})

        # Check current rules
        from dns_proxy.matcher import get_matcher
        from dns.domain_trust import get_domain_trust
        matcher = get_matcher()
        is_blocked = not matcher.is_allowed(domain) and (
            matcher.match_pattern(domain) or
            matcher.match_domain(domain) or
            matcher.in_gravity(domain)
        )

        return Response({
            'domain': domain,
            'total_hits_30d': total,
            'status_split': list(status_split),
            'top_clients': list(top_clients),
            'history': history,
            'is_blocked': is_blocked,
            'trust': get_domain_trust(domain),
        })


# ─── THREAT FEEDS (Phase 28) ───────────────────────────────────────────────

class ThreatFeedListView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        # We handle threat feeds as adlists with a specific comment or flag
        feeds = Adlist.objects.filter(comment__startswith='[THREAT_FEED]')
        return Response(AdlistSerializer(feeds, many=True).data)


# ─── NOTIFICATIONS (Phase 29) ──────────────────────────────────────────────

class NotificationsView(APIView):
    def get(self, request):
        qs = SystemEvent.objects.all()[:50]
        return Response(SystemEventSerializer(qs, many=True).data)

    def post(self, request):
        # Mark all as read
        SystemEvent.objects.filter(read=False).update(read=True)
        return Response({'ok': True})


class DnsCacheFlushView(APIView):
    permission_classes = [IsAdminRole]

    def post(self, request):
        try:
            # Requires unbound-control configured
            subprocess.run(['sudo', 'unbound-control', 'flush_all'], check=False)
            return Response({'ok': True})
        except Exception as e:
            return Response({'error': str(e)}, status=500)


from rest_framework.renderers import JSONRenderer, BaseRenderer
from rest_framework.parsers import BaseParser

class BinaryDNSParser(BaseParser):
    media_type = '*/*'

    def parse(self, stream, media_type=None, parser_context=None):
        return stream.read()

class DNSMessageRenderer(BaseRenderer):
    media_type = 'application/dns-message'
    format = 'dns-message'

    def render(self, data, accepted_media_type=None, renderer_context=None):
        if isinstance(data, (bytes, bytearray)):
            return data
        return data


# ─── DOH (RFC 8484) / JSON RESOLVER ─────────────────────────────────────────

class DoHQueryView(APIView):
    """
    Standard RFC 8484 DNS-over-HTTPS endpoint + JSON DNS (RFC 8427 / Cloudflare / Google style).
    Accepts:
      - GET /dns-query?dns=<base64url>
      - POST /dns-query (Content-Type: application/dns-message, body: wire format)
      - GET /resolve?name=example.com&type=A (JSON format)
    """
    authentication_classes = []
    permission_classes = [AllowAny]
    parser_classes = [BinaryDNSParser]
    renderer_classes = [DNSMessageRenderer, JSONRenderer]

    def get(self, request):
        dns_param = request.query_params.get('dns')
        name_param = request.query_params.get('name')

        if dns_param:
            return self._handle_wire_base64(request, dns_param)
        elif name_param:
            return self._handle_json_query(request, name_param)
        return Response({'error': 'Missing dns or name parameter'}, status=400)

    def post(self, request):
        raw_body = request.data if isinstance(request.data, (bytes, bytearray)) else request.body
        if raw_body:
            return self._handle_wire_binary(request, raw_body)
        return Response({'error': 'Invalid content type or empty body'}, status=400)

    def _get_client_ip(self, request):
        from dns.net_utils import get_client_ip
        return get_client_ip(request)

    def _resolve_record(self, dns_req, client_ip):
        from dns_proxy.proxy import DNSShieldResolver
        from dns_proxy.matcher import get_matcher
        from dns.models import SystemSetting
        
        up_host = '127.0.0.1'
        up_port = 5335
        try:
            h = SystemSetting.objects.filter(key='upstream_dns_host').first()
            if h and h.value:
                up_host = h.value
            p = SystemSetting.objects.filter(key='upstream_dns_port').first()
            if p and p.value:
                up_port = int(p.value)
        except Exception:
            pass

        class DummyHandler:
            client_address = (client_ip, 0)

        resolver = DNSShieldResolver(get_matcher(), up_host, up_port)
        return resolver.resolve(dns_req, DummyHandler())

    def _handle_wire_base64(self, request, dns_b64):
        import base64
        try:
            # Pad if needed
            rem = len(dns_b64) % 4
            if rem > 0:
                dns_b64 += '=' * (4 - rem)
            raw = base64.urlsafe_b64decode(dns_b64)
            return self._handle_wire_binary(request, raw)
        except Exception as exc:
            return Response({'error': f'Failed to decode base64: {exc}'}, status=400)

    def _handle_wire_binary(self, request, raw_bytes):
        import dnslib
        from django.http import HttpResponse
        try:
            dns_req = dnslib.DNSRecord.parse(raw_bytes)
            client_ip = self._get_client_ip(request)
            reply = self._resolve_record(dns_req, client_ip)
            return HttpResponse(reply.pack(), content_type='application/dns-message')
        except Exception as exc:
            return HttpResponse(f'DNS decode error: {exc}', status=400, content_type='text/plain')

    def _handle_json_query(self, request, name):
        import dnslib
        from django.http import JsonResponse
        qtype_str = request.query_params.get('type', 'A').upper()
        qtype = getattr(dnslib.QTYPE, qtype_str, dnslib.QTYPE.A)

        dns_req = dnslib.DNSRecord.question(name, qtype_str)
        client_ip = self._get_client_ip(request)
        reply = self._resolve_record(dns_req, client_ip)

        answers = []
        for rr in reply.rr:
            answers.append({
                'name': str(rr.rname),
                'type': rr.rtype,
                'TTL': rr.ttl,
                'data': str(rr.rdata),
            })

        status_code = reply.header.rcode
        # Use JsonResponse directly to bypass DRF renderer negotiation
        # and always return application/json for the /resolve endpoint.
        return JsonResponse({
            'Status': status_code,
            'TC': bool(reply.header.tc),
            'RD': bool(reply.header.rd),
            'RA': bool(reply.header.ra),
            'AD': bool(reply.header.ad),
            'CD': bool(reply.header.cd),
            'Question': [{'name': name, 'type': qtype}],
            'Answer': answers,
        })


# ─── LOG EXCLUSIONS ──────────────────────────────────────────────────────────

class LogExcludedDomainListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        qs = LogExcludedDomain.objects.all().order_by('-created_at')
        q = request.query_params.get('q')
        if q:
            qs = qs.filter(Q(domain__icontains=q) | Q(comment__icontains=q))
        return Response(LogExcludedDomainSerializer(qs, many=True).data)

    def post(self, request):
        ser = LogExcludedDomainSerializer(data=request.data)
        if ser.is_valid():
            obj = ser.save(created_by=request.user)
            _reload_matcher()
            return Response(LogExcludedDomainSerializer(obj).data, status=status.HTTP_201_CREATED)
        return Response(ser.errors, status=status.HTTP_400_BAD_REQUEST)


class LogExcludedDomainDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, pk):
        try:
            obj = LogExcludedDomain.objects.get(pk=pk)
        except LogExcludedDomain.DoesNotExist:
            return Response({'error': 'Not found'}, status=status.HTTP_404_NOT_FOUND)

        ser = LogExcludedDomainSerializer(obj, data=request.data, partial=True)
        if ser.is_valid():
            obj = ser.save()
            _reload_matcher()
            return Response(LogExcludedDomainSerializer(obj).data)
        return Response(ser.errors, status=status.HTTP_400_BAD_REQUEST)

    def delete(self, request, pk):
        try:
            obj = LogExcludedDomain.objects.get(pk=pk)
            obj.delete()
            _reload_matcher()
            return Response(status=status.HTTP_204_NO_CONTENT)
        except LogExcludedDomain.DoesNotExist:
            return Response({'error': 'Not found'}, status=status.HTTP_404_NOT_FOUND)


class LogExcludedDomainTestView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        domain = (request.data.get('domain') or '').strip().lower().rstrip('.')
        if not domain:
            return Response({'error': 'domain is required'}, status=status.HTTP_400_BAD_REQUEST)

        from dns_proxy.log_exclusions import get_log_exclusion_manager
        mgr = get_log_exclusion_manager()
        mgr.reload()
        is_matched = mgr.is_excluded(domain)

        matching_rule = None
        if is_matched:
            for item in LogExcludedDomain.objects.filter(enabled=True):
                dom = item.domain.lower().rstrip('.')
                if item.rule_type == 'exact' and domain == dom:
                    matching_rule = LogExcludedDomainSerializer(item).data
                    break
                elif item.rule_type == 'wildcard':
                    clean = dom.lstrip('*').lstrip('.')
                    if domain == clean or domain.endswith('.' + clean):
                        matching_rule = LogExcludedDomainSerializer(item).data
                        break
                elif item.rule_type == 'regex':
                    try:
                        if re.search(item.domain, domain, re.IGNORECASE):
                            matching_rule = LogExcludedDomainSerializer(item).data
                            break
                    except Exception:
                        pass

        return Response({
            'domain': domain,
            'is_excluded': is_matched,
            'matching_rule': matching_rule,
        })


class LogExcludedDomainPurgeView(APIView):
    permission_classes = [IsAdminRole]

    def post(self, request):
        """Purge past QueryLogs matching currently enabled exclusions."""
        from dns.models import QueryLog, LogExcludedDomain
        deleted_count = 0
        exclusions = list(LogExcludedDomain.objects.filter(enabled=True))

        for item in exclusions:
            dom = item.domain.lower().rstrip('.')
            if item.rule_type == 'exact':
                cnt, _ = QueryLog.objects.filter(domain__iexact=dom).delete()
                deleted_count += cnt
            elif item.rule_type == 'wildcard':
                clean = dom.lstrip('*').lstrip('.')
                cnt, _ = QueryLog.objects.filter(
                    Q(domain__iexact=clean) | Q(domain__iendswith='.' + clean)
                ).delete()
                deleted_count += cnt
            elif item.rule_type == 'regex':
                # For regex, check matching domains in DB
                try:
                    pattern = re.compile(item.domain, re.IGNORECASE)
                    matching_domains = [
                        d for d in QueryLog.objects.values_list('domain', flat=True).distinct()
                        if pattern.search(d)
                    ]
                    if matching_domains:
                        cnt, _ = QueryLog.objects.filter(domain__in=matching_domains).delete()
                        deleted_count += cnt
                except Exception:
                    pass

        # Also purge any legacy synthetic internal test domain logs
        cnt_test, _ = QueryLog.objects.filter(domain__iexact='dns-shield.test').delete()
        deleted_count += cnt_test

        return Response({
            'ok': True,
            'deleted_count': deleted_count,
            'message': f"Purged {deleted_count} matching query log entries.",
        })


# ─── HELPERS ──────────────────────────────────────────────────────────────────

def _reload_matcher():
    """Reload the DNS matcher cache after a rules change.

    The web process (Daphne) and DNS proxy are separate processes. Bump a
    shared version token so the proxy picks up new rules on its next poll,
    and rebuild the web process's own matcher (used by the Test/DoH APIs) in
    the background so the request returns immediately.
    """
    try:
        from dns_proxy.matcher import request_reload
        request_reload()
    except Exception:
        pass
    try:
        from dns_proxy.local_dns import reload_local_dns
        reload_local_dns()
    except Exception:
        pass
    try:
        from dns_proxy.log_exclusions import get_log_exclusion_manager
        get_log_exclusion_manager().reload()
    except Exception:
        pass
