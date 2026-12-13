"""Investment intent and barriers of a project as a pure function of its facts: assess(facts, card, now, config).

No database, no AI, no Kontur.Focus: the same facts give the same assessment. Every score is 0–100 and is a
preliminary analytical estimate, not a probability; a score without data behind it is None, never a guess.

- A fact contributes weight of its type × reliability of the source × link confidence × decay 0.5^(age / half-life).
- One fact counts once: duplicates of an event (duplicate_of, the same type, day and text from another source) and
  publications of one news story in several outlets form one fact; the extra sources only add the independence bonus.
- Facts of one category add up with diminishing returns (repeat factor) and up to the category cap.
- Barriers (refusals, delays, negative expertise, explicit signs of moving to another region) are scored apart from the
  potential. No new events is never a barrier.
"""
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date

from ..common import STAGES, TZ

KNOWN_STAGES = [stage for stage in STAGES if stage != 'Неизвестно']
SPACES = ' \u00a0\u202f'
MONEY_RE = re.compile(r'(\d+(?:[' + SPACES + r']\d{3})*(?:[.,]\d+)?)\s*(трлн|млрд|млн|тыс)', re.I)
MONEY_SCALE = {'трлн': 1e12, 'млрд': 1e9, 'млн': 1e6, 'тыс': 1e3}


@dataclass(frozen=True)
class Fact:
    """One thing a source says about the project: an event, a publication or the analyst's note."""
    ref: str  # E<event id>, D<n> for a publication, M<n> for an analyst's note
    kind: str  # event | document | manual
    code: str  # event type, news_publication or manual_note
    type_title: str
    title: str
    category: str
    polarity: str  # positive | negative | neutral
    source_id: str
    source_name: str
    source_kind: str
    day: date | None = None
    stage: str | None = None
    source_category: str | None = None
    link: str = 'confirmed'  # confirmed | probable for events, text for publications and notes
    event_id: int | None = None
    url: str | None = None
    municipality: str | None = None
    value: float | None = None
    unit: str | None = None
    resource: str | None = None
    duplicate_of: int | None = None
    metrics: tuple = ()
    text: str = ''


@dataclass(frozen=True)
class CardInfo:
    company: str = ''
    city: str | None = None
    stage: str | None = None
    signal_type: str | None = None
    project_type: str | None = None
    amount: str | None = None
    inn: str | None = None
    created: date | None = None


@dataclass
class Group:
    """Facts that are one fact: the best of them speaks for the group, the others add sources."""
    facts: list = field(default_factory=list)

    @property
    def lead(self):
        return self.facts[0]

    @property
    def sources(self):
        return {f.source_id for f in self.facts}


def norm(text):
    return re.sub(r'[\W_]+', ' ', (text or '').lower().replace('ё', 'е')).strip()


def clamp(value, low=0.0, high=100.0):
    return max(low, min(high, value))


def points(value):
    return round(clamp(value)) if value is not None else None


def strength(fact, config):
    return config.source_reliability(fact.source_kind, fact.source_category) * config.linkConfidence.get(fact.link, 0.7)


def fact_day(fact, card, today):
    return fact.day or card.created or today


def decay(day, today, half_life):
    age = max(0, (today - day).days)
    return 0.5 ** (age / half_life), age


def group_events(facts, config):
    """Duplicates by duplicate_of, then the same type, day, text and value from another source."""
    groups, by_root, by_sign = [], {}, {}
    for fact in sorted(facts, key=lambda f: (f.duplicate_of is not None, f.event_id or 0)):
        root = fact.duplicate_of or fact.event_id
        sign = (fact.code, fact.day, norm(fact.title), fact.value)
        group = by_root.get(root) or by_sign.get(sign)
        if group is None:
            group = Group()
            groups.append(group)
        group.facts.append(fact)
        by_root.setdefault(root, group)
        by_sign.setdefault(sign, group)
    for group in groups:
        group.facts.sort(key=lambda f: -strength(f, config))
    return groups


def group_publications(facts, card, today, config):
    """A news story retold by several outlets within episodeDays of its first publication is one fact."""
    groups, start = [], None
    for fact in sorted(facts, key=lambda f: (fact_day(f, card, today), f.ref)):
        day = fact_day(fact, card, today)
        if start is None or (day - start).days > config.news.episodeDays:
            groups.append(Group())
            start = day
        groups[-1].facts.append(fact)
    for group in groups:
        group.facts.sort(key=lambda f: -strength(f, config))
    return groups


def weight_of(fact, config):
    if fact.kind == 'document':
        return config.news.weight
    if fact.kind == 'manual':
        return config.manual.weight
    return config.weights.get(fact.code, 0) if fact.polarity == 'positive' else 0


def potential_factors(groups, card, today, config):
    """Contribution of each positive fact: diminishing within a category, up to its cap."""
    rows = []
    for group in groups:
        fact = group.lead
        weight = weight_of(fact, config)
        if weight <= 0:
            continue
        day = fact_day(fact, card, today)
        factor, age = decay(day, today, config.half_life(fact.category))
        reliability = config.source_reliability(fact.source_kind, fact.source_category)
        confidence = config.linkConfidence.get(fact.link, 0.7)
        rows.append({'group': group, 'fact': fact, 'day': day, 'age': age, 'weight': weight, 'reliability': reliability,
                     'confidence': confidence, 'decay': factor, 'raw': weight * reliability * confidence * factor})
    factors = []
    for category in sorted({r['fact'].category for r in rows}):
        used, cap = 0.0, config.cap(category)
        for index, row in enumerate(sorted((r for r in rows if r['fact'].category == category), key=lambda r: -r['raw'])):
            repeat = config.repeatFactor ** index
            contribution = min(row['raw'] * repeat, max(0.0, cap - used))
            used += contribution
            notes = []
            if index:
                notes.append('повтор категории')
            if contribution < row['raw'] * repeat - 0.05:
                notes.append('достигнут предел категории')
            if len(row['group'].facts) > 1:
                notes.append(f'тот же факт в {len(row["group"].facts)} записях')
            factors.append(factor_row(row['fact'], row['day'], config, weight=row['weight'], reliability=row['reliability'],
                                      confidence=row['confidence'], decay=row['decay'], repeat=repeat, contribution=contribution,
                                      sources=len(row['group'].sources), note=', '.join(notes) or None))
    return factors


def factor_row(fact, day, config, **values):
    return {'ref': fact.ref, 'eventId': fact.event_id, 'url': fact.url, 'code': fact.code, 'title': fact.title[:300],
            'typeTitle': fact.type_title, 'category': fact.category, 'categoryTitle': config.category_title(fact.category),
            'date': day.isoformat() if day else None, 'source': fact.source_name,
            **{k: round(v, 3) if isinstance(v, float) else v for k, v in values.items()}}


def bonus_row(code, title, contribution, note=None):
    return {'ref': f'bonus:{code}', 'eventId': None, 'url': None, 'code': f'bonus_{code}', 'title': title, 'typeTitle': 'Бонус',
            'category': 'bonus', 'categoryTitle': 'Согласованность признаков', 'date': None, 'source': '', 'weight': None,
            'reliability': None, 'confidence': None, 'decay': None, 'repeat': None, 'contribution': round(contribution, 3),
            'sources': None, 'note': note}


def barrier_kind(fact, config):
    rule = config.barriers.types.get(fact.code)
    kind = rule.kind if rule else 'other'
    if kind == 'connection' and fact.resource in config.barriers.powerResources:
        kind = 'power'
    return kind, (rule.severity if rule else 30.0)


def quote(text, match, width=110):
    start, end = max(0, match.start() - width), min(len(text), match.end() + width)
    return ('…' if start else '') + text[start:end].strip() + ('…' if end < len(text) else '')


def barriers_of(groups, card, today, config):
    found = []
    positives = [g.lead for g in groups if g.lead.polarity == 'positive']
    for group in groups:
        fact = group.lead
        day = fact_day(fact, card, today)
        if fact.kind == 'event' and fact.polarity == 'negative':
            kind, severity = barrier_kind(fact, config)
            found.append((fact, day, kind, severity, fact.type_title, 'event', None))
        elif fact.kind in ('document', 'manual'):
            # One story retold by several outlets is one barrier: the first publication that names it speaks for the group.
            for item in group.facts:
                hit = next(((p, m) for p in config.barriers.textPatterns if (m := re.search(p.pattern, item.text, re.I))), None)
                if hit:
                    pattern, match = hit
                    found.append((item, fact_day(item, card, today), pattern.kind, pattern.severity, pattern.title, 'text',
                                  quote(item.text, match)))
                    break
    barriers = []
    for fact, day, kind, severity, title, basis, text in found:
        factor, _ = decay(day, today, config.barriers.halfLifeDays)
        effective = severity * strength(fact, config) * factor
        resolver = next((p for p in positives if p.code in config.barriers.resolvedBy.get(kind, [])
                         and fact_day(p, card, today) >= day and (not fact.resource or not p.resource or p.resource == fact.resource)), None)
        if resolver:
            effective *= config.barriers.resolvedFactor
        barriers.append({'ref': fact.ref, 'eventId': fact.event_id, 'url': fact.url, 'code': fact.code, 'title': title,
                         'detail': fact.title[:300], 'kind': kind, 'kindTitle': config.barriers.kindTitles.get(kind, kind),
                         'baseSeverity': severity, 'severity': round(effective, 1), 'date': day.isoformat(), 'source': fact.source_name,
                         'resolved': resolver is not None,
                         'resolvedBy': f'{resolver.type_title}: {resolver.title[:150]}' if resolver else None, 'basis': basis,
                         'quote': text})
    barriers.sort(key=lambda b: (b['resolved'], -b['severity']))
    return barriers


def barrier_score(barriers, config):
    if not barriers:
        return 0
    values = sorted((b['severity'] for b in barriers), reverse=True)
    return points(values[0] + config.barriers.othersShare * sum(values[1:]))


def measures_of(groups, card, config):
    rules = config.regionalEffect
    found = {}

    def note(measure, value, unit, ref, label):
        if value is None or value <= 0:
            return
        if measure not in found or value > found[measure]['value']:
            found[measure] = {'measure': measure, 'title': rules.measures[measure].title, 'value': value, 'unit': unit, 'ref': ref,
                              'label': label}

    for group in groups:
        for fact in group.facts:
            entries = [(fact.value, fact.unit)] + [(m.get('value'), m.get('unit')) for m in fact.metrics if isinstance(m, dict)]
            for value, unit in entries:
                if value is None or unit not in rules.units:
                    continue
                measure, scale = rules.units[unit]
                if measure == 'money' and fact.code not in rules.moneyTypes:
                    continue  # a land lot price or a fee is not the size of the investment
                try:
                    note(measure, float(value) * scale, unit, fact.ref, f'{fact.type_title}: {value:g} {unit}' if isinstance(value, (int, float))
                         else f'{fact.type_title}: {value} {unit}')
                except (TypeError, ValueError):
                    continue
    amount = (card.amount or '').strip()
    if amount and amount.lower() not in ('не указано', 'нет данных'):
        match = MONEY_RE.search(amount)
        if match:
            number = float(re.sub('[' + SPACES + ']', '', match.group(1)).replace(',', '.'))
            note('money', number * MONEY_SCALE[match.group(2).lower()], 'руб.', 'card', f'Инвестиции в карточке: {amount}')
    measures = []
    for item in found.values():
        reached = [p for threshold, p in rules.measures[item['measure']].thresholds if item['value'] >= threshold]
        measures.append({**item, 'value': round(item['value'], 2), 'points': max(reached) if reached else 0})
    measures.sort(key=lambda m: -m['points'])
    return measures


def regional_score(measures, config):
    if not measures:
        return None
    values = [m['points'] for m in measures]
    return points(values[0] + config.regionalEffect.othersShare * sum(values[1:]))


def stage_of(groups, card):
    stages = {g.lead.stage for g in groups if g.lead.polarity == 'positive' and g.lead.stage in KNOWN_STAGES}
    if card.stage in KNOWN_STAGES:
        stages.add(card.stage)
    return max(stages, key=KNOWN_STAGES.index) if stages else None


def facts_hash(facts):
    items = sorted((f.ref, f.code, f.day.isoformat() if f.day else '', f.link, f.municipality or '', str(f.value or '')) for f in facts)
    return hashlib.sha256(json.dumps(items, ensure_ascii=False).encode()).hexdigest()[:16]


def lead_categories(rules, groups, card, scores, measures, barriers, flags):
    codes = {f.code for g in groups for f in g.facts if f.polarity == 'positive'}
    titles = {f.code: f.type_title for g in groups for f in g.facts}
    active = [b for b in barriers if not b['resolved']]
    found = []
    for rule in rules:
        reasons = []
        hit = [c for c in rule.types if c in codes]
        if hit and not any(c in codes for c in rule.unlessTypes):
            reasons.append('события: ' + ', '.join(titles[c].lower() for c in hit[:3]))
        if card.signal_type and card.signal_type in rule.signalTypes:
            reasons.append(f'тип сигнала «{card.signal_type}»')
        project = (card.project_type or '').lower()
        if project and any(word in project for word in rule.projectWords):
            reasons.append(f'тип проекта «{card.project_type}»')
        measured = [m for m in measures if m['measure'] in rule.measures and m['points'] > 0]
        if measured:
            reasons.append(measured[0]['label'])
        kinds = [b for b in active if b['kind'] in rule.barrierKinds]
        if kinds:
            reasons.append('препятствие: ' + kinds[0]['title'].lower())
        if rule.minBarrier is not None and (scores['barriers'] or 0) >= rule.minBarrier:
            reasons.append(f'серьёзность препятствий {scores["barriers"]}')
        if rule.maxEvidence is not None and (scores['evidence'] is None or scores['evidence'] < rule.maxEvidence):
            reasons.append('мало подтверждений' if scores['evidence'] is not None else 'нет фактов для оценки')
        if rule.placeConflict and flags['placeConflict']:
            reasons.append('факты относятся к разным муниципалитетам')
        if rule.onlyProbable and flags['onlyProbable']:
            reasons.append('события связаны с проектом только вероятно')
        if reasons:
            found.append({'code': rule.code, 'title': rule.title, 'reason': '; '.join(reasons)[:300]})
    return found


def assess(facts, card, now, config):
    """Assessment of one project; facts are the card's linked events (confirmed or probable), publications and notes."""
    today = now.astimezone(TZ).date()
    events = [f for f in facts if f.kind == 'event']
    groups = group_events(events, config)
    groups += group_publications([f for f in facts if f.kind == 'document'], card, today, config)
    groups += [Group([f]) for f in facts if f.kind == 'manual']
    factors = potential_factors(groups, card, today, config)
    base = sum(f['contribution'] for f in factors)
    sources = {f.source_id for f in facts}
    categories = sorted({f['category'] for f in factors if f['contribution'] > 0})
    places = sorted({f.municipality for f in facts if f.municipality})
    flags = {'placeConflict': len(places) > 1,
             'onlyProbable': bool(events) and not any(f.link == 'confirmed' for f in events)}
    if base > 0:
        bonus = config.bonuses
        if len(sources) > 1:
            factors.append(bonus_row('sources', f'Независимых источников: {len(sources)}',
                                     min(bonus.maxSources, bonus.perExtraSource * (len(sources) - 1))))
        if len(categories) > 1:
            names = ', '.join(config.category_title(c).lower() for c in categories)
            factors.append(bonus_row('categories', f'Разные группы признаков: {names}',
                                     min(bonus.maxCategories, bonus.perExtraCategory * (len(categories) - 1))))
        if len(places) == 1 and card.city and places[0] == card.city:
            factors.append(bonus_row('place', f'Все события с местом — в муниципалитете {places[0]}', bonus.sameMunicipality))
    barriers = barriers_of(groups, card, today, config)
    measures = measures_of(groups, card, config)
    stage = stage_of(groups, card)

    evidence = None
    if facts:
        best = {}
        for fact in facts:
            best[fact.source_id] = max(best.get(fact.source_id, 0.0), min(config.evidence.maxPerSource, strength(fact, config)))
        doubt = 1.0
        for value in best.values():
            doubt *= 1 - value
        evidence = 100 * (1 - doubt) + (config.evidence.innBonus if card.inn else 0)
        evidence -= config.evidence.placeConflictPenalty if flags['placeConflict'] else 0

    urgency = None
    if facts:
        dated = [fact_day(g.lead, card, today) for g in groups if g.lead.polarity == 'positive'] or \
                [fact_day(g.lead, card, today) for g in groups]
        recency, _ = decay(max(dated), today, config.urgency.recencyHalfLifeDays)
        urgency = config.urgency.recencyPoints * recency
        urgency += config.urgency.stagePoints.get(stage, config.urgency.unknownStagePoints) if stage else config.urgency.unknownStagePoints
        urgency += config.urgency.barrierShare * barrier_score(barriers, config)

    scores = {'potential': points(sum(f['contribution'] for f in factors)) if facts else None,
              'evidence': points(evidence), 'stage': config.stageScores.get(stage) if stage else None,
              'regionalEffect': regional_score(measures, config), 'urgency': points(urgency),
              'barriers': barrier_score(barriers, config) if facts else None}
    factors.sort(key=lambda f: (f['category'] == 'bonus', -f['contribution']))
    stored = factors[:config.maxStoredFactors]
    return {
        'scores': scores,
        'stage': stage or 'Неизвестно',
        'leadCategories': lead_categories(config.leadCategories, groups, card, scores, measures, barriers, flags),
        'factors': stored,
        'factorsOmitted': len(factors) - len(stored),
        'barriers': barriers,
        'measures': measures,
        'facts': {'total': len(facts), 'unique': len(groups), 'events': len(events),
                  'documents': sum(f.kind == 'document' for f in facts), 'notes': sum(f.kind == 'manual' for f in facts),
                  'independentSources': len(sources), 'categories': categories, 'municipalities': places,
                  'placeConflict': flags['placeConflict'], 'onlyProbable': flags['onlyProbable']},
        'computedAt': now.isoformat(),
        'configVersion': config.version,
        'factsHash': facts_hash(facts),
        'explanation': None,
    }
