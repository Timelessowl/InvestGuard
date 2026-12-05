"""Rule-based linking of events to candidate cards, no AI. The first matching rule wins."""
import json
import logging
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import and_, delete, exists, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert

from . import history, organizations, projects
from .common import STAGES, TZ, display_day, initials, overall_score, urgency_for
from .database import (CandidateEventRecord, CandidateEventVetoRecord, CandidateRecord, EventRecord, EventTypeRecord, OrganizationRecord,
                       SourceRecord, insert_candidate)
from .focus import FocusError
from .geo import canonical_municipality, lookup
from .pipeline import attach_evidence, detach_evidence
from .schemas import Candidate, ProjectInfo

log = logging.getLogger(__name__)
LOCK_ID = 1847303
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RULES = {'windowDays': 180, 'minCategoriesForCard': 2, 'maxReviewSuggestions': 5}
# Neutral placeholder factors until lead scoring replaces them; the card says so in its rationale.
EVENT_FACTORS = {'Релевантность': 60, 'Уверенность': 60, 'Региональный эффект': 50, 'Срочность': 55}


def load_rules():
    path = os.environ.get('LINKING_RULES_PATH') or ROOT / 'seed/linking_rules.json'
    return {**DEFAULT_RULES, **json.loads(Path(path).read_text())}


def occurred(event):
    return event.event_date or event.collected_at.astimezone(TZ).date()


def event_excerpt(event):
    parts = [event.title]
    if event.value is not None:
        parts.append(f'{event.value.normalize():f} {event.value_unit or ""}'.strip())
    parts += [f'{m.get("title") or m.get("name")}: {m.get("value")} {m.get("unit") or ""}'.strip() for m in (event.metrics or [])[:3]
              if isinstance(m, dict) and m.get('value') is not None]
    if event.address:
        parts.append(event.address)
    return '. '.join(p for p in parts if p)[:400]


def evidence_for_event(event, kind, source_name):
    return {'source': f'{source_name} · {kind.title if kind else event.event_type}', 'date': display_day(occurred(event)),
            'excerpt': event_excerpt(event), 'highlights': [], 'url': event.url, 'kind': 'event', 'eventId': event.id,
            'eventType': event.event_type, 'occurredAt': occurred(event).isoformat()}


def known_place(place):
    """Municipality from the regional reference; other places are kept as the source spelled them."""
    return canonical_municipality(place) == place


def reference(db):
    """Event types and source names, loaded once per linking batch."""
    return ({t.code: t for t in db.scalars(select(EventTypeRecord))},
            {r.id: r.payload.get('name', r.id) for r in db.scalars(select(SourceRecord))})


class Linker:
    """Decides one event at a time. The organisation comes first (INN, or a confirmed OGRN or employer id), then the
    project among the organisation's cards: a known plot or address is a confirmed match, the only card in the event's
    municipality is confirmed (probable when the company has several cards, or among several cards there by the object
    name), anything less certain is a suggestion, the INN alone included."""

    def __init__(self, db, rules=None, focus=None, types=None, sources=None):
        self.db, self.rules, self.focus = db, rules or load_rules(), focus
        if types is None or sources is None:
            types, sources = reference(db)
        self.types, self.sources = types, sources
        self.before = {}  # event id -> {card number: confidence} of rule links before this run

    def finish(self, event, status, reason=None):
        event.processing_status, event.processing_reason, event.processed_at = status, (reason or '')[:500] or None, datetime.now(timezone.utc)
        return status

    def evidence(self, event):
        return evidence_for_event(event, self.types.get(event.event_type), self.sources.get(event.source_id, event.source_id))

    def link(self, record, event, confidence, reason):
        self.db.execute(insert(CandidateEventRecord).values(candidate_number=record.number, event_id=event.id, confidence=confidence,
                                                            linked_by='rule', reason=reason)
                        .on_conflict_do_update(index_elements=['candidate_number', 'event_id'],
                                               set_={'confidence': confidence, 'reason': reason}))
        if confidence == 'manual_review':
            return
        attach_evidence(record, self.evidence(event))
        if confidence == 'confirmed':
            projects.remember_site(record, event)
            kind = self.types.get(event.event_type)
            if kind and kind.stage:
                projects.advance_stage(self.db, record, kind.stage, f'Событие «{event.title[:150]}»: {kind.title.lower()}', event_id=event.id)
        before = self.before.get(event.id, {}).get(record.number)
        if before != confidence:
            history.record(self.db, record.number, 'event_linked', 'system', before, confidence, reason, event.id)

    def suggest(self, records, event, reason):
        for record in records[:self.rules['maxReviewSuggestions']]:
            self.link(record, event, 'manual_review', reason)
        return self.finish(event, 'review', reason)

    def unlink(self, event):
        """Drops the event's rule links, analyst links stay; returns the cards they pointed to."""
        rows = self.db.execute(delete(CandidateEventRecord)
                               .where(CandidateEventRecord.event_id == event.id, CandidateEventRecord.linked_by == 'rule')
                               .returning(CandidateEventRecord.candidate_number, CandidateEventRecord.confidence)).all()
        self.before.setdefault(event.id, {}).update({number: confidence for number, confidence in rows})
        return {number for number, _ in rows}

    def drop_evidence(self, event, numbers):
        """Event evidence stays only in cards still linked to it as confirmed or probable."""
        kept = set(self.db.scalars(select(CandidateEventRecord.candidate_number)
                                   .where(CandidateEventRecord.event_id == event.id, CandidateEventRecord.confidence != 'manual_review')))
        stale = numbers - kept
        if not stale:
            return
        for record in self.db.scalars(select(CandidateRecord).where(CandidateRecord.number.in_(stale)).order_by(CandidateRecord.number)
                                      .with_for_update().execution_options(populate_existing=True)):
            detach_evidence(record, event.id)

    def log_removed(self):
        """Project history: a confirmed or probable link the rules took back."""
        for event_id, before in self.before.items():
            kept = set(self.db.scalars(select(CandidateEventRecord.candidate_number).where(
                CandidateEventRecord.event_id == event_id, CandidateEventRecord.confidence != 'manual_review')))
            for number, confidence in before.items():
                if confidence != 'manual_review' and number not in kept:
                    history.record(self.db, number, 'event_unlinked', 'system', confidence, None,
                                   'Событие или идентификатор организации изменились: связь пересмотрена правилами', event_id)

    def run(self, event):
        # A re-evaluated event (content changed) is decided afresh: old rule links go, evidence stays only where it is linked again.
        self.before = {}
        previous = self.unlink(event)
        status = self.decide(event)
        self.drop_evidence(event, previous)
        self.log_removed()
        return status

    def analyst_cards(self, event):
        return list(self.db.scalars(select(CandidateRecord).join(CandidateEventRecord, CandidateEventRecord.candidate_number == CandidateRecord.number)
                                    .where(CandidateEventRecord.event_id == event.id, CandidateEventRecord.linked_by == 'analyst',
                                           CandidateEventRecord.confidence != 'manual_review')
                                    .order_by(CandidateRecord.number).with_for_update(of=CandidateRecord)))

    def decide(self, event):
        kind = self.types.get(event.event_type)
        policy = kind.link_policy if kind else 'company'
        identity = organizations.identify(self.db, event)
        if policy == 'aggregate':
            return self.finish(event, 'aggregated', 'Учитывается только в агрегированных сигналах')
        if policy == 'context':
            return self.finish(event, 'context', 'Контекстное событие: компания не привязывается')
        decided = self.analyst_cards(event)
        if decided:
            # The analyst placed the event: a new version refreshes its evidence there, rules add nothing.
            for record in decided:
                attach_evidence(record, self.evidence(event))
                projects.remember_site(record, event)
            return self.finish(event, 'linked', 'Связь подтверждена аналитиком: ' + ', '.join(r.payload['id'] for r in decided))
        if identity is None:
            reason = 'Есть только ОГРН: он не сопоставлен с ИНН' if event.ogrn else 'Нет идентификатора юрлица (ИНН или ОГРН)'
            if not event.ogrn and organizations.external_key(event):
                reason = (f'Работодатель известен только по ID в источнике ({organizations.external_key(event)[1]}): '
                          'нужно сопоставить с юрлицом')
            return self.finish(event, 'review', reason)
        via = {'inn': '', 'ogrn': ' (ИНН найден по ОГРН)', 'source': ' (ИНН найден по ID работодателя в источнике)'}[identity.how]
        refused = projects.vetoed(self.db, event.id)
        cards = list(self.db.scalars(select(CandidateRecord).where(CandidateRecord.inn_key == identity.inn, CandidateRecord.merged_into.is_(None))
                                     .order_by(CandidateRecord.number).with_for_update()))
        records = [r for r in cards if r.number not in refused]
        detached = [r for r in cards if r.number in refused]
        if not records:
            return self.threshold(event, identity, [], detached)
        strong = [(r, why) for r in records if (why := projects.site_match(r.payload, event))]
        if len(strong) == 1:
            record, why = strong[0]
            self.link(record, event, 'confirmed', f'Совпали ИНН и {why}{via}')
            return self.finish(event, 'linked', f'Добавлено к {record.payload["id"]}')
        if strong:
            return self.suggest([r for r, _ in strong], event, 'Кадастровый номер или адрес есть в нескольких карточках компании: выберите проект')
        place = event.municipality
        if place and not known_place(place):
            return self.suggest(records, event, f'Муниципалитет события «{place}» не найден в справочнике области: проверьте площадку')
        if not place:
            # Only the INN matched: not enough to put the event into a project, the analyst decides.
            if len(records) == 1:
                return self.suggest(records, event, f'Совпал только ИНН{via}: место события не указано, проверьте, к этому ли проекту оно относится')
            return self.suggest(records, event, 'Событие без места, у компании несколько проектов: выберите карточку')
        cities = {r.number: canonical_municipality(r.payload.get('city')) for r in records}
        same = [r for r in records if cities[r.number] == place]
        if len(same) == 1:
            record = same[0]
            if len(cards) > 1:
                # Cards the analyst took the event off count too: the company has other projects.
                self.link(record, event, 'probable', f'Совпали ИНН и муниципалитет{via}, у компании несколько карточек')
            elif projects.site_differs(record.payload, event):
                self.link(record, event, 'probable', f'Совпали ИНН и муниципалитет{via}, но у проекта другие участки или адреса')
            else:
                self.link(record, event, 'confirmed', f'Совпали ИНН и муниципалитет{via}')
            return self.finish(event, 'linked', f'Добавлено к {record.payload["id"]}')
        if same:
            named = [r for r in same if projects.object_match(r.payload, event)]
            if len(named) == 1:
                self.link(named[0], event, 'probable', f'Совпали ИНН, муниципалитет и наименование объекта{via}')
                return self.finish(event, 'linked', f'Добавлено к {named[0].payload["id"]}')
            return self.suggest(same, event, 'Несколько карточек компании в этом муниципалитете, площадку однозначно определить нельзя')
        if len(records) == 1 and not cities[records[0].number]:
            return self.suggest(records, event, f'Совпал только ИНН{via}: у карточки не указан муниципалитет, проверьте площадку')
        return self.threshold(event, identity, records, detached)

    def elsewhere(self, event, others):
        cities = ', '.join(sorted({r.payload.get('city') or 'не указан' for r in others}))
        return f'Возможно, другой проект компании: событие в {event.municipality}, карточки компании — {cities}'

    def undecided(self, event, detached, reason):
        """No card for the event: it waits for one, unless the analyst detached it from the organisation's cards. Then it
        stays in review, where the analyst sees it, until another card of the organisation appears (wake_waiting)."""
        if detached:
            ids = ', '.join(r.payload['id'] for r in detached)
            return self.finish(event, 'review', f'Отделено аналитиком от {ids}, другой карточки компании для события нет: '
                                                'создайте проект, свяжите или скройте событие')
        return self.finish(event, 'waiting', reason)

    def threshold(self, event, identity, others, detached=()):
        """No card of the organisation at this place: a new project only when enough independent signs agree on one site.
        Each municipality is a site of its own, so a company gets one card per place; events without a place join only
        when the company has no other cards and all its events are in one place. A veto is about one card: a detached
        event still counts for a project at another place, but where the card it was detached from is, or when the
        event has no place, a new card is the analyst's call."""
        window, need = self.rules['windowDays'], self.rules['minCategoriesForCard']
        since = date.today() - timedelta(days=window)
        decided = select(CandidateEventRecord.event_id).where(CandidateEventRecord.linked_by == 'analyst')
        # Only events of the organisation by INN, or by an identifier still trusted (identify() keeps organization_id current).
        group = list(self.db.scalars(
            select(EventRecord).join(EventTypeRecord, EventTypeRecord.code == EventRecord.event_type)
            .where(or_(EventRecord.inn == identity.inn, EventRecord.organization_id == identity.organization_id),
                   EventTypeRecord.polarity == 'positive', EventTypeRecord.link_policy == 'company',
                   EventRecord.processing_status.in_(['new', 'waiting', 'review']), EventRecord.id.not_in(decided),
                   func.coalesce(EventRecord.event_date, func.date(EventRecord.collected_at)) >= since)
            .order_by(EventRecord.id).with_for_update(of=EventRecord)))
        if event not in group:
            if others:
                return self.suggest(others, event, self.elsewhere(event, others))
            return self.undecided(event, detached, 'Ждёт карточку компании: само по себе событие карточку не создаёт')
        place = event.municipality
        places = {e.municipality for e in group if e.municipality}
        if place:
            site = [e for e in group if e.municipality == place or (not e.municipality and not others and places == {place})]
        elif len(places) > 1:
            return self.undecided(event, detached, 'Событие без муниципалитета, у компании события в нескольких: ждёт карточку проекта')
        else:
            place, site = next(iter(places), None), group
        categories = {self.types[e.event_type].category for e in site}
        if len(categories) < need:
            if others:
                return self.suggest(others, event, f'{self.elsewhere(event, others)}. Для отдельного проекта признаков мало: '
                                                   f'категорий {len(categories)} из {need}')
            where = f' (муниципалитет {place})' if place else ''
            return self.undecided(event, detached, f'Недостаточно признаков проекта{where}: категорий {len(categories)} из {need} за {window} дней')
        if place and not known_place(place):
            return self.finish(event, 'review', f'Муниципалитет «{place}» не найден в справочнике области: карточка не создаётся')
        if detached and (not place or place in {canonical_municipality(r.payload.get('city')) for r in detached}):
            if others:
                return self.suggest(others, event, self.elsewhere(event, others))
            return self.undecided(event, detached, '')
        reason = f'Порог: категорий событий {len(categories)} за {window} дней' + (f' в муниципалитете {place}' if place else '')
        record = self.create_card(site, place, identity.inn, others=others, reason=reason)
        for item in site:
            # Other events of the group skip their own run: their old rule links and evidence go here.
            previous = self.unlink(item) if item.id != event.id else set()
            item.organization_id = identity.organization_id
            self.link(record, item, 'confirmed' if item.municipality or not place else 'probable', reason)
            self.finish(item, 'linked', f'Создана карточка {record.payload["id"]}')
            self.drop_evidence(item, previous)
        return 'linked'

    def create_card(self, group, place, inn, others=(), reason='', actor='system'):
        first = group[0]
        company = next((e.company_name for e in group if e.company_name), None) or f'ИНН {inn}'
        kinds = [self.types[e.event_type] for e in group]
        stages = [k.stage for k in kinds if k.stage in STAGES]
        titles = sorted({k.title for k in kinds})
        latest = max(group, key=occurred)
        urgency, label = urgency_for(EVENT_FACTORS['Срочность'])
        facts = '; '.join(f'{display_day(occurred(e))} — {self.types[e.event_type].title.lower()}: {e.title}' for e in group[:5])
        basis = f'по ИНН {inn}' if inn else f'по событию организации «{company}» (ИНН не указан)'
        siblings = f' У компании есть и другие проекты: {", ".join(r.payload["id"] for r in others)}.' if others else ''
        candidate = Candidate(
            id='pending', company=company, initials=initials(company), sector='Не определена', city=place or 'Не указан',
            location=lookup(place) if place else None, signalType='События из источников', signal='; '.join(titles)[:160],
            source=self.sources.get(latest.source_id, latest.source_id), sourceDate=display_day(occurred(latest)),
            score=overall_score(EVENT_FACTORS), urgency=urgency, urgencyLabel=label, status='new', owner='Не назначен',
            amount='Не указано', stage=max(stages, key=STAGES.index) if stages else 'Неизвестно',
            summary=f'Карточка собрана из {len(group)} событий {basis}. {facts}.{siblings}'[:1500],
            factors=dict(EVENT_FACTORS), recommendation='Проверить события и запросить у компании сведения о проекте',
            rationale=(f'Не меньше {self.rules["minCategoriesForCard"]} разных категорий положительных событий за '
                       f'{self.rules["windowDays"]} дней в одном муниципалитете. Оценка предварительная, по правилам без ИИ.'),
            nextAction='Запросить данные', evidence=[], origin='events', inn=inn, project=ProjectInfo())
        record = insert_candidate(self.db, candidate)
        history.record(self.db, record.number, 'created', actor, None, 'events', reason or f'Из события #{first.id}', first.id,
                       details={'events': [e.id for e in group]})
        self.check_focus(record)
        return record

    def check_focus(self, record):
        # Off by default: thousands of employer INNs would exhaust the Focus company limit in a day. Never without an INN.
        if os.environ.get('FOCUS_AUTO_CHECK_EVENTS', '0') != '1' or not (self.focus and self.focus.settings.configured):
            return
        if not record.payload.get('inn'):
            return
        try:
            record.payload = {**record.payload, 'risk': self.focus.check(record.payload['inn'])}
        except FocusError as error:
            log.warning('Focus check for %s failed: %s', record.number, error)


def wake_waiting(db):
    """Events are evaluated again once their organisation has a card they are not vetoed for: waiting ones, and those
    the analyst detached from every card of the organisation (in review without links). After that run they are linked
    or suggested to that card, so they are not woken twice."""
    organisation_inn = (select(OrganizationRecord.inn).where(OrganizationRecord.id == EventRecord.organization_id)
                        .correlate_except(OrganizationRecord).scalar_subquery())
    vetoed = exists().where(CandidateEventVetoRecord.candidate_number == CandidateRecord.number,
                            CandidateEventVetoRecord.event_id == EventRecord.id).correlate_except(CandidateEventVetoRecord)
    card = exists().where(CandidateRecord.inn_key.is_not(None), CandidateRecord.merged_into.is_(None),
                          or_(CandidateRecord.inn_key == EventRecord.inn, CandidateRecord.inn_key == organisation_inn),
                          ~vetoed).correlate_except(CandidateRecord)
    detached = and_(EventRecord.processing_status == 'review', exists().where(CandidateEventVetoRecord.event_id == EventRecord.id),
                    ~exists().where(CandidateEventRecord.event_id == EventRecord.id))
    return db.execute(update(EventRecord).where(or_(EventRecord.processing_status == 'waiting', detached), card)
                      .values(processing_status='new').execution_options(synchronize_session=False)).rowcount


def link_pending_events(sessions, limit=None, focus=None):
    limit = limit or int(os.environ.get('EVENT_LINK_BATCH', 200))
    counts = {'processed': 0, 'linked': 0, 'waiting': 0, 'review': 0, 'context': 0, 'aggregated': 0, 'error': 0}
    with sessions() as lock:
        if not lock.execute(text('SELECT pg_try_advisory_lock(:id)'), {'id': LOCK_ID}).scalar():
            return {**counts, 'busy': True}
        try:
            with sessions() as db:
                counts['woken'] = wake_waiting(db)
                db.commit()
                ids = db.scalars(select(EventRecord.id).where(EventRecord.processing_status == 'new')
                                 .order_by(EventRecord.collected_at, EventRecord.id).limit(limit)).all()
                rules = load_rules()
                types, sources = reference(db)
            for event_id in ids:
                with sessions() as db:
                    event = db.get(EventRecord, event_id, with_for_update=True)
                    if event is None or event.processing_status != 'new':
                        continue
                    try:
                        status = Linker(db, rules, focus, types, sources).run(event)
                        event.attempts = 0
                    except Exception as error:  # noqa: BLE001 - one bad event must not stop the batch
                        db.rollback()
                        log.exception('Linking event %s failed', event_id)
                        event = db.get(EventRecord, event_id, with_for_update=True)
                        event.attempts += 1
                        status = 'error' if event.attempts >= 3 else 'new'
                        event.processing_status = status
                        event.processing_reason = f'Ошибка связывания: {type(error).__name__}'
                    db.commit()
                    counts['processed'] += 1
                    counts[status if status in counts else 'error'] += 1
        finally:
            lock.execute(text('SELECT pg_advisory_unlock(:id)'), {'id': LOCK_ID})
            lock.commit()
    return counts
