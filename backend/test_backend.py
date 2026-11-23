import json
import unittest
import urllib.error
import urllib.request

from backend.agents import list_agents
from backend.server import start_background_server, stop_server


class BackendTests(unittest.TestCase):
    def test_agent_list_shape(self):
        agents = list_agents()
        self.assertIsInstance(agents, list)
        self.assertGreaterEqual(len(agents), 1)
        seen = set()
        for agent in agents:
            self.assertIn("id", agent)
            self.assertIn("name", agent)
            self.assertTrue(agent["id"])
            self.assertTrue(agent["name"])
            self.assertNotIn(agent["id"], seen)
            seen.add(agent["id"])

    def test_http_returns_agent_list(self):
        server = start_background_server()
        self.addCleanup(stop_server, server)
        port = server.server_address[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/agents", timeout=5) as response:
            self.assertEqual(response.status, 200)
            payload = json.load(response)
        self.assertEqual(payload["agents"], list_agents())

    def test_unknown_path_is_404(self):
        server = start_background_server()
        self.addCleanup(stop_server, server)
        port = server.server_address[1]
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/missing", timeout=5)
        self.assertEqual(caught.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
