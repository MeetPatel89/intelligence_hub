"""Put tiktoken's encoding files in the image, so a container counts tokens without the internet.

tiktoken downloads an encoding the first time it is asked for one and keeps it in TIKTOKEN_CACHE_DIR under a
name made from its public address. Run at build time with that directory set, this fetches each encoding
named on the command line, from that address or from a proxy of it (TOKENIZER_SOURCE), and tiktoken checks
the file against the hash it expects before keeping it.

TOKENIZER_SOURCE=none is for a build that reaches neither: the directory is made and left empty, and the app,
which the image tells to download no encoding (TIKTOKEN_OFFLINE), estimates token counts.
"""
import os
import sys
from urllib.parse import urlsplit

import tiktoken
from tiktoken import load


def main(names: list[str]) -> None:
    source = (os.environ.get("TOKENIZER_SOURCE") or "").rstrip("/")
    if source == "none":
        os.makedirs(os.environ["TIKTOKEN_CACHE_DIR"], exist_ok=True)  # there for the image to copy, and empty
        print("TOKENIZER_SOURCE=none: no encoding is baked, and the app estimates token counts", flush=True)
        return
    read = load.read_file

    def read_from_source(address: str) -> bytes:
        # The cache name and the expected hash still come from the public address; only the download moves,
        # to the same path at the source.
        parts = urlsplit(address)
        if parts.scheme not in ("http", "https"):
            return read(address)
        return read(source + parts.path + (f"?{parts.query}" if parts.query else ""))

    if source:
        load.read_file = read_from_source
    for name in names:
        tiktoken.get_encoding(name)
        print(f"baked {name}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
