import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import agents
import opencode_bridge


class AgentRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.registry = Path(self.temp.name) / 'agents.json'
        self.registry_patch = patch.object(agents, 'REGISTRY_PATH', self.registry)
        self.registry_patch.start()
        self.addCleanup(self.registry_patch.stop)
        self.addCleanup(self.temp.cleanup)
        with agents._RUN_LOCK:
            agents._RUNS.clear()

    def test_default_registry_contains_one_local_code_agent(self):
        with patch.object(opencode_bridge, 'models', return_value=[{'id': 'Qwen3.8-27B-oQ4e-mtp', 'name': 'Qwen local'}]):
            rows = agents.list_agents()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['name'], 'Tonetti')
        self.assertEqual(rows[0]['state'], 'ready')
        self.assertNotIn('conversation', json.dumps(rows).lower())

    def test_add_agent_persists_only_name_and_available_local_model(self):
        models = [{'provider_id': 'local', 'id': 'Qwen3.8-27B-oQ4e-mtp', 'name': 'Qwen local'}]
        with patch.object(opencode_bridge, 'models', return_value=models):
            result, code = agents.add_agent({'name': 'Revisor', 'model_id': models[0]['id']})
            rejected, rejected_code = agents.add_agent({'name': 'Cloud', 'model_id': 'seaglass-alpha-free'})
        self.assertEqual(code, 201)
        self.assertEqual(result['agent']['id'], 'revisor')
        self.assertEqual(rejected_code, 400)
        self.assertTrue(self.registry.is_file())
        self.assertEqual(self.registry.stat().st_mode & 0o777, 0o600)
        data = json.loads(self.registry.read_text())
        self.assertEqual([row['name'] for row in data], ['Tonetti', 'Revisor'])
        self.assertNotIn('password', self.registry.read_text().lower())

    def test_chat_is_volatile_and_rejects_malformed_history(self):
        valid = {'message': 'ayúdame', 'history': []}
        with patch.object(opencode_bridge, 'models', return_value=[{'id': 'Qwen3.8-27B-oQ4e-mtp'}]), \
             patch.object(opencode_bridge, 'health', return_value=True), \
             patch.object(agents.threading, 'Thread') as thread:
            accepted, status = agents.start_chat('tonetti', valid)
            rejected, bad_status = agents.start_chat('tonetti', {'message': 'hola', 'history': [{'role': 'system', 'content': 'no'}]})
        self.assertEqual(status, 202)
        self.assertEqual(bad_status, 400)
        self.assertEqual(rejected['error'], 'Historial temporal no válido')
        self.assertEqual(thread.call_count, 1)
        self.assertEqual(agents.run_status(accepted['run_id'])['status'], 'running')

    def test_completed_chat_deletes_its_opencode_session(self):
        run_id = 'b' * 32
        agent = {'id': 'tonetti', 'name': 'Tonetti', 'provider_id': 'local', 'model_id': 'qwen-local'}
        with agents._RUN_LOCK:
            agents._RUNS[run_id] = {'id': run_id, 'agent_id': 'tonetti', 'status': 'running', 'updated': 0}
        with patch.object(opencode_bridge, 'session_create', return_value='session-test'), \
             patch.object(opencode_bridge, 'send_prompt'), \
             patch.object(opencode_bridge, 'active_sessions', return_value=set()), \
             patch.object(opencode_bridge, 'pending_permissions', return_value=[]), \
             patch.object(opencode_bridge, 'final_text', return_value='Pruebas correctas.'), \
             patch.object(opencode_bridge, 'delete_session') as delete:
            agents._run(run_id, agent, [{'role': 'user', 'content': 'verifica esto'}])
        self.assertEqual(agents.run_status(run_id)['status'], 'complete')
        self.assertNotIn('session_id', agents._RUNS[run_id])
        delete.assert_called_once_with('session-test')

    def test_permission_requires_an_exact_pending_request_and_one_time_choice(self):
        run_id = 'a' * 32
        with agents._RUN_LOCK:
            agents._RUNS[run_id] = {'id': run_id, 'agent_id': 'tonetti', 'status': 'approval', 'session_id': 'session-1', 'permission': {'id': 'perm-1'}}
        with patch.object(opencode_bridge, 'reply_permission') as reply:
            result, status = agents.decide_permission(run_id, {'permission_id': 'perm-1', 'decision': 'once'})
            denied, denied_status = agents.decide_permission(run_id, {'permission_id': 'perm-1', 'decision': 'always'})
        self.assertEqual((result['ok'], status), (True, 200))
        self.assertEqual(denied_status, 400)
        self.assertEqual(denied['error'], 'Decisión no válida')
        reply.assert_called_once_with('session-1', 'perm-1', 'once')


class OpenCodeBridgeTests(unittest.TestCase):
    def test_bridge_refuses_non_loopback_endpoint(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'service.json'
            path.write_text(json.dumps({'base_url': 'https://example.com:49374', 'password': 'never printed'}))
            with patch.object(opencode_bridge, 'CONFIG_PATH', path):
                with self.assertRaises(opencode_bridge.OpenCodeError):
                    opencode_bridge._config()

    def test_model_catalog_exposes_only_local_provider(self):
        rows = [
            {'providerID': 'local', 'id': 'qwen-local', 'name': 'Qwen local'},
            {'providerID': 'opencode', 'id': 'cloud-model', 'name': 'Cloud model'},
        ]
        with patch.object(opencode_bridge, 'request', return_value=rows):
            self.assertEqual(opencode_bridge.models(), [{'provider_id': 'local', 'id': 'qwen-local', 'name': 'Qwen local'}])

    def test_active_sessions_accepts_v2_session_map(self):
        with patch.object(opencode_bridge, 'request', return_value={'ses_abc123': {'id': 'ses_abc123'}}):
            self.assertEqual(opencode_bridge.active_sessions(), {'ses_abc123'})

    def test_final_text_reads_v2_assistant_content_and_legacy_parts(self):
        v2 = [{'type': 'user', 'content': [{'type': 'text', 'text': 'prompt'}]},
              {'type': 'assistant', 'content': [{'type': 'text', 'text': 'respuesta local'}]}]
        with patch.object(opencode_bridge, 'request', return_value=v2):
            self.assertEqual(opencode_bridge.final_text('session-v2'), 'respuesta local')
        legacy = [{'info': {'role': 'assistant'}, 'parts': [{'type': 'text', 'text': 'respuesta anterior'}]}]
        with patch.object(opencode_bridge, 'request', return_value=legacy):
            self.assertEqual(opencode_bridge.final_text('session-legacy'), 'respuesta anterior')


if __name__ == '__main__':
    unittest.main()
