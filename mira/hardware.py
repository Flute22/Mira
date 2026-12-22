"""What this computer can do: processor, NVIDIA card, hardware video encoder. Checked once, never required."""
from __future__ import annotations

import functools
import shutil
import subprocess


@functools.lru_cache(maxsize=1)
def detect() -> dict:
    info = {"gpu": None, "vram_mb": None, "nvenc": False, "cuda_driver": None}
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            out = subprocess.run([smi, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
            if out:
                name, mem, drv = [x.strip() for x in out[0].split(",")]
                info.update(gpu=name, vram_mb=int(float(mem)), cuda_driver=drv)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg and info["gpu"]:
        try:
            enc = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=20).stdout
            if "h264_nvenc" in enc:       # listed is not the same as working: try one tiny encode
                ok = subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.2",
                                     "-c:v", "h264_nvenc", "-f", "null", "-"], capture_output=True, timeout=30)
                info["nvenc"] = ok.returncode == 0
        except (OSError, subprocess.SubprocessError):
            pass
    return info


def video_encoder(final: bool = False) -> list[str]:
    """FFmpeg video encoder arguments: the final render always uses x264 (best quality for its size);
    in-between files use the graphics card's encoder when it works, to save minutes."""
    if not final and detect()["nvenc"]:
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "17", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "17" if not final else "19", "-pix_fmt", "yuv420p"]
