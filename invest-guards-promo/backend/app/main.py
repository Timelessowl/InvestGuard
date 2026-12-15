import csv
import io
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from . import analytics as live_analytics, construction, events, imports, land, organizations, projects, scoring, service, umami, watchlist
from .agent import Agent
from .auth import AuthSettings
from .collectors import collect_source
from .sources.runner import check_source, last_runs, request_run
from .focus import FocusClient, FocusError, FocusInputError, FocusLimitExceeded
from .database import CandidateRecord, ExportRecord, MetadataRecord, initialize, make_engine, session_factory
from .llm import BudgetExceeded, LlmClient, LlmError
from .net import http_client
from .pipeline import process_pending, stage_counts
from .schemas import (
    Assessment, Candidate, CandidatePatch, CandidateView, ChatReply, ChatRequest, CollectResult, ConstructionProjectDetail,
    ConstructionProjectPage, DataSource, DocumentOut, EventDetail, EventLinkRequest, EventOut, EventPage, EventReviewRequest,
    EventType, ExportResult, FocusUsage, IdentifierRequest, ImportBatch, ImportBatchDetail, ImportConfirm, ImportTemplates,
    LandLotDetail, LandLotPage, LandReference, LiveAnalytics, LlmUsage, MergeRequest, NewSignal, OrganizationDetail, OrganizationPage,
    PilotAnalytics, ProcessingStatus, ProjectHistory, ProjectPatch, RelatedProjects, RelationRequest, RiskCheckRequest,
    SourceCheck, SourceRun, SplitRequest, SplitResult, State, WatchlistCleared, WatchlistImportReport, WatchlistOverview,
)
from .worker import start_background

log = logging.getLogger(__name__)
# Raw CSV only: a browser sends the file text, curl may send bytes; multipart and JSON are refused. text/plain and
# a missing type are refused too: a page on another site can send them in a form without a CORS preflight (CSRF).
CSV_TYPES = {'text/csv', 'text/tab-separated-values', 'application/csv', 'application/vnd.ms-excel', 'application/octet-stream'}
UNSAFE_METHODS = {'POST', 'PUT', 'PATCH', 'DELETE'}
TOO_LARGE = 'Файл больше 2 МБ. Перечень на несколько сотен организаций занимает десятки килобайт: проверьте, тот ли это файл.'


def csv_text(candidates):
    output = io.StringIO(newline='')
    output.write('﻿')
    writer = csv.writer(output, delimiter=';', quoting=csv.QUOTE_ALL, lineterminator='\r\n')
    writer.writerow(['ID', 'Компания', 'ИНН', 'Отрасль', 'Муниципалитет', 'Сигнал', 'Стадия', 'Инвестиции', 'Приоритет', 'Ответственный',
                     'Следующее действие', 'Риск (Контур.Фокус)'])
    verdicts = {'red': 'Красный', 'yellow': 'Жёлтый', 'green': 'Зелёный'}
    for c in candidates:
        row = [c.id, c.company, c.inn or '', c.sector, c.city, c.signal, c.stage, c.amount, c.score, c.owner, c.nextAction,
               verdicts[c.risk.verdict] if c.risk else 'Не проверен']
        writer.writerow(["'" + str(v) if re.match(r'^[\s\x00-\x1f]*[=+@-]', str(v)) else v for v in row])
    return output.getvalue()


async def read_csv_body(request, limit, too_large):
    """CSV bytes of the request body; the size is checked while reading, before the whole body is in memory."""
    kind = request.headers.get('content-type', '').split(';')[0].strip().lower()
    if kind not in CSV_TYPES:
        raise HTTPException(415, 'Отправьте файл как есть в теле запроса с заголовком Content-Type: text/csv, без multipart и JSON.')
    declared = request.headers.get('content-length', '')
    if declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, too_large)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise HTTPException(413, too_large)
    if not bytes(body).strip():
        raise HTTPException(400, 'Файл пустой.')
    return bytes(body)


class ProcessRequest(BaseModel):
    limit: int = Field(default=10, ge=1, le=30)


def create_app(database_url=None, llm_transport=None, fetch_transport=None, llm_settings=None, worker=None,
               focus_transport=None, focus_settings=None):
    @asynccontextmanager
    async def lifespan(app):
        # Fail closed before connecting to the database or starting model work.
        app.state.auth = AuthSettings.from_env()
        engine = make_engine(database_url)
        stop = None
        try:
            initialize(engine)
            app.state.sessions = session_factory(engine)
            app.state.llm = LlmClient(engine, llm_settings, llm_transport)
            app.state.http = http_client(fetch_transport)
            app.state.focus = FocusClient(engine, focus_settings, focus_transport)
            watchlist.sync_file(app.state.sessions)
            if (worker if worker is not None else os.environ.get('PIPELINE_WORKER') == '1'):
                stop = start_background(app.state.sessions, app.state.llm, app.state.http, app.state.focus)
            yield
        finally:
            if stop:
                stop.set()
            engine.dispose()

    app = FastAPI(title='ИнвестСигнал API', version='0.2.0', lifespan=lifespan,
                  docs_url='/api/docs', openapi_url='/api/openapi.json', redoc_url=None)

    @app.middleware('http')
    async def authenticate(request: Request, call_next):
        # The browser adds cached Basic credentials to a form sent from another site: such changes are refused.
        # Clients without the header (curl, older browsers) and the UI on its own origin pass.
        if request.method in UNSAFE_METHODS and request.headers.get('sec-fetch-site', 'same-origin') not in ('same-origin', 'none'):
            return JSONResponse(status_code=403, content={'detail': 'Запрос с другого сайта отклонён.'}, headers={'Cache-Control': 'no-store'})
        if request.url.path != '/api/health':
            try:
                await request.app.state.auth.verify(request)
            except HTTPException as error:
                return JSONResponse(status_code=error.status_code, content={'detail': error.detail},
                                    headers={**(error.headers or {}), 'Cache-Control': 'no-store'})
        return await call_next(request)

    def session(request: Request):
        with request.app.state.sessions() as db:
            yield db

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request, error):
        log.error('Database operation failed: %s', type(error).__name__)
        return JSONResponse(status_code=503, content={'detail': 'Сервер временно недоступен. Изменения не сохранены. Повторите попытку.'})

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        def describe(e):
            field = '.'.join(str(p) for p in e['loc'][1:])
            return f'{field}: {e["msg"]}' if field else e['msg']
        return JSONResponse(status_code=422, content={'detail': 'Проверьте поля запроса: ' + '; '.join(describe(e) for e in error.errors())})

    @app.exception_handler(service.NotFound)
    async def not_found(request, error):
        return JSONResponse(status_code=404, content={'detail': str(error)})

    @app.exception_handler(service.Conflict)
    async def conflict(request, error):
        return JSONResponse(status_code=409, content={'detail': str(error)})

    @app.exception_handler(FocusError)
    async def focus_error(request, error):
        status = 400 if isinstance(error, FocusInputError) else 429 if isinstance(error, FocusLimitExceeded) else 502
        return JSONResponse(status_code=status, content={'detail': str(error)})

    @app.exception_handler(watchlist.WatchlistError)
    async def watchlist_error(request, error):
        # The message names a line and a reason, never cell values.
        return JSONResponse(status_code=400, content={'detail': str(error)})

    @app.exception_handler(imports.ImportFileError)
    async def import_file_error(request, error):
        return JSONResponse(status_code=400, content={'detail': str(error)})

    @app.exception_handler(LlmError)
    async def llm_error(request, error):
        return JSONResponse(status_code=429 if isinstance(error, BudgetExceeded) else 502, content={'detail': str(error)})

    def pipeline_stats(request, db):
        return {'stages': stage_counts(db), 'usage': request.app.state.llm.usage(), 'focus': request.app.state.focus.usage()}

    @app.get('/api/health', description="mode: 'demo' — в базе только демонстрационные карточки, 'live' — есть собранные данные.")
    def health(db: Session = Depends(session)):
        db.execute(text('SELECT 1'))
        return {'status': 'ok', 'database': 'ok', 'mode': 'live' if live_analytics.has_data(db) else 'demo'}

    @app.get('/api/auth/check', include_in_schema=False, status_code=204)
    def auth_check():
        return Response(status_code=204, headers={'Cache-Control': 'no-store'})

    @app.get('/api/state', response_model=State)
    def state(request: Request, db: Session = Depends(session)):
        return State(candidates=watchlist.annotate(db, service.list_candidates(db)), sources=service.list_sources(db),
                     pilotAnalytics=db.get(MetadataRecord, 'pilot_analytics').payload, pipeline=pipeline_stats(request, db))

    @app.get('/api/candidates', response_model=list[CandidateView])
    def candidates(db: Session = Depends(session)):
        return watchlist.annotate(db, service.list_candidates(db))

    @app.get('/api/candidates/{candidate_id}', response_model=CandidateView)
    def candidate(candidate_id: str, db: Session = Depends(session)):
        return watchlist.annotate(db, [service.get_candidate(db, candidate_id)])[0]

    @app.post('/api/candidates', response_model=Candidate, status_code=201)
    def create(input: NewSignal, db: Session = Depends(session)):
        return service.create_manual(db, input)

    @app.patch('/api/candidates/{candidate_id}', response_model=Candidate)
    def update(candidate_id: str, patch: CandidatePatch, db: Session = Depends(session)):
        return service.patch_candidate(db, candidate_id, patch)

    @app.post('/api/candidates/{candidate_id}/risk-check', response_model=Candidate,
              description='Проверка инициатора по ИНН в Контур.Фокусе: флаги рисков и вердикт. Тратит лимит на новые ИНН.')
    def risk_check(candidate_id: str, input: RiskCheckRequest, request: Request, db: Session = Depends(session)):
        return service.check_candidate(db, request.app.state.focus, candidate_id, input.inn, input.force)

    @app.get('/api/focus/usage', response_model=FocusUsage)
    def focus_usage(request: Request):
        return request.app.state.focus.usage()

    @app.get('/api/sources', response_model=list[DataSource])
    def sources(db: Session = Depends(session)):
        return service.list_sources(db)

    @app.post('/api/sources/{source_id}/collect', response_model=CollectResult,
              description='Новостной источник собирается сразу. Источник событий ставится в очередь worker: полная выгрузка '
                          'идёт минутами и не укладывается в таймаут запроса.')
    def collect(source_id: str, request: Request, db: Session = Depends(session)):
        source = service.get_source(db, source_id)
        if source.produces == 'events':
            # An events source never fetches inside the HTTP request.
            if not source.enabled:
                raise service.Conflict('Источник отключён в настройках, сбор не запускается.')
            if source.connection == 'no_access':
                raise service.Conflict('Источник отклонил ключ или доступ: исправьте настройку и нажмите «Проверить».')
            if source.connection == 'ready':
                request_run(db, source_id)
                return CollectResult(source=service.get_source(db, source_id), added=0, queued=True)
            # Not configured or file-only: the runner only records the reason, without network.
        _, added = collect_source(db, source_id, request.app.state.http)
        return CollectResult(source=service.get_source(db, source_id), added=added)

    @app.post('/api/sources/{source_id}/check', response_model=SourceCheck,
              description='Лёгкая проверка доступности источника, данные не сохраняются.')
    def check(source_id: str, request: Request, db: Session = Depends(session)):
        try:
            return check_source(db, source_id, request.app.state.http)
        except LookupError:
            raise service.NotFound('Источник не найден.')

    @app.get('/api/sources/{source_id}/runs', response_model=list[SourceRun])
    def source_runs(source_id: str, limit: int = Query(20, ge=1, le=100), db: Session = Depends(session)):
        service.get_source(db, source_id)
        return last_runs(db, source_id, limit)

    @app.get('/api/event-types', response_model=list[EventType])
    def event_types(db: Session = Depends(session)):
        return events.event_types(db)

    @app.get('/api/events', response_model=EventPage)
    def event_list(type: list[str] | None = Query(None, description='Код типа события, можно несколько'),
                   inn: str | None = Query(None, pattern=r'^(\d{10}|\d{12})$'),
                   company: str | None = Query(None, max_length=200), municipality: str | None = Query(None, max_length=120),
                   source: str | None = Query(None, max_length=100), processing: ProcessingStatus | None = None,
                   candidate: str | None = Query(None, max_length=30), date_from: date | None = None, date_to: date | None = None,
                   on_watchlist: bool | None = Query(None, alias='watchlist',
                                                     description='true — только события организаций из перечня важных, false — остальные'),
                   limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0, le=1_000_000), db: Session = Depends(session)):
        if type and (len(type) > 30 or any(len(t) > 64 for t in type)):
            raise HTTPException(422, 'Проверьте поля запроса: type — не больше 30 кодов до 64 символов.')
        return events.list_events(db, type, inn, company, municipality, source, processing, candidate, date_from, date_to, limit, offset,
                                  on_watchlist)

    @app.get('/api/events/{event_id}', response_model=EventDetail)
    def event_detail(event_id: int = Path(ge=1, le=2 ** 63 - 1), db: Session = Depends(session)):
        detail = events.get_event(db, event_id)
        detail.lot = land.lot_for_event(db, event_id)
        detail.project = construction.project_for_event(db, event_id)
        return detail

    @app.get('/api/land-lots', response_model=LandLotPage,
             description='Лоты торгов по земле и нежилой недвижимости (ГИС Торги) с текущим статусом. Победитель — только юрлицо с ИНН.')
    def land_lots(land_class: str | None = Query(None, alias='class', max_length=32, description='Класс назначения: industrial, '
                                                                                                    'commercial, residential…'),
                  status: Literal['published', 'cancelled', 'finished', 'awarded', 'contract'] | None = None,
                  property_type: str | None = Query(None, alias='property', max_length=32),
                  deal: Literal['sale', 'lease', 'development', 'concession', 'other'] | None = None,
                  municipality: str | None = Query(None, max_length=120), q: str | None = Query(None, max_length=200),
                  scored: bool | None = Query(None, description='false — только жилая застройка, true — всё остальное'),
                  winner: bool | None = Query(None, description='true — только с победителем-юрлицом'),
                  source: str | None = Query(None, max_length=100), limit: int = Query(50, ge=1, le=200),
                  offset: int = Query(0, ge=0, le=1_000_000), db: Session = Depends(session)):
        return land.list_lots(db, land_class, status, property_type, deal, municipality, q, scored, source, winner, limit, offset)

    @app.get('/api/land-lots/reference', response_model=LandReference, description='Классы назначения, типы имущества, сделки и статусы.')
    def land_reference():
        return land.config_json()

    @app.get('/api/land-lots/{lot_id}', response_model=LandLotDetail, description='Лот с хронологией событий.')
    def land_lot(lot_id: int = Path(ge=1, le=2 ** 63 - 1), db: Session = Depends(session)):
        return land.get_lot(db, lot_id)

    @app.get('/api/construction-projects', response_model=ConstructionProjectPage,
             description='Объекты реестра заключений экспертизы (ЕГРЗ) с последним заключением. Застройщик — только юрлицо '
                         'или учреждение, у ИП и физлиц хранится лишь вид лица.')
    def construction_projects(object_class: str | None = Query(None, alias='class', max_length=32,
                                                               description='Назначение: industrial, commercial, residential…'),
                              result: Literal['positive', 'negative'] | None = Query(None, description='Результат последнего заключения'),
                              municipality: str | None = Query(None, max_length=120), q: str | None = Query(None, max_length=200),
                              scored: bool | None = Query(None, description='false — только жильё, true — всё остальное'),
                              inn: str | None = Query(None, pattern=r'^[0-9]{10}$', description='ИНН застройщика'),
                              repeat: bool | None = Query(None, description='true — объекты с повторной экспертизой'),
                              source: str | None = Query(None, max_length=100), limit: int = Query(50, ge=1, le=200),
                              offset: int = Query(0, ge=0, le=1_000_000), db: Session = Depends(session)):
        return construction.list_projects(db, object_class, result, municipality, q, scored, inn, repeat, source, limit, offset)

    @app.get('/api/construction-projects/{project_id}', response_model=ConstructionProjectDetail,
             description='Объект ЕГРЗ: заключения по порядку и события.')
    def construction_project(project_id: int = Path(ge=1, le=2 ** 63 - 1), db: Session = Depends(session)):
        return construction.get_project(db, project_id)

    @app.get('/api/candidates/{candidate_id}/events', response_model=list[EventOut])
    def candidate_events(candidate_id: str, db: Session = Depends(session)):
        return events.candidate_events(db, candidate_id)

    @app.get('/api/candidates/{candidate_id}/assessment', response_model=Assessment,
             description='Предварительная оценка проекта по правилам: потенциал, достоверность, стадия, региональный эффект, '
                         'срочность и препятствия (0–100, не вероятности), вклад каждого факта и категории лида. '
                         'Пересчитывается, если карточка изменилась после расчёта или расчёт был в другой день. ИИ не вызывается.')
    def candidate_assessment(candidate_id: str, db: Session = Depends(session)):
        return scoring.assessment_of(db, candidate_id)

    @app.post('/api/candidates/{candidate_id}/explain', response_model=Assessment,
              description='Пояснение оценки GigaChat (тратит бюджет ИИ). Каждое утверждение ссылается на факты; без ссылок, '
                          'с несуществующим фактом, лишним числом или чужой компанией оно отбрасывается.')
    def candidate_explain(candidate_id: str, request: Request):
        return scoring.explain_card(request.app.state.sessions, request.app.state.llm, candidate_id)

    @app.get('/api/scoring/config', description='Веса, периоды затухания, надёжность источников и пороги оценки (только чтение).')
    def scoring_config():
        return scoring.load_config().model_dump()

    def card_view(db, candidate_id):
        return watchlist.annotate(db, [service.get_candidate(db, candidate_id)])[0]

    @app.get('/api/candidates/{candidate_id}/history', response_model=ProjectHistory,
             description='История проекта: первое событие, все события и публикации по дате, источники доказательств, '
                         'смены стадии с причинами и журнал изменений (с карточками, присоединёнными к этой).')
    def candidate_history(candidate_id: str, db: Session = Depends(session)):
        return projects.history_view(db, candidate_id)

    @app.get('/api/candidates/{candidate_id}/related', response_model=RelatedProjects,
             description='Другие проекты той же организации и связанных организаций, карточки с тем же названием '
                         '(только для проверки, не склеиваются) и события, которые можно связать с проектом.')
    def candidate_related(candidate_id: str, db: Session = Depends(session)):
        return projects.related(db, candidate_id)

    @app.patch('/api/candidates/{candidate_id}/project', response_model=CandidateView,
               description='Сведения о проекте: муниципалитет, ИНН, тип, объект, адреса, кадастровые номера, стадия. Пишется в историю с причиной. '
                           'Контур.Фокус не вызывается.')
    def candidate_project(candidate_id: str, patch: ProjectPatch, db: Session = Depends(session)):
        return card_view(db, projects.update_project(db, candidate_id, patch))

    @app.post('/api/candidates/{candidate_id}/merge', response_model=CandidateView,
              description='Присоединяет карточку otherId к этой: события, доказательства и документы переходят сюда, '
                          'присоединённая уходит из очереди и хранит историю. Карточки с разными ИНН не объединяются.')
    def candidate_merge(candidate_id: str, input: MergeRequest, db: Session = Depends(session)):
        return card_view(db, projects.merge(db, candidate_id, input.otherId, input.reason))

    @app.post('/api/candidates/{candidate_id}/split', response_model=SplitResult,
              description='Выделяет события и публикации (по URL) в отдельный проект: новую карточку или существующую targetId. '
                          'Правила больше не связывают перенесённые события с исходной карточкой.')
    def candidate_split(candidate_id: str, input: SplitRequest, db: Session = Depends(session)):
        source, target = projects.split(db, candidate_id, input)
        return SplitResult(source=card_view(db, source), target=card_view(db, target))

    @app.post('/api/events/{event_id}/link', response_model=CandidateView,
              description='Аналитик связывает событие с проектом (подтверждённое совпадение). sameOrganization: запомнить ОГРН '
                          'и ID работодателя из события как идентификаторы организации карточки.')
    def event_link(input: EventLinkRequest, event_id: int = Path(ge=1, le=2 ** 63 - 1), db: Session = Depends(session)):
        return card_view(db, projects.link_event(db, event_id, input.candidateId, input.reason, input.sameOrganization))

    @app.delete('/api/events/{event_id}/link/{candidate_id}', response_model=CandidateView,
                description='Событие не относится к проекту: связь снимается, правила больше не свяжут его с этой карточкой.')
    def event_unlink(candidate_id: str, event_id: int = Path(ge=1, le=2 ** 63 - 1),
                     reason: str | None = Query(None, max_length=500), db: Session = Depends(session)):
        return card_view(db, projects.unlink_event(db, event_id, candidate_id, reason))

    @app.post('/api/events/{event_id}/review', response_model=EventDetail,
              description='Решение по событию: ignore — скрыть, relink — проверить правилами заново, new_card — отдельный проект.')
    def event_review(input: EventReviewRequest, event_id: int = Path(ge=1, le=2 ** 63 - 1), db: Session = Depends(session)):
        projects.review_event(db, event_id, input.action, input.reason, focus=app.state.focus)
        return events.get_event(db, event_id)

    @app.get('/api/organizations', response_model=OrganizationPage,
             description='Юрлица из событий и карточек: ИНН, ОГРН, число проектов и событий. q — часть названия или ИНН.')
    def organization_list(q: str | None = Query(None, max_length=200), inn: str | None = Query(None, pattern=r'^(\d{10}|\d{12})$'),
                          limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0, le=1_000_000),
                          db: Session = Depends(session)):
        return organizations.list_organizations(db, q, inn, limit, offset)

    @app.get('/api/organizations/{organization_id}', response_model=OrganizationDetail)
    def organization_detail(organization_id: int = Path(ge=1, le=2 ** 63 - 1), db: Session = Depends(session)):
        return organizations.detail(db, organization_id)

    @app.get('/api/organizations/{organization_id}/projects', response_model=list[CandidateView],
             description='Все инвестиционные проекты (карточки) организации.')
    def organization_projects(organization_id: int = Path(ge=1, le=2 ** 63 - 1), db: Session = Depends(session)):
        record = organizations.get(db, organization_id)
        return watchlist.annotate(db, [service.card_payload(r) for r in organizations.active_cards(db, record.inn)])

    @app.get('/api/organizations/{organization_id}/events', response_model=EventPage)
    def organization_events(organization_id: int = Path(ge=1, le=2 ** 63 - 1), limit: int = Query(50, ge=1, le=200),
                            offset: int = Query(0, ge=0, le=1_000_000), db: Session = Depends(session)):
        organizations.get(db, organization_id)
        return events.list_events(db, limit=limit, offset=offset, organization=organization_id)

    @app.post('/api/organizations/{organization_id}/identifiers', response_model=OrganizationDetail,
              description='Аналитик подтверждает ОГРН или ID организации в источнике (scheme — id источника). '
                          'События, ждавшие сопоставления, проверяются заново.')
    def organization_identifier(input: IdentifierRequest, organization_id: int = Path(ge=1, le=2 ** 63 - 1),
                                db: Session = Depends(session)):
        return organizations.add_identifier(db, organization_id, input.scheme, input.value)

    @app.delete('/api/organizations/{organization_id}/identifiers/{scheme}/{value}', response_model=OrganizationDetail)
    def organization_identifier_delete(scheme: str = Path(max_length=64), value: str = Path(max_length=200),
                                       organization_id: int = Path(ge=1, le=2 ** 63 - 1), db: Session = Depends(session)):
        return organizations.remove_identifier(db, organization_id, scheme, value)

    @app.post('/api/organizations/{organization_id}/relations', response_model=OrganizationDetail,
              description='Связь организаций (группа, материнская, правопреемник). Проекты связанных организаций не объединяются.')
    def organization_relation(input: RelationRequest, organization_id: int = Path(ge=1, le=2 ** 63 - 1),
                              db: Session = Depends(session)):
        return organizations.add_relation(db, organization_id, input)

    @app.delete('/api/organizations/{organization_id}/relations/{relation_id}', response_model=OrganizationDetail)
    def organization_relation_delete(organization_id: int = Path(ge=1, le=2 ** 63 - 1), relation_id: int = Path(ge=1, le=2 ** 63 - 1),
                                     db: Session = Depends(session)):
        return organizations.remove_relation(db, organization_id, relation_id)

    @app.get('/api/watchlist', response_model=WatchlistOverview,
             description='Важные организации из перечня министерства: вакансии, кадровые сигналы, события и карточки по каждой.')
    def watchlist_overview(db: Session = Depends(session)):
        return watchlist.overview(db)

    @app.post('/api/watchlist/import', response_model=WatchlistImportReport,
              description='Заменяет перечень целиком. Тело — CSV как есть (text/csv, UTF-8 или Windows-1251), до 2 МБ. '
                          'В ответе отклонённые строки: только номер строки и причина.',
              openapi_extra={'requestBody': {'required': True, 'content': {'text/csv': {'schema': {'type': 'string'}}}}})
    async def watchlist_import(request: Request):
        body = await read_csv_body(request, watchlist.MAX_BYTES, TOO_LARGE)

        def store():
            with request.app.state.sessions() as db:
                return watchlist.import_csv(db, body, 'upload')
        return await run_in_threadpool(store)

    @app.delete('/api/watchlist', response_model=WatchlistCleared, description='Очищает перечень важных организаций.')
    def watchlist_clear(db: Session = Depends(session)):
        return watchlist.clear(db)

    @app.get('/api/imports/templates', response_model=ImportTemplates,
             description='Шаблоны импорта: колонки, типы событий и обязательные поля по типу, единицы, источники, лимиты файла.')
    def import_templates(db: Session = Depends(session)):
        return imports.templates_info(db)

    @app.get('/api/imports/templates/{code}.csv', response_class=Response, description='CSV-шаблон с синтетическим примером.')
    def import_template_csv(code: str = Path(pattern=r'^[a-z][a-z0-9_]{1,31}$')):
        return Response(imports.template_csv(code), media_type='text/csv; charset=utf-8',
                        headers={'Content-Disposition': f'attachment; filename="investsignal-import-{code}.csv"', 'Cache-Control': 'no-store'})

    @app.post('/api/imports', response_model=ImportBatchDetail, status_code=201,
              description='Проверяет CSV и сохраняет его во временную партию: в события ничего не пишется до подтверждения. '
                          'Тело — CSV как есть (text/csv, UTF-8 или Windows-1251). Тот же файл для того же источника и шаблона, '
                          'пока его партия ждёт подтверждения, возвращает её, проверенную заново (200, reused: true).',
              openapi_extra={'requestBody': {'required': True, 'content': {'text/csv': {'schema': {'type': 'string'}}}}})
    async def import_upload(request: Request, response: Response, source_id: str = Query(alias='sourceId', max_length=100),
                            template: str | None = Query(None, max_length=64), filename: str | None = Query(None, max_length=255)):
        limit = imports.max_bytes()
        body = await read_csv_body(request, limit, f'Файл больше {imports.size_label(limit)}: разделите выгрузку на части.')

        def store():
            with request.app.state.sessions() as db:
                return imports.upload(db, source_id, template, filename, body)
        result = await run_in_threadpool(store)
        if result['reused']:
            response.status_code = 200
        return result

    @app.get('/api/imports', response_model=list[ImportBatch], description='Последние импорты со счётчиками и результатом.')
    def import_list(source: str | None = Query(None, max_length=100), limit: int = Query(20, ge=1, le=100), db: Session = Depends(session)):
        return imports.list_batches(db, limit, source)

    @app.get('/api/imports/{batch_id}', response_model=ImportBatchDetail, description='Партия импорта со строками: предпросмотр и ошибки.')
    def import_detail(batch_id: UUID, rows: Literal['all', 'errors', 'valid', 'duplicates', 'warnings', 'none'] = 'all',
                      limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0, le=1_000_000), db: Session = Depends(session)):
        return imports.batch_detail(db, batch_id, rows, limit, offset)

    @app.post('/api/imports/{batch_id}/confirm', response_model=ImportBatchDetail,
              description='Записывает проверенные строки в события одной транзакцией. Повторное подтверждение ничего не меняет.')
    def import_confirm(batch_id: UUID, input: ImportConfirm, db: Session = Depends(session)):
        if not input.dataAllowed:
            raise HTTPException(422, 'Подтвердите, что организация разрешила передавать и использовать эти данные (dataAllowed: true).')
        return imports.confirm(db, batch_id)

    @app.post('/api/imports/{batch_id}/cancel', response_model=ImportBatchDetail,
              description='Отменяет партию, которая ждёт подтверждения; её строки удаляются.')
    def import_cancel(batch_id: UUID, db: Session = Depends(session)):
        return imports.cancel(db, batch_id)

    @app.get('/api/documents', response_model=list[DocumentOut])
    def documents(stage: Literal['new', 'skipped', 'rejected', 'signal', 'merged', 'error'] | None = None,
                  source: str | None = None, q: str | None = Query(None, max_length=200),
                  limit: int = Query(50, ge=1, le=200), db: Session = Depends(session)):
        return service.list_documents(db, stage, source, q, limit)

    @app.post('/api/pipeline/process', description='Разбирает новые документы ИИ прямо сейчас (тратит бюджет).')
    def process(input: ProcessRequest, request: Request):
        request.app.state.llm.ensure_available()
        return process_pending(request.app.state.sessions, request.app.state.llm, input.limit, request.app.state.focus)

    @app.get('/api/llm/usage', response_model=LlmUsage)
    def usage(request: Request):
        return request.app.state.llm.usage()

    @app.post('/api/chat', response_model=ChatReply)
    def chat(input: ChatRequest, request: Request):
        agent = Agent(request.app.state.sessions, request.app.state.llm, request.app.state.http, request.app.state.focus)
        reply, trace, changed = agent.run(input.messages)
        return ChatReply(reply=reply, trace=trace, changed=changed)

    @app.get('/api/tracking', description='Настройки продуктовой аналитики (Umami) для интерфейса.')
    def tracking():
        return {'websiteId': umami.website_id()}

    @app.get('/api/analytics', response_model=PilotAnalytics,
             description='Fixed sample pilot metrics, not measured performance.')
    def analytics(db: Session = Depends(session)):
        return db.get(MetadataRecord, 'pilot_analytics').payload

    @app.get('/api/analytics/live', response_model=LiveAnalytics,
             description='Показатели по данным БД: события, компании с сигналами, проекты с несколькими подтверждениями, разрезы по '
                         'муниципалитетам, отраслям, стадиям, препятствиям и категориям, результативность источников. Пустая база — нули.')
    def analytics_live(db: Session = Depends(session)):
        return live_analytics.live(db)

    @app.post('/api/exports', response_model=ExportResult, status_code=201)
    def export(db: Session = Depends(session)):
        records = list(db.scalars(select(CandidateRecord).where(CandidateRecord.payload['status'].astext == 'approved',
                                                          CandidateRecord.merged_into.is_(None))
                                  .order_by(CandidateRecord.number).with_for_update()))
        # PostgreSQL rechecks the status predicate after waiting on another exporter.
        if not records:
            raise HTTPException(409, 'Нет одобренных проектов для экспорта. Сначала примите решение по карточке.')
        csv = csv_text([Candidate.model_validate(r.payload) for r in records])
        export_id = str(uuid4())
        db.add(ExportRecord(id=export_id, csv=csv, count=len(records)))
        for record in records:
            record.payload = {**record.payload, 'status': 'exported'}
            record.updated_at = datetime.now(ZoneInfo('UTC'))
        db.commit()
        return ExportResult(csv=csv, count=len(records), exportId=export_id)

    @app.get('/api/exports/{export_id}')
    def download(export_id: UUID, db: Session = Depends(session)):
        record = db.get(ExportRecord, str(export_id))
        if not record:
            raise HTTPException(404, 'Экспорт не найден.')
        return Response(record.csv, media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="invest-signal-export.csv"'})

    return app


app = create_app()
