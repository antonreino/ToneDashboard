import base64
import http.client
import importlib.util
import json
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
from runtime_support import BoundedHTTPServer

class OperationalHTTPTests(unittest.TestCase):
    def setUp(self):
        spec=importlib.util.spec_from_file_location('operational_http',Path(__file__).resolve().parents[1]/'scripts/log-viewer.py');self.viewer=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.viewer)
        self.viewer.DASHBOARD_USER='test';self.viewer.DASHBOARD_PASSWORD='only-test'
        self.server=BoundedHTTPServer(('127.0.0.1',0),self.viewer.Handler);self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.addCleanup(self.close)
    def close(self):self.server.shutdown();self.server.server_close();self.thread.join()
    def request(self,method,path,body=b'{}',**headers):
        h={'Authorization':'Basic '+base64.b64encode(b'test:only-test').decode(),'X-Dashboard-Action':'write'};h.update(headers)
        conn=http.client.HTTPConnection(*self.server.server_address,timeout=5)
        try:
            conn.request(method,path,None if method in ('GET','HEAD') else body,h);r=conn.getresponse();return r.status,dict(r.getheaders()),r.read()
        finally:conn.close()
    def test_agents_api_is_authenticated_and_mutations_are_origin_protected(self):
        payload={'agents':[],'processes':[],'models':[],'opencode':{'available':False}}
        with patch('agent_processes.snapshot',return_value=[]), patch('bot_observer.process_card',return_value={'id':'bot-observer'}), patch('bot_observer.snapshot',return_value={'running':True}), patch('agents.list_agents',return_value=[]), patch('opencode_bridge.models',return_value=[]), patch('opencode_bridge.health',return_value=False):
            self.assertEqual(self.request('GET','/api/agents',Authorization='')[0],401)
            status,headers,body=self.request('GET','/api/agents')
            self.assertEqual(status,200);self.assertEqual(headers['Cache-Control'],'no-store')
            self.assertEqual(json.loads(body)['agents'],payload['agents'])
        with patch('agents.add_agent',return_value=({'agent':{'id':'revisor'}},201)) as add:
            self.assertEqual(self.request('POST','/api/agents',b'{"name":"Revisor","model_id":"local-model"}',Origin='https://evil.test')[0],403)
            add.assert_not_called()
            self.assertEqual(self.request('POST','/api/agents',b'not-json')[0],400)
            self.assertEqual(self.request('POST','/api/agents',b'{"name":"Revisor","model_id":"local-model"}')[0],201)
            add.assert_called_once()

    def test_agent_chat_is_size_bounded_and_origin_protected(self):
        with patch('agents.start_chat',return_value=({'run_id':'a'*32,'status':'running'},202)) as start:
            self.assertEqual(self.request('POST','/api/agents/tonetti/chat',b'{"message":"hola"}',Origin='https://evil.test')[0],403)
            start.assert_not_called()
            self.assertEqual(self.request('POST','/api/agents/tonetti/chat',b'not-json')[0],400)
            self.assertEqual(self.request('POST','/api/agents/tonetti/chat',b'{"message":"hola"}')[0],202)
            start.assert_called_once_with('tonetti',{'message':'hola'})
            self.assertEqual(self.request('POST','/api/agents/tonetti/chat',**{'Content-Length':'55001'})[0],400)

    def test_agent_process_logs_bound_query_and_require_allowlisted_process(self):
        import agent_processes
        with patch.object(agent_processes, 'logs_for', return_value={'id': 'price-tracker', 'logs': []}) as logs:
            self.assertEqual(self.request('GET', '/api/agents/processes/price-tracker?lines=bad', Authorization='')[0], 401)
            self.assertEqual(self.request('GET', '/api/agents/processes/price-tracker?lines=bad')[0], 200)
            logs.assert_called_once_with('price-tracker', 200)
        with patch.object(agent_processes, 'logs_for', return_value=None):
            self.assertEqual(self.request('GET', '/api/agents/processes/unknown')[0], 404)

    def test_bot_observer_has_its_own_event_log_route(self):
        with patch('bot_observer.logs_for', return_value={'id':'bot-observer','logs':[]} ) as logs:
            status, _, body = self.request('GET', '/api/agents/processes/bot-observer?lines=25')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['id'], 'bot-observer')
        logs.assert_called_once_with(25)

    def test_operations_need_auth_origin_and_bounded_object_body(self):
        with patch('operations.post',return_value=({'ok':True},202)) as post:
            for path in ['/api/downloads/control','/api/organizer/review','/api/deals/preferences','/api/organizer/rules/remove']:
                self.assertEqual(self.request('POST',path,Authorization='')[0],401)
                self.assertEqual(self.request('POST',path,Origin='https://evil.test')[0],403)
                self.assertEqual(self.request('POST',path,b'[]')[0],400)
                self.assertEqual(self.request('POST',path,b'not-json')[0],400)
                self.assertEqual(self.request('POST',path,**{'Content-Length':'4097'})[0],400)
            post.assert_not_called()
            self.assertEqual(self.request('POST','/api/downloads/control',b'{"id":1,"action":"pause"}')[0],202)
            post.assert_called_once()
    def test_html_security_headers_preserve_current_embed(self):
        status,headers,body=self.request('GET','/')
        self.assertEqual(status,200);self.assertEqual(headers['X-Content-Type-Options'],'nosniff');self.assertIn("frame-src 'self'",headers['Content-Security-Policy']);self.assertIn(b'operationsDialog',body)

    def test_basic_auth_issues_scoped_http_only_session_cookie(self):
        status,headers,_=self.request('GET','/')
        self.assertEqual(status,200)
        cookie=headers['Set-Cookie']
        self.assertIn('tone_dashboard_session=',cookie)
        self.assertIn('Path=/',cookie);self.assertIn('Secure',cookie);self.assertIn('HttpOnly',cookie);self.assertIn('SameSite=Strict',cookie)
        session=cookie.split(';',1)[0]
        self.assertEqual(self.request('GET','/api/version',Authorization='',Cookie=session)[0],200)
        self.assertEqual(self.request('GET','/api/version',Authorization='',Cookie=session+'x')[0],401)
    def test_diagnostics_deny_unauthenticated_export(self):
        with patch('operations.get',return_value=({'ok':True},200)) as get:
            self.assertEqual(self.request('GET','/api/diagnostics',Authorization='')[0],401);get.assert_not_called()

    def test_scheduled_tasks_are_authenticated_read_only_and_no_store(self):
        import scheduled_tasks
        self.viewer.snapshots.values.pop('scheduled_tasks', None)
        with patch.object(scheduled_tasks, 'snapshot', return_value={'tasks': [], 'summary': {'total': 0}}) as snapshot:
            self.assertEqual(self.request('GET', '/api/scheduled-tasks', Authorization='')[0], 401)
            snapshot.assert_not_called()
            code, headers, body = self.request('GET', '/api/scheduled-tasks')
            self.assertEqual(code, 200)
            self.assertEqual(headers['Cache-Control'], 'no-store')
            self.assertEqual(json.loads(body)['tasks'], [])
            snapshot.assert_called_once()
            # A GET never accepts a shell command or a task action.
            self.assertEqual(self.request('POST', '/api/scheduled-tasks', b'{"action":"run"}')[0], 404)

    def test_home_agenda_is_authenticated_and_included_in_dashboard(self):
        import home_agenda
        agenda={'calendar':{'configured':False,'events':[],'message':'Sin feed'},'football':{'configured':True,'matches':[]}}
        self.viewer.snapshots.values.pop('home_agenda',None)
        with patch.object(home_agenda,'snapshot',return_value=agenda) as snapshot, \
             patch.object(self.viewer.snapshots,'get',side_effect=lambda key,ttl,fn: fn()), \
             patch.object(self.viewer,'download_page',return_value={'active':[],'history':[]}), \
             patch.object(self.viewer,'dashboard_summary',return_value={'history_24h':{'count':0,'success':0,'errors':0,'downloaded_bytes':0,'moved_bytes':0}}), \
             patch.object(self.viewer,'recent_history',return_value=[]), \
             patch.object(self.viewer,'disk_info',return_value={'total':0,'free':0}), \
             patch.object(self.viewer,'service_state',return_value={'running':True}):
            self.assertEqual(self.request('GET','/api/dashboard?section=home',Authorization='')[0],401)
            status,headers,body=self.request('GET','/api/dashboard?section=home')
        self.assertEqual(status,200)
        self.assertEqual(headers['Cache-Control'],'no-store')
        self.assertEqual(json.loads(body)['agenda'],agenda)
        snapshot.assert_called_once()

    def test_proxmenux_status_is_authenticated_and_read_only(self):
        self.viewer.snapshots.values.pop('proxmenux_status',None)
        with patch('proxmenux.snapshot',return_value={'available':True,'url':'https://proxmenux.example.org/','status_code':200}) as check:
            self.assertEqual(self.request('GET','/api/proxmenux/status',Authorization='')[0],401)
            status,headers,body=self.request('GET','/api/proxmenux/status')
        self.assertEqual(status,200)
        self.assertEqual(headers['Cache-Control'],'no-store')
        self.assertEqual(json.loads(body),{'available':True,'url':'https://proxmenux.example.org/','status_code':200})
        check.assert_called_once()

    def test_manual_tasks_need_auth_origin_valid_body_and_allowlist(self):
        with patch('task_runner.start',return_value=({'ok':True,'state':'running'},202)) as start:
            path='/api/scheduled-tasks/run'
            self.assertEqual(self.request('POST',path,Authorization='')[0],401)
            self.assertEqual(self.request('POST',path,Origin='https://evil.test')[0],403)
            for body in [b'[]',b'null',b'{"id":1}',b'{"id":"x","command":"bad"}',b'not-json']:
                self.assertEqual(self.request('POST',path,body)[0],400)
            start.assert_not_called()
            self.assertEqual(self.request('POST',path,b'{"id":"dashboard-backups"}')[0],202)
            start.assert_called_once()

    def test_calendar_feed_is_scoped_and_subscription_requires_auth(self):
        import anime_calendar
        import tempfile
        with tempfile.TemporaryDirectory() as folder, patch.object(anime_calendar,'ROOT',Path(folder)):
            self.assertEqual(self.request('POST','/api/anime-calendar/subscribe',Authorization='')[0],401)
            self.assertEqual(self.request('POST','/api/anime-calendar/subscribe',Origin='https://evil.test')[0],403)
            self.assertEqual(self.request('GET','/api/anime-calendar',Authorization='')[0],401)
            status,_,body=self.request('POST','/api/anime-calendar/subscribe')
            self.assertEqual(status,200);path=json.loads(body)['path']
            status,headers,body=self.request('GET',path,Authorization='')
            self.assertEqual(status,200);self.assertIn('text/calendar',headers['Content-Type'])
            self.assertIn(b'BEGIN:VCALENDAR',body);self.assertNotIn(b'only-test',body)
            self.assertEqual(self.request('GET','/calendar/anime/wrong.ics',Authorization='')[0],404)
            self.request('POST','/api/anime-calendar/subscribe?rotate=1')
            self.assertEqual(self.request('GET',path,Authorization='')[0],404)

    def test_calendar_management_requires_auth_origin_and_valid_body(self):
        with patch('anime_calendar.manage_series',return_value={'ok':True,'id':'test'}) as manage:
            path='/api/anime-calendar/series'
            self.assertEqual(self.request('POST',path,Authorization='')[0],401)
            self.assertEqual(self.request('POST',path,Origin='https://evil.test')[0],403)
            for body in [b'[]',b'not-json']:
                self.assertEqual(self.request('POST',path,body)[0],400)
            self.assertEqual(self.request('POST',path,**{'Content-Length':'2049'})[0],400)
            manage.assert_not_called()
            self.assertEqual(self.request('POST',path,b'{"action":"add","title":"Frieren"}')[0],200)
            manage.assert_called_once_with('add','Frieren',None)

    def test_calendar_cached_poster_is_authenticated_and_path_bounded(self):
        import anime_calendar,tempfile
        with tempfile.TemporaryDirectory() as folder,patch.object(anime_calendar,'ROOT',Path(folder)):
            anime_calendar.cache_poster('poster-test',b'\xff\xd8\xfftest')
            path='/api/anime-calendar/covers/poster-test.jpg'
            self.assertEqual(self.request('GET',path,Authorization='')[0],401)
            code,headers,body=self.request('GET',path)
            self.assertEqual(code,200);self.assertEqual(headers['Content-Type'],'image/jpeg');self.assertTrue(body.startswith(b'\xff\xd8'))
            self.assertEqual(self.request('GET','/api/anime-calendar/covers/../subscription.json')[0],404)

    def test_old_conversation_and_general_logs_routes_are_removed(self):
        for path in ['/api/tonetti','/api/tonetti/chat','/api/tonetti/conversations','/api/logs']:
            self.assertEqual(self.request('GET',path)[0],404)
