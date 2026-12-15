from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .common import STAGES

Status = Literal['new', 'review', 'approved', 'exported', 'rejected']
Action = Literal['Связаться с компанией', 'Запросить данные', 'Передать эксперту', 'Продолжить мониторинг']
Score = Annotated[float, Field(ge=0, le=100)]


class Location(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    precision: Literal['municipality', 'project']


class Evidence(BaseModel):
    source: str
    date: str
    excerpt: str
    highlights: list[str] = Field(default_factory=list)
    url: str | None = None
    # Optional since P1; older cards have none of these.
    kind: Literal['document', 'event', 'manual'] | None = None
    eventId: int | None = None
    eventType: str | None = None
    occurredAt: str | None = None  # ISO date


class ProjectInfo(BaseModel):
    """What tells one project of a company from another. Optional since P7, older cards have none."""
    projectType: str | None = None
    objectName: str | None = None
    addresses: list[str] = Field(default_factory=list)
    cadastralNumbers: list[str] = Field(default_factory=list)


class AssessmentScores(BaseModel):
    """Preliminary analytical estimates 0–100, not probabilities; None — no data for this estimate."""
    potential: Score | None = None
    evidence: Score | None = None
    stage: Score | None = None
    regionalEffect: Score | None = None
    urgency: Score | None = None
    barriers: Score | None = None


class AssessmentFactor(BaseModel):
    ref: str
    eventId: int | None = None
    url: str | None = None
    code: str
    title: str
    typeTitle: str = ''
    category: str
    categoryTitle: str = ''
    date: str | None = None
    source: str = ''
    weight: float | None = None
    reliability: float | None = None
    confidence: float | None = None
    decay: float | None = None
    repeat: float | None = None
    contribution: float
    sources: int | None = None
    note: str | None = None


class AssessmentBarrier(BaseModel):
    ref: str
    eventId: int | None = None
    url: str | None = None
    code: str
    title: str
    detail: str = ''
    kind: Literal['power', 'connection', 'land', 'expertise', 'admin', 'relocation', 'other']
    kindTitle: str = ''
    baseSeverity: float
    severity: float
    date: str | None = None
    source: str = ''
    resolved: bool = False
    resolvedBy: str | None = None
    basis: Literal['event', 'text'] = 'event'
    quote: str | None = None


class AssessmentMeasure(BaseModel):
    measure: Literal['money', 'jobs', 'power', 'area']
    title: str
    value: float
    unit: str | None = None
    ref: str
    label: str
    points: float


class LeadCategory(BaseModel):
    code: str
    title: str
    reason: str = ''


class AssessmentFacts(BaseModel):
    total: int = 0
    unique: int = 0
    events: int = 0
    documents: int = 0
    notes: int = 0
    independentSources: int = 0
    categories: list[str] = Field(default_factory=list)
    municipalities: list[str] = Field(default_factory=list)
    placeConflict: bool = False
    onlyProbable: bool = False


class ExplanationItem(BaseModel):
    text: str
    refs: list[str]
    eventIds: list[int] = Field(default_factory=list)
    urls: list[str] = Field(default_factory=list)


class AssessmentExplanation(BaseModel):
    """GigaChat's wording of the assessment: every statement points to the facts it rests on; the rest is dropped."""
    facts: list[ExplanationItem] = Field(default_factory=list)
    stage: str = 'Неизвестно'
    barriers: list[ExplanationItem] = Field(default_factory=list)
    ministryHelp: list[str] = Field(default_factory=list)
    dropped: list[str] = Field(default_factory=list)
    model: str = ''
    createdAt: str
    factsHash: str = ''


class Assessment(BaseModel):
    scores: AssessmentScores
    stage: str = 'Неизвестно'
    leadCategories: list[LeadCategory] = Field(default_factory=list)
    factors: list[AssessmentFactor] = Field(default_factory=list)
    factorsOmitted: int = 0
    barriers: list[AssessmentBarrier] = Field(default_factory=list)
    measures: list[AssessmentMeasure] = Field(default_factory=list)
    facts: AssessmentFacts = Field(default_factory=AssessmentFacts)
    computedAt: str
    configVersion: str
    factsHash: str = ''
    explanation: AssessmentExplanation | None = None


class Candidate(BaseModel):
    id: str
    company: str
    initials: str
    sector: str
    city: str
    location: Location | None = None
    signalType: str
    signal: str
    source: str
    sourceDate: str
    score: Score
    urgency: Literal['high', 'medium', 'low']
    urgencyLabel: str
    status: Status
    owner: str
    amount: str
    stage: str
    summary: str
    factors: dict[str, Score]
    recommendation: str
    rationale: str
    nextAction: Action = 'Связаться с компанией'
    evidence: list[Evidence]
    origin: Literal['demo', 'manual', 'ai', 'events'] = 'demo'
    inn: str | None = None
    risk: 'RiskReport | None' = None
    project: ProjectInfo | None = None
    # Lead scoring (P8): computed from the card's facts, never mixed with the old factors/score or with the Focus zone.
    assessment: Assessment | None = None


class RiskFlag(BaseModel):
    level: Literal['red', 'yellow', 'green']
    code: str
    title: str
    detail: str = ''


class RiskRating(BaseModel):
    model: str
    rating: float
    level: str


class RiskReport(BaseModel):
    verdict: Literal['red', 'yellow', 'green']
    inn: str
    company: str = ''
    status: str = ''
    flags: list[RiskFlag]
    ratings: list[RiskRating] = Field(default_factory=list)
    checkedAt: str
    source: str = 'Контур.Фокус'


class WatchlistMark(BaseModel):
    """The card's company is on the ministry list of important organisations; never stored in the card payload."""
    name: str
    section: str | None = None
    match: Literal['inn', 'name']


class CandidateView(Candidate):
    """Card as the API shows it: the stored payload plus marks computed on read."""
    watchlist: WatchlistMark | None = None
    # The analyst merged this card into another project; such cards are not listed.
    mergedInto: str | None = None


class NewSignal(BaseModel):
    model_config = ConfigDict(extra='forbid')
    company: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=160)]
    sector: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    city: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
    signal: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=4000)]
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=1000)]


class CandidatePatch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: Literal['review', 'approved', 'rejected'] | None = None
    owner: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)] | None = None
    nextAction: Action | None = None

    @model_validator(mode='after')
    def require_changes(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError('Укажите хотя бы одно изменение; пустые значения недопустимы.')
        return self


SourceKind = Literal['rss', 'dzen', 'trudvsem', 'hh', 'torgi', 'eis_rss', 'egrz', 'import', 'derived']
SourceGroup = Literal['news', 'hiring', 'land', 'construction', 'infrastructure', 'procurement', 'regional']
Connection = Literal['ready', 'not_configured', 'manual_only', 'no_access', 'error']


class SourceConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str
    name: str
    category: str
    url: str = ''
    regional: bool = True
    scheduleMinutes: int = Field(ge=5)
    enabled: bool = True
    kind: SourceKind = 'rss'
    queries: list[str] = Field(default_factory=list)
    group: SourceGroup = 'news'
    dataType: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)  # adapter parameters, never secrets
    access: str | None = None  # what access is needed when it is missing
    docsUrl: str | None = None


class RunStats(BaseModel):
    status: str
    startedAt: str
    finishedAt: str | None = None
    fetched: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    rejected: int = 0
    retries: int = 0
    error: str | None = None


class HiringStats(BaseModel):
    """Job sources and hiring analytics: loaded vacancies and the hiring signals found from them."""
    vacancies: int = 0
    activeVacancies: int = 0
    employers: int = 0
    signals: int = 0
    activeSignals: int = 0


class LandStats(BaseModel):
    """Auction sources (ГИС Торги): stored lots, open ones, by land use, winners with an INN, contracts, cancellations."""
    lots: int = 0
    open: int = 0
    industrial: int = 0
    commercial: int = 0
    residential: int = 0
    awarded: int = 0
    withInn: int = 0
    contracts: int = 0
    cancelled: int = 0


class ConstructionStats(BaseModel):
    """Expertise register sources (ЕГРЗ): objects, conclusions, positive and negative, objects with repeat expertise, housing,
    objects whose developer has an INN."""
    projects: int = 0
    conclusions: int = 0
    positive: int = 0
    negative: int = 0
    repeats: int = 0
    residential: int = 0
    withInn: int = 0


class DataSource(BaseModel):
    id: str
    name: str
    category: str
    url: str = ''
    regional: bool = True
    scheduleMinutes: int = 60
    enabled: bool = True
    # Output stays open to new kinds and groups: the seed is validated by SourceConfig.
    kind: str = 'rss'
    group: str = 'news'
    dataType: str | None = None
    access: str | None = None
    docsUrl: str | None = None
    produces: Literal['documents', 'events'] = 'documents'
    schedule: str
    documents: int = Field(ge=0)
    signals: int = Field(default=0, ge=0)
    events: int = Field(default=0, ge=0)
    eventSignals: int = Field(default=0, ge=0)
    errors7d: int = Field(default=0, ge=0)
    connection: Connection = 'ready'
    lastRunStats: RunStats | None = None
    lastCheck: dict | None = None
    hiring: HiringStats | None = None
    land: LandStats | None = None
    construction: ConstructionStats | None = None
    acceptsFiles: bool = False  # takes its data as a CSV upload too
    lastRun: str
    lastRunAt: str | None = None
    lastError: str | None = None
    # A source that is not connected is never reported as active.
    status: Literal['active', 'retry', 'not_configured', 'disabled']
    share: float = Field(ge=0, le=100)


class SourceRun(RunStats):
    id: int
    sourceId: str
    trigger: Literal['schedule', 'manual', 'assistant']


class SourceCheck(BaseModel):
    ok: bool
    message: str
    checkedAt: str
    connection: Connection


class CollectResult(BaseModel):
    source: DataSource
    added: int
    queued: bool = False


ProcessingStatus = Literal['new', 'linked', 'waiting', 'review', 'context', 'aggregated', 'ignored', 'error']


class EventTypeConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    code: Annotated[str, StringConstraints(pattern=r'^[a-z][a-z0-9_]{1,63}$')]
    title: str
    category: str
    polarity: Literal['positive', 'negative', 'neutral']
    linkPolicy: Literal['company', 'context', 'aggregate']
    stage: str | None = None
    description: str = ''


class EventType(EventTypeConfig):
    model_config = ConfigDict(extra='ignore')
    deprecated: bool = False


class EventLink(BaseModel):
    id: str
    confidence: Literal['confirmed', 'probable', 'manual_review']


class EventOut(BaseModel):
    id: int
    sourceId: str
    externalId: str | None
    type: str
    typeTitle: str
    category: str
    title: str
    companyName: str | None
    inn: str | None
    ogrn: str | None
    municipality: str | None
    address: str | None
    cadastralNumber: str | None
    latitude: float | None
    longitude: float | None
    locationPrecision: str | None
    eventDate: str | None
    status: str | None
    value: float | None
    valueUnit: str | None
    metrics: list[dict]
    url: str | None
    collectedAt: str
    updatedAt: str
    lastSeenAt: str
    processingStatus: ProcessingStatus
    processingReason: str | None
    candidates: list[EventLink]
    # INN of the event is on the ministry list of important organisations.
    watchlist: bool = False


class EventCandidateLink(EventLink):
    company: str
    linkedBy: Literal['rule', 'analyst']
    reason: str | None
    createdAt: str


class EventVersion(BaseModel):
    replacedAt: str
    contentHash: str
    status: str | None
    fields: dict
    raw: dict


class LandLot(BaseModel):
    """Lot of public auctions with its current status; winner fields only for a legal entity with an INN."""
    id: int
    sourceId: str
    noticeNumber: str
    lotNumber: int
    noticeVersion: int | None = None
    title: str
    biddingTypeCode: str | None = None
    biddingType: str | None = None
    biddingForm: str | None = None
    dealType: str
    dealTitle: str
    propertyType: str
    propertyTitle: str
    category: str | None = None
    landCategory: str | None = None
    vriCode: str | None = None
    vriText: str | None = None
    landUseClass: str
    landUseTitle: str
    # False: residential lots, kept as context and never counted as investment signals
    scored: bool = True
    municipality: str | None = None
    address: str | None = None
    cadastralNumber: str | None = None
    areaM2: float | None = None
    startPrice: float | None = None
    priceUnit: str | None = None
    leaseYears: float | None = None
    organizerName: str | None = None
    organizerInn: str | None = None
    publishedAt: str | None = None
    bidEndAt: str | None = None
    # planned date of the auction from the notice and its actual end from the protocol
    auctionAt: str | None = None
    auctionEndAt: str | None = None
    regionCode: str | None = None
    status: str
    statusTitle: str
    statusAt: str | None = None
    statusNote: str | None = None
    winnerKind: str | None = None
    winnerName: str | None = None
    winnerInn: str | None = None
    finalPrice: float | None = None
    contractNumber: str | None = None
    contractDate: str | None = None
    contractPrice: float | None = None
    url: str | None = None
    firstSeenAt: str
    updatedAt: str


class LandLotEvent(BaseModel):
    id: int
    type: str
    typeTitle: str
    stage: str
    title: str
    eventDate: str | None
    status: str | None
    companyName: str | None
    inn: str | None
    processingStatus: str
    url: str | None


class LandLotDetail(LandLot):
    events: list[LandLotEvent]


class LandLotPage(BaseModel):
    items: list[LandLot]
    total: int
    limit: int
    offset: int


class LandReferenceItem(BaseModel):
    code: str
    title: str
    scored: bool | None = None
    land: bool | None = None


class LandReference(BaseModel):
    classes: list[LandReferenceItem]
    propertyTypes: list[LandReferenceItem]
    deals: list[LandReferenceItem]
    statuses: list[LandReferenceItem]


class ConstructionProject(BaseModel):
    """Object of the expertise register: its developer and its latest conclusion. Of entrepreneurs and private persons only
    the kind is kept."""
    id: int
    sourceId: str
    objectName: str
    address: str | None = None
    municipality: str | None = None
    functionalPurpose: str | None = None
    objectClass: str
    objectClassTitle: str
    # False: housing, kept as context and never an investment signal
    scored: bool = True
    workType: str | None = None
    developerKind: str
    developerKindTitle: str
    developerName: str | None = None
    developerInn: str | None = None
    developerOgrn: str | None = None
    conclusionCount: int
    firstConclusionOn: str | None = None
    lastConclusionOn: str | None = None
    latestNumber: str | None = None
    latestResult: str | None = None
    latestResultTitle: str | None = None
    firstSeenAt: str
    updatedAt: str


class ConstructionConclusion(BaseModel):
    id: int
    number: str
    issuedOn: str | None = None
    registeredOn: str | None = None
    result: str
    resultTitle: str
    expertiseForm: str | None = None
    expertiseFormTitle: str | None = None
    expertiseObject: str | None = None
    expertiseObjectTitle: str | None = None
    objectName: str
    address: str | None = None
    municipality: str | None = None
    cadastralNumber: str | None = None
    functionalPurpose: str | None = None
    objectClass: str
    objectClassTitle: str
    workType: str | None = None
    developerKind: str
    developerName: str | None = None
    developerInn: str | None = None
    customerName: str | None = None
    customerInn: str | None = None
    expertName: str | None = None
    expertInn: str | None = None
    budgetCode: str | None = None
    technicalError: str | None = None
    isRepeat: bool = False
    url: str | None = None  # card of the conclusion on egrz.ru
    firstSeenAt: str
    updatedAt: str


class ConstructionEvent(BaseModel):
    id: int
    type: str
    typeTitle: str
    stage: str
    title: str
    eventDate: str | None
    status: str | None
    companyName: str | None
    inn: str | None
    processingStatus: str
    conclusionNumber: str | None = None


class ConstructionProjectDetail(ConstructionProject):
    conclusions: list[ConstructionConclusion]
    events: list[ConstructionEvent]
    # The register's search page: the export has no link to a conclusion, it is found there by its number.
    registryUrl: str


class ConstructionProjectPage(BaseModel):
    items: list[ConstructionProject]
    total: int
    limit: int
    offset: int


class EventDetail(EventOut):
    sourceCompanyId: str | None
    raw: dict
    duplicateOf: int | None
    links: list[EventCandidateLink]
    versions: list[EventVersion]
    # Auction lot the event belongs to (ГИС Торги), absent for other sources.
    lot: LandLot | None = None
    # Object of the expertise register (ЕГРЗ) the event belongs to.
    project: ConstructionProject | None = None


class EventPage(BaseModel):
    items: list[EventOut]
    total: int
    limit: int
    offset: int


class DocumentOut(BaseModel):
    id: int
    sourceId: str
    url: str
    title: str
    publishedAt: str | None
    collectedAt: str
    stage: Literal['new', 'skipped', 'rejected', 'signal', 'merged', 'error']
    reason: str | None
    candidateId: str | None


class LlmUsage(BaseModel):
    spentUsd: float
    todayUsd: float
    budgetUsd: float
    dailyBudgetUsd: float
    calls: int
    byPurpose: dict[str, float]
    configured: bool


class FocusUsage(BaseModel):
    configured: bool
    used: int
    limit: int


class PipelineStats(BaseModel):
    stages: dict[str, int]
    usage: LlmUsage
    focus: FocusUsage | None = None


class RiskCheckRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    inn: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r'^(\d{10}|\d{12})$')] | None = None
    force: bool = False


class ChatMessage(BaseModel):
    role: Literal['user', 'assistant']
    content: Annotated[str, StringConstraints(max_length=8000)]


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    messages: list[ChatMessage] = Field(min_length=1, max_length=40)


class ToolTrace(BaseModel):
    name: str
    arguments: dict
    summary: str


class ChatReply(BaseModel):
    reply: str
    trace: list[ToolTrace]
    changed: bool


class AnalyticsSignal(BaseModel):
    label: str
    value: float


class PilotAnalytics(BaseModel):
    confirmationRate: str
    medianReview: str
    leadTime: str
    signals: list[AnalyticsSignal]
    sourceSignals: int


class CountRow(BaseModel):
    label: str
    value: int


class LiveEvents(BaseModel):
    total: int
    last30Days: int
    linked: int
    review: int
    barriers: int


class LiveProjects(BaseModel):
    total: int
    confirmedBySeveral: int
    withBarriers: int
    assessed: int


class SourceYield(BaseModel):
    id: str
    name: str
    group: str
    events: int
    linkedEvents: int
    documents: int
    cards: int
    approvedCards: int


class LiveAnalytics(BaseModel):
    """Measured in the database; zeros for an empty one."""
    generatedAt: str
    events: LiveEvents
    companiesWithSignals: int
    projects: LiveProjects
    byMunicipality: list[CountRow]
    bySector: list[CountRow]
    byStage: list[CountRow]
    byBarrier: list[CountRow]
    byLeadCategory: list[CountRow]
    byEventCategory: list[CountRow]
    sources: list[SourceYield]


class WatchlistCard(BaseModel):
    id: str
    company: str
    status: str
    match: Literal['inn', 'name']


class WatchlistSignal(BaseModel):
    id: int
    type: str
    typeTitle: str
    title: str
    municipality: str | None
    eventDate: str | None


class WatchlistEvent(WatchlistSignal):
    sourceId: str


class WatchlistOrg(BaseModel):
    inn: str
    # Organisation in list order: one organisation may have several INNs, one row each.
    orgId: int
    name: str
    section: str | None
    listNo: str | None
    activeVacancies: int = 0
    signals: list[WatchlistSignal] = Field(default_factory=list)
    events90d: int = 0
    recentEvents: list[WatchlistEvent] = Field(default_factory=list)
    cards: list[WatchlistCard] = Field(default_factory=list)
    lastEventDate: str | None = None


class WatchlistSummary(BaseModel):
    # Organisations, not INNs: one organisation may have several INNs.
    total: int = 0
    inns: int = 0
    withVacancies: int = 0
    withSignals: int = 0
    withEvents: int = 0
    withCards: int = 0


class WatchlistImportInfo(BaseModel):
    importedAt: str
    source: Literal['file', 'upload', 'clear']
    rowsTotal: int
    rowsAccepted: int
    rowsRejected: int


class WatchlistOverview(BaseModel):
    items: list[WatchlistOrg]
    summary: WatchlistSummary
    sections: list[str]
    eventDays: int
    lastImport: WatchlistImportInfo | None = None


class RejectedRow(BaseModel):
    line: int
    reason: str


class WatchlistImportReport(BaseModel):
    rowsTotal: int
    rowsAccepted: int
    rowsRejected: int
    organisations: int
    # Line numbers and reasons only, never cell values; capped, rowsRejected holds the full count.
    rejected: list[RejectedRow]
    sections: int
    previous: int
    encoding: str
    delimiter: str
    importedAt: str


class WatchlistCleared(BaseModel):
    removed: int


CardId = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r'^INV-\d{1,18}$')]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None
InnValue = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r'^(\d{10}|\d{12})$')]
CADASTRAL_PATTERN = r'^[0-9]{2}:[0-9]{2}:[0-9]{6,7}:[0-9]+$'
Confidence = Literal['confirmed', 'probable', 'manual_review']
Actor = Literal['system', 'analyst', 'assistant']
RelationKind = Literal['group', 'parent', 'successor', 'other']


class ProjectPatch(BaseModel):
    """Analyst edits what identifies the project; an empty string clears a text field. city is a municipality from the
    regional reference (an empty string: not known)."""
    model_config = ConfigDict(extra='forbid')
    inn: InnValue | None = None
    city: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    projectType: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    objectName: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = None
    addresses: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]] | None = \
        Field(default=None, max_length=20)
    cadastralNumbers: list[Annotated[str, StringConstraints(strip_whitespace=True, pattern=CADASTRAL_PATTERN)]] | None = \
        Field(default=None, max_length=50)
    stage: Literal[tuple(STAGES)] | None = None
    reason: Reason = None

    @model_validator(mode='after')
    def require_changes(self):
        if not (self.model_fields_set - {'reason'}) or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError('Укажите хотя бы одно изменение; пустые значения недопустимы.')
        return self


class MergeRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    otherId: CardId
    reason: Reason = None


class SplitRequest(BaseModel):
    """Events and news evidence (by URL) that form another project: a new card or an existing one."""
    model_config = ConfigDict(extra='forbid')
    eventIds: list[Annotated[int, Field(ge=1)]] = Field(default_factory=list, max_length=200)
    evidenceUrls: list[Annotated[str, StringConstraints(max_length=2000)]] = Field(default_factory=list, max_length=200)
    targetId: CardId | None = None
    # Municipality of the new card; by default the only one of the moved events and news, else the original card's.
    city: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    reason: Reason = None

    @model_validator(mode='after')
    def require_items(self):
        if not self.eventIds and not self.evidenceUrls:
            raise ValueError('Выберите события или доказательства, которые относятся к другому проекту.')
        return self


class EventLinkRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    candidateId: CardId
    reason: Reason = None
    # The event's employer id or OGRN is the card's organisation: remember it as a confirmed identifier.
    sameOrganization: bool = False


class EventReviewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['ignore', 'new_card', 'relink']
    reason: Reason = None


class IdentifierRequest(BaseModel):
    """OGRN or an employer id in a source (scheme is the source id) confirmed by the analyst."""
    model_config = ConfigDict(extra='forbid')
    scheme: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r'^[a-z0-9][a-z0-9_-]{1,63}$')]
    value: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class RelationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    relatedId: Annotated[int, Field(ge=1)] | None = None
    relatedInn: InnValue | None = None
    kind: RelationKind
    note: Reason = None

    @model_validator(mode='after')
    def one_target(self):
        if (self.relatedId is None) == (self.relatedInn is None):
            raise ValueError('Укажите связанную организацию: relatedId или relatedInn.')
        return self


class HistoryEntry(BaseModel):
    id: int
    cardId: str
    at: str
    actor: Actor
    action: str
    title: str
    fromValue: str | None
    toValue: str | None
    reason: str | None
    eventId: int | None
    otherId: str | None
    eventTitle: str | None = None


class TimelineItem(BaseModel):
    date: str | None  # ISO date of the fact, None for old evidence without one
    displayDate: str
    kind: Literal['event', 'document', 'manual']
    title: str
    source: str
    url: str | None = None
    eventId: int | None = None
    eventType: str | None = None
    typeTitle: str | None = None
    confidence: Confidence | None = None
    linkedBy: Literal['rule', 'analyst'] | None = None
    municipality: str | None = None


class EvidenceSource(BaseModel):
    source: str
    count: int
    firstDate: str | None
    lastDate: str | None


class OrganizationBrief(BaseModel):
    id: int
    inn: str | None
    ogrn: str | None
    name: str


class ProjectHistory(BaseModel):
    id: str
    company: str
    stage: str
    status: Status
    organization: OrganizationBrief | None
    project: ProjectInfo | None
    firstSeenAt: str
    firstEvent: TimelineItem | None
    lastEventDate: str | None
    timeline: list[TimelineItem]
    sources: list[EvidenceSource]
    stageChanges: list[HistoryEntry]
    changes: list[HistoryEntry]
    mergedInto: str | None
    mergedFrom: list[str]


class ProjectBrief(BaseModel):
    id: str
    company: str
    city: str
    stage: str
    status: str
    inn: str | None
    projectType: str | None
    events: int
    reason: str


class RelatedEvent(BaseModel):
    event: EventOut
    match: Literal['suggested', 'organization', 'name']
    reason: str


class RelatedProjects(BaseModel):
    organization: OrganizationBrief | None
    projects: list[ProjectBrief]
    nameMatches: list[ProjectBrief]
    events: list[RelatedEvent]


class OrganizationIdentifier(BaseModel):
    scheme: str
    value: str
    verified: bool
    source: str
    note: str | None


class OrganizationRelation(BaseModel):
    id: int
    kind: RelationKind
    label: str
    organization: OrganizationBrief
    note: str | None


class OrganizationSummary(OrganizationBrief):
    projects: int
    events: int


class OrganizationDetail(OrganizationBrief):
    names: list[str]
    identifiers: list[OrganizationIdentifier]
    relations: list[OrganizationRelation]
    projects: list[ProjectBrief]
    events: int
    lastEventDate: str | None


class OrganizationPage(BaseModel):
    items: list[OrganizationSummary]
    total: int
    limit: int
    offset: int


class SplitResult(BaseModel):
    source: CandidateView
    target: CandidateView

class ImportColumnInfo(BaseModel):
    name: str
    title: str
    help: str


class ImportEventTypeInfo(BaseModel):
    code: str
    title: str
    polarity: str
    # Every group needs at least one filled column.
    requires: list[list[str]]
    recommends: list[str]
    description: str | None = None
    # Units a value of this type may use in the template.
    units: list[str] = []


class ImportSourceRef(BaseModel):
    id: str
    name: str


class ImportTemplateInfo(BaseModel):
    code: str
    title: str
    organisations: str
    resource: str | None
    resourceTitle: str | None
    units: list[str]
    requireExternalId: bool
    # events: our columns; egrz: the expertise register export uploaded as the portal gives it
    format: Literal['events', 'egrz'] = 'events'
    columns: list[ImportColumnInfo]
    eventTypes: list[ImportEventTypeInfo]
    sources: list[ImportSourceRef]
    downloadUrl: str


class ImportTemplates(BaseModel):
    templates: list[ImportTemplateInfo]
    maxBytes: int
    maxRows: int


ImportStatus = Literal['validated', 'confirmed', 'cancelled', 'failed']


class ImportBatch(BaseModel):
    id: str
    sourceId: str
    sourceName: str
    template: str
    templateTitle: str
    filename: str | None
    sizeBytes: int
    sha256: str
    encoding: str | None
    delimiter: str | None
    missingColumns: list[str]
    uploadedAt: str
    status: ImportStatus
    error: str | None
    totalRows: int
    validRows: int
    errorRows: int
    duplicateRows: int
    updateRows: int
    warningRows: int
    inserted: int
    updated: int
    unchanged: int
    confirmedAt: str | None
    cancelledAt: str | None


class ImportRow(BaseModel):
    row: int
    status: Literal['valid', 'error', 'duplicate']
    action: Literal['insert', 'update'] | None
    errors: list[str]
    warnings: list[str]
    data: dict[str, str]


class ImportBatchDetail(ImportBatch):
    # The same file was uploaded before: the earlier batch is shown instead of a new one.
    reused: bool = False
    rows: list[ImportRow]
    rowsTotal: int
    rowsFilter: str


class ImportConfirm(BaseModel):
    model_config = ConfigDict(extra='forbid')
    # The analyst states that the organisation allowed the data to be passed on and used.
    dataAllowed: bool = False


class State(BaseModel):
    candidates: list[CandidateView]
    sources: list[DataSource]
    pilotAnalytics: PilotAnalytics
    pipeline: PipelineStats


class ExportResult(BaseModel):
    csv: str
    count: int
    exportId: str


Candidate.model_rebuild()
CandidateView.model_rebuild()
