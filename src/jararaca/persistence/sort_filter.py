# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

import re
from datetime import date, datetime
from functools import reduce
from typing import Any, Literal, Tuple, TypeVar, Union
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Select
from sqlalchemy.orm.attributes import InstrumentedAttribute
from starlette.exceptions import HTTPException

from jararaca import BaseEntity

FILTER_SORT_ENTITY_ATTR_MAP = dict[
    str, InstrumentedAttribute[str | int | datetime | date | UUID | None]
]
"""Mapping from the field names accepted from clients to entity attributes."""


STRING_OPERATORS = Literal[
    "contains",
    "doesNotContain",
    "equals",
    "doesNotEqual",
    "startsWith",
    "endsWith",
    "isEmpty",
    "isNotEmpty",
    "isAnyOf",
]


DATE_DATETIME_OPERATORS = Literal[
    "is", "not", "after", "onOrAfter", "before", "onOrBefore", "isEmpty", "isNotEmpty"
]

BOOLEAN_OPERATORS = Literal["is"]

NUMBER_OPERATORS = Literal[
    "=", "!=", ">", "<", ">=", "<=", "isEmpty", "isNotEmpty", "isAnyOf"
]


class SortModel(BaseModel):
    """A sort requested by a client: the field name and the direction."""

    field: str
    direction: Literal["asc", "desc"]


class FilterModel(BaseModel):
    """
    A filter requested by a client.

    Attributes:
        field: Name of the field to filter, as registered in the allowed filters.
        operator: The comparison operator; the valid ones depend on the field type.
        value: The value (or values, for ``isAnyOf``) to compare against.
    """

    field: str
    operator: Union[
        STRING_OPERATORS, DATE_DATETIME_OPERATORS, BOOLEAN_OPERATORS, NUMBER_OPERATORS
    ]
    value: str | list[str] = ""


INHERITS_BASE_ENTITY = TypeVar("INHERITS_BASE_ENTITY", bound=BaseEntity)


class InvalidFilterError(HTTPException, ValueError):
    """
    A filter sent by the client cannot be applied: unknown field, operator not
    supported for the field type, or a value that does not parse.

    It is an ``HTTPException`` so FastAPI answers 422 instead of 500, and still a
    ``ValueError`` so existing ``except ValueError`` code keeps working.
    """

    def __init__(self, detail: str, status_code: int = 422) -> None:
        """
        Initialize the ``InvalidFilterError``.

        Args:
            detail: Message describing why the filter cannot be applied.
            status_code: HTTP status code of the response. Defaults to 422.
        """
        HTTPException.__init__(self, status_code=status_code, detail=detail)
        ValueError.__init__(self, detail)

    def __str__(self) -> str:
        return self.detail


class InvalidSortError(InvalidFilterError):
    """A sort sent by the client references a field that is not allowed."""


def _parse_uuid(raw: str, field_name: str) -> UUID:
    try:
        return UUID(raw.strip())
    except (ValueError, AttributeError, TypeError):
        raise InvalidFilterError(
            f"Invalid UUID value {raw!r} for field {field_name!r}"
        ) from None


class FilterRuleApplier:
    """
    Applies client-provided `FilterModel` rules to a SQLAlchemy `Select`.

    Only fields registered in the allowed filters can be used. Supported operators
    depend on the column Python type (str, date/datetime, bool, int and UUID).
    """

    def __init__(
        self,
        allowed_filters: FILTER_SORT_ENTITY_ATTR_MAP,
    ):
        """
        Initialize the ``FilterRuleApplier``.

        Args:
            allowed_filters: Mapping from filterable field names to entity attributes.
        """
        self.allowed_filters = allowed_filters

    def create_query_for_filter(
        self, query: Select[Tuple[INHERITS_BASE_ENTITY]], filter: FilterModel
    ) -> Select[Tuple[INHERITS_BASE_ENTITY]]:
        """
        Applies a single filter to the query.

        An empty value means no filtering (except for operators that take no value).

        Args:
            query: The query to filter.
            filter: The filter to apply.

        Returns:
            The query with the filter applied.

        Raises:
            InvalidFilterError: If the field is not allowed, or the operator or
                value is invalid for the field type.
            ValueError: If the column type is not supported (server misconfiguration).
        """
        field = self.allowed_filters.get(filter.field)
        if field is None:
            raise InvalidFilterError(f"Unsupported field: {filter.field}")
        field_type = field.property.columns[0].type.python_type

        if isinstance(field_type, type) and issubclass(field_type, UUID):
            return self._create_query_for_uuid_filter(query, field, filter)

        if not filter.value:  # Is empty string or empty list
            return query

        if field_type is str:
            match filter.operator:
                case "contains":
                    return query.filter(field.icontains(filter.value))
                case "doesNotContain":
                    return query.filter(~field.icontains(filter.value))
                case "equals":
                    return query.filter(field == filter.value)
                case "doesNotEqual":
                    return query.filter(field != filter.value)
                case "startsWith":
                    return query.filter(field.startswith(filter.value))
                case "endsWith":
                    return query.filter(field.endswith(filter.value))
                case "isEmpty":
                    return query.filter(field == "")
                case "isNotEmpty":
                    return query.filter(field != "")
                case "isAnyOf":
                    return query.filter(field.in_(filter.value))
                case _:
                    raise InvalidFilterError(
                        f"Unsupported string operator: {filter.operator}"
                    )
        elif field_type in [date, datetime]:
            match filter.operator:
                case "isEmpty":
                    return query.filter(field == None)  # noqa
                case "isNotEmpty":
                    return query.filter(field != None)  # noqa

            __value = (
                filter.value[0] if isinstance(filter.value, list) else filter.value
            )
            if not __value.strip():
                return query
            try:
                if field_type is date:
                    value = datetime.strptime(__value, "%Y-%m-%d").date()
                else:
                    value = datetime.strptime(__value, "%Y-%m-%dT%H:%M:%S.%fZ")
            except ValueError:
                raise InvalidFilterError(
                    f"Invalid {field_type.__name__} value {__value!r} "
                    f"for field {filter.field!r}"
                ) from None
            match filter.operator:
                case "is":
                    return query.filter(field == value)
                case "not":
                    return query.filter(field != value)
                case "after":
                    return query.filter(field > value)
                case "onOrAfter":
                    return query.filter(field >= value)
                case "before":
                    return query.filter(field < value)
                case "onOrBefore":
                    return query.filter(field <= value)

                case _:
                    raise InvalidFilterError(
                        f"Unsupported data/datetime operator: {filter.operator}"
                    )
        elif field_type is bool:
            __value = (
                filter.value[0] if isinstance(filter.value, list) else filter.value
            )
            match filter.operator:
                case "is":
                    if __value == "":
                        return query.filter(field.is_not(None))
                    return query.filter(field == (__value == "true"))
                case _:
                    raise InvalidFilterError(
                        f"Unsupported bool operator: {filter.operator}"
                    )
        elif field_type is int:

            if isinstance(filter.value, list):
                match filter.operator:
                    case "isAnyOf":
                        if not len(filter.value):
                            return query

                        number_values = [
                            int(v) for v in filter.value if re.match(r"^-?\d+$", v)
                        ]
                        return query.filter(field.in_(number_values))
                    case _:
                        raise InvalidFilterError(
                            f"Unsupported int operator: {filter.operator} for list"
                        )

            if not re.match(r"^-?\d+$", filter.value):
                raise InvalidFilterError(
                    f"Invalid integer value: {filter.value} for field {filter.field}"
                )

            number_value = int(filter.value)

            match filter.operator:
                case "=":
                    return query.filter(field == number_value)
                case "!=":
                    return query.filter(field != number_value)
                case ">":
                    return query.filter(field > number_value)
                case "<":
                    return query.filter(field < number_value)
                case ">=":
                    return query.filter(field >= number_value)
                case "<=":
                    return query.filter(field <= number_value)
                case "isEmpty":
                    return query.filter(field == None)  # noqa
                case "isNotEmpty":
                    return query.filter(field != None)  # noqa
                case _:
                    raise InvalidFilterError(
                        f"Unsupported int operator: {filter.operator} for single value"
                    )

        # Server-side misconfiguration (a column type registered in allowed_filters
        # that the applier does not know), so it intentionally stays a 500.
        raise ValueError(f"Unsupported field type: {field_type}")

    def _create_query_for_uuid_filter(
        self,
        query: Select[Tuple[INHERITS_BASE_ENTITY]],
        field: InstrumentedAttribute[Any],
        filter: FilterModel,
    ) -> Select[Tuple[INHERITS_BASE_ENTITY]]:
        # isEmpty / isNotEmpty do not take a value, so they are handled before the
        # "no value means no filter" shortcut.
        match filter.operator:
            case "isEmpty":
                return query.filter(field.is_(None))
            case "isNotEmpty":
                return query.filter(field.is_not(None))

        if not filter.value:  # Is empty string or empty list
            return query

        match filter.operator:
            case "isAnyOf":
                raw_values = (
                    filter.value if isinstance(filter.value, list) else [filter.value]
                )
                return query.filter(
                    field.in_([_parse_uuid(v, filter.field) for v in raw_values])
                )
            case "equals" | "is" | "doesNotEqual" | "not":
                raw = (
                    filter.value[0] if isinstance(filter.value, list) else filter.value
                )
                value = _parse_uuid(raw, filter.field)
                if filter.operator in ("equals", "is"):
                    return query.filter(field == value)
                return query.filter(field != value)
            case _:
                raise InvalidFilterError(
                    f"Unsupported uuid operator: {filter.operator}"
                )

    def create_query_for_filter_list(
        self, query: Select[Tuple[INHERITS_BASE_ENTITY]], filters: list[FilterModel]
    ) -> Select[Tuple[INHERITS_BASE_ENTITY]]:
        """
        Applies every filter of the list to the query, in order.

        Raises:
            InvalidFilterError: If any filter cannot be applied.
        """
        return reduce(lambda q, f: self.create_query_for_filter(q, f), filters, query)


class SortRuleApplier:
    """Applies client-provided `SortModel` rules to a SQLAlchemy `Select`."""

    def __init__(
        self,
        allowed_sorts: FILTER_SORT_ENTITY_ATTR_MAP,
    ):
        """
        Initialize the ``SortRuleApplier``.

        Args:
            allowed_sorts: Mapping from sortable field names to entity attributes.
        """
        self.allowed_sorts = allowed_sorts

    def create_query_for_sorting(
        self, query: Select[Tuple[INHERITS_BASE_ENTITY]], sort: SortModel
    ) -> Select[Tuple[INHERITS_BASE_ENTITY]]:
        """
        Appends an ORDER BY clause for a single sort.

        Raises:
            InvalidSortError: If the field is not in the allowed sorts.
        """
        field = self.allowed_sorts.get(sort.field)
        if field is None:
            raise InvalidSortError(f"Unsupported field: {sort.field}")
        return query.order_by(field.asc() if sort.direction == "asc" else field.desc())

    def create_query_for_sorting_list(
        self, query: Select[Tuple[INHERITS_BASE_ENTITY]], sorts: list[SortModel]
    ) -> Select[Tuple[INHERITS_BASE_ENTITY]]:
        """
        Appends ORDER BY clauses for every sort of the list, in order.

        Raises:
            InvalidSortError: If any field is not in the allowed sorts.
        """
        return reduce(lambda q, s: self.create_query_for_sorting(q, s), sorts, query)


class SortFilterRunner:
    """
    Facade combining a `FilterRuleApplier` and a `SortRuleApplier`.

    Example::

        runner = SortFilterRunner(
            allowed_filters={"name": User.name},
            allowed_sorts={"name": User.name},
        )
        query = runner.create_query_for_filter_list(select(User), filters)
        query = runner.create_query_for_sorting_list(query, sorts)
    """

    def __init__(
        self,
        allowed_filters: FILTER_SORT_ENTITY_ATTR_MAP,
        allowed_sorts: FILTER_SORT_ENTITY_ATTR_MAP,
    ):
        """
        Initialize the ``SortFilterRunner``.

        Args:
            allowed_filters: Mapping from filterable field names to entity attributes.
            allowed_sorts: Mapping from sortable field names to entity attributes.
        """
        self.allowed_filters = allowed_filters
        self.allowed_sorts = allowed_sorts
        self.filter_rule_applier = FilterRuleApplier(allowed_filters)
        self.sort_rule_applier = SortRuleApplier(allowed_sorts)

    def create_query_for_filter(
        self, query: Select[Tuple[INHERITS_BASE_ENTITY]], filter: FilterModel
    ) -> Select[Tuple[INHERITS_BASE_ENTITY]]:
        """Applies a single filter; see `FilterRuleApplier.create_query_for_filter`."""
        return self.filter_rule_applier.create_query_for_filter(query, filter)

    def create_query_for_filter_list(
        self, query: Select[Tuple[INHERITS_BASE_ENTITY]], filters: list[FilterModel]
    ) -> Select[Tuple[INHERITS_BASE_ENTITY]]:
        """Applies a list of filters; see `FilterRuleApplier`."""
        return self.filter_rule_applier.create_query_for_filter_list(query, filters)

    def create_query_for_sorting(
        self, query: Select[Tuple[INHERITS_BASE_ENTITY]], sort: SortModel
    ) -> Select[Tuple[INHERITS_BASE_ENTITY]]:
        """Applies a single sort; see `SortRuleApplier.create_query_for_sorting`."""
        return self.sort_rule_applier.create_query_for_sorting(query, sort)

    def create_query_for_sorting_list(
        self, query: Select[Tuple[INHERITS_BASE_ENTITY]], sorts: list[SortModel]
    ) -> Select[Tuple[INHERITS_BASE_ENTITY]]:
        """Applies a list of sorts; see `SortRuleApplier`."""
        return self.sort_rule_applier.create_query_for_sorting_list(query, sorts)


__all__ = [
    "SortFilterRunner",
    "FilterModel",
    "SortModel",
    "FilterRuleApplier",
    "SortRuleApplier",
    "InvalidFilterError",
    "InvalidSortError",
    "FILTER_SORT_ENTITY_ATTR_MAP",
    "INHERITS_BASE_ENTITY",
]
