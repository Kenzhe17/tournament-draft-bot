"""QT2 live transport probes — send test media payloads to Discord and
report message ids + attachment metadata. Run on Railway:

    railway ssh ... -- python - < scripts/qt2_probe_media.py

Requires DISCORD_TOKEN env. Posts to QUIZ channel (override via env
PROBE_CHANNEL_ID). Each probe is labelled QT2PROBE-<id> in content or
nonce so results are identifiable.
"""
import asyncio
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import discord

GUILD_ID = 1568311292329074798
CHANNEL_ID = int(os.environ.get("PROBE_CHANNEL_ID", "1568311292941307998"))
TOKEN = os.environ["DISCORD_TOKEN"]

TMP = Path(tempfile.mkdtemp(prefix="qt2probe-"))


def ff(args: list[str]) -> Path:
    out = TMP / args[-1]
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args[:-1], str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("FFMPEG FAIL", args, r.stderr[:500])
        sys.exit(1)
    return out


def gen_media() -> dict[str, Path]:
    tone = ff(["-f", "lavfi", "-i", "sine=frequency=440:duration=2",
               "-codec:a", "libmp3lame", "-q:a", "4", "tone.mp3"])
    # h264 yuv420p + aac + faststart, small 320x180 2s
    vid = ff(["-f", "lavfi", "-i", "testsrc=size=320x180:rate=15:duration=2",
              "-f", "lavfi", "-i", "sine=frequency=330:duration=2",
              "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
              "-movflags", "+faststart", "-shortest", "clip.mp4"])
    # audio-only mp4: static neutral cover + tone
    cover = ff(["-f", "lavfi", "-i", "color=c=0x1a1a2e:size=320x180:rate=1:duration=2",
                "-f", "lavfi", "-i", "sine=frequency=550:duration=2",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                "-movflags", "+faststart", "-shortest", "audiovid.mp4"])
    img = ff(["-f", "lavfi", "-i", "color=c=red:size=64x64", "-frames:v", "1", "red.png"])
    return {"tone": tone, "clip": vid, "audiovid": cover, "img": img}


async def main() -> None:
    media = gen_media()
    for k, p in media.items():
        print(f"media {k}: {p.name} {p.stat().st_size}b")

    client = discord.Client(intents=discord.Intents.none())
    await client.login(TOKEN)  # REST-only: no gateway needed for send/fetch
    try:
        channel = client.get_channel(CHANNEL_ID) or await client.fetch_channel(CHANNEL_ID)
        results = {}

        def dfile(key: str, name: str | None = None) -> discord.File:
            p = media[key]
            return discord.File(str(p), filename=name or p.name)

        # P1: plain content + mp3
        m = await channel.send("QT2PROBE-P1 plain+mp3", file=dfile("tone"))
        results["P1"] = m.id
        # P2: plain content + mp4
        m = await channel.send("QT2PROBE-P2 plain+mp4", file=dfile("clip"))
        results["P2"] = m.id
        # P3: CV2 container + File(mp3)+File(mp4)
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(discord.ui.Container(
            discord.ui.TextDisplay(content="QT2PROBE-P3 cv2 file audio+video"),
            discord.ui.File(media="attachment://tone.mp3"),
            discord.ui.File(media="attachment://clip.mp4"),
        ))
        m = await channel.send(view=view,
                               files=[dfile("tone"), dfile("clip")],
                               nonce="qt2probe-p3")
        results["P3"] = m.id
        # P4: CV2 MediaGallery with mp4 (test video support in gallery)
        try:
            view = discord.ui.LayoutView(timeout=None)
            view.add_item(discord.ui.Container(
                discord.ui.TextDisplay(content="QT2PROBE-P4 cv2 gallery mp4"),
                discord.ui.MediaGallery(
                    discord.MediaGalleryItem(media="attachment://clip.mp4")),
            ))
            m = await channel.send(view=view, files=[dfile("clip")],
                                   nonce="qt2probe-p4")
            results["P4"] = m.id
        except Exception as e:
            results["P4"] = f"SEND_FAIL {type(e).__name__}: {e}"
        # P5: classic embed + mp3 + mp4 attachments
        embed = discord.Embed(title="QT2PROBE-P5 embed+a/v",
                              description="classic embed with attachments")
        m = await channel.send(embed=embed,
                               files=[dfile("tone"), dfile("clip")],
                               nonce="qt2probe-p5")
        results["P5"] = m.id
        # P6: audio-only mp4 composition
        m = await channel.send("QT2PROBE-P6 audiovid.mp4 (cover+aac)",
                               file=dfile("audiovid"))
        results["P6"] = m.id
        # P7: multi attachments image+mp3+mp4 plain
        m = await channel.send("QT2PROBE-P7 img+mp3+mp4",
                               files=[dfile("img"), dfile("tone"), dfile("clip")])
        results["P7"] = m.id
        # P8: mp3 only, no text (pure attachment)
        m = await channel.send(file=dfile("tone", "qt2probe-tone.mp3"))
        results["P8"] = m.id
        # P9: mp4 only, no text
        m = await channel.send(file=dfile("clip", "qt2probe-clip.mp4"))
        results["P9"] = m.id

        print("=== RESULTS ===")
        print(json.dumps(results, indent=2))
        # fetch attachment metadata for each sent message
        for tag, mid in results.items():
            if not isinstance(mid, int):
                continue
            try:
                msg = await channel.fetch_message(mid)
                atts = [{
                    "filename": a.filename,
                    "content_type": a.content_type,
                    "size": a.size,
                    "width": getattr(a, "width", None),
                    "height": getattr(a, "height", None),
                    "duration": getattr(a, "duration", None),
                    "has_proxy": bool(getattr(a, "proxy_url", None)),
                } for a in msg.attachments]
                print(f"{tag} msg={mid} flags={msg.flags} atts={json.dumps(atts)}")
            except Exception as e:
                print(f"{tag} fetch fail: {e}")
        print(f"probe dir: {TMP}")
    finally:
        await client.close()
        await client.http.close()


asyncio.run(main())
