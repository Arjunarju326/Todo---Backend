from django.apps import AppConfig


class ApiConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'api'

    def ready(self):
        # Niva v3 activity event log
        from api import signals_activity  # noqa: F401

        # One shared Gemini quota back-off for new and legacy call sites.
        try:
            from api.niva.services.llm import install_legacy_guard

            install_legacy_guard()
        except Exception:  # noqa: BLE001
            pass

