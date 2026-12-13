"""Live analytics measured in the database: events, companies with signals, projects confirmed by several sources,
breakdowns by municipality, sector, stage, barriers and lead category, and how productive each source is.

An empty database gives zeros. The fixed pilot sample (`/api/analytics`) stays apart and is labelled as an example."""
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import distinct, func, select

from .common import TZ, normalize_company
from .database import CandidateEventRecord, CandidateRecord, DocumentRecord, EventRecord, EventTypeRecord, SourceRecord
from .scoring.config import load_config

TOP = 12
DONE = ('approved', 'exported')


def rows(counter, limit=TOP):
    """Largest first; the tail is summed as «Другие» so the chart stays readable."""
    items = sorted(counter.items(), key=lambda item: (-item[1], item[0]))
    head = [{'label': label, 'value': value} for label, value in items[:limit]]
    rest = sum(value for _, value in items[limit:])
    return head + ([{'label': 'Другие', 'value': rest}] if rest else [])


def has_data(db):
    """Collected events, documents or cards other than the demo ones: the service works on real data."""
    real_cards = select(CandidateRecord.number).where(func.coalesce(CandidateRecord.payload['origin'].astext, 'demo') != 'demo')
    return any(db.scalar(select(query.exists())) for query in (select(EventRecord.id), select(DocumentRecord.id), real_cards))


def live(db, now=None):
    now = now or datetime.now(timezone.utc)
    since = now.astimezone(TZ).date() - timedelta(days=30)
    occurred = func.coalesce(EventRecord.event_date, func.date(EventRecord.collected_at))
    total, recent, review = db.execute(select(
        func.count(), func.count().filter(occurred >= since), func.count().filter(EventRecord.processing_status == 'review'))
        .select_from(EventRecord)).one()
    linked = db.scalar(select(func.count(distinct(CandidateEventRecord.event_id))).where(CandidateEventRecord.confidence != 'manual_review'))
    barriers = db.scalar(select(func.count()).select_from(EventRecord).join(EventTypeRecord, EventTypeRecord.code == EventRecord.event_type)
                         .where(EventTypeRecord.polarity == 'negative'))
    config = load_config()
    categories = Counter({config.category_title(category): count for category, count in db.execute(
        select(EventTypeRecord.category, func.count()).join(EventRecord, EventRecord.event_type == EventTypeRecord.code)
        .group_by(EventTypeRecord.category))})

    cards = [r.payload for r in db.scalars(select(CandidateRecord).where(CandidateRecord.merged_into.is_(None)))]
    companies = {f'inn:{inn}' for inn in db.scalars(
        select(distinct(EventRecord.inn)).join(EventTypeRecord, EventTypeRecord.code == EventRecord.event_type)
        .where(EventRecord.inn.is_not(None), EventTypeRecord.polarity == 'positive', EventTypeRecord.link_policy != 'context'))}
    companies |= {f'inn:{c["inn"]}' if c.get('inn') else f'name:{normalize_company(c.get("company") or "")}' for c in cards}
    assessed = [c['assessment'] for c in cards if c.get('assessment')]
    active_barriers = [[b for b in a.get('barriers', []) if not b.get('resolved')] for a in assessed]

    by_barrier, by_lead = Counter(), Counter()
    for found in active_barriers:
        by_barrier.update({b.get('kindTitle') or b.get('kind') for b in found})
    for assessment in assessed:
        by_lead.update({c['title'] for c in assessment.get('leadCategories', [])})
    by_stage = Counter((c.get('assessment') or {}).get('stage') or c.get('stage') or 'Неизвестно' for c in cards)

    sources = []
    names = {r.id: r.payload for r in db.scalars(select(SourceRecord).order_by(SourceRecord.id))}
    events = dict(db.execute(select(EventRecord.source_id, func.count()).group_by(EventRecord.source_id)).all())
    linked_by_source = dict(db.execute(select(EventRecord.source_id, func.count(distinct(EventRecord.id)))
                                       .join(CandidateEventRecord, CandidateEventRecord.event_id == EventRecord.id)
                                       .where(CandidateEventRecord.confidence != 'manual_review').group_by(EventRecord.source_id)).all())
    documents = dict(db.execute(select(DocumentRecord.source_id, func.count()).group_by(DocumentRecord.source_id)).all())
    status = CandidateRecord.payload['status'].astext
    active = CandidateRecord.merged_into.is_(None)
    from_events = db.execute(select(EventRecord.source_id, CandidateRecord.number, status)
                             .join(CandidateEventRecord, CandidateEventRecord.event_id == EventRecord.id)
                             .join(CandidateRecord, CandidateRecord.number == CandidateEventRecord.candidate_number)
                             .where(CandidateEventRecord.confidence != 'manual_review', active).distinct()).all()
    from_documents = db.execute(select(DocumentRecord.source_id, CandidateRecord.number, status)
                                .join(CandidateRecord, CandidateRecord.number == DocumentRecord.candidate_number)
                                .where(active).distinct()).all()
    per_source = {}
    for source_id, number, card_status in [*from_events, *from_documents]:
        per_source.setdefault(source_id, {})[number] = card_status
    for source_id, payload in names.items():
        cards_of = per_source.get(source_id, {})
        sources.append({'id': source_id, 'name': payload.get('name', source_id), 'group': payload.get('group', 'news'),
                        'events': events.get(source_id, 0), 'linkedEvents': linked_by_source.get(source_id, 0),
                        'documents': documents.get(source_id, 0), 'cards': len(cards_of),
                        'approvedCards': sum(s in DONE for s in cards_of.values())})
    sources.sort(key=lambda s: (-s['cards'], -s['events'] - s['documents'], s['name']))

    return {
        'generatedAt': now.isoformat(),
        'events': {'total': total, 'last30Days': recent, 'linked': linked or 0, 'review': review, 'barriers': barriers or 0},
        'companiesWithSignals': len(companies),
        'projects': {'total': len(cards),
                     'confirmedBySeveral': sum((a.get('facts') or {}).get('independentSources', 0) >= 2 for a in assessed),
                     'withBarriers': sum(bool(found) for found in active_barriers), 'assessed': len(assessed)},
        'byMunicipality': rows(Counter(c.get('city') or 'Не указан' for c in cards)),
        'bySector': rows(Counter(c.get('sector') or 'Не определена' for c in cards)),
        'byStage': rows(by_stage),
        'byBarrier': rows(by_barrier),
        'byLeadCategory': rows(by_lead),
        'byEventCategory': rows(categories),
        'sources': sources,
    }
