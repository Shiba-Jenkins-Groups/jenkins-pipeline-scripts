"""Offline worker process and bind identity checks."""
import importlib.util
from pathlib import Path
import subprocess
from unittest import TestCase, main
from unittest.mock import Mock, call, patch

spec = importlib.util.spec_from_file_location("worker", Path(__file__).with_name("worker.py"))
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class Boundaries(TestCase):
    def test_exact_mount(self):
        row = dict(Type="bind", RW=False, Destination="/opt/shiba", Propagation="rprivate")
        view = dict(HostConfig=dict(ReadonlyRootfs=True, Privileged=False, CapDrop=["ALL"],
                                    SecurityOpt=["no-new-privileges"], RestartPolicy=dict(Name="no"),
                                    Dns=["127.0.0.1"]),
                    Image=worker.AGENT, State=dict(Running=True), Config=dict(User="1000:1000"),
                    NetworkSettings=dict(Networks=dict(lane=dict(NetworkID="a"*64, IPAddress="10.1.2.3"))),
                    Mounts=[row])
        args = (view, "delivery", {"/opt/shiba": (Path("/fixture"), False)}, dict(lane=("a"*64,"10.1.2.0/28")))
        for prefix in ("", "/host_mnt", "/run/desktop/mnt/host"):
            row["Source"] = prefix + "/fixture"
            self.assertEqual(worker.check(*args), "10.1.2.3")
        for prefix in ("/run/desktop/mnt/host/host_mnt", "/host_mnt2", "/host_mnt/..", "/other"):
            row["Source"] = prefix + "/fixture"
            with self.assertRaises(ValueError):
                worker.check(*args)

    def test_bound_reap(self):
        child = Mock()
        timeout = subprocess.TimeoutExpired("fixture", 1)
        child.wait.side_effect = [timeout, timeout, 0]
        worker.reap(child)
        self.assertEqual(child.method_calls, [call.wait(timeout=15), call.terminate(), call.wait(timeout=5),
                                              call.kill(), call.wait(timeout=5)])

    def test_broken_stdin(self):
        client, network, workers = Mock(), Mock(), Mock()
        name = worker.name("activation")
        client.get.return_value = ("<jnlp><application-desc><argument>"+"a"*64+"</argument><argument>"+
                                   name+"</argument></application-desc></jnlp>").encode()
        network.ids = {("container","activation"): "b"*64}
        network.command = ["fixture"]
        workers.queue.PIPE = "# fixture"
        with patch.object(worker.subprocess, "Popen") as launch:
            proc = launch.return_value
            proc.stdin.__enter__.return_value.write.side_effect = BrokenPipeError()
            with self.assertRaises(BrokenPipeError):
                worker.start_agent(network, workers, client, "activation", "b"*64)
            proc.wait.assert_called_once_with(timeout=15)


if __name__ == "__main__":
    main()
