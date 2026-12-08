"""Change history of a project card: who changed what, from what to what and why."""
from .database import CandidateHistoryRecord

TITLES = {
    'created': 'Карточка создана',
    'evidence': 'Добавлена публикация',
    'event_linked': 'Связано событие',
    'event_unlinked': 'Событие отделено',
    'stage': 'Стадия проекта',
    'status': 'Статус',
    'owner': 'Ответственный',
    'next_action': 'Следующее действие',
    'inn': 'ИНН',
    'inn_conflict': 'Другой ИНН в публикации',
    'project': 'Сведения о проекте',
    'city': 'Муниципалитет',
    'merged': 'Присоединена карточка',
    'merged_into': 'Карточка объединена',
    'split': 'Выделен отдельный проект',
    'split_from': 'Выделен из карточки',
    'possible_duplicate': 'Возможно, тот же проект',
}


def clip(value, limit=500):
    if value is None:
        return None
    value = str(value).strip()
    return value[:limit] or None


def record(db, number, action, actor='system', from_value=None, to_value=None, reason=None, event_id=None, other=None, details=None):
    db.add(CandidateHistoryRecord(candidate_number=number, actor=actor, action=action, from_value=clip(from_value),
                                  to_value=clip(to_value), reason=clip(reason, 1000), event_id=event_id, other_number=other,
                                  details=details or {}))


def card_id(number):
    return f'INV-{number:04d}' if number is not None else None


def entry(row):
    return {'id': row.id, 'cardId': card_id(row.candidate_number), 'at': row.at.isoformat(), 'actor': row.actor, 'action': row.action,
            'title': TITLES.get(row.action, row.action), 'fromValue': row.from_value, 'toValue': row.to_value, 'reason': row.reason,
            'eventId': row.event_id, 'otherId': card_id(row.other_number)}
