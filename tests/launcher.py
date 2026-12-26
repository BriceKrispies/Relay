"""Offline checks of the QEMU launch plan and configuration channel."""

import io
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path("vm").resolve()))
import run


class Launcher(unittest.TestCase):
    def test_guest_boundaries(self):
        keys = {"CODEX_API_KEY": "codex-canary", "ANTHROPIC_API_KEY": "claude-canary"}
        with (
            patch.dict(os.environ, keys),
            patch.object(run.subprocess, "Popen") as spawn,
        ):
            proc = run.start("example")
        args = spawn.call_args.args[0]
        options = spawn.call_args.kwargs
        self.assertEqual(options["stdin"], run.subprocess.PIPE)
        self.assertEqual(options["stdout"], run.subprocess.PIPE)
        self.assertTrue(keys.keys().isdisjoint(options["env"]))
        for value in keys.values():
            self.assertNotIn(value, repr(spawn.call_args))
        self.assertIn("-nodefaults", args)
        self.assertEqual(
            [args[i + 1] for i, a in enumerate(args) if a == "-netdev"],
            ["user,id=nic,hostfwd=tcp:127.0.0.1:8787-10.0.2.15:8788"],
        )
        self.assertEqual(
            [args[i + 1] for i, a in enumerate(args) if a == "-drive"],
            [
                "file=system.raw,if=virtio,format=raw,readonly=on",
                "file=vault.raw,if=virtio,format=raw,readonly=off",
                "file=worker.tar,if=virtio,format=raw,readonly=on",
            ],
        )
        self.assertTrue({"-virtfs", "-fsdev", "-vnc"}.isdisjoint(args))
        proc.stdin = io.BytesIO()
        run.configure(proc, keys, "example-private-vault")
        self.assertEqual(
            proc.stdin.getvalue().decode().splitlines(),
            [
                "http://localhost:8787",
                "hardware",
                "",
                "0",
                *keys.values(),
                "example-private-vault",
            ],
        )

    def test_phone_channel(self):
        account = {
            "origin": "https://relay.test.ts.net",
            "login": "owner@example.test",
            "port": 37373,
        }
        with patch.object(run.subprocess, "Popen") as spawn:
            proc = run.start("guest", account["port"])
        args = spawn.call_args.args[0]
        self.assertEqual(
            args[args.index("-netdev") + 1],
            "user,id=nic,hostfwd=tcp:127.0.0.1:37373-10.0.2.15:8788",
        )
        with self.assertRaises(ValueError):
            run.start("guest", 0)
        proc.stdin = io.BytesIO()
        run.configure(
            proc, {"RELAY_AUTH": "passkey"}, "temporary-test-passphrase", account
        )
        self.assertEqual(
            proc.stdin.getvalue().decode().splitlines(),
            [
                "PHONE",
                account["origin"],
                account["login"],
                "passkey",
                "",
                "0",
                "",
                "",
                "temporary-test-passphrase",
            ],
        )
        self.assertNotIn(account["login"], repr(spawn.call_args))

    def test_helper_does_not_receive_provider_environment(self):
        with (
            patch.dict(
                os.environ,
                {"CODEX_API_KEY": "test-only", "ANTHROPIC_API_KEY": "test-only"},
            ),
            patch.object(Path, "is_file", return_value=True),
            patch.object(run.subprocess, "Popen") as spawn,
        ):
            run.route_helper()
        self.assertNotIn("test-only", repr(spawn.call_args))
        self.assertEqual(spawn.call_args.args[0][-1], "vm-serve")
        self.assertTrue(spawn.call_args.kwargs["start_new_session"])

    def test_old_guest_receives_no_private_settings(self):
        helper = Mock()
        helper.poll.return_value = None
        helper.stdin = io.BytesIO()
        helper.stdout = io.BytesIO(
            b'{"origin":"https://relay.test.ts.net","login":"owner@example.test","port":37373}\n'
        )
        guest = Mock()
        guest.poll.return_value = None
        guest.stdin = io.BytesIO()
        guest.stdout = io.BytesIO(b"RELAY_INPUT\n")
        with (
            patch.dict(
                os.environ, {"RELAY_AUTH": "passkey", "CODEX_API_KEY": "test-key"}
            ),
            patch.object(run, "route_helper", return_value=helper),
            patch.object(run, "start", return_value=guest),
            patch.object(run.sys, "stdin", io.StringIO("test-only-long-password\n")),
            self.assertRaisesRegex(SystemExit, "Rebuild"),
        ):
            run.launch(
                SimpleNamespace(
                    phone=True, passkey=True, password_stdin=True, folder="guest"
                )
            )
        self.assertNotIn(b"test-", guest.stdin.getvalue())
        self.assertTrue(helper.stdin.closed)
        guest.wait.assert_called_once()

    def test_no_implicit_hardware_downgrade(self):
        settings = SimpleNamespace(phone=True, passkey=True)
        with (
            patch.dict(os.environ, {"RELAY_AUTH": "hardware"}),
            self.assertRaisesRegex(SystemExit, "RELAY_AUTH"),
        ):
            run.launch(settings)


if __name__ == "__main__":
    unittest.main()
