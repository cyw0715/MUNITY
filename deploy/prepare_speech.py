"""Build same-origin speech assets from checksum-pinned upstream archives."""
import argparse
import base64
import hashlib
import shutil
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

LIB = ("https://registry.npmjs.org/vosk-browser/-/vosk-browser-0.0.8.tgz",
       "fd16fc7e64c935d7a79cf07c8f67d84232b6485376a59144af8a234979a9a4b4")
MODELS = {
    "vosk-model-small-cn-0.22": "3af8b0e7e0f835ae9d414ce5df580237a3cfb08d586c9fbbb0f7ff29ad5b14ba",
    "vosk-model-small-en-us-0.15": "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498",
}


def fetch(cache, name, url, digest):
    path = cache / name
    if not path.exists():
        print("Downloading", name, flush=True)
        with urllib.request.urlopen(url, timeout=120) as response, tempfile.NamedTemporaryFile(
                dir=cache, delete=False) as tmp:
            shutil.copyfileobj(response, tmp)
        Path(tmp.name).replace(path)
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError(f"Checksum mismatch for {path}")
    return path


def build(cache, output):
    cache.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(__file__).with_name("speech-NOTICE.txt"), output / "NOTICE.txt")
    with tarfile.open(fetch(cache, "vosk.tgz", *LIB)) as lib:
        with lib.extractfile("package/dist/vosk.js") as js:
            # Host the pinned library's embedded worker separately. Only this worker
            # needs the Emscripten runtime policy. Page CSP remains unchanged.
            prefix, encoded = js.read().split(b"var WorkerFactory = createBase64WorkerFactory('")
            payload, suffix = encoded.split(b"', null, false);", 1)
            worker = "vosk-worker-0.0.8.js"
            # Rely on the HTTP cache. IndexedDB sync can fail in private sessions
            # and duplicates the extracted model in persistent storage.
            source = base64.b64decode(payload, validate=True)
            for before, after in (
                (b"this.Vosk.FS.mount(this.Vosk.IDBFS, {}, storagePath);", b""),
                (b"this.model.delete();", b"this.model?.delete();"),
                (b"bytesWritten=bytesWritten+value.length;",
                 b"bytesWritten+=value.length;"
                 b"self.postMessage({event:'progress',loaded:bytesWritten,total:length});"),
            ):
                if source.count(before) != 1:
                    raise ValueError("Unexpected speech worker format")
                source = source.replace(before, after)
            (output / worker).write_bytes(b"/* MUNITY: HTTP cache and cleanup changes. See NOTICE.txt */\n" + source)
            factory = f"function WorkerFactory() {{ return new Worker('/api/speech/{worker}?rev=2'); }}"
            notice = b"/* MUNITY: moved bundled worker to a same-origin file. See NOTICE.txt */\n"
            (output / "vosk-0.0.8.js").write_bytes(notice + prefix + factory.encode() + suffix)
    for name, digest in MODELS.items():
        archive = fetch(cache, name + ".zip", f"https://alphacephei.com/vosk/models/{name}.zip", digest)
        with zipfile.ZipFile(archive) as source, tarfile.open(
                output / (name + ".tar.gz"), "w:gz", compresslevel=5) as target:
            # The WASM archiver needs explicit directories before each file.
            for folder in sorted({"model/" + parent.as_posix() for info in source.infolist()
                                  for parent in Path(info.filename).relative_to(name).parents}):
                member = tarfile.TarInfo("model" if folder == "model/." else folder)
                member.type = tarfile.DIRTYPE
                member.mode = 0o755
                target.addfile(member)
            for info in source.infolist():
                if info.is_dir():
                    continue
                relative = Path(info.filename).relative_to(name)
                member = tarfile.TarInfo("model/" + relative.as_posix())
                member.size = info.file_size
                with source.open(info) as stream:
                    target.addfile(member, stream)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] /
                        "frontend/public/assets/speech")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        build(args.cache or Path(temp), args.output)
