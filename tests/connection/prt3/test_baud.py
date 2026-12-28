"""Exercise the Home Assistant JSON path without opening a physical port."""

import json

import paradox.paradox as core
from paradox.config import Config
from paradox.connections.prt3.protocol import PRT3Protocol


async def test_prt3_baud_reaches_serial_transport(tmp_path, monkeypatch, mocker):
    options = {
        "CONNECTION_TYPE": "PRT3",
        "PRT3_SERIAL_PORT": "/dev/test-prt3",
        "PRT3_SERIAL_BAUD": 57600,
        "SERIAL_BAUD": 9600,
    }
    for key in options:
        monkeypatch.delenv("PAI_" + key, raising=False)
    path = tmp_path / "options.json"
    path.write_text(json.dumps(options))
    config = Config()
    config.load(str(path))
    monkeypatch.setattr(core, "cfg", config)
    mocker.patch.object(core.ps, "subscribe")
    mocker.patch("paradox.connections.serial.connection.os.access", return_value=True)

    async def open_port(loop, factory, port, baud):
        protocol = factory()
        transport = mocker.Mock()
        loop.call_soon(protocol.connection_made, transport)
        return transport, protocol

    opening = mocker.patch("serial_asyncio.create_serial_connection", side_effect=open_port)
    connection = core.Paradox().connection
    assert await connection.connect()
    opening.assert_awaited_once()
    assert opening.await_args.args[2:] == ("/dev/test-prt3", 57600)
    assert isinstance(connection.make_protocol(), PRT3Protocol)
