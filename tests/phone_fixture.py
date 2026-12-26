#!/usr/bin/env python3
"""Offline Tailscale CLI stand-in for the isolated HTTPS test."""

import json
import os
import sys
import time
from pathlib import Path

root = Path(__file__).parent
assert "CODEX_API_KEY" not in os.environ and "ANTHROPIC_API_KEY" not in os.environ
name = (root / "host").read_text()
address = name + ":443"
args = sys.argv[1:]
route = root / "route"
if args == ["status", "--json"]:
    print(
        json.dumps(
            {
                "BackendState": "Running",
                "Self": {"Online": True, "DNSName": name + ".", "UserID": 4},
                "CertDomains": [name],
                "User": {"4": {"LoginName": "owner@example.test"}},
            }
        )
    )
elif args == ["serve", "status", "--json"]:
    if (root / "changed").exists():
        print(json.dumps({"AllowFunnel": {address: True}}))
    elif route.exists():
        print(
            json.dumps(
                {
                    "Foreground": {
                        "test-session": {
                            "Web": {
                                address: {
                                    "Handlers": {"/": {"Proxy": route.read_text()}}
                                }
                            },
                            "TCP": {"443": {"HTTPS": True}},
                        }
                    }
                }
            )
        )
    else:
        print("null")
elif len(args) == 3 and args[:2] == ["serve", "--https=443"]:
    assert args[2].startswith("http://127.0.0.1:")
    (root / "starting").write_text(args[2])
    (root / "starting").replace(route)
    while True:
        time.sleep(1)
else:
    sys.exit(2)
