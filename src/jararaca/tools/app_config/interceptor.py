# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later

import logging
import os
from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Protocol, Sequence, Tuple, Type

from pydantic import BaseModel

from jararaca.core.providers import Token
from jararaca.microservice import (
    AppInterceptor,
    AppInterceptorWithLifecycle,
    AppTransactionContext,
    Container,
    Microservice,
)
from jararaca.tools.app_config.decorators import RequiresConfig

logger = logging.getLogger(__name__)


class ConfigParser(Protocol):

    def __call__(self, cls: Type[BaseModel]) -> BaseModel: ...


class FromEnvConfigParser(ConfigParser):

    def __call__(self, cls: Type[BaseModel]) -> BaseModel:
        return cls.model_validate({**os.environ})


class AppConfigurationInterceptor(AppInterceptor, AppInterceptorWithLifecycle):
    """Interceptor that builds and registers the application configuration models.

    On startup it instantiates every configuration model (the global ones and those
    required by controllers through ``RequiresConfig``) with the config parser and
    registers the instances in the container under their tokens.

    Example::

        AppConfigurationInterceptor(global_configs=[(DB_TOKEN, DatabaseConfig)])
    """

    def __init__(
        self,
        global_configs: Sequence[Tuple[Token[Any], Type[BaseModel]]] = [],
        config_parser: ConfigParser = FromEnvConfigParser(),
    ):
        """
        Initialize the ``AppConfigurationInterceptor``.

        Args:
            global_configs: Pairs of token and model type always registered.
            config_parser: Builds a model instance from its type; reads environment
            variables by default.
        """
        self.global_configs = global_configs
        self.config_parser = config_parser

    @asynccontextmanager
    async def intercept(
        self, app_context: AppTransactionContext
    ) -> AsyncGenerator[None, None]:
        """Per-transaction interception; does nothing."""
        yield

    def instance_basemodels(self, basemodel_type: Type[BaseModel]) -> BaseModel:
        """Build an instance of ``basemodel_type`` with the config parser."""
        return self.config_parser(basemodel_type)

    def get_configs_from_application(
        self, app: Microservice, container: Container
    ) -> Sequence[Tuple[Token[Any], Type[BaseModel]]]:
        """Return the (token, model type) pairs to register.

        Includes the global configs and the configs of controllers decorated with
        ``RequiresConfig``.
        """
        return [
            *self.global_configs,
            *[
                (config.token, config.config)
                for controller in app.controllers
                if (config := RequiresConfig.get_last(controller))
            ],
        ]

    @asynccontextmanager
    async def lifecycle(
        self,
        app: Microservice,
        container: Container,
    ) -> AsyncGenerator[None, None]:
        """Instantiate and register all configuration models on application startup.

        Raises:
            AppConfigValidationError: If any model fails to be created; all errors are
                reported together.
        """

        configs = [
            *self.global_configs,
            *self.get_configs_from_application(app, container),
        ]

        errors: list[str] = []

        for config in configs:
            token, basemodel_type = config

            try:
                basemodel_instance = self.instance_basemodels(basemodel_type)
            except Exception as e:
                errors.append(f"Error creating {basemodel_type}: {e}")
                continue

            container.register(basemodel_instance, token)

        if errors:
            raise AppConfigValidationError("\n".join(errors))

        yield

        logger.debug("finalizando")


class AppConfigValidationError(Exception):
    pass
