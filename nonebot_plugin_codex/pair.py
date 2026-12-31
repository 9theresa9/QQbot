import hmac
import time
from hashlib import sha256
from pathlib import Path


class Pair:
    def __init__(self, directory: Path, app: str):
        self.directory = directory
        self.bound = directory / ("owner-" + sha256(app.encode()).hexdigest())
        self.ticket = directory / ("ticket-" + sha256(app.encode()).hexdigest())

    def owner(self):
        return self.bound.read_text().strip() if self.bound.exists() else ""

    def accept(self, sender, message):
        if not sender or self.bound.exists() or not self.ticket.exists():
            return False
        deadline, digest = self.ticket.read_text().split()
        if time.time() >= float(deadline) or not hmac.compare_digest(
            sha256(message.strip().encode()).hexdigest(), digest
        ):
            return False
        with self.bound.open("x") as out:
            out.write(sender)
        self.ticket.unlink()
        return True
