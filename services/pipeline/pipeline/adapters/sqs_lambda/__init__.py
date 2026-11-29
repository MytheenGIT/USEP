"""AWS Lambda entry point for the SQS queue of stored raw objects (S3 -> SQS -> Lambda).

Only the AWS event format lives here; no AWS client is imported (the S3, index and key-management work sits behind the
`RawObjectReader` port, and it is injected through `PipelineDeps`).

Set up the event source mapping with `ReportBatchItemFailures`: the handler returns the messages that failed, and only those
go back to the queue. Give the queue a dead-letter queue, and a visibility timeout of at least six times the function
timeout (AWS guidance). A message is the writer's `RawObjectPublished` event, not a bare S3 notification: that one can
arrive before the raw index row exists, and the object cannot be decrypted without it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from pipeline.domain.raw_event import OWNERS_ONLY, RawObjectEvent
from pipeline.service import PipelineDeps, process_raw_event
from usep.ids import check_tenant_id

log = logging.getLogger(__name__)

SUPPORTED_SCHEMA = "1.0"
MIN_REMAINING_MS = 30_000  # with less time left than this, the rest of the batch goes back to the queue instead of being cut off;
# the first message is always processed, so a function whose timeout is shorter than this still makes progress
_REQUIRED = (
    "event_id",
    "tenant_id",
    "source",
    "scope_id",
    "object_type",
    "object_id",
    "object_key",
    "content_hash",
    "run_id",
)


class BadMessage(ValueError):
    """The queue message is not a usable raw-object event. Retrying will not help; the dead-letter queue keeps it."""


def _source_acl(value: Any) -> dict[str, Any]:
    """The harvested ACL: only text and lists of text are kept, anything else in it is ignored."""
    if not isinstance(value, dict):
        return {}
    return {
        key: item
        for key, item in value.items()
        if isinstance(key, str)
        and (
            isinstance(item, str)
            or (isinstance(item, list) and all(isinstance(i, str) for i in item))
        )
    }


def parse_message(body: str) -> RawObjectEvent:
    try:
        doc = json.loads(body)
    except ValueError as exc:
        raise BadMessage("message body is not JSON") from exc
    if (
        isinstance(doc, dict)
        and doc.get("Type") == "Notification"
        and isinstance(doc.get("Message"), str)
    ):
        try:  # delivered through SNS without raw message delivery
            doc = json.loads(doc["Message"])
        except ValueError as exc:
            raise BadMessage("SNS message is not JSON") from exc
    if not isinstance(doc, dict):
        raise BadMessage("message is not a JSON object")
    if "Records" in doc:
        raise BadMessage(
            "this is an S3 event notification; the queue must carry the writer's RawObjectPublished event"
        )
    if doc.get("schema_version") != SUPPORTED_SCHEMA:
        raise BadMessage(
            f"unsupported schema_version {str(doc.get('schema_version'))[:20]!r}"
        )
    missing = [
        name
        for name in _REQUIRED
        if not isinstance(doc.get(name), str) or not doc[name]
    ]
    if missing:
        raise BadMessage(f"missing or invalid field(s): {', '.join(missing)}")
    values: dict[str, str] = {name: doc[name] for name in _REQUIRED}
    try:
        values["tenant_id"] = check_tenant_id(values["tenant_id"])
    except ValueError as exc:
        raise BadMessage("tenant_id is not a UUID v7") from exc
    expected = (
        f"raw/{values['tenant_id']}/{values['source']}/{values['scope_id']}/{values['object_type']}/"
        f"{values['object_id']}/{values['content_hash']}.json"
    )
    if (
        values["object_key"] != expected
    ):  # a key that names another tenant or object than the fields do is not trusted
        raise BadMessage(
            "object_key does not match the event's tenant, source, scope, type, id and hash"
        )
    checkpoint = doc.get("checkpoint")
    acl_ref = doc.get("acl_ref")
    return RawObjectEvent(
        **values,
        checkpoint=checkpoint if isinstance(checkpoint, str) else None,
        acl_ref=acl_ref if isinstance(acl_ref, str) and acl_ref else OWNERS_ONLY,
        source_acl=_source_acl(doc.get("source_acl", doc.get("acl"))),
    )


def make_handler(deps: PipelineDeps) -> Callable[[dict[str, Any], Any], dict[str, Any]]:
    """The Lambda handler for `deps`. Build `deps` once, at cold start, in the deployment code that composes the stores."""

    def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
        records = event.get("Records") or []
        failed: list[str] = []
        for index, record in enumerate(records):
            if (
                index > 0
                and context is not None
                and context.get_remaining_time_in_millis() < MIN_REMAINING_MS
            ):
                failed += [
                    r["messageId"] for r in records[index:]
                ]  # not started: back to the queue, no work lost
                break
            message_id = record["messageId"]
            tenant = None
            try:
                parsed = parse_message(record["body"])
                tenant = parsed.tenant_id
                process_raw_event(parsed, message_id, deps)
            except Exception as exc:
                # the type only: an exception message can carry text from the object being processed
                log.error("message %s failed: %s", message_id, type(exc).__name__)
                failed.append(
                    message_id
                )  # first, so a failing audit cannot fail the batch
                if tenant is not None:
                    try:
                        deps.audit_factory("pipeline", tenant).record(
                            message_id,
                            "system:pipeline",
                            "raw_object_failed",
                            "raw_object",
                            parsed.object_key,
                            error=type(exc).__name__,
                        )
                    except Exception as audit_exc:  # noqa: BLE001 - logged; the message is already marked failed
                        log.error(
                            "audit of failed message %s failed: %s",
                            message_id,
                            type(audit_exc).__name__,
                        )
        return {"batchItemFailures": [{"itemIdentifier": m} for m in failed]}

    return handler
