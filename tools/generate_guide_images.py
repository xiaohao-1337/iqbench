"""Regenerate the original teaching plates with Pillow and NumPy (authoring only)."""

import math
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rkaiq_desktop.guide_topics import TOPICS


W, H, FRAMES = 320, 180, 16
Y, X = np.mgrid[:H, :W]
TEAL = "#51d9cd"


def font(size):
    return ImageFont.load_default(size=size)


def rgb(array):
    return Image.fromarray(np.clip(array, 0, 255).astype("uint8"))


def colors():
    im = Image.new("RGB", (W, H), "#273847")
    d = ImageDraw.Draw(im)
    d.text((14, 7), "CHROMA   /   SKIN", font=font(13), fill="white")
    for i, color in enumerate(("#bd4444", "#db4a4c", "#cc9b40", "#528b60", "#538eaf", "#34548c", "#906651", "#d6a68d")):
        d.rectangle((14+i*37, 32, 47+i*37, 96), fill=color)
    d.text((14, 103), "LUMA", font=font(11), fill="white")
    for i, g in enumerate((8, 18, 30, 47, 67, 89, 115, 145, 177, 206, 232, 248)):
        d.rectangle((14+i*24, 122, 37+i*24, 162), fill=(g,)*3)
    return im


def color_plate(key, state):
    im = colors()
    if key == "gray":
        return im.convert("L").convert("RGB") if state else im
    if key in ("contrast", "saturation"):
        effect = ImageEnhance.Contrast if key == "contrast" else ImageEnhance.Color
        return effect(im).enhance((1, .53, 1.57)[state])
    if key == "enable":
        return ImageEnhance.Color(ImageEnhance.Contrast(im).enhance(1.21)).enhance(1.55) if state else im
    if key == "brightness":
        return rgb(np.asarray(im, dtype=float) + (0, -30, 34)[state])
    hue = np.array(im.convert("HSV"))
    shift = (0, -18, 18)[state] if key == "hue" else np.where((hue[:,:,0] < 34) | ((hue[:,:,0] > 95) & (hue[:,:,0] < 155)), 10*state, 0)
    hue[:,:,0] = (hue[:,:,0].astype(int) + shift) % 256
    return Image.frombytes("HSV", im.size, hue.tobytes()).convert("RGB")


def gamma(key, state):
    im = Image.new("RGB", (W, H), "#192b3b")
    d = ImageDraw.Draw(im)
    x0, y0, width, height = 37, 101, 263, 87
    axis = np.linspace(0, 1, 257)
    mapped = axis
    if state:
        if key == "gamma_curve":
            mapped = np.interp(axis, [0, 128/4095, 320/4095, 640/4095, 1], [0,128/4095,550/4095,640/4095,1])
        elif key == "gamma_enable":
            mapped = axis ** .55
        else:
            mapped = np.minimum(1, axis + 512/4095)
    if key == "gamma_curve":
        d.rectangle((x0+8, 11, x0+41, y0), fill="#214759", outline=TEAL)
    for fraction in (0, .25, .5, .75, 1):
        d.line((x0, y0-height*fraction, x0+width, y0-height*fraction), fill="#445567")
    d.line([(x0+x*width, y0-v*height) for x,v in zip(axis,mapped)], fill="white", width=2)
    if key == "gamma_curve":
        cx = x0 + width*320/4095
        cy = y0 - height*(550 if state else 320)/4095
        d.ellipse((cx-4,cy-4,cx+4,cy+4), fill=TEAL)
    # Extra near-black steps make the narrow edited interval visible.
    steps = [0,.016,.035,.056,.078,.100,.130,.155,.22,.3,.4,.5,.62,.75,.89,1]
    for row, values in enumerate((steps, np.interp(steps, axis, mapped))):
        top = 120 + row*24
        d.text((2,top+2), ("IN", "OUT")[row], fill="white", font=font(10))
        for i, v in enumerate(values):
            g = round(v*255)
            d.rectangle((x0+i*16,top,x0+i*16+15,top+20), fill=(g,)*3)
        if key == "gamma_curve":
            d.rectangle((x0+32,top-1,x0+7*16+15,top+21), outline=TEAL)
    return im


def fabric(key, state, frame=0):
    rng = np.random.default_rng(508+frame)
    wall = 60 + X*.06 + Y*.035
    weave = np.where(X > 167, (9*np.cos(X*.92) + 7*np.sin(Y*.69)), 0.)
    grain = rng.normal(0, 11, (H,W))
    chroma = rng.normal(0, 6, (H,W,3))
    if key == "cnr":
        blotches = rng.normal(0, 16, (H//4,W//4,3)).repeat(4,0).repeat(4,1)
        chroma = blotches * (.15 if state else 1)
        chroma[:,:] -= (chroma @ [0.299,.587,.114])[:,:,None]
        for i in range(5):
            chroma[38:151,183+i*22:186+i*22] += np.array([66,-23,-38]) * (.36 if state else 1)
    elif state and key in ("bayer2d", "ynr", "bayer3d"):
        grain *= .32
        if key == "bayer2d":
            chroma *= .35
        if key != "bayer3d":
            weave *= .46
    im = (wall+weave+grain)[:,:,None]+chroma
    if key == "ae_gain":
        im *= (0.68, 1.9)[state]
    return rgb(im)


def tag(frame):
    # Periodic motion keeps all samples, including previous exposures, in phase at wrap.
    x = round(130 + 79*math.sin(2*math.pi*frame/FRAMES))
    layer = Image.new("RGBA", (W,H))
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle((x,54,x+62,120), 6, fill="#eac276", outline="#fce6b8", width=2)
    d.text((x+14,54), "R", font=font(48), fill="#293849", stroke_width=1)
    return layer


def motion(key, state, frame):
    im = fabric("bayer3d" if key == "bayer3d" else "motion", state, frame)
    if key == "ae_time":
        samples = 11 if state else 2
        summed = np.zeros((H,W,3))
        for offset in np.linspace(0, 1.4 if state else .12, samples):
            scene = im.copy()
            scene.paste(layer := tag(frame-offset), mask=layer.getchannel("A"))
            summed += np.asarray(scene)
        return rgb(summed / samples * (1.2 if state else .72))
    if state:
        for offset, opacity in ((2,.19),(1,.32)):
            layer = tag(frame-offset)
            ghost = im.copy()
            ghost.paste(layer, mask=layer.getchannel("A"))
            im = Image.blend(im, ghost, opacity)
    layer = tag(frame)
    im.paste(layer, mask=layer.getchannel("A"))
    return im


def graycard():
    im = Image.new("RGB", (W,H), "#4b5358")
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((15,12,303,124), radius=7, fill="#303b44")
    for i, color in enumerate(("#af564a","#ceaa66","#888888","#888888","#788d97","#be947e")):
        d.rectangle((24+i*46,22,67+i*46,113), fill=color)
    d.rectangle((116,21,207,114), outline="#d2d5d8")
    return im


def wb(key, state, frame):
    im = graycard()
    if key == "wb_manual":
        d = ImageDraw.Draw(im)
        for i, text in enumerate(("K", "PRESET", "R Gr Gb B")):
            d.rounded_rectangle((14+i*98,135,107+i*98,168),4,fill="#21796f" if i == state else "#35404a")
            d.text((23+i*98,145), text, font=font(12), fill="white")
        return im
    if key in ("wb_r","wb_b"):
        channel = 0 if key == "wb_r" else 2
        gains = np.ones(3)
        gains[channel] = 1.5 if state else 1
        im = rgb(np.asarray(im)*gains)
        d = ImageDraw.Draw(im)
        for i, c in enumerate(("R","G","B")):
            d.text((14+99*i,143),c,font=font(12),fill="white")
            d.rectangle((30+99*i,144,30+99*i+42*gains[i],155),fill=("#f68279","#96c5a1","#8bbde5")[i])
        return im
    if key == "wb_mode":
        t = 2*math.pi*frame/FRAMES
        cast = .06*math.sin(t+.6) if state else .36*math.sin(t)
    elif key == "wb_scene":
        cast = -.34*state
    else:
        cast = (0,-.33,.32)[state]
    return rgb(np.asarray(im)*np.array([1+cast,1,1-cast]))


def bayer(key, state):
    im = Image.new("RGB",(W,H),"#243746")
    d = ImageDraw.Draw(im)
    gr, gb = (1.42,1.0) if key == "gic" and not state else (1.0,1.0)
    if key == "wb_gr" and state:
        gr = 1.4
    if key == "wb_gb" and state:
        gb = 1.4
    for i, (name,c) in enumerate((("R","#995a58"),("Gr",(48,int(103*gr),78)),("Gb",(48,int(103*gb),78)),("B","#4a77a4"))):
        x,y = 16+65*(i%2),24+65*(i//2)
        focus = key == "gic" and i in (1,2) or key == "wb_"+name.lower()
        d.rectangle((x,y,x+62,y+62),fill=c,outline=TEAL if focus else "#314252",width=3)
        d.text((x+16,y+20),name,fill="white",font=font(21))
    for j in range(12):
        for i in range(12):
            a = gr if (i+j)%2 else gb
            g = round(96*a)
            x,y = 164+i*11,24+j*11
            d.rectangle((x,y,x+10,y+10),fill=(85,g,87))
    return im


def light(key, state, frame):
    t = 2*math.pi*frame/FRAMES
    im = np.asarray(graycard(), dtype=float)
    if key == "ae_mode":
        return rgb(im * (1+(.09*math.sin(t+.6) if state else .53*math.sin(t))))
    bands = np.sin(Y*.16 + t) * (.035 if state else .33)
    return rgb(im*(1+bands[:,:,None]))


def window_scene(key, state):
    scene = Image.new("RGB",(W,H),"#534e4b")
    d = ImageDraw.Draw(scene)
    d.rectangle((11,23,143,162),fill="#423e39")
    d.ellipse((34,43,117,128),fill="#6e6254")
    for x in range(38,119,7):
        d.line((x,135,x+7,152),fill="#5b534d",width=2)
    d.rectangle((162,12,308,158),fill="#c8d6db")
    for i in range(6):
        d.polygon([(164,127-i*4),(208,67+i*4),(235,99+i*4),(299,42+i*4),(299,135)],fill=(185+i*6,192+i*5,193+i*5))
    d.line((238,13,238,157),fill="#504b45",width=5)
    d.line((162,89,308,89),fill="#504b45",width=5)
    a = np.asarray(scene,dtype=float)
    if key == "ae_ev":
        return rgb(a*(1,.68,1.4)[state])
    return rgb(a if state else (a-127)*1.75+127)


def details(key, state):
    if key == "sharp":
        im = Image.new("RGB",(W,H),"#c5c7c3")
        d = ImageDraw.Draw(im)
        d.polygon(((0,0),(95,0),(37,H),(0,H)),fill="#343a40")
        d.text((96,43),"RK 58",font=font(53),fill="#353c40",stroke_width=1)
        for i in range(18):
            d.line((99+i*10,119,99+i*10,151-i%3*5),fill="#4b5356",width=2)
        base = im.filter(ImageFilter.GaussianBlur(1.55))
        return base.filter(ImageFilter.UnsharpMask(3.6,290,1)) if state else base
    if key == "dpcc":
        im = rgb(np.repeat((36+4*np.sin(X/17)+2*np.cos(Y/11))[:,:,None],3,axis=2))
        d = ImageDraw.Draw(im)
        d.rectangle((96,61,148,113),outline=TEAL)
        if not state:
            d.rectangle((121,85,123,87),fill="white")
        for i in range(5):
            d.ellipse((178+i*6,85,180+i*6,87),fill="#c4c4c4")
        return im
    if key == "blc":
        a = np.where(Y < 110, 4+3*np.sin(X/26), 1+np.floor(X/40)**1.7)
        return rgb(a[:,:,None] + np.array([2,2,2] if state else [20,12,24]))
    im = Image.new("RGB",(W,H))
    d = ImageDraw.Draw(im)
    for y in range(H):
        d.line((0,y,W,y),fill=(127+y//4,165+y//5,182+y//5))
    for j,(level,color) in enumerate(((78,"#7e969c"),(100,"#637f7e"),(126,"#405f5b"))):
        ridge = [(x,level+int(12*math.sin(x/(32-j*4)+j*2)+7*math.sin(x/21))) for x in range(W)]
        d.polygon([*ridge,(W,H),(0,H)],fill=color)
    for x in range(0,W,7):
        d.line((x,149+int(7*math.sin(x/22)),x+11,162+int(7*math.sin(x/22))),fill="#54716b")
    im = rgb(np.asarray(im)+np.random.default_rng(47).normal(0,1.6,(H,W,1)))
    if key == "dehaze":
        return Image.blend(im,Image.new("RGB",im.size,"#d9e0dd"),.13 if state else .58)
    return im.filter(ImageFilter.UnsharpMask(3,240,0)) if state else im


MOTION = {"ae_time","ae_mode","ae_flicker","ae_flicker_hz","wb_mode","bayer3d"}


def plate(key, state, frame):
    if key == "ccm":
        image = np.asarray(colors(), dtype=float).copy()
        if state:
            image[:,:,0] = 1.25*image[:,:,0] - .25*image[:,:,1]
        return rgb(image)
    if key == "lsc":
        radius = (((X-(W-1)/2)/W)**2 + ((Y-(H-1)/2)/H)**2)[:,:,None]
        return rgb(np.full((H,W,3), 160.) - radius*np.array([183, 148, 116])*(1-state))
    if key in ("gray","enable","brightness","contrast","saturation","hue","lut3d"):
        return color_plate(key,state)
    if key.startswith("gamma_"):
        return gamma(key,state)
    if key in ("ae_gain","cnr","ynr","bayer2d"):
        return fabric(key,state)
    if key in ("ae_time","bayer3d"):
        return motion(key,state,frame)
    if key in ("wb_gr","wb_gb","gic"):
        return bayer(key,state)
    if key.startswith("wb_"):
        return wb(key,state,frame)
    if key in ("ae_ev","drc"):
        return window_scene(key,state)
    if key.startswith("ae_"):
        return light(key,state,frame)
    if key in ("sharp","dpcc","blc","dehaze","enhance"):
        return details(key,state)
    raise KeyError(key)


# Matching corner marks locate the same observation areas on both plates.
REGIONS = {
    "gray": [(13,31,87,97),(196,31,234,97)], "enable": [(12,31,88,97),(228,121,302,163)],
    "brightness": [(12,121,87,163),(230,121,303,163)], "contrast": [(12,121,87,163),(230,121,303,163)],
    "saturation": [(12,31,87,97),(236,31,309,97)], "hue": [(12,31,50,97),(236,31,309,97)],
    "lut3d": [(12,31,87,97),(236,31,309,97)], "gamma_offset": [(35,142,85,166),(260,142,294,166)],
    "ae_gain": [(14,48,87,121),(196,48,275,121)], "ae_mode": [(114,20,210,117)],
    "ae_ev": [(30,41,121,131),(249,26,304,78)], "drc": [(30,41,121,131),(249,26,304,78)],
    "ae_flicker": [(43,22,278,153)], "ae_flicker_hz": [(43,22,278,153)],
    "wb_mode": [(113,19,210,116)], "wb_temperature": [(113,19,210,116)], "wb_scene": [(113,19,210,116)],
    "wb_r": [(113,19,210,116),(11,135,103,165)], "wb_b": [(113,19,210,116),(208,135,301,165)],
    "bayer2d": [(14,48,87,121),(196,48,275,121)], "ynr": [(14,48,87,121),(196,48,275,121)],
    "cnr": [(14,48,87,121),(174,48,275,121)], "bayer3d": [(12,18,68,48)],
    "sharp": [(38,36,94,147),(96,44,258,101)], "blc": [(1,114,118,175)],
    "dehaze": [(75,56,195,100),(210,13,293,48)], "enhance": [(93,134,225,174),(210,13,293,48)],
}


def mark_regions(im, key):
    d = ImageDraw.Draw(im)
    for left, top, right, bottom in REGIONS.get(key, ()):
        for x, dx in ((left, 1),(right, -1)):
            for y, dy in ((top, 1),(bottom, -1)):
                d.line([(x+7*dx,y),(x,y),(x,y+7*dy)],fill=TEAL,width=2)
    return im


if __name__ == "__main__":
    target = ROOT/"rkaiq_desktop"/"assets"/"guide"
    target.mkdir(exist_ok=True)
    for key in sys.argv[1:] or TOPICS:
        topic = TOPICS[key]
        if topic.asset:
            continue
        frames = FRAMES if key in MOTION else 1
        atlas = Image.new("RGB",(len(topic.states)*W,frames*H))
        for frame in range(frames):
            for state in range(len(topic.states)):
                atlas.paste(mark_regions(plate(key,state,frame),key),(state*W,frame*H))
        atlas.save(target/f"{key}.png",optimize=True)
