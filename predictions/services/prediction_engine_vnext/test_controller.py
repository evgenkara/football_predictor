import unittest

from .controller import fit_controller


def rows(actual, n=200):
    return [
        {
            "split": "TRAIN",
            "market_over": 0.4,
            "model_over": 0.8,
            "actual_over": actual,
        }
        for _ in range(n)
    ]


class ControllerTests(unittest.TestCase):

    def test_model_helps(self):
        controller = fit_controller(rows(1))
        result = controller.predict(rows(1)[0])
        self.assertGreater(result["over"], 0.4)
        self.assertEqual(result["official_pick"], "NO_PICK")

    def test_market_better(self):
        controller = fit_controller(rows(0))
        result = controller.predict(rows(0)[0])
        self.assertEqual(result["source"], "MARKET")
        self.assertEqual(result["over"], 0.4)

    def test_insufficient_training(self):
        controller = fit_controller(rows(1, 10))
        self.assertEqual(
            controller.predict(rows(1)[0])["model_weight"],
            0,
        )

    def test_dev_training_rejected(self):
        data = rows(1)
        data[0]["split"] = "DEV"
        with self.assertRaises(ValueError):
            fit_controller(data)
