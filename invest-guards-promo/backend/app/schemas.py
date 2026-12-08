from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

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


SourceKind = Literal['rss', 'dzen', 'trudvsem', 'hh', 'torgi', 'egrz', 'import', 'derived']
SourceGroup = Literal['news', 'hiring', 'land', 'construction', 'infrastructure', 'regional']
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
