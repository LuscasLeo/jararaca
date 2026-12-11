# SPDX-FileCopyrightText: 2025 Lucas S
#
# SPDX-License-Identifier: GPL-3.0-or-later
import logging
import typing
from contextlib import contextmanager
from typing import Any, Generator, Literal

from jararaca.messagebus.implicit_headers import ImplicitHeaders, use_implicit_headers
from jararaca.observability.decorators import (
    AttributeMap,
    AttributeValue,
    TracingContextProvider,
    TracingSpan,
    TracingSpanContext,
    get_tracing_ctx_provider,
)

try:
    from jararaca.observability.providers.otel import (
        PublishMode,
        trace_message_publish,
        use_flow_id,
        use_message_bus_metrics,
    )
except ImportError:
    use_message_bus_metrics = lambda: None
    use_flow_id = lambda: None

    PublishMode = Literal["immediate", "delayed"]  # type: ignore[misc]

    @contextmanager
    def trace_message_publish(
        *args: Any,
        **kwargs: Any,
    ) -> Generator[ImplicitHeaders, None, None]:
        yield dict(use_implicit_headers())


@contextmanager
def start_span(
    name: str,
    attributes: AttributeMap | None = None,
) -> Generator[None, Any, None]:
    """Open a span named ``name`` for the duration of the ``with`` block.

    Does nothing when tracing is not active.

    Args:
        name: Name of the span.
        attributes: Attributes set on the span when it starts.
    """
    if trace_context_provider := get_tracing_ctx_provider():
        with trace_context_provider.start_span_context(
            trace_name=name, context_attributes=attributes
        ):
            yield
    else:
        yield


def spawn_trace(
    name: str,
    attributes: AttributeMap | None = None,
) -> typing.ContextManager[None]:
    """Deprecated alias of ``start_span``. Logs a warning and delegates to it."""
    logging.warning(
        "spawn_trace is deprecated, use start_span as context manager instead."
    )
    return start_span(name=name, attributes=attributes)


def add_event(
    name: str,
    attributes: AttributeMap | None = None,
) -> None:
    """Add an event to the current span. Does nothing when tracing is not active.

    Args:
        name: Name of the event.
        attributes: Attributes attached to the event.
    """

    if trace_context_provider := get_tracing_ctx_provider():
        trace_context_provider.add_event(
            event_name=name,
            event_attributes=attributes,
        )


def set_span_status(status_code: Literal["OK", "ERROR", "UNSET"]) -> None:
    """Set the status of the current span. Does nothing when tracing is off."""

    if trace_context_provider := get_tracing_ctx_provider():
        trace_context_provider.set_span_status(status_code=status_code)


def record_exception(
    exception: Exception,
    attributes: AttributeMap | None = None,
    escaped: bool = False,
) -> None:
    """Record an exception on the current span. Does nothing when tracing is off.

    Args:
        exception: The exception to record.
        attributes: Extra attributes attached to the exception event.
        escaped: Whether the exception escaped the span scope.
    """

    if trace_context_provider := get_tracing_ctx_provider():
        trace_context_provider.record_exception(
            exception=exception,
            attributes=attributes,
            escaped=escaped,
        )


def set_span_attribute(
    key: str,
    value: AttributeValue,
) -> None:
    """Set an attribute on the current (innermost) span.

    Does nothing when tracing is not active. See ``set_root_span_attribute`` to
    write to the root span instead.
    """

    if trace_context_provider := get_tracing_ctx_provider():
        trace_context_provider.set_span_attribute(
            key=key,
            value=value,
        )


def set_root_span_attribute(
    key: str,
    value: AttributeValue,
) -> None:
    """
    Set an attribute on the root span of the current transaction.

    The root span is the one a trace is listed and filtered by, so this is where
    identifiers worth searching on belong (tenant, customer, external id, outcome).
    :func:`set_span_attribute` writes to the innermost span instead, which is only
    visible once the trace is already open.

    Works from any depth: the root span stays open for the whole transaction, so nested
    code can still enrich it after it stopped being the current span. Does nothing when
    tracing is not active.

    ```python
    set_root_span_attribute("simulation.id", str(simulation.id))
    ```
    """
    if trace_context_provider := get_tracing_ctx_provider():
        trace_context_provider.set_root_span_attribute(key=key, value=value)


def set_root_span_attributes(attributes: AttributeMap) -> None:
    """Set several attributes on the root span at once."""
    if trace_context_provider := get_tracing_ctx_provider():
        for key, value in attributes.items():
            trace_context_provider.set_root_span_attribute(key=key, value=value)


def get_root_span() -> TracingSpan | None:
    """
    Get the root span of the current transaction, or None when tracing is not active.

    Prefer :func:`set_root_span_attribute` for the common case; this is the escape hatch
    for provider specific work.
    """
    if trace_context_provider := get_tracing_ctx_provider():
        return trace_context_provider.get_root_span()
    return None


def get_tracing_provider() -> TracingContextProvider | None:
    """Return the active tracing provider, or None when tracing is not active."""
    return get_tracing_ctx_provider()


@contextmanager
def start_message_publish_span(
    *,
    topic: str,
    destination: str | None = None,
    routing_key: str | None = None,
    message_name: str | None = None,
    message_module: str | None = None,
    message_type: str | None = None,
    message_category: str | None = None,
    message_id: str | None = None,
    mode: Literal["immediate", "delayed"] = "immediate",
    dispatch_time: int | None = None,
) -> Generator[ImplicitHeaders, None, None]:
    """
    Record the handoff of a message to the broker as a PRODUCER span, yielding the
    headers that must be attached to the outgoing message.

    Those headers carry the trace context of the publish span itself, so consumers link
    back to the moment the broker actually received the message instead of to whatever
    span was active when the message was staged.

    ```python
    with start_message_publish_span(topic=message.MESSAGE_TOPIC) as headers:
        await exchange.publish(aio_pika.Message(body=body, headers={**headers}), ...)
    ```

    Yields the inherited implicit headers unchanged when tracing is not active.
    """
    with trace_message_publish(
        topic=topic,
        destination=destination,
        routing_key=routing_key,
        message_name=message_name,
        message_module=message_module,
        message_type=message_type,
        message_category=message_category,
        message_id=message_id,
        mode=mode,
        dispatch_time=dispatch_time,
    ) as headers:
        yield headers


def get_flow_id() -> str | None:
    """
    Get the id shared by every trace belonging to the current logical flow.

    When the message bus boundary is crossed with the "link" policy the arc is split
    into several traces; this id is what stitches them back together. Use it to
    correlate application level records (tickets, jobs, external ids) with the whole
    arc, or to query it in Grafana with ``{ .flow.id = "<id>" }``.

    Returns None when tracing is not active.
    """
    return use_flow_id()


def get_current_span_context() -> TracingSpanContext | None:
    """Return the context of the current span, or None when tracing is off."""

    if trace_context_provider := get_tracing_ctx_provider():
        return trace_context_provider.get_current_span_context()
    return None


def get_current_span() -> TracingSpan | None:
    """Return the current span, or None when tracing is not active."""

    if trace_context_provider := get_tracing_ctx_provider():
        return trace_context_provider.get_current_span()
    return None


def add_span_link(span_context: TracingSpanContext) -> None:
    """Link the current span to another span. Does nothing when tracing is off.

    Args:
        span_context: Context of the span to link to.
    """

    if trace_context_provider := get_tracing_ctx_provider():
        trace_context_provider.add_link(span_context=span_context)


def record_message_inflight(
    topic: str,
    queue_name: str,
    message_type: str,
    message_category: str,
    delta: int,
) -> None:
    """
    Adjust the in-flight message counter by delta (+1 when processing starts, -1 when done).

    Args:
        topic: The message topic derived from the message type (MESSAGE_TOPIC)
        queue_name: The broker queue name the message was consumed from
        message_type: The message type (task/event)
        message_category: The message category
        delta: +1 to increment, -1 to decrement
    """
    try:
        if metrics := use_message_bus_metrics():
            metrics.messages_inflight_counter.add(
                delta,
                {
                    "topic": topic,
                    "queue_name": queue_name,
                    "message_type": message_type,
                    "message_category": message_category,
                },
            )
    except Exception:
        # Silently ignore metrics errors to not break functionality
        pass


def record_message_slot_wait(
    topic: str,
    queue_name: str,
    duration_seconds: float,
) -> None:
    """
    Record how long a delivery waited in memory for a free processing slot.

    A rising value means the channel is saturated: the broker keeps handing deliveries
    over faster than the handlers can retire them, and the surplus is sitting in the
    worker's memory rather than in the queue.

    Args:
        topic: The message topic, or the task name for scheduled actions
        queue_name: The broker queue the delivery came from
        duration_seconds: Time spent waiting for the slot
    """
    try:
        if metrics := use_message_bus_metrics():
            metrics.messages_slot_wait_time_histogram.record(
                duration_seconds,
                {
                    "topic": topic,
                    "queue_name": queue_name,
                },
            )
    except Exception:
        # Silently ignore metrics errors to not break functionality
        pass


def record_message_sent(topic: str, message_type: str, message_category: str) -> None:
    """
    Record a message sent to the message bus.

    Args:
        topic: The message topic
        message_type: The message type (task/event)
        message_category: The message category
    """
    try:

        if metrics := use_message_bus_metrics():
            metrics.messages_sent_counter.add(
                1,
                {
                    "topic": topic,
                    "message_type": message_type,
                    "message_category": message_category,
                },
            )
    except Exception:
        # Silently ignore metrics errors to not break functionality
        pass


def record_message_processing_time(
    topic: str,
    queue_name: str,
    message_type: str,
    message_category: str,
    duration_seconds: float,
    success: bool,
) -> None:
    """
    Record the time spent processing a message from the message bus.

    Args:
        topic: The message topic derived from the message type (MESSAGE_TOPIC)
        queue_name: The broker queue name the message was consumed from
        message_type: The message type (task/event)
        message_category: The message category
        duration_seconds: Processing duration in seconds
        success: Whether the message was processed successfully
    """
    try:
        if metrics := use_message_bus_metrics():
            metrics.messages_processing_time_histogram.record(
                duration_seconds,
                {
                    "topic": topic,
                    "queue_name": queue_name,
                    "message_type": message_type,
                    "message_category": message_category,
                    "success": success,
                },
            )
    except Exception:
        # Silently ignore metrics errors to not break functionality
        pass


def record_message_processed(
    topic: str,
    broker_topic: str,
    handler_name: str,
    handler_method_name: str,
    message_type: str,
    message_category: str,
    success: bool,
) -> None:
    """
    Record a message processed from the message bus.

    Args:
        topic: The message topic
        message_type: The message type (task/event)
        message_category: The message category
        success: Whether the message was processed successfully
    """
    try:

        if metrics := use_message_bus_metrics():
            attributes = {
                "topic": topic,
                "message_type": message_type,
                "message_category": message_category,
                "handler_name": handler_name,
                "handler_method_name": handler_method_name,
                "broker_topic": broker_topic,
            }

            if success:
                metrics.messages_processed_counter.add(1, attributes)
            else:
                metrics.messages_failed_counter.add(1, attributes)
    except Exception:
        # Silently ignore metrics errors to not break functionality
        pass
