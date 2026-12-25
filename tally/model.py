"""The semantic model (what the data means) and the query format (what was asked)."""
from __future__ import annotations

from collections import deque
from enum import Enum
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Kind(str, Enum):
    text = "text"
    number = "number"
    date = "date"
    boolean = "boolean"


class Column(Strict):
    name: str
    kind: Kind
    role: Literal["key", "reference", "measure", "attribute", "date"] = "attribute"
    # Group spelling variants such as 'ATM', 'atm' and ' ATM ' together.
    normalize: bool = False
    values: list[str] = Field(default_factory=list)
    shared: bool = False  # whether the person lets an AI service see those values


class Table(Strict):
    name: str
    noun: str  # singular, human: "transaction"
    kind: Literal["fact", "dimension"] = "dimension"
    key: str | None = None
    label: str | None = None  # column that names a row to a human
    date: str | None = None  # when the event happened
    rows: int = 0
    synonyms: list[str] = Field(default_factory=list)
    decided: list[Literal["kind", "date"]] = Field(default_factory=list)  # settled by a person
    columns: list[Column]

    def column(self, name: str) -> Column:
        for c in self.columns:
            if c.name == name:
                return c
        raise KeyError(f"{self.name}.{name}")


class Relationship(Strict):
    """Many rows of `table` point at one row of `to_table`."""

    table: str
    column: str
    to_table: str
    to_column: str
    role: str = ""  # "home" for customers.home_branch_id
    match_rate: float = 1.0
    unmatched_rows: int = 0
    evidence: str = ""

    @property
    def id(self) -> str:
        return f"{self.table}.{self.column}"


Agg = Literal["count", "count_distinct", "sum", "avg", "min", "max"]


class Measure(Strict):
    name: str
    table: str
    agg: Agg
    column: str | None = None
    label: str
    synonyms: list[str] = Field(default_factory=list)


class Dimension(Strict):
    """A column to group or filter by. `entity` dimensions group by key, not by name,
    so two customers who share a name stay two customers."""

    name: str
    table: str
    column: str
    label: str
    entity: bool = False
    synonyms: list[str] = Field(default_factory=list)


class PathChoice(Strict):
    """When a table can be reached by several routes, which one people mean."""

    table: str
    to_table: str
    route: list[str]  # relationship ids
    confirmed: bool = False


class SemanticModel(Strict):
    name: str = "model"
    tables: list[Table]
    relationships: list[Relationship] = Field(default_factory=list)
    measures: list[Measure] = Field(default_factory=list)
    dimensions: list[Dimension] = Field(default_factory=list)
    paths: list[PathChoice] = Field(default_factory=list)

    def table(self, name: str) -> Table:
        return _find(self.tables, name, "table")

    def measure(self, name: str) -> Measure:
        return _find(self.measures, name, "measure")

    def dimension(self, name: str) -> Dimension:
        return _find(self.dimensions, name, "dimension")

    def routes(self, start: str, goal: str, max_hops: int = 6) -> list[list[Relationship]]:
        """Every many-to-one route from start to goal, shortest first.

        Only many-to-one steps are followed: each keeps exactly one output row per
        starting row, which is what makes the compiled SQL safe from double counting.
        """
        if start == goal:
            return [[]]
        found: list[list[Relationship]] = []
        queue: deque[tuple[str, list[Relationship]]] = deque([(start, [])])
        while queue:
            here, path = queue.popleft()
            if len(path) >= max_hops:
                continue
            seen = {start, *(r.to_table for r in path)}
            for rel in self.relationships:
                if rel.table != here or rel.to_table in seen:
                    continue
                step = [*path, rel]
                if rel.to_table == goal:
                    found.append(step)
                else:
                    queue.append((rel.to_table, step))
        return found

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.model_dump(mode="json"), sort_keys=False, allow_unicode=True)

    @classmethod
    def from_yaml(cls, text: str) -> SemanticModel:
        return cls.model_validate(yaml.safe_load(text))


def _find(items, name, what):
    for item in items:
        if item.name == name:
            return item
    raise UnknownName(f"There is no {what} called '{name}'.")


Grain = Literal["day", "week", "month", "quarter", "year"]
Scalar = str | int | float | bool


class GroupBy(Strict):
    """`dimension` is a dimension name, or "date" for the event date of each measure."""

    dimension: str
    grain: Grain | None = None


class Filter(Strict):
    """Date ranges are half-open: gte the first day, lt the day after the last."""

    dimension: str
    op: Literal["in", "not_in", "gt", "gte", "lt", "lte"]
    values: list[Scalar]


class Sort(Strict):
    by: str  # a measure name, or a dimension in the query
    descending: bool = True


class Having(Strict):
    """Keeps only the groups whose figure passes, such as customers with more than 3 accounts."""

    measure: str
    op: Literal["gt", "gte", "lt", "lte"]
    value: float


class Link(Strict):
    """Keeps rows whose `owner` appears (or never appears) in another table: customers without a loan."""

    owner: str  # the table whose rows are tested: "customers"
    table: str  # the table searched: "loans"
    present: bool = True
    filters: list[Filter] = Field(default_factory=list)  # which rows of `table` count


class Query(Strict):
    """Either figures (`measures`) or a list of rows (`records`)."""

    measures: list[str] = Field(default_factory=list)
    records: str | None = None  # the table whose rows to list
    columns: list[str] = Field(default_factory=list)  # for records: dimensions to show, all when empty
    group_by: list[GroupBy] = Field(default_factory=list)
    filters: list[Filter] = Field(default_factory=list)
    links: list[Link] = Field(default_factory=list)
    having: list[Having] = Field(default_factory=list)
    part: list[Filter] = Field(default_factory=list)  # which part to give as a percentage of the first measure
    share: bool = False  # each group as a percentage of the total
    change: bool = False  # growth in percent since the period before; needs a date grouping
    divide_by: str | None = None  # first measure divided by this one
    sort: Sort | None = None
    limit: int | None = Field(default=None, ge=1, le=10000)

    @model_validator(mode="after")
    def _show_the_divisor(self):
        if self.divide_by and self.divide_by not in self.measures:
            self.measures = [*self.measures, self.divide_by]
        return self

    def plain(self, **update) -> Query:
        """The same figures before any ranking, percentage or cut."""
        return self.model_copy(update=dict(sort=None, limit=None, having=[], part=[], share=False,
                                           change=False, divide_by=None) | update)


class TallyError(Exception):
    """An answer was withheld on purpose. The message is written for the person asking."""


class UnknownName(TallyError):
    pass


class Misshapen(TallyError):
    """The parts of the query don't fit together, so planning it again may help."""


class WouldDoubleCount(TallyError):
    pass


class NeedsChoice(TallyError):
    def __init__(self, message: str, choices: list[PathChoice]):
        super().__init__(message)
        self.choices = choices
