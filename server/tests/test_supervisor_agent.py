import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

import supervisor_agent


class SupervisorAgentTests(unittest.TestCase):
    def setUp(self):
        supervisor_agent._STAGED_FILES.clear()

    def test_review_uses_openclaw_centinela_and_limits_prompt_to_diagnostics(self):
        response = '{"severity":"warning","action":"none","diagnosis":"La fuente responde con 403; el bot sigue activo.","reason":"Aviso de tienda.","confidence":0.97}'
        with patch.object(supervisor_agent.openclaw_bridge, 'health', return_value=True), \
             patch.object(supervisor_agent.openclaw_bridge, 'chat', return_value=response) as chat:
            result = supervisor_agent.diagnose('price-tracker', {'service_running': True})
        self.assertEqual(result['action'], 'none')
        self.assertEqual(result['severity'], 'warning')
        self.assertGreater(result['confidence'], 0.9)
        self.assertEqual(chat.call_args.args[0], 'centinela')
        self.assertTrue(chat.call_args.kwargs['new_session'])

    def test_stopped_allowlisted_service_can_be_restarted_after_review(self):
        row = {'service_running': False, 'service_state': 'detenido'}
        review = {'action': 'none', 'severity': 'error', 'diagnosis': 'El servicio está detenido.', 'confidence': .9}
        with patch.object(supervisor_agent, '_ask_centinela', return_value=review), \
             patch.object(supervisor_agent, 'restart_service', return_value={'ok': True, 'service_running': True, 'message': 'Arrancó.'}) as restart:
            result = supervisor_agent.review_and_repair('price-tracker', row)
        self.assertTrue(result['restart']['ok'])
        restart.assert_called_once_with('price-tracker')

    def test_unknown_launchd_state_fails_closed_even_if_model_requests_restart(self):
        row = {'service_running': False, 'service_state': 'error al consultar launchd'}
        review = {'action': 'restart', 'severity': 'error', 'diagnosis': 'Reinicia.', 'confidence': .99}
        with patch.object(supervisor_agent, '_ask_centinela', return_value=review), \
             patch.object(supervisor_agent, 'restart_service') as restart:
            result = supervisor_agent.review_and_repair('price-tracker', row)
        self.assertFalse(result['restart']['attempted'])
        restart.assert_not_called()

    def test_restart_cooldown_prevents_a_repeated_launchd_kickstart(self):
        row = {'service_running': False, 'service_state': 'detenido'}
        review = {'action': 'restart', 'severity': 'error', 'diagnosis': 'El servicio se detuvo.', 'confidence': .9}
        with patch.object(supervisor_agent, '_ask_centinela', return_value=review), \
             patch.object(supervisor_agent, 'restart_service') as restart:
            result = supervisor_agent.review_and_repair('price-tracker', row, allow_restart=False)
        self.assertFalse(result['restart']['attempted'])
        self.assertIn('límite de frecuencia', result['restart']['message'])
        restart.assert_not_called()

    def test_restart_rejects_services_outside_the_allowlist(self):
        with patch.object(supervisor_agent.subprocess, 'run') as run:
            result = supervisor_agent.restart_service('bot-observer')
        self.assertFalse(result['ok'])
        run.assert_not_called()

    def test_allowed_restart_uses_only_the_configured_launchd_label(self):
        running = {'running': True, 'state': 'en marcha'}
        completed = type('Completed', (), {'returncode': 0})()
        with patch.object(supervisor_agent.agent_processes, '_state', return_value=running), \
             patch.object(supervisor_agent.subprocess, 'run', return_value=completed) as run, \
             patch.object(supervisor_agent.time, 'sleep'):
            result = supervisor_agent.restart_service('price-tracker')
        self.assertTrue(result['ok'])
        self.assertEqual(run.call_args.args[0][-1], f"gui/{__import__('os').getuid()}/com.tone.ps5-price-bot")

    def test_read_only_warning_does_not_edit_or_restart(self):
        with patch.object(supervisor_agent, '_ask_centinela', return_value={'action': 'none', 'severity': 'warning', 'diagnosis': 'Fuente temporal.', 'confidence': .99}) as ask, \
             patch.object(supervisor_agent, '_repair_script') as repair, \
             patch.object(supervisor_agent, 'restart_service') as restart:
            result = supervisor_agent.review_and_repair('price-tracker', {'state': 'warning', 'has_recent_warning': True})
        self.assertFalse(result['restart']['attempted'])
        ask.assert_called_once()
        repair.assert_not_called()
        restart.assert_not_called()

    def test_failed_tests_restore_the_script_and_do_not_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / 'worker.py'
            script.write_text('before = True\n')
            original = script.read_bytes()
            plan = supervisor_agent.RepairPlan((script,), ())
            backup = supervisor_agent._snapshot_files({script})
            script.write_text('after = True\n')
            with patch.dict(supervisor_agent.REPAIR_PLANS, {'price-tracker': plan}), \
                 patch.object(supervisor_agent, '_profile_editable_files', return_value={script.resolve()}), \
                 patch.object(supervisor_agent, '_run_plan_tests', return_value={'ok': False, 'message': 'test failed', 'tests': []}), \
                 patch.object(supervisor_agent, 'restart_service') as restart:
                result = supervisor_agent._repair_script('price-tracker', {}, {'action': 'repair', 'confidence': .99, 'diagnosis': 'Bug'}, backup)
            self.assertFalse(result['ok'])
            self.assertEqual(script.read_bytes(), original)
            restart.assert_not_called()

    def test_only_active_service_script_changes_are_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            active = Path(folder) / 'active.py'
            unrelated = Path(folder) / 'other-service.py'
            active.write_text('before = True\n')
            unrelated.write_text('safe = True\n')
            backup = supervisor_agent._snapshot_files({active, unrelated})
            active.write_text('after = True\n')
            unrelated.write_text('unsafe = True\n')
            plan = supervisor_agent.RepairPlan((active,), ())
            with patch.dict(supervisor_agent.REPAIR_PLANS, {'price-tracker': plan}), \
                 patch.object(supervisor_agent, '_profile_editable_files', return_value={active, unrelated}), \
                 patch.object(supervisor_agent, '_run_plan_tests') as tests, \
                 patch.object(supervisor_agent, 'restart_service') as restart:
                result = supervisor_agent._repair_script('price-tracker', {}, {'action': 'repair', 'confidence': .99}, backup)
            self.assertFalse(result['ok'])
            self.assertEqual(active.read_text(), 'before = True\n')
            self.assertEqual(unrelated.read_text(), 'safe = True\n')
            tests.assert_not_called()
            restart.assert_not_called()

    def test_repair_applies_only_staged_allowlisted_file_after_confident_review(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder).resolve() / 'worker.py'
            staging = Path(folder).resolve() / 'workspace' / 'source-000-worker.py'
            staging.parent.mkdir()
            script.write_text('before = True\n')
            staging.write_text('after = True\n')
            backup = supervisor_agent._snapshot_files({script})
            plan = supervisor_agent.RepairPlan((script,), ())
            supervisor_agent._STAGED_FILES[script] = staging
            with patch.dict(supervisor_agent.REPAIR_PLANS, {'price-tracker': plan}), \
                 patch.object(supervisor_agent, 'CENTINELA_WORKSPACE', staging.parent), \
                 patch.object(supervisor_agent, '_profile_editable_files', return_value={script.resolve()}), \
                 patch.object(supervisor_agent, '_run_plan_tests', return_value={'ok': True, 'message': 'ok', 'tests': []}), \
                 patch.object(supervisor_agent, 'restart_service', return_value={'ok': True, 'message': 'Arrancó.'}) as restart:
                result = supervisor_agent._repair_script('price-tracker', {}, {'action': 'repair', 'confidence': .95, 'diagnosis': 'Bug corregido.'}, backup)
            self.assertTrue(result['ok'])
            self.assertEqual(script.read_text(), 'after = True\n')
            restart.assert_called_once_with('price-tracker')


if __name__ == '__main__':
    unittest.main()
