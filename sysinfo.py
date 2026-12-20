"""System facts for the phone page's Status section (Linux; empty off a Pi)."""


def wifi(path="/proc/net/wireless"):
    """Signal of the first wireless interface, or None (wired, no Wi-Fi, not Linux).

    /proc/net/wireless looks like:
        Inter-| sta-|   Quality        |   Discarded packets ...
         face | tus | link level noise |  nwid  crypt   frag ...
         wlan0: 0000   54.  -56.  -256        0      0      0 ...
    """
    try:
        with open(path) as fh:
            lines = fh.read().splitlines()[2:]
    except OSError:
        return None
    for line in lines:
        if ":" not in line:
            continue
        iface, _, rest = line.partition(":")
        parts = rest.split()
        if len(parts) < 3:
            continue
        try:
            link = float(parts[1].rstrip("."))
            level = float(parts[2].rstrip("."))
        except ValueError:
            continue
        if level > 0:  # some drivers report 0-100 or 256-based units instead of dBm
            level = level - 256 if level > 63 else None
        quality = max(0, min(100, round(link * 100 / 70)))  # Pi Wi-Fi reports link out of 70
        if level is not None:
            label = "excellent" if level >= -55 else "good" if level >= -67 else "fair" if level >= -75 else "weak"
        else:
            label = "excellent" if quality >= 80 else "good" if quality >= 60 else "fair" if quality >= 40 else "weak"
        return {"interface": iface.strip(), "dbm": level, "quality": quality, "label": label}
    return None


def system_uptime(path="/proc/uptime"):
    """Seconds since the Pi booted, or None."""
    try:
        with open(path) as fh:
            return float(fh.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def temperature(path="/sys/class/thermal/thermal_zone0/temp"):
    """Processor temperature in °C, or None (not a Pi / not Linux)."""
    try:
        with open(path) as fh:
            return round(int(fh.read().strip()) / 1000, 1)
    except (OSError, ValueError):
        return None


def throttled(run=None):
    """What the Pi's firmware reports about heat and power (vcgencmd get_throttled), or None.
    'now' = happening right now, 'since_boot' = has happened since the Pi started."""
    import subprocess
    run = run or subprocess.run
    try:
        out = run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=3).stdout
        bits = int(out.strip().split("=", 1)[1], 16)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None
    names = {0: "low_power", 1: "slowed", 2: "throttled", 3: "hot"}
    return {"now": [n for b, n in names.items() if bits >> b & 1],
            "since_boot": [n for b, n in names.items() if bits >> (b + 16) & 1]}


class TempLog:
    """Samples the temperature once a minute so the phone page can show the day's peak."""

    def __init__(self, read=temperature, every=60):
        self.read, self.every, self.samples = read, every, []  # (time, °C), last 24 h
        self._timer = None

    def sample(self, now=None):
        import time
        now = now or time.time()
        t = self.read()
        if t is not None:
            self.samples = [s for s in self.samples if now - s[0] < 86400] + [(now, t)]
        return t

    def peak(self):
        return max(self.samples, key=lambda s: s[1]) if self.samples else None

    def start(self):
        import threading
        if self._timer is not None or self.read() is None:
            return self  # already running, or not a Pi: nothing to watch

        def tick():
            self.sample()
            self._timer = threading.Timer(self.every, tick)
            self._timer.daemon = True
            self._timer.start()
        tick()
        return self


TEMPS = TempLog()
