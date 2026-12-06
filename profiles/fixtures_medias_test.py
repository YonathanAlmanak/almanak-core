"""Fixtures vidéo/audio réelles générées une fois en mémoire pour les suites de tests."""
import functools
import shutil
import subprocess
import tempfile
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile

GPS_TEST = "+45.5017-073.5673/"


def _ffmpeg():
    chemin = shutil.which("ffmpeg")
    if not chemin:
        raise RuntimeError("ffmpeg est requis pour générer les fixtures médias des tests.")
    return chemin


@functools.lru_cache(maxsize=32)
def octets_mp4(couleur="green", duree="0.3", avec_gps=False, rotation=0, faststart=True):
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        brut = d / "brut.mp4"
        cible = d / "sortie.mp4"
        cmd = [
            _ffmpeg(), "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c={couleur}:s=64x64:d={duree}:r=10",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={duree}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        ]
        if faststart and not rotation:
            cmd += ["-movflags", "+faststart"]
        if avec_gps and not rotation:
            cmd += [
                "-metadata", f"location={GPS_TEST}",
                "-metadata", f"location-eng={GPS_TEST}",
                "-metadata", f"com.apple.quicktime.location.ISO6709={GPS_TEST}",
                "-metadata", "title=TitreConfidentiel",
                "-metadata", "artist=AuteurSecret",
                "-metadata", "comment=AdressePrivee",
                "-metadata", "com.apple.quicktime.make=Apple",
                "-metadata", "com.apple.quicktime.model=iPhone 15 Pro",
                "-movflags", "+use_metadata_tags" + ("+faststart" if faststart else ""),
            ]
        cmd.append(str(brut if rotation else cible))
        subprocess.run(cmd, check=True)

        if rotation:
            cmd_rot = [
                _ffmpeg(), "-y", "-v", "error",
                "-display_rotation", str(rotation),
                "-i", str(brut),
                "-c", "copy",
            ]
            if avec_gps:
                cmd_rot += [
                    "-metadata", f"location={GPS_TEST}",
                    "-metadata", f"com.apple.quicktime.location.ISO6709={GPS_TEST}",
                    "-metadata", "title=TitreConfidentiel",
                    "-metadata", "com.apple.quicktime.model=iPhone 15 Pro",
                    "-movflags", "+use_metadata_tags" + ("+faststart" if faststart else ""),
                ]
            elif faststart:
                cmd_rot += ["-movflags", "+faststart"]
            cmd_rot.append(str(cible))
            subprocess.run(cmd_rot, check=True)
        return cible.read_bytes()


@functools.lru_cache(maxsize=8)
def octets_mov(avec_gps=True):
    with tempfile.TemporaryDirectory() as tmp:
        cible = Path(tmp) / "clip.mov"
        cmd = [
            _ffmpeg(), "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=0.3:r=10",
            "-f", "lavfi", "-i", "sine=frequency=520:duration=0.3",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        ]
        if avec_gps:
            cmd += [
                "-metadata", f"location={GPS_TEST}",
                "-metadata", f"com.apple.quicktime.location.ISO6709={GPS_TEST}",
                "-metadata", "title=TitreMovSecret",
                "-metadata", "com.apple.quicktime.make=Apple",
                "-metadata", "com.apple.quicktime.model=iPhone 15 Pro",
                "-movflags", "+use_metadata_tags",
            ]
        cmd.append(str(cible))
        subprocess.run(cmd, check=True)
        return cible.read_bytes()


@functools.lru_cache(maxsize=8)
def octets_webm_video(avec_gps=False):
    with tempfile.TemporaryDirectory() as tmp:
        cible = Path(tmp) / "clip.webm"
        cmd = [
            _ffmpeg(), "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=red:s=64x64:d=0.3:r=10",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
            "-c:v", "libvpx", "-c:a", "libopus",
        ]
        if avec_gps:
            cmd += [
                "-metadata", f"location={GPS_TEST}",
                "-metadata", "title=TitreWebmSecret",
                "-metadata", "comment=CommentaireWebm",
            ]
        cmd.append(str(cible))
        subprocess.run(cmd, check=True)
        return cible.read_bytes()


@functools.lru_cache(maxsize=8)
def octets_video_muette():
    with tempfile.TemporaryDirectory() as tmp:
        cible = Path(tmp) / "muette.mp4"
        subprocess.run(
            [
                _ffmpeg(), "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=gray:s=64x64:d=0.3:r=10",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an",
                str(cible),
            ],
            check=True,
        )
        return cible.read_bytes()


@functools.lru_cache(maxsize=32)
def octets_audio(fmt="m4a", freq=440, duree="0.3", avec_tags=False):
    with tempfile.TemporaryDirectory() as tmp:
        cible = Path(tmp) / f"vocal.{fmt}"
        codec_par_fmt = {
            "m4a": ["-c:a", "aac"],
            "mp3": ["-c:a", "libmp3lame"],
            "ogg": ["-c:a", "libopus"],
            "wav": ["-c:a", "pcm_s16le"],
            "webm": ["-c:a", "libopus"],
        }
        cmd = [
            _ffmpeg(), "-y", "-v", "error",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duree}",
            *codec_par_fmt[fmt],
        ]
        if avec_tags:
            cmd += [
                "-metadata", f"location={GPS_TEST}",
                "-metadata", "title=TitreAudioSecret",
                "-metadata", "artist=ArtisteSecret",
                "-metadata", "comment=CommentaireAudioSecret",
            ]
        cmd.append(str(cible))
        subprocess.run(cmd, check=True)
        return cible.read_bytes()


@functools.lru_cache(maxsize=4)
def octets_webm_audio_live():
    """Simule un vocal MediaRecorder Chrome/Android sans champ Duration dans l'en-tête EBML."""
    proc = subprocess.run(
        [
            _ffmpeg(), "-y", "-v", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=0.4",
            "-c:a", "libopus", "-f", "webm", "pipe:1",
        ],
        capture_output=True,
        check=True,
    )
    return proc.stdout


def upload_video_valide(nom="v.mp4", couleur="green", avec_gps=False, rotation=0):
    return SimpleUploadedFile(
        nom,
        octets_mp4(couleur=couleur, avec_gps=avec_gps, rotation=rotation),
        content_type="video/mp4",
    )


def upload_audio_valide(nom="a.m4a", fmt=None, freq=440, avec_tags=False):
    ext = fmt or Path(nom).suffix.lstrip(".").lower() or "m4a"
    if ext not in ("m4a", "mp3", "ogg", "wav", "webm"):
        ext = "m4a"
    mime_par_ext = {
        "m4a": "audio/mp4",
        "mp3": "audio/mpeg",
        "ogg": "audio/ogg",
        "wav": "audio/wav",
        "webm": "audio/webm",
    }
    return SimpleUploadedFile(
        nom,
        octets_audio(fmt=ext, freq=freq, avec_tags=avec_tags),
        content_type=mime_par_ext.get(ext, "audio/mp4"),
    )
