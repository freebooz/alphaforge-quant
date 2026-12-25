"""One replaceable epoch checkpoint per job and fold, outside sealed runs."""

from io import BytesIO
import json
import torch

from .data import atomic, digest


class EpochCheckpoint:
    def __init__(self, path, protocol):
        self.path = path
        self.key = digest(
            json.dumps(protocol, sort_keys=True, allow_nan=False).encode()
        )

    def write(self, state):
        data = BytesIO()
        torch.save({"key": self.key, "state": state}, data)
        payload = data.getvalue()
        atomic(self.path, digest(payload).encode("ascii") + payload)

    def read(self):
        if not self.path.exists():
            return None
        blob = self.path.read_bytes()
        if digest(blob[64:]).encode("ascii") != blob[:64]:
            raise ValueError("续训检查点损坏，禁止载入")
        obj = torch.load(BytesIO(blob[64:]), map_location="cpu", weights_only=True)
        if obj["key"] != self.key:
            return None
        return obj["state"]
