"""Daily public job boards. Fetch Greenhouse descriptions only for likely matches."""
import json
import re
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit

import additional_sources as sources
import nten_source as n
import role_screen
from engagement import service_signal
from first_pass import screen_metadata
from job_quality import parse_date

GREENHOUSE = """affirm airbnb airtable algolia alloy artofproblemsolving asana braze calendly
chime circleci cloudflare codeorg codepath customerio databricks datacamp datadog discord donorschoose
doordashusa dropbox duolingo edreports energyhub fastly fivetran flexport gitlab givewell grafanalabs
gusto healthie hubspotjobs instacart intercom khanacademy launchdarkly mixpanel modernhealth newsela
okta pagerduty reddit samsara smarterdx stripe toast twilio wikimedia zscaler""".split()
LEVER = {'15five': '15Five', 'brilliant': 'Brilliant', 'includedhealth': 'Included Health', 'lyrahealth': 'Lyra Health'}
MISSION = {'codeorg', 'codepath', 'donorschoose', 'edreports', 'givewell', 'khanacademy', 'wikimedia'}
BASE = 'https://boards-api.greenhouse.io/v1/boards/'


def candidate(row, slug):
    lever = slug in LEVER
    title = row['text'] if lever else row['title']
    location = row['categories'].get('location', '') if lever else row['location']['name']
    workplace = (row.get('workplaceType') or '').lower()
    if workplace in {'hybrid', 'onsite'}:
        return
    if workplace == 'remote' and not re.search(r'\bremote\b', location, re.I):
        location = 'Remote ' + location
    url = row['hostedUrl'] if lever else row['absolute_url']
    job = dict(source='Lever' if lever else 'Greenhouse', direct_board=True, mission_board=slug in MISSION,
               title=title, company=LEVER[slug] if lever else row['company_name'].strip(), url=url,
               location=location, employment_type=row.get('categories', {}).get('commitment', ''),
               posted_date=row.get('first_published') or '', expires_at=row.get('application_deadline') or '')
    if urlsplit(url).scheme != 'https' or not re.search(r'\bremote\b', location + ' ' + title, re.I):
        return
    published = parse_date(job['posted_date'])
    if published and published < datetime.now(timezone.utc) - timedelta(days=30):
        job['source_flags'] = ['Older opening still on employer board — confirm active hiring']
    if not (role_screen.commercial_match(title) or service_signal(job) or
            (slug in MISSION and role_screen.plausible(title) and not re.search(r'\b(?:engineer|trust & safety)\b', title, re.I))):
        return
    if re.search(r'\b(?:US|USA)\s*[-:]\s*(?:Washington DC|Boston|San Francisco|Los Angeles|Chicago|Seattle|Austin)\b',location,re.I) and 'NJ' not in location:
        return
    if screen_metadata(job)['decision'] == 'skip' or sources.expired(job):
        return
    if lever:
        job['description'] = sources.text('\n'.join([row.get('description', '')] +
            [item['content'] for item in row.get('lists', [])] + [row.get('additional', '')]))
        pay = row.get('salaryRange') or {}
        if pay.get('max') and pay.get('interval') in {'per-year-salary', 'per-hour-wage'}:
            unit = 'year' if 'year' in pay['interval'] else 'hour'
            job['salary'] = f"{pay.get('currency','')} {pay.get('min','')}–{pay['max']}/{unit}"
    return job


def crawl(cache, save, client=None, now=None):
    today = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo('America/New_York')).date().isoformat()
    client = client or n.PoliteClient()
    jobs, health = [], {}
    for slug in sorted(GREENHOUSE + list(LEVER), key=lambda s: s not in MISSION):
        key = 'board:v1:' + slug
        prior = cache.get(key, {})
        if prior.get('date') == today:
            jobs.extend(prior['jobs'])
            health[slug] = prior['health']
            continue
        state = {'date': today, 'jobs': [], 'health': {'healthy': True, 'listed': 0}}
        stats = state['health']
        try:
            if slug in LEVER:
                rows = json.loads(client.get(f'https://api.lever.co/v0/postings/{slug}?mode=json'))
            else:
                rows = json.loads(client.get(BASE + slug + '/jobs'))['jobs']
            if not isinstance(rows, list):
                raise ValueError('Invalid listings')
            stats['listed'] = len(rows)
            for row in rows:
                job = candidate(row, slug)
                if not job:
                    continue
                if slug not in LEVER:
                    try:
                        data = json.loads(client.get(BASE + slug + '/jobs/' + str(int(row['id'])) + '?pay_transparency=true'))
                        job['description'] = sources.text(data['content'])
                        bands = data.get('pay_input_ranges') or []
                        local = [b for b in bands if re.search(r'\b(?:New Jersey|NJ)\b', b.get('title') or '', re.I)]
                        if len(local) == 1:
                            bands = local
                        if len(bands) == 1 and bands[0].get('max_cents') and bands[0].get('currency_type') == 'USD':
                            band = bands[0]
                            if band['max_cents'] >= 1000000:
                                job['salary'] = f"USD {band['min_cents']/100:g}–{band['max_cents']/100:g}/year"
                    except Exception as exc:
                        stats.update(healthy=False, detail_error=type(exc).__name__)
                        job['description'] = ''
                        job['source_flags'] = ['Employer detail unavailable — check original posting']
                state['jobs'].append(sources.normalize(job))
        except Exception as exc:
            stats.update(healthy=False, error=type(exc).__name__)
        stats['matched'] = len(state['jobs'])
        cache[key] = state
        health[slug] = stats
        jobs.extend(state['jobs'])
    save()
    return jobs, health
