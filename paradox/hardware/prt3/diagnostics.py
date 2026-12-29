"""PRT3 link statistics shared across serial sessions of a single PAI instance."""

from dataclasses import dataclass
from datetime import datetime, timezone
from time import monotonic
from typing import Optional


@dataclass
class PRT3Diagnostics:
    connected_at: Optional[float] = None
    connected_since: Optional[str] = None
    last_communication: Optional[str] = None
    reconnections: int = 0
    failed_reads: int = 0
    recovered_reads: int = 0
    invalid_frames: int = 0
    poll_duration: Optional[float] = None

    def connected(self):
        if self.connected_at is not None:
            self.reconnections += 1
        self.connected_at = monotonic()
        self.connected_since = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.poll_duration = None

    def received(self):
        self.last_communication = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def snapshot(self):
        return {
            # Preserve numeric uptime for MQTT consumers using the beta 5 schema.
            "uptime": int(monotonic() - self.connected_at) if self.connected_at is not None else None,
            "connected_since": self.connected_since,
            "last_communication": self.last_communication,
            "reconnections": self.reconnections,
            "failed_reads": self.failed_reads,
            "recovered_reads": self.recovered_reads,
            "invalid_frames": self.invalid_frames,
            "poll_duration": self.poll_duration,
        }
