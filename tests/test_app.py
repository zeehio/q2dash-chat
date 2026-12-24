import unittest
from q2dash_chat.app import create_app
from q2dash_chat.config import load_config


class AppSmokeTests(unittest.TestCase):
    def test_create_app_with_config_and_factory(self):
        config = load_config({
            "Q2DASH_AUTH": "local",
            "Q2DASH_PUBLISHER": "none",
            "Q2DASH_APP_BACKEND": "sql",
            "Q2DASH_APP_DB_URL": "sqlite:////tmp/q2dash-app-test.sqlite",
            "Q2DASH_APP_FILES_DIR": "/tmp/q2dash-app-files",
            "Q2DASH_LLM_PROVIDER": "openai_compatible",
            "Q2DASH_LLM_BASE_URL": "https://openrouter.ai/api/v1",
            "Q2DASH_LLM_MODEL": "openai/test",
            "Q2DASH_LLM_API_KEY": "test-key",
            "Q2DASH_DATA_SOURCES": '{"local": {"ggsql_uri": "sqlite:////tmp/source.sqlite", "auth": "env"}}',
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
