"""Turns the unified timeline into video with FFmpeg (free, https://ffmpeg.org).

render_base      the speaker's kept ranges joined with short sound fades, the cleaned-up sound, loudness and peak
                 protection. This is the existing cut-and-concat render, now driven by the timeline.
composite        the viewer-facing layer on top of any base picture: cutaways, picture-in-picture, split screen,
                 side by side, image overlays and animated graphics, each at the time its words are spoken.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import hardware
from .timeline_engine import Item, Timeline

LOUDNESS, PEAK = -14.0, 0.891          # social-video loudness (LUFS); -1 dBFS ceiling for the limiter
FADE_IN, FADE_OUT = 0.25, 0.25         # picture dissolve at the edges of a visual


class RenderError(RuntimeError):
    pass


def tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise RenderError(f"{name} is not installed. Install FFmpeg first.")
    return path


def run(args: list[str], timeout: float = 3600) -> str:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RenderError(f"{Path(args[0]).name} took too long") from exc
    if proc.returncode != 0:
        raise RenderError(f"{Path(args[0]).name} failed: {proc.stderr[-900:]}")
    return proc.stderr + proc.stdout


def _t(x: float) -> str:
    return f"{x:.3f}"


# ------------------------------------------------------------------ base: the speaker, cut

def render_base(tl: Timeline, sources: dict[str, Path], dst: Path, *, audio: dict[str, Path] | None = None,
                size: tuple[int, int] | None = None, loudness: float = LOUDNESS, final: bool = False) -> Path:
    """Join the V0/A0 items. `audio` maps asset id -> a cleaned-up sound file on the same clock as the original
    (see audio_enhancer); the original file itself is only read, never changed."""
    width, height = size or tl.size
    cuts, sounds = tl.track("V0"), tl.track("A0")
    if not cuts or len(cuts) != len(sounds):
        raise RenderError("The timeline has no speaker pictures to join.")
    ids = list(dict.fromkeys(c.source_asset_id for c in cuts))
    inputs: list[str] = []
    for a in ids:
        inputs += ["-i", str(sources[a])]
    pos = {a: n for n, a in enumerate(ids)}
    extra: dict[str, int] = {}
    for a, path in (audio or {}).items():
        if a in pos:
            extra[a] = len(ids) + len(extra)
            inputs += ["-i", str(path)]
    parts, labels = [], []
    for i, (c, s) in enumerate(zip(cuts, sounds)):
        n, a0, a1 = pos[c.source_asset_id], c.src_start, c.src_end
        zoom = float(c.params.get("zoom", 1.0))
        scale = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}"
        if zoom > 1.001:                                    # a punch-in hides a jump cut
            scale += f",scale=iw*{zoom:.3f}:ih*{zoom:.3f},crop={width}:{height}"
        parts.append(f"[{n}:v]trim=start={_t(a0)}:end={_t(a1)},setpts=PTS-STARTPTS,{scale},setsar=1,fps={tl.fps}[v{i}]")
        m = extra.get(c.source_asset_id, n)
        fade = float(s.params.get("fade", 0.012))
        length = a1 - a0
        fades = f",afade=t=in:d={fade}" + (f",afade=t=out:st={_t(max(length - fade, 0))}:d={fade}" if length > 2 * fade else "")
        # first_pts=0 first: a webcam's sound often starts after its picture, and that gap must be kept
        parts.append(f"[{m}:a]aresample=48000:first_pts=0,atrim=start={_t(a0)}:end={_t(a1)},asetpts=PTS-STARTPTS,"
                     f"aformat=channel_layouts=stereo{fades}[a{i}]")
        labels.append(f"[v{i}][a{i}]")
    parts.append(f"{''.join(labels)}concat=n={len(cuts)}:v=1:a=1[v][araw]")
    parts.append(f"[araw]loudnorm=I={loudness}:TP=-1.5:LRA=11,alimiter=limit={PEAK}:level=disabled,aresample=48000[a]")
    run([tool("ffmpeg"), "-hide_banner", "-y", *inputs, "-filter_complex", ";".join(parts), "-map", "[v]",
         "-map", "[a]", *hardware.video_encoder(final=True), "-c:a", "aac", "-b:a", "192k", str(dst)])
    return dst


# ------------------------------------------------------------------ the viewer layer

def _fit(item: Item, w: int, h: int, kind: str) -> str:
    """Scale a picture or clip to fill w x h; pictures drift slowly (push-in) or move toward a detail."""
    f = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    if kind == "image":
        d = max(item.length, 0.5)
        if item.op == "zoom_detail":
            fx, fy = item.params.get("focus", (0.5, 0.5))
            z = float(item.params.get("zoom", 1.6))
            f = (f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
                 f"scale=w='{w * 2}*(1+{z - 1:.3f}*min(t/{d:.2f},1))':h='{h * 2}*(1+{z - 1:.3f}*min(t/{d:.2f},1))':"
                 f"eval=frame,crop={w}:{h}:x='(iw-{w})*{fx:.3f}':y='(ih-{h})*{fy:.3f}'")
        else:
            f = (f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
                 f"scale=w='{w * 2}*(1+0.06*min(t/{d:.2f},1))':h='{h * 2}*(1+0.06*min(t/{d:.2f},1))':eval=frame,"
                 f"crop={w * 2}:{h * 2},scale={w}:{h}")
    return f


def composite(tl: Timeline, base: Path, media: dict[str, Path], dst: Path) -> Path:
    """Lay the V1 items over `base`. `media` maps item id -> downloaded file. Items without a file are skipped
    (the speaker simply stays on screen) and reported by the caller."""
    W, H = tl.size
    items = [i for i in tl.track("V1") if i.status in ("applied", "planned") and i.id in media]
    if not items:
        if base != dst:
            shutil.copyfile(base, dst)
        return dst
    inputs = ["-i", str(base)]
    chains: list[str] = []
    cur = "0:v"
    for k, it in enumerate(items, 1):
        kind = it.params.get("media_kind", "image")
        d = it.length
        if kind == "video":
            avail = float(it.params.get("available", 0) or 0)
            loop = ["-stream_loop", "-1"] if avail and avail < it.src_start + d else []
            inputs += [*loop, "-ss", _t(it.src_start), "-t", _t(d + 0.1), "-i", str(media[it.id])]
        else:
            inputs += ["-loop", "1", "-framerate", str(tl.fps), "-t", _t(d + 0.1), "-i", str(media[it.id])]
        g = it.params["geometry"]                           # chosen by the visual planner: where, and how big
        bw, bh = int(g["w"]) // 2 * 2, int(g["h"]) // 2 * 2
        layout = it.params.get("layout", it.op)
        stacked = layout in ("split", "side_by_side")
        shift = f"setpts=PTS-STARTPTS+{_t(it.start)}/TB"
        dissolve = (f",format=yuva420p,fade=t=in:st={_t(it.start)}:d={FADE_IN}:alpha=1,"
                    f"fade=t=out:st={_t(max(it.end - FADE_OUT, it.start))}:d={FADE_OUT}:alpha=1")
        border = ",drawbox=x=0:y=0:w=iw:h=ih:color=white@0.95:t=4" if it.op in ("pip", "overlay") else ""
        vis = f"[{k}:v]{_fit(it, bw, bh, kind)},setsar=1,fps={tl.fps}{border},{shift}{'' if stacked else dissolve}[vis{k}]"
        if stacked:
            s = it.params["speaker"]                        # crop of the base picture, and where it goes
            chains.append(f"[{cur}]split=2[main{k}][spk{k}]")
            chains.append(f"[spk{k}]crop={int(s['cw'])}:{int(s['ch'])}:{int(s['cx'])}:{int(s['cy'])},"
                          f"scale={int(s['w'])}:{int(s['h'])},setsar=1[spkbox{k}]")
            chains.append(f"color=c=black:s={W}x{H}:r={tl.fps}:d={_t(d + 0.1)},format=yuva420p,"
                          f"fade=t=in:st=0:d=0.001:alpha=1,setpts=PTS-STARTPTS+{_t(it.start)}/TB[bg{k}]")
            chains.append(vis)
            chains.append(f"[bg{k}][vis{k}]overlay=x={int(g['x'])}:y={int(g['y'])}:eof_action=pass[l1{k}]")
            chains.append(f"[l1{k}][spkbox{k}]overlay=x={int(s['x'])}:y={int(s['y'])}:eof_action=pass,"
                          f"format=yuva420p{dissolve[len(',format=yuva420p'):]}[lay{k}]")
            chains.append(f"[main{k}][lay{k}]overlay=x=0:y=0:eof_action=pass:format=auto[o{k}]")
        else:
            chains.append(vis)
            chains.append(f"[{cur}][vis{k}]overlay=x={int(g['x'])}:y={int(g['y'])}:eof_action=pass:format=auto[o{k}]")
        cur = f"o{k}"
    chains.append(f"[{cur}]format=yuv420p[vout]")
    run([tool("ffmpeg"), "-hide_banner", "-y", *inputs, "-filter_complex", ";".join(chains), "-map", "[vout]",
         "-map", "0:a?", *hardware.video_encoder(), "-c:a", "copy", "-movflags", "+faststart", str(dst)])
    return dst
