"""ProsLoop adapter for LeadEngine public-source research."""
import os
import json
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import urlencode, urlsplit

import billing
import campaign_setup
import pipeline
import providers

from leadengine import enrich, extract, score, util
from leadengine.config import ICP, Settings
from leadengine.pipeline import build_queries, collect_candidates, crawl_company
from leadengine_fetch import PublicFetcher

SEARCH_SLOTS = threading.BoundedSemaphore(2)
BATCH_TTL = 1800
PUBLISHED = {'mailto', 'jsonld', 'text', 'cf'}


def criteria_revision(state):
    return campaign_setup.stamp([state['profile'],state['campaign'],state.get('campaign_id'),state.get('onboarding',{}).get('exclude')])


def research_snapshot(state, count):
    if type(count) is not int or not 1 <= count <= 10:
        raise ValueError('Request 1 to 10 research candidates.')
    profile = campaign_setup.profile_values(state['profile'])
    campaign = campaign_setup.campaign_values(state['campaign'])
    existing = {pipeline.email_key(row['email']) for row in state['prospects']}
    directories = {}
    for row in state['prospects']:
        if row.get('signal', '').endswith('(live directory check).') and row.get('email_source'):
            directories[row['email_source']] = row['company']
    campaign['exclude']=state.get('onboarding',{}).get('exclude','')
    return profile, campaign, min(count, campaign['count']), existing, directories


def search_public(query, n):
    key = os.getenv('BRAVE_API_KEY')
    if key:
        _, result = providers.request('https://api.search.brave.com/res/v1/web/search?' + urlencode(
            {'q': query, 'count': n}), headers={'X-Subscription-Token': key}, timeout=4)
        entries = result.get('web', {}).get('results', [])
        return [{'url': x['url'], 'title': x.get('title') or '', 'snippet': x.get('description') or ''}
                for x in entries if isinstance(x.get('url'), str)]
    import certifi
    from ddgs import DDGS
    from ddgs.exceptions import DDGSException
    search = DDGS(timeout=4, verify=certifi.where())
    rows = []
    failures = 0
    backends = ('google','yandex','bing','duckduckgo')
    for backend in backends:
        try:
            rows = search.text(query,max_results=n,backend=backend)
        except DDGSException:
            failures += 1
        if rows:
            break
    if failures == len(backends):
        raise ValueError('Public search backends are unavailable.')
    return [{'url': x['href'], 'title': x.get('title') or '', 'snippet': x.get('body') or ''}
            for x in rows if isinstance(x.get('href'), str) and x['href'].startswith(('http://', 'https://'))]


class PublicSearch:
    def __init__(self):
        self.failures = 0
        self.last = 0
        self.deadline = time.monotonic() + 25

    def search(self, query, n=10):
        if time.monotonic() >= self.deadline:
            self.failures += 1
            return []
        delay = max(0, self.last + 1 - time.monotonic())
        if delay:
            time.sleep(delay)
        self.last = time.monotonic()
        try:
            return search_public(query[:500], n)
        except Exception:
            self.failures += 1
            return []


def matches_identity(email, name):
    first_last = enrich.split_name(name)
    if not first_last:
        return False
    first, last = first_last
    local = email.split('@', 1)[0]
    return bool(enrich.detect_pattern(local, name)) and first != last


def role_matches(actual, target):
    def words(value):
        value = re.sub(r'\binformation technology\b', 'it', value.casefold())
        value = re.sub(r'\bchief information officer\b', 'cio', value)
        return {word.rstrip('s') for word in re.findall(r'[a-z0-9]+',value)
                if word not in {'of','the'}}
    wanted = words(target)
    return bool(wanted and wanted.issubset(words(actual)))


def candidates_from_company(company, target_titles):
    domain = util.reg_domain(company['url'])
    people = {p['name'].casefold(): p for p in company['people']
              if p.get('name') and p.get('title') and (not target_titles or any(
                  role_matches(p['title'], title) for title in target_titles))}
    by_email = {}
    for item in company['emails']:
        email = item['email'].lower()
        local, _, host = email.partition('@')
        if (not local or host in enrich.FREE or util.reg_domain(host) != domain or enrich.is_role(local)
                or item['method'] not in PUBLISHED or util.reg_domain(item['source']) != domain):
            continue
        matches = [person for person in people.values() if matches_identity(email, person['name'])]
        if len(matches) != 1:
            continue
        person = matches[0]
        by_email.setdefault(email, {
            'name': person['name'][:2000], 'company': company['name'][:2000], 'role': person['title'][:2000],
            'email': email, 'source': person['source'], 'email_source': item['source'],
            'signal': (company['description'] or f"Listed as {person['title']} on the company website.")[:500],
        })
    return list(by_email.values())


def discover(snapshot, fetcher=None, searcher=None):
    profile, campaign, count, existing, directories = snapshot
    configured_titles = [x.strip() for x in campaign.get('roles', '').split(',') if x.strip()][:6]
    industry = [x.strip() for x in campaign.get('industry', '').split(',') if x.strip()][:4]
    keywords = [campaign[key] for key in ('keywords', 'company_size') if campaign.get(key)]
    regions = [part.strip() for part in re.split(r',|;|\n|\band\b', campaign['geo'], flags=re.I) if part.strip()]
    regions = regions[:7] or [campaign['geo']]
    icp = ICP(industries=industry or [profile['market']], keywords=keywords, geographies=regions,
              titles=configured_titles, exclude_domains=[util.reg_domain(profile['website']),*[d.strip().lower() for d in campaign.get('exclude','').split(',') if d.strip()]])
    settings = Settings(max_companies=min(count * 2 + 2, 14), max_queries=max(4,len(regions)), results_per_query=7, max_pages=4,
                        follow_directories=False, enrich_search=False, check_mx=False, smtp_verify=False)
    searcher = searcher or PublicSearch()
    base_query = ' '.join([*icp.industries[:1], regions[0], *keywords, 'company contact'])
    queries = build_queries(icp, max_queries=settings.max_queries, extra=[base_query])
    education = re.search(r'\b(schools?|colleges?|universit(?:y|ies))\b', profile['market'], re.I)
    if education:
        roles = configured_titles or ['Chief Information Officer', 'Director of IT', 'Principal', 'IT Administrator']
        queries = []
        for i in range(settings.max_queries):
            region = regions[i % len(regions)]
            role = roles[i % len(roles)]
            institution = 'school' if any(word in role.lower() for word in ('principal','school')) else ('university' if i % 2 == 0 else 'college')
            queries.append(f'{region} {institution} staff directory email {role}')
        configured_titles = configured_titles or [*roles, 'Director', 'Head of IT', 'CIO']
    companies, _ = collect_candidates(queries, searcher, icp, settings, fetcher)
    if education:
        # Revisit previously checked staff directories only within the current target region.
        regions_by_suffix = {
            '.edu.au': ('apac', 'australia', 'asia pacific'), '.ac.nz': ('apac', 'new zealand'),
            '.ac.za': ('southern africa', 'south africa'), '.edu.sa': ('middle east', 'saudi arabia'),
        }
        for url, institution in list(directories.items())[:10]:
            host = urlsplit(url).hostname or ''
            if not any(host.endswith(suffix) and any(r.casefold() in areas for r in regions)
                       for suffix, areas in regions_by_suffix.items()):
                continue
            domain = util.reg_domain(url)
            if domain and domain not in icp.exclude_domains:
                companies[domain] = dict(base_url=util.base_url(url), result_url=url, domain=domain,
                                         title=institution, known_name=institution, hits=4, rank=1)
    if not companies and getattr(searcher, 'failures', 0) == len(queries):
        raise ValueError('Public search is unavailable. Try again later.')
    fetcher = fetcher or PublicFetcher(seconds=27)
    rows = []
    for candidate in sorted(companies.values(), key=lambda c: (-c['hits'], -c['rank']))[:settings.max_companies]:
        if candidate.get('known_name'):
            page = fetcher.get(candidate['result_url'])
            if not page:
                continue
            company = extract.extract_page(page[1], page[0], extract.make_title_re(configured_titles))
            company.update(name=candidate['known_name'], url=page[0])
            for entry in company['people'] + company['emails']:
                entry['source'] = page[0]
        else:
            company = crawl_company(candidate, fetcher, settings, extract.make_title_re(configured_titles))
        if not company:
            continue
        company['name'] = company['name'] or candidate['title'][:120] or candidate['domain']
        for row in candidates_from_company(company, configured_titles):
            if row['email'] in existing:
                continue
            existing.add(row['email'])
            value, _ = score.fit_score(icp, company['text'], company['people'], [])
            rows.append((value, row))
    ranked = sorted(rows, key=lambda item: -item[0])[:count]
    return [row for _, row in ranked]


def save_preview(state, revision, rows, requested, *, researched=False):
    if criteria_revision(state) != revision:
        raise ValueError('Campaign criteria changed during research. Run a new preview.')
    remaining = {pipeline.email_key(row['email']) for row in state['prospects']}
    candidates = []
    duplicates_skipped = 0
    for row in rows:
        if pipeline.email_key(row['email']) not in remaining and not pipeline.suppressed(state,row['email']):
            candidates.append(dict(row, candidate_id=secrets.token_hex(8)))
            remaining.add(pipeline.email_key(row['email']))
        else:
            duplicates_skipped += 1
    charged = 0
    batch = {'preview_id': secrets.token_urlsafe(18), 'expires': int(time.time()) + BATCH_TTL,
             'revision': revision, 'candidates': candidates, 'researched': researched}
    def persist(db, selected):
        batch['candidates'] = selected
        state['leadengine_preview'] = batch
        pipeline.save(state,transaction=db)
    if researched:
        persist(None,candidates)
    else:
        candidates, charged = billing.reveal(state, candidates, persist=persist)
    return {key: batch[key] for key in ('preview_id', 'candidates')} | {
        'charged': charged, 'requested': requested, 'found': len(candidates), 'duplicates_skipped': duplicates_skipped, 'verification': 'pending',
        'expires_in_seconds': BATCH_TTL}


def reviewed_rows(state, preview_id, ids):
    batch = state.get('leadengine_preview', {})
    if (batch.get('preview_id') != preview_id or batch.get('expires', 0) <= time.time()
            or batch.get('revision') != criteria_revision(state)):
        raise ValueError('This research preview expired or changed. Run a new preview.')
    candidates = {row['candidate_id']: row for row in batch['candidates']}
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 10 or
            any(not isinstance(i, str) or i not in candidates for i in ids)):
        raise ValueError('Select candidate IDs from the current research preview.')
    return [{k: v for k, v in candidates[i].items() if k != 'candidate_id'} for i in dict.fromkeys(ids)]


def confirm_discovered(rows, fetcher=None):
    fetcher = fetcher or PublicFetcher(seconds=35, requests=36)
    pages = {}
    for row in rows:
        for url in (row['email_source'], row['source']):
            if url not in pages:
                page = fetcher.get(url)
                pages[url] = extract.extract_page(page[1], page[0], extract.make_title_re([r['role'] for r in rows])) if page else {}
        emails = pages[row['email_source']].get('emails', [])
        people = pages[row['source']].get('people', [])
        if not (any(e['email'].casefold() == row['email'] and e['method'] in PUBLISHED for e in emails)
                and any(p['name'].casefold() == row['name'].casefold() and p['title'].casefold() == row['role'].casefold()
                        for p in people)):
            raise ValueError('A selected lead’s published evidence could not be rechecked. Run a fresh preview.')

def reviewed_sources():
    """Only the operator can supply independent reviews, scoped to a single sandbox."""
    if os.getenv('LOOP_DRAFT_SANDBOX') != '1':
        return []
    path = Path(pipeline.database_path()).with_suffix('.evidence.json')
    if not path.is_file():
        return []
    review = json.loads(path.read_text(encoding='utf-8'))
    if not 0 <= time.time() - review['checked_at'] <= 3600:
        return []
    return review['contacts']


def check_researched(items, fetcher=None):
    if not isinstance(items, list) or not 1 <= len(items) <= 10:
        raise ValueError('Submit one to ten contacts for source review.')
    checked = []
    rejected = []
    pages = {}
    reviewed = reviewed_sources()
    fetcher = fetcher or PublicFetcher()
    fields = {'name', 'company', 'role', 'email', 'source'}
    for index, item in enumerate(items):
        if not isinstance(item, dict) or item.keys() != fields or any(
                not isinstance(v, str) or not v.strip() or len(v) > 500 for v in item.values()):
            raise ValueError('Each contact requires name, company, role, email and source.')
        row = {k: v.strip() for k, v in item.items()}
        email = row['email'] = pipeline.email_key(row['email'])
        local, _, host = email.partition('@')
        url = row['source']
        parts = urlsplit(url)
        if (parts.scheme != 'https' or not parts.hostname or parts.username is not None or
                parts.port not in (None, 443) or not re.fullmatch(r'[a-z0-9._+-]+@[a-z0-9.-]+\.[a-z]{2,}', email)
                or enrich.is_role(local) or host in enrich.FREE):
            rejected.append({'index': index, 'reason': 'Use an official HTTPS page and named work address.'})
            continue
        if row in reviewed:
            method = 'independently reviewed directory'
        else:
            if (util.reg_domain(url) != util.reg_domain(host) or util.is_blocked(util.reg_domain(url)) or
                    not matches_identity(email, row['name'])):
                rejected.append({'index': index, 'reason': 'Name or institution domain needs independent review.'})
                continue
            if url not in pages:
                page = fetcher.get(url)
                pages[url] = extract.extract_page(page[1], page[0], extract.make_title_re(
                    [r['role'] for r in items if isinstance(r, dict) and isinstance(r.get('role'), str)])) if page else {}
            evidence = pages[url]
            named = any(person['name'].casefold() == row['name'].casefold() and
                        person['title'].casefold() == row['role'].casefold()
                        for person in evidence.get('people', []))
            published = any(entry['email'].casefold() == email and entry['method'] in PUBLISHED
                            for entry in evidence.get('emails', []))
            if not (named and published):
                rejected.append({'index': index, 'reason': 'Could not confirm name, role and address on this page.'})
                continue
            method = 'live directory check'
        checked.append(dict(row, email_source=url, signal=f"Published role: {row['role']} ({method})."))
    return checked, rejected


def confirm_evidence(rows, fetcher=None, *, researched=False):
    if not researched:
        return confirm_discovered(rows, fetcher)
    submitted = [{key: row[key] for key in ('name', 'company', 'role', 'email', 'source')} for row in rows]
    checked, rejected = check_researched(submitted, fetcher)
    if rejected or checked != rows:
        raise ValueError('Source review changed or expired. Preview the selected contacts again.')
