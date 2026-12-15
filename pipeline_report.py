"""Seven-day activity by discovery source, using actual Trello events."""
import re
from collections import defaultdict
from datetime import timedelta

from engagement import project_card
from job_quality import parse_date

COLUMNS = ('Leads', 'Applied', 'Interview', 'Proposals', 'Won', 'Paid')


def summarize(cards, actions, since):
    by_id = {card['id']: card for card in cards}
    groups = defaultdict(lambda: defaultdict(set))
    projects = {c['id'] for c in cards if project_card(c) or re.search(
        r'\b(?:proposal submitted|website (?:redesign|rebuild))\b', c.get('name',''), re.I)}
    events = []
    for action in actions:
        data = action.get('data', {})
        cid = data.get('card', {}).get('id')
        if cid not in by_id or (parse_date(action.get('date')) or since) < since:
            continue
        before = data.get('listBefore', {}).get('name', '')
        after = data.get('listAfter', {}).get('name', '')
        if 'Watching — Projects' in {before, after, data.get('list', {}).get('name')}:
            projects.add(cid)
        if action['type'] == 'createCard':
            events.append((cid, 'Leads'))
        elif after:
            events.append((cid, after))
        elif action['type'] == 'addLabelToCard':
            events.append((cid, data.get('label', {}).get('name', '')))
    for cid, stage in events:
        card = by_id[cid]
        match = re.search(r'(?im)^\**Source:\**[ \t]*([^\n]+)', card.get('desc', ''))
        source = match[1].strip() if match else 'Other / manual'
        if len(source) > 60 or 'http' in source:
            source = 'Other / manual'
        project = cid in projects
        if project:
            stage = {'Applied':'Proposals', 'Proposal sent':'Proposals', 'Proposal submitted':'Proposals',
                     'Won':'Won', 'Paid':'Paid', 'Leads':'Leads'}.get(stage)
        elif stage not in {'Leads', 'Applied', 'Interview'}:
            continue
        if stage in COLUMNS:
            groups[('Projects' if project else 'Roles', source)][stage].add(cid)
    return [{'track':track, 'source':source, **{key:len(counts[key]) for key in COLUMNS}}
            for (track, source), counts in sorted(groups.items())]


def collect(get, now):
    since = now - timedelta(days=7)
    cards = get('cards', {'filter':'all', 'fields':'name,desc'})
    actions = []
    params = {'filter':'createCard,updateCard:idList,addLabelToCard', 'limit':1000, 'since':since.isoformat()}
    for _ in range(5):
        page = get('actions', params)
        actions.extend(page)
        if len(page) < 1000:
            break
        params['before'] = page[-1]['id']
    else:
        raise ValueError('More than 5000 Trello events; report incomplete')
    return summarize(cards, actions, since)


def markdown(rows):
    header = ['Track', 'Source', *COLUMNS]
    lines = ['### Last seven days of Trello activity', ' | '.join(header), ' | '.join(['---'] * len(header))]
    for row in rows:
        lines.append(' | '.join(str(row[key]).replace('|','/') for key in ['track','source',*COLUMNS]))
    return lines + ['', 'Distinct cards per event, including older leads. Won and Paid require explicit project list or label events.']
