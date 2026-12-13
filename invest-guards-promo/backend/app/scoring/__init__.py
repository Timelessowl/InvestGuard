"""Lead scoring (P8): investment intent, evidence, stage, regional effect, urgency and barriers of a project.

Rule-based and explainable; separate from the Kontur.Focus risk zone and from the card's older factors and score."""
import logging
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from ..database import CandidateRecord
from ..llm import BudgetExceeded, LlmError
from . import explain as wording
from .config import check_types, load_config
from .engine import assess
from .store import assessment_of, card_facts, known_names, lock, refresh, refresh_cards

log = logging.getLogger(__name__)
# Cards whose automatic explanation was already tried in this process: a refusal is not retried every tick.
TRIED = set()
__all__ = ['assess', 'assessment_of', 'check_types', 'explain_card', 'explain_new', 'load_config', 'refresh', 'refresh_cards']


def explain_card(sessions, llm, candidate_id):
    """GigaChat explanation of the card's current assessment. The model is called without holding the card lock."""
    llm.ensure_available()
    with sessions() as db:
        record = lock(db, candidate_id)
        assessment = refresh(db, record)
        facts, card = card_facts(db, record)
        names = known_names(db, record, facts)
        db.commit()
    explanation = wording.explain(llm, card, facts, assessment, names)
    with sessions() as db:
        record = lock(db, candidate_id)
        current = refresh(db, record)
        record.payload = {**record.payload, 'assessment': {**current, 'explanation': explanation}}
        db.commit()
        return record.payload['assessment']


def explain_new(sessions, llm, limit=3):
    """LLM_EXPLAIN_ON_CREATE=1: explanations for new cards of the last two days, a few per tick, within the AI budget."""
    if os.environ.get('LLM_EXPLAIN_ON_CREATE', '0') != '1' or not llm.settings.configured:
        return 0
    since = datetime.now(timezone.utc) - timedelta(days=2)
    with sessions() as db:
        numbers = db.scalars(select(CandidateRecord.number).where(
            CandidateRecord.merged_into.is_(None), CandidateRecord.created_at >= since,
            CandidateRecord.payload['status'].astext == 'new', CandidateRecord.payload['assessment'].is_not(None),
            CandidateRecord.payload['assessment']['explanation'].astext.is_(None), CandidateRecord.number.not_in(TRIED or {0}))
            .order_by(CandidateRecord.number).limit(limit)).all()
    done = 0
    for number in numbers:
        TRIED.add(number)
        try:
            explain_card(sessions, llm, f'INV-{number:04d}')
            done += 1
        except BudgetExceeded:
            TRIED.discard(number)
            break
        except LlmError as error:
            log.warning('Explanation of card %s failed: %s', number, error)
    return done
