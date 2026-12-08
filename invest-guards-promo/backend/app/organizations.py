"""Legal entities. INN is the key whenever it is known. An OGRN or an employer id in a source points to an organisation
only when confirmed: it came together with the INN in one record of the same source, or the analyst said so. A value
seen with two INNs stops resolving until the analyst decides. Names are kept as variants and never identify an
organisation on their own: no merging by similar names, addresses or founders."""
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from .common import valid_ogrn
from .database import (CandidateEventRecord, CandidateRecord, EventRecord, OrganizationIdentifierRecord, OrganizationNameRecord,
                       OrganizationRecord, OrganizationRelationRecord, SourceRecord)
from .focus import valid_inn
from .service import Conflict, NotFound
from .vacancies import SIGNAL_SOURCE

log = logging.getLogger(__name__)
RESERVED = {'inn', 'ogrn'}
MAX_NAMES = 30
NAME_MATCHES = 5
NAME_SCAN = 500  # organisations whose name contains the longest word, checked by name_key
CONFLICT_NOTE = 'Значение пришло с разными ИНН: сопоставление отключено до решения аналитика'
# (kind, seen from the organisation that holds the row) -> label; the other side sees the inverse.
RELATION_LABELS = {('group', True): 'Одна группа компаний', ('group', False): 'Одна группа компаний',
                   ('parent', True): 'Дочерняя организация', ('parent', False): 'Материнская организация',
                   ('successor', True): 'Предшественник', ('successor', False): 'Правопреемник',
                   ('other', True): 'Связанная организация', ('other', False): 'Связанная организация'}


@dataclass(frozen=True)
class Identity:
    organization_id: int
    inn: str
    how: str  # inn | ogrn | source


def now():
    return datetime.now(timezone.utc)


def placeholder(inn):
    return f'ИНН {inn}'


def remember_name(db, organization_id, name, source):
    name = ' '.join((name or '').split())[:500]
    if not name:
        return
    db.execute(insert(OrganizationNameRecord).values(organization_id=organization_id, name=name, source=source[:100])
               .on_conflict_do_update(index_elements=['organization_id', 'name'], set_={'last_seen_at': func.now()}))


def ensure(db, inn, name=None, source='card'):
    """Organisation for a valid INN, created on first sight; the name is remembered as a variant. None for an invalid INN."""
    if not valid_inn(inn):
        return None
    record = db.scalar(select(OrganizationRecord).where(OrganizationRecord.inn == inn))
    if record is None:
        db.execute(insert(OrganizationRecord).values(inn=inn, name=(name or placeholder(inn))[:500])
                   .on_conflict_do_nothing(index_elements=['inn']))
        record = db.scalar(select(OrganizationRecord).where(OrganizationRecord.inn == inn))
    elif name and record.name == placeholder(inn):
        record.name, record.updated_at = name[:500], now()
    remember_name(db, record.id, name, source)
    return record


def register(db, organization_id, scheme, value, source):
    """Remember that (scheme, value) belongs to the organisation; True when it is a confirmed identifier of it."""
    current = db.get(OrganizationIdentifierRecord, (scheme, value), with_for_update=True)
    if current is None:
        db.execute(insert(OrganizationIdentifierRecord).values(scheme=scheme, value=value, organization_id=organization_id,
                                                               source=source[:100]).on_conflict_do_nothing())
        current = db.get(OrganizationIdentifierRecord, (scheme, value), populate_existing=True)
        return current is not None and current.organization_id == organization_id and current.verified
    if current.organization_id == organization_id:
        return current.verified
    if current.verified and current.source != 'analyst':
        # One employer id or OGRN with two INNs: neither is trusted until the analyst decides.
        current.verified, current.note, current.updated_at = False, CONFLICT_NOTE, now()
        log.warning('Identifier of scheme %s came with two different INNs: matching by it is off', scheme)
        forget(db, scheme, value)
    return False


def set_ogrn(db, record, ogrn):
    if record.ogrn or not valid_ogrn(ogrn):
        return
    if db.scalar(select(OrganizationRecord.id).where(OrganizationRecord.ogrn == ogrn)) is None:
        record.ogrn, record.updated_at = ogrn, now()


def external_key(event):
    """(scheme, value) of the employer id in the source. Hiring signals carry the id of the job source they came from."""
    if event.source_id == SIGNAL_SOURCE:
        scheme, _, value = str((event.raw or {}).get('employerKey') or '').partition(':')
        return (scheme, value) if value and scheme not in RESERVED else None
    if event.source_company_id and event.source_id not in RESERVED:
        return event.source_id, event.source_company_id
    return None


def identify(db, event):
    """Organisation of the event by its INN, else by a confirmed OGRN or employer id; sets event.organization_id.
    A record with an INN also teaches which OGRN and employer id belong to it."""
    key = external_key(event)
    record = ensure(db, event.inn, event.company_name, event.source_id) if event.inn else None
    if record is not None:
        if event.ogrn and valid_ogrn(event.ogrn):
            register(db, record.id, 'ogrn', event.ogrn, event.source_id)
            set_ogrn(db, record, event.ogrn)
        if key:
            register(db, record.id, *key, event.source_id)
        event.organization_id = record.id
        return Identity(record.id, record.inn, 'inn')
    candidates = ([('ogrn', event.ogrn, 'ogrn')] if event.ogrn else []) + ([(*key, 'source')] if key else [])
    for scheme, value, how in candidates:
        found = db.get(OrganizationIdentifierRecord, (scheme, value))
        if found is None or not found.verified:
            continue
        record = db.get(OrganizationRecord, found.organization_id)
        if record is not None and record.inn:
            remember_name(db, record.id, event.company_name, event.source_id)
            event.organization_id = record.id
            return Identity(record.id, record.inn, how)
    event.organization_id = None
    return None


def by_inn(db, inn):
    return db.scalar(select(OrganizationRecord).where(OrganizationRecord.inn == inn)) if inn else None


def get(db, organization_id):
    record = db.get(OrganizationRecord, organization_id)
    if record is None:
        raise NotFound('Организация не найдена.')
    return record


def brief(record):
    return {'id': record.id, 'inn': record.inn, 'ogrn': record.ogrn, 'name': record.name} if record is not None else None


def event_counts(db, numbers):
    """Events that support each card (confirmed and probable links)."""
    if not numbers:
        return {}
    return dict(db.execute(select(CandidateEventRecord.candidate_number, func.count())
                           .where(CandidateEventRecord.candidate_number.in_(numbers),
                                  CandidateEventRecord.confidence != 'manual_review')
                           .group_by(CandidateEventRecord.candidate_number)).all())


def card_briefs(db, records, reasons):
    """Short project cards; reasons maps a card number to why it is shown."""
    counts = event_counts(db, [r.number for r in records])
    result = []
    for record in records:
        payload = record.payload
        project = payload.get('project') or {}
        result.append({'id': payload.get('id') or f'INV-{record.number:04d}', 'company': payload.get('company', ''),
                       'city': payload.get('city', ''), 'stage': payload.get('stage', ''), 'status': payload.get('status', 'new'),
                       'inn': payload.get('inn'), 'projectType': project.get('projectType'), 'signal': payload.get('signal', ''),
                       'events': counts.get(record.number, 0),
                       'reason': reasons.get(record.number, '')})
    return result


def active_cards(db, inn):
    return list(db.scalars(select(CandidateRecord).where(CandidateRecord.inn_key == inn, CandidateRecord.merged_into.is_(None))
                           .order_by(CandidateRecord.number))) if inn else []


def events_condition(record):
    return or_(EventRecord.organization_id == record.id, EventRecord.inn == record.inn) if record.inn else \
        EventRecord.organization_id == record.id


def counters():
    """Active cards, events and the last event date of an organisation, as correlated subqueries."""
    projects = (select(func.count()).select_from(CandidateRecord)
                .where(CandidateRecord.inn_key == OrganizationRecord.inn, CandidateRecord.merged_into.is_(None))
                .correlate(OrganizationRecord).scalar_subquery())
    own = or_(EventRecord.organization_id == OrganizationRecord.id, EventRecord.inn == OrganizationRecord.inn)
    events = select(func.count()).select_from(EventRecord).where(own).correlate(OrganizationRecord).scalar_subquery()
    last = select(func.max(EventRecord.event_date)).where(own).correlate(OrganizationRecord).scalar_subquery()
    return projects, events, last


def summaries(db, conditions, limit, offset):
    projects, events, last = counters()
    rows = db.execute(select(OrganizationRecord, projects.label('projects'), events.label('events'), last.label('last'))
                      .where(*conditions).order_by(projects.desc(), events.desc(), OrganizationRecord.name, OrganizationRecord.id)
                      .limit(limit).offset(offset)).all()
    return [{**brief(record), 'projects': count, 'events': total_events, 'lastEventDate': day.isoformat() if day else None}
            for record, count, total_events, day in rows]


def list_organizations(db, query=None, inn=None, limit=50, offset=0, with_projects=False):
    conditions = []
    if inn:
        conditions.append(OrganizationRecord.inn == inn)
    if query:
        from .events import escape_like, folded
        pattern = escape_like(query.strip().lower().replace('ё', 'е'))
        names = select(OrganizationNameRecord.organization_id).where(folded(OrganizationNameRecord.name).like(pattern))
        options = [folded(OrganizationRecord.name).like(pattern), OrganizationRecord.id.in_(names)]
        if query.strip().isdigit():
            options.append(OrganizationRecord.inn.like(query.strip() + '%'))
        conditions.append(or_(*options))
    if with_projects:
        conditions.append(counters()[0] > 0)
    limit = max(1, min(limit, 200))
    total = db.scalar(select(func.count()).select_from(OrganizationRecord).where(*conditions))
    return {'items': summaries(db, conditions, limit, offset), 'total': total, 'limit': limit, 'offset': offset}


def name_matches(db, name, limit=NAME_MATCHES):
    """Organisations with an INN whose name or a name variant equals the card's company after normalisation
    (watchlist.name_key, no fuzzy matching). Only offered to the analyst: the rules never link by name."""
    from .events import escape_like, folded
    from .watchlist import name_key
    key = name_key(name)
    words = sorted((w for w in key.split() if len(w) >= 3), key=len, reverse=True)
    if not words:
        return []
    pattern = escape_like(words[0])
    aliases = select(OrganizationNameRecord.organization_id).where(folded(OrganizationNameRecord.name).like(pattern))
    scanned = list(db.scalars(select(OrganizationRecord).where(
        OrganizationRecord.inn.is_not(None), or_(folded(OrganizationRecord.name).like(pattern), OrganizationRecord.id.in_(aliases)))
        .order_by(OrganizationRecord.id).limit(NAME_SCAN)))
    names = {}
    for organization_id, variant in db.execute(select(OrganizationNameRecord.organization_id, OrganizationNameRecord.name)
                                               .where(OrganizationNameRecord.organization_id.in_([r.id for r in scanned] or [0]))):
        names.setdefault(organization_id, []).append(variant)
    found = [r.id for r in scanned if any(name_key(n) == key for n in [r.name, *names.get(r.id, [])])]
    return summaries(db, [OrganizationRecord.id.in_(found)], limit, 0) if found else []


def relations(db, record):
    rows = db.execute(select(OrganizationRelationRecord, OrganizationRecord)
                      .join(OrganizationRecord, or_(
                          (OrganizationRelationRecord.organization_id == record.id) & (OrganizationRecord.id == OrganizationRelationRecord.related_id),
                          (OrganizationRelationRecord.related_id == record.id) & (OrganizationRecord.id == OrganizationRelationRecord.organization_id)))
                      .order_by(OrganizationRelationRecord.id)).all()
    return [{'id': relation.id, 'kind': relation.kind, 'label': RELATION_LABELS[(relation.kind, relation.organization_id == record.id)],
             'organization': brief(other), 'note': relation.note} for relation, other in rows]


def detail(db, organization_id):
    record = get(db, organization_id)
    names = list(db.scalars(select(OrganizationNameRecord.name).where(OrganizationNameRecord.organization_id == record.id)
                            .order_by(OrganizationNameRecord.last_seen_at.desc()).limit(MAX_NAMES)))
    identifiers = [{'scheme': i.scheme, 'value': i.value, 'verified': i.verified, 'source': i.source, 'note': i.note}
                   for i in db.scalars(select(OrganizationIdentifierRecord).where(OrganizationIdentifierRecord.organization_id == record.id)
                                       .order_by(OrganizationIdentifierRecord.scheme, OrganizationIdentifierRecord.value))]
    cards = active_cards(db, record.inn)
    total, last = db.execute(select(func.count(), func.max(EventRecord.event_date)).where(events_condition(record))).one()
    return {**brief(record), 'names': names, 'identifiers': identifiers, 'relations': relations(db, record),
            'projects': card_briefs(db, cards, {c.number: 'Проект организации' for c in cards}), 'events': total,
            'lastEventDate': last.isoformat() if last else None}


def carries(scheme, value):
    """Events that name the organisation by this OGRN or employer id."""
    return EventRecord.ogrn == value if scheme == 'ogrn' else or_(
        (EventRecord.source_id == scheme) & (EventRecord.source_company_id == value),
        (EventRecord.source_id == SIGNAL_SOURCE) & (EventRecord.raw['employerKey'].astext == f'{scheme}:{value}'))


def wake_identified(db, scheme, value):
    """Events waiting for an identity that the analyst has just confirmed are evaluated again."""
    return db.execute(update(EventRecord).where(EventRecord.inn.is_(None), EventRecord.processing_status.in_(['review', 'waiting']),
                                                carries(scheme, value)).values(processing_status='new', processing_reason=None)
                      .execution_options(synchronize_session=False)).rowcount


def forget(db, scheme, value):
    """The identifier is no longer trusted: events without an INN known only by it lose their organisation, and those
    the rules placed are decided again (rule links by this identifier go; the analyst's links stay)."""
    condition = (EventRecord.inn.is_(None), EventRecord.organization_id.is_not(None), carries(scheme, value))
    db.execute(update(EventRecord).where(*condition, EventRecord.processing_status.in_(['linked', 'review', 'waiting']))
               .values(processing_status='new', processing_reason=None, organization_id=None).execution_options(synchronize_session=False))
    db.execute(update(EventRecord).where(*condition).values(organization_id=None).execution_options(synchronize_session=False))


def confirm_identifier(db, record, scheme, value, source='analyst'):
    """The analyst's word wins over sources: the identifier is reassigned to this organisation and trusted."""
    db.execute(insert(OrganizationIdentifierRecord).values(scheme=scheme, value=value, organization_id=record.id, source=source,
                                                           verified=True)
               .on_conflict_do_update(index_elements=['scheme', 'value'],
                                      set_={'organization_id': record.id, 'verified': True, 'source': source, 'note': None,
                                            'updated_at': func.now()}))
    if scheme == 'ogrn':
        set_ogrn(db, record, value)


def add_identifier(db, organization_id, scheme, value):
    record = get(db, organization_id)
    if scheme == 'inn':
        raise Conflict('ИНН — основной идентификатор организации, он не добавляется отдельно.')
    if scheme == 'ogrn':
        if not valid_ogrn(value):
            raise Conflict('ОГРН: не сходится контрольная сумма.')
    elif scheme != SIGNAL_SOURCE and db.get(SourceRecord, scheme) is None:
        raise Conflict(f'Источник «{scheme}» не найден: идентификатор указывается как ID организации в конкретном источнике.')
    confirm_identifier(db, record, scheme, value)
    wake_identified(db, scheme, value)
    db.commit()
    return detail(db, organization_id)


def remove_identifier(db, organization_id, scheme, value):
    record = get(db, organization_id)
    removed = db.execute(delete(OrganizationIdentifierRecord).where(OrganizationIdentifierRecord.organization_id == record.id,
                                                                    OrganizationIdentifierRecord.scheme == scheme,
                                                                    OrganizationIdentifierRecord.value == value)).rowcount
    if not removed:
        raise NotFound('Идентификатор не найден у этой организации.')
    if scheme == 'ogrn' and record.ogrn == value:
        record.ogrn = None
    forget(db, scheme, value)
    db.commit()
    return detail(db, organization_id)


def add_relation(db, organization_id, request):
    record = get(db, organization_id)
    if request.relatedId is not None:
        other = get(db, request.relatedId)
    else:
        other = by_inn(db, request.relatedInn) or ensure(db, request.relatedInn, None, 'analyst')
    if other is None:
        raise Conflict('ИНН связанной организации: не сходится контрольная сумма.')
    if other.id == record.id:
        raise Conflict('Организацию нельзя связать саму с собой.')
    db.execute(insert(OrganizationRelationRecord).values(organization_id=record.id, related_id=other.id, kind=request.kind,
                                                         note=request.note or None)
               .on_conflict_do_update(index_elements=['organization_id', 'related_id', 'kind'], set_={'note': request.note or None}))
    db.commit()
    return detail(db, organization_id)


def remove_relation(db, organization_id, relation_id):
    record = get(db, organization_id)
    removed = db.execute(delete(OrganizationRelationRecord).where(
        OrganizationRelationRecord.id == relation_id,
        or_(OrganizationRelationRecord.organization_id == record.id, OrganizationRelationRecord.related_id == record.id))).rowcount
    if not removed:
        raise NotFound('Связь не найдена.')
    db.commit()
    return detail(db, organization_id)


def related_inns(db, inn):
    """INNs of organisations the analyst linked to this one (shown as related projects, never merged)."""
    record = by_inn(db, inn)
    if record is None:
        return {}
    return {item['organization']['inn']: item['label'] for item in relations(db, record) if item['organization']['inn']}
