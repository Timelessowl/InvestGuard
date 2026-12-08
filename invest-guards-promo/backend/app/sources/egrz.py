"""ЕГРЗ (egrz.ru): conclusions of expertise for one region from the register's open data export, collected daily.

Checked on the portal (08.12.2026): the register page's «Скачать в формате открытых данных» → CSV calls
GET {base}/openDataFile with an OData $filter and gets the export analysts load by hand (header, rows, a line with the time
it was made). {base} itself is the OData search ($count), /api/$metadata lists the fields: ExpertiseDate is when a record was
put in the register, SubjectRfCode the region. The service has no published description or limits and may change: the
manual import of the same export (template 'egrz') stays as the fallback, EGRZ_AUTO_COLLECT=0 turns collection off.
Rows go through the checks of that import (app/imports.py, app/construction.py): contacts are scrubbed, rows of private
persons and of other regions are dropped."""
import logging
import os
import re
from datetime import date, datetime, timedelta

from .. import imports as import_files
from ..common import TZ
from . import base, register
from .base import Batch, SourceAdapter, SourceDataError, env_int

log = logging.getLogger(__name__)

DEFAULT_BASE = 'https://open-api.egrz.ru/api/PublicRegistrationBook'
TEMPLATE = 'egrz'


def clock():
    return datetime.now(TZ).date()  # tests replace it


def parse_day(value):
    try:
        return date.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


@register('egrz')
class EgrzAdapter(SourceAdapter):
    produces = 'events'

    def __init__(self, source, http):
        super().__init__(source, http)
        self.base_url = (os.environ.get('EGRZ_BASE_URL') or self.options.get('baseUrl') or DEFAULT_BASE).rstrip('/')
        self.region = str(os.environ.get('EGRZ_REGION_CODE') or self.options.get('regionCode') or '66').strip()
        self.enabled = os.environ.get('EGRZ_AUTO_COLLECT', '1').strip().lower() not in ('0', 'false', 'no', 'off')
        # Every run reads the last days again: corrections and records put in the register late.
        self.window = max(1, env_int('EGRZ_WINDOW_DAYS', 30))
        self.start_days = max(1, env_int('EGRZ_START_DAYS', 180))
        self.chunk_days = max(1, env_int('EGRZ_CHUNK_DAYS', 31))
        self.delay = max(0, env_int('EGRZ_REQUEST_DELAY_SECONDS', 5))
        self.timeout = max(5, env_int('EGRZ_TIMEOUT_SECONDS', 120))
        self.titles = {}
        self.requests = 0

    def availability(self):
        if not self.enabled:
            return 'manual_only'
        ok = self.base_url.startswith('http') and re.fullmatch(r'\d{2}', self.region)
        return 'ready' if ok else 'not_configured'

    def not_ready_message(self):
        if not self.enabled:
            return 'Автоматический сбор выключен (EGRZ_AUTO_COLLECT=0): загрузите выгрузку реестра через импорт.'
        return 'Требуется настройка: EGRZ_BASE_URL должен быть http(s)-адресом реестра, EGRZ_REGION_CODE — код субъекта (66).'

    def attach(self, db):
        self.titles = import_files.type_titles(db)

    def region_filter(self):
        return f"SubjectRfCode eq '{self.region}'"

    def check(self):
        if self.availability() != 'ready':
            return False, self.not_ready_message()
        data = self.request_json(self.base_url, {'$filter': self.region_filter(), '$count': 'true', '$top': '0'}, attempts=1,
                                 timeout=min(self.timeout, 30))
        count = data.get('@odata.count') if isinstance(data, dict) else None
        if not isinstance(count, int):
            return False, 'Реестр ответил без числа записей: формат сервиса мог измениться. Загрузите выгрузку через импорт.'
        return True, f'Реестр доступен: заключений по субъекту {self.region} — {count}.'

    def periods(self, cursor, today):
        """Days by the date a record was put in the register, in parts of chunk_days: from the end of the last run less the
        window (the first run: start_days back) to today."""
        through = parse_day((cursor or {}).get('through'))
        start = min(through, today) - timedelta(days=self.window) if through else today - timedelta(days=self.start_days - 1)
        while start <= today:
            end = min(start + timedelta(days=self.chunk_days - 1), today)
            yield start, end
            start = end + timedelta(days=1)

    def fetch(self, cursor):
        config = import_files.load_config()
        template = config.find(TEMPLATE)
        if template is None:
            raise SourceDataError('Шаблон импорта egrz не настроен: разбирать выгрузку нечем.')
        today = clock()
        for first, last in self.periods(cursor, today):
            if self.requests:
                base.pause(self.delay)
            self.requests += 1
            query = f'date(ExpertiseDate) ge {first.isoformat()} and date(ExpertiseDate) le {last.isoformat()} and {self.region_filter()}'
            response = self.request(f'{self.base_url}/openDataFile', {'$filter': query, '$orderby': 'ExpertiseDate'},
                                    timeout=self.timeout)
            try:
                parsed = import_files.parse_file(response.content, template, empty_ok=True)
            except import_files.ImportFileError as error:
                raise SourceDataError(f'Выгрузка реестра за {first:%d.%m.%Y}–{last:%d.%m.%Y} не разобрана: {error}') from None
            import_files.check_rows(parsed.rows, template, config, self.titles, today)
            items = [row.item for row in parsed.rows if row.item is not None]
            log.info('ЕГРЗ %s–%s: %s rows, %s loaded, %s dropped', first, last, len(parsed.rows), len(items), len(parsed.rows) - len(items))
            yield Batch(events=items, rejected=len(parsed.rows) - len(items), cursor={'through': last.isoformat()})
