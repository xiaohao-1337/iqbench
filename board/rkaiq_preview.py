"""Capture a lossless reference and a temporal chroma map from the ISP selfpath."""

import base64
from contextlib import closing
import math
import os
import re
import select
import shutil
import subprocess
import time


FRAMES = 6
STEP = 8


def availability(route):
    if not route.get("preview_node"):
        return "当前 ISP 没有已连接的采集副路。"
    if not shutil.which("v4l2-ctl"):
        return "此系统未提供 v4l2-ctl，无法从 ISP 副路实拍。"
    return ""


def layout(text):
    size = re.search(r"Width/Height\s*:\s*(\d+)/(\d+)", text)
    pixel = re.search(r"Pixel Format\s*:\s*'(NV12|NV21)'", text)
    stride = re.search(r"Bytes per Line\s*:\s*(\d+)", text)
    length = re.search(r"Size Image\s*:\s*(\d+)", text)
    planes = re.search(r"Number of planes\s*:\s*(\d+)", text)
    if not all((size, pixel, stride, length)) or (planes and int(planes[1]) != 1):
        raise ValueError("实拍副路需要单平面 NV12 或 NV21。请检查副路格式。")
    w, h = map(int, size.groups())
    pitch = int(stride[1])
    if not (0 < w <= pitch <= 8192 and h > 0 and w*h <= 4096*2160 and pitch*h <= 8192*2160
            and not (w%2 or h%2 or pitch%2) and int(length[1]) == pitch*h*3//2):
        raise ValueError("副路帧尺寸或行跨度不受支持，请核对 v4l2-ctl 的格式读数。")
    encoding = re.search(r"YCbCr/HSV Encoding\s*:\s*([^\n]+)", text)
    matrix = encoding[1].lower() if encoding else "default"
    if "709" in matrix:
        color = "bt709"
    elif "2020" in matrix and ("constant" not in matrix or "non-constant" in matrix):
        color = "bt2020"
    elif "601" in matrix or "default" in matrix:
        color = "bt601"
    else:
        raise ValueError("副路返回了未支持的色彩编码：" + matrix)
    span = "full" if re.search(r"Quantization\s*:[^\n]*Full", text, re.I) else "limited"
    return w, h, pitch, pixel[1], color, span


def temporal_variances(samples):
    # Sample both chroma components at the same sites across the burst.
    count = len(samples)
    for site in zip(*samples):
        total = sum(site)
        yield (count * sum(v*v for v in site) - total*total) / (count * (count-1))


def checked_run(args, **options):
    try:
        result = subprocess.run(args, stderr=subprocess.PIPE, timeout=8, **options)
    except subprocess.TimeoutExpired:
        raise ValueError("采集超时，请确认采集端正在出流，再点重新拍摄。") from None
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()[-240:]
        raise ValueError("实拍失败，请确认副路可用且未被占用。" + detail)
    return result


def burst(ctl, size):
    """Yield complete frames through a pipe and reap the capture process on every exit."""
    args = [*ctl, "--stream-mmap=3", "--stream-poll", "--stream-skip=8",
            f"--stream-count={FRAMES}", "--stream-to=-"]
    deadline = time.monotonic() + 8
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            for _ in range(FRAMES):
                frame = bytearray()
                while len(frame) < size:
                    if not select.select([process.stdout], [], [], max(0, deadline-time.monotonic()))[0]:
                        raise ValueError("采集超时，请确认副路正在出流。")
                    chunk = os.read(process.stdout.fileno(), min(256*1024, size-len(frame)))
                    if not chunk:
                        raise ValueError("未取得完整连续帧，请确认副路空闲且正在出流。")
                    frame.extend(chunk)
                yield frame
            if process.wait(timeout=max(0, deadline-time.monotonic())):
                raise ValueError("采集进程未正常结束，请重新拍摄。")
        finally:
            if process.poll() is None:
                process.kill()


def capture(route):
    reason = availability(route)
    if reason:
        raise ValueError(reason)
    node = route["preview_node"]
    ctl = ["v4l2-ctl", "-d", node]
    fmt = checked_run([*ctl, "--get-fmt-video"], stdout=subprocess.PIPE).stdout.decode()
    w, h, pitch, pixel, color, span = layout(fmt)
    size = pitch*h*3//2
    luma_samples, first_chroma, second_chroma = [], [], []
    with closing(burst(ctl, size)) as frames:
        for raw in frames:
            luma_samples.append(b"".join(raw[y*pitch:y*pitch+w:STEP] for y in range(0, h, STEP)))
            uv = memoryview(raw)[pitch*h:]
            for offset, samples in enumerate((first_chroma, second_chroma)):
                samples.append(b"".join(uv[y*pitch+offset:y*pitch+w:STEP].tobytes()
                                        for y in range(0, h//2, STEP//2)))
    taken = time.time()
    nw, nh = (w+STEP-1)//STEP, (h+STEP-1)//STEP
    def noise_map(variances):
        pixels = bytearray()
        total = 0.0
        for variance in variances:
            total += variance
            pixels.append(min(255, round(96*math.sqrt(variance))))
        pgm = f"P5\n{nw} {nh}\n255\n".encode() + pixels
        return base64.b64encode(pgm).decode(), math.sqrt(total/len(pixels))
    paired = zip(temporal_variances(first_chroma), temporal_variances(second_chroma))
    chroma_map, chroma_rms = noise_map((a+b)/2 for a,b in paired)
    luma_map, luma_rms = noise_map(temporal_variances(luma_samples))
    y, cb, cr = (sum(seq[-1])/(nw*nh) for seq in (luma_samples, first_chroma, second_chroma))
    if pixel == "NV21":
        cb, cr = cr, cb
    return {"pixels": base64.b64encode(raw).decode(), "stride": pitch, "noise": chroma_map, "luma_noise": luma_map,
            "source": [node, w, h, pixel, color, span], "time": taken,
            "means": [y, cb, cr], "chroma_rms": chroma_rms, "luma_rms": luma_rms}
