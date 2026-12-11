import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "server"))

from document_capture_server import CaptureApplication, connect, initialize_database, make_handler  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402
from local_knowledge_models import KnowledgeAnalysis  # noqa: E402
from workspace_persistence import create_portable_archive, import_portable_archive  # noqa: E402


class SourceOffsetTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "workspace.sqlite3"
        initialize_database(self.database)
        self.application = CaptureApplication(self.database)
        self.vector = np.array([1., 0.], dtype=np.float32)
        models = self.application.models
        for name, value in (
            ("analyze", lambda text, progress=None: KnowledgeAnalysis("unicode evidence", self.vector, [], True, {})),
            ("embed", lambda texts: np.array([self.vector for _ in texts])),
            ("caption_fact", lambda text: "Saved evidence caption."),
        ):
            patcher = patch.object(models, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.application))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, method, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        connection.request(method, path, None if body is None else json.dumps(body),
                           {} if body is None else {"Content-Type": "application/json"})
        response = connection.getresponse()
        data = json.loads(response.read())
        connection.close()
        self.assertIn(response.status, (200, 201), data)
        return data

    def test_api_capture_and_annotation_preserve_codepoint_ranges_and_archive(self):
        for content, quote in (
            ("😀 Alpha text", "Alpha"),
            ("Lead A😀B tail", "A😀B"),
            ("Alpha 😀", "Alpha"),
            ("𠀀 𝛂 Alpha tail", "Alpha"),
            ("🇵🇱 👩‍🔬 Alpha tail", "👩‍🔬 Alpha"),
            ("😀 CAFE\u0301 and café", "CAFE\u0301"),
        ):
            with self.subTest(content=content):
                document = self.request("POST", "/api/documents", {"name": "unicode.txt", "content": content})["document"]
                start = content.index(quote)
                end = start + len(quote)
                result = self.request("POST", "/api/citations", {
                    "source": "unicode.txt", "highlight": quote, "context": content,
                    "document_id": document["id"], "document_start": start, "document_end": end,
                    "document_revision": document["revision"], "source_segments": [[start, end]],
                })
                self.request("POST", f"/api/documents/{document['id']}/annotations", {
                    "document_start": start, "document_end": end, "document_revision": document["revision"],
                    "quote": quote, "note": "Note on exact evidence",
                })
                current = self.request("GET", f"/api/documents/{document['id']}")["document"]
                self.assertEqual(current["content"], content)
                self.assertEqual(current["facts"][0]["document_start"], start)
                self.assertEqual(current["facts"][0]["document_end"], end)
                self.assertEqual(current["facts"][0]["source_segments"], [[start, end]])
                note = current["annotations"][0]
                self.assertEqual(content[note["document_start"]:note["document_end"]], quote)
                self.assertEqual(self.application.store.get(result["citation"]["id"])["highlight"], quote)

        with connect(self.database) as connection:
            before = [tuple(row) for row in connection.execute(
                "SELECT uid, highlight, document_start, document_end, source_segments FROM citations ORDER BY uid"
            )]
        initialize_database(self.database)
        target = Path(self.temporary.name) / "import.sqlite3"
        initialize_database(target)
        import_portable_archive(target, create_portable_archive(self.database), "replace")
        initialize_database(target)
        with connect(target) as connection:
            after = [tuple(row) for row in connection.execute(
                "SELECT uid, highlight, document_start, document_end, source_segments FROM citations ORDER BY uid"
            )]
        self.assertEqual(after, before)

    def test_discontiguous_formatted_source_segments_use_codepoints(self):
        content = '😀 Alpha **bold𠀀** $𝛂$ omega 👩‍🔬 tail'
        document = self.application.store.add_document("unicode.md", content)
        chunks = ["Alpha **bold𠀀**", "omega 👩‍🔬 tail"]
        segments = [[content.index(chunk), content.index(chunk) + len(chunk)] for chunk in chunks]
        result = self.request("POST", "/api/citations", {
            "source": "unicode.md", "highlight": "\n\n".join(chunks), "context": content,
            "document_id": document["id"], "document_start": segments[0][0], "document_end": segments[-1][1],
            "source_segments": segments,
        })
        fact = self.application.store.get_document(document["id"])["facts"][0]
        self.assertEqual(fact["source_segments"], segments)
        self.assertEqual(fact["highlight"], "\n\n".join(chunks))
        self.assertEqual(fact["id"], result["citation"]["id"])

    def test_working_document_commands_references_and_message_ranges_use_codepoints(self):
        store = self.application.store
        chat = store.create_chat("synthetic-provider")
        document_id = chat["workspace_document_id"]
        content = "😀 Alpha 👩‍🔬 tail"
        store.apply_document_commands(document_id, 0, [{"op": "insert", "at": 0, "text": content}])
        start, end = content.index("Alpha"), content.index("Alpha") + len("Alpha")
        captured = self.request("POST", "/api/citations", {
            "source": "Research chat", "highlight": "Alpha", "context": content,
            "document_id": document_id, "document_start": start, "document_end": end,
            "document_revision": 1, "source_segments": [[start, end]],
        })
        self.request("POST", f"/api/documents/{document_id}/annotations", {
            "document_start": start, "document_end": end, "document_revision": 1,
            "quote": "Alpha", "note": "Working document note",
        })
        message = store.add_chat_message(chat["id"], "user", content, [{
            "document_id": document_id, "document_start": start, "document_end": end,
            "document_revision": 1, "quote": "Alpha",
        }])
        reference = store.get_chat(chat["id"])["messages"][0]["references"][0]
        self.assertEqual(reference["quote"], "Alpha")
        self.assertEqual((reference["document_start"], reference["document_end"]), (start, end))
        self.request("POST", "/api/citations", {
            "source": "Research chat", "highlight": "Alpha", "context": content,
            "chat_message_id": message["id"], "chat_start": start, "chat_end": end,
            "source_segments": [[start, end]],
        })
        self.request("POST", f"/api/chat-messages/{message['id']}/annotations", {
            "message_start": start, "message_end": end, "note": "Message note",
        })
        store.apply_document_commands(document_id, 1, [{"op": "insert", "at": 0, "text": "👩‍🔬 "}])
        current = store.get_document(document_id)
        fact = next(fact for fact in current["facts"] if fact["id"] == captured["citation"]["id"])
        self.assertEqual(current["content"][fact["document_start"]:fact["document_end"]], "Alpha")
        self.assertEqual(fact["document_start"], start + len("👩‍🔬 "))
        self.assertEqual(current["annotations"][0]["document_start"], fact["document_start"])
        saved_message = store.get_chat(chat["id"])["messages"][0]
        self.assertEqual(saved_message["content"], content)
        self.assertEqual(saved_message["facts"][0]["chat_start"], start)
        self.assertEqual(saved_message["annotations"][0]["message_start"], start)


if __name__ == "__main__":
    unittest.main()
