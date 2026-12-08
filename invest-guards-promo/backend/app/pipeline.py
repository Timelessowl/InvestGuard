import json
import logging
import math
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text

from . import clickbait, history, organizations
from .common import STAGES, TZ, display_date, initials, normalize_company, overall_score, urgency_for
from .database import CandidateRecord, DocumentRecord, SourceRecord, insert_candidate
from .focus import FocusError, valid_inn
from .geo import REGION_RE, canonical_municipality, lookup
from .llm import BudgetExceeded, LlmError, LlmRefusal
from .schemas import Candidate, Evidence
from .watchlist import name_key

log = logging.getLogger(__name__)

INVEST_RE = re.compile(r'завод|производств|цех[аеуо]?\b|площадк|инвест|строительств|построит|модерниз|мощност|запуск|'
                       r'расширени|импортозамещ|технопарк|\bОЭЗ\b|экономическ\w* зон|резидент|комбинат|оборудовани|'
                       r'рабочих мест|млрд|логистическ\w* (центр|комплекс)', re.I)
SIGNAL_TYPES = ['Расширение производства', 'Новый объект', 'Модернизация', 'Импортозамещение', 'Новая технология', 'Другое']
SECTORS = ['Машиностроение', 'Металлургия', 'Химическая промышленность', 'Композитные материалы', 'Строительные материалы',
           'Пищевая промышленность', 'Сельское хозяйство', 'Логистика', 'Энергетика', 'IT и связь', 'Медицина и фармацевтика',
           'Лесная и деревообработка', 'Туризм и гостиницы', 'Торговля и сервис', 'Другое']
ACTIONS = ['Связаться с компанией', 'Запросить данные', 'Передать эксперту', 'Продолжить мониторинг']
DUPLICATE_SIMILARITY = 0.93
LOCK_ID = 1847302

TRIAGE_SCHEMA = {'type': 'object', 'additionalProperties': False, 'properties': {
    'is_investment_signal': {'type': 'boolean'}, 'in_sverdlovsk_region': {'type': 'boolean'},
    'company': {'type': 'string'}, 'municipality': {'type': 'string'}, 'signal_title': {'type': 'string'},
    'signal_type': {'type': 'string', 'enum': SIGNAL_TYPES}, 'amount_rub': {'type': ['number', 'null']},
    'key_quote': {'type': 'string'}, 'confidence': {'type': 'integer'}, 'reason': {'type': 'string'}, 'inn': {'type': 'string'}},
    'required': ['is_investment_signal', 'in_sverdlovsk_region', 'company', 'municipality', 'signal_title', 'signal_type',
                 'amount_rub', 'key_quote', 'confidence', 'reason', 'inn']}
TRIAGE_PROMPT = (
    'Ты аналитик Корпорации развития Среднего Урала. Найди в тексте сигнал о конкретном инвестиционном проекте бизнеса '
    'в Свердловской области: строительство или расширение производства, логистического, агро- или энергетического объекта, '
    'гостиницы, модернизация с закупкой оборудования, выход на новую площадку, резидентство ОЭЗ. '
    'Не сигнал: бюджетный ремонт дорог, школ и ЖКХ, социальные объекты, жилые комплексы, форумы, выставки и презентации опыта, '
    'программы господдержки и фондов без конкретного проекта компании, назначения, криминал, суды, банкротства, '
    'события за пределами Свердловской области, обзоры без конкретной компании. '
    'Заполняй поля строго по тексту, ничего не выдумывай. company — коммерческая компания-инициатор проекта '
    '(не министерство, фонд или администрация) или пустая строка. '
    'municipality — город или округ в именительном падеже. signal_title — суть сигнала до 90 символов. '
    'key_quote — дословный фрагмент текста до 300 символов. confidence — 0–100, насколько текст уверенно описывает проект. '
    'reason — одно короткое предложение, почему это сигнал или нет. inn — ИНН компании, только если он прямо указан в тексте, иначе пустая строка.')

SCORE_SCHEMA = {'type': 'object', 'additionalProperties': False, 'properties': {
    'company': {'type': 'string'}, 'sector': {'type': 'string', 'enum': SECTORS}, 'summary': {'type': 'string'},
    'amount_display': {'type': 'string'}, 'stage': {'type': 'string', 'enum': STAGES},
    'relevance': {'type': 'integer'}, 'confidence': {'type': 'integer'}, 'regional_effect': {'type': 'integer'},
    'urgency': {'type': 'integer'}, 'recommendation': {'type': 'string'}, 'rationale': {'type': 'string'},
    'next_action': {'type': 'string', 'enum': ACTIONS}},
    'required': ['company', 'sector', 'summary', 'amount_display', 'stage', 'relevance', 'confidence', 'regional_effect',
                 'urgency', 'recommendation', 'rationale', 'next_action']}
SCORE_PROMPT = (
    'Ты эксперт по инвестиционным проектам Свердловской области. По сигналу составь карточку для аналитика. '
    'Оцени факторы от 0 до 100: relevance — насколько это реальный инвестпроект в интересах региона; '
    'confidence — насколько факты подтверждены (официальное заявление выше, слухи ниже); '
    'regional_effect — вклад в экономику региона (инвестиции, рабочие места, налоги); '
    'urgency — насколько срочно связаться (ранняя стадия, площадка и меры поддержки ещё не выбраны — выше). '
    'summary — 2–3 предложения по фактам. amount_display — сумма в виде «1,8 млрд ₽» или «Не указано». '
    'recommendation — что сделать аналитику, одним предложением. rationale — почему, одно-два предложения. '
    'Пиши по-русски, кратко, без выдумок.')


INN_RE = re.compile(r'\bИНН\D{0,5}(\d{12}|\d{10})\b')


def find_inn(model_inn, *texts):
    """INN from the text; the model's answer counts only when the text contains it."""
    model_inn = (model_inn or '').strip()
    if valid_inn(model_inn) and any(re.search(rf'(?<!\d){model_inn}(?!\d)', value or '') for value in texts):
        return model_inn
    for value in texts:
        for candidate in INN_RE.findall(value or ''):
            if valid_inn(candidate):
                return candidate
    return None


def prefilter(title, body, regional, strict_clickbait=False):
    bait = clickbait.verdict(title, strict=strict_clickbait)
    if bait:
        return bait
    content = f'{title} {body}'
    hits = {match.group(0).lower()[:6] for match in INVEST_RE.finditer(content)}
    if len(hits) < 2:
        return 'Нет признаков инвестпроекта'
    if not regional and not REGION_RE.search(content):
        return 'Нет упоминания Свердловской области'
    return None


def unit(vector):
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [round(v / norm, 5) for v in vector]


def similarity(a, b):
    return sum(x * y for x, y in zip(a, b))


def clamp(value):
    return max(0, min(100, int(value or 0)))


def evidence_for(doc, source_name, quote=None):
    excerpt = (quote or '').strip() or doc.title
    moment = doc.published_at or doc.collected_at
    return {'source': f'{source_name} · {doc.title[:90]}', 'date': display_date(moment),
            'excerpt': excerpt[:400], 'highlights': [], 'url': doc.url, 'kind': 'document',
            'occurredAt': moment.astimezone(TZ).date().isoformat()}


def detach_evidence(record, event_id):
    """Removes the evidence of an event that no longer supports the card."""
    candidate = Candidate.model_validate(record.payload)
    kept = [e for e in candidate.evidence if e.eventId != event_id]
    if len(kept) < len(candidate.evidence):
        candidate.evidence = kept
        record.payload = candidate.model_dump()
        record.updated_at = datetime.now(timezone.utc)
    return candidate


def attach_evidence(record, evidence):
    candidate = Candidate.model_validate(record.payload)
    event_id = evidence.get('eventId')
    if event_id is not None:
        # Event evidence is matched by eventId and refreshed when the event changes; no confidence bonus,
        # independent sources are weighed by lead scoring instead.
        same = next((i for i, e in enumerate(candidate.evidence) if e.eventId == event_id), None)
        if same is None:
            candidate.evidence.append(Evidence.model_validate(evidence))
        else:
            candidate.evidence[same] = Evidence.model_validate(evidence)
        record.payload = candidate.model_dump()
        record.updated_at = datetime.now(timezone.utc)
        return candidate
    if any(e.url == evidence['url'] for e in candidate.evidence):
        return candidate
    new_source = evidence['source'].split(' · ')[0] not in {e.source.split(' · ')[0] for e in candidate.evidence if e.kind != 'event'}
    candidate.evidence.append(Evidence.model_validate(evidence))
    if new_source:
        candidate.factors['Уверенность'] = min(100, candidate.factors.get('Уверенность', 50) + 6)
        candidate.score = overall_score(candidate.factors)
    record.payload = candidate.model_dump()
    record.updated_at = datetime.now(timezone.utc)
    return candidate


CONFIDENCE_TEXT = {'confirmed': 'подтверждённое совпадение', 'probable': 'вероятное совпадение'}


def news_strict():
    return os.environ.get('NEWS_MERGE_STRICT', '1') != '0'


def project_type(payload):
    """Project type of a card: set by the analyst, else the AI signal type."""
    return (payload.get('project') or {}).get('projectType') or (payload.get('signalType') if payload.get('signalType') in SIGNAL_TYPES else None)


@dataclass
class Match:
    record: object = None
    confidence: str | None = None
    reason: str = ''
    related: list = field(default_factory=list)  # likely cards when nothing is certain enough to merge


def active_cards(db):
    return list(db.scalars(select(CandidateRecord).where(CandidateRecord.merged_into.is_(None)).order_by(CandidateRecord.number)))


def place_of(value):
    """Municipality from the regional reference. Anything else («Свердловская область», a district, an empty answer)
    counts as no place, as in the event linker: it is not a site to tell projects apart."""
    return canonical_municipality((value or '').strip()) if (value or '').strip() not in ('', 'Не указан') else None


def city_of(record):
    return place_of(record.payload.get('city'))


def choose(pool, place, signal_type, basis, by_inn):
    """One project among the organisation's cards, or none with the likely ones listed."""
    if place:
        same = [r for r in pool if city_of(r) == place]
        if len(same) == 1:
            return Match(same[0], 'confirmed' if by_inn and len(pool) == 1 else 'probable', f'Совпали {basis} и муниципалитет')
        if same:
            typed = [r for r in same if signal_type and project_type(r.payload) == signal_type]
            if len(typed) == 1:
                return Match(typed[0], 'probable', f'Совпали {basis}, муниципалитет и тип проекта')
            return Match(reason='Несколько карточек компании в этом муниципалитете: проект однозначно не определить', related=same)
        if len(pool) == 1 and not city_of(pool[0]):
            return Match(pool[0], 'probable', f'Совпало {basis}, у карточки не указан муниципалитет')
        return Match(reason=f'Компания уже есть в очереди, но в другом муниципалитете: возможно, это другой проект', related=pool)
    if len(pool) == 1:
        return Match(pool[0], 'probable', f'Совпало {basis}, муниципалитет в публикации не указан')
    return Match(reason='Муниципалитет в публикации не указан, у компании несколько карточек', related=pool)


def find_candidate(db, company, inn=None, municipality=None, signal_type=None):
    """Card of the same project for a news item.
    Strict (NEWS_MERGE_STRICT=1, default): by the INN when the text gives one, otherwise by the exact normalised name,
    and only within one municipality; a different INN is a different legal entity. A news item with an INN joins only
    cards with that INN: a same-name card without an INN is listed, never given the INN on a name match. An uncertain
    case is not merged: the news gets its own card and the likely ones are listed for the analyst. Legacy (0): the
    first card with the same normalised name, as before projects were introduced."""
    if not news_strict():
        key = normalize_company(company)
        if len(key) < 3:
            return Match()
        record = next((r for r in active_cards(db) if normalize_company(r.payload.get('company', '')) == key), None)
        return Match(record, 'probable', 'Совпало название компании') if record else Match()
    place = place_of(municipality)
    key = name_key(company)
    cards = active_cards(db)
    if inn:
        pool, basis, by_inn = [r for r in cards if r.inn_key == inn], 'ИНН', True
        if not pool:
            named = [r for r in cards if not r.inn_key and len(key) >= 3 and name_key(r.payload.get('company', '')) == key]
            return Match(reason='Совпадает название, но в карточке нет ИНН: та же ли это организация, решает аналитик',
                         related=named) if named else Match()
    else:
        if len(key) < 3:
            return Match()
        pool, basis, by_inn = [r for r in cards if name_key(r.payload.get('company', '')) == key], 'название', False
    return choose(pool, place, signal_type, basis, by_inn) if pool else Match()


def build_candidate(doc, source_name, triage, card):
    factors = {'Релевантность': clamp(card['relevance']), 'Уверенность': clamp(card['confidence']),
               'Региональный эффект': clamp(card['regional_effect']), 'Срочность': clamp(card['urgency'])}
    urgency, label = urgency_for(factors['Срочность'])
    municipality = canonical_municipality(triage['municipality']) or triage['municipality'].strip() or 'Не указан'
    company = card['company'].strip() or triage['company'].strip()
    return Candidate(id='pending', company=company, initials=initials(company), sector=card['sector'], city=municipality,
                     location=lookup(municipality), signalType=triage['signal_type'],
                     signal=triage['signal_title'].strip()[:160] or doc.title[:160], source=source_name,
                     sourceDate=display_date(doc.published_at or doc.collected_at), score=overall_score(factors),
                     urgency=urgency, urgencyLabel=label, status='new', owner='Не назначен',
                     amount=card['amount_display'].strip() or 'Не указано', stage=card['stage'], summary=card['summary'].strip(),
                     factors=factors, recommendation=card['recommendation'].strip(), rationale=card['rationale'].strip(),
                     nextAction=card['next_action'], evidence=[evidence_for(doc, source_name, triage['key_quote'])], origin='ai')


def document_prompt(doc, source_name):
    published = (doc.published_at or doc.collected_at).astimezone(timezone.utc).date().isoformat()
    return f'Источник: {source_name}\nДата: {published}\nЗаголовок: {doc.title}\nТекст: {doc.body[:3000]}'


def finish(doc, stage, reason, candidate_number=None):
    doc.stage, doc.reason, doc.processed_at = stage, reason[:500] if reason else None, datetime.now(timezone.utc)
    if candidate_number:
        doc.candidate_number = candidate_number


def enrich(record, inn, focus, db=None):
    """Store the initiator's INN on the card and, when Focus auto-checks are on, its risk report. Focus is never asked
    without an INN that appears in the text. Another INN than the card's is a sign of a wrong merge: the card goes to
    review and the history says why, the stored INN stays."""
    if not inn:
        return
    payload = dict(record.payload)
    current = payload.get('inn')
    if current and current != inn:
        if db is not None:
            history.record(db, record.number, 'inn_conflict', 'system', current, inn, 'В публикации указан другой ИНН: проверьте, тот ли это проект')
            if payload.get('status') == 'new':
                history.record(db, record.number, 'status', 'system', 'new', 'review', 'Другой ИНН в публикации')
        if payload.get('status') == 'new':
            payload['status'] = 'review'
        record.payload = payload
        return
    if not current:
        payload['inn'] = inn
        if db is not None:
            history.record(db, record.number, 'inn', 'system', None, inn, 'ИНН указан в тексте публикации')
            organizations.ensure(db, inn, payload.get('company'), 'card')
    if focus and focus.settings.configured and focus.settings.auto_check and not payload.get('risk'):
        try:
            payload['risk'] = focus.check(payload['inn'])
        except FocusError as error:
            log.warning('Focus check for %s failed: %s', record.number, error)
    record.payload = payload


def followed(db, number):
    """The card a document belongs to now: a merged card hands over to the one it was merged into."""
    record = db.get(CandidateRecord, number, with_for_update=True)
    while record is not None and record.merged_into:
        record = db.get(CandidateRecord, record.merged_into, with_for_update=True)
    return record


def process_document(db, llm, doc, sources, focus=None):
    source = sources.get(doc.source_id, {})
    source_name = source.get('name', doc.source_id)
    skip = prefilter(doc.title, doc.body, source.get('regional', True), source.get('kind') == 'dzen')
    if skip:
        return finish(doc, 'skipped', skip)
    if doc.embedding is None:
        doc.embedding = unit(llm.embed([f'{doc.title}. {doc.body[:1500]}'])[0])
    since = datetime.now(timezone.utc) - timedelta(days=30)
    neighbours = db.execute(select(DocumentRecord.id, DocumentRecord.stage, DocumentRecord.candidate_number, DocumentRecord.embedding)
                            .where(DocumentRecord.id != doc.id, DocumentRecord.embedding.is_not(None),
                                   DocumentRecord.stage.in_(['signal', 'merged', 'rejected']), DocumentRecord.collected_at >= since)).all()
    best = max(neighbours, key=lambda n: similarity(doc.embedding, n.embedding), default=None)
    if best and similarity(doc.embedding, best.embedding) >= DUPLICATE_SIMILARITY:
        if best.stage == 'rejected':
            return finish(doc, 'rejected', f'Повтор отклонённого документа #{best.id}')
        if best.candidate_number:
            record = followed(db, best.candidate_number)
            if record:
                attach_evidence(record, evidence_for(doc, source_name))
                history.record(db, record.number, 'evidence', 'system', None, None, f'{source_name}: {doc.title[:150]}. Повтор документа #{best.id}')
                return finish(doc, 'merged', f'Повтор документа #{best.id}', record.number)
    triage = llm.chat_json([{'role': 'system', 'content': TRIAGE_PROMPT}, {'role': 'user', 'content': document_prompt(doc, source_name)}],
                           TRIAGE_SCHEMA, purpose='triage', model=llm.settings.triage_model, max_tokens=500)
    doc.extraction = triage
    if not (triage['is_investment_signal'] and triage['in_sverdlovsk_region'] and triage['company'].strip()):
        return finish(doc, 'rejected', triage.get('reason') or 'Не инвестиционный сигнал')
    if clamp(triage['confidence']) < 50:
        return finish(doc, 'rejected', f'Низкая уверенность ({clamp(triage["confidence"])}): {triage.get("reason", "")}')
    inn = find_inn(triage.get('inn', ''), doc.title, doc.body)
    match = find_candidate(db, triage['company'], inn, triage['municipality'], triage['signal_type'])
    existing = match.record
    if existing:
        db.refresh(existing, with_for_update=True)
    if existing is not None and not existing.merged_into:
        attach_evidence(existing, evidence_for(doc, source_name, triage['key_quote']))
        history.record(db, existing.number, 'evidence', 'system', None, match.confidence, f'{source_name}: {doc.title[:150]}. {match.reason}')
        enrich(existing, inn, focus, db)
        return finish(doc, 'merged', f'Добавлено к {existing.payload["id"]} ({CONFIDENCE_TEXT[match.confidence]}): {match.reason}', existing.number)
    card = llm.chat_json([{'role': 'system', 'content': SCORE_PROMPT},
                          {'role': 'user', 'content': f'{document_prompt(doc, source_name)}\n\nИзвлечённые факты: {json.dumps(triage, ensure_ascii=False)}'}],
                         SCORE_SCHEMA, purpose='scoring', model=llm.settings.smart_model, max_tokens=900)
    record = insert_candidate(db, build_candidate(doc, source_name, triage, card))
    history.record(db, record.number, 'created', 'system', None, 'ai', f'{source_name}: {doc.title[:200]}')
    note = ''
    if match.related:
        # Not merged: not certain enough. The analyst sees the likely cards on both sides and can merge them.
        ids = ', '.join(r.payload['id'] for r in match.related[:5])
        history.record(db, record.number, 'possible_duplicate', 'system', None, ids, match.reason,
                       details={'cards': [r.number for r in match.related[:5]]})
        for other in match.related[:5]:
            history.record(db, other.number, 'possible_duplicate', 'system', None, record.payload['id'], match.reason, other=record.number)
        note = f'; возможно, тот же проект: {ids}'
    enrich(record, inn, focus, db)
    return finish(doc, 'signal', f'Создана карточка {record.payload["id"]}{note}', record.number)


def process_pending(sessions, llm, limit=20, focus=None):
    """Process up to `limit` new documents; an advisory lock keeps it single-runner."""
    counts = {'processed': 0, 'skipped': 0, 'rejected': 0, 'signal': 0, 'merged': 0, 'error': 0}
    with sessions() as lock:
        if not lock.execute(text('SELECT pg_try_advisory_lock(:id)'), {'id': LOCK_ID}).scalar():
            return {**counts, 'busy': True}
        try:
            with sessions() as db:
                sources = {r.id: r.payload for r in db.scalars(select(SourceRecord))}
                ids = db.scalars(select(DocumentRecord.id).where(DocumentRecord.stage == 'new')
                                 .order_by(DocumentRecord.published_at.desc().nulls_last()).limit(limit)).all()
            for doc_id in ids:
                with sessions() as db:
                    doc = db.get(DocumentRecord, doc_id, with_for_update=True)
                    if doc is None or doc.stage != 'new':
                        continue
                    try:
                        process_document(db, llm, doc, sources, focus)
                    except BudgetExceeded as error:
                        db.rollback()
                        return {**counts, 'stopped': str(error)}
                    except LlmRefusal as error:
                        finish(doc, 'rejected', str(error))
                    except (LlmError, KeyError, TypeError, ValueError) as error:
                        db.rollback()
                        doc = db.get(DocumentRecord, doc_id, with_for_update=True)
                        doc.attempts += 1
                        if doc.attempts >= 3:
                            finish(doc, 'error', str(error) or type(error).__name__)
                        log.warning('Document %s failed: %s', doc_id, error)
                    counts[doc.stage if doc.stage != 'new' else 'error'] += 1
                    counts['processed'] += 1
                    db.commit()
        finally:
            lock.execute(text('SELECT pg_advisory_unlock(:id)'), {'id': LOCK_ID})
            lock.commit()
    return counts


def stage_counts(db):
    return {stage: count for stage, count in db.execute(text('SELECT stage, count(*) FROM documents GROUP BY stage'))}
