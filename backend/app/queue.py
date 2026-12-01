import json
from typing import Optional

from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models import OutboxEvent, utc_now
from backend.app.observability import log_event


def enqueue_outbox_event(
    db: Session,
    job_id: str,
    dedup_key: str,
    fail_at_row: Optional[int] = None,
    request_id: Optional[str] = None,
) -> OutboxEvent:
    """
    Stages an OutboxEvent inside the caller's active database transaction
    so business state (Dataset + IngestionJob) and outbox intent commit atomically.
    """
    payload = {
        "job_id": job_id,
        "dedup_key": dedup_key,
        "fail_at_row": fail_at_row,
        "request_id": request_id,
    }
    event = OutboxEvent(
        event_type="INGESTION_REQUESTED",
        payload_json=json.dumps(payload),
        status="PENDING",
    )
    db.add(event)
    return event


def _get_servicebus_client():
    from azure.servicebus import ServiceBusClient

    if settings.AZURE_SERVICEBUS_CONNECTION_STRING:
        return ServiceBusClient.from_connection_string(settings.AZURE_SERVICEBUS_CONNECTION_STRING)
    if settings.AZURE_SERVICEBUS_FQDN:
        from azure.identity import DefaultAzureCredential

        return ServiceBusClient(
            fully_qualified_namespace=settings.AZURE_SERVICEBUS_FQDN,
            credential=DefaultAzureCredential(),
        )
    raise RuntimeError("Azure Service Bus configured without connection string or FQDN.")


def publish_to_service_bus(outbox_event: OutboxEvent) -> None:
    """Publishes a single OutboxEvent payload to the Azure Service Bus durable queue."""
    from azure.servicebus import ServiceBusMessage

    with _get_servicebus_client() as client:
        with client.get_queue_sender(queue_name=settings.AZURE_SERVICEBUS_QUEUE_NAME) as sender:
            message = ServiceBusMessage(
                body=outbox_event.payload_json,
                message_id=outbox_event.id,
                application_properties={"event_type": outbox_event.event_type},
            )
            sender.send_messages(message)


def relay_pending_outbox_events(db: Session, limit: int = 20) -> int:
    """
    Publishes pending OutboxEvent rows to Azure Service Bus (when configured)
    with bounded retries (max 5 attempts before marking FAILED).
    """
    pending = (
        db.query(OutboxEvent)
        .filter(OutboxEvent.status == "PENDING")
        .order_by(OutboxEvent.created_at.asc())
        .limit(limit)
        .all()
    )
    if not pending:
        return 0

    published_count = 0
    use_servicebus = settings.effective_queue_backend == "azure_servicebus"

    for evt in pending:
        try:
            if use_servicebus:
                publish_to_service_bus(evt)
            evt.status = "PUBLISHED"
            evt.published_at = utc_now()
            db.commit()
            published_count += 1
            log_event(
                "INFO",
                "OUTBOX_PUBLISHED",
                outbox_id=evt.id,
                event_type=evt.event_type,
                queue_backend=settings.effective_queue_backend,
            )
        except Exception as ex:
            db.rollback()
            evt.retry_count += 1
            if evt.retry_count >= 5:
                evt.status = "FAILED"
            db.commit()
            log_event(
                "ERROR",
                "OUTBOX_RELAY_ERROR",
                outbox_id=evt.id,
                retry_count=evt.retry_count,
                error=str(ex),
            )
    return published_count
