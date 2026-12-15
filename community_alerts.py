"""Native community notifications only; never fetch forum pages or guess clients.

Unknown templates are retained for review. A sender name is not a hiring company.
"""
import re
from urllib.parse import urlsplit, urlunsplit
from bs4 import BeautifulSoup
from additional_sources import normalize
from digest_sources import destination

SOURCES = {
    'Make community': ('community.make.com', 'https://community.make.com/c/hire-a-pro/hire-help/74'),
    'Airtable community': ('community.airtable.com', 'https://community.airtable.com/jobs-board-16'),
    'n8n community': ('community.n8n.io', 'https://community.n8n.io/c/jobs/13'),
}


MAIL_DOMAINS = {
    'Make community': 'make.discoursemail.com',
    'n8n community': 'n8n.discoursemail.com',
}


def sender_query(source):
    domains = [SOURCES[source][0]]
    if source in MAIL_DOMAINS:
        domains.append(MAIL_DOMAINS[source])
    return 'from:(' + ' OR '.join(domains) + ')'


def same_brief(first, second):
    """Cross-posts sometimes change the platform and title. Require shared client copy."""
    company = first.get('company', '').casefold()
    if (not company or company != second.get('company', '').casefold()
            or first['source'] == second['source']
            or first['engagement_track'] != 'Projects' or second['engagement_track'] != 'Projects'):
        return False
    def phrases(job):
        words = re.findall(r'\w+', job['description'].casefold())[:800]
        return {tuple(words[i:i+16]) for i in range(len(words)-15)}
    return len(phrases(first) & phrases(second)) >= 10


def parse_alert(html, source, subject='', posted_date=''):
    if re.match(r'\s*(?:re|fwd?):', subject, re.I):
        return [], True  # Replies do not become fresh opportunities.
    host = SOURCES[source][0]
    soup = BeautifulSoup(html, 'html.parser')
    airtable = source == 'Airtable community'
    preview = soup.get_text(' ', strip=True)
    if airtable and 'account has been succesfully activated' in preview:
        return [], True
    if not airtable:
        subject = re.sub(r'^ *(?:📣|n8n Community:)\s*| — Make Community$', '', subject, flags=re.I)
        subject = re.sub(r'^\[hiring\]\s*', 'Hiring: ', subject, flags=re.I)
    topic = re.search(r'posted a new topic ["“](.*?)["”] in the category ["“]Jobs Board["”]', preview, re.I)
    if airtable and topic:
        subject = topic[1]
    links = {}
    for link in soup.select('a[href]'):
        parts = destination(link['href'])
        if parts.hostname != host or parts.scheme != 'https':
            continue
        path = parts.path
        if host in {'community.make.com', 'community.n8n.io'}:
            if path.startswith('/t/jobs-category-guidelines-posting-and-applying/'):
                continue
            match = re.fullmatch(r'/t/[^/]+/\d+(?:/(\d+))?/?', path)
            if not match:
                continue
            if match[1] and match[1] != '1':
                return [], True
            path = re.sub(r'/1/?$', '', path) if match[1] else path.rstrip('/')
        elif topic and path == '/topic/show' and re.fullmatch(r'tid=\d+', parts.query) and link.get_text(strip=True).lower() == 'view topic':
            links['https://community.airtable.com/topic/show?' + parts.query] = subject
            continue
        elif not re.search(r'/jobs-board-16/[^/]+-\d+/?$', path):
            continue
        url = urlunsplit(('https', host, path, '', ''))
        label = link.get_text(' ', strip=True)
        if url not in links or len(label) > len(links[url]):
            links[url] = label
    if len(links) != 1:
        return [], False  # Digests/multiple topics need their actual template.
    url, label = next(iter(links.items()))
    title = re.sub(r'^\s*(?:\[[^]]+\]\s*)+', '', subject).strip() or label
    if re.search(r'\b(?:for hire|available for work|nearshore pricing|fixed-price checks and fixes|offering (?:my |our )?services)\b', title, re.I):
        return [], True
    body_node = soup.select_one('.post-wrapper, .post, .cooked, .content, article')
    body = (body_node or soup).get_text('\n', strip=True).replace('**', '')
    if not airtable:
        body = re.split(r'Replies are closed|Visit Topic|To unsubscribe from these emails', body)[0].strip()
    if not re.search(r'\b(?:iring|hiring|looking for|seeking|need|rfp|help wanted|contract opportunity|request for proposals|paid project)\b', title, re.I):
        if not airtable and not re.search(r"\b(?:we.re hiring|we are hiring|(?:i.m|we.re) looking for|we need)\b", body, re.I):
            return [], True
        if airtable:
            return [], False
    fields = {}
    for key, pattern in {'company': r'(?:company|organization|client)', 'salary': r'(?:budget|pay|rate|compensation)',
                         'location': r'(?:location(?:\s*/\s*time zone)?|eligibility)', 'employment_type': r'(?:engagement|employment|job) type'}.items():
        match = re.search(rf'^\s*{pattern}\s*:\s*(?:\n\s*)?([^\n]+)', body, re.I | re.M)
        if match:
            fields[key] = match[1].strip()[:500]
    if not airtable:
        owner = re.search(r'\bI (?:run|own|operate) ([A-Z][\w&-]*(?: [A-Z][\w&-]*){0,5})(?= in | based in |[.,!]\s)', preview)
        if owner and (not fields.get('company') or fields['company'].startswith(owner[1] + ',')):
            fields['company'] = owner[1]
        remote = re.search(r'\bremote\b(?:\s*[-,–—:]\s*[^)]+)?', title, re.I)
        if remote:
            fields.setdefault('location', remote[0])
        if re.search(r'\bfreelance\b', title + ' ' + body[:350], re.I):
            fields.setdefault('employment_type', 'Freelance')
        if re.search(r'\bfixed[- ]price\b', title, re.I):
            price = re.search(r'\$\d[\d,]*(?:\s*[-–]\s*\$?\d[\d,]*)?', title)
            if price:
                fields.setdefault('salary', 'Fixed price ' + price[0])
    if airtable and topic:
        employer = re.search(r'\b(?:I own and operate|hiring manager (?:at|for))\s+([\w& .-]{2,60}?)\s*[.!]\s', preview)
        if employer and not re.match(r'(?:a|an|the|our|this)\b', employer[1], re.I):
            fields.setdefault('company', employer[1].strip())
        if not re.search(r'\bhiring\b', title, re.I) and re.search(r"\bwe.re hiring\b", preview, re.I):
            title = re.sub(r'^iring:', 'Hiring:', title)
    if 'salary' not in fields:
        fixed = re.search(r'\bfixed prices?, not hourly[^\n]{0,200}', body, re.I)
        if fixed:
            fields['salary'] = fixed[0]
    rate = re.search(r'\$\s*\d+(?:\s*[-–]\s*\$?\d+)?\s*(?:/hr|/hour|per hour)', preview, re.I)
    if rate:
        fields.setdefault('salary', rate[0])
    job = normalize(dict(source=source, title=title, url=url, description=body[:30000],
                         posted_date=posted_date, **fields))
    job['metadata_source'] = 'Community email notification'
    job['source_flags'] = ['Email notification only; verify original topic date, client, scope and availability in Claude']
    return [job], True
