from django.test import SimpleTestCase

from data_collector.sofascore.client import SofaScoreClient


class SofaScoreClientTest(SimpleTestCase):

    def test_get_event(self):
        client = SofaScoreClient()

        data = client.get("/event/11352523")

        self.assertIsInstance(data, dict)
        self.assertIn("event", data)

        client.close()