# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

import asyncio
import logging
import math
from datetime import UTC, date, datetime
from functools import reduce
from typing import (
    Annotated,
    Any,
    Awaitable,
    Callable,
    Generic,
    Iterable,
    Literal,
    Protocol,
    Self,
    Tuple,
    Type,
    TypeVar,
)
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import DateTime, Result, Select, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from jararaca import const
from jararaca.persistence.base import (
    IDENTIFIABLE_SCHEMA_T,
    T_BASEMODEL,
    BaseEntity,
    recursive_get_dict,
)
from jararaca.persistence.interceptors.aiosqa_interceptor import use_session
from jararaca.persistence.sort_filter import (
    FilterModel,
    FilterRuleApplier,
    SortModel,
    SortRuleApplier,
)

logger = logging.getLogger(__name__)


class Identifiable(BaseModel, Generic[IDENTIFIABLE_SCHEMA_T]):
    """Pairs a UUID `id` with a typed `data` payload."""

    id: UUID
    data: IDENTIFIABLE_SCHEMA_T

    @staticmethod
    def instance(
        id: UUID, data: IDENTIFIABLE_SCHEMA_T
    ) -> "Identifiable[IDENTIFIABLE_SCHEMA_T]":
        """Builds an `Identifiable` parametrized with the runtime class of `data`."""
        return Identifiable[data.__class__](id=id, data=data)  # type: ignore[name-defined]


def nowutc() -> datetime:
    return datetime.now(UTC)


class DatedEntity(BaseEntity):
    """
    Abstract entity with timezone-aware ``created_at`` and ``updated_at`` columns.

    Both default to the current UTC time; ``updated_at`` is refreshed on update.
    """

    __abstract__ = True

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=nowutc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=nowutc, onupdate=nowutc
    )


class IdentifiableEntity(BaseEntity):
    """Abstract entity with a UUID primary key ``id`` defaulting to ``uuid4``."""

    __abstract__ = True

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)

    @classmethod
    def from_identifiable(cls, model: Identifiable[T_BASEMODEL]) -> "Self":
        """
        Converts an Identifiable model instance to an instance of the calling class.
        This method takes an instance of a class that implements the Identifiable interface
        and uses its `id` and `data` attributes to create a new instance of the calling class.
        Args:
            model (Identifiable[T_BASEMODEL]): An instance of a class that implements the Identifiable interface.
        Returns:
            Self: A new instance of the calling class with attributes populated from the model.
        Deprecated:
            This method is deprecated and will be removed in a future release.
        """

        return cls(**{"id": model.id, **model.data.model_dump()})

    def to_identifiable(self, MODEL: Type[T_BASEMODEL]) -> Identifiable[T_BASEMODEL]:
        """
        Converts the current instance to an Identifiable object of the specified model type.
        Args:
            MODEL (Type[T_BASEMODEL]): The model type to convert the current instance to.
        Returns:
            Identifiable[T_BASEMODEL]: An Identifiable object containing the id and data of the current instance.
        Raises:
            ValidationError: If the conversion fails due to validation errors.
        Note:
            This method is **deprecated** and may be removed in future versions.

        """
        try:
            return Identifiable[MODEL].model_validate(  # type: ignore[valid-type]
                {"id": self.id, "data": recursive_get_dict(self)}
            )
        except ValidationError:
            logger.critical(
                "Error on to_identifiable for identifiable id %s of class %s table '%s'",
                self.id,
                self.__class__,
                self.__tablename__,
            )
            raise


IDENTIFIABLE_T = TypeVar("IDENTIFIABLE_T", bound=IdentifiableEntity)


class CRUDOperations(Generic[IDENTIFIABLE_T]):
    """
    Generic CRUD helpers for an `IdentifiableEntity` type.

    Operations run on the session returned by the session provider.

    Example::

        crud = CRUDOperations(User, use_session)
        await crud.create(User(name="Ada"))
        user = await crud.get(user_id)
    """

    def __init__(
        self,
        entity_type: Type[IDENTIFIABLE_T],
        session_provider: Callable[[], AsyncSession],
    ) -> None:
        """
        Initialize the ``CRUDOperations``.

        Args:
            entity_type: The entity class the operations act on.
            session_provider: Callable returning the session to use on each call.
        """
        self.entity_type = entity_type
        self.session_provider = session_provider

    @property
    def session(self) -> AsyncSession:
        """The session returned by the session provider."""
        return self.session_provider()

    async def create(self, entity: IDENTIFIABLE_T) -> None:
        """Adds the entity to the session, flushes and refreshes it."""
        self.session.add(entity)
        await self.session.flush()
        await self.session.refresh(entity)

    async def get(self, id: UUID) -> IDENTIFIABLE_T:
        """
        Fetches an entity by id.

        Raises:
            NoResultFound: If no entity has the given id.
        """
        return await self.session.get_one(self.entity_type, id)

    async def get_many(self, ids: Iterable[UUID]) -> Iterable[IDENTIFIABLE_T]:
        """Fetches the entities whose id is in `ids`; missing ids are ignored."""
        return await self.session.scalars(
            select(self.entity_type).where(self.entity_type.id.in_(ids))
        )

    async def update(self, entity: IDENTIFIABLE_T) -> None:
        """Merges the entity state into the session."""
        await self.session.merge(entity)

    async def delete(self, entity: IDENTIFIABLE_T) -> None:
        """Marks the entity for deletion in the session."""
        await self.session.delete(entity)

    async def delete_by_id(self, id: UUID) -> None:
        """Deletes the entity with the given id using a DELETE statement."""
        await self.session.execute(
            delete(self.entity_type).where(self.entity_type.id == id)
        )

    async def update_by_id(self, id: UUID, entity: IDENTIFIABLE_T) -> None:
        """Updates the row with the given id using the values in `entity.__dict__`."""
        await self.session.execute(
            update(self.entity_type)
            .where(self.entity_type.id == id)
            .values(entity.__dict__)
        )

    async def exists(self, id: UUID) -> bool:
        """Returns whether an entity with the given id exists."""
        return (
            await self.session.execute(
                select(
                    select(self.entity_type).where(self.entity_type.id == id).exists()
                )
            )
        ).scalar_one()

    async def exists_some(self, ids: Iterable[UUID]) -> bool:
        """Returns whether at least one of the given ids exists."""
        return (
            await self.session.execute(
                select(
                    select(self.entity_type)
                    .where(self.entity_type.id.in_(ids))
                    .exists()
                )
            )
        ).scalar_one()

    async def exists_all(self, ids: set[UUID]) -> bool:
        """Returns whether every one of the given ids exists."""

        return (
            await self.session.execute(
                select(func.count())
                .select_from(self.entity_type)
                .where(self.entity_type.id.in_(ids))
            )
        ).scalar_one() >= len(ids)

    async def intersects(self, ids: set[UUID]) -> set[UUID]:
        """Returns the subset of `ids` that exists in the database."""
        return set(
            (
                await self.session.execute(
                    select(self.entity_type.id).where(self.entity_type.id.in_(ids))
                )
            ).scalars()
        )

    async def difference(self, ids: set[UUID]) -> set[UUID]:
        """Returns the subset of `ids` that does not exist in the database."""
        return ids - set(
            (
                await self.session.execute(
                    select(self.entity_type.id).where(self.entity_type.id.in_(ids))
                )
            ).scalars()
        )


# region PaginatedFilter
class PaginatedFilter(BaseModel):
    """
    Base filter model for paginated queries.

    Attributes:
        page: Zero-based page index.
        page_size: Number of items per page.
        sort_models: Sorts requested by the client.
        filter_models: Filters requested by the client.
    """

    page: Annotated[int, Field(gt=-1)] = const.PAGINATION_DEFAULT_PAGE
    page_size: Annotated[int, Field(gt=0, le=const.PAGINATION_MAX_PAGE_SIZE)] = (
        const.PAGINATION_DEFAULT_PAGE_SIZE
    )
    sort_models: list[SortModel] = []
    filter_models: list[FilterModel] = []


class QueryInjector(Protocol):
    """Protocol for objects that modify a query based on a filter model."""

    def inject(self, query: Select[Tuple[Any]], filter: Any) -> Select[Tuple[Any]]:
        """Returns the query modified according to the filter."""
        ...


# endregion


QUERY_ENTITY_T = TypeVar("QUERY_ENTITY_T", bound=BaseEntity)
QUERY_FILTER_T = TypeVar("QUERY_FILTER_T", bound=PaginatedFilter)


TRANSFORM_T = TypeVar("TRANSFORM_T")
PAGINATED_T = TypeVar("PAGINATED_T", bound=Any)


PAGINATED_TRANSFORM = TypeVar("PAGINATED_TRANSFORM")


class Paginated(BaseModel, Generic[PAGINATED_T]):
    """
    A page of results with pagination metadata.

    Attributes:
        items: The items of the current page.
        total: Number of items in the current page.
        unpaginated_total: Number of items matching the query across all pages.
        total_pages: Number of pages.
    """

    items: list[PAGINATED_T]
    total: int
    unpaginated_total: int
    total_pages: int

    def transform(
        self,
        transform: Callable[[PAGINATED_T], TRANSFORM_T],
    ) -> "Paginated[TRANSFORM_T]":
        """
        Maps every item with `transform`, keeping the pagination metadata.

        Also available through the ``>>`` operator.
        """
        return Paginated[TRANSFORM_T](
            items=[transform(item) for item in self.items],
            total=self.total,
            unpaginated_total=self.unpaginated_total,
            total_pages=self.total_pages,
        )

    async def transform_async(
        self,
        transform: Callable[[PAGINATED_T], Awaitable[TRANSFORM_T]],
        gather: bool = False,
    ) -> "Paginated[TRANSFORM_T]":
        """
        Transform the items of the paginated result asynchronously.

        Args:
            transform: The transformation function.
            gather: If the items should be gathered in a single async call.
            SQL Alchemy async session queries may cannot be gathered. Use this option with caution.
        """

        items = (
            await asyncio.gather(*[transform(item) for item in self.items])
            if gather
            else [await transform(item) for item in self.items]
        )
        return Paginated[TRANSFORM_T](
            items=items,
            total=self.total,
            unpaginated_total=self.unpaginated_total,
            total_pages=self.total_pages,
        )

    def __rshift__(
        self, func: Callable[[PAGINATED_T], PAGINATED_TRANSFORM]
    ) -> "Paginated[PAGINATED_TRANSFORM]":
        return self.transform(func)

    async def __rrshift__(
        self, func: Callable[[PAGINATED_T], Awaitable[PAGINATED_TRANSFORM]]
    ) -> "Paginated[PAGINATED_TRANSFORM]":

        return await self.transform_async(func)


class QueryOperations(Generic[QUERY_FILTER_T, QUERY_ENTITY_T]):
    """
    Executes paginated, filtered and sorted queries for an entity type.

    Example::

        operations = QueryOperations[UserFilter, User](
            User,
            filters_functions=[DateOrderedQueryInjector(User)],
        )
        page = await operations.query(UserFilter(page=0, page_size=20))
    """

    def __init__(
        self,
        entity_type: Type[QUERY_ENTITY_T],
        session_provider: Callable[[], AsyncSession] = use_session,
        filters_functions: list[QueryInjector] = [],
        *,
        unique: bool = False,
        sort_rule_applier: SortRuleApplier | None = None,
        filter_rule_applier: FilterRuleApplier | None = None,
        base_statement: (
            Select[Tuple[QUERY_ENTITY_T]]
            | Callable[[Select[Tuple[QUERY_ENTITY_T]]], Select[Tuple[QUERY_ENTITY_T]]]
            | None
        ) = None,
    ) -> None:
        """
        Initialize the ``QueryOperations``.

        Args:
            entity_type: The entity class to query.
            session_provider: Callable returning the session to use. Defaults to
                `use_session`.
            filters_functions: Injectors applied to the query with the filter.
            unique: Whether to apply ``unique()`` to results (e.g. with joined
                eager loading).
            sort_rule_applier: Applier for the filter's `sort_models`, if any.
            filter_rule_applier: Applier for the filter's `filter_models`, if any.
            base_statement: Initial statement, or a function that builds it from
                ``select(entity_type)``. Defaults to ``select(entity_type)``.
        """
        self.entity_type: type[QUERY_ENTITY_T] = entity_type
        self.session_provider = session_provider
        self.filters_functions = filters_functions
        self.unique = unique
        self.sort_rule_applier = sort_rule_applier
        self.filter_rule_applier = filter_rule_applier
        self.base_statement = base_statement

    @property
    def session(self) -> AsyncSession:
        """The session returned by the session provider."""
        return self.session_provider()

    async def query(
        self,
        filter: QUERY_FILTER_T,
        *,
        interceptors: list[
            Callable[[Select[Tuple[QUERY_ENTITY_T]]], Select[Tuple[QUERY_ENTITY_T]]]
        ] = [],
        base_statement: (
            Callable[[Select[Tuple[QUERY_ENTITY_T]]], Select[Tuple[QUERY_ENTITY_T]]]
            | Select[Tuple[QUERY_ENTITY_T]]
            | None
        ) = None,
        final_listing_statement: (
            Callable[[Select[Tuple[QUERY_ENTITY_T]]], Select[Tuple[QUERY_ENTITY_T]]]
            | None
        ) = None,
        total_type: Literal["total_over", "count_subquery", "none"] = "total_over",
    ) -> "Paginated[QUERY_ENTITY_T]":
        """
        Executes a query with the provided filter and interceptors.
        Args:
            filter: The filter to apply to the query.
            interceptors: A list of functions that can modify the query before execution.
        Returns:
            Paginated[QUERY_ENTITY_T]: A paginated result containing the items and metadata.
        """

        if self.base_statement is not None:
            if callable(self.base_statement):
                initial_statement = self.base_statement(select(self.entity_type))
            else:
                initial_statement = self.base_statement
        else:
            initial_statement = select(self.entity_type)

        if base_statement is not None and callable(base_statement):
            initial_statement = base_statement(initial_statement)
        elif base_statement is not None and isinstance(base_statement, Select):
            initial_statement = base_statement

        tier_one_filtered_query = self.generate_filtered_query(
            filter, initial_statement
        )

        tier_two_filtered_query = reduce(
            lambda query, interceptor: interceptor(query),
            interceptors,
            tier_one_filtered_query,
        )

        if self.sort_rule_applier:
            tier_two_filtered_query = (
                self.sort_rule_applier.create_query_for_sorting_list(
                    tier_two_filtered_query, filter.sort_models
                )
            )

        if self.filter_rule_applier:
            tier_two_filtered_query = (
                self.filter_rule_applier.create_query_for_filter_list(
                    tier_two_filtered_query, filter.filter_models
                )
            )

        if final_listing_statement is not None:
            tier_two_filtered_query = final_listing_statement(tier_two_filtered_query)

        if total_type == "total_over":
            # Use window function for total count (single query)
            paginated_query = tier_two_filtered_query.add_columns(
                func.count().over().label("total_count")
            )
            paginated_query = paginated_query.limit(filter.page_size).offset(
                (filter.page) * filter.page_size
            )

            result = await self.session.execute(paginated_query)
            result = self.judge_unique(result)
            rows = result.all()

            if rows:
                unpaginated_total = rows[0].total_count
                result_scalars = [row[0] for row in rows]
            else:
                result_scalars = []
                unpaginated_total = 0
        else:  # total_type == "count_subquery"
            # Use separate count query (two queries)
            paginated_query = tier_two_filtered_query.limit(filter.page_size).offset(
                (filter.page) * filter.page_size
            )

            result = await self.session.execute(paginated_query)
            result = self.judge_unique(result)
            result_scalars = list(result.scalars())

            if total_type == "count_subquery":
                # Always fetch total with separate query
                tier_two_filtered_query_for_count = tier_two_filtered_query.order_by(
                    None
                )
                unpaginated_total = (
                    await self.session.execute(
                        tier_two_filtered_query_for_count.with_only_columns(
                            func.count()
                        ).select_from(self.entity_type)
                        if issubclass(self.entity_type, IdentifiableEntity)
                        else select(func.count()).select_from(
                            tier_two_filtered_query_for_count.subquery()
                        )
                    )
                ).scalar_one()
            else:
                unpaginated_total = -1

        return Paginated(
            items=result_scalars,
            total=len(result_scalars),
            unpaginated_total=unpaginated_total,
            total_pages=math.ceil(unpaginated_total / filter.page_size),
        )

    def judge_unique(
        self, result: Result[Tuple[QUERY_ENTITY_T]]
    ) -> Result[Tuple[QUERY_ENTITY_T]]:
        """Applies ``unique()`` to the result when `unique` is enabled."""
        if self.unique:
            return result.unique()
        return result

    def generate_filtered_query(
        self, filter: QUERY_FILTER_T, select_query: Select[Tuple[QUERY_ENTITY_T]]
    ) -> Select[Tuple[QUERY_ENTITY_T]]:
        """Runs every injector in `filters_functions` over the query, in order."""
        return reduce(
            lambda query, filter_function: filter_function.inject(query, filter),
            self.filters_functions,
            select_query,
        )


# DateOrderedFilter


class DateOrderedFilter(BaseModel):
    """Filter model selecting ascending or descending order by creation date."""

    order_by: Literal["asc", "desc"] = "asc"


class DateOrderedQueryInjector(QueryInjector):
    """Query injector ordering by ``created_at`` according to a `DateOrderedFilter`."""

    def __init__(self, entity_type: Type[DatedEntity]) -> None:
        """
        Initialize the ``DateOrderedQueryInjector``.

        Args:
            entity_type: The `DatedEntity` subclass whose ``created_at`` is used.
        """
        self.entity_type = entity_type

    def inject(
        self,
        query: Select[Tuple[DatedEntity]],
        filter: DateOrderedFilter,
    ) -> Select[Tuple[DatedEntity]]:
        """Orders the query by ``created_at`` in the direction of ``filter.order_by``."""
        return query.order_by(getattr(self.entity_type.created_at, filter.order_by)())


# region Criteria


# region Criteria


class StringCriteria(BaseModel):
    """
    String matching criteria: exact equality or substring containment.

    Used by `CriteriaBasedAttributeQueryInjector`. Note that `case_sensitive` is
    not read by the injector.
    """

    value: str
    is_exact: bool
    case_sensitive: bool


class DateCriteria(BaseModel):
    """Date comparison criteria with an operator (eq, gt, lt, gte, lte)."""

    value: date
    op: Literal["eq", "gt", "lt", "gte", "lte"]


class DatetimeCriteria(BaseModel):
    value: datetime
    op: Literal["eq", "gt", "lt", "gte", "lte"]


class CriteriaBasedAttributeQueryInjector(QueryInjector):
    """
    Query injector that filters entity attributes from criteria fields of a filter.

    Every filter field holding a `StringCriteria`, `DateCriteria` or
    `DatetimeCriteria` is applied to the entity attribute with the same name.
    """

    def __init__(self, entity_type: Type[BaseEntity]) -> None:
        """
        Initialize the ``CriteriaBasedAttributeQueryInjector``.

        Args:
            entity_type: The entity whose attributes are filtered.
        """
        self.entity_type = entity_type

    def inject(
        self, query: Select[Tuple[BaseEntity]], filter: Any
    ) -> Select[Tuple[BaseEntity]]:
        """
        Applies a WHERE clause for each criteria field found in the filter.

        Fields that are not criteria objects are ignored.
        """

        attrs = filter.__dict__

        for field_name, value in attrs.items():

            if isinstance(value, (DateCriteria, DatetimeCriteria)):
                value = getattr(filter, field_name)

                entity_field = getattr(self.entity_type, field_name)

                op_mapping = {
                    "eq": entity_field == value.value,
                    "gt": entity_field > value.value,
                    "lt": entity_field < value.value,
                    "gte": entity_field >= value.value,
                    "lte": entity_field <= value.value,
                }

                query = query.filter(op_mapping[value.op])
            elif isinstance(value, StringCriteria):
                value = getattr(filter, field_name)

                entity_field = getattr(self.entity_type, field_name)

                if value.is_exact:
                    query = query.filter(entity_field == value.value)
                else:
                    query = query.filter(entity_field.contains(value.value))

        return query


# endregion
