"""Offline checks of the QEMU launch plan and configuration channel."""

import io
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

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


if __name__ == "__main__":
    unittest.main()
