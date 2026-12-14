from django.apps import AppConfig


class AppConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'app'

    def ready(self):
        from .category_covers import connect as connect_category_covers
        from .search_index import connect as connect_search_index
        from .seo.signals import connect
        connect()
        connect_category_covers()
        connect_search_index()
