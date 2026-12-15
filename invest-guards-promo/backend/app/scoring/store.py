"""The card's facts from the database and its stored assessment (payload.assessment).

An assessment is recomputed when it is missing, when the card changed after it was computed (links, evidence,
merge, split, project data), when the scoring config changed, and once a day for the decay of old facts."""
import logging
import os
from datetime import datetime, timezone

from sqlalchemy import select

from ..common import TZ
from ..database import CandidateEventRecord, CandidateRecord, EventRecord, EventTypeRecord, OrganizationNameRecord, OrganizationRecord, SourceRecord
from ..schemas import Assessment
from ..service import NotFound, candidate_number
from .config import load_config
from .engine import CardInfo, Fact, assess

log = logging.getLogger(__name__)
NEWS_KINDS = ('rss', 'dzen')


def parse_day(value):
    try:
        return datetime.fromisoformat(value).date() if value else None
    except ValueError:
        return None


def reference(db):
    types = {t.code: t for t in db.scalars(select(EventTypeRecord))}
    sources = {r.id: r.payload for r in db.scalars(select(SourceRecord))}
    return types, sources


def event_fact(event, confidence, types, sources):
    kind = types.get(event.event_type)
    source = sources.get(event.source_id) or {}
    text = '. '.join(p for p in [event.title, event.address, event.status] if p)
    return Fact(ref=f'E{event.id}', kind='event', code=event.event_type, type_title=kind.title if kind else event.event_type,
                title=event.title, category=kind.category if kind else 'other', polarity=kind.polarity if kind else 'neutral',
                stage=kind.stage if kind else None, day=event.event_date or event.collected_at.astimezone(TZ).date(),
                source_id=event.source_id, source_name=source.get('name', event.source_id), source_kind=source.get('kind', 'import'),
                source_category=source.get('category'), link=confidence, event_id=event.id, url=event.url,
                municipality=event.municipality, value=float(event.value) if event.value is not None else None, unit=event.value_unit,
                resource=(event.raw or {}).get('resource'), duplicate_of=event.duplicate_of,
                metrics=tuple(m for m in (event.metrics or []) if isinstance(m, dict)), text=text[:2000])


def evidence_facts(payload, created, sources):
    """Publications and the analyst's notes of the card. Event evidence is skipped: events come from their own rows.
    Old evidence has no ISO date: it takes the card's date."""
    by_name = {p.get('name'): (sid, p) for sid, p in sources.items()}
    facts, documents, notes = [], 0, 0
    for item in payload.get('evidence') or []:
        if item.get('kind') == 'event' or item.get('eventId') is not None:
            continue
        outlet, _, headline = (item.get('source') or '').partition(' · ')
        day = parse_day(item.get('occurredAt')) or created
        excerpt = item.get('excerpt') or ''
        if item.get('kind') == 'document' or (item.get('kind') is None and item.get('url')):
            documents += 1
            source_id, source = by_name.get(outlet, (f'news:{outlet}', {'kind': 'rss'}))
            facts.append(Fact(ref=f'D{documents}', kind='document', code='news_publication', type_title='Публикация',
                              title=headline or excerpt[:200], category='news', polarity='positive', source_id=source_id,
                              source_name=outlet or 'Публикация', source_kind=source.get('kind', 'rss'),
                              source_category=source.get('category'), link='text', url=item.get('url'), day=day,
                              text=f'{headline}. {excerpt}'[:2000]))
        else:
            notes += 1
            facts.append(Fact(ref=f'M{notes}', kind='manual', code='manual_note', type_title='Сведения аналитика',
                              title=excerpt[:200] or outlet, category='manual', polarity='positive', source_id='manual',
                              source_name=item.get('source') or 'Аналитик', source_kind='manual', link='text', day=day,
                              text=excerpt[:2000]))
    return facts


def card_info(record):
    payload = record.payload
    return CardInfo(company=payload.get('company', ''), city=payload.get('city'), stage=payload.get('stage'),
                    signal_type=payload.get('signalType'), project_type=(payload.get('project') or {}).get('projectType'),
                    amount=payload.get('amount'), inn=payload.get('inn'), created=record.created_at.astimezone(TZ).date())


def card_facts(db, record, types=None, sources=None):
    if types is None or sources is None:
        types, sources = reference(db)
    rows = db.execute(select(EventRecord, CandidateEventRecord.confidence)
                      .join(CandidateEventRecord, CandidateEventRecord.event_id == EventRecord.id)
                      .where(CandidateEventRecord.candidate_number == record.number, CandidateEventRecord.confidence != 'manual_review',
                             EventRecord.processing_status != 'ignored')
                      .order_by(EventRecord.id)).all()
    facts = [event_fact(event, confidence, types, sources) for event, confidence in rows]
    facts += evidence_facts(record.payload, record.created_at.astimezone(TZ).date(), sources)
    return facts, card_info(record)


def known_names(db, record, facts=()):
    """Names a GigaChat explanation may mention: the card's company, its organisation's spellings, names in its events."""
    names = {record.payload.get('company') or ''}
    if record.payload.get('inn'):
        names |= set(db.scalars(select(OrganizationNameRecord.name).join(OrganizationRecord, OrganizationRecord.id == OrganizationNameRecord.organization_id)
                                .where(OrganizationRecord.inn == record.payload['inn'])))
    event_ids = [f.event_id for f in facts if f.event_id]
    if event_ids:
        names |= {n for n in db.scalars(select(EventRecord.company_name).where(EventRecord.id.in_(event_ids))) if n}
    return {n for n in names if n}


def stale(payload, updated_at, now, config):
    current = payload.get('assessment')
    if not current or current.get('configVersion') != config.version:
        return True
    try:
        computed = datetime.fromisoformat(current['computedAt'])
    except (KeyError, TypeError, ValueError):
        return True
    return computed < updated_at or computed.astimezone(TZ).date() < now.astimezone(TZ).date()


def refresh(db, record, now=None, config=None, force=False, reference_data=None):
    """Recomputes a stale assessment of a locked card and keeps it in the payload; updated_at stays, it is the card's own."""
    config = config or load_config()
    now = now or datetime.now(timezone.utc)
    if not force and not stale(record.payload, record.updated_at, now, config):
        return record.payload['assessment']
    types, sources = reference_data or (None, None)
    facts, card = card_facts(db, record, types, sources)
    result = assess(facts, card, now, config)
    previous = record.payload.get('assessment') or {}
    if previous.get('explanation'):
        # The explanation stays; its factsHash tells the interface whether the facts changed since.
        result['explanation'] = previous['explanation']
    record.payload = {**record.payload, 'assessment': Assessment.model_validate(result).model_dump()}
    return record.payload['assessment']


def lock(db, candidate_id):
    record = db.scalar(select(CandidateRecord).where(CandidateRecord.number == candidate_number(candidate_id))
                       .with_for_update().execution_options(populate_existing=True))
    if not record:
        raise NotFound('Карточка не найдена.')
    return record


def assessment_of(db, candidate_id, force=False):
    result = refresh(db, lock(db, candidate_id), force=force)
    db.commit()
    return result


def refresh_cards(sessions, limit=None, now=None):
    """Worker step: assessments of active cards that are missing, outdated by a change or from an earlier day."""
    config = load_config()
    now = now or datetime.now(timezone.utc)
    limit = limit or int(os.environ.get('SCORING_BATCH', 200))
    with sessions() as db:
        rows = db.execute(select(CandidateRecord.number, CandidateRecord.payload['assessment'], CandidateRecord.updated_at)
                          .where(CandidateRecord.merged_into.is_(None)).order_by(CandidateRecord.number)).all()
        data = reference(db)
    due = [number for number, current, updated in rows if stale({'assessment': current}, updated, now, config)][:limit]
    done = 0
    for number in due:
        with sessions() as db:
            record = db.get(CandidateRecord, number, with_for_update=True)
            if record is None or record.merged_into:
                continue
            try:
                refresh(db, record, now, config, reference_data=data)
                db.commit()
                done += 1
            except Exception:  # noqa: BLE001 - one broken card must not stop the others
                db.rollback()
                log.exception('Assessment of card %s failed', number)
    return {'checked': len(rows), 'refreshed': done}
