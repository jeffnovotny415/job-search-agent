"""Free screening of listing metadata. Full job vetting belongs to stage two."""
import base64
import json
import math
import re
from urllib.parse import unquote, urlsplit, urljoin

from bs4 import BeautifulSoup
from geographic_filters import foreign_currency, foreign_location


def clean(value):
    return ' '.join(str(value or '').split())


def email_html(payload):
    if payload.get('mimeType') == 'text/html' and payload.get('body', {}).get('data'):
        return base64.urlsafe_b64decode(payload['body']['data'] + '==').decode('utf-8', errors='replace')
    return '\n'.join(filter(None, (email_html(part) for part in payload.get('parts', []))))


def idealist_url(href):
    decoded = unquote(href or '')
    match = re.search(r'(?:www\.)?idealist\.org/en/(?:nonprofit-job|consultant-job|business-job|government-job|job)/[a-f0-9]{32}[^\s?#<>]*', decoded)
    return 'https://www.' + match[0].removeprefix('www.') if match else ''


def parse_idealist_html(html):
    """Job-card paragraph boundaries preserve employer, pay, and location for free."""
    soup = BeautifulSoup(html, 'html.parser')
    jobs = {}
    for link in soup.select('a[href]'):
        url = idealist_url(link['href'])
        if not url:
            continue
        container = link.find_parent('p')
        if not container:
            continue
        urls = {idealist_url(a['href']) for a in container.select('a[href]') if idealist_url(a['href'])}
        if urls != {url}:
            continue
        lines = [clean(s) for s in container.stripped_strings if clean(s)]
        title = clean(link.get_text(' ', strip=True))
        if not title or title not in lines:
            continue
        remaining = lines[lines.index(title) + 1:]
        if not remaining:
            continue
        company = remaining[0]
        pay = next((line for line in remaining[1:] if re.search(r'\$|\b(?:USD|CAD|EUR|GBP)\b', line)), 'Not listed')
        location = clean(' '.join(line for line in remaining[1:] if line != pay)) or 'Not specified'
        jobs[url] = {'title': title, 'company': company, 'url': url, 'salary': pay,
                     'location': location, 'employment_type': 'contract' if '/consultant-job/' in url else 'part-time' if re.search(r'part[- ]time', title, re.I) else '',
                     'description': '', 'source': 'Idealist (Gmail alert)', 'metadata_source': 'Email listing'}
    expected = sum(int(n) for n in re.findall(r'(\d+) new results? found for this search', soup.get_text(' ', strip=True)))
    # A repeated listing in several saved searches is still one job.
    link_count = sum(1 for link in soup.select('a[href]') if idealist_url(link['href']))
    complete = bool(jobs) and (not expected or link_count == expected) and len(jobs) == len({idealist_url(a['href']) for a in soup.select('a[href]') if idealist_url(a['href'])})
    return list(jobs.values()), complete


def parse_wellfound_html(html):
    soup = BeautifulSoup(html, 'html.parser')
    jobs = []
    promoted = 0
    for link in soup.select('a[href]'):
        if link.get_text(' ', strip=True).lower() not in {'learn more', 'view job'}:
            continue
        parts = urlsplit(link['href'])
        host = parts.hostname
        if parts.scheme != 'https' or parts.username or not re.match(r'^/(?:s/c/|jobs/\d+)', parts.path):
            continue
        if host not in {'links.wellfound.com', 'wellfound.com', 'www.wellfound.com'}:
            continue
        for table in link.find_parents('table'):
            lines = [clean(s) for s in table.stripped_strings if clean(s)]
            employer_index = next((i for i, s in enumerate(lines) if 'Employees' in s), None)
            more = [a for a in table.select('a[href]') if a.get_text(' ', strip=True).lower() in {'learn more', 'view job'}]
            if employer_index is None or len(more) != 1 or not lines:
                continue
            # Templates can put '/ 11-50 Employees' in its own span or after the name.
            company = clean(lines[employer_index].split('/')[0])
            if not company and employer_index > 1:
                company = lines[employer_index - 1]
            if not company or company == lines[0]:
                continue
            promoted += int('Promoted' in lines)
            details = clean(' '.join(lines[employer_index + 1:]))
            segments = [clean(s) for s in details.split('|') if clean(s)]
            salary = next((s for s in segments if re.search(r'\$|\bUSD\b', s)), 'Not listed')
            # Location lies immediately before the experience field in both sampled templates.
            experience = next((i for i, s in enumerate(segments) if re.search(r'years? of exp|no experience required', s, re.I)), None)
            location = segments[experience - 1] if experience and segments[experience - 1] != salary else 'Not specified'
            jobs.append({'title': lines[0], 'company': company, 'url': link['href'],
                         'salary': salary, 'location': location,
                         'employment_type': 'part-time' if re.search(r'part[- ]time', details, re.I) else 'contract' if re.search(r'\bcontract\b', details, re.I) else '',
                         'description': '', 'source': 'Wellfound (Gmail alert)', 'metadata_source': 'Email listing'})
            break
    expected = re.search(r'found\s+(\d+)\s+new jobs?', soup.get_text(' ', strip=True))
    return jobs, bool(expected and int(expected[1]) in {len(jobs), len(jobs) - promoted})


def posted_pay(value):
    """Return upper offered pay, period, currency, and whether an upper bound exists."""
    text = clean(value)
    try:
        structured = value if isinstance(value, dict) else json.loads(text)
    except (ValueError, TypeError):
        structured = None
    if isinstance(structured, dict):
        amount = structured.get('value', structured)
        if isinstance(amount, dict):
            raw = numeric_amount(amount.get('maxValue', amount.get('value', amount.get('minValue'))))
            period = str(amount.get('unitText', '')).lower()
            period = 'hour' if period in {'hour', 'hourly'} else 'year' if period in {'year', 'annual'} else ''
            if raw is not None:
                return raw, period, clean(structured.get('currency', 'unknown')).upper(), 'maxValue' in amount or 'value' in amount
        return None, '', '', False
    text = re.split(r'[|•]', text)[0]
    foreign = re.search(r'\b(CAD|AUD|EUR|GBP|INR)\b|C\$|A\$|€|£', text, re.I)
    currency = foreign[0].upper() if foreign else 'USD' if re.search(r'\$|\bUSD\b', text, re.I) else 'unknown'
    amounts = re.findall(r'(\d[\d,]*(?:\.\d+)?)\s*([kK]?)', text)
    if not amounts:
        return None, '', currency, False
    values = [float(n.replace(',', '')) * (1000 if k else 1) for n, k in amounts]
    if any(k for _, k in amounts):
        values = [v * 1000 if v < 1000 else v for v in values]
    upper = max(values)
    period = 'hour' if re.search(r'/\s*(?:hr|hour)|\b(?:hourly|per hour)\b', text, re.I) else 'year' if upper >= 10000 or re.search(r'year|annual|annum', text, re.I) else ''
    has_upper = not re.search(r'\bat least\b|\bfrom\b|\+\s*$', text, re.I)
    return upper, period, currency, bool(has_upper)


def numeric_amount(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(str(value).replace(',', ''))
        return number if math.isfinite(number) and number >= 0 else None
    except (ValueError, TypeError):
        return None


def structured_value(value):
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def country_name(place):
    address = place.get('address') if isinstance(place, dict) else None
    country = address.get('addressCountry') if isinstance(address, dict) else None
    return clean(country.get('name') if isinstance(country, dict) else country).upper()


def display_location(value):
    obj = structured_value(value)
    if not obj:
        return clean(value) or 'Not specified'
    places = obj.get('jobLocation') or []
    places = places if isinstance(places, list) else [places]
    labels = []
    for place in places:
        address = place.get('address', {}) if isinstance(place, dict) else {}
        if isinstance(address, dict):
            label = ', '.join(filter(None, [clean(address.get('addressLocality')),
                                           clean(address.get('addressRegion')), country_name(place)]))
            if label and label not in labels:
                labels.append(label)
    restrictions = obj.get('applicantLocationRequirements') or []
    restrictions = restrictions if isinstance(restrictions, list) else [restrictions]
    applicants = ', '.join(clean(x.get('name')) for x in restrictions if isinstance(x, dict) and x.get('name'))
    if 'TELECOMMUTE' in str(obj.get('jobLocationType', '')).upper():
        labels.append('Remote' + (f' ({applicants} applicants)' if applicants else ''))
    elif applicants:
        labels.append(f'Applicants: {applicants}')
    if obj.get('listingLocation') and obj['listingLocation'] not in labels:
        labels.append(clean(obj['listingLocation']))
    return ' · '.join(labels) or 'Location needs verification'


def display_pay(value):
    obj = structured_value(value)
    if not obj:
        return clean(value) or 'Not listed'
    amount = obj.get('value', obj)
    if not isinstance(amount, dict):
        return 'Pay needs verification'
    upper, period, currency, bounded = posted_pay(obj)
    if upper is None:
        return 'Pay needs verification'
    lower = numeric_amount(amount.get('minValue'))
    prefix = '$' if currency == 'USD' else currency + ' '
    number = lambda n: f'{n:,.2f}'.rstrip('0').rstrip('.')
    pay = f'{prefix}{number(upper)}'
    if lower is not None and lower < upper:
        pay = f'{prefix}{number(lower)}–{pay}'
    if not bounded:
        pay = 'From ' + pay
    return pay + ({'year':'/yr', 'hour':'/hr'}.get(period, ' (period not specified)'))


def screen_metadata(job, annual_floor=90000, contract_floor=50):
    flags = []
    checks = {'title': 'Plausible first-pass match'}
    location = json.dumps(job['location']) if isinstance(job.get('location'), dict) else clean(job.get('location'))
    lower = location.lower()
    remote = bool(re.search(r'\bremote\b|telecommute|telecommuting|telecommute', lower))
    office = bool(re.search(r'\bhybrid\b|\bon[ -]?site\b|\bin[ -]person\b', lower))
    alternative = bool(re.search(r'(?:onsite|on-site|hybrid)\s+(?:or|/)\s+remote|remote\s+(?:or|/)\s+(?:onsite|on-site|hybrid)', lower))
    negated_office = bool(re.search(r'not (?:hybrid|on[ -]?site)|no (?:hybrid|on[ -]?site) requirement|hybrid optional', lower))
    if re.search(r'(?:^|[\[(,|–—:\s-])(?:hybrid|on[- ]?site|in[- ]office|not remote)(?:$|[\]),|–—:]| only\b)', job.get('title',''), re.I):
        return {'stage': 'first-pass', 'decision': 'skip', 'reason': 'Title requires hybrid/on-site work', 'flags': [], 'checks': checks}
    if (office and not alternative and not negated_office) or re.search(r'\bnot remote\b|\bno remote\b', lower):
        return {'stage': 'first-pass', 'decision': 'skip', 'reason': 'Listing explicitly requires hybrid/on-site work', 'flags': [], 'checks': checks}
    checks['remote'] = 'Listed as remote' if remote and not office else 'Needs verification'
    if checks['remote'] == 'Needs verification':
        flags.append('Verify fully remote eligibility; listing is missing or conflicting')
    country = foreign_location(job.get('location'))
    if country:
        return {'stage': 'first-pass', 'decision': 'skip', 'reason': f'Listing includes a non-US country: {country}', 'flags': [], 'checks': checks}
    checks['location'] = location or 'Not specified'
    if not re.search(r'\bunited states\b|\bu\.?s\.?a?\b|\bworldwide\b|\beverywhere\b', lower):
        flags.append('Verify geographic eligibility for a northeastern US applicant')
    pay = json.dumps(job['salary']) if isinstance(job.get('salary'), dict) else clean(job.get('salary')) or 'Not listed'
    currency = foreign_currency(pay)
    if currency:
        return {'stage': 'first-pass', 'decision': 'skip', 'reason': f'Listed compensation is not USD: {currency}', 'flags': [], 'checks': checks}
    upper, period, currency, bounded = posted_pay(pay)
    employment = clean(job.get('employment_type')) + ' ' + job.get('title', '')
    part_time = bool(re.search(r'part[- _]?time', employment, re.I))
    contract = '/consultant-job/' in job.get('url', '') or bool(re.search(r'\bcontract(?:or)?\b|\bfreelance\b|\b1099\b', employment, re.I))
    checks['salary'] = pay
    reason = None
    if upper is None or not period or currency != 'USD':
        flags.append('Verify pay, currency, and pay period')
    elif period == 'hour' and contract:
        if bounded and upper < contract_floor:
            reason = f'Contract rate tops out below ${contract_floor}/hour'
    elif part_time:
        flags.append('Part-time pay exception; verify hours and total compensation')
    elif period == 'year' and not contract:
        if bounded and upper < annual_floor:
            reason = f'Listed salary tops out below ${annual_floor:,.0f}/year'
    elif period == 'hour':
        if bounded and upper < contract_floor:
            reason = f'Hourly rate tops out below ${contract_floor}/hour; no part-time exception stated'
        flags.append(f'Hourly role: verify employment type; contracts require ${contract_floor}/hour')
        if bounded and upper < contract_floor:
            flags.append('Rate below contract floor; may qualify only as part-time employment')
    else:
        flags.append(f'Contract pay needs conversion to verify ${contract_floor}/hour floor')
    if upper is not None and not bounded:
        flags.append('Pay upper bound not stated; verify the attainable offer')
    if not job.get('company') or job['company'].lower() in {'unknown', 'see posting'}:
        flags.append('Employer name needs verification')
    return {'stage': 'first-pass', 'decision': 'skip' if reason else 'pass',
            'reason': reason or 'Title and available listing metadata passed the first screen',
            'flags': flags, 'checks': checks}


def extract_listing_metadata(html, expected_title='', page_url=''):
    """Read factual JSON-LD fields and JD text for free deterministic screening."""
    from job_quality import titles_match
    def objects(value):
        if isinstance(value, dict):
            yield value
            for child in value.values():
                yield from objects(child)
        elif isinstance(value, list):
            for child in value:
                yield from objects(child)
    soup = BeautifulSoup(html, 'html.parser')
    candidates = []
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            for obj in objects(json.loads(script.get_text())):
                kind = obj.get('@type')
                if kind == 'JobPosting' or isinstance(kind, list) and 'JobPosting' in kind:
                    candidates.append(obj)
        except (ValueError, TypeError):
            continue
    matches = [obj for obj in candidates if titles_match(expected_title, obj.get('title'))]
    obj = matches[0] if len(matches) == 1 else candidates[0] if len(candidates) == 1 else None
    heading = soup.select_one('main h1, h1')
    visible_title = clean(heading.get_text(' ', strip=True)) if heading else ''
    host = urlsplit(page_url).hostname or ''
    # Some boards omit JobPosting JSON-LD. Scope all fallbacks to a matching heading.
    heading_matches = bool(visible_title and expected_title and (
        titles_match(expected_title, visible_title) or
        (len(expected_title) >= 15 and visible_title.casefold().startswith(expected_title.casefold()))))
    if not obj and not heading_matches:
        return {}
    obj = obj or {}
    org = obj.get('hiringOrganization') or {}
    location = {k: obj[k] for k in ('jobLocation', 'jobLocationType', 'applicantLocationRequirements') if k in obj}
    result = {'title': clean(obj.get('title')) or visible_title, 'company': clean(org.get('name')) if isinstance(org, dict) else '',
              'employment_type': clean(obj.get('employmentType')),
              'metadata_source': 'Listing structured data'}
    if location:
        result['location'] = json.dumps(location, ensure_ascii=False)
    if obj.get('baseSalary'):
        result['salary'] = json.dumps(obj['baseSalary'], ensure_ascii=False)
    if isinstance(obj.get('description'), str) and obj['description'].strip():
        result['description'] = BeautifulSoup(obj['description'], 'html.parser').get_text(' ', strip=True)
        result['description_verified'] = True
    # These sources truncate JSON-LD or omit a separate benefits/eligibility section.
    # Use only the matching posting's known container, never related-job page text.
    if heading and (heading_matches or titles_match(obj.get('title'), visible_title)):
        sections = soup.select('article .prose') if host == 'remoteimpact.org' else []
        if host in {'idealist.org', 'www.idealist.org'}:
            sections = soup.select('main')
        if is_employer_job_url(page_url):
            sections = soup.select('#content, .job__description, .posting-page .content')
        if sections:
            visible = ' '.join(section.get_text(' ', strip=True) for section in sections)
            result['description'] = result.get('description', '') + '\n' + visible
            result['description_verified'] = True
    if host == 'remoteimpact.org' and heading and (heading_matches or titles_match(obj.get('title'), visible_title)):
        for label in soup.select('main dt'):
            if clean(label.text).rstrip(':').lower() == 'compensation':
                value = label.find_next_sibling('dd')
                if value and re.search(r'[$€£]|\b(?:USD|CAD|EUR|GBP)\b', value.text):
                    result['salary'] = clean(value.text)
                    break
        for link in soup.select('main a[href]'):
            if link.get('data-track') == 'apply_click':
                target = urljoin(page_url, link['href'])
                if urlsplit(target).hostname == host and urlsplit(target).path == urlsplit(page_url).path.rstrip('/') + '/go/':
                    result['employer_redirect'] = target
                    break
    # Only canonical structured URLs or labelled application links qualify. Never
    # collect arbitrary ATS links from related-job cards or a footer.
    links = [obj.get('url', '')]
    links += [urljoin(page_url, a['href']) for a in soup.select('main a[href], article a[href]')
              if re.search(r'apply|original posting|company site', a.get_text(' ', strip=True), re.I)]
    employer_links = list(dict.fromkeys(url for url in links if is_employer_job_url(url)))
    if len(employer_links) == 1:
        result['employer_url'] = employer_links[0]
    elif is_employer_job_url(page_url):
        result['employer_url'] = page_url
    return {k: v for k, v in result.items() if v}


def is_employer_job_url(url):
    parsed = urlsplit(url or '')
    if parsed.scheme != 'https' or parsed.username or parsed.password:
        return False
    return bool((parsed.hostname in {'boards.greenhouse.io', 'job-boards.greenhouse.io', 'boards.eu.greenhouse.io'} and
                 re.search(r'/jobs/\d+', parsed.path)) or
                (parsed.hostname in {'jobs.lever.co', 'jobs.ashbyhq.com'} and len(parsed.path.strip('/').split('/')) == 2))


def explicit_description_exclusions(text, location=''):
    """Narrow requirements, not the legacy scorer's broad warning keywords."""
    hits = []
    # A negation/optional statement never supplies evidence of a requirement.
    for sentence in re.split(r'(?<=[.!?;])\s+|\n+', text or ''):
        sentence = clean(sentence).lower()
        # Split independent clauses so 'no sponsorship, but travel is required'
        # can still provide positive travel evidence.
        for clause in re.split(r'\bbut\b|\bhowever\b', sentence):
            def positive(pattern):
                for match in re.finditer(pattern, clause):
                    before = clause[max(0, match.start() - 60):match.start()]
                    after = clause[match.end():match.end() + 45]
                    if re.search(r'\b(?:no|not|never|without)\b', match[0]):
                        continue
                    if re.search(r'\b(?:no|not|never|without)\b[^,;:.]{0,50}$', before):
                        continue
                    if re.match(r'\s*(?:is |are |will be )?(?:not required|optional|not necessary|not expected)', after):
                        continue
                    return True
                return False
            office = (r'\b(?:work from home|wfh)(?:\s*\(wfh\))? (?:option )?(?:is )?(?:available |allowed )?(?:only )?(?:one|two|three|four|[1-4]) days? (?:per|a) week\b',
                      r'\bhybrid (?:work|working)\s*:?$',
                      r'\brequire[sd]?\s+(?:regular\s+)?on[- ]?site presence\b',
                      r'\b(?:will|must)\s+(?:regularly\s+)?work\b.{0,45}\bat (?:the|our) office\b',
                      r'\bhybrid (?:work )?(?:schedule|role|position|arrangement)\b',
                      r'\b(?:fully |full[- ]time[, ]+)?on[- ]?site (?:role|position|work)\b',
                      r'\b(?:role|position) (?:is|will be) (?:fully )?on[- ]?site\b',
                      r'\b(?:must|required to|expected to) (?:work|be|come) (?:from |in |into |at )?(?:our |the )?office\b',
                      r'\b\d+ days? (?:a|per) week (?:in|at) (?:the |our )?office\b',
                      r'\bin[- ]office\b.{0,40}\b(?:days? (?:a|per) week|monday|tuesday|wednesday|thursday|friday)\b',
                      r'\bmonday\s*(?:through|to|[-–])\s*friday\b.{0,40}\b(?:office|on[- ]?site)\b')
            optional_remote = re.search(r'\b(?:onsite|on-site|hybrid)\s+(?:or|/)\s+remote|\bremote\s+(?:or|/)\s+(?:onsite|on-site|hybrid)', clause)
            if not optional_remote and any(positive(p) for p in office):
                hits.append('Explicit hybrid/on-site work requirement')
            if positive(r'\b(?:requires?|required|must|expected to)\b.{0,35}\b(?:regular|extensive|frequent) travel\b') or positive(r'\b(?:regular|extensive|frequent) travel\b.{0,25}\b(?:required|expected)\b'):
                hits.append('Regular/extensive travel required')
            for match in re.finditer(r'\btravel\b[^.;]{0,35}?(\d+(?:\.\d+)?)\s*(?:[-–]\s*(\d+(?:\.\d+)?)\s*)?%', clause):
                if max(float(match[1]), float(match[2] or match[1])) > 10 and positive(re.escape(match[0])):
                    hits.append('Listed travel exceeds 10%')
            for match in re.finditer(r'\b(\d+(?:\.\d+)?)\s*(?:[-–]\s*(\d+(?:\.\d+)?)\s*)?%\s+(?:required\s+)?travel\b', clause):
                if max(float(match[1]), float(match[2] or match[1])) > 10 and positive(re.escape(match[0])):
                    hits.append('Listed travel exceeds 10%')
            percent = r'\b(\d+(?:\.\d+)?)\s*(?:[-–]\s*(\d+(?:\.\d+)?)\s*)?%'
            for match in re.finditer(percent + r'[^.;%]{0,100}\b(?:in the field|on[- ]site|onsite|site visits|field work|visiting projects|customer sites)\b', clause):
                if max(float(match[1]), float(match[2] or match[1])) > 10 and positive(re.escape(match[0])):
                    hits.append('Listed field/site work exceeds 10%')
            for match in re.finditer(percent + r'\s*(?:(?:of (?:the |your |our )?(?:time|role|work)|is|will be|spent|dedicated|allocated|on|in|to|approximately)\s+)*\b(?:sales|business development)\b', clause):
                if max(float(match[1]), float(match[2] or match[1])) >= 25 and positive(re.escape(match[0])):
                    hits.append('Listed sales/business development share is at least 25%')
            if positive(r'\b(?:task[- ]based compensation|(?:paid|pay|compensation is) per task|per[- ]task (?:pay|compensation|payment)|ai training tasks|benchmark tasks)\b') or positive(r'\$\s*\d+(?:\.\d+)?\s*(?:per task|/task)\b'):
                hits.append('Task-based gig compensation/work')
            if positive(r'\bcalifornia residents only\b') or positive(r'\bunable to (?:offer employment|hire)\b.{0,45}\bnon[- ]california residents\b'):
                hits.append('California residency required')
            if positive(r'\blocal candidates only\b') and re.search(r'\b(?:california|san francisco|bay area|san diego|los angeles)\b', display_location(location).lower() + ' ' + clause):
                hits.append('Local candidates required')
            # Ownership of customer revenue, rather than a neighboring team's name.
            if positive(r'\b(?:manage[sd]?|own[sd]?|responsible for)\b.{0,60}\b(?:(?:account|customer|client) renewals?|upselling|sales quotas?)\b') or positive(r'\baccounts?\b.{0,30}\bthrough (?:to )?renewal\b'):
                hits.append('Role owns customer accounts/renewals')
            elif positive(r'\bown\b.{0,35}\brelationship\b.{0,65}\b(?:client|customer|utility) accounts\b'):
                hits.append('Role owns customer accounts/renewals')
    return list(dict.fromkeys(hits))
