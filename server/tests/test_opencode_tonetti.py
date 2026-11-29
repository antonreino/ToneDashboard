import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import opencode_tonetti as bridge


class OpenCodeBridgeTests(unittest.TestCase):
    def test_loopback_only_and_basic_auth_config_not_echoed(self):
        with patch.dict("os.environ", {"OPENCODE_BASE_URL":"http://example.com:49374"}):
            with self.assertRaisesRegex(bridge.OpenCodeError, "loopback"):
                bridge._base_url()
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"service.json";path.write_text(json.dumps({"username":"opencode","password":"never-print-this"}))
            with patch.dict("os.environ", {"OPENCODE_SERVICE_CONFIG":str(path)}):
                self.assertEqual(bridge._credentials(),("opencode","never-print-this"))

    def test_sessions_are_persistent_per_conversation_and_project_scoped(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);calls=[]
            def request(method, endpoint, payload=None, **kwargs):
                calls.append((method,endpoint,payload))
                if endpoint=="/session":return {"id":"ses_test"}
                if endpoint=="/session/ses_test":return {"location":{"directory":str(Path(bridge.__file__).resolve().parents[1])}}
                return None
            with patch.object(bridge,"_request",side_effect=request):
                self.assertEqual(bridge._get_or_create_session(root,7),"ses_test")
                self.assertEqual(bridge._get_or_create_session(root,7),"ses_test")
            self.assertEqual(sum(endpoint=="/session" for _,endpoint,_ in calls),1)
            self.assertIn(("POST","/session/ses_test/agent",{"agent":"build"}),calls)
            self.assertTrue(any(endpoint=="/session/ses_test/model" and payload=={"model":bridge.DEFAULT_MODEL} for _,endpoint,payload in calls))

    def test_completed_assistant_text_is_selected_and_tool_events_ignored(self):
        messages=[
            {"type":"assistant","time":{"created":1,"completed":2},"content":[{"type":"reasoning","text":"hidden"},{"type":"text","text":"Respuesta desde Build"}],"tokens":{"input":20,"output":4}},
            {"type":"user","content":[{"type":"text","text":"pregunta"}]},
        ]
        answer,item=bridge._answer(messages)
        self.assertEqual(answer,"Respuesta desde Build")
        self.assertEqual(item["tokens"]["output"],4)
        with self.assertRaisesRegex(bridge.OpenCodeError,"vacía"):
            bridge._answer([{"type":"assistant","time":{"created":1,"completed":2},"content":[{"type":"reasoning","text":"hidden"}]}])
        with self.assertRaisesRegex(bridge.OpenCodeError,"no completó"):
            bridge._answer([{"type":"assistant","time":{"created":1,"completed":None},"content":[]}])
        with self.assertRaisesRegex(bridge.OpenCodeError,"proveedor de modelo"):
            bridge._answer([{"type":"assistant","time":{"created":1,"completed":2},"error":{"type":"provider.transport","message":"private endpoint"},"content":[]}])

    def test_generate_calls_build_agent_and_reports_opencode_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);root.mkdir(exist_ok=True)
            assistant={"type":"assistant","time":{"created":1000,"completed":2300},"content":[{"type":"text","text":"Respuesta Build"}],"tokens":{"input":22,"output":6}}
            messages=[assistant]
            calls=[]
            def request(method,endpoint,payload=None,**kwargs):
                calls.append((method,endpoint,payload))
                if endpoint=="/session":return {"id":"ses_integration"}
                if endpoint=="/session/ses_integration/message":return messages
                if endpoint=="/session/ses_integration":return {"location":{"directory":str(Path(bridge.__file__).resolve().parents[1])}}
                return None
            metrics={}
            with patch.object(bridge,"_request",side_effect=request):
                answer,evidence=bridge.generate(root,"ignored","hola",conversation_id=11,telemetry=metrics)
            self.assertEqual(answer,"Respuesta Build")
            self.assertEqual(metrics["path"],"opencode")
            self.assertEqual(metrics["eval_count"],6)
            self.assertEqual(evidence[0]["reference"],"opencode:ses_integration")
            self.assertTrue(any(endpoint.endswith("/prompt") and payload and "PETICIÓN ACTUAL" in payload["text"] for _,endpoint,payload in calls))
            self.assertIn(("POST","/experimental/session/ses_integration/wait",None),calls)

    def test_request_authenticates_and_never_logs_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"service.json";path.write_text('{"password":"private"}')
            with patch.dict("os.environ", {"OPENCODE_SERVICE_CONFIG":str(path)}),patch.object(bridge.urllib.request,"urlopen") as urlopen:
                response=type("Response",(),{"read":lambda self,n:b'{"data":{"ok":true}}',"__enter__":lambda self:self,"__exit__":lambda *args:None})()
                urlopen.return_value=response
                self.assertEqual(bridge._request("GET","/session"),{"ok":True})
                request=urlopen.call_args.args[0]
                self.assertEqual(request.full_url,"http://127.0.0.1:49374/api/session")
                self.assertIn("Authorization",request.headers)
                self.assertNotIn("private",request.full_url)

    def test_attachment_text_and_image_paths_are_bounded(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);folder=root/"attachments";folder.mkdir();ident="a"*32
            (folder/(ident+".jpg")).write_bytes(b"jpeg")
            text=bridge._attachment_prompt(root,[ident],lambda ids:("nota segura",["base64"]))
            self.assertIn("nota segura",text);self.assertIn(str(folder/(ident+".jpg")),text)
            (folder/(ident+".jpg")).unlink()
            with self.assertRaises(bridge.OpenCodeError):bridge._attachment_prompt(root,[ident],lambda ids:("",["base64"]))

    def test_file_review_and_missing_file_always_reach_build_agent(self):
        with tempfile.TemporaryDirectory() as temporary:
            base=Path(temporary);root=base/"ToneDashboard"/"data"/"tonetti";root.mkdir(parents=True)
            source=base/"pokémon.py";source.write_text("import requests\ndef load(url):\n    return requests.get(url).content\n",encoding="utf-8")
            db=sqlite3.connect(root/"chat.sqlite3")
            db.executescript("CREATE TABLE messages(id INTEGER PRIMARY KEY,conversation_id INTEGER,role TEXT,content TEXT,state TEXT);")
            db.execute("INSERT INTO messages VALUES(1,1,'user','password=privada','done')");db.commit();db.close()
            assistant={"type":"assistant","time":{"created":10,"completed":20},"content":[{"type":"text","text":"Revisaré el código."}]}
            requests=[]
            def request(method,endpoint,payload=None,**kwargs):
                requests.append((method,endpoint,payload))
                if endpoint=="/session":return {"id":"ses_review"}
                if endpoint=="/session/ses_review/message":return [assistant]
                if endpoint=="/session/ses_review":return {"location":{"directory":str(Path(bridge.__file__).resolve().parents[1])}}
                return None
            with patch.object(bridge,"_projects_root",return_value=base),patch.object(bridge,"_request",side_effect=request):
                answer,evidence=bridge.generate(root,"ignored","Revisa Pokemon.py en la carpeta raíz de Scripts",telemetry={})
            prompt=next(payload["text"] for _,endpoint,payload in requests if endpoint.endswith("/prompt"))
            self.assertIn("requests.get(url).content",prompt)
            self.assertNotIn("privada",prompt)
            self.assertEqual(answer,"Revisaré el código.")
            self.assertEqual(evidence[0]["source"],"agent")
            requests.clear()
            with patch.object(bridge,"_projects_root",return_value=base),patch.object(bridge,"_request",side_effect=request):
                bridge.generate(root,"ignored","Revisa ausente.py",conversation_id=2,telemetry={})
            missing_prompt=next(payload["text"] for _,endpoint,payload in requests if endpoint.endswith("/prompt"))
            self.assertIn("no existe bajo",missing_prompt)
            self.assertNotIn("privada",bridge._recent_user_context(root,1))


if __name__ == "__main__":
    unittest.main()
