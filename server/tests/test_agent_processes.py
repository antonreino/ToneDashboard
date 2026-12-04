import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import agent_processes


class AgentProcessTests(unittest.TestCase):
    def test_logs_are_bounded_and_credentials_are_redacted(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / 'worker.log'
            log.write_text('started\napi_key=local-secret\nworker error: retry\n', encoding='utf-8')
            spec = {'name': 'Worker', 'description': 'Test process', 'label': 'com.tone.test', 'logs': [('Activity', log)]}
            with patch.dict(agent_processes.PROCESSES, {'worker': spec}, clear=True), patch.object(agent_processes, '_state', return_value={'running': True, 'state': 'en marcha'}):
                summary = agent_processes.snapshot(50)
                logs = agent_processes.logs_for('worker', 50)
        self.assertEqual(summary[0]['state'], 'error')
        self.assertTrue(summary[0]['has_recent_error'])
        self.assertNotIn('logs', summary[0])
        self.assertIn('[línea con credencial omitida]', logs['logs'][0]['text'])
        self.assertNotIn('local-secret', logs['logs'][0]['text'])

    def test_unlisted_process_ids_have_no_log_path_access(self):
        self.assertIsNone(agent_processes.logs_for('../../.env'))

    def test_old_timestamped_errors_do_not_keep_a_recovered_bot_red(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / 'worker.log'
            old_stamp = datetime.fromtimestamp(time.time() - 3600).strftime('%Y-%m-%d %H:%M:%S')
            new_stamp = datetime.fromtimestamp(time.time()).strftime('%Y-%m-%d %H:%M:%S')
            log.write_text(f'{old_stamp} ERROR old connection failed\n', encoding='utf-8')
            os.utime(log, None)
            self.assertFalse(agent_processes._has_recent_error(log, log.read_text(), now=time.time()))
            log.write_text(f'{new_stamp} ERROR new connection failed\n', encoding='utf-8')
            self.assertTrue(agent_processes._has_recent_error(log, log.read_text(), now=time.time()))

    def test_telegram_long_poll_error_clears_after_successful_reconnect(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / 'telegram-download-bot.out.log'
            failed = datetime.fromtimestamp(time.time() - 10).strftime('%Y-%m-%d %H:%M:%S')
            recovered = datetime.fromtimestamp(time.time()).strftime('%Y-%m-%d %H:%M:%S')
            log.write_text(f'{failed} | Error loop Telegram: ConnectionResetError\n', encoding='utf-8')
            self.assertTrue(agent_processes._has_recent_error(log, log.read_text(), now=time.time()))
            log.write_text(
                f'{failed} | Error loop Telegram: ConnectionResetError\n'
                f'{recovered} | Conexión Telegram restablecida.\n',
                encoding='utf-8',
            )
            self.assertFalse(agent_processes._has_recent_error(log, log.read_text(), now=time.time()))


if __name__ == '__main__':
    unittest.main()
