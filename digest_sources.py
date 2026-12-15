"""First-pass digest links. Decode known destinations locally without following trackers."""
import re
from email.utils import parseaddr
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup
from first_pass import clean


def is_alert(email):
    """Exclude automated listing notices from paid application-status checks."""
    address = parseaddr(email.get('from') or '')[1].casefold()
    domain = address.partition('@')[2]
    subject = email.get('subject', '').casefold()
    if domain in {'n8n.discoursemail.com', 'make.discoursemail.com'}:
        return 'n8n community:' in subject or 'make community' in subject
    return (address == 'jobalerts-noreply@linkedin.com'
            or (address == 'jobs-noreply@linkedin.com' and ('similar' in subject or 'new job' in subject
                 or 'jobs picked for you' in email.get('snippet','').casefold()))
            or (address == 'noreply@builtin.com' and 'job matches' in subject)
            or (domain in {'wellfound.com', 'hi.wellfound.com'} and 'new job' in subject)
            or (domain in {'idealist.org', 'mail.idealist.org'} and 'new listings match' in subject)
            or (domain in {'community.airtable.com', 'airtable.com'} and 'new topic' in subject))


def status_signal(email):
    """A Watching lead has no known application. Look for actual recruiting context."""
    text = ' '.join(email.get(key) or '' for key in ('subject', 'snippet', 'from'))
    return bool(re.search(r'\b(?:applied|application|applicant|applying|interview\w*|candidacy|candidate|'
                          r'recruit\w*|hiring|position|next steps|screening|schedule a call|your resume|'
                          r'moving forward|move forward|job offer|take[- ]home|assessment|greenhouse|lever|'
                          r'ashbyhq|myworkday|applytojob|smartrecruiters)\b', text, re.I))


def destination(url):
    parts = urlsplit(url)
    if parts.scheme == 'https' and (parts.hostname or '').endswith('.awstrack.me'):
        match = re.match(r'^/L\d+/(https:%2F%2F[^/]+)', parts.path, re.I)
        if match:
            parts = urlsplit(unquote(match[1]))
    return parts


def parse_digest(html, source):
    jobs = {}
    expected = set()
    for link in BeautifulSoup(html, 'html.parser').select('a[href]'):
        parts = destination(link['href'])
        if parts.scheme != 'https' or parts.username or parts.password:
            continue
        lines = [clean(x) for x in link.stripped_strings if clean(x)]
        if source == 'LinkedIn':
            match = re.fullmatch(r'/(?:comm/)?jobs/view/(\d+)/?', parts.path)
            if parts.hostname not in {'linkedin.com', 'www.linkedin.com'} or not match or link.find_parent(['h1', 'h2']):
                continue
            url = 'https://www.linkedin.com/jobs/view/' + match[1] + '/'
            if not lines or re.match(r'Jobs similar to|See all|View all', lines[0], re.I):
                continue
            expected.add(url)
            if len(lines) < 2 or ' · ' not in lines[1]:
                continue
            title = lines[0]
            company, location = lines[1].rsplit(' · ', 1)
        else:
            if parts.hostname not in {'builtin.com', 'www.builtin.com'} or not re.fullmatch(r'/job/(?:[\w-]+/)?\d+/?', parts.path):
                continue
            url = 'https://builtin.com' + parts.path.rstrip('/')
            expected.add(url)
            if len(lines) < 3:
                continue
            company, title = lines[:2]
            location = ' '.join(x for x in lines[2:] if not re.search(r'[$£€]|USD|CAD', x))
        if not company.strip() or not title.strip():
            continue
        pay = next((x for x in lines[2:] if re.search(r'[$£€]|USD|CAD', x)), 'Not listed')
        jobs[url] = dict(source=source + ' (Gmail alert)', company=company.strip(), title=title,
                         location=location, salary=pay, url=url, description='', employment_type='',
                         metadata_source='Email listing; verify original posting')
    return list(jobs.values()), bool(expected) and expected == jobs.keys()
