# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

import inspect
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from typing import Any, Awaitable, Callable, Literal, Mapping, Protocol, TypeVar

from fastapi import APIRouter
from fastapi import Depends as DependsF
from fastapi.datastructures import DefaultPlaceholder
from fastapi.exceptions import FastAPIError
from fastapi.params import Depends

from jararaca.lifecycle import AppLifecycle
from jararaca.presentation.http_microservice import HttpMiddleware
from jararaca.presentation.websocket.decorators import WebSocketEndpoint
from jararaca.reflect.controller_inspect import (
    ControllerMemberReflect,
    inspect_controller,
)
from jararaca.reflect.decorators import FUNC_OR_TYPE_T, StackableDecorator

DECORATED_TYPE = TypeVar("DECORATED_TYPE", bound=Any)
DECORATED_FUNC = TypeVar("DECORATED_FUNC", bound=Callable[..., Any])


ControllerOptions = Mapping[str, Any]


class RouterFactory(Protocol):

    def __call__(self, lifecycle: AppLifecycle, instance: Any) -> APIRouter: ...


def _first_non_default(*values: Any) -> Any:
    """Same resolution FastAPI applies to ``Default(...)`` placeholders."""
    for value in values:
        if not isinstance(value, DefaultPlaceholder):
            return value
    return values[0]


def _router_kwargs_inheriting(
    parent: APIRouter,
    prefix: str,
    dependencies: list[Depends],
    options: Mapping[str, Any],
) -> dict[str, Any]:
    """
    Build the ``APIRouter`` kwargs for a controller router whose routes go
    straight into ``parent``, merging the parent's settings the same way
    ``parent.include_router(router)`` would. Each route is then built once,
    instead of once here and again by ``include_router``.
    """
    kwargs: dict[str, Any] = dict(options)
    kwargs["prefix"] = parent.prefix + prefix
    kwargs["dependencies"] = [*parent.dependencies, *dependencies]
    kwargs["tags"] = [*parent.tags, *(options.get("tags") or [])]
    kwargs["responses"] = {**parent.responses, **(options.get("responses") or {})}
    kwargs["callbacks"] = [*parent.callbacks, *(options.get("callbacks") or [])]
    kwargs["deprecated"] = options.get("deprecated") or parent.deprecated
    kwargs["include_in_schema"] = (
        options.get("include_in_schema", True) and parent.include_in_schema
    )
    if "default_response_class" in options:
        kwargs["default_response_class"] = _first_non_default(
            options["default_response_class"], parent.default_response_class
        )
    else:
        kwargs["default_response_class"] = parent.default_response_class
    if "generate_unique_id_function" in options:
        kwargs["generate_unique_id_function"] = _first_non_default(
            options["generate_unique_id_function"],
            parent.generate_unique_id_function,
        )
    else:
        kwargs["generate_unique_id_function"] = parent.generate_unique_id_function
    kwargs["dependency_overrides_provider"] = parent.dependency_overrides_provider
    return kwargs


class RestController(StackableDecorator):
    """
    Class decorator that turns a class into an HTTP controller.

    Methods decorated with :class:`Get`, :class:`Post`, :class:`Put`,
    :class:`Delete`, :class:`Patch` or ``WebSocketEndpoint`` become routes of a
    FastAPI router mounted under ``path``. Middlewares and dependencies declared
    with :class:`UseMiddleware` and :class:`UseDependency` are applied to the routes.

    Example::

        @RestController("/users")
        class UsersController:
            @Get("/{user_id}")
            async def get_user(self, user_id: int) -> User: ...
    """

    REST_CONTROLLER_ATTR = "__rest_controller__"

    def __init__(
        self,
        path: str = "",
        *,
        options: ControllerOptions | None = None,
        middlewares: list[type[HttpMiddleware]] = [],
        router_factory: RouterFactory | None = None,
        class_inherits_decorators: bool = True,
        methods_inherit_decorators: bool = True,
    ) -> None:
        """
        Initialize the ``RestController``.

        Args:
            path: Path prefix of every route of the controller.
            options: Extra options forwarded to the ``APIRouter`` (tags, responses...).
            middlewares: Middleware types applied to every route of the controller.
            router_factory: Custom router factory; when ``None`` the built-in one is
                installed by :meth:`post_decorated`.
            class_inherits_decorators: Whether ``UseMiddleware``/``UseDependency``
                declared on base classes also apply.
            methods_inherit_decorators: Whether route decorators of overridden methods
                in base classes are inherited.
        """
        self.path = path
        self.options = options
        self.router_factory = router_factory
        self.middlewares = middlewares
        self.class_inherits_decorators = class_inherits_decorators
        self.methods_inherit_decorators = methods_inherit_decorators

    def get_router_factory(
        self,
    ) -> RouterFactory:
        """
        Return the router factory of this controller.

        Raises:
            Exception: If the factory is not set, i.e. the decorator was not applied.
        """
        if self.router_factory is None:
            raise Exception("Router factory is not set")
        return self.router_factory

    def register_routes(
        self, lifecycle: AppLifecycle, instance: Any, target: APIRouter
    ) -> None:
        """
        Add this controller's routes to ``target`` (usually ``FastAPI.router``).

        The built-in factory builds each ``APIRoute`` already merged with the
        target's prefix, dependencies, tags, responses and defaults, so the
        routes are appended as they are. ``include_router`` would rebuild every
        route (signature and dependency analysis, response TypeAdapters) a
        second time. A custom ``router_factory`` still goes through
        ``include_router``.
        """
        factory = self.get_router_factory()
        if getattr(factory, "accepts_parent", False):
            router = factory(lifecycle, instance, parent=target)  # type: ignore[call-arg]
            for route in router.routes:
                if getattr(route, "path", None) == "":
                    raise FastAPIError(
                        "Prefix and path cannot be both empty (path operation: "
                        f"{getattr(route, 'name', 'unknown')})"
                    )
            target.routes.extend(router.routes)
        else:
            target.include_router(factory(lifecycle, instance))

    def post_decorated(self, subject: FUNC_OR_TYPE_T) -> None:
        """
        Install the router factory for the decorated class.

        The factory builds an ``APIRouter`` with the controller and method level
        middlewares and dependencies and one route per HTTP/WebSocket mapped method.

        Args:
            subject: The decorated class; anything else fails an assertion when the
                factory runs.
        """

        def router_factory(
            lifecycle: AppLifecycle,
            instance: FUNC_OR_TYPE_T,
            parent: APIRouter | None = None,
        ) -> APIRouter:
            assert inspect.isclass(
                subject
            ), "RestController can only be applied to classes"
            dependencies: list[Depends] = []

            for self_middleware_type in self.middlewares:
                middleware_instance = lifecycle.container.get_by_type(
                    self_middleware_type
                )
                dependencies.append(Depends(middleware_instance.intercept))

            class_middlewares = UseMiddleware.get_all_from_type(
                subject, self.class_inherits_decorators
            )
            for middlewares_by_hook in class_middlewares:
                middleware_instance = lifecycle.container.get_by_type(
                    middlewares_by_hook.middleware
                )
                dependencies.append(Depends(middleware_instance.intercept))

            class_dependencies = UseDependency.get_all_from_type(
                subject, self.class_inherits_decorators
            )
            for dependency in class_dependencies:
                dependencies.append(DependsF(dependency.dependency))

            if parent is None:
                router = APIRouter(
                    prefix=self.path,
                    dependencies=dependencies,
                    **(self.options or {}),
                )
            else:
                router = APIRouter(
                    **_router_kwargs_inheriting(
                        parent, self.path, dependencies, self.options or {}
                    )
                )

            controller, members = inspect_controller(subject)

            router_members = [
                (name, mapping, member)
                for name, member in members.items()
                if (
                    mapping := HttpMapping.get_bound_from_method(
                        subject,
                        name,
                        self.methods_inherit_decorators,
                        last=True,
                    )
                    or WebSocketEndpoint.get_bound_from_method(
                        subject,
                        name,
                        self.methods_inherit_decorators,
                        last=True,
                    )
                )
                is not None
            ]

            router_members.sort(key=lambda x: x[1].order)

            for name, mapping, member in router_members:
                route_dependencies: list[Depends] = []

                method_middlewares = UseMiddleware.get_all_from_method(
                    subject, name, self.methods_inherit_decorators
                )
                for middlewares_by_hook in method_middlewares:
                    middleware_instance = lifecycle.container.get_by_type(
                        middlewares_by_hook.middleware
                    )
                    route_dependencies.append(Depends(middleware_instance.intercept))

                method_dependencies = UseDependency.get_all_from_method(
                    subject,
                    name,
                    self.methods_inherit_decorators,
                )
                for dependency in method_dependencies:
                    route_dependencies.append(DependsF(dependency.dependency))

                instance_method = getattr(instance, name)
                instance_method = wraps_with_attributes(
                    instance_method,
                    controller_member_reflect=member,
                )

                if isinstance(mapping, HttpMapping):
                    try:
                        router.add_api_route(
                            methods=[mapping.method],
                            path=mapping.path,
                            endpoint=instance_method,
                            dependencies=route_dependencies,
                            **(mapping.options or {}),
                        )
                    except FastAPIError as e:
                        raise Exception(
                            f"Error while adding route {mapping.path}"
                        ) from e
                else:
                    router.add_api_websocket_route(
                        path=mapping.path,
                        endpoint=instance_method,
                        dependencies=route_dependencies,
                        **(mapping.options or {}),
                    )

            return router

        setattr(router_factory, "accepts_parent", True)
        self.router_factory = router_factory


Options = dict[str, Any]

ResponseType = Literal[
    "arraybuffer",
    "blob",
    "document",
    "json",
    "text",
    "stream",
    "formdata",
]


class HttpMapping(StackableDecorator):

    ORDER_COUNTER = 0

    def __init__(
        self,
        method: str,
        path: str = "/",
        adapter_options: Options | None = None,
        response_type: ResponseType | None = None,
    ) -> None:
        self.method = method
        self.path = path
        self.options = adapter_options
        self.response_type = response_type

        HttpMapping.ORDER_COUNTER += 1
        self.order = HttpMapping.ORDER_COUNTER

    @classmethod
    def decorator_key(cls) -> "type[HttpMapping]":
        return HttpMapping

    # def __call__(self, func: DECORATED_FUNC) -> DECORATED_FUNC:

    #     HttpMapping.register(func, self)

    #     return func

    # @staticmethod
    # def register(func: DECORATED_FUNC, mapping: "HttpMapping") -> None:

    #     setattr(func, HttpMapping.HTTP_MAPPING_ATTR, mapping)


class Post(HttpMapping):
    """
    Maps a controller method to an HTTP POST route.

    Example::

        @Post("/items/{item_id}")
        async def handler(self, item_id: int) -> Item: ...
    """

    def __init__(
        self,
        path: str = "/",
        options: Options | None = None,
        response_type: ResponseType | None = None,
    ) -> None:
        """
        Initialize the ``Post``.

        Args:
            path: Route path, relative to the controller path.
            options: Extra keyword options forwarded to the router when registering
                the route.
            response_type: Hint of the response type, used by client generators.
        """
        super().__init__("POST", path, options, response_type)


class Get(HttpMapping):
    """
    Maps a controller method to an HTTP GET route.

    Example::

        @Get("/items/{item_id}")
        async def handler(self, item_id: int) -> Item: ...
    """

    def __init__(
        self,
        path: str = "/",
        options: Options | None = None,
        response_type: ResponseType | None = None,
    ) -> None:
        """
        Initialize the ``Get``.

        Args:
            path: Route path, relative to the controller path.
            options: Extra keyword options forwarded to the router when registering
                the route.
            response_type: Hint of the response type, used by client generators.
        """
        super().__init__("GET", path, options, response_type)


class Put(HttpMapping):
    """
    Maps a controller method to an HTTP PUT route.

    Example::

        @Put("/items/{item_id}")
        async def handler(self, item_id: int) -> Item: ...
    """

    def __init__(
        self,
        path: str = "/",
        options: Options | None = None,
        response_type: ResponseType | None = None,
    ) -> None:
        """
        Initialize the ``Put``.

        Args:
            path: Route path, relative to the controller path.
            options: Extra keyword options forwarded to the router when registering
                the route.
            response_type: Hint of the response type, used by client generators.
        """
        super().__init__("PUT", path, options, response_type)


class Delete(HttpMapping):
    """
    Maps a controller method to an HTTP DELETE route.

    Example::

        @Delete("/items/{item_id}")
        async def handler(self, item_id: int) -> Item: ...
    """

    def __init__(
        self,
        path: str = "/",
        options: Options | None = None,
        response_type: ResponseType | None = None,
    ) -> None:
        """
        Initialize the ``Delete``.

        Args:
            path: Route path, relative to the controller path.
            options: Extra keyword options forwarded to the router when registering
                the route.
            response_type: Hint of the response type, used by client generators.
        """
        super().__init__("DELETE", path, options, response_type)


class Patch(HttpMapping):
    """
    Maps a controller method to an HTTP PATCH route.

    Example::

        @Patch("/items/{item_id}")
        async def handler(self, item_id: int) -> Item: ...
    """

    def __init__(
        self,
        path: str = "/",
        options: Options | None = None,
        response_type: ResponseType | None = None,
    ) -> None:
        """
        Initialize the ``Patch``.

        Args:
            path: Route path, relative to the controller path.
            options: Extra keyword options forwarded to the router when registering
                the route.
            response_type: Hint of the response type, used by client generators.
        """
        super().__init__("PATCH", path, options, response_type)


class UseMiddleware(StackableDecorator):
    """
    Decorator that applies an :class:`HttpMiddleware` to a controller class or method.

    The middleware type is resolved from the container and its ``intercept``
    method is used as a FastAPI dependency.
    """

    def __init__(self, middleware: type[HttpMiddleware]) -> None:
        """
        Initialize the ``UseMiddleware``.

        Args:
            middleware: The middleware type, resolved from the container.
        """
        self.middleware = middleware


class UseDependency(StackableDecorator):
    """
    Decorator that adds a FastAPI dependency to a controller class or method.

    Example::

        @UseDependency(require_api_key)
        @Get("/")
        async def handler(self) -> None: ...
    """

    def __init__(self, dependency: Any) -> None:
        """
        Initialize the ``UseDependency``.

        Args:
            dependency: The callable resolved with ``fastapi.Depends`` for the routes.
        """
        self.dependency = dependency


def compose_route_decorators(
    *decorators: UseMiddleware | UseDependency,
    reverse: bool = False,
) -> Callable[[DECORATED_TYPE], DECORATED_TYPE]:
    """
    Compose multiple route decorators (middlewares/dependencies) into a single decorator.

    Args:
        *decorators (UseMiddleware | UseDependency): The decorators to compose.
        reverse (bool): Whether to apply the decorators in reverse order. Warning: This may affect the order of middleware execution.

    Returns:
        Callable[[DECORATED_TYPE], DECORATED_TYPE]: A single decorator that applies all the given decorators.

    Example:
        IsWorkspaceAdmin = compose_route_decorators(
            UseMiddleware(AuthMiddleware),
            UseMiddleware(IsWorkspaceScoped),
            UseMiddleware(RequiresAdminRole),
        )
    """

    def composed_decorator(func: DECORATED_TYPE) -> DECORATED_TYPE:
        for decorator in reversed(decorators) if reverse else decorators:
            func = decorator(func)
        return func

    return composed_decorator


def wraps_with_member_data(
    controller_member: ControllerMemberReflect, func: Callable[..., Awaitable[Any]]
) -> Callable[..., Any]:
    """
    A decorator that wraps a function and preserves its metadata.
    This is useful for preserving metadata when using decorators.
    """

    @wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:

        with providing_controller_member(
            controller_member=controller_member,
        ):

            return await func(*args, **kwargs)

    return wrapper


controller_member_ctxvar = ContextVar[ControllerMemberReflect](
    "controller_member_ctxvar"
)


@contextmanager
def providing_controller_member(
    controller_member: ControllerMemberReflect,
) -> Any:
    """
    Context manager to provide the controller member metadata.
    This is used to preserve the metadata of the controller member
    when using decorators.
    """
    token = controller_member_ctxvar.set(controller_member)
    try:
        yield
    finally:
        controller_member_ctxvar.reset(token)


def use_controller_member() -> ControllerMemberReflect:
    """
    Get the current controller member metadata.
    This is used to access the metadata of the controller member
    when using decorators.
    """
    return controller_member_ctxvar.get()


def wraps_with_attributes(
    func: Callable[..., Awaitable[Any]], **attributes: Any
) -> Callable[..., Awaitable[Any]]:
    """
    A decorator that wraps a function and preserves its attributes.
    This is useful for preserving attributes when using decorators.
    """

    @wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        return await func(*args, **kwargs)

    # Copy attributes from the original function to the wrapper
    for key, value in attributes.items():
        setattr(wrapper, key, value)

    return wrapper
