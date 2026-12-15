"""Deterministic routing: a contract staff position is still a role."""
import re

ROLES = 'Watching — Roles'
PROJECTS = 'Watching — Projects'


SERVICE = r'\b(?:websites?|web apps?|web development|web design|wordpress|drupal|woocommerce|integrations?|automation|airtable|n8n|zapier|workflows?|CRM|databases?|internal tools?|business applications?|AI implementation|IT advisory|technology leadership|CTO|CIO|technology director|IT director|IT management|systems? administration)\b'
CLIENT_WORK = r'\b(?:subcontract(?:ing|or)?|white[- ]label|agency overflow|retainer|ongoing maintenance|website maintenance|website support|packages to quote|build and maintain|fractional|project[- ]based|one[- ]off|fixed[- ](?:price|fee)|migration project|implementation project|seeking (?:an? )?(?:agency|vendor))\b'


def service_signal(job):
    title = job.get('title', '')
    if re.search(SERVICE, title, re.I) and re.search(CLIENT_WORK, title, re.I):
        return True
    if job.get('source') in {'Make community', 'n8n community', 'Airtable community'}:
        if re.search(CLIENT_WORK, title + ' ' + job.get('description', ''), re.I):
            return True
    if re.search(r'\b(?:freelance|contract(?:or)?|consultant)\b', title + ' ' + job.get('employment_type',''), re.I):
        return bool(re.search(SERVICE, title, re.I) and re.search(CLIENT_WORK, job.get('description',''), re.I))
    return False


def track(job):
    if job.get('engagement_track') in {'Roles', 'Projects'}:
        return job['engagement_track']
    title = job.get('title', '')
    kind = job.get('opportunity_type', '')
    employment = job.get('employment_type', '')
    if kind == 'RFP' or job.get('compensation_unit') == 'project':
        return 'Projects'
    if re.search(r'\b(?:full[- ]time|part[- ]time|fixed[- ]term|staff|temporary)\b', employment, re.I):
        return 'Roles'
    if service_signal(job):
        return 'Projects'
    if re.search(r'\b(?:website|web app|woocommerce|wordpress|integration|automation)\b', title, re.I) and re.search(r'\b(?:new .{0,20}project|one[- ]off|redesign|build)\b', title, re.I):
        return 'Projects'
    if re.search(r'\b(?:RFP|request for proposals?|website redesign|website build|project[- ]based|fixed[- ](?:fee|price))\b', title, re.I):
        return 'Projects'
    # Descriptions of salaried roles often mention projects they will own.
    if kind == 'Contract' and re.search(r'\b(?:project[- ]based|fixed[- ](?:fee|price)|seeking (?:an? )?(?:agency|vendor)|scope of work|submit (?:a |your )?proposal)\b', job.get('description', ''), re.I):
        return 'Projects'
    return 'Roles'


def project_card(card, list_name=''):
    return (list_name == PROJECTS or '**Track:** Projects' in card.get('desc', '')
            or bool(re.search(r'—\s*\[RFP\]', card.get('name', ''))))


def opportunity_type(job):
    """Card type follows delivery track, while preserving a genuine RFP."""
    if track(job) == 'Projects':
        return 'RFP' if job.get('opportunity_type') == 'RFP' else 'Project'
    return 'Contract' if (job.get('opportunity_type') == 'Contract' or
                          re.search(r'contract|freelance|1099', job.get('employment_type', ''), re.I)) else 'Employment'


def priority(job):
    if track(job) == 'Projects':
        return 0
    if job.get('mission_board') or job.get('source') in {
            'Idealist (Gmail alert)', 'NTEN', 'Tech Jobs for Good', 'FFWD Jobs', 'Remote Impact', 'Recidiviz'}:
        return 1
    return 2


def priority_label(job):
    return ('Ravensbreath Lab', 'Mission-focused source — verify employer type',
            'Other remote role — verify sector')[priority(job)]
