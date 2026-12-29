"""Put the default model of the embedder that runs inside the app in the image, so a container embeds without
the internet.

fastembed downloads a model the first time it is asked for one, through Hugging Face's client. Run at build
time, this fetches the default model from Hugging Face or from a proxy of it (MODEL_SOURCE) into the folder
named on the command line, and embeds one text to see that the files load.

The client reads no .netrc. It says who is asking with a token, and a proxy of Hugging Face is told the same
way: a repository manager that proxies it documents HF_TOKEN with one of its own tokens. So the password of the
build's .netrc line for the source's host, when it has one, is the client's token for this process. The client sends it to that host
alone, and not to another host a download is redirected to.

MODEL_SOURCE=none is for a build that reaches neither: the folder is made and left empty, and a deployment
selects another embedder, or gives the app a folder of model files (FASTEMBED_CACHE_PATH).
"""
import netrc
import os
import sys
from urllib.parse import urlsplit


def main(arguments: list[str]) -> None:
    source = (os.environ.get("MODEL_SOURCE") or "").rstrip("/")
    if source == "none":
        os.makedirs(arguments[0], exist_ok=True)  # there for the image to copy, and empty
        print("MODEL_SOURCE=none: no embedding model is baked, and fastembed:default finds no files in the image",
              flush=True)
        return
    if source:
        # The client reads its address when it is first imported, which is below.
        os.environ["HF_ENDPOINT"] = source
        try:
            found = netrc.netrc().authenticators(urlsplit(source).hostname or "")
        except (OSError, netrc.NetrcParseError):
            found = None
        if found and found[2]:
            os.environ.setdefault("HF_TOKEN", found[2])

    from ihub_fastembed.__main__ import main as fetch

    fetch(["--fetch", "--to", arguments[0]])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
