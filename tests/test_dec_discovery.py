from datetime import datetime, timezone, timedelta
from unittest import TestCase
from unittest.mock import patch, Mock
import json
from test_job_quality import agent, job, q
from digest_sources import parse_digest
from first_pass import parse_wellfound_html
from community_alerts import parse_alert
import employer_boards as boards
import community_alerts
import digest_sources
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

    def test_discourse_sources_and_cross_post_selection(self):
        shared = ("We need an automation developer to build and maintain the workflows for each client "
                  "we sign and provide email and voice integrations for the entire service team.")
        make = '<p>I run Example Studio in Boston. ' + shared + '</p><a href="https://community.make.com/t/hire/81/1">Visit Topic</a>'
        n8n = ('<div class="post-wrapper"><strong>Company:</strong> Example Studio, Boston, USA<br>'
               '<strong>Location:</strong> Remote US<p>I run Example Studio. ' + shared + '</p></div>'
               '<a href="https://community.n8n.io/t/jobs-category-guidelines-posting-and-applying/941">here</a>'
               '<a href="https://community.n8n.io/t/hire/82/1?tracking=1">Visit Topic</a>')
        a = parse_alert(make, 'Make community', '📣 Hiring: Make developer (packages to quote) — Make Community')[0][0]
        b = parse_alert(n8n, 'n8n community', 'n8n Community: [HIRING] n8n developer (remote, freelance)')[0][0]
        self.assertEqual(a['company'], 'Example Studio')
        self.assertEqual(b['location'], 'Remote US')
        self.assertEqual(b['url'], 'https://community.n8n.io/t/hire/82')
        self.assertTrue(community_alerts.same_brief(a,b))
        self.assertFalse(community_alerts.same_brief(a,dict(b,company='Another Studio')))
        self.assertFalse(community_alerts.same_brief(a,dict(b,description='A new scope')))
        self.assertIn('make.discoursemail.com', community_alerts.sender_query(a['source']))
        self.assertIn('n8n.discoursemail.com', community_alerts.sender_query(b['source']))
        cache = {'community-v1:' + j['source'] + ':mail': {'listings':[j]} for j in (a,b)}
        with patch.object(agent,'search_gmail',return_value=[{'id':'mail'}]), patch.object(agent,'alert_cache',return_value=cache), \
                patch.object(agent,'RUN_REPORT',{'sources':{}}), patch.object(agent,'process_job') as process, \
                patch.object(agent.community_alerts,'SOURCES',{j['source']:community_alerts.SOURCES[j['source']] for j in (a,b)}):
            agent.run_community_alerts(None, {}, [], {})
            process.assert_called_once_with(b, {}, [], {})

    def test_remote_discourse_does_not_erase_country(self):
        html = '<p>**Company:** Example</p><p>**Location / time zone:** Remote, Poland (CET/CEST).</p><a href="https://community.n8n.io/t/role/82/1">Visit Topic</a>'
        listing = parse_alert(html, 'n8n community', 'n8n Community: [Hiring] AI Implementation Specialist (remote, Poland)')[0][0]
        self.assertIn('Poland', n.screen(listing)['reason'])
        self.assertEqual(parse_alert(html, 'n8n community', 'n8n Community: For hire'), ([],True))

    def test_paid_status_checks_skip_alerts_only(self):
        for address,subject in [('jobs-noreply@linkedin.com','Similar jobs you may like'),
                                ('noreply@builtin.com','Job Matches'),('notify@make.discoursemail.com','Hiring — Make Community')]:
            self.assertTrue(digest_sources.is_alert({'from':f'Alerts <{address}>','subject':subject}))
        for address in ['jobs-noreply@linkedin.com','recruiter@builtin.com','new@client.org']:
            self.assertFalse(digest_sources.is_alert({'from':address,'subject':'Application for new position received'}))

    def test_batch_digests_once_per_source(self):
        cache = {'metadata-v1:LinkedIn:' + key: {'listings':[job(url='https://www.linkedin.com/jobs/view/' + key)]}
                 for key in ('100','101')}
        with patch.multiple(agent, _COLLECT_JOBS=True, _JOB_QUEUE={}, _ALERT_CACHE=cache,
                RUN_REPORT={'sources':{}}, search_gmail=Mock(return_value=[{'id':'100'},{'id':'101'}])), \
                patch.object(agent,'flush_job_queue') as flush, patch.object(agent,'store_extraction') as store:
            agent.run_metadata_alerts(None,'LinkedIn',{},[],{})
            self.assertEqual(len(agent._JOB_QUEUE),2)
            flush.assert_called_once_with(fresh_only=True)
            store.assert_not_called()

    def test_new_leads_before_application_status(self):
        order = []
        active = [{'name':'Example — IT Director', 'idList':'w', 'id':'1'},
                  {'name':'Example — IT Manager', 'idList':'w', 'id':'2'}]
        messages = [{'id':'1', 'subject':'Weekly news from Example', 'date':''},
                    {'id':'2', 'subject':'Application received', 'date':''}]
        with patch.multiple(agent, get_gmail_service=Mock(), get_trello_lists=Mock(return_value={engagement.ROLES:'w'}),
                get_all_active_cards=Mock(return_value=active), discover_mail=Mock(side_effect=lambda *_: order.append('mail')),
                load_seen_emails=Mock(return_value={}), save_seen_emails=Mock(), run_gmail_trello_reconciliation=Mock(),
                classify_email_with_claude=Mock(side_effect=lambda _,email,*args: order.append(email['id']))), \
                patch.object(agent.time,'sleep'), patch.object(agent,'search_gmail',return_value=messages) as search:
            agent.run_gmail_scan()
        self.assertEqual(order,['mail','2','2'])
        self.assertEqual(search.call_count,2)

    def test_required_experience_is_visible(self):
        evidence = n.proposal_evidence('Vendor must have delivered at least two public library websites.')
        self.assertTrue(evidence['Vendor eligibility'])

    def test_eastern_deadline(self):
        self.assertFalse(sources.expired({'expires_at':'2026-12-15'},datetime(2026,12,16,3,tzinfo=timezone.utc)))
        self.assertTrue(sources.expired({'expires_at':'2026-12-15'},datetime(2026,12,16,6,tzinfo=timezone.utc)))

    def test_wellfound_promoted_and_anonymous_links(self):
        card = '<table><tr><td>IT Manager<br>Org<br>/ 12 Employees<br>Remote | 3 years of exp<br><a href="https://links.wellfound.com/s/c/xx">View job</a></td></tr></table>'
        jobs, complete = parse_wellfound_html('found 1 new job' + card + card.replace('View job','Learn more').replace('Remote','Promoted<br>Remote'))
        self.assertTrue(complete)
        self.assertEqual(len(jobs), 2)
        self.assertFalse(parse_wellfound_html(card.replace('s/c/', 'settings/'))[0])

    def test_eu_suffix_overrides_worldwide_feed(self):
        self.assertFalse(agent.pre_filter(job(title='Lifecycle CRM Lead EU',location='Worldwide Remote'))[0])
        self.assertTrue(agent.pre_filter(job(title='CRM Lead',location='Remote US'))[0])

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
        self.assertLess(engagement.priority(job(source='NTEN')), engagement.priority(job(source='LinkedIn (Gmail alert)',company='Example Corp')))
        self.assertEqual(n.screen(job(title='WordPress translator', opportunity_type='RFP'))['decision'],'skip')

    def test_procurement_deadline_and_original_document(self):
        data = '''<article class="rfp-card" data-deadline="2026-12-20"><p class="rfp-card-org">Library</p>
        <h2>Website Redesign</h2><a class="rfp-view-btn" href="https://library.org/rfp.pdf">Official</a>
        <p class="blog-card-excerpt">Budget $18,000</p><p class="rfp-card-location">Austin, Texas</p></article>'''
        candidate = sources.criticalwp(data)[0]
        self.assertEqual(candidate['engagement_track'],'Projects')
        self.assertEqual(candidate['compensation_unit'],'project')
        self.assertEqual(candidate['documents'][0]['url'],candidate['url'])
        self.assertTrue(sources.expired(candidate,datetime(2026,12,21,5,tzinfo=timezone.utc)))
        self.assertIn('2026-12-20',n.card_details(candidate,n.screen(candidate)))

    def test_solicitation_html_addenda_and_budget(self):
        doc = {'url':'https://example.org/rfp'}
        project = {'documents':[doc]}
        sources.read_solicitation(b'<main>Proposal deadline: December 28, 2026<p>Budget for this project is $50,000-$75,000.</p><a href="/addendum.pdf">Amendment</a><a href="/menu.pdf">Menu</a></main>',doc,project)
        self.assertIn('$75,000',sources.listed_pay(doc['text']))
        self.assertEqual([d['url'] for d in project['documents']], ['https://example.org/rfp','https://example.org/addendum.pdf'])

    def test_commercial_qualifying_range_missing_salary_and_generic_titles(self):
        for source in ['Greenhouse','Lever','LinkedIn (Gmail alert)','Built In (Gmail alert)','Wellfound (Gmail alert)','We Work Remotely']:
            role = job(company='Studio Corp',source=source,title='Business Systems Analyst')
            self.assertEqual(agent.annual_floor(role),110000)
            for pay,expected in [('$109k','skip'),('$95k-$110k','pass'),('Not listed','pass')]:
                candidate = dict(role,salary=pay)
                result = agent.screen_metadata(candidate,agent.annual_floor(candidate))
                agent.apply_commercial_fit(candidate,result)
                self.assertEqual(result['decision'],expected)
                if pay == 'Not listed':
                    self.assertEqual(result['commercial_fit'],85)
                    self.assertIn('85/100',agent.build_first_pass_card_description(candidate,result))
            for title in ['Technical Program Manager','IT Project Manager','Technical Program Manager, AI']:
                candidate = dict(role,title=title,salary='$200k')
                self.assertLess(role_screen.commercial_fit(candidate,110000,50)[0],85)
            self.assertGreaterEqual(role_screen.commercial_fit(dict(role,title='Technical Program Manager, Internal Systems'),110000,50)[0],85)

    def test_salary_exceptions_and_priority(self):
        role = job(company='Company',source='Greenhouse',salary='$95k')
        for change in [dict(mission_board=True),dict(sector='nonprofit'),dict(source='NTEN'),
                       dict(url='https://www.idealist.org/en/nonprofit-job/100')]:
            candidate = dict(role,**change)
            self.assertEqual(agent.annual_floor(candidate),90000)
            result = agent.screen_metadata(candidate,agent.annual_floor(candidate))
            agent.apply_commercial_fit(candidate,result)
            self.assertNotIn('commercial_fit',result)
            self.assertEqual(result['decision'],'pass')
        self.assertEqual(agent.annual_floor(dict(role,source='Idealist (Gmail alert)',url='https://www.idealist.org/en/business-job/100')),110000)
        for pay,kind,expected in [('$35k','Part-time','pass'),('$49/hr','Contract','skip'),('$45-50/hr','Contract','pass')]:
            candidate = dict(role,salary=pay,employment_type=kind)
            result = agent.screen_metadata(candidate,agent.annual_floor(candidate),agent.CONFIG['contract_hourly_floor'])
            agent.apply_commercial_fit(candidate,result)
            self.assertEqual(result['decision'],expected)
        self.assertFalse(engagement.commercial_role(dict(role,opportunity_type='RFP')))
        self.assertEqual(agent.screen_metadata(dict(role,title='IT Director (Hybrid)'))['decision'],'skip')

    def test_dormant_alerts_are_retained_outside_retry_budget(self):
        old = (q.utcnow()-timedelta(days=35)).isoformat()
        cache = {'old':dict(date=old,status='pending',html='retained'),
                 'new':dict(date=q.utcnow().isoformat(),status='pending',html='active')}
        with patch.object(agent,'_ALERT_CACHE',cache):
            agent.retire_old_inputs()
        self.assertEqual(cache['old']['html'],'retained')
        self.assertEqual(cache['old']['status'],'historical')
        self.assertEqual(cache['new']['status'],'pending')

    def test_previous_contract_range_rechecked(self):
        role = job(company='Co',source='Idealist (Gmail alert)',salary='$45–55/hour',employment_type='Contract',
                   status='filtered',date=q.utcnow().isoformat(),reason='Contract rate tops out below $65/hour')
        self.assertEqual(len(list(agent.recent_rechecks({'1':role},q.utcnow()))),1)
        self.assertFalse(list(agent.recent_rechecks({'1':dict(role,salary='$49/hr')},q.utcnow())))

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
