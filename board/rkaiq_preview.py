"""Capture a lossless reference and a temporal chroma map from the ISP selfpath."""

import base64
import math
import re
import shutil
import subprocess
import tempfile
import time


FRAMES = 6
STEP = 8


def availability(route):
    if not route.get("preview_node"):
        return "当前 ISP 没有已连接的采集副路。"
    for tool in ("v4l2-ctl", "ffmpeg"):
        if not shutil.which(tool):
            return f"板端实拍需要 {tool}，请在板卡上安装后重新打开调参。"
    return ""


def layout(text):
    size = re.search(r"Width/Height\s*:\s*(\d+)/(\d+)", text)
    pixel = re.search(r"Pixel Format\s*:\s*'(NV12|NV21)'", text)
    stride = re.search(r"Bytes per Line\s*:\s*(\d+)", text)
    length = re.search(r"Size Image\s*:\s*(\d+)", text)
    if not all((size, pixel, stride, length)):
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
    elif "2020" in matrix and "constant" not in matrix:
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
        raise ValueError("采集或编码超时，请确认采集端正在出流，再点重新拍摄。") from None
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()[-240:]
        raise ValueError("实拍失败，请确认副路可用且未被占用。" + detail)
    return result


def capture(route):
    reason = availability(route)
    if reason:
        raise ValueError(reason)
    node = route["preview_node"]
    ctl = ["v4l2-ctl", "-d", node]
    fmt = checked_run([*ctl, "--get-fmt-video"], stdout=subprocess.PIPE).stdout.decode()
    w, h, pitch, pixel, color, span = layout(fmt)
    size = pitch*h*3//2
    with tempfile.TemporaryFile() as stream:
        checked_run([*ctl, "--stream-mmap=3", "--stream-skip=8", f"--stream-count={FRAMES}",
                     "--stream-to=-"], stdout=stream)
        if stream.tell() != size*FRAMES:
            raise ValueError("未取得完整连续帧。请确认摄像头出流且副路空闲，再点重新拍摄。")
        taken = time.time()
        stream.seek(0)
        luma_samples, first_chroma, second_chroma = [], [], []
        for _ in range(FRAMES):
            raw = stream.read(size)
            luma_samples.append(b"".join(raw[y*pitch:y*pitch+w:STEP] for y in range(0, h, STEP)))
            uv = memoryview(raw)[pitch*h:]
            for offset, samples in enumerate((first_chroma, second_chroma)):
                samples.append(b"".join(uv[y*pitch+offset:y*pitch+w:STEP].tobytes()
                                        for y in range(0, h//2, STEP//2)))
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
    image = checked_run(["ffmpeg", "-nostdin", "-v", "error", "-f", "rawvideo", "-pix_fmt", pixel.lower(),
                         "-s", f"{pitch}x{h}", "-i", "pipe:0", "-frames:v", "1", "-vf",
                         f"crop={w}:{h}:0:0,scale=in_color_matrix={color}:in_range={span}:out_range=full",
                         "-pix_fmt", "rgb24", "-threads", "1", "-f", "image2pipe", "-c:v", "png",
                         "-compression_level", "2", "-pred", "paeth", "pipe:1"], input=raw, stdout=subprocess.PIPE).stdout
    return {"image": base64.b64encode(image).decode(), "noise": chroma_map, "luma_noise": luma_map,
            "source": [node, w, h, pixel, color, span], "time": taken,
            "means": [y, cb, cr], "chroma_rms": chroma_rms, "luma_rms": luma_rms}
