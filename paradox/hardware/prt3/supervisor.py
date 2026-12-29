"""Minimal Home Assistant self-options API for the PAI Enhanced app."""

from http.client import HTTPConnection, HTTPException
import json
import os
import socket


class SupervisorError(Exception):
    """Do not include request or response data. Both can contain secrets."""


class _SocketConnection(HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(os.environ["SUPERVISOR_SOCKET"])


def _request(endpoint, options=None):
    headers = {"Content-Type": "application/json"}
    if os.environ.get("SUPERVISOR_SOCKET"):
        connection = _SocketConnection("supervisor", timeout=4)
    elif token := os.environ.get("SUPERVISOR_TOKEN"):
        # Older Supervisors only provide the authenticated TCP endpoint.
        connection = HTTPConnection("supervisor", timeout=4)
        headers["Authorization"] = f"Bearer {token}"
    else:
        raise SupervisorError

    body = None if options is None else json.dumps({"options": options})
    try:
        connection.request(
            "GET" if body is None else "POST", f"/addons/self/{endpoint}", body, headers
        )
        response = connection.getresponse()
        if response.status != 200:
            raise SupervisorError
        result = json.load(response)
        if not isinstance(result, dict) or result.get("result") != "ok":
            raise SupervisorError
        return result.get("data")
    except (OSError, HTTPException, ValueError) as error:
        raise SupervisorError from error
    finally:
        connection.close()


def read_options():
    # /data/options.json is validated and secret references are already resolved.
    info = _request("info")
    if not isinstance(info, dict) or not isinstance(info.get("options"), dict):
        raise SupervisorError
    options = info["options"]
    if options.get("CONNECTION_TYPE") != "PRT3":
        raise SupervisorError
    return options


def replace_options(original, updated):
    if updated != original:
        if read_options() != original:
            raise SupervisorError
        _request("options", updated)
