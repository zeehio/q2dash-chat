import unittest
from q2dash_chat.app import create_app
from q2dash_chat.config import load_config


class AppSmokeTests(unittest.TestCase):
    def test_create_app_with_config_and_factory(self):
        config = load_config({
            "Q2DASH_CATALOG": "test_catalog",
            "Q2DASH_SCHEMA": "test_schema",
            "Q2DASH_VOLUME": "test_volume",
            "DATABRICKS_LLM_ENDPOINT": "llm",
            "DATABRICKS_HOST": "https://dbc.example.com",
            "Q2DASH_DATABRICKS_SOURCE_URI": "sqlite://:memory:",
        })
        app = create_app(config=config, service_factory=lambda cfg, headers: None)
        self.assertIsNotNone(app.ui)
        self.assertTrue(callable(app.server))

    def test_create_app_survives_bad_config_for_ui_error(self):
        # No env: the app object still constructs and shows the config error in UI.
        app = create_app(config=None, service_factory=lambda cfg, headers: None)
        self.assertIsNotNone(app.ui)


if __name__ == "__main__":
    unittest.main()
