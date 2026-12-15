"""Public interchange. All geometry is in one registered coordinate system, in millimetres."""

from datetime import date
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    PositiveFloat,
    PositiveInt,
    model_validator,
)
from shapely import Polygon

Key = Annotated[str, Field(min_length=1, max_length=160)]
XYZ = tuple[float, float, float]
XY = tuple[float, float]
Box = tuple[float, float, float, float, float, float]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Part(Strict):
    name: Key
    manufacturer: str = ""
    sku: str = ""
    unit: Key = "шт."
    qty: PositiveFloat = 1
    supply: Literal["purchase", "in_kit", "existing", "other"] = "purchase"
    identity: str = Field(
        default="",
        description="Unique role in the assembly, e.g. frame-1. Repeated roles are an error.",
    )
    evidence: str = ""


class Assembly(Strict):
    title: Key
    discipline: Key
    block_id: str = ""
    attributes: dict[str, str] = {}
    evidence: Key
    installation: str = ""
    parts: list[Part] = Field(min_length=1)
    dimensions_mm: tuple[PositiveFloat, PositiveFloat, PositiveFloat] | None = None


class Version(Strict):
    name: Key
    revision: PositiveInt


class Room(Strict):
    id: Key
    name: Key
    number: Key
    level: Key
    building: Key
    boundary: list[XY] = Field(
        default_factory=list,
        description="Actual perimeter. Never synthesize a room from its text insertion point.",
    )
    scope: Literal["in", "interface", "out", "unknown"] = "unknown"
    evidence: str = ""

    @model_validator(mode="after")
    def shape(self) -> Self:
        if self.boundary and (len(self.boundary) < 3 or not Polygon(self.boundary).is_valid):
            raise ValueError(f"Некорректная граница {self.id}")
        return self


class Node(Strict):
    id: Key
    kind: Literal["source", "junction", "terminal", "equipment"]
    system: Key
    point: XYZ
    room: str = ""
    required_room: str = ""
    phase: Literal["new", "existing", "reuse", "relocate", "remove"] = "new"
    confirmed: bool = False
    evidence: str = ""
    asset: str = Field(
        default="",
        description="Physical asset ID. Multiple representations use the same node, not separate purchases.",
    )
    assembly: Version | None = None
    issue_sheets: list[str] = []
    drawing_id: str = ""
    handle: str = ""
    attribute_tag: str = "ID"
    connection_limit: PositiveInt | None = None
    bbox: Box | None = None
    clearance: Box | None = None

    @model_validator(mode="after")
    def bounds(self) -> Self:
        for b in (self.bbox, self.clearance):
            if b and any(b[i] >= b[i + 3] for i in range(3)):
                raise ValueError("Габарит задают как xmin,ymin,zmin,xmax,ymax,zmax")
        return self


class Edge(Strict):
    id: Key
    start: Key
    end: Key
    system: Key
    kind: Literal["tray", "conduit", "drop", "cable"] = "tray"
    via: list[XYZ] = []
    measured_ends: tuple[XYZ, XYZ] | None = None
    width_mm: PositiveFloat | None = None
    height_mm: PositiveFloat | None = None
    headroom_mm: PositiveFloat | None = None
    hardware_mm: NonNegativeFloat | None = None
    usable_mm2: PositiveFloat | None = None
    retained_mm2: NonNegativeFloat | None = Field(
        default=None,
        description="Сечение сохраняемых кабелей вне links. Укажите 0 только после проверки.",
    )
    retained_evidence: str = ""
    max_fill_pct: Annotated[float, Field(gt=0, le=100)] | None = None
    basis: str = ""
    assembly: Version | None = None
    stock_length_mm: PositiveFloat | None = None
    phase: Literal["new", "existing", "reuse", "relocate", "remove"] = "new"


class Stock(Strict):
    manufacturer: Key
    sku: Key
    reel_m: Annotated[int, Field(strict=True, gt=0)]
    batch: str = Field(default="", description="Отдельная партия, если совместный раскрой запрещён")


class Reuse(Strict):
    asset: Key = Field(description="Уникальная физическая линия по ИД")
    port: Key = Field(description="Полный адрес прежнего порта, включая шкаф и панель")
    evidence: Key
    decision: Literal["candidate", "accepted", "rejected"] = "candidate"
    available_m: PositiveFloat = Field(
        description="Непрерывная доступная длина на том же участке, что и required_m"
    )
    measured: bool = False
    ends_verified: bool = False
    service_released: bool = False
    continuous: bool = False
    test_passed: bool | None = None
    protocol: str = ""
    tested_as: str = ""


class Link(Strict):
    id: Key
    source: Key
    target: Key
    via_edges: list[Key] = Field(min_length=1)
    source_port: str = ""
    target_port: str = ""
    cable: str = ""
    diameter_mm: PositiveFloat | None = None
    allowance_m: NonNegativeFloat = 0
    cut_extra_pct: NonNegativeFloat = 0
    stock: Stock | None = None
    reuse: Reuse | None = None
    max_length_m: PositiveFloat | None = None
    evidence: str = ""


class Obstacle(Strict):
    id: Key
    boundary: list[XY] = Field(min_length=3)
    bottom_mm: float
    top_mm: float
    evidence: Key

    @model_validator(mode="after")
    def validate_geometry(self) -> Self:
        if self.top_mm <= self.bottom_mm or not Polygon(self.boundary).is_valid:
            raise ValueError("Проверьте контур и отметки препятствия")
        return self


class Spec(Strict):
    position: Key
    name: Key
    key: str = Field(
        default="",
        description="Explicit equivalent type, used before fallback to name for unbranded rows",
    )
    sku: str = ""
    manufacturer: str = ""
    unit: Key = "шт."
    quantity: NonNegativeFloat | None = None
    asset: str = ""
    delivery: Literal["purchase", "in_kit", "existing", "other"] = "purchase"
    accounted_in: str | list[Key] = Field(
        default="",
        description="For other, exact position or list of positions of the owning rows in the combined schedule, e.g. СКС:9. Keep the printed volume reference in note.",
    )
    reference: str = ""
    note: str = ""
    quantity_text: str = ""


class SurveyMark(Strict):
    """Existing equipment observed on this plan. A zone has no inferred mounting coordinates."""

    mark: Key
    evidence: str = ""
    location: Literal["zone", "measured"] = "zone"
    count: PositiveInt = 1
    label: Key = "сущ."


class Interface(Strict):
    """One connection obligation per endpoint, shared by two discipline documents."""

    name: Key
    required_by: Key
    provided_by: Key
    required: list[Key] = Field(min_length=1)
    provided: list[Key] | None = None
    capacity: int | None = Field(default=None, ge=0)


class Sheet(Strict):
    id: Key
    kind: Literal["plan", "diagram", "detail", "schedule", "other"]
    pdf: str = ""
    page: PositiveInt | None = None
    required_text: list[str] = []
    rooms: list[Key] = []
    size_mm: tuple[PositiveFloat, PositiveFloat] | None = None
    drawing_id: str = ""
    layout: str = ""
    region_mm: tuple[float, float, float, float] | None = None
    exclude_mm: list[tuple[float, float, float, float]] = []
    legend_text: Key = "Экспликация помещений"
    existing: list[SurveyMark] = Field(
        default_factory=list,
        description="Survey marks on this plan, including grouped observations. Match labels inside region_mm, outside exclude_mm.",
    )


class Basis(Strict):
    kind: Literal[
        "standard",
        "brief",
        "manufacturer",
        "internal",
        "assumption",
        "survey",
        "architecture",
        "as_built",
        "conditions",
        "model",
    ]
    citation: Key
    revision: str = ""
    confirmed: bool = False
    as_of: date | None = None
    status_as_of: Literal["confirmed", "unknown", "conflict", "not_in_force"] = "unknown"
    status_evidence: str = ""
    applicability: str = ""
    snapshot_id: str = ""
    url: str = ""
    products: list[tuple[Key, Key]] = Field(
        default_factory=list, description="Подтверждённые пары изготовитель и артикул"
    )
    locator: str = Field(default="", description="Страницы документа и проверенные параметры")
    file: str = Field(default="", description="Локальный исходник в разрешённой папке")
    sha256: str = Field(default="", pattern=r"^([0-9a-f]{64})?$")
    clauses: dict[Key, list[Key]] = Field(
        default_factory=dict,
        description="Реестр пунктов документа и обязательных томов по каждому пункту",
    )

    @model_validator(mode="after")
    def valid_index(self) -> Self:
        if any(not names or len(set(names)) != len(names) for names in self.clauses.values()):
            raise ValueError("Для каждого пункта укажите перечень томов без повторов")
        return self


class Metric(Strict):
    kind: Literal["room_area_m2", "link_count", "node_count", "purchase_qty", "reported"]
    refs: list[Key] = Field(
        default_factory=list, description="ID помещений, линий, узлов или позиции СО"
    )
    minimum: float | None = None
    maximum: float | None = None
    value: float | None = Field(default=None, description="Только для reported, по внешнему расчёту")
    unit: Key

    @model_validator(mode="after")
    def valid_metric(self) -> Self:
        if (
            self.minimum is None
            and self.maximum is None
            or (self.minimum is not None and self.maximum is not None and self.maximum < self.minimum)
        ):
            raise ValueError("Проверьте границы критерия")
        if len(set(self.refs)) != len(self.refs):
            raise ValueError("Повтор измеряемого объекта")
        if self.kind == "reported":
            if self.refs:
                raise ValueError("Для внешнего расчёта передайте значение и единицу")
        elif self.value is not None or not self.refs:
            raise ValueError("Для измерения по модели передайте только ссылки на объекты и критерий")
        return self


class Requirement(Strict):
    id: Key
    source: Key
    clause: Key
    volume: Key
    criterion: Key
    solution: str = ""
    sheets: list[Key] = []
    evidence: str = ""
    metric: Metric | None = None
    decision: Literal["open", "verified", "not_applicable"] = "open"
    reviewed_for: str = Field(
        default="",
        description="Контрольная сумма из kit_check(section='requirements') после проверки результата",
    )


class TieIn(Strict):
    id: Key
    system: Key
    asset: Key
    network_source: Key = Field(description="Основание существующей сети, citation")
    architecture_source: Key = Field(description="Основание размещения, citation")
    room: Key
    sheet: Key
    observed: XYZ | None = None
    node: str = Field(default="", description="Узел модели в месте подключения")
    proposed: XYZ | None = Field(
        default=None, description="Для внешней модели, если узла в проекте нет"
    )
    evidence: str = ""
    unit: str = ""
    capacity: NonNegativeFloat | None = None
    occupied: NonNegativeFloat | None = None
    demand: NonNegativeFloat | None = None
    resource_not_applicable: str = ""
    compatible: bool | None = None

    @model_validator(mode="after")
    def valid(self) -> Self:
        if self.node and self.proposed is not None:
            raise ValueError("Укажите узел модели или внешнюю проектную точку")
        if self.resource_not_applicable and any(
            v is not None for v in (self.capacity, self.occupied, self.demand)
        ):
            raise ValueError("Ресурс уже задан")
        return self


class Assignment(Strict):
    id: Key
    revision: Key
    sender: Key
    recipient: Key
    function: Key
    required: list[Key] = Field(min_length=1)
    instruction: Key
    source: Key
    due: date | None = None
    status: Literal["draft", "issued", "received", "returned", "fulfilled", "checked"] = "draft"
    issued_on: date | None = None
    received_on: date | None = None
    response_to: str = Field(default="", description="Контрольная сумма полученного задания")
    provided: list[Key] | None = None
    result_sheets: list[Key] = []
    response: str = ""
    check: str = ""


class Project(Strict):
    title: Key
    coordinate_basis: Key
    basis: list[Basis] = []
    requirements: list[Requirement] = []
    tie_ins: list[TieIn] = []
    assignments: list[Assignment] = []
    tie_ins_not_applicable: Key | None = None
    architecture_not_applicable: Key | None = None
    rooms: list[Room] = []
    nodes: list[Node] = []
    obstacles: list[Obstacle] = []
    edges: list[Edge] = []
    links: list[Link] = []
    spec: list[Spec] = []
    sheets: list[Sheet] = []
    tolerance_mm: NonNegativeFloat = 1
    compare_purchase: bool = False
    network_not_applicable: Key | None = Field(
        default=None, description="Почему кабельная сеть вне предмета этой проверки"
    )
    purchase_not_applicable: Key | None = Field(
        default=None, description="Почему сверка закупки вне предмета этой проверки"
    )

    @model_validator(mode="after")
    def unique(self) -> Self:
        if self.tie_ins and (self.tie_ins_not_applicable or self.architecture_not_applicable):
            raise ValueError("Указаны существующие точки подключения")
        if self.network_not_applicable and (self.nodes or self.edges or self.links):
            raise ValueError("Нельзя исключить проверку переданной сети")
        if self.purchase_not_applicable and (
            self.spec
            or self.compare_purchase
            or any(x.assembly for x in self.nodes + self.edges)
            or any(x.stock for x in self.links)
        ):
            raise ValueError("Нельзя исключить проверку переданной поставки")
        for name in (
            "rooms",
            "nodes",
            "edges",
            "links",
            "sheets",
            "spec",
            "obstacles",
            "requirements",
            "tie_ins",
            "assignments",
        ):
            records = getattr(self, name)
            ids = [r.position if name == "spec" else r.id for r in records]
            if len(set(ids)) != len(ids):
                raise ValueError(f"Повтор идентификатора в {name}")
        return self


class Placement(Strict):
    block_id: Key
    point: XYZ
    layer: Key = "0"
    attributes: dict[str, str] = {}
    rotation_deg: float = 0
    scale: PositiveFloat | None = None
