# PRT3 Connection — Usage Guide

## What is PRT3?

The PRT3 is a Paradox printer module that exposes an ASCII serial interface over
a DB9 cable.  Unlike the native EVO/Spectra binary serial protocol (which requires
knowledge of internal EEPROM addresses and is encrypted on newer firmware), the
PRT3 protocol is documented by Paradox and uses human-readable ASCII commands.

### Why PRT3 matters

- **Native serial encryption**: Newer Paradox firmware encrypts the native binary
  serial link, making reverse-engineered integrations unreliable or impossible.
- **IP150 lockdown**: Recent IP150 firmware versions restrict third-party connections,
  breaking IP-based integrations on many panels.
- **PRT3 is stable**: Paradox publishes and maintains the PRT3 ASCII protocol. It
  works over a simple USB-to-serial adapter and is unaffected by firmware encryption
  changes to the native protocol.

PRT3 is therefore a practical, long-term path for integrating Paradox panels that
are otherwise inaccessible.

---

## Home Assistant zone classes

In **PAI Enhanced**, start the app, reopen Configuration and select the class
for a numbered zone. Save and restart the app to apply all edits. The app
migrates existing groups from the Supervisor's saved options. Customize
device names in Home Assistant.

Standalone PAI users can still use `PRT3_ZONE_CLASSES` to assign a class by
panel zone number. For example, in `pai.conf`:

```python
PRT3_ZONE_CLASSES = [
    {"zones": "2,4-6", "device_class": "door"},
    {"zones": "10", "device_class": "window"},
]
```

Choose from `motion`, `door`, `window`, `opening`, `problem`, `safety`,
`moisture`, `smoke`, `carbon_monoxide` or `heat`. Numbers must be unique
across rows and in the range 1–192. The list defaults to empty. Unlisted
zones keep the original `motion` class. The list does not enable extra zones
or override polling limits.

Restart PAI to republish discovery. The configured class applies only to
`open`. The separate tamper sensor uses the `tamper` class. Both inherit
their localized names from Home Assistant. The zone label remains the
device name, so the contact and tamper names no longer repeat it.
An explicit `MQTT_HOMEASSISTANT_ENTITY_PREFIX` preserves custom prefixed
names.

**One-time MQTT migration for all PRT3 zones.** Record old entity and device
references before upgrading. PRT3 now uses three-digit physical zone keys
under a dedicated namespace, including for previously numeric or blank names.
For zone 017 the state topics end in `/states/prt3/zones/017/open` and
`/states/prt3/zones/017/tamper`. The new discovery IDs include
`prt3_zone_017`. Verify automations, dashboards, subscriptions, custom names
and areas, then clear only confirmed obsolete retained discovery entries.
History may not carry over. Subsequent panel renames preserve both IDs and
topics as long as the serial path and MQTT settings stay the same.

PRT3 zone devices publish the panel zone number in the discovery field
`device.model_id`. Home Assistant shows it beside the model, for example
`Zone (017)`. Every entity on that device uses the same number, even when
the polling filter skips other zones. The model stays `Zone`.

The Enhanced app sets `PAI_ZONE_DATA_DIR=/data` for persistent per-port
history and synchronizes optional numbered fields once per app start.
After the first valid label, a change (including a blank reply) requires
an explicit `Vérifiée` per zone. A missing reply keeps the review open.
The diagnostic `<MQTT_BASE_TOPIC>/diagnostics/prt3/zone_reviews` carries
`active` changes and `suspended` numbers outside the polling limits.
Only active reviews turn on the problem sensor. The optional Blueprint
groups active changes into one persistent notification per sensor.
Restrict access to retained MQTT messages and backups containing zone names.

Verify the meaning of the contact before labeling a hazard sensor. PAI
can also report a tampered zone as open. A class does not distinguish
tamper from an actual alarm.

## PRT3 polling and diagnostics

Set the highest zone number with `PRT3_MAX_ZONES`. Within that range,
`LIMITS.zone` selects which labels and statuses to request. For example,
`LIMITS = {"zone": "1-3,6"}` skips zones 4 and 5. Use `auto` for all
numbers up to the maximum. An empty list skips zone reads.

During polling, `RA` and `RZ` get one additional attempt after a timeout
or a full buffer. A definitive negative reply ends the request. Control
commands are sent once. Invalid replies never supply an assumed state.

Home Assistant groups PAI Status and seven read-only link sensors under
Diagnostics on the PRT3 device. The Enhanced build reports the bridge version
in the software field when the panel firmware is unknown.

Each poll sends one JSON message to `<MQTT_BASE_TOPIC>/diagnostics/prt3`.
Connection uptime retains its discovery ID and now displays the UTC start time
of the current connection (`connected_since`). Update Home Assistant automations
that previously compared its numeric value. Raw MQTT consumers can still use
`uptime` in seconds. The last poll duration also uses seconds. Last communication
tracks the most recent valid message excluding refusals and buffer-full signals.

Counters reset at process startup and track successful reconnections after
the first connection, invalid frames, exhausted status reads and recovered
status reads. Only a successful second RA/RZ response counts as a recovery.
A negative echo ends the request without incrementing either read counter.

The Enhanced app accepts `DEBUG`, `INFO` (default), `WARNING` or `ERROR` for
`LOGGING_LEVEL_CONSOLE`. Numeric levels remain supported by PAI.

## Hardware setup

1. Connect the Paradox PRT3 module to the panel's combus.
2. Wire the PRT3's DB9 serial port to a USB-to-serial adapter on your host.
3. Set `PRT3_SERIAL_BAUD` to the rate already configured on the module.
   For a module running at 57600 baud, use `PRT3_SERIAL_BAUD = 57600`.
   The separate `SERIAL_BAUD` setting applies only to binary serial connections.

---

## Configuration

Set `CONNECTION_TYPE = 'PRT3'` and configure the PRT3 section in `pai.conf`:

```python
CONNECTION_TYPE = 'PRT3'

PRT3_SERIAL_PORT = '/dev/ttyUSB0'   # Port the PRT3 module is attached to
PRT3_SERIAL_BAUD = 9600             # Use 9600, 19200 or 57600 to match the module

PRT3_PROMPT_FOR_CODE = False  # Optional Home Assistant numeric keypad
# Default mode only. The saved code must be 1–6 digits, or leave empty
# to use quick-arm (requires One-Touch Arming enabled on the panel).
# Disarm always requires a valid user code.  An invalid format is rejected
# at startup so a misconfigured code fails fast rather than silently at
# first disarm attempt.
# SECURITY: store pai.conf chmod 600 root-owned.  The code does not appear
# in PAI logs at default log levels; disable LOGGING_DUMP_MESSAGES and any
# byte-level serial tracing before sharing debug logs.
PRT3_USER_CODE = '1234'

PRT3_MAX_AREAS = 2    # Number of areas (partitions) to poll (1–8)
PRT3_EXIT_DELAY = 120 # Match the panel's exit delay in seconds (0–999)
PRT3_COMMAND_TIMEOUT_MS = 2000  # Arm/disarm reply timeout in milliseconds (1–30000)
PRT3_MAX_ZONES = 32   # Highest zone number to poll
PRT3_MAX_USERS = 32   # Number of users to load labels for

PRT3_COMM_TIMEOUT = 10  # Seconds to wait for COMM&ok on connect

# Utility keys: expose panel-programmed outputs as HA button entities.
# Map key numbers (1–251) to display labels.
PRT3_UTILITY_KEYS = {
    1: 'Lock Front Gate',
    2: 'Activate Garden Lights',
}
```

### Utility key MQTT topic

Utility key press commands arrive on:

```
{MQTT_BASE_TOPIC}/{MQTT_CONTROL_TOPIC}/{MQTT_UTILITY_KEY_TOPIC}/{key_number}
```

Default: `paradox/control/utility_key/1`

The payload is ignored — any publish to the topic triggers the key.

---

## Home Assistant integration

With `MQTT_HOMEASSISTANT_AUTODISCOVERY_ENABLE = True`, PAI publishes
discovery configs for:

- **alarm_control_panel** entities — one per area
- **binary_sensor** entities — one per zone
- **button** entities — one per entry in `PRT3_UTILITY_KEYS`

The alarm panel entity supports: `disarm`, `arm_away`, `arm_home`, `arm_night`.

### Enter a code for each command

Keep `PRT3_PROMPT_FOR_CODE = False` for the existing saved code or quick-arm
behavior. Set it to `True` and restart PAI to enable the
[Home Assistant numeric keypad](https://www.home-assistant.io/integrations/alarm_control_panel.mqtt/#configurations-with-remote-code-validation).
Discovery uses `REMOTE_CODE` and keeps the existing entity IDs and topics.
The panel checks the code. An unsuccessful command is never retried.

In this mode, each partition command requires its own code. PAI ignores
`PRT3_USER_CODE` and `MQTT_HOMEASSISTANT_CODE`. Clear those fields to remove
old values from the configuration. Legacy commands without a code, toggle
codes and quick-arm are unavailable. PAI rejects combining this mode with
`MQTT_CHALLENGE_SECRET` because the keypad cannot answer a challenge.

Automations must supply a code as a string. A direct MQTT client must send
non-retained JSON such as `{"action":"arm_stay","code":"0123"}` to one
partition's command topic. Actions are `arm`, `arm_stay`, `arm_sleep` and
`disarm`. The code must contain 1–6 ASCII digits, including any leading zeros.

**Protect the MQTT connection before enabling this option.** The code is
part of the command payload. Use TLS on both connections to the broker and
limit read and write access to the command topics. Home Assistant MQTT debug
logs, automation traces and broker monitoring can expose codes. Keep these
diagnostics off when using real codes.

### User names in the PRT3 log

PAI uses the user labels read from the panel at startup. Set
`PRT3_MAX_USERS` to cover the highest user slot you need. A missing, blank,
numeric or non-printable label falls back to the slot number (e.g. `#003`).
The name identifies the panel code holder. Anyone sharing that code will
appear under the same name.

The initial MQTT request and its acknowledgement do not identify the panel
user. Look for the following entries in the INFO log. For example, a panel
with user 003 named Camille may report

```text
PRT3 system event: G005N003A000 - code entered, user: Camille (#003)
PRT3 system event: G010N003A001 - partition 1 armed, user: Camille (#003)
PRT3 system event: G014N003A001 - partition 1 disarmed, user: Camille (#003)
```

`G005` only reports code entry. It can come from a physical keypad or
occur without a final arm/disarm event, for example during an exit delay.
Each action uses the user number in its own event. PAI does not add these
names to MQTT command status or raw event messages. Remove personal names
before sharing logs.

### Command confirmation

`PRT3_COMMAND_TIMEOUT_MS` sets how long PAI waits for each arm or disarm
reply (`AA`, `AQ`, `AD`). The default is 2000 milliseconds. A reply ends
the wait immediately. This option leaves polling, other commands and the
keypad exit delay unchanged.

The log and optional MQTT command status distinguish `accepted` (`&OK`),
`refused` (including `&fail` or a full module buffer) and `unconfirmed`
(no matching reply in time). A command may take effect even when the reply
is missing. PAI requests a status refresh and never resends the command.
An acknowledgement alone does not mean the exit delay has ended.

### Arming states

| HA state | Meaning |
|----------|---------|
| `disarmed` | Area is disarmed |
| `arming` | Exit delay in progress |
| `armed_away` | Armed away |
| `armed_home` | Armed stay/instant |
| `pending` | Entry delay in progress |
| `triggered` | Alarm active |

Set `PRT3_EXIT_DELAY` to the keypad countdown in seconds (default 120).
The [PRT3 guide](https://paradox.ee/wp-content/uploads/2024/02/ASCII.pdf#page=21)
lists `G065N001` for exit delay. The module supplies no remaining time.
A mode announcement such as `G064N002` can precede it. During exit, Home
Assistant stays in `arming` even when an area reply already says stay or away.
An arm or disarm event ends the wait. If the event is missing, PAI checks
the panel after the configured duration. Setting 0 allows the first poll
to decide. This setting applies to all areas and leaves the keypad unchanged.
If PAI starts mid-countdown, a mode reply alone cannot recover the delay.

The PRT3 announces entry with `G065N002`. While waiting for a code, an
armed status reply keeps the partition in `pending`. A disarm event or a
disarmed area reply ends the wait. An active alarm takes precedence.
The late-to-close warning `G012N002` leaves the current state unchanged.

After a connection failure, PAI waits 5, 5, 8, 16 and then 30 seconds
between attempts. A successful connection resets this schedule. Stopping
the service interrupts the wait. This schedule applies to reconnections
only. Arm, disarm and panic commands are still sent once.

---

## Limitations (v1)

- **Read-only zone control**: zones cannot be bypassed or forced via PRT3.
- **No output (PGM) control**: virtual PGM outputs are parsed but not acted on.
- **No EEPROM/definition reads**: zone/area/user labels are read via ASCII label
  commands; internal panel definitions are not available.
- **No time sync**: PRT3 has no `SetTimeDate` command; `SYNC_TIME` is a no-op.
- **Poll-based status**: area and zone states are established by polling on
  connect; ongoing state is maintained via async system events.  A brief gap
  on reconnect is possible.
- **Area count is fixed by config**: unlike EVO panels, the PRT3 interface does
  not report the number of enrolled areas.  Set `PRT3_MAX_AREAS` to match your
  panel programming.
- **Utility keys are not idempotent**: each command triggers the programmed
  action once (e.g. a gate toggle).  PAI sends no retries for utility key
  commands to avoid double-triggering.
- **User code required for disarm**: supply it in `PRT3_USER_CODE` in the
  default mode or enter it for each command in keypad mode.
