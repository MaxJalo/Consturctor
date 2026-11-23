import unittest

from backend.server import start_background_server, stop_server
from desktop.agent_list import open_agent_list


class OpenAgentListScenario(unittest.TestCase):
    def test_desktop_opens_agent_list(self):
        """Десктоп открывает список агентов через API."""
        server = start_background_server()
        self.addCleanup(stop_server, server)
        port = server.server_address[1]
        agents = open_agent_list(f"http://127.0.0.1:{port}")
        self.assertIsInstance(agents, list)
        self.assertGreaterEqual(len(agents), 1)
        self.assertTrue(agents[0]["id"])
        self.assertTrue(agents[0]["name"])


if __name__ == "__main__":
    unittest.main()
