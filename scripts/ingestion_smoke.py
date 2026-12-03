"""Ingests a small PNG through the bundle's ingestion worker and waits for the result.

Usage: ingestion_smoke.py [--deferred | --make-admin USERNAME]. Reads CRUCIBLE_API_URL and
CRUCIBLE_API_KEY like smoke.py.
With --make-admin, it instead gives a service account the administrator role as the ingestion
guide does with nano-crucible: a browser sign-in (CRUCIBLE_PASSWORD_LINK sets the password), since
an API key may not make an administrator.
With --deferred, RabbitMQ is expected to be down when the request is made: the request must be
accepted with a queue_deferred warning, and publish-pending must send it once RabbitMQ is started again.
"""

import json
import os
import struct
import sys
import time
import zlib
from uuid import uuid4

from smoke import StepFailed, expect, field, request, sign_in_with_a_password, upload


def png() -> bytes:
    rows = b"".join(b"\x00" + bytes(value for x in range(32) for value in (x * 8, y * 8, 128)) for y in range(32))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", 32, 32, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def main() -> int:
    base, key = os.environ["CRUCIBLE_API_URL"], os.environ["CRUCIBLE_API_KEY"]
    deferred = "--deferred" in sys.argv[1:]
    try:
        if "--make-admin" in sys.argv[1:]:
            username = sys.argv[sys.argv.index("--make-admin") + 1]
            status, refused = request(base, "PATCH", f"/service_accounts/{username}", key, {"platform_role": "admin"}, {"Crucible-Privilege-Mode": "elevated"})
            expect("an API key cannot make an administrator", status == 403, refused)
            session = sign_in_with_a_password(base, key, os.environ["CRUCIBLE_PASSWORD_LINK"])
            status, changed = request(base, "PATCH", f"/service_accounts/{username}", session, {"platform_role": "admin"}, {"Crucible-Privilege-Mode": "elevated"})
            expect(f"a signed-in administrator makes {username} an administrator", status == 200 and field(changed, "platform_role") == "admin", changed)
            return 0
        if not deferred:
            status, ingestors = request(base, "GET", "/ingestors")
            expect("the worker offers its ingestors", status == 200 and "ImageIngestor" in ingestors, ingestors)
        suffix = uuid4().hex[:8]
        status, me = request(base, "GET", "/account/profile", key)
        status, project = request(base, "POST", "/projects", key, {"project_id": f"ingest-{suffix}", "organization": "Ingestion test", "project_lead": field(me, "username")})
        expect("create a project", status == 200, project)
        status, dataset = request(base, "POST", "/datasets", key, {"dataset_name": f"ingestion {suffix}", "project_mfid": field(project, "unique_id")})
        expect("create a dataset", status == 200, dataset)
        dataset_mfid = field(dataset, "unique_id")
        file = upload(base, key, dataset_mfid, png(), "upload an image", f"/datasets/{dataset_mfid}/upload/multipart/initiate", {"filename": "pattern.png"})
        status, requested = request(base, "POST", f"/files/{field(file, 'mfid')}/ingest?status=requested&ingestion_class=ImageIngestor", key)
        codes = [field(warning, "code") for warning in field(requested, "warnings")] if status == 200 else None
        # Without RabbitMQ the worker stops too, so no live worker offers the ingestor either.
        expected = ["no_live_worker", "queue_deferred"] if deferred else []
        expect(f"request ingestion (warnings {expected})", status == 200 and sorted(codes) == expected, requested)
        for _ in range(60 if deferred else 40):
            status, current = request(base, "GET", f"/ingestion_requests/{field(requested, 'id')}", key)
            if field(current, "status") not in ("requested", "started"):
                break
            time.sleep(3)
        expect("the worker completes it", field(current, "status") == "complete" and field(current, "ingestion_class") == "ImageIngestor", current)
        status, keywords = request(base, "GET", f"/datasets/{dataset_mfid}/keywords", key)
        expect("the dataset is tagged Image", status == 200 and "Image" in json.dumps(keywords), keywords)
    except StepFailed as error:
        print(f"FAIL {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
