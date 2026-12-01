import json
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from backend.app.config import settings
from backend.app.database import SessionLocal, ensure_schema
from backend.app.ingestion import IngestionEngine
from backend.app.observability import log_event
from backend.app.queue import _get_servicebus_client, relay_pending_outbox_events

_STOP_EVENT = threading.Event()


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            body = json.dumps(
                {
                    "status": "healthy",
                    "service": "csv-analytics-worker",
                    "queue_backend": settings.effective_queue_backend,
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        return


def _start_health_server() -> HTTPServer:
    server = HTTPServer(("0.0.0.0", settings.WORKER_HEALTH_PORT), _HealthHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server


def _outbox_relay_loop() -> None:
    while not _STOP_EVENT.is_set():
        db = SessionLocal()
        try:
            relay_pending_outbox_events(db, limit=20)
        except Exception as ex:
            log_event("ERROR", "OUTBOX_RELAY_LOOP_ERROR", error=str(ex))
        finally:
            db.close()
        _STOP_EVENT.wait(settings.OUTBOX_RELAY_INTERVAL_SEC)


def _handle_shutdown(signum, frame):
    log_event("INFO", "WORKER_SHUTDOWN_SIGNAL", signal=signum)
    _STOP_EVENT.set()


def run_worker() -> None:
    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)

    ensure_schema()
    health_server = _start_health_server()
    relay_thread = threading.Thread(target=_outbox_relay_loop, daemon=True)
    relay_thread.start()

    log_event(
        "INFO",
        "WORKER_STARTED",
        queue_backend=settings.effective_queue_backend,
        storage_backend=settings.effective_storage_backend,
        queue_name=settings.AZURE_SERVICEBUS_QUEUE_NAME,
    )

    if settings.effective_queue_backend != "azure_servicebus":
        log_event("WARNING", "WORKER_IDLE_LOCAL_MODE", reason="Service Bus not configured")
        while not _STOP_EVENT.is_set():
            _STOP_EVENT.wait(2)
        health_server.shutdown()
        return

    from azure.servicebus import AutoLockRenewer

    while not _STOP_EVENT.is_set():
        try:
            with _get_servicebus_client() as sb_client:
                with AutoLockRenewer() as lock_renewer:
                    with sb_client.get_queue_receiver(
                        queue_name=settings.AZURE_SERVICEBUS_QUEUE_NAME,
                        max_wait_time=5,
                    ) as receiver:
                        while not _STOP_EVENT.is_set():
                            messages = receiver.receive_messages(
                                max_message_count=1,
                                max_wait_time=5,
                            )
                            for msg in messages:
                                lock_renewer.register(receiver, msg, max_lock_renewal_duration=300)
                                raw_body = b"".join(msg.body).decode("utf-8")
                                payload = json.loads(raw_body)
                                job_id = payload["job_id"]
                                dedup_key = payload.get("dedup_key")
                                fail_at_row = payload.get("fail_at_row")
                                request_id = payload.get("request_id")

                                db = SessionLocal()
                                try:
                                    IngestionEngine(db).process_job(
                                        job_id=job_id,
                                        fail_at_row=fail_at_row,
                                        dedup_key=dedup_key,
                                    )
                                    # Acknowledge only after durable DB commit
                                    receiver.complete_message(msg)
                                    log_event(
                                        "INFO",
                                        "WORKER_MESSAGE_COMPLETED",
                                        job_id=job_id,
                                        dedup_key=dedup_key,
                                        request_id=request_id,
                                    )
                                except Exception as ex:
                                    delivery_count = getattr(msg, "delivery_count", 0)
                                    log_event(
                                        "ERROR",
                                        "WORKER_MESSAGE_FAILED",
                                        job_id=job_id,
                                        dedup_key=dedup_key,
                                        request_id=request_id,
                                        delivery_count=delivery_count,
                                        error=str(ex),
                                    )
                                    receiver.abandon_message(msg)
                                finally:
                                    db.close()
        except Exception as conn_ex:
            log_event("ERROR", "WORKER_SERVICEBUS_LOOP_ERROR", error=str(conn_ex))
            _STOP_EVENT.wait(5)

    health_server.shutdown()


if __name__ == "__main__":
    run_worker()
