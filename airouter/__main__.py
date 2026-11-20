"""Komut satırı.

  python -m airouter text  "Bana bir şiir yaz"
  python -m airouter image "gün batımında İstanbul"
  python -m airouter video "denizde yelkenli, sinematik" [--image foto.png]
  python -m airouter tts   "Merhaba dünya" [--voice ID]
  python -m airouter music "neşeli lo-fi"
  python -m airouter sfx   "kapı gıcırtısı"
  python -m airouter stt   ses.mp3
  python -m airouter status [--all]
  python -m airouter reset [SAĞLAYICI_ID]
"""

import argparse
import base64
import os
import sys
import time

import requests

from . import adapters
from .errors import AllProvidersFailed
from .router import Router, State

DEFAULT_CONFIG = os.environ.get(
    "AIROUTER_CONFIG", os.path.join(os.path.dirname(__file__), "..", "providers.toml"))


def load_dotenv(path=".env"):
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass


def save_output(output, out_dir, capability):
    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if "bytes" in output:
        data, ext = output["bytes"], output.get("ext", "bin")
    else:
        url = output["url"]
        if url.startswith("data:"):
            header, b64 = url.split(",", 1)
            data = base64.b64decode(b64)
            ext = header.split("/")[1].split(";")[0]
        else:
            r = requests.get(url, timeout=300)
            r.raise_for_status()
            data = r.content
            ext = url.split("?")[0].rsplit(".", 1)[-1].lower()
            if len(ext) > 5 or "/" in ext:
                ext = {"video": "mp4", "image": "png", "tts": "mp3", "music": "mp3",
                       "sfx": "mp3"}.get(capability, "bin")
    path = os.path.join(out_dir, f"{capability}-{stamp}.{ext}")
    with open(path, "wb") as f:
        f.write(data)
    return path


def cmd_status(router, show_all):
    caps = sorted({p["capability"] for p in router.providers})
    for cap in caps:
        chain = router.chain(cap)
        ready = [p for p in chain if router.available(p)[0]]
        print(f"\n[{cap}] {len(ready)}/{len(chain)} hazır")
        for p in chain:
            ok, why = router.available(p)
            if ok or show_all or "beklemede" in why:
                print(f"  {'✓' if ok else '✗'} {p['id']}" + ("" if ok else f"  ({why})"))
    print(f"\nToplam bağlı model/sağlayıcı: {len(router.providers)}")


def main(argv=None):
    load_dotenv()
    ap = argparse.ArgumentParser(prog="airouter", description="Limiti biteni atlayan çoklu yapay zeka yönlendiricisi")
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--out", default="outputs", help="medya dosyalarının kaydedileceği klasör")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("text", "image", "video", "music", "sfx"):
        sp = sub.add_parser(name)
        sp.add_argument("prompt")
        if name == "text":
            sp.add_argument("--system")
        if name == "video":
            sp.add_argument("--image", help="görselden video için resim adresi (URL)")
        if name in ("video", "music", "sfx"):
            sp.add_argument("--duration", type=int)
    sp = sub.add_parser("tts")
    sp.add_argument("text")
    sp.add_argument("--voice")
    sp = sub.add_parser("stt")
    sp.add_argument("audio", help="ses dosyası yolu veya URL")
    sp = sub.add_parser("status")
    sp.add_argument("--all", action="store_true", help="anahtarı olmayanları da göster")
    sp = sub.add_parser("reset")
    sp.add_argument("provider", nargs="?")
    args = ap.parse_args(argv)

    if args.cmd == "reset":
        State().clear(args.provider)
        print("Bekleme durumları temizlendi.")
        return 0

    router = Router.from_file(args.config)
    if args.cmd == "status":
        cmd_status(router, args.all)
        return 0

    payload = {k: v for k, v in vars(args).items()
               if k not in ("cmd", "config", "out", "image") and v is not None}
    if getattr(args, "image", None):
        payload["image_url"] = args.image
    capability = args.cmd

    try:
        res = router.run(capability, payload)
    except AllProvidersFailed as e:
        print(f"\n{e}", file=sys.stderr)
        print("\nİpucu: `python -m airouter status --all` ile hangi anahtarların eksik olduğunu görün.",
              file=sys.stderr)
        return 1

    if "text" in res.output:
        print(res.output["text"])
    else:
        path = save_output(res.output, args.out, capability)
        print(f"Kaydedildi: {path}  (sağlayıcı: {res.provider})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
