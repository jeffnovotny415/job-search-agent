from datetime import datetime, timezone, timedelta
from unittest import TestCase
from unittest.mock import patch, Mock
import json
from test_job_quality import agent, job, q
from digest_sources import parse_digest
from first_pass import parse_wellfound_html
from community_alerts import parse_alert
import employer_boards as boards
import engagement
import additional_sources as sources
import nten_source as n
import role_screen
from geographic_filters import state_eligibility
import pipeline_report


class Discovery(TestCase):
    def test_linkedin_nested_duplicate_and_profile_links(self):
        url = 'https://www.linkedin.com/comm/jobs/view/123/?token=private'
        html = f'<a href="{url}"><img></a><a href="{url}"><table><tr><td><a href="{url}">AI Enablement Manager</a></td></tr><tr><td><p>Employer &middot; Remote US</p><p>$110K-$130K / year</p></td></tr></table></a>'
        items, complete = parse_digest(html + '<a href="https://www.linkedin.com/comm/settings/">Settings</a>', 'LinkedIn')
        self.assertTrue(complete)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['company'], 'Employer')
        self.assertEqual(items[0]['url'], 'https://www.linkedin.com/jobs/view/123/')
        self.assertEqual(items[0]['salary'], '$110K-$130K / year')
        self.assertFalse(parse_digest(html.replace('Employer &middot;', ''), 'LinkedIn')[1])

    def test_builtin_tracking_decoded_locally(self):
        html = '<a href="https://example.r.us-west-2.awstrack.me/L0/https:%2F%2Fbuiltin.com%2Fjob%2Ftech-pm%2F77%3Fi=secret/1/123"><div>Acme</div><div>Technical Project Manager</div><span>Hybrid</span><span>NY</span><span>$100K</span></a>'
        items, complete = parse_digest(html, 'Built In')
        self.assertTrue(complete)
        self.assertEqual(items[0]['url'], 'https://builtin.com/job/tech-pm/77')
        self.assertEqual(agent.screen_metadata(items[0])['decision'], 'skip')
        self.assertFalse(parse_digest(html.replace('builtin.com', 'builtin.com.evil.org'), 'Built In')[0])
        with patch.object(agent,'safe_get') as get:
            agent.recover_first_pass_metadata(items[0])
            get.assert_not_called()

    def test_airtable_tracking(self):
        html = '''<p>A posted a new topic "Hiring an Airtable Builder" in the category "Jobs Board".</p>
        <p>Company: Client</p><a href="https://e.r.us-west-2.awstrack.me/L0/https:%2F%2Fcommunity.airtable.com%2Ftopic%2Fshow%3Ftid=1234/1/abc">View topic</a>'''
        items, complete = parse_alert(html, 'Airtable community', 'A new topic has been created in Jobs Board')
        self.assertTrue(complete)
        self.assertEqual(items[0]['url'], 'https://community.airtable.com/topic/show?tid=1234')
        self.assertEqual(items[0]['title'], 'Hiring an Airtable Builder')
        self.assertEqual(parse_alert(html.replace('Hiring','For hire'), 'Airtable community'), ([],True))
        self.assertFalse(parse_alert(html.replace('topic%2Fshow','unsubscribe'), 'Airtable community')[1])

    def test_wellfound_promoted_and_anonymous_links(self):
        card = '<table><tr><td>IT Manager<br>Org<br>/ 12 Employees<br>Remote | 3 years of exp<br><a href="https://links.wellfound.com/s/c/xx">View job</a></td></tr></table>'
        jobs, complete = parse_wellfound_html('found 1 new job' + card + card.replace('View job','Learn more').replace('Remote','Promoted<br>Remote'))
        self.assertTrue(complete)
        self.assertEqual(len(jobs), 2)
        self.assertFalse(parse_wellfound_html(card.replace('s/c/', 'settings/'))[0])

    def test_titles_and_rechecks(self):
        for title in ['CRM and Information Director','Associate Director, Data Applications Remote',
                      'Director of Data Solutions & Analytics','AI Adoption Specialist','Implementation Consultant',
                      'IT Innovations Engineer', 'Business Systems Analyst']:
            self.assertTrue(role_screen.plausible(title), title)
        for title in ['QA Automation Engineer','Presales Solutions Engineer','Technical Specialist',
                      'SCADA Operations Manager','Product Manager','Operations Manager']:
            self.assertFalse(role_screen.commercial_match(title), title)
        now = q.utcnow()
        entry = dict(job(title='Business Systems Analyst'),status='filtered',reason='Title mismatch', date=now.isoformat())
        self.assertEqual(len(list(agent.recent_rechecks({'a':entry},now))),1)
        for change in [dict(status='created'), dict(date=(now-timedelta(days=31)).isoformat()), dict(policy_version=q.POLICY_VERSION)]:
            self.assertFalse(list(agent.recent_rechecks({'a':dict(entry,**change)},now)))

    def test_priority_and_client_delivery(self):
        for title in ['WordPress Website Maintenance & CRM Integrations','Fractional CTO','White-label web development']:
            self.assertEqual(engagement.priority(job(title=title, employment_type='Contract')),0)
        self.assertEqual(engagement.track(job(title='Website maintenance',employment_type='Full-time contract')), 'Roles')
        self.assertLess(engagement.priority(job(source='NTEN')), engagement.priority(job(source='LinkedIn (Gmail alert)')))
        self.assertEqual(n.screen(job(title='WordPress translator', opportunity_type='RFP'))['decision'],'skip')

    def test_procurement_deadline_and_original_document(self):
        data = '''<article class="rfp-card" data-deadline="2026-12-20"><p class="rfp-card-org">Library</p>
        <h2>Website Redesign</h2><a class="rfp-view-btn" href="https://library.org/rfp.pdf">Official</a>
        <p class="blog-card-excerpt">Budget $18,000</p><p class="rfp-card-location">Austin, Texas</p></article>'''
        candidate = sources.criticalwp(data)[0]
        self.assertEqual(candidate['engagement_track'],'Projects')
        self.assertEqual(candidate['compensation_unit'],'project')
        self.assertEqual(candidate['documents'][0]['url'],candidate['url'])
        self.assertTrue(sources.expired(candidate,datetime(2026,12,21,tzinfo=timezone.utc)))
        self.assertIn('2026-12-20',n.card_details(candidate,n.screen(candidate)))

    def test_direct_boards_and_states(self):
        row = dict(title='AI Adoption Manager', company_name='Acme', absolute_url='https://jobs.example/1', location={'name':'Remote US'})
        self.assertTrue(boards.candidate(row,'example'))
        self.assertIsNone(boards.candidate(dict(row,location={'name':'Remote hybrid'}),'example'))
        for label in ['Remote - IL; Remote - CA; Remote - Seattle','Anywhere in New York (Remote)','Massachusetts Remote']:
            self.assertTrue(state_eligibility('',label)[0], label)
        self.assertFalse(state_eligibility('', 'Remote - CA; Remote - NJ')[0])
        self.assertFalse(state_eligibility('', 'Anywhere in United States (Remote)')[0])
        client = Mock()
        client.get.side_effect = [json.dumps({'jobs':[dict(row,id=1)]}),json.dumps({'content':'<p>Manage AI adoption</p>'})]
        cache = {}
        with patch.object(boards,'GREENHOUSE',['example']),patch.object(boards,'LEVER',{}):
            boards.crawl(cache,Mock(),client)
            self.assertEqual(boards.crawl(cache,Mock(),client)[0][0]['description'],'Manage AI adoption')
            self.assertEqual(client.get.call_count,2)

    def test_weekly_project_conversions_are_not_applications(self):
        cards = [{'id':'x','desc':'**Track:** Projects\n**Source:** NTEN'}]
        now=q.utcnow()
        actions=[dict(type='updateCard',date=now.isoformat(),data={'card':{'id':'x'},'listAfter':{'name':name}})
                 for name in ['Applied','Applied','Won','Paid']]
        row=pipeline_report.summarize(cards,actions,now-timedelta(days=7))[0]
        self.assertEqual((row['source'],row['Applied'],row['Proposals'],row['Won'],row['Paid']),('NTEN',0,1,1,1))
