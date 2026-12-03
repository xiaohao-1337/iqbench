"""Discover Rockchip ISP routes and resolve their sensor calibration files."""

from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time


ISP = "rkisp-isp-subdev"
MAINPATH = "rkisp_mainpath"
IQ_DIR = Path("/etc/iqfiles")
SENSOR = re.compile(r"(m(\d+)_[a-z]_)?([\w.-]+)(?:\s|$)")
# RKAIQ sysctl maps statistics-driver revisions to ISP generations.
ISP_GENERATIONS = {4: 20, 5: 21, 6: 30, 7: 32, 8: 321, 9: 33, 10: 39}


def topology(text):
    model = driver = name = ""
    sink_pad = -1
    nodes, sensors, incoming = {}, set(), defaultdict(list)
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("model "):
            model = line.split(maxsplit=1)[1]
        elif driver_field := re.fullmatch(r"driver\s+(\S+)", line):
            driver = driver_field[1]
        elif entity := re.match(r"- entity \d+: (.+) \(\d+ pads?,", line):
            name = entity[1]
            sink_pad = -1
        elif line.startswith("device node name "):
            nodes[name] = line.split()[-1]
        elif "subtype Sensor" in line:
            sensors.add(name)
        elif pad := re.match(r"pad(\d+):", line):
            sink_pad = int(pad[1])
        elif link := re.match(r'<- "(.+)":\d+ \[([^\]]+)\]', line):
            if "ENABLED" in {flag.strip() for flag in link[2].split(",")}:
                incoming[name].append((link[1], sink_pad))
    return driver, model, nodes, sensors, incoming


def routes(media):
    cif_sensors = defaultdict(set)
    for driver, model, nodes, sensors, incoming in media.values():
        if driver.startswith("rkcif"):
            linked = {source for links in incoming.values() for source, _ in links}
            cif_sensors[model.replace("_", "-")].update(
                (name, nodes[name]) for name in sensors & linked if name in nodes
            )

    for path, (driver, _, nodes, sensors, incoming) in media.items():
        if not driver.startswith("rkisp") or ISP not in nodes or MAINPATH not in nodes:
            continue
        upstream = [source for source, pad in incoming[ISP] if pad == 0]
        visited, candidates = set(), set()
        while upstream:
            source = upstream.pop()
            if source in visited:
                continue
            visited.add(source)
            if source in sensors and source in nodes:
                candidates.add((source, nodes[source]))
            candidates.update(cif_sensors[source.replace("_", "-")])
            upstream.extend(name for name, _ in incoming[source])
        sensor, sensor_node = next(iter(candidates)) if len(candidates) == 1 else ("", "")
        identity = SENSOR.match(sensor)
        owner_nodes = {nodes[name] for name in (ISP, "rkisp-statistics", "rkisp-input-params") if name in nodes}
        yield {"video": nodes[MAINPATH], "media": path, "sensor": sensor,
               "preview_node": nodes.get("rkisp_selfpath") if (ISP, 0) in incoming.get("rkisp_selfpath", ()) else None,
               "stats_node": nodes.get("rkisp-statistics"),
               "sensor_node": sensor_node, "owner_nodes": owner_nodes,
               "camera_id": int(identity[2]) if identity and identity[2] is not None else None}


def optical_context(route, *, focus=True):
    """Read the sensor format and the focus range for the same camera module."""
    info = {}
    sensor_node = route.get("sensor_node")
    if not sensor_node:
        return info
    sysfs = Path("/sys/class/video4linux")
    for field, prop in (("lens", "lens-name"), ("module", "name")):
        try:
            raw = (sysfs / Path(sensor_node).name / "device/of_node" / ("rockchip,camera-module-" + prop)).read_bytes()
            info[field] = raw.rstrip(b"\0").decode()
        except (OSError, UnicodeError):
            pass
    def query(node, option):
        try:
            result = subprocess.run(["v4l2-ctl", "-d", node, *option], capture_output=True,
                                    text=True, timeout=2)
            return result.stdout if result.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            return ""
    fmt = query(sensor_node, ["--get-subdev-fmt", "pad=0"])
    if match := re.search(r"Width/Height\s*:\s*(\d+)/(\d+)", fmt):
        info["resolution"] = f"{match[1]}x{match[2]}"
    identity = SENSOR.match(route["sensor"])
    if not focus or not identity or not identity[1]:
        return info
    candidates = []
    for node in sysfs.glob("v4l-subdev*"):
        try:
            name = (node / "name").read_text().strip()
        except OSError:
            continue
        if name.startswith(identity[1]):
            controls = query(str(Path("/dev") / node.name), ["--list-ctrls"])
            match = re.search(r"\bfocus_absolute\b[^\n]*\bmin=(-?\d+)\s+max=(\d+)", controls)
            if match:
                candidates.append((int(match[1]), int(match[2])))
    if len(candidates) == 1:
        low, high = candidates[0]
        if max(0, low) <= min(64, high):
            info["focus_range"] = (max(0, low), min(64, high))
    return info


def profile_context(route, pid):
    """Optional provenance for offline export and subsequent read-only acceptance."""
    info = {}
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        ticks = (Path("/proc") / pid / "stat").read_text().rsplit(")", 1)[1].split()[19]
        info["service_instance"] = f"{boot}/{pid}/{ticks}"
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        info["service_started"] = time.time() - uptime + int(ticks) / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError):
        pass
    try:
        result = subprocess.run(["dpkg-query", "-W", "-f=${Version}", "camera-engine-rkaiq"],
                                capture_output=True, text=True, timeout=2)
        if result.returncode == 0 and result.stdout.strip():
            info["rkaiq_package"] = result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    if not info.get("rkaiq_package"):
        try:
            proc = Path("/proc") / pid
            for line in (proc / "maps").read_text().splitlines():
                fields = line.split(maxsplit=5)
                if len(fields) != 6 or not fields[5].startswith("/") or not re.fullmatch(
                        r"librkaiq\.so(?:\.[\d.]+)?", Path(fields[5]).name):
                    continue
                digest = hashlib.sha256()
                with (proc / "root" / fields[5].lstrip("/")).open("rb") as library:
                    for chunk in iter(lambda: library.read(256*1024), b""):
                        digest.update(chunk)
                info["rkaiq_library_sha256"] = digest.hexdigest()
                break
        except (OSError, UnicodeError):
            pass
    for path in ("/sys/firmware/devicetree/base/serial-number", "/etc/machine-id"):
        try:
            raw = Path(path).read_bytes().strip(b"\0\r\n ")
            if raw:
                info["board_id"] = hashlib.sha256(raw).hexdigest()
                break
        except OSError:
            pass
    match = SENSOR.match(route["sensor"])
    if match:
        info["sensor_model"] = match[3]
    return info


def isp_version(route):
    # RKAIQ itself reads the driver suffix of the statistics node via VIDIOC_QUERYCAP.
    if not route.get("stats_node"):
        return None
    import fcntl
    try:
        with open(route["stats_node"], "rb", buffering=0) as stats:
            capability = bytearray(104)
            fcntl.ioctl(stats.fileno(), 0x80685600, capability)
    except OSError:
        return None
    driver = bytes(capability[:16]).split(b"\0", 1)[0]
    version = re.search(rb"_v(\d+)$", driver)
    return ISP_GENERATIONS.get(int(version[1])) if version else None


def discover():
    media = {}
    for device in sorted(Path("/dev").glob("media[0-9]*")):
        if not re.fullmatch(r"media\d+", device.name):
            continue
        result = subprocess.run(["media-ctl", "-d", str(device), "-p"],
                                capture_output=True, text=True, timeout=3)
        if result.returncode:
            if not device.exists():
                continue
            raise OSError(f"读取 {device} 失败：{result.stderr.strip() or result.stdout.strip()}")
        media[str(device)] = topology(result.stdout)
    return list(routes(media))


def process_handles(pid):
    handles = set()
    for fd in (Path("/proc") / pid / "fd").iterdir():
        try:
            handles.add(os.readlink(fd))
        except FileNotFoundError:
            continue
    return handles


def server_handles():
    servers = {}
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if (proc / "comm").read_bytes().strip() == b"rkaiq_3A_server":
                servers[proc.name] = process_handles(proc.name)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    return servers


def owner(route, servers):
    owners = [pid for pid, handles in servers.items() if owns_route(route, handles)]
    return owners[0] if len(owners) == 1 else None


def owns_route(route, handles):
    return route["sensor_node"] in handles and bool(route["owner_nodes"] & handles)


def listener_for(route, path, handles):
    if not owns_route(route, handles):
        return None
    for line in Path("/proc/net/unix").read_text().splitlines():
        fields = line.split()
        if len(fields) == 8 and fields[7] == path and int(fields[3], 16) & 0x10000:
            handle = f"socket:[{fields[6]}]"
            if handle in handles:
                return handle


def iq_name(path):
    return path.relative_to(IQ_DIR).as_posix() if path else None


def iq_files():
    files = {iq_name(path): path for path in sorted(IQ_DIR.rglob("*"))
             if path.suffix.lower() == ".json" and path.is_file()}
    if not files:
        raise ValueError("/etc/iqfiles 中没有找到 JSON 文件")
    return files


def iq_choices(route, files):
    sensor = route["sensor"]
    identity = SENSOR.match(sensor)
    model = identity[3] if identity else sensor
    lower_sensor, lower_model = sensor.casefold(), model.casefold()
    matched = [path for path in files.values() if path.stem.casefold() in (lower_sensor, lower_model)
               or path.stem.casefold().startswith((lower_model + "_", lower_model + "-"))]
    loaded = loaded_iq(route, owner(route, server_handles()), files.values())
    preferred = loaded or preferred_iq(route, sensor, model, files, matched)
    loaded_name = iq_name(loaded)
    matches = [iq_name(path) for path in matched]
    choices = list(dict.fromkeys(filter(None, (loaded_name, *matches, *files))))
    return {"iq_choices": choices, "matched_iq": matches,
            "preferred_iq": iq_name(preferred), "loaded_iq": loaded_name}


def preferred_iq(route, sensor, model, files, matched):
    of_node = Path("/sys/class/video4linux") / Path(route["sensor_node"]).name / "device/of_node"
    try:
        module, lens = ((of_node / f"rockchip,camera-module-{key}").read_bytes().rstrip(b"\0").decode()
                        for key in ("name", "lens-name"))
    except (OSError, UnicodeError):
        pass
    else:
        filename = f"{model}_{module}_{lens}.json".casefold()
        names = [path for path in matched if path.name.casefold() == filename]
        if len(names) == 1:
            return names[0]
    return files.get(f"{sensor}.json") or files.get(f"{model}.json") or (matched[0] if len(matched) == 1 else None)


def loaded_iq(route, pid, candidates):
    camera_id = route["camera_id"]
    if not pid or camera_id is None:
        return None
    # Match the camera ID and process lifetime; systemd may relay the log.
    try:
        stat = (Path("/proc") / pid / "stat").read_text()
        started = int(stat.rsplit(")", 1)[1].split()[19]) * 1_000_000 // os.sysconf("SC_CLK_TCK")
        result = subprocess.run(
            ["journalctl", "-b", "-u", "rkaiq_3A.service", "-g", "init success. iq:",
             "-n", "80", "-o", "json", "--no-pager"], capture_output=True, text=True, timeout=4
        )
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None
    pattern = rf'\bcid\[{camera_id}\].*?init success\. iq:\s*(/etc/iqfiles/.*?\.json)(?:\s|$)'
    for line in reversed(result.stdout.splitlines()):
        try:
            record = json.loads(line)
            timestamp = int(record.get("__MONOTONIC_TIMESTAMP", 0))
            message = record.get("MESSAGE", "")
        except (AttributeError, TypeError, ValueError):
            continue
        if timestamp + 100_000 >= started and isinstance(message, str) and (match := re.search(pattern, message)):
            logged = Path(match[1])
            if logged in candidates:
                return logged
            try:
                same_file = [candidate for candidate in candidates if candidate.resolve() == logged.resolve(strict=True)]
            except (OSError, RuntimeError):
                continue
            if len(same_file) == 1:
                return same_file[0]
    return None
