"""Structured data from regional organisations: rows come with a CSV upload confirmed by an analyst (app/imports.py),
nothing is fetched on schedule."""
from . import register
from .base import SourceAdapter


@register('import')
class ImportAdapter(SourceAdapter):
    produces = 'events'
    scheduled = False

    def availability(self):
        return 'manual_only'

    def check(self):
        return True, 'Данные загружаются файлом от организации, сетевой проверки нет.'

    def fetch(self, cursor):
        return iter(())
