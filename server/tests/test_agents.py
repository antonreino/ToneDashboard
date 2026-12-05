import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import agents
import openclaw_bridge


class AgentRegistryTests(unittest.TestCase):
    def setUp(self):
        with agents._RUN_LOCK:
            agents._RUNS.clear()

    def test_list_reads_openclaw_agents_and_hides_internal_repair_profile(self):
        rows = [
            {"id": "main", "name": "Tonetti", "role": "Agente de código", "model_name": "ChatGPT · OpenClaw"},
            {"id": "centinela", "name": "Centinela", "role": "Supervisor de servicios", "model_name": "ChatGPT · OpenClaw"},
        ]
        with patch.object(openclaw_bridge, "agents", return_value=rows), patch.object(openclaw_bridge, "health", return_value=True):
            actual = agents.list_agents()
        self.assertEqual([row["id"] for row in actual], ["main", "centinela"])
        self.assertEqual(actual[0]["state"], "ready")
        self.assertEqual(actual[1]["state_label"], "Disponible · OpenClaw")
        self.assertNotIn("conversation", json.dumps(actual).lower())

    def test_add_agent_registers_in_openclaw_not_in_a_local_model_registry(self):
        with patch.object(openclaw_bridge, "add_agent", return_value={"id": "revisor", "name": "Revisor"}) as add:
            result, code = agents.add_agent({"name": "Revisor"})
            bad, bad_code = agents.add_agent({"name": "Revisor", "model_id": "local"})
        self.assertEqual((code, result["agent"]["id"]), (201, "revisor"))
        self.assertEqual(bad_code, 400)
        add.assert_called_once_with("Revisor")

    def test_chat_validates_history_conversation_and_agent_before_start(self):
        conversation_id = "a" * 32
        valid = {"message": "ayúdame", "history": [], "conversation_id": conversation_id}
        catalog = [{"id": "main", "name": "Tonetti", "role": "Agente de código", "model_name": "ChatGPT · OpenClaw"}]
        with patch.object(openclaw_bridge, "agents", return_value=catalog), patch.object(openclaw_bridge, "health", return_value=True), patch.object(agents.threading, "Thread") as thread:
            accepted, status = agents.start_chat("main", valid)
            malformed, bad_status = agents.start_chat("main", {**valid, "history": [{"role": "system", "content": "no"}]})
            invalid_session, invalid_status = agents.start_chat("main", {**valid, "conversation_id": "../other"})
            missing, missing_status = agents.start_chat("nope", valid)
        self.assertEqual(status, 202)
        self.assertEqual(bad_status, 400)
        self.assertEqual(invalid_status, 400)
        self.assertEqual(missing_status, 404)
        self.assertEqual(thread.call_count, 1)
        self.assertEqual(agents.run_status(accepted["run_id"])["status"], "running")

    def test_completed_chat_uses_openclaw_agent_and_keeps_transcript_out_of_run_state(self):
        run_id = "b" * 32
        conversation_id = "c" * 32
        catalog = [{"id": "main", "name": "Tonetti", "role": "Agente de código", "model_name": "ChatGPT · OpenClaw"}]
        with agents._RUN_LOCK:
            agents._RUNS[run_id] = {
                "id": run_id, "agent_id": "main", "conversation_id": conversation_id,
                "new_session": True, "message": "verifica esto", "status": "running", "reply": "", "updated": 0,
            }
        with patch.object(openclaw_bridge, "agents", return_value=catalog), patch.object(openclaw_bridge, "chat", return_value="Pruebas correctas.") as chat:
            agents._run(run_id, catalog[0])
        self.assertEqual(agents.run_status(run_id)["status"], "complete")
        self.assertEqual(agents.run_status(run_id)["reply"], "Pruebas correctas.")
        self.assertNotIn("conversation_id", agents._RUNS[run_id])
        self.assertNotIn("message", agents._RUNS[run_id])
        self.assertEqual(chat.call_args.args[:2], ("main", conversation_id))
        self.assertTrue(chat.call_args.kwargs["new_session"])

    def test_bridge_requires_authenticated_loopback_gateway(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "openclaw.json"
            path.write_text(json.dumps({"gateway": {"bind": "lan", "port": 18789, "auth": {"mode": "token", "token": "never printed"}}}))
            with patch.object(openclaw_bridge, "CONFIG_PATH", path):
                with self.assertRaises(openclaw_bridge.OpenClawError):
                    openclaw_bridge._config()

    def test_bridge_catalog_only_exposes_agents_with_the_expected_file_workspace_policy(self):
        safe_tools = {"profile": "coding", "allow": ["read", "write", "edit", "apply_patch"], "fs": {"workspaceOnly": True}}
        config = {
            "gateway": {"bind": "loopback", "port": 18789, "auth": {"mode": "token", "token": "test"}},
            "agents": {"entries": {
                "main": {"name": "Tonetti", "workspace": str(openclaw_bridge.PROJECT_ROOT), "tools": safe_tools},
                "centinela": {"name": "Centinela", "workspace": str(openclaw_bridge.WORKSPACES / "centinela"), "tools": {"profile": "minimal"}},
                "unsafe": {"name": "Unsafe", "workspace": "/tmp/unsafe", "tools": {"profile": "coding", "allow": ["exec"]}},
                "centinela-repair": {"name": "Interno", "workspace": str(openclaw_bridge.WORKSPACES / "centinela"), "tools": safe_tools},
            }},
        }
        with patch.object(openclaw_bridge, "CONFIG_PATH") as config_path:
            config_path.read_text.return_value = json.dumps(config)
            self.assertEqual([row["id"] for row in openclaw_bridge.agents()], ["main", "centinela"])

    def test_bridge_chat_refuses_unreviewed_agent_tool_policies(self):
        config = {
            "gateway": {"bind": "loopback", "port": 18789, "auth": {"mode": "token", "token": "test"}},
            "agents": {"entries": {"unsafe": {"workspace": "/tmp/unsafe", "tools": {"profile": "coding", "allow": ["exec"]}}}},
        }
        with patch.object(openclaw_bridge, "CONFIG_PATH") as config_path, patch.object(openclaw_bridge.urllib.request, "urlopen") as urlopen:
            config_path.read_text.return_value = json.dumps(config)
            with self.assertRaises(openclaw_bridge.OpenClawError):
                openclaw_bridge.chat("unsafe", "e" * 32, "system", "hola", new_session=True)
            urlopen.assert_not_called()

    def test_new_agent_uses_a_private_workspace_and_does_not_replace_hidden_config(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "agents"
            config = {"agents": {"entries": {"revisor": {"tools": {"allow": ["exec"]}}}}}
            with patch.object(openclaw_bridge, "_config", return_value=("http://127.0.0.1:18789", "test", config)), \
                 patch.object(openclaw_bridge, "WORKSPACES", root), \
                 patch.object(openclaw_bridge, "OPENCLAW_BIN", Path(temp) / "openclaw"), \
                 patch.object(openclaw_bridge.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
                result = openclaw_bridge.add_agent("Revisor")
            self.assertEqual(result["id"], "revisor-2")
            workspace = root / "revisor-2"
            self.assertEqual(workspace.stat().st_mode & 0o777, 0o700)
            payload = json.loads(run.call_args.kwargs["input"])
            entry = payload["agents"]["entries"]["revisor-2"]
            self.assertEqual(entry["workspace"], str(workspace))
            self.assertEqual(entry["tools"]["allow"], ["read", "write", "edit", "apply_patch"])
            self.assertTrue(entry["tools"]["fs"]["workspaceOnly"])

    def test_bridge_posts_to_selected_openclaw_agent_with_stable_private_user(self):
        bridge_config = {
            "gateway": {"bind": "loopback", "port": 18789, "auth": {"mode": "token", "token": "private-test-token"}},
            "agents": {"entries": {
                "main": {},
                "centinela-repair": {
                    "workspace": str(openclaw_bridge.WORKSPACES / "centinela"),
                    "tools": {"profile": "coding", "allow": ["read", "write", "edit", "apply_patch"], "fs": {"workspaceOnly": True}},
                },
            }},
        }
        response_body = json.dumps({"choices": [{"message": {"content": "Hola"}}]}).encode()

        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): return None
            def read(self, size): return response_body

        conversation_id = "d" * 32
        with patch.object(openclaw_bridge, "CONFIG_PATH") as config_path, patch.object(openclaw_bridge.urllib.request, "urlopen", return_value=Response()) as urlopen:
            config_path.read_text.return_value = json.dumps(bridge_config)
            result = openclaw_bridge.chat("centinela-repair", conversation_id, "system", "mensaje", new_session=True)
        self.assertEqual(result, "Hola")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:18789/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer private-test-token")
        body = json.loads(request.data)
        self.assertEqual(body["model"], "openclaw/centinela-repair")
        self.assertEqual(body["user"], f"tone-dashboard:centinela-repair:{conversation_id}")
        self.assertEqual([item["role"] for item in body["messages"]], ["system", "user"])


if __name__ == "__main__":
    unittest.main()
