"""Native community notifications only; never fetch forum pages or guess clients.

Unknown templates are retained for review. Real account alert validation is still
needed after subscriptions are enabled; a sender name is not a hiring company.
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


def parse_alert(html, source, subject='', posted_date=''):
    if re.match(r'\s*(?:re|fwd?):', subject, re.I):
        return [], True  # Replies do not become fresh opportunities.
    host = SOURCES[source][0]
    soup = BeautifulSoup(html, 'html.parser')
    airtable = source == 'Airtable community'
    preview = soup.get_text(' ', strip=True)
    if airtable and 'account has been succesfully activated' in preview:
        return [], True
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
    body_node = soup.select_one('.post, .cooked, .content, article')
    body = (body_node or soup).get_text('\n', strip=True)
    if not re.search(r'\b(?:iring|hiring|looking for|seeking|need|rfp|help wanted|contract opportunity|request for proposals|paid project)\b', title, re.I):
        return [], False
    fields = {}
    for key, pattern in {'company': r'(?:company|organization|client)', 'salary': r'(?:budget|pay|rate|compensation)',
                         'location': r'(?:location|eligibility)', 'employment_type': r'(?:engagement|employment|job) type'}.items():
        match = re.search(rf'^\s*{pattern}\s*:\s*(?:\n\s*)?([^\n]+)', body, re.I | re.M)
        if match:
            fields[key] = match[1].strip()[:500]
    if airtable and topic:
        employer = re.search(r'\b(?:I own and operate|hiring manager (?:at|for))\s+([\w& .-]{2,60}?)\s*[.!]\s', preview)
        if employer and not re.match(r'(?:a|an|the|our|this)\b', employer[1], re.I):
            fields.setdefault('company', employer[1].strip())
        if not re.search(r'\bhiring\b', title, re.I) and re.search(r"\bwe.re hiring\b", preview, re.I):
            title = re.sub(r'^iring:', 'Hiring:', title)
    rate = re.search(r'\$\s*\d+(?:\s*[-–]\s*\$?\d+)?\s*(?:/hr|/hour|per hour)', preview, re.I)
    if rate:
        fields.setdefault('salary', rate[0])
    job = normalize(dict(source=source, title=title, url=url, description=body[:30000],
                         posted_date=posted_date, **fields))
    job['source_flags'] = ['Email notification only; verify original topic date, client, scope and availability in Claude']
    return [job], True
