from django.apps import AppConfig


class StudioConfig(AppConfig):
    name = 'studio'

    def ready(self):
        # Register lifecycle cleanup for generic embedding records.
        from studio import signals  # noqa: F401
