import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import bot_observer


def rows(states):
    all_states = {process_id: "running" for process_id in bot_observer.agent_processes.PROCESSES}
    all_states.update(states)
    return [
        {
            "id": process_id,
            "name": bot_observer.agent_processes.PROCESSES[process_id]["name"],
            "state": state,
            "state_label": "Revisar" if state == "error" else "Avisos de tiendas" if state == "warning" else "En marcha",
            "service_state": "running",
            "service_running": True,
            "has_recent_error": state == "error",
            "has_recent_warning": state == "warning",
        }
        for process_id, state in all_states.items()
    ]


class BotObserverTests(unittest.TestCase):
    def test_existing_failures_are_recorded_without_sending_startup_alerts(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "observer.json"
            send = Mock(return_value="sent")
            observer = bot_observer.BotObserver(path, lambda: rows({"telegram-downloads": "error"}), send)
            result = observer.run_once()
            state = json.loads(path.read_text())
            self.assertEqual(result["issue_count"], 1)
            self.assertEqual(state["processes"]["telegram-downloads"]["state"], "error")
            self.assertEqual(len(state["events"]), 1)
            self.assertIn("No se envió aviso", state["events"][0]["message"])
            send.assert_not_called()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_failure_and_recovery_notify_once_per_transition(self):
        with tempfile.TemporaryDirectory() as folder:
            states = {"emby-organizer": "running"}
            send = Mock(return_value="sent")
            observer = bot_observer.BotObserver(Path(folder) / "observer.json", lambda: rows(states), send)
            observer.run_once()
            states["emby-organizer"] = "error"
            with patch.object(bot_observer.supervisor_agent, "review_and_repair", return_value={"diagnosis": "Error de prueba", "confidence": 1, "restart": {"attempted": False, "ok": False, "message": "No se recomendó reinicio."}}):
                observer.run_once()
                observer.run_once()
                states["emby-organizer"] = "running"
                observer.run_once()
            self.assertEqual(send.call_count, 2)
            self.assertIn("requiere revisión", send.call_args_list[0].args[0])
            self.assertIn("se ha recuperado", send.call_args_list[1].args[0])
            events = json.loads(observer.state_path.read_text())["events"]
            self.assertEqual([event["kind"] for event in events], ["baseline", "failure", "notified", "recovery", "notified"])

    def test_price_tracker_source_warning_is_recorded_without_telegram_alert(self):
        with tempfile.TemporaryDirectory() as folder:
            states = {"price-tracker": "running"}
            send = Mock(return_value="sent")
            observer = bot_observer.BotObserver(Path(folder) / "observer.json", lambda: rows(states), send)
            observer.run_once()
            states["price-tracker"] = "warning"
            review = {"action": "none", "severity": "warning", "diagnosis": "Fuente bloqueada; proceso activo.", "confidence": 0.95}
            with patch.object(bot_observer.supervisor_agent, "diagnose", return_value=review) as diagnose:
                result = observer.run_once()
            self.assertEqual(result["issue_count"], 0)
            state = json.loads(observer.state_path.read_text())
            self.assertEqual(state["processes"]["price-tracker"]["state"], "warning")
            self.assertIn("Fuente bloqueada", state["processes"]["price-tracker"]["diagnosis"])
            self.assertEqual(send.call_count, 0)
            self.assertEqual(state["events"][-1]["kind"], "warning")
            diagnose.assert_called_once()
            self.assertEqual(diagnose.call_args.args[0], "price-tracker")
            self.assertTrue(diagnose.call_args.args[1]["has_recent_warning"])

    def test_stopped_service_is_restarted_and_verified_without_false_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            data = rows({})
            send = Mock(return_value="sent")
            observer = bot_observer.BotObserver(Path(folder) / "observer.json", lambda: data, send)
            observer.run_once()
            row = next(item for item in data if item["id"] == "price-tracker")
            row.update(state="error", state_label="Revisar", service_state="detenido", service_running=False)
            review = {
                "diagnosis": "El bot estaba detenido.",
                "confidence": 0.96,
                "restart": {"attempted": True, "ok": True, "service_running": True, "message": "launchd confirma el arranque."},
            }
            with patch.object(bot_observer.supervisor_agent, "review_and_repair", return_value=review):
                result = observer.run_once()
            state = json.loads(observer.state_path.read_text())
        self.assertEqual(state["processes"]["price-tracker"]["state"], "running")
        self.assertEqual(state["processes"]["price-tracker"]["state_label"], "Reparado por Centinela")
        self.assertEqual(result["issue_count"], 0)
        self.assertIn("restart_history", state)
        self.assertEqual(state["events"][-1]["kind"], "notified")
        self.assertEqual(send.call_count, 1)

    def test_notification_failure_is_logged_without_credentials(self):
        with tempfile.TemporaryDirectory() as folder:
            states = {"price-tracker": "running"}
            observer = bot_observer.BotObserver(Path(folder) / "observer.json", lambda: rows(states), lambda _message: "http_401")
            observer.run_once()
            states["price-tracker"] = "error"
            with patch.object(bot_observer.supervisor_agent, "review_and_repair", return_value={"diagnosis": "Error de prueba", "confidence": 1, "restart": {"attempted": False, "ok": False, "message": "No se recomendó reinicio."}}):
                observer.run_once()
            logs = observer.logs_for(20)["logs"][0]["text"]
            self.assertIn("http_401", logs)
            self.assertNotIn("token", logs.lower())
            state = json.loads(observer.state_path.read_text())
            self.assertEqual(len(state["pending_notifications"]), 1)

    def test_failed_notification_retries_after_backoff_without_spamming(self):
        with tempfile.TemporaryDirectory() as folder:
            now = [1000]
            states = {"price-tracker": "running"}
            send = Mock(side_effect=["http_401", "sent"])
            observer = bot_observer.BotObserver(Path(folder) / "observer.json", lambda: rows(states), send)
            with patch("bot_observer.time.time", side_effect=lambda: now[0]):
                observer.run_once()
                states["price-tracker"] = "error"
                with patch.object(bot_observer.supervisor_agent, "review_and_repair", return_value={"diagnosis": "Error de prueba", "confidence": 1, "restart": {"attempted": False, "ok": False, "message": "No se recomendó reinicio."}}):
                    observer.run_once()
                    observer.run_once()
                self.assertEqual(send.call_count, 1)
                now[0] += 60
                observer.run_once()
            self.assertEqual(send.call_count, 2)
            state = json.loads(observer.state_path.read_text())
            self.assertEqual(state["pending_notifications"], [])
            self.assertEqual(state["events"][-1]["kind"], "notified")

    def test_unknown_processes_are_ignored_and_log_limit_is_clamped(self):
        with tempfile.TemporaryDirectory() as folder:
            data = rows({}) + [{"id": "unknown", "state": "error"}]
            observer = bot_observer.BotObserver(Path(folder) / "observer.json", lambda: data, lambda _message: "sent")
            result = observer.run_once()
            self.assertEqual(result["issue_count"], 0)
            self.assertEqual(observer.logs_for(10000)["logs"][0]["text"].count("\n"), 0)

    def test_missing_process_is_reported_as_no_data(self):
        with tempfile.TemporaryDirectory() as folder:
            incomplete = rows({})[:-1]
            observer = bot_observer.BotObserver(Path(folder) / "observer.json", lambda: incomplete, lambda _message: "sent")
            state = observer.run_once()
            self.assertEqual(state["issue_count"], 1)
            self.assertEqual(state["issues"], ["entradas-madrid"])

    def test_state_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "target.json"
            target.write_text("{}")
            link = Path(folder) / "observer.json"
            link.symlink_to(target)
            observer = bot_observer.BotObserver(link, lambda: rows({}), lambda _message: "sent")
            with self.assertRaises(OSError):
                observer.run_once()


if __name__ == "__main__":
    unittest.main()
