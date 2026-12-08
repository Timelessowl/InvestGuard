"""Investment projects. A card is one project of one organisation; an organisation may have several, told apart by
municipality, address, cadastral number, project type and object. Here: site matching and stage rules for the linker,
and the analyst's tools — link and detach events, merge and split cards, edit the project, read its history."""
import re
from datetime import datetime, timezone

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from . import history, organizations
from .common import STAGES, display_day
from .database import (CandidateEventRecord, CandidateEventVetoRecord, CandidateHistoryRecord, CandidateRecord, DocumentRecord,
                       EventRecord, SourceRecord, insert_candidate)
from .events import escape_like, event_out, folded, links_for, listed, norm_text, type_index
from .focus import valid_inn
from .geo import MUNICIPALITIES, canonical_municipality, lookup
from .pipeline import attach_evidence, detach_evidence
from .schemas import CADASTRAL_PATTERN, Candidate, Evidence, ProjectInfo
from .service import Conflict, NotFound, candidate_number
from .watchlist import name_key

CONFIDENCE_RANK = {'manual_review': 0, 'probable': 1, 'confirmed': 2}
# Placeholders that any real stage may replace; other stages outside STAGES (demo cards) are never moved by rules.
UNKNOWN_STAGES = {'', 'Неизвестно', 'Требует проверки', 'Не определена'}
STAGE_ORDER = [stage for stage in STAGES if stage != 'Неизвестно']
MAX_SITES = 50
MAX_CHANGES = 300
CADASTRAL_RE = re.compile(CADASTRAL_PATTERN)
# Address words that sources spell differently; '' drops the word. Matching is exact on what is left, never fuzzy.
ADDRESS_WORDS = {
    **dict.fromkeys(('г', 'гор', 'город', 'ул', 'улица', 'д', 'дом', 'обл', 'область', 'свердловская', 'россия', 'рф', 'российская',
                     'федерация', 'р', 'н', 'район', 'го', 'городской', 'округ', 'муниципальный', 'мо', 'зд', 'здание', 'влд',
                     'владение', 'кт'), ''),
    'корп': 'к', 'корпус': 'к', 'стр': 'с', 'строение': 'с', 'проспект': 'пр', 'переулок': 'пер', 'пос': 'п', 'поселок': 'п',
    'пгт': 'п', 'микрорайон': 'мкр', 'шоссе': 'ш', 'бульвар': 'б', 'набережная': 'наб', 'площадь': 'пл', 'территория': 'тер'}


def now():
    return datetime.now(timezone.utc)


def card_id(number):
    return f'INV-{number:04d}'


# --- site and stage rules (used by the linker) ---

def cadastral_key(value):
    return re.sub(r'\s+', '', value or '')


def address_key(value):
    """Normalised address for exact comparison; None when it is too vague to tell a site (no house or plot number)."""
    words = [ADDRESS_WORDS.get(word, word) for word in norm_text(value).split() if not re.fullmatch(r'[0-9]{6}', word)]
    words = [word for word in words if word]
    if len(words) < 2 or not any(any(c.isdigit() for c in word) for word in words):
        return None
    return ' '.join(words)


def project_dict(payload):
    return dict(payload.get('project') or {})


def set_project(record, project):
    record.payload = {**record.payload, 'project': ProjectInfo.model_validate(project).model_dump()}
    record.updated_at = now()


TOWN_WORDS = [norm_text(name).split() for name in MUNICIPALITIES]


def known_town(place):
    """Municipality of an event when it is in the regional reference, else None."""
    return place if place and canonical_municipality(place) == place else None


def card_town(payload):
    return canonical_municipality(payload.get('city'))


def names_town(address):
    words = norm_text(address).split()
    return any(words[i:i + len(town)] == town for town in TOWN_WORDS for i in range(len(words) - len(town) + 1))


def localized(address, town):
    """The address with its municipality in front when the text names none: «ул. Ленина, 1» is a site only within a town."""
    address = (address or '').strip()
    return f'{town}, {address}' if address and town and not names_town(address) else address


def site_key(address, town=None):
    """Address key within its municipality; None when the address is too vague to tell a site."""
    return address_key(localized(address, town)) if address_key(address) else None


def project_sites(payload):
    project = payload.get('project') or {}
    town = card_town(payload)
    return ({cadastral_key(c) for c in project.get('cadastralNumbers') or []},
            {k for k in (site_key(a, town) for a in project.get('addresses') or []) if k})


def site_match(payload, event):
    """'кадастровый номер' or 'адрес' when the event is on a known site of the project. A plot number is unique in the
    region; an address is compared within its municipality."""
    numbers, keys = project_sites(payload)
    if event.cadastral_number and cadastral_key(event.cadastral_number) in numbers:
        return 'кадастровый номер'
    key = site_key(event.address, known_town(event.municipality))
    if key and key in keys:
        return 'адрес'
    return None


def site_differs(payload, event):
    """The project has known plots or addresses and the event names others: maybe another site of the company."""
    numbers, keys = project_sites(payload)
    if event.cadastral_number and numbers and cadastral_key(event.cadastral_number) not in numbers:
        return True
    key = site_key(event.address, known_town(event.municipality))
    return bool(key and keys and key not in keys)


def object_match(payload, event):
    """The project's object name is in the event title or address as whole words («Литейный цех»)."""
    name = norm_text((payload.get('project') or {}).get('objectName'))
    return len(name) >= 4 and f' {name} ' in f' {norm_text(event.title)} {norm_text(event.address)} '


def remember_site(record, event):
    """A confirmed event adds its plot and address to the project; later events there match it by site. The address is
    kept with its municipality, so it keeps its meaning after a merge with a card in another town."""
    project = project_dict(record.payload)
    numbers, addresses = list(project.get('cadastralNumbers') or []), list(project.get('addresses') or [])
    changed = False
    number = cadastral_key(event.cadastral_number)
    if CADASTRAL_RE.match(number) and number not in {cadastral_key(c) for c in numbers} and len(numbers) < MAX_SITES:
        numbers.append(number)
        changed = True
    town = known_town(event.municipality)
    key = site_key(event.address, town)
    if key and key not in project_sites(record.payload)[1] and len(addresses) < MAX_SITES:
        addresses.append(localized(event.address, town)[:500])
        changed = True
    if changed:
        set_project(record, {**project, 'cadastralNumbers': numbers, 'addresses': addresses})
    return changed


def stage_rank(stage):
    if stage in STAGE_ORDER:
        return STAGE_ORDER.index(stage)
    return -1 if (stage or '') in UNKNOWN_STAGES else None


def advance_stage(db, record, stage, reason, actor='system', event_id=None):
    """Rules only move a project forward along STAGES, and every move is kept with its reason."""
    current = record.payload.get('stage')
    rank = stage_rank(current)
    if stage not in STAGE_ORDER or rank is None or STAGE_ORDER.index(stage) <= rank:
        return False
    record.payload = {**record.payload, 'stage': stage}
    record.updated_at = now()
    history.record(db, record.number, 'stage', actor, current, stage, reason, event_id)
    return True


def vetoed(db, event_id):
    return set(db.scalars(select(CandidateEventVetoRecord.candidate_number).where(CandidateEventVetoRecord.event_id == event_id)))


def veto(db, number, event_id, reason):
    db.execute(insert(CandidateEventVetoRecord).values(candidate_number=number, event_id=event_id, reason=reason)
               .on_conflict_do_update(index_elements=['candidate_number', 'event_id'], set_={'reason': reason}))


def put_link(db, number, event_id, confidence, linked_by, reason):
    db.execute(insert(CandidateEventRecord).values(candidate_number=number, event_id=event_id, confidence=confidence, linked_by=linked_by,
                                                   reason=reason)
               .on_conflict_do_update(index_elements=['candidate_number', 'event_id'],
                                      set_={'confidence': confidence, 'linked_by': linked_by, 'reason': reason}))


# --- analyst operations ---

def lock_cards(db, *numbers):
    """Cards locked in number order, so two merges never deadlock."""
    found = {r.number: r for r in db.scalars(select(CandidateRecord).where(CandidateRecord.number.in_(numbers))
                                             .order_by(CandidateRecord.number).with_for_update()
                                             .execution_options(populate_existing=True))}
    if any(number not in found for number in numbers):
        raise NotFound('Карточка не найдена.')
    return [found[number] for number in numbers]


def active(record):
    if record.merged_into:
        raise Conflict(f'Карточка объединена с {card_id(record.merged_into)}: работайте с ней.')
    return record


def lock_event(db, event_id):
    event = db.get(EventRecord, event_id, with_for_update=True)
    if event is None:
        raise NotFound('Событие не найдено.')
    return event


def reference(db):
    from .linking import reference as load
    return load(db)


def event_evidence(event, types, sources):
    from .linking import evidence_for_event
    return evidence_for_event(event, types.get(event.event_type), sources.get(event.source_id, event.source_id))


def confirm(db, record, event, types, sources, reason, actor):
    """Evidence, site and stage of an event the analyst placed in the project."""
    attach_evidence(record, event_evidence(event, types, sources))
    remember_site(record, event)
    kind = types.get(event.event_type)
    if kind and kind.stage:
        advance_stage(db, record, kind.stage, f'Событие «{event.title[:150]}» ({kind.title.lower()}): {reason}', actor, event.id)


def strong_links(db, event_id):
    return list(db.scalars(select(CandidateEventRecord.candidate_number).where(
        CandidateEventRecord.event_id == event_id, CandidateEventRecord.confidence != 'manual_review')))


def rule_cards(db, event_id, keep):
    """Cards the rules linked the event to (confirmed or probable), other than `keep`."""
    return set(db.scalars(select(CandidateEventRecord.candidate_number).where(
        CandidateEventRecord.event_id == event_id, CandidateEventRecord.linked_by == 'rule',
        CandidateEventRecord.confidence != 'manual_review', CandidateEventRecord.candidate_number != keep)))


def take_over(db, event, number, actor):
    """The analyst placed the event in card `number`: rule links and suggestions for other cards go, the evidence leaves
    those cards and their history says why. Other analyst links stay: one event may support two projects."""
    rows = db.execute(delete(CandidateEventRecord).where(
        CandidateEventRecord.event_id == event.id, CandidateEventRecord.linked_by == 'rule', CandidateEventRecord.candidate_number != number)
        .returning(CandidateEventRecord.candidate_number, CandidateEventRecord.confidence)).all()
    strong = {other: confidence for other, confidence in rows if confidence != 'manual_review'}
    if not strong:
        return
    for record in lock_cards(db, *sorted(strong)):
        detach_evidence(record, event.id)
        history.record(db, record.number, 'event_unlinked', actor, strong[record.number], None,
                       f'Аналитик связал событие с {card_id(number)}', event.id)


def link_event(db, event_id, candidate_id, reason=None, same_organization=False, actor='analyst'):
    """The analyst confirms that the event belongs to the project; rule links and suggestions for other cards are dropped."""
    event = lock_event(db, event_id)
    number = candidate_number(candidate_id)
    numbers = sorted({number} | rule_cards(db, event.id, number))
    record = active(dict(zip(numbers, lock_cards(db, *numbers)))[number])
    note = reason or 'Связано аналитиком'
    if same_organization:
        remember_identity(db, record, event)
    previous = db.get(CandidateEventRecord, (record.number, event.id))
    before = previous.confidence if previous else None
    put_link(db, record.number, event.id, 'confirmed', 'analyst', note)
    take_over(db, event, record.number, actor)
    db.execute(delete(CandidateEventVetoRecord).where(CandidateEventVetoRecord.candidate_number == record.number,
                                                      CandidateEventVetoRecord.event_id == event.id))
    types, sources = reference(db)
    confirm(db, record, event, types, sources, 'связано аналитиком', actor)
    history.record(db, record.number, 'event_linked', actor, before, 'confirmed', note, event.id)
    event.processing_status, event.processing_reason, event.processed_at = 'linked', f'Связано аналитиком с {card_id(record.number)}', now()
    db.commit()
    return card_id(record.number)


def remember_identity(db, record, event):
    """'Same organisation': the event's OGRN and employer id become confirmed identifiers of the card's organisation."""
    inn = record.payload.get('inn')
    if not inn:
        raise Conflict('У карточки нет ИНН: укажите его в сведениях о проекте, чтобы запомнить идентификатор организации.')
    if event.inn and event.inn != inn:
        raise Conflict('В событии другой ИНН — это другое юрлицо.')
    org = organizations.ensure(db, inn, record.payload.get('company'), 'card')
    if org is None:
        raise Conflict('ИНН карточки: не сходится контрольная сумма. Исправьте его в сведениях о проекте.')
    keys = ([('ogrn', event.ogrn)] if event.ogrn else []) + ([organizations.external_key(event)] if organizations.external_key(event) else [])
    for scheme, value in keys:
        organizations.confirm_identifier(db, org, scheme, value)
        # Other events of this employer waiting for an identity are evaluated again, as after POST .../identifiers.
        organizations.wake_identified(db, scheme, value)
    organizations.remember_name(db, org.id, event.company_name, event.source_id)
    event.organization_id = org.id


def unlink_event(db, event_id, candidate_id, reason=None, actor='analyst'):
    """The event is not about this project: the link goes, and rules never link them again."""
    event = lock_event(db, event_id)
    record = active(lock_cards(db, candidate_number(candidate_id))[0])
    link = db.get(CandidateEventRecord, (record.number, event.id))
    if link is None:
        raise NotFound('Событие не связано с этой карточкой.')
    confidence = link.confidence
    db.delete(link)
    db.flush()
    note = reason or 'Событие не относится к проекту'
    veto(db, record.number, event.id, note)
    detach_evidence(record, event.id)
    history.record(db, record.number, 'event_unlinked', actor, confidence, None, note, event.id)
    if not strong_links(db, event.id):
        event.processing_status, event.processing_reason = 'review', f'Отделено аналитиком от {card_id(record.number)}: {note}'[:500]
        event.processed_at = now()
    db.commit()
    return card_id(record.number)


def review_event(db, event_id, action, reason=None, actor='analyst', focus=None):
    """ignore — hide the event; relink — let the rules decide again; new_card — the event starts a project of its own
    (it leaves the cards the rules put it in; with an INN the card is checked in Focus like any event card)."""
    event = lock_event(db, event_id)
    if action == 'relink':
        event.processing_status, event.processing_reason, event.attempts = 'new', None, 0
        db.commit()
        return None
    if action == 'ignore':
        if strong_links(db, event.id):
            raise Conflict('Событие связано с карточками: сначала отделите его от них.')
        db.execute(delete(CandidateEventRecord).where(CandidateEventRecord.event_id == event.id, CandidateEventRecord.linked_by == 'rule'))
        event.processing_status, event.processed_at = 'ignored', now()
        event.processing_reason = ('Скрыто аналитиком' + (f': {reason}' if reason else ''))[:500]
        db.commit()
        return None
    from .linking import Linker
    identity = organizations.identify(db, event)
    inn = identity.inn if identity else None
    if not inn and not event.company_name:
        raise Conflict('В событии нет ни ИНН, ни названия компании: карточку не из чего создать.')
    linker = Linker(db, focus=focus)
    record = linker.create_card([event], known_town(event.municipality), inn, reason=f'Проект создан аналитиком из события #{event.id}',
                                actor=actor)
    note = reason or 'Отдельный проект'
    put_link(db, record.number, event.id, 'confirmed', 'analyst', note)
    take_over(db, event, record.number, actor)
    confirm(db, record, event, linker.types, linker.sources, 'новый проект', actor)
    history.record(db, record.number, 'event_linked', actor, None, 'confirmed', note, event.id)
    event.processing_status, event.processing_reason, event.processed_at = 'linked', f'Создана карточка {card_id(record.number)}', now()
    db.commit()
    return card_id(record.number)


def merge_evidence(target, items):
    """Appends evidence the target does not have yet (same event or same URL counts as present)."""
    candidate = Candidate.model_validate(target.payload)
    events = {e.eventId for e in candidate.evidence if e.eventId is not None}
    urls = {e.url for e in candidate.evidence if e.url and e.eventId is None}
    texts = {(e.source, e.excerpt) for e in candidate.evidence}
    added = 0
    for item in items:
        item = Evidence.model_validate(item)
        if (item.eventId is not None and item.eventId in events) or (item.eventId is None and item.url and item.url in urls) \
                or (not item.url and (item.source, item.excerpt) in texts):
            continue
        candidate.evidence.append(item)
        added += 1
    target.payload = {**target.payload, 'evidence': [e.model_dump() for e in candidate.evidence]}
    target.updated_at = now()
    return added


def union(first, second, key):
    seen, result = set(), []
    for value in [*(first or []), *(second or [])]:
        marker = key(value) or value
        if marker not in seen:
            seen.add(marker)
            result.append(value)
    return result[:MAX_SITES]


def merge(db, target_id, other_id, reason=None, actor='analyst'):
    """Other card is the same project: its events, evidence and documents move here, it leaves the queue with its history."""
    target_number, other_number = candidate_number(target_id), candidate_number(other_id)
    if target_number == other_number:
        raise Conflict('Нельзя объединить карточку саму с собой.')
    locked = dict(zip(sorted([target_number, other_number]), lock_cards(db, *sorted([target_number, other_number]))))
    target, other = active(locked[target_number]), active(locked[other_number])
    if other.payload.get('status') == 'exported':
        raise Conflict(f'{card_id(other.number)} уже экспортирована: присоедините новую карточку к ней, а не наоборот.')
    inn, other_inn = target.payload.get('inn'), other.payload.get('inn')
    if inn and other_inn and inn != other_inn:
        raise Conflict('У карточек разные ИНН — это разные юрлица, их проекты не объединяются. Связь организаций задаётся отдельно.')
    note = reason or 'Тот же инвестиционный проект'
    mine = dict(db.execute(select(CandidateEventRecord.event_id, CandidateEventRecord.confidence)
                           .where(CandidateEventRecord.candidate_number == target.number)).all())
    moved = []
    for link in db.scalars(select(CandidateEventRecord).where(CandidateEventRecord.candidate_number == other.number)
                           .order_by(CandidateEventRecord.event_id)).all():
        moved.append(link.event_id)
        ours = mine.get(link.event_id)
        if link.confidence == 'manual_review':
            # Only a suggestion there: it moves as one, and the target's own link stays as it is.
            if ours is None:
                put_link(db, target.number, link.event_id, 'manual_review', link.linked_by, f'Из {card_id(other.number)}: {link.reason or ""}'[:500])
            continue
        # The analyst's merge places the event in this project: a new version of it must not let the rules take it back.
        confidence = link.confidence if ours is None or CONFIDENCE_RANK[link.confidence] > CONFIDENCE_RANK[ours] else ours
        put_link(db, target.number, link.event_id, confidence, 'analyst', f'Объединение с {card_id(other.number)}: {note}'[:500])
    db.execute(delete(CandidateEventRecord).where(CandidateEventRecord.candidate_number == other.number))
    # The merge is the later decision: the target's vetoes on moved events go, the other card's vetoes now apply here.
    if moved:
        db.execute(delete(CandidateEventVetoRecord).where(CandidateEventVetoRecord.candidate_number == target.number,
                                                          CandidateEventVetoRecord.event_id.in_(moved)))
    for event_id, veto_reason in db.execute(select(CandidateEventVetoRecord.event_id, CandidateEventVetoRecord.reason)
                                            .where(CandidateEventVetoRecord.candidate_number == other.number)).all():
        if event_id not in mine and event_id not in moved:
            veto(db, target.number, event_id, veto_reason)
    added = merge_evidence(target, other.payload.get('evidence') or [])
    db.execute(update(DocumentRecord).where(DocumentRecord.candidate_number == other.number).values(candidate_number=target.number))
    payload, theirs = dict(target.payload), other.payload
    if not inn and other_inn:
        payload['inn'] = other_inn
        if not payload.get('risk') and theirs.get('risk'):
            payload['risk'] = theirs['risk']
        history.record(db, target.number, 'inn', actor, None, other_inn, f'Из {card_id(other.number)} при объединении')
    if not canonical_municipality(payload.get('city')) and canonical_municipality(theirs.get('city')):
        payload['city'], payload['location'] = theirs['city'], theirs.get('location')
    if payload.get('amount') in (None, '', 'Не указано') and theirs.get('amount') not in (None, '', 'Не указано'):
        payload['amount'] = theirs['amount']
    project, other_project = project_dict(payload), project_dict(theirs)
    # Addresses of the other card keep their municipality: «ул. Ленина, 1» in Серов stays in Серов.
    town, their_town = card_town(payload), card_town(theirs)
    project = {**project, 'projectType': project.get('projectType') or other_project.get('projectType'),
               'objectName': project.get('objectName') or other_project.get('objectName'),
               'cadastralNumbers': union(project.get('cadastralNumbers'), other_project.get('cadastralNumbers'), cadastral_key),
               'addresses': union(project.get('addresses'), [localized(a, their_town) for a in other_project.get('addresses') or []],
                                  lambda address: site_key(address, town))}
    payload['project'] = ProjectInfo.model_validate(project).model_dump()
    target.payload, target.updated_at = payload, now()
    their_rank, our_rank = stage_rank(theirs.get('stage')), stage_rank(payload.get('stage'))
    if their_rank is not None and our_rank is not None and their_rank > our_rank:
        target.payload = {**target.payload, 'stage': theirs['stage']}
        history.record(db, target.number, 'stage', actor, payload.get('stage'), theirs['stage'],
                       f'Стадия присоединённой карточки {card_id(other.number)}')
    if target.payload.get('inn'):
        organizations.ensure(db, target.payload['inn'], target.payload.get('company'), 'card')
    other.merged_into, other.updated_at = target.number, now()
    details = {'events': moved, 'evidence': added}
    history.record(db, target.number, 'merged', actor, None, card_id(other.number), note, other=other.number, details=details)
    history.record(db, other.number, 'merged_into', actor, None, card_id(target.number), note, other=target.number, details=details)
    db.commit()
    return card_id(target.number)


def new_project(db, source, events, evidence, types, reason, actor, city=None, places=()):
    """Card for a project split off another one: same company, its own site and evidence. The municipality is the
    analyst's, else the only one of the moved events and news, else the original card's."""
    original = Candidate.model_validate(source.payload)
    places = {known_town(e.municipality) for e in events} - {None} | set(places)
    city = city or (next(iter(places)) if len(places) == 1 else original.city)
    stages = [types[e.event_type].stage for e in events if types.get(e.event_type) and types[e.event_type].stage in STAGE_ORDER]
    first = Evidence.model_validate(evidence[0]) if evidence else None
    signal = events[0].title if events else (first.excerpt if first else original.signal)
    candidate = Candidate(
        id='pending', company=original.company, initials=original.initials, sector=original.sector, city=city, location=lookup(city),
        signalType=original.signalType, signal=signal[:160], source=first.source.split(' · ')[0] if first else original.source,
        sourceDate=first.date if first else original.sourceDate, score=original.score, urgency=original.urgency,
        urgencyLabel=original.urgencyLabel, status='new', owner='Не назначен', amount='Не указано',
        stage=max(stages, key=STAGE_ORDER.index) if stages else 'Неизвестно',
        summary=f'Отдельный проект компании, выделен аналитиком из {original.id}.' + (f' {reason}' if reason else ''),
        factors=dict(original.factors), recommendation='Проверить события и запросить у компании сведения о проекте',
        rationale='Карточка выделена вручную: оценка перенесена из исходной карточки и требует проверки.', nextAction='Запросить данные',
        evidence=[], origin='manual', inn=original.inn, project=ProjectInfo())
    record = insert_candidate(db, candidate)
    history.record(db, record.number, 'created', actor, None, 'manual', f'Выделен из {original.id}' + (f': {reason}' if reason else ''),
                   other=source.number)
    return record


def split(db, source_id, request, actor='analyst'):
    """Selected events and news evidence form another project: a new card, or an existing one given as targetId."""
    number = candidate_number(source_id)
    target_number = candidate_number(request.targetId) if request.targetId else None
    if target_number == number:
        raise Conflict('Перенос в ту же карточку ничего не меняет.')
    numbers = sorted({number, target_number} - {None})
    locked = dict(zip(numbers, lock_cards(db, *numbers)))
    source = active(locked[number])
    target = active(locked[target_number]) if target_number else None
    if target and target.payload.get('inn') and source.payload.get('inn') and target.payload['inn'] != source.payload['inn']:
        raise Conflict('У карточек разные ИНН: события одного юрлица не переносятся в проект другого.')
    city = municipality(request.city) if request.city else None
    if city and target:
        raise Conflict('Муниципалитет указывается только для новой карточки: у существующей он меняется в сведениях о проекте.')
    event_ids, urls = list(dict.fromkeys(request.eventIds)), list(dict.fromkeys(request.evidenceUrls))
    links = {link.event_id: link for link in db.scalars(select(CandidateEventRecord).where(
        CandidateEventRecord.candidate_number == number, CandidateEventRecord.event_id.in_(event_ids or [0])))}
    missing = [str(i) for i in event_ids if i not in links]
    if missing:
        raise Conflict('События не связаны с этой карточкой: ' + ', '.join(missing[:10]))
    evidence = Candidate.model_validate(source.payload).evidence
    moving = [e for e in evidence if (e.eventId is not None and e.eventId in event_ids) or (e.eventId is None and e.url in urls)]
    known_urls = {e.url for e in evidence if e.eventId is None and e.url}
    if any(url not in known_urls for url in urls):
        raise Conflict('Некоторых публикаций нет среди доказательств карточки: обновите карточку и повторите.')
    staying = [e for e in evidence if not any(e is m for m in moving)]
    other_links = db.scalar(select(func.count()).select_from(CandidateEventRecord).where(
        CandidateEventRecord.candidate_number == number, CandidateEventRecord.confidence != 'manual_review',
        CandidateEventRecord.event_id.not_in(event_ids or [0])))
    if not staying and not other_links:
        raise Conflict('Нельзя перенести всё: в карточке ничего не останется. Чтобы соединить карточки, используйте объединение.')
    events = list(db.scalars(select(EventRecord).where(EventRecord.id.in_(event_ids or [0])).order_by(EventRecord.id).with_for_update()))
    types, sources = reference(db)
    note = request.reason or 'Другой проект компании'
    created = target is None
    if created:
        # Moved news name their municipality in the triage answer.
        places = {canonical_municipality((extraction or {}).get('municipality')) for extraction in db.scalars(
            select(DocumentRecord.extraction).where(DocumentRecord.candidate_number == number, DocumentRecord.url.in_(urls or [''])))}
        target = new_project(db, source, events, [e.model_dump() for e in moving], types, request.reason, actor, city, places - {None})
    for event in events:
        db.execute(delete(CandidateEventRecord).where(CandidateEventRecord.candidate_number == number,
                                                      CandidateEventRecord.event_id == event.id))
        veto(db, number, event.id, f'Перенесено в {card_id(target.number)}: {note}'[:500])
        put_link(db, target.number, event.id, 'confirmed', 'analyst', f'Перенесено из {card_id(number)}: {note}'[:500])
        confirm(db, target, event, types, sources, f'перенесено из {card_id(number)}', actor)
        event.processing_status, event.processing_reason = 'linked', f'Перенесено аналитиком в {card_id(target.number)}'
    merge_evidence(target, [e.model_dump() for e in moving if e.eventId is None])
    source.payload = {**source.payload, 'evidence': [e.model_dump() for e in staying]}
    source.updated_at = now()
    if urls:
        db.execute(update(DocumentRecord).where(DocumentRecord.candidate_number == number, DocumentRecord.url.in_(urls))
                   .values(candidate_number=target.number))
    details = {'events': event_ids, 'urls': urls}
    history.record(db, number, 'split', actor, None, card_id(target.number), note, other=target.number, details=details)
    history.record(db, target.number, 'split_from', actor, None, card_id(number), note, other=number, details=details)
    db.commit()
    return card_id(number), card_id(target.number)


PROJECT_FIELDS = {'projectType': 'тип проекта', 'objectName': 'объект', 'addresses': 'адреса', 'cadastralNumbers': 'кадастровые номера'}


def describe_project(project, fields):
    parts = []
    for field in fields:
        value = project.get(field)
        if isinstance(value, list):
            value = '; '.join(value)
        parts.append(f'{PROJECT_FIELDS.get(field, field)}: {value or "—"}')
    return ', '.join(parts)


def municipality(value):
    """Municipality from the regional reference for an analyst's input; anything else is refused."""
    found = canonical_municipality(value)
    if not found:
        raise Conflict(f'Муниципалитет «{value[:100]}» не найден в справочнике области: укажите город или округ, например «Ревда».')
    return found


def update_project(db, candidate_id, patch, actor='analyst'):
    """Analyst edits what identifies the project, its municipality, INN and stage; every change is kept with its reason."""
    record = active(lock_cards(db, candidate_number(candidate_id))[0])
    fields = patch.model_fields_set - {'reason', 'inn', 'stage', 'city'}
    if patch.city is not None:
        # The site is what the rules compare first: a wrong municipality sends the project's events elsewhere.
        city = municipality(patch.city) if patch.city else 'Не указан'
        if city != record.payload.get('city'):
            old = record.payload.get('city')
            record.payload, record.updated_at = {**record.payload, 'city': city, 'location': lookup(city)}, now()
            history.record(db, record.number, 'city', actor, old, city, patch.reason or 'Изменено аналитиком')
    project = project_dict(record.payload)
    before = ProjectInfo.model_validate(project).model_dump()
    for field in fields & {'projectType', 'objectName'}:
        project[field] = getattr(patch, field) or None
    if 'addresses' in fields:
        project['addresses'] = union(patch.addresses, [], address_key)
    if 'cadastralNumbers' in fields:
        project['cadastralNumbers'] = union(patch.cadastralNumbers, [], cadastral_key)
    after = ProjectInfo.model_validate(project).model_dump()
    changed = sorted(field for field in after if after[field] != before[field])
    if changed:
        set_project(record, after)
        history.record(db, record.number, 'project', actor, describe_project(before, changed), describe_project(after, changed), patch.reason)
    if patch.inn and patch.inn != record.payload.get('inn'):
        if not valid_inn(patch.inn):
            raise Conflict('ИНН: не сходится контрольная сумма.')
        old = record.payload.get('inn')
        payload = {**record.payload, 'inn': patch.inn}
        if (payload.get('risk') or {}).get('inn') not in (None, patch.inn):
            payload['risk'] = None  # the report was about another legal entity
        record.payload, record.updated_at = payload, now()
        organizations.ensure(db, patch.inn, payload.get('company'), 'card')
        history.record(db, record.number, 'inn', actor, old, patch.inn, patch.reason or 'Указан аналитиком')
    if patch.stage and patch.stage != record.payload.get('stage'):
        old = record.payload.get('stage')
        record.payload, record.updated_at = {**record.payload, 'stage': patch.stage}, now()
        history.record(db, record.number, 'stage', actor, old, patch.stage, patch.reason or 'Изменено аналитиком')
    db.commit()
    return card_id(record.number)


# --- reading ---

def source_names(db):
    return {r.id: r.payload.get('name', r.id) for r in db.scalars(select(SourceRecord))}


def occurred(event):
    from .linking import occurred as day
    return day(event)


def history_view(db, candidate_id):
    number = candidate_number(candidate_id)
    record = db.get(CandidateRecord, number)
    if record is None:
        raise NotFound('Карточка не найдена.')
    payload = record.payload
    types, names = type_index(db), source_names(db)
    timeline, linked = [], set()
    rows = db.execute(select(CandidateEventRecord, EventRecord).join(EventRecord, EventRecord.id == CandidateEventRecord.event_id)
                      .where(CandidateEventRecord.candidate_number == number)).all()
    for link, event in rows:
        if link.confidence == 'manual_review':
            continue  # a suggestion, not a part of the project yet
        linked.add(event.id)
        day, kind = occurred(event), types.get(event.event_type)
        timeline.append({'date': day.isoformat(), 'displayDate': display_day(day), 'kind': 'event', 'title': event.title,
                         'source': names.get(event.source_id, event.source_id), 'url': event.url, 'eventId': event.id,
                         'eventType': event.event_type, 'typeTitle': kind.title if kind else event.event_type,
                         'confidence': link.confidence, 'linkedBy': link.linked_by, 'municipality': event.municipality})
    for item in payload.get('evidence') or []:
        if item.get('eventId') is not None and item['eventId'] in linked:
            continue
        kind = item.get('kind') if item.get('kind') in ('event', 'document', 'manual') else ('document' if item.get('url') else 'manual')
        timeline.append({'date': item.get('occurredAt'), 'displayDate': item.get('date', ''), 'kind': kind,
                         'title': (item.get('excerpt') or '')[:300], 'source': item.get('source', ''), 'url': item.get('url'),
                         'eventId': item.get('eventId'), 'eventType': item.get('eventType')})
    # Old evidence has no ISO date: it is ordered as known since the card appeared.
    created = record.created_at.date().isoformat()
    timeline = [item for _, item in sorted(enumerate(timeline), key=lambda pair: (pair[1]['date'] or created, pair[0]))]
    sources = {}
    for item in timeline:
        name = item['source'].split(' · ')[0] if item['kind'] != 'event' or not item.get('confidence') else item['source']
        entry = sources.setdefault(name, {'source': name, 'count': 0, 'firstDate': None, 'lastDate': None})
        entry['count'] += 1
        if item['date']:
            entry['firstDate'] = min(filter(None, [entry['firstDate'], item['date']]))
            entry['lastDate'] = max(filter(None, [entry['lastDate'], item['date']]))
    merged_from = list(db.scalars(select(CandidateRecord.number).where(CandidateRecord.merged_into == number).order_by(CandidateRecord.number)))
    rows = list(db.scalars(select(CandidateHistoryRecord).where(CandidateHistoryRecord.candidate_number.in_([number, *merged_from]))
                           .order_by(CandidateHistoryRecord.at.desc(), CandidateHistoryRecord.id.desc()).limit(MAX_CHANGES)))
    titles = dict(db.execute(select(EventRecord.id, EventRecord.title).where(
        EventRecord.id.in_({row.event_id for row in rows if row.event_id} or {0}))).all())
    changes = [{**history.entry(row), 'eventTitle': titles.get(row.event_id)} for row in rows]
    dates = [item['date'] for item in timeline if item['date']]
    return {'id': payload.get('id') or card_id(number), 'company': payload.get('company', ''), 'stage': payload.get('stage', ''),
            'status': payload.get('status', 'new'), 'organization': organizations.brief(organizations.by_inn(db, payload.get('inn'))),
            'project': payload.get('project'), 'firstSeenAt': record.created_at.isoformat(), 'firstEvent': timeline[0] if timeline else None,
            'lastEventDate': max(dates) if dates else None, 'timeline': timeline, 'sources': sorted(sources.values(), key=lambda s: -s['count']),
            # Stage moves of this card only: a merged card's moves stay in `changes` but never explain the current stage.
            'stageChanges': [c for c in reversed(changes) if c['action'] == 'stage' and c['cardId'] == card_id(number)], 'changes': changes,
            'mergedInto': card_id(record.merged_into) if record.merged_into else None, 'mergedFrom': [card_id(n) for n in merged_from]}


NAME_EVENT_SCAN = 300
RELATED_EVENTS = 30


def name_events(db, key, exclude):
    """Events without an identified organisation whose company name equals the card's: offered, never linked by rules."""
    words = sorted((w for w in key.split() if len(w) >= 4), key=len, reverse=True)
    if not words:
        return []
    candidates = db.scalars(select(EventRecord).where(
        EventRecord.inn.is_(None), EventRecord.organization_id.is_(None), EventRecord.processing_status.in_(['review', 'waiting']),
        EventRecord.company_name.is_not(None), folded(EventRecord.company_name).like(escape_like(words[0])),
        EventRecord.id.not_in(exclude or [0])).order_by(EventRecord.id.desc()).limit(NAME_EVENT_SCAN))
    return [e for e in candidates if name_key(e.company_name) == key][:RELATED_EVENTS]


def related(db, candidate_id):
    """Other projects of the organisation and of related ones, same-name cards, and events worth linking."""
    number = candidate_number(candidate_id)
    record = db.get(CandidateRecord, number)
    if record is None:
        raise NotFound('Карточка не найдена.')
    active(record)
    payload = record.payload
    inn, key = payload.get('inn'), name_key(payload.get('company', ''))
    org = organizations.by_inn(db, inn)
    cards = list(db.scalars(select(CandidateRecord).where(CandidateRecord.merged_into.is_(None), CandidateRecord.number != number)
                            .order_by(CandidateRecord.number)))
    relations = organizations.related_inns(db, inn)
    projects, reasons = [], {}
    for card in cards:
        if inn and card.inn_key == inn:
            city = card.payload.get('city') or 'муниципалитет не указан'
            reasons[card.number] = f'Тот же ИНН: другой проект организации ({city})'
        elif card.inn_key and card.inn_key in relations:
            reasons[card.number] = f'{relations[card.inn_key]}: проект связанной организации'
        else:
            continue
        projects.append(card)
    name_matches, name_reasons = [], {}
    for card in cards:
        if card.number in reasons or not key or name_key(card.payload.get('company', '')) != key:
            continue
        name_matches.append(card)
        name_reasons[card.number] = ('Совпадает название, но ИНН другой — это другое юрлицо' if inn and card.inn_key and card.inn_key != inn
                                     else 'Совпадает только название: проверьте ИНН, прежде чем объединять')
    own = dict(db.execute(select(CandidateEventRecord.event_id, CandidateEventRecord.reason)
                          .where(CandidateEventRecord.candidate_number == number, CandidateEventRecord.confidence == 'manual_review')).all())
    strong = set(db.scalars(select(CandidateEventRecord.event_id).where(CandidateEventRecord.candidate_number == number,
                                                                         CandidateEventRecord.confidence != 'manual_review')))
    refused = set(db.scalars(select(CandidateEventVetoRecord.event_id).where(CandidateEventVetoRecord.candidate_number == number)))
    found = []
    if own:
        found += [(e, 'suggested', own[e.id] or 'Предложено правилами') for e in db.scalars(
            select(EventRecord).where(EventRecord.id.in_(list(own))).order_by(EventRecord.event_date.desc().nulls_last(), EventRecord.id.desc()))]
    if org is not None:
        skip = strong | refused | set(own)
        found += [(e, 'organization', 'Событие организации') for e in db.scalars(
            select(EventRecord).where(organizations.events_condition(org), EventRecord.id.not_in(skip or [0]),
                                      EventRecord.processing_status.not_in(['ignored', 'aggregated', 'context']))
            .order_by(EventRecord.event_date.desc().nulls_last(), EventRecord.id.desc()).limit(RELATED_EVENTS))]
    if key:
        found += [(e, 'name', 'Совпало только название, ИНН в событии нет: проверьте, та же ли это организация')
                  for e in name_events(db, key, list(strong | refused | {e.id for e, _, _ in found}))]
    events = [e for e, _, _ in found]
    links, types, flagged = links_for(db, [e.id for e in events]), type_index(db), listed(db, events)
    items = []
    for event, match, reason in found:
        out = event_out(event, types, links, flagged)
        elsewhere = [link.id for link in out.candidates if link.id != card_id(number) and link.confidence != 'manual_review']
        if match == 'organization' and elsewhere:
            reason = f'Событие организации, уже связано с {", ".join(elsewhere)}: при связи здесь связь правил оттуда снимается'
        items.append({'event': out, 'match': match, 'reason': reason})
    return {'organization': organizations.brief(org), 'projects': organizations.card_briefs(db, projects, reasons),
            'nameMatches': organizations.card_briefs(db, name_matches, name_reasons), 'events': items,
            # No INN yet: companies from the sources with the same name, for the analyst to pick.
            'organizationMatches': [] if inn else organizations.name_matches(db, payload.get('company', ''))}
