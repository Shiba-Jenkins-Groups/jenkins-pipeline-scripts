"""Handoff and archive interoperability on isolated fixture data."""
import datetime as dt
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name+".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


h, fixture = load("host"), load("test_issue")
i, d = fixture.i, fixture.d


class Handoff(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        pin = fixture.builder(self.root)
        self.req = json.loads((self.root/"deployment-request.json").read_bytes())
        self.queue = dict(role="delivery", job=i.JOBS["delivery"], node="shiba-omlx-owner-delivery-1164",
                          coordinator_job=i.COORD, coordinator_build=316, executor=0, build=1,
                          coordinator_queue_id=1, queue_id=8, task_id=9)
        self.review = dict(review_pin="a"*64, authorized_by="isolated", authorization_source_sha256="e"*64,
                           deployment_pin=pin)

    def test_signed_id_prefix(self):
        op, req = h.operation(i, self.req, self.queue, **self.review)
        self.assertEqual(op["operation_id"], h.sha(h.encode(self.req))[:32])
        self.assertIsNone(req)
        queue = dict(self.queue, role="activation", job=i.JOBS["activation"],
                     node="shiba-omlx-owner-activation-1164", queue_id=10, task_id=11)
        plan = dict(kind="shiba/native-owner-offline-plan/v1", delivery_sha256=h.sha(b"test"),
                    request_sha256=op["request_sha256"], rollback_execution_authorized=False)
        second, req = h.operation(i, self.req, queue, delivery=b"test", plan=plan, **self.review)
        self.assertEqual(op["operation_id"], second["operation_id"])
        self.assertEqual(req["plan_sha256"], h.sha(h.encode(plan)+b"\n"))
        for changes in (dict(rollback_execution_authorized=True),dict(delivery_sha256="2"*64),dict(request_sha256="1"*64)):
            with self.assertRaises(ValueError):
                h.operation(i, self.req, queue, delivery=b"test", plan=dict(plan,**changes), **self.review)

    def test_reject_other_authority(self):
        for changes in (dict(deployment_pin="1"*64),dict(authorized_by=""),dict(review_pin="0"*64),
                        dict(authorization_source_sha256="")):
            with self.assertRaises(ValueError):
                h.operation(i, self.req, self.queue, **dict(self.review,**changes))
        for changes in (dict(coordinator_build=315),dict(task_id=8),dict(node="other"),dict(job="other")):
            with self.assertRaises(ValueError):
                h.operation(i, self.req, dict(self.queue,**changes), **self.review)

    def test_exact_native_files(self):
        raw = (self.root/"evidence.json").read_bytes()
        payload = self.req["payload"]
        path = self.root/"app.tar"
        image = d.handoff(raw, payload)
        receipt = dict(owner=d.candidate(path,payload,image),archive_sha256=image["archive_sha256"])
        members = h.members(d, path, payload, raw, receipt)
        self.assertEqual(len(members), 11)
        self.assertEqual(members[d.archive.OWNER_BINARY], fixture.f.NATIVE)
        self.assertEqual({k:members[k] for k in fixture.f.SCRIPTS}, fixture.f.SCRIPTS)
        with self.assertRaises(ValueError):
            h.members(d,path,payload,raw,dict(receipt,archive_sha256="1"*64))
        path.write_bytes(path.read_bytes()+b" ")
        with self.assertRaises(ValueError):
            h.members(d,path,payload,raw,receipt)


if __name__ == "__main__":
    unittest.main()
