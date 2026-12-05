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

    def test_price_source_http_and_partial_failures_are_warnings_not_runtime_errors(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / 'bot.log'
            now = time.time()
            stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S,000')
            lines = (
                f'{stamp} WARNING PcComponentes: lectura parcial; 1/3 URLs correctas; 2 con error\n'
                f'{stamp} WARNING Carrefour: Todas las URLs fallaron: HTTP 403; pausa 2400 s\n'
                f'{stamp} WARNING GAME: Todas las URLs fallaron: HTTP 404; pausa 2400 s\n'
            )
            log.write_text(lines, encoding='utf-8')
            os.utime(log, None)
            with patch.object(agent_processes, 'PRICE_DIR', Path(temp)):
                self.assertTrue(agent_processes._has_recent_source_warning(log, lines, now=now))
                self.assertFalse(agent_processes._has_recent_error(log, lines, now=now))
                runtime_error = f'{stamp} ERROR fallo interno\n'
                self.assertTrue(agent_processes._has_recent_error(log, runtime_error, now=now))

    def test_price_source_warning_classifies_running_service_as_warning(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / 'bot.log'
            stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S,000')
            log.write_text(f'{stamp} WARNING Carrefour: Todas las URLs fallaron: HTTP 403\n', encoding='utf-8')
            spec = {'name': 'Price Tracker', 'description': 'Test', 'label': 'com.tone.test', 'logs': [('Actividad', log)]}
            with patch.object(agent_processes, 'PRICE_DIR', Path(temp)), patch.dict(agent_processes.PROCESSES, {'price-tracker': spec}, clear=True), patch.object(agent_processes, '_state', return_value={'running': True, 'state': 'en marcha'}):
                row = agent_processes.snapshot()[0]
        self.assertEqual(row['state'], 'warning')
        self.assertEqual(row['state_label'], 'Avisos de tiendas')
        self.assertFalse(row['has_recent_error'])
        self.assertTrue(row['has_recent_warning'])

    def test_ticketing_http_502_is_a_source_warning_not_a_script_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / 'EntradasMadrid.log'
            now = time.time()
            stamp = datetime.fromtimestamp(now).strftime('%Y-%m-%d %H:%M:%S')
            text = f'{stamp} WARNING No se pudo consultar o abrir la página: HTTP Error 502: Bad Gateway\n'
            log.write_text(text, encoding='utf-8')
            os.utime(log, None)
            self.assertFalse(agent_processes._has_recent_error(log, text, now=now))
            self.assertTrue(agent_processes._has_recent_source_warning(log, text, now=now))

    def test_ticketing_http_502_clears_after_a_successful_poll(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / 'EntradasMadrid.log'
            failed = datetime.fromtimestamp(time.time() - 30).strftime('%Y-%m-%d %H:%M:%S')
            recovered = datetime.fromtimestamp(time.time()).strftime('%Y-%m-%d %H:%M:%S')
            text = (
                f'{failed} WARNING No se pudo consultar o abrir la página: HTTP Error 502: Bad Gateway\n'
                f'{recovered} INFO RC DEPORTIVO - REAL MADRID: venta normal=disabled, venta premium=public\n'
            )
            log.write_text(text, encoding='utf-8')
            os.utime(log, None)
            self.assertFalse(agent_processes._has_recent_error(log, text, now=time.time()))
            self.assertFalse(agent_processes._has_recent_source_warning(log, text, now=time.time()))

    def test_ticketing_source_warning_does_not_mark_a_running_monitor_as_failed(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / 'EntradasMadrid.log'
            stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            log.write_text(
                f'{stamp} WARNING No se pudo consultar o abrir la página: HTTP Error 502: Bad Gateway\n',
                encoding='utf-8',
            )
            spec = {
                'name': 'Entradas Madrid', 'description': 'Test', 'label': 'com.tone.test',
                'logs': [('Actividad y errores', log)],
            }
            with patch.dict(agent_processes.PROCESSES, {'entradas-madrid': spec}, clear=True), patch.object(
                agent_processes, '_state', return_value={'running': True, 'state': 'en marcha'}
            ):
                row = agent_processes.snapshot()[0]
        self.assertEqual(row['state'], 'warning')
        self.assertEqual(row['state_label'], 'Aviso temporal de la web')
        self.assertFalse(row['has_recent_error'])
        self.assertTrue(row['has_recent_warning'])


if __name__ == '__main__':
    unittest.main()
