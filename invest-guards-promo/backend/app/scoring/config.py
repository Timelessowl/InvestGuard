"""Lead scoring settings: weights, half-lives, reliability of sources, barrier severities and thresholds.

Everything tunable lives in seed/scoring.json (or SCORING_CONFIG_PATH) so the analysts' decisions can calibrate it
without code changes. A broken file stops startup instead of silently scoring with defaults."""
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[2]
BarrierKind = Literal['power', 'connection', 'land', 'expertise', 'admin', 'relocation', 'other']
Points = float


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Reliability(Strict):
    byKind: dict[str, float]
    byNewsCategory: dict[str, float] = Field(default_factory=dict)
    default: float = Field(ge=0, le=1)

    @field_validator('byKind', 'byNewsCategory')
    @classmethod
    def share(cls, value):
        if any(not 0 <= v <= 1 for v in value.values()):
            raise ValueError('надёжность источника — число от 0 до 1')
        return value


class News(Strict):
    weight: Points = Field(ge=0, le=100)
    episodeDays: int = Field(ge=1, le=60)


class Manual(Strict):
    weight: Points = Field(ge=0, le=100)


class Bonuses(Strict):
    perExtraSource: Points = Field(ge=0, le=50)
    maxSources: Points = Field(ge=0, le=50)
    perExtraCategory: Points = Field(ge=0, le=50)
    maxCategories: Points = Field(ge=0, le=50)
    sameMunicipality: Points = Field(ge=0, le=50)


class BarrierType(Strict):
    severity: Points = Field(ge=0, le=100)
    kind: BarrierKind


class TextPattern(Strict):
    kind: BarrierKind
    severity: Points = Field(ge=0, le=100)
    title: str
    pattern: str

    @field_validator('pattern')
    @classmethod
    def compiles(cls, value):
        re.compile(value, re.I)
        return value


class Barriers(Strict):
    halfLifeDays: int = Field(ge=1)
    othersShare: float = Field(ge=0, le=1)
    resolvedFactor: float = Field(ge=0, le=1)
    kindTitles: dict[BarrierKind, str]
    types: dict[str, BarrierType]
    powerResources: list[str] = Field(default_factory=list)
    resolvedBy: dict[BarrierKind, list[str]] = Field(default_factory=dict)
    textPatterns: list[TextPattern] = Field(default_factory=list)


class Urgency(Strict):
    recencyPoints: Points = Field(ge=0, le=100)
    recencyHalfLifeDays: int = Field(ge=1)
    barrierShare: float = Field(ge=0, le=1)
    stagePoints: dict[str, Points]
    unknownStagePoints: Points = Field(ge=0, le=100)


class Evidence(Strict):
    maxPerSource: float = Field(gt=0, le=1)
    innBonus: Points = Field(ge=0, le=50)
    placeConflictPenalty: Points = Field(ge=0, le=100)


class Measure(Strict):
    title: str
    thresholds: list[tuple[float, Points]] = Field(min_length=1)

    @field_validator('thresholds')
    @classmethod
    def ascending(cls, value):
        if [t for t, _ in value] != sorted(t for t, _ in value):
            raise ValueError('пороги должны идти по возрастанию')
        return value


class RegionalEffect(Strict):
    othersShare: float = Field(ge=0, le=1)
    measures: dict[Literal['money', 'jobs', 'power', 'area'], Measure]
    units: dict[str, tuple[Literal['money', 'jobs', 'power', 'area'], float]]
    moneyTypes: list[str] = Field(default_factory=list)


class LeadCategoryRule(Strict):
    code: str
    title: str
    types: list[str] = Field(default_factory=list)
    unlessTypes: list[str] = Field(default_factory=list)
    signalTypes: list[str] = Field(default_factory=list)
    projectWords: list[str] = Field(default_factory=list)
    measures: list[str] = Field(default_factory=list)
    barrierKinds: list[BarrierKind] = Field(default_factory=list)
    minBarrier: Points | None = None
    maxEvidence: Points | None = None
    placeConflict: bool = False  # facts of the card point to different municipalities
    onlyProbable: bool = False  # no event is linked to the card as a confirmed match


class ScoringConfig(Strict):
    version: str = Field(min_length=1)
    note: str = ''
    categoryTitles: dict[str, str]
    halfLifeDays: dict[str, int]
    categoryCaps: dict[str, Points]
    repeatFactor: float = Field(ge=0, le=1)
    linkConfidence: dict[Literal['confirmed', 'probable', 'text'], float]
    reliability: Reliability
    weights: dict[str, Points]
    news: News
    manual: Manual
    bonuses: Bonuses
    barriers: Barriers
    stageScores: dict[str, Points]
    urgency: Urgency
    evidence: Evidence
    regionalEffect: RegionalEffect
    leadCategories: list[LeadCategoryRule] = Field(min_length=1)
    maxStoredFactors: int = Field(ge=10, le=500)

    @model_validator(mode='after')
    def consistent(self):
        if any(not 0 <= w <= 100 for w in self.weights.values()):
            raise ValueError('вес типа события — баллы от 0 до 100')
        if any(days < 1 for days in self.halfLifeDays.values()):
            raise ValueError('период полураспада — не меньше 1 дня')
        codes = [rule.code for rule in self.leadCategories]
        if len(codes) != len(set(codes)):
            raise ValueError('коды категорий лида повторяются')
        return self

    def half_life(self, category):
        return self.halfLifeDays.get(category) or self.halfLifeDays.get('other') or 180

    def cap(self, category):
        return self.categoryCaps.get(category, self.categoryCaps.get('other', 10))

    def source_reliability(self, kind, category=None):
        if kind in ('rss', 'dzen') and category in self.reliability.byNewsCategory:
            return self.reliability.byNewsCategory[category]
        return self.reliability.byKind.get(kind, self.reliability.default)

    def category_title(self, category):
        return self.categoryTitles.get(category, category)


def config_path():
    return Path(os.environ.get('SCORING_CONFIG_PATH') or ROOT / 'seed/scoring.json')


@lru_cache(maxsize=4)
def _load(path, mtime):
    try:
        return ScoringConfig.model_validate(json.loads(Path(path).read_text()))
    except (OSError, ValueError) as error:
        raise ValueError(f'scoring.json: {error}') from error


def load_config():
    path = config_path()
    return _load(str(path), path.stat().st_mtime if path.exists() else 0)


def check_types(config, known):
    """Weights and barriers may only name event types that exist: a typo would silently score nothing."""
    named = set(config.weights) | set(config.barriers.types) | {t for rule in config.leadCategories for t in rule.types + rule.unlessTypes}
    named |= {t for types in config.barriers.resolvedBy.values() for t in types} | set(config.regionalEffect.moneyTypes)
    unknown = sorted(named - set(known))
    if unknown:
        raise ValueError(f'scoring.json: неизвестные типы событий {", ".join(unknown)}')
